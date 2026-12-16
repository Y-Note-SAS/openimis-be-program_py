"""
Services of the program module: links between programs and domain elements.

Everything here goes through ``program.registry``: an element can only be
linked when its model is registered, and its UUID is read the way the
registration says.
"""
import datetime
import logging

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import dateparse, timezone as django_tz
from django.utils.translation import gettext as _

from core.services.utils import output_exception, output_result_success
from program import registry
from program.models import Program, ProgramLink

logger = logging.getLogger(__name__)


def _now():
    return django_tz.now()


def _as_datetime(value):
    """A date, datetime or ISO string as a datetime (dates at midnight)."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        parsed = dateparse.parse_datetime(value) or dateparse.parse_date(value)
        if parsed is None:
            raise ValidationError(_("program.link.invalid_date") + f": {value}")
        value = parsed
    if isinstance(value, datetime.datetime):
        return value
    if isinstance(value, datetime.date):
        value = datetime.datetime.combine(value, datetime.time.min)
        if django_tz.is_aware(_now()):
            value = django_tz.make_aware(value)
    return value


def not_ended_q(prefix="", at=None):
    """Links neither deleted nor ended at ``at``: those counted by max_programs."""
    at = at or _now()
    return Q(**{f"{prefix}is_deleted": False}) & (
        Q(**{f"{prefix}date_valid_to__isnull": True}) | Q(**{f"{prefix}date_valid_to__gt": at})
    )


def valid_programs(at=None):
    """Programs valid at ``at`` (default: now)."""
    at = at or _now()
    return Program.objects.filter(
        Q(validityDateFrom__isnull=True) | Q(validityDateFrom__lte=at),
        Q(validityDateTo__isnull=True) | Q(validityDateTo__gte=at),
    )


def _require_entry(model_or_label):
    entry = model_or_label if isinstance(model_or_label, registry.LinkableEntry) \
        else registry.get_entry(model_or_label)
    if entry is None:
        raise ValidationError(
            _("program.link.type_not_linkable") + f": {model_or_label}"
        )
    return entry


def links_of_element(entry, element_uuid):
    """The links (not ended) of one element."""
    return ProgramLink.objects.filter(
        not_ended_q(),
        content_type=entry.content_type,
        object_id=element_uuid,
    )


def elements_of(program, model, user, at=None):
    """
    The elements of ``model`` linked to ``program`` that ``user`` may read.

    Row security is the element model's own: its ``get_queryset(queryset,
    user)`` is applied, so being able to see a program never exposes an
    element the user could not read directly.
    """
    entry = _require_entry(model)
    program_id = program.pk if isinstance(program, Program) else program
    linked = ProgramLink.objects.filter(
        ProgramLink.active_q(at=at),
        program_id=program_id,
        content_type=entry.content_type,
    ).values("object_id")
    queryset = entry.filter_by_uuids(entry.live_queryset(), linked)
    return entry.model.get_queryset(queryset, user)


def user_programs(user, at=None):
    """
    The valid programs ``user`` belongs to: those they hold a valid ``PROGRAM``
    UserBusinessAccess link on (see ``program.uba``). ``Program.user`` is only read
    when the installed core has no UBA table; it is deprecated.
    """
    from program.uba import member_programs_q

    if user is None or getattr(user, "is_anonymous", False):
        return Program.objects.none()
    return valid_programs(at).filter(member_programs_q(user, at))


def programs_filter(queryset, user, at=None):
    """
    Narrow ``queryset`` (of a registered element model) to the elements
    linked to one of the programs ``user`` belongs to (``user_programs``: their
    ``PROGRAM`` UserBusinessAccess links).

    This only narrows: it does not apply the element model's row security,
    which the caller applies as usual (``Model.get_queryset``).
    """
    entry = _require_entry(queryset.model)
    linked = ProgramLink.objects.filter(
        ProgramLink.active_q(at=at),
        content_type=entry.content_type,
        program__in=user_programs(user, at),
    ).values("object_id")
    return entry.filter_by_uuids(queryset, linked)


class ProgramLinkService:
    """Create, update and delete program links, checking rights and limits."""

    def __init__(self, user):
        self.user = user

    # --- checks ------------------------------------------------------------
    def _check_rights(self, entry, action):
        from program.apps import require

        if not self.user or getattr(self.user, "is_anonymous", True):
            raise PermissionDenied(_("unauthorized"))
        if not require(self.user, "programLink", action):
            raise PermissionDenied(_("unauthorized"))
        element_rights = entry.rights()
        if element_rights and not self.user.has_perms(element_rights):
            raise PermissionDenied(_("unauthorized"))

    def _get_program(self, program_id):
        program = valid_programs().filter(pk=program_id).first()
        if program is None:
            raise ObjectDoesNotExist(_("program.link.program_not_found") + f": {program_id}")
        return program

    def _get_element(self, entry, element_uuid):
        """The element, among those the user may read."""
        readable = entry.model.get_queryset(entry.live_queryset(), self.user)
        element = entry.get_element(element_uuid, readable)
        if element is None:
            raise ObjectDoesNotExist(
                _("program.link.element_not_found") + f": {entry.label} {element_uuid}"
            )
        return element

    @staticmethod
    def _check_dates(date_from, date_to):
        if date_from and date_to and date_to < date_from:
            raise ValidationError(_("program.link.date_valid_to_before_from"))

    @staticmethod
    def _check_max_programs(entry, element_uuid, adding):
        if entry.max_programs is None or adding <= 0:
            return
        current = links_of_element(entry, element_uuid).values("program_id").distinct().count()
        if current + adding > entry.max_programs:
            raise ValidationError(
                _("program.link.max_programs_reached")
                + f": {entry.label} {element_uuid} ({entry.max_programs})"
            )

    # --- operations --------------------------------------------------------
    def _create(self, entry, program, element_uuid, date_valid_from=None, date_valid_to=None):
        self._check_dates(date_valid_from, date_valid_to)
        if links_of_element(entry, element_uuid).filter(program=program).exists():
            raise ValidationError(
                _("program.link.already_linked") + f": {entry.label} {element_uuid}"
            )
        self._check_max_programs(entry, element_uuid, 1)
        link = ProgramLink(
            program=program,
            content_type=entry.content_type,
            object_id=element_uuid,
            date_valid_from=date_valid_from or _now(),
            date_valid_to=date_valid_to,
        )
        link.save(user=self.user)
        return link

    def create(self, data):
        """
        :param data: ``program_id``, ``content_type`` (a model label, content
            type id or registration), ``object_id`` (the element UUID), and
            optionally ``date_valid_from`` / ``date_valid_to``.
        """
        try:
            with transaction.atomic():
                entry = _require_entry(
                    registry.resolve_content_type(data.get("content_type"))
                    or data.get("content_type")
                )
                self._check_rights(entry, "create")
                program = self._get_program(data.get("program_id"))
                element = self._get_element(entry, data.get("object_id"))
                link = self._create(
                    entry,
                    program,
                    entry.element_uuid(element),
                    _as_datetime(data.get("date_valid_from")),
                    _as_datetime(data.get("date_valid_to")),
                )
                return output_result_success(_link_representation(link))
        except Exception as exc:
            return output_exception(model_name="ProgramLink", method="create", exception=exc)

    def update(self, data):
        """Change the validity dates of a link. :param data: ``id`` and dates."""
        try:
            with transaction.atomic():
                link = ProgramLink.objects.filter(id=data.get("id"), is_deleted=False).first()
                entry = registry.get_entry(link.content_type) if link else None
                if link is None or entry is None:
                    raise ObjectDoesNotExist(_("program.link.not_found"))
                self._check_rights(entry, "update")
                self._get_element(entry, link.object_id)
                date_from = _as_datetime(data["date_valid_from"]) \
                    if "date_valid_from" in data else link.date_valid_from
                date_to = _as_datetime(data["date_valid_to"]) \
                    if "date_valid_to" in data else link.date_valid_to
                self._check_dates(date_from, date_to)
                reopening = link.date_valid_to is not None and link.date_valid_to <= _now() \
                    and (date_to is None or date_to > _now())
                if reopening:
                    self._check_max_programs(entry, link.object_id, 1)
                link.date_valid_from = date_from
                link.date_valid_to = date_to
                link.save(user=self.user)
                return output_result_success(_link_representation(link))
        except Exception as exc:
            return output_exception(model_name="ProgramLink", method="update", exception=exc)

    def delete(self, data):
        """Soft-delete a link. :param data: ``id``."""
        try:
            with transaction.atomic():
                link = ProgramLink.objects.filter(id=data.get("id"), is_deleted=False).first()
                entry = registry.get_entry(link.content_type) if link else None
                if link is None or entry is None:
                    raise ObjectDoesNotExist(_("program.link.not_found"))
                self._check_rights(entry, "delete")
                self._get_element(entry, link.object_id)
                link.delete(user=self.user)
                return {"success": True, "message": "Ok", "detail": ""}
        except Exception as exc:
            return output_exception(model_name="ProgramLink", method="delete", exception=exc)

    def validate_set_programs(self, entry, program_ids, element_uuid=None):
        """
        Raise when ``set_programs`` would be refused, without changing anything.
        ``element_uuid`` is None for an element about to be created.
        """
        entry = _require_entry(entry)
        self._check_rights(entry, "create")
        program_ids = _unique(program_ids)
        for program_id in program_ids:
            self._get_program(program_id)
        if entry.max_programs is not None and len(program_ids) > entry.max_programs:
            raise ValidationError(
                _("program.link.max_programs_reached")
                + f": {entry.label} ({entry.max_programs})"
            )
        if element_uuid is not None:
            self._get_element(entry, element_uuid)
        return program_ids

    def set_programs(self, entry, element_uuid, program_ids):
        """
        Make ``program_ids`` the programs of one element: links to other
        programs are ended, missing ones are created, existing ones are kept.
        Idempotent. Raises on refusal; meant to run inside the caller's
        transaction.
        """
        entry = _require_entry(entry)
        program_ids = self.validate_set_programs(entry, program_ids)
        element = self._get_element(entry, element_uuid)
        element_uuid = entry.element_uuid(element)
        current = links_of_element(entry, element_uuid)
        now = _now()
        ended = 0
        for link in current.exclude(program_id__in=program_ids):
            link.date_valid_to = now
            link.save(user=self.user)
            ended += 1
        kept = set(current.values_list("program_id", flat=True))
        created = []
        for program_id in program_ids:
            if program_id not in kept:
                created.append(
                    self._create(entry, self._get_program(program_id), element_uuid)
                )
        return {"created": created, "ended": ended}


def end_links_of(model_or_entry, element_uuid, user=None, at=None):
    """
    End the links of an element, e.g. because it was deleted. Not a user
    action: no right is checked. Returns how many links were ended.
    """
    entry = _require_entry(model_or_entry)
    at = at or _now()
    ended = 0
    for link in links_of_element(entry, element_uuid):
        link.date_valid_to = at
        # Without a user (e.g. a VersionedModel deleted outside a request),
        # the change is recorded under the last user who touched the link.
        link.save(user=user or link.user_updated)
        ended += 1
    return ended


def _unique(values):
    seen = []
    for value in values or []:
        value = int(value)
        if value not in seen:
            seen.append(value)
    return seen


def _link_representation(link):
    return {
        "id": str(link.id),
        "program_id": link.program_id,
        "content_type": link.content_type_id,
        "object_id": str(link.object_id),
        "date_valid_from": link.date_valid_from,
        "date_valid_to": link.date_valid_to,
    }
