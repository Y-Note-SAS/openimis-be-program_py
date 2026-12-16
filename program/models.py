""" Model OpenIMISBe Program
A program groups domain elements (products, benefit plans, ...) under one
umbrella. The module stays domain-neutral: it knows nothing about the elements
it groups, which attach to a program through the generic ProgramLink table.
"""
import logging

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Q
from django.utils import timezone as django_tz

from core import models as core_models
from core.models import InteractiveUser

logger = logging.getLogger(__name__)


class Program(models.Model):
    """ Class Program :
    Class for importation of check in the system
    """
    idProgram = models.AutoField(
        primary_key=True
    )
    code = models.CharField(db_column='programCode', max_length=10, blank=True, null=True)
    nameProgram = models.CharField(db_column='Name', max_length=248)
    validityDateFrom = models.DateTimeField(
        'Program Validity Start Date', 
        default=django_tz.now,
        blank=True,
        null=True
    )
    validityDateTo = models.DateTimeField(
        'Program Validity End Date',
        blank=True,
        null=True
    )
    # Deprecated: program membership is a core UserBusinessAccess row of link type
    # PROGRAM (program.uba). Read only when the installed core has no UBA table;
    # `manage.py program_users_to_uba` copies these rows into UBA.
    user = models.ManyToManyField(InteractiveUser)

    """ Class Meta :
    Class Meta to define specific table
    """

    class Meta:
        db_table = "tblProgram"


class ProgramLink(core_models.HistoryBusinessModel):
    """
    Attaches one domain element (a product, a benefit plan...) to a program.

    The element is identified by its content type and its UUID, never by its
    primary key: some openIMIS tables have an integer key plus a ``uuid``
    column (Product), others a UUID key (every HistoryModel). The UUID is the
    one identifier they all share. ``program.registry`` says how to read it
    for each model, and only the models registered there may be linked.

    A link is active between ``date_valid_from`` and ``date_valid_to``, and
    while ``is_deleted`` is false. Ending a link sets ``date_valid_to``, so the
    history of which program an element belonged to is kept.
    """
    program = models.ForeignKey(
        Program, models.DO_NOTHING, db_column="ProgramID", related_name="links"
    )
    content_type = models.ForeignKey(
        ContentType, models.DO_NOTHING, db_column="ContentTypeID", related_name="+"
    )
    object_id = models.UUIDField(db_column="ObjectUUID")
    #: Resolves only for models whose primary key is the UUID (HistoryModel,
    #: e.g. BenefitPlan). Use get_element(), which works for every registered
    #: model, including those with an integer key and a uuid column (Product).
    element = GenericForeignKey("content_type", "object_id")

    #: core's object cache rebuilds an instance from its field values, and a
    #: GenericForeignKey there resets content_type and object_id to None.
    USE_CACHE = False

    class Meta:
        db_table = "tblProgramLink"
        indexes = [
            models.Index(
                fields=["content_type", "object_id"], name="program_link_element_idx"
            ),
            models.Index(
                fields=["program", "content_type"], name="program_link_type_idx"
            ),
        ]
        constraints = [
            # At most one open link between a program and an element. Ended
            # (date_valid_to set) and deleted links stay as history.
            models.UniqueConstraint(
                fields=["program", "content_type", "object_id"],
                condition=Q(is_deleted=False, date_valid_to__isnull=True),
                name="program_link_unique_open",
            ),
        ]

    @classmethod
    def active_q(cls, prefix="", at=None):
        """``Q`` selecting the links active at ``at`` (default: now)."""
        at = at or django_tz.now()
        return Q(**{f"{prefix}is_deleted": False}) & Q(
            **{f"{prefix}date_valid_from__lte": at}
        ) & (
            Q(**{f"{prefix}date_valid_to__isnull": True})
            | Q(**{f"{prefix}date_valid_to__gt": at})
        )

    @classmethod
    def get_queryset(cls, queryset, user=None, **rows):
        """
        The links ``user`` may see: those whose element ``user`` may read.

        Seeing a program must not expose the elements under it, so each link
        is filtered through its element model's own ``get_queryset``. A link
        to a model that is not registered (any more) is hidden: fail closed.
        """
        from program.registry import visible_links_q

        queryset = super().get_queryset(queryset, user, **rows) if rows else \
            super().get_queryset(queryset, user)
        user = cls.scoping_user(user)
        if user is None or getattr(user, "is_anonymous", True):
            return queryset.none()
        return queryset.filter(visible_links_q(user))

    def get_element(self):
        """The linked element, or None when it is gone or its model is not registered."""
        from program.registry import get_entry

        entry = get_entry(self.content_type)
        return entry.get_element(self.object_id) if entry else None

    def __str__(self):
        return f"{self.program_id}:{self.content_type_id}:{self.object_id}"
