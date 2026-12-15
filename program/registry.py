"""
Which domain models may be attached to a program, and how.

The program module stays domain-neutral: it imports no domain module. A domain
model becomes linkable by being registered here, either by the module that
owns it or, for the openIMIS reference modules, by ``ProgramConfig.ready()``
when that module is installed (see ``register_default_linkables``).
"""
import logging
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Union

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import connection, models
from django.db.models import Q
from django.db.models.functions import Cast

logger = logging.getLogger(__name__)

#: A right: a list of openIMIS right ids, or a callable returning one. A
#: callable is read when the check runs, so a value configured in
#: ModuleConfiguration (only loaded in AppConfig.ready()) is honoured.
Right = Union[Iterable[str], Callable[[], Iterable[str]], None]


@dataclass
class LinkableEntry:
    model: type
    #: How many programs one element may belong to at a time. None: no limit.
    max_programs: Optional[int] = None
    #: The right a user needs on the element to link or unlink it.
    right: Right = None
    #: The model field holding the element UUID.
    uuid_field: str = "id"
    #: Mutation classes (by name) of the owning module that create or update
    #: an element and may carry program ids for it.
    mutations: frozenset = field(default_factory=frozenset)
    #: The ``_mutation_module`` of those mutations; the app label by default.
    mutation_module: Optional[str] = None

    @property
    def label(self):
        return self.model._meta.label_lower

    @property
    def content_type(self):
        return ContentType.objects.get_for_model(self.model)

    @property
    def uuid_is_text(self):
        """True when the UUID is stored as text (e.g. Product.uuid, a CharField)."""
        return not isinstance(self.model._meta.get_field(self.uuid_field), models.UUIDField)

    def rights(self):
        right = self.right() if callable(self.right) else self.right
        return list(right or [])

    def uuid_expression(self):
        """
        The element UUID as a ``uuid`` SQL expression.

        ``ProgramLink.object_id`` is a ``uuid`` column. When the element keeps
        its UUID in a text column, comparing the two needs a cast on the
        element side: PostgreSQL has no implicit ``uuid = varchar`` operator,
        and casting the element side (rather than the link side to text) also
        matches a UUID stored in upper case, as legacy MS SQL data sometimes is.
        """
        if self.uuid_is_text:
            return Cast(self.uuid_field, output_field=models.UUIDField())
        return models.F(self.uuid_field)

    def live_queryset(self):
        """Current rows of the element model: no history copy, nothing deleted."""
        queryset = self.model.objects.all()
        live_rows_q = getattr(self.model, "live_rows_q", None)
        if callable(live_rows_q):
            queryset = queryset.filter(live_rows_q())
        return queryset

    def filter_by_uuids(self, queryset, uuids):
        """Narrow ``queryset`` (of the element model) to these UUIDs.

        ``uuids`` may be a list or a queryset of ``uuid`` values (a subquery).
        """
        if not self.uuid_is_text:
            return queryset.filter(**{f"{self.uuid_field}__in": uuids})
        if connection.vendor == "postgresql":
            return queryset.annotate(_program_element_uuid=self.uuid_expression()).filter(
                _program_element_uuid__in=uuids
            )
        # Other back ends (MS SQL) store a UUIDField as text without dashes, so
        # a cast of the text column would not compare equal. The linked sets
        # are small: compare in Python-built lists, in both letter cases.
        values = [str(value) for value in uuids]
        values = values + [value.upper() for value in values]
        return queryset.filter(**{f"{self.uuid_field}__in": values})

    def uuids_of(self, queryset):
        """The UUIDs of the rows of ``queryset``, as a ``uuid`` subquery when possible."""
        if not self.uuid_is_text:
            return queryset.values(self.uuid_field)
        if connection.vendor == "postgresql":
            return queryset.annotate(_program_element_uuid=self.uuid_expression()).values(
                "_program_element_uuid"
            )
        return [_to_uuid(value) for value in queryset.values_list(self.uuid_field, flat=True)]

    def get_element(self, element_uuid, queryset=None):
        queryset = self.live_queryset() if queryset is None else queryset
        return self.filter_by_uuids(queryset, [element_uuid]).first()

    def element_uuid(self, instance):
        return _to_uuid(getattr(instance, self.uuid_field))


_registry = {}


def _to_uuid(value):
    import uuid

    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def _default_uuid_field(model):
    """``uuid`` when it is a real column (Product), else the primary key."""
    try:
        model._meta.get_field("uuid")
        return "uuid"
    except Exception:
        pk = model._meta.pk
        if not isinstance(pk, models.UUIDField):
            raise ValueError(
                f"{model._meta.label} has neither a uuid column nor a UUID primary key: "
                "pass uuid_field to register_linkable"
            )
        return pk.name


def register_linkable(
    model,
    max_programs=None,
    right=None,
    *,
    uuid_field=None,
    mutations=(),
    mutation_module=None,
):
    """
    Allow ``model`` to be attached to programs.

    :param model: the model class, or its label (``"product.Product"``).
    :param max_programs: how many programs one element may belong to at a
        time; None for no limit.
    :param right: the right needed on the element to link or unlink it: a
        list of right ids, or a callable returning one (read at check time).
    :param uuid_field: the field holding the element UUID; ``uuid`` when the
        model has such a column, else the primary key, which must be a UUID.
    :param mutations: names of the owning module's create/update mutations
        whose input may carry program ids (see ``program.signals``).
    :param mutation_module: the ``_mutation_module`` of those mutations;
        defaults to the model's app label.
    """
    if isinstance(model, str):
        model = apps.get_model(model)
    if max_programs is not None and max_programs < 1:
        raise ValueError("max_programs must be None or at least 1")
    entry = LinkableEntry(
        model=model,
        max_programs=max_programs,
        right=right,
        uuid_field=uuid_field or _default_uuid_field(model),
        mutations=frozenset(mutations),
        mutation_module=mutation_module or model._meta.app_label,
    )
    _registry[entry.label] = entry
    from program.signals import connect_element_cleanup

    connect_element_cleanup(model)
    return entry


def unregister_linkable(model):
    """Remove a registration. Mostly for tests."""
    label = model if isinstance(model, str) else model._meta.label_lower
    entry = _registry.pop(label.lower(), None)
    if entry is not None:
        from program.signals import disconnect_element_cleanup

        disconnect_element_cleanup(entry.model)
    return entry


def get_entry(model_or_label) -> Optional[LinkableEntry]:
    """The registration of a model, a label (``app.model``) or a ContentType."""
    if isinstance(model_or_label, ContentType):
        model_or_label = f"{model_or_label.app_label}.{model_or_label.model}"
    if isinstance(model_or_label, str):
        return _registry.get(model_or_label.lower())
    return _registry.get(model_or_label._meta.label_lower)


def entries():
    return list(_registry.values())


def resolve_content_type(value) -> Optional[LinkableEntry]:
    """
    The registration designated by a GraphQL ``contentType`` argument: a
    content type id, an ``app_label.model`` label, or a bare model name when
    it is unambiguous among the registered models.
    """
    if value is None or value == "":
        return None
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        content_type = ContentType.objects.filter(id=int(value)).first()
        return get_entry(content_type) if content_type else None
    entry = get_entry(value)
    if entry:
        return entry
    matches = [e for e in _registry.values() if e.model._meta.model_name == value.lower()]
    return matches[0] if len(matches) == 1 else None


def visible_links_q(user, prefix=""):
    """
    ``Q`` over ProgramLink keeping the links whose element ``user`` may read,
    per the element model's own ``get_queryset``. Links to unregistered
    models are excluded.
    """
    condition = Q(pk__in=[])
    for entry in _registry.values():
        readable = entry.model.get_queryset(entry.live_queryset(), user)
        condition |= Q(
            **{
                f"{prefix}content_type": entry.content_type,
                f"{prefix}object_id__in": entry.uuids_of(readable),
            }
        )
    return condition


def register_default_linkables():
    """
    Register the openIMIS reference models, each only when its module is
    installed, so that program never fails to import without them.
    """
    if apps.is_installed("product"):
        def product_right():
            from product.apps import ProductConfig

            return ProductConfig.gql_mutation_products_edit_perms

        register_linkable(
            "product.Product",
            max_programs=1,
            right=product_right,
            mutations=("CreateProductMutation", "UpdateProductMutation"),
        )
    if apps.is_installed("social_protection"):
        def benefit_plan_right():
            from social_protection.apps import SocialProtectionConfig

            return SocialProtectionConfig.gql_benefit_plan_update_perms

        register_linkable(
            "social_protection.BenefitPlan",
            max_programs=1,
            right=benefit_plan_right,
            mutations=("CreateBenefitPlanMutation", "UpdateBenefitPlanMutation"),
        )
