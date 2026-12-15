"""
Linking domain elements to programs without changing the domain modules.

1. From the domain forms. A create/update mutation of a registered model may
   carry program ids, read from (in this order):

   - ``mutationExtensions`` - present on every OpenIMISMutation input, meant
     for signal receivers and never passed to the mutation itself:
     ``{"programId": 1}`` or ``{"programIds": [1, 2]}``;
   - ``jsonExt``, for the inputs that have one (BenefitPlan does, Product
     does not): the same keys.

   A key present with ``null`` or ``[]`` removes the element from its
   programs; no key leaves its programs alone.

   The ids are checked on core's *validate* signal, so a refused link refuses
   the whole mutation before anything is written. The links are written once
   the mutation succeeded:

   - in the request, on the *after mutating* signal;
   - in the Celery worker (``core.async_mutations``, on by default in PROD),
     which never sends *after mutating*: a *before mutating* receiver
     registers a ``transaction.on_commit`` callback, run once the mutation's
     transaction committed, and discarded if it rolled back.

   Both paths go through ``_apply_once``, so a synchronous mutation, which
   sends both, links once.

2. Cleanup. When a linked element is deleted (``is_deleted`` for a
   HistoryModel, ``validity_to`` on the current row of a VersionedModel, or a
   hard delete), its links are ended.
"""
import json
import logging
import uuid
from collections import OrderedDict

from django.db import transaction
from django.db.models.signals import post_delete, post_save

from program import registry

logger = logging.getLogger(__name__)

_SINGLE_KEYS = ("program_id", "programId")
_LIST_KEYS = ("program_ids", "programIds")

#: Mutation log ids already linked in this process, so that the on_commit
#: callback and the after mutating signal of one mutation link only once.
_applied = OrderedDict()
_APPLIED_MAX = 1000


# --- reading the mutation input ----------------------------------------------
def _as_dict(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def extract_program_ids(data):
    """
    ``(present, ids)``: whether the input carries program ids, and which.
    """
    for source in (data.get("mutation_extensions"), data.get("json_ext"), data.get("jsonExt")):
        source = _as_dict(source)
        if not source:
            continue
        for key in _LIST_KEYS:
            if key in source:
                return True, [v for v in (source[key] or []) if v not in (None, "")]
        for key in _SINGLE_KEYS:
            if key in source:
                value = source[key]
                return True, [] if value in (None, "") else [value]
    return False, []


def _to_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def element_uuid_from_input(entry, data):
    """The element UUID an update mutation carries (``uuid``, else ``id``)."""
    for key in ("uuid", "id"):
        value = _to_uuid(data.get(key))
        if value:
            return value
    return None


def element_from_mutation_log(entry, mutation_log_id):
    """
    The element a mutation created, found through the module's
    ``xxxMutation`` link table (``ObjectMutation``) to MutationLog.
    """
    from core.models import MutationLog

    for relation in MutationLog._meta.related_objects:
        related_model = relation.related_model
        for field in related_model._meta.fields:
            if field.is_relation and field.related_model is entry.model:
                row = related_model.objects.filter(
                    **{relation.field.name: mutation_log_id}
                ).select_related(field.name).first()
                if row is not None:
                    return getattr(row, field.name)
    return None


def _entry_for(mutation_module, mutation_class):
    for entry in registry.entries():
        if entry.mutation_module == mutation_module and mutation_class in entry.mutations:
            return entry
    return None


# --- receivers ---------------------------------------------------------------
def on_mutation_validate(sender, **kwargs):
    """Refuse the mutation when its program ids cannot be linked."""
    from program.services import ProgramLinkService

    data = kwargs.get("data") or {}
    entry = _entry_for(kwargs.get("mutation_module"), kwargs.get("mutation_class"))
    if entry is None:
        return []
    present, program_ids = extract_program_ids(data)
    if not present:
        return []
    try:
        ProgramLinkService(kwargs.get("user")).validate_set_programs(
            entry, program_ids, element_uuid_from_input(entry, data)
        )
    except Exception as exc:
        logger.info("Program link refused for %s: %s", kwargs.get("mutation_class"), exc)
        return [{"message": str(getattr(exc, "message", exc)), "detail": type(exc).__name__}]
    return []


def on_mutation_before(sender, **kwargs):
    """Link once the mutation's transaction committed (the async worker path)."""
    entry = _entry_for(kwargs.get("mutation_module"), kwargs.get("mutation_class"))
    if entry is None:
        return []
    data = kwargs.get("data") or {}
    present, _ = extract_program_ids(data)
    if not present:
        return []
    user = kwargs.get("user")
    mutation_log_id = kwargs.get("mutation_log_id")
    transaction.on_commit(lambda: _apply_once(entry, data, user, mutation_log_id))
    return []


def on_mutation_after(sender, **kwargs):
    """Link after a successful mutation (the request path)."""
    if kwargs.get("error_messages"):
        return []
    entry = _entry_for(kwargs.get("mutation_module"), kwargs.get("mutation_class"))
    if entry is None:
        return []
    _apply_once(entry, kwargs.get("data") or {}, kwargs.get("user"), kwargs.get("mutation_log_id"))
    return []


def _apply_once(entry, data, user, mutation_log_id):
    if mutation_log_id is not None and str(mutation_log_id) in _applied:
        return
    present, program_ids = extract_program_ids(data)
    if not present:
        return
    from program.services import ProgramLinkService

    try:
        element_uuid = element_uuid_from_input(entry, data)
        if element_uuid is None and mutation_log_id is not None:
            element = element_from_mutation_log(entry, mutation_log_id)
            element_uuid = entry.element_uuid(element) if element is not None else None
        if element_uuid is None:
            logger.error(
                "Program link: no %s found for mutation %s", entry.label, mutation_log_id
            )
            return
        with transaction.atomic():
            ProgramLinkService(user).set_programs(entry, element_uuid, program_ids)
        if mutation_log_id is not None:
            _applied[str(mutation_log_id)] = True
            while len(_applied) > _APPLIED_MAX:
                _applied.popitem(last=False)
    except Exception:
        # The mutation itself succeeded and is committed; the link was
        # validated beforehand, so this is unexpected. Log it in full.
        logger.error(
            "Program link failed for %s, mutation %s", entry.label, mutation_log_id,
            exc_info=True,
        )


def bind_mutation_signals():
    """Connect the receivers to the mutation signals of the registered modules."""
    from core.schema import (
        signal_mutation_module_after_mutating,
        signal_mutation_module_before_mutating,
        signal_mutation_module_validate,
    )

    for module in {entry.mutation_module for entry in registry.entries()}:
        for signals, receiver in (
            (signal_mutation_module_validate, on_mutation_validate),
            (signal_mutation_module_before_mutating, on_mutation_before),
            (signal_mutation_module_after_mutating, on_mutation_after),
        ):
            signal = signals.get(module)
            if signal is None:
                logger.warning("Program link: core has no mutation signal for %s", module)
                continue
            signal.connect(receiver, dispatch_uid=f"program_link_{receiver.__name__}_{module}")


# --- cleanup -----------------------------------------------------------------
def _is_history_copy(instance):
    return getattr(instance, "legacy_id", None) is not None


def _is_deleted(instance):
    if getattr(instance, "is_deleted", False):
        return True
    # A VersionedModel (it has a legacy_id column) is deleted when its current
    # row gets a validity_to. A HistoryBusinessModel's validity_to is its
    # business end date instead, not a deletion.
    has_legacy_id = any(f.name == "legacy_id" for f in instance._meta.concrete_fields)
    return has_legacy_id and getattr(instance, "validity_to", None) is not None


def on_element_saved(sender, instance, created=False, **kwargs):
    if kwargs.get("raw") or _is_history_copy(instance) or not _is_deleted(instance):
        return
    _end_links(sender, instance)


def on_element_deleted(sender, instance, **kwargs):
    if _is_history_copy(instance):
        return
    _end_links(sender, instance)


def _end_links(sender, instance):
    from program.services import end_links_of

    entry = registry.get_entry(sender)
    if entry is None:
        return
    element_uuid = entry.element_uuid(instance)
    if element_uuid is None:
        return
    ended = end_links_of(entry, element_uuid, user=getattr(instance, "user_updated", None))
    if ended:
        logger.debug("Program link: ended %s link(s) of %s %s", ended, entry.label, element_uuid)


def connect_element_cleanup(model):
    uid = f"program_link_cleanup_{model._meta.label_lower}"
    post_save.connect(on_element_saved, sender=model, dispatch_uid=uid)
    post_delete.connect(on_element_deleted, sender=model, dispatch_uid=uid)


def disconnect_element_cleanup(model):
    uid = f"program_link_cleanup_{model._meta.label_lower}"
    post_save.disconnect(sender=model, dispatch_uid=uid)
    post_delete.disconnect(sender=model, dispatch_uid=uid)
