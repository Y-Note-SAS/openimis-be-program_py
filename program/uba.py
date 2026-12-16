"""
Program membership of users, read from core's UserBusinessAccess (UBA).

A user belongs to a program when they hold a valid UBA row with link type
``PROGRAM`` on that program (``content_type`` = program.Program, ``object_id`` =
the program's ``idProgram``). Three cases, by what the installed core offers:

1. the UBA link-type registry (``core.uba_link_types``, core PR "UBA: RoleRight.uba
   bag, link-type registry..."): ``PROGRAM`` is registered there, and the rows are
   read through ``core.uba_filters``, which also gives the UBA bag of rights and the
   GraphQL ``ubaLinkTypes`` / ``userBusinessAccess`` read side;
2. the UBA table alone (core develop since #432): a plain ``link_type == "PROGRAM"``
   query on it;
3. no UBA table (older core): the deprecated ``Program.user`` many-to-many.

``Program.user`` is never read when the UBA table exists. Existing memberships are
copied into UBA by ``manage.py program_users_to_uba``.
"""
import logging

from django.db.models import Q
from django.utils import timezone as django_tz
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)

PROGRAM_LINK_TYPE = "PROGRAM"
PROGRAM_MODEL_LABEL = "program.program"


def _uba_model():
    try:
        from core.models import UserBusinessAccess
    except ImportError:
        return None
    return UserBusinessAccess


def uba_available():
    """Does the installed core have the UserBusinessAccess table?"""
    return _uba_model() is not None


def link_type_registry():
    """``core.uba_link_types`` when the installed core has it, else None."""
    try:
        from core import uba_link_types
    except ImportError:
        return None
    return uba_link_types if hasattr(uba_link_types, "register_uba_link_type") else None


def register_program_link_type():
    """Register ``PROGRAM`` on program.Program; True when a registry took it."""
    registry = link_type_registry()
    if registry is None:
        logger.debug("core has no UBA link-type registry, PROGRAM is matched by its code only")
        return False
    registry.register_uba_link_type(
        PROGRAM_LINK_TYPE,
        _("Member of the program"),
        models=(PROGRAM_MODEL_LABEL,),
    )
    return True


def _core_user(user):
    """The core.User behind ``user`` (a core.User or an InteractiveUser), or None."""
    from core.models import InteractiveUser, User

    if isinstance(user, User):
        return user
    i_user = user if isinstance(user, InteractiveUser) else getattr(user, "i_user", None)
    if i_user is None:
        return None
    return User.objects.filter(i_user=i_user).first()


def _now():
    return django_tz.now()


def _naive(at):
    """UBA validity columns are naive when USE_TZ is off: compare like with like."""
    if at is not None and django_tz.is_aware(at) and not django_tz.is_aware(django_tz.now()):
        return django_tz.make_naive(at)
    return at


def uba_program_ids(user, at=None):
    """
    The ``idProgram`` of the programs ``user`` holds a valid ``PROGRAM`` link on,
    from UBA. Only an active link inside its validity window counts.
    """
    at = _naive(at or _now())
    if link_type_registry() is not None:
        try:
            from core.uba_filters import business_access_object_ids
        except ImportError:
            business_access_object_ids = None
        if business_access_object_ids is not None:
            return [
                int(program_id) for program_id in business_access_object_ids(
                    user, PROGRAM_LINK_TYPE, PROGRAM_MODEL_LABEL, now=at)
            ]
    return _plain_uba_program_ids(user, at)


def _plain_uba_program_ids(user, at):
    """The fallback for a core with the UBA table but no registry."""
    from django.contrib.contenttypes.models import ContentType

    from program.models import Program

    uba = _uba_model()
    core_user = _core_user(user)
    if uba is None or core_user is None:
        return []
    stored = uba.objects.filter(
        Q(date_valid_to__isnull=True) | Q(date_valid_to__gte=at),
        user=core_user,
        link_type=PROGRAM_LINK_TYPE,
        content_type=ContentType.objects.get_for_model(Program),
        active=True,
        date_valid_from__lte=at,
    ).values_list("object_id", flat=True)
    return sorted({int(value) for value in stored if str(value).isdigit()})


def member_programs_q(user, at=None):
    """
    A ``Q`` on program.Program keeping the programs ``user`` belongs to: from UBA,
    or from the deprecated ``Program.user`` when the core has no UBA table.
    """
    if uba_available():
        return Q(pk__in=uba_program_ids(user, at))
    interactive_user = _interactive_user(user)
    if interactive_user is None:
        return Q(pk__in=[])
    return Q(user=interactive_user)


def _interactive_user(user):
    from core.models import InteractiveUser

    user = getattr(user, "_u", user)
    if isinstance(user, InteractiveUser):
        return user
    return getattr(user, "i_user", None)


def add_program_member(program, user, audit_user=None, **custom_props):
    """
    Make ``user`` a member of ``program``: a ``PROGRAM`` UBA row (idempotent while a
    valid one exists), or ``Program.user`` on a core without UBA.
    """
    from django.contrib.contenttypes.models import ContentType

    uba = _uba_model()
    if uba is None:
        interactive_user = _interactive_user(user)
        program.user.add(interactive_user)
        return None
    core_user = _core_user(user)
    content_type = ContentType.objects.get_for_model(type(program))
    existing = uba.objects.filter(
        uba.valid_q() if hasattr(uba, "valid_q") else Q(active=True),
        user=core_user, link_type=PROGRAM_LINK_TYPE,
        content_type=content_type, object_id=str(program.pk),
    ).first() if not custom_props else None
    if existing is not None:
        return existing
    row = uba(
        user=core_user,
        link_type=PROGRAM_LINK_TYPE,
        content_type=content_type,
        object_id=str(program.pk),
        **custom_props,
    )
    row.save(user=audit_user) if audit_user is not None else row.save()
    return row
