import uuid
from unittest import mock, skipUnless

from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone

from core.models import Language
from core.test_helpers import create_test_interactive_user, create_test_role
from program import registry, signals
from program.models import ProgramLink
from program.services import (
    ProgramLinkService,
    elements_of,
    links_of_element,
    programs_filter,
)
from program.test_helpers import create_test_program_link
from program.uba import add_program_member
from program.tests.helpers import (
    PRODUCT_INSTALLED,
    SOCIAL_PROTECTION_INSTALLED,
    admin_user,
    benefit_plan,
    product,
    programs,
)


def _product_entry():
    return registry.get_entry("product.product")


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class ProgramLinkModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user()
        cls.program_a, cls.program_b = programs()
        cls.product = product()

    def test_indexes_declared(self):
        index_fields = {tuple(index.fields) for index in ProgramLink._meta.indexes}
        self.assertIn(("content_type", "object_id"), index_fields)
        self.assertIn(("program", "content_type"), index_fields)

    def test_object_id_is_a_uuid_column(self):
        field = ProgramLink._meta.get_field("object_id")
        self.assertEqual(field.get_internal_type(), "UUIDField")

    def test_generic_foreign_key_resolves_by_uuid_for_uuid_pk_models(self):
        # Product has an integer pk: the GenericForeignKey cannot resolve it,
        # which is why reads go through program.registry and elements_of.
        link = create_test_program_link(self.program_a, self.product, self.user)
        self.assertEqual(link.object_id, uuid.UUID(str(self.product.uuid)))

    def test_one_open_link_per_program_and_element(self):
        create_test_program_link(self.program_a, self.product, self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            create_test_program_link(self.program_a, self.product, self.user)

    def test_ended_link_does_not_block_a_new_one(self):
        link = create_test_program_link(self.program_a, self.product, self.user)
        link.date_valid_to = timezone.now()
        link.save(user=self.user)
        create_test_program_link(self.program_a, self.product, self.user)
        self.assertEqual(
            ProgramLink.objects.filter(program=self.program_a, object_id=link.object_id).count(), 2
        )


class RegistryTest(TestCase):
    def test_only_registered_types_are_linkable(self):
        self.assertIsNone(registry.get_entry(Language))
        result = ProgramLinkService(admin_user()).create(
            {"program_id": programs(1)[0].pk, "content_type": "core.language", "object_id": uuid.uuid4()}
        )
        self.assertFalse(result["success"])

    def test_max_programs_must_be_positive(self):
        with self.assertRaises(ValueError):
            registry.register_linkable(Language, max_programs=0)

    def test_model_without_uuid_needs_uuid_field(self):
        with self.assertRaises(ValueError):
            registry.register_linkable(Language)
        self.assertIsNone(registry.get_entry(Language))

    def test_register_and_unregister(self):
        entry = registry.register_linkable(Language, uuid_field="code", right=["1"])
        try:
            self.assertIs(registry.get_entry("core.language"), entry)
            self.assertEqual(entry.rights(), ["1"])
            self.assertEqual(entry.mutation_module, "core")
        finally:
            registry.unregister_linkable(Language)
        self.assertIsNone(registry.get_entry(Language))

    @skipUnless(PRODUCT_INSTALLED, "needs the product module")
    def test_product_registered_with_its_text_uuid(self):
        entry = _product_entry()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.uuid_field, "uuid")
        self.assertTrue(entry.uuid_is_text)
        self.assertEqual(entry.max_programs, 1)
        self.assertIn("UpdateProductMutation", entry.mutations)
        self.assertTrue(entry.rights())

    @skipUnless(SOCIAL_PROTECTION_INSTALLED, "needs the social_protection module")
    def test_benefit_plan_registered_with_its_uuid_pk(self):
        entry = registry.get_entry("social_protection.benefitplan")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.uuid_field, "id")
        self.assertFalse(entry.uuid_is_text)
        self.assertEqual(entry.mutation_module, "social_protection")

    @skipUnless(PRODUCT_INSTALLED, "needs the product module")
    def test_resolve_content_type(self):
        entry = _product_entry()
        self.assertIs(registry.resolve_content_type("product.product"), entry)
        self.assertIs(registry.resolve_content_type("product"), entry)
        self.assertIs(registry.resolve_content_type(str(entry.content_type.id)), entry)
        self.assertIsNone(registry.resolve_content_type("core.language"))


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class ProgramLinkServiceTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user()
        cls.program_a, cls.program_b = programs()
        cls.product = product()
        cls.product_uuid = uuid.UUID(str(cls.product.uuid))

    def setUp(self):
        self.service = ProgramLinkService(self.user)

    def _create(self, program, **extra):
        return self.service.create({
            "program_id": program.pk,
            "content_type": "product.product",
            "object_id": self.product_uuid,
            **extra,
        })

    def test_create(self):
        result = self._create(self.program_a)
        self.assertTrue(result["success"], result)
        link = ProgramLink.objects.get(id=result["data"]["id"])
        self.assertEqual(link.program, self.program_a)
        self.assertEqual(link.content_type, ContentType.objects.get_for_model(type(self.product)))

    def test_element_must_exist(self):
        result = self.service.create({
            "program_id": self.program_a.pk, "content_type": "product.product", "object_id": uuid.uuid4(),
        })
        self.assertFalse(result["success"])

    def test_program_must_exist(self):
        result = self.service.create({
            "program_id": 999999, "content_type": "product.product", "object_id": self.product_uuid,
        })
        self.assertFalse(result["success"])

    def test_duplicate_refused(self):
        self.assertTrue(self._create(self.program_a)["success"])
        self.assertFalse(self._create(self.program_a)["success"])

    def test_max_programs(self):
        # Product is registered with max_programs=1.
        self.assertTrue(self._create(self.program_a)["success"])
        result = self._create(self.program_b)
        self.assertFalse(result["success"])
        self.assertEqual(links_of_element(_product_entry(), self.product_uuid).count(), 1)

    def test_max_programs_counts_only_open_links(self):
        link_id = self._create(self.program_a)["data"]["id"]
        self.assertTrue(self.service.update({"id": link_id, "date_valid_to": timezone.now()})["success"])
        self.assertTrue(self._create(self.program_b)["success"])

    def test_reopening_respects_max_programs(self):
        link_id = self._create(self.program_a)["data"]["id"]
        self.service.update({"id": link_id, "date_valid_to": timezone.now()})
        self.assertTrue(self._create(self.program_b)["success"])
        self.assertFalse(self.service.update({"id": link_id, "date_valid_to": None})["success"])

    def test_validity_dates(self):
        result = self._create(self.program_a, date_valid_from="2026-02-01", date_valid_to="2026-01-01")
        self.assertFalse(result["success"])

    def test_delete(self):
        link_id = self._create(self.program_a)["data"]["id"]
        self.assertTrue(self.service.delete({"id": link_id})["success"])
        self.assertTrue(ProgramLink.objects.get(id=link_id).is_deleted)

    def test_rights(self):
        no_right = create_test_interactive_user(
            username="ProgramLinkNoRight", password="Str0ng!Passw0rd#",
            roles=[create_test_role(name="ProgramLinkNoRightRole").id],
        )
        result = ProgramLinkService(no_right).create({
            "program_id": self.program_a.pk, "content_type": "product.product",
            "object_id": self.product_uuid,
        })
        self.assertFalse(result["success"])
        self.assertFalse(ProgramLink.objects.exists())

    def test_link_right_alone_is_not_enough(self):
        # The element's own right (product update) is required too.
        link_only = create_test_interactive_user(
            username="ProgramLinkOnly", password="Str0ng!Passw0rd#",
            roles=[create_test_role(
                ["gql_mutation_create_program_links_perms"], name="ProgramLinkOnlyRole"
            ).id],
        )
        result = ProgramLinkService(link_only).create({
            "program_id": self.program_a.pk, "content_type": "product.product",
            "object_id": self.product_uuid,
        })
        self.assertFalse(result["success"])

    def test_set_programs_is_idempotent_and_ends_removed_links(self):
        entry = _product_entry()
        self.service.set_programs(entry, self.product_uuid, [self.program_a.pk])
        self.service.set_programs(entry, self.product_uuid, [self.program_a.pk])
        self.assertEqual(links_of_element(entry, self.product_uuid).count(), 1)
        self.service.set_programs(entry, self.product_uuid, [self.program_b.pk])
        self.assertEqual(
            list(links_of_element(entry, self.product_uuid).values_list("program_id", flat=True)),
            [self.program_b.pk],
        )
        self.service.set_programs(entry, self.product_uuid, [])
        self.assertFalse(links_of_element(entry, self.product_uuid).exists())
        self.assertEqual(ProgramLink.objects.filter(object_id=self.product_uuid).count(), 2)


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class ProductUuidCastTest(TestCase):
    """Product.uuid is a varchar(36); ProgramLink.object_id is a uuid."""

    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user()
        cls.program_a, cls.program_b = programs()
        cls.product = product()
        cls.other_product = product("PLTOTH")

    def test_elements_of_joins_through_a_cast(self):
        create_test_program_link(self.program_a, self.product, self.user)
        create_test_program_link(self.program_b, self.other_product, self.user)
        found = list(elements_of(self.program_a, type(self.product), self.user))
        self.assertEqual([p.id for p in found], [self.product.id])

    def test_upper_case_uuid_still_matches(self):
        # Legacy rows (MS SQL migrations) may hold the UUID in upper case.
        create_test_program_link(self.program_a, self.product, self.user)
        type(self.product).objects.filter(id=self.product.id).update(
            uuid=str(self.product.uuid).upper()
        )
        found = list(elements_of(self.program_a, type(self.product), self.user))
        self.assertEqual([p.id for p in found], [self.product.id])

    def test_sql_casts_the_product_side(self):
        if connection.vendor != "postgresql":
            self.skipTest("the cast is PostgreSQL specific")
        create_test_program_link(self.program_a, self.product, self.user)
        sql = str(elements_of(self.program_a, type(self.product), self.user).query)
        self.assertIn('"ProdUUID")::uuid', sql)

    def test_programs_filter(self):
        add_program_member(self.program_a, self.user)
        create_test_program_link(self.program_a, self.product, self.user)
        create_test_program_link(self.program_b, self.other_product, self.user)
        model = type(self.product)
        found = programs_filter(model.objects.filter(validity_to__isnull=True), self.user)
        self.assertEqual([p.id for p in found], [self.product.id])


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class RowSecurityTest(TestCase):
    """elements_of and ProgramLink.get_queryset apply the element model's row security."""

    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user()
        cls.program = programs(1)[0]
        cls.visible = product("PLTVIS")
        cls.hidden = product("PLTHID")
        create_test_program_link(cls.program, cls.visible, cls.user)
        create_test_program_link(cls.program, cls.hidden, cls.user)

    def _hide(self):
        hidden_id = self.hidden.id
        calls = []

        def get_queryset(cls, queryset, user=None, **kwargs):
            calls.append(user)
            return queryset.exclude(id=hidden_id)

        return mock.patch.object(type(self.visible), "get_queryset", classmethod(get_queryset)), calls

    def test_elements_of_applies_the_element_row_security(self):
        patcher, calls = self._hide()
        with patcher:
            found = list(elements_of(self.program, type(self.visible), self.user))
        self.assertEqual([p.id for p in found], [self.visible.id])
        self.assertEqual(calls, [self.user])

    def test_program_links_hide_unreadable_elements(self):
        patcher, _ = self._hide()
        with patcher:
            visible = ProgramLink.get_queryset(ProgramLink.objects.all(), self.user)
            self.assertEqual(
                list(visible.values_list("object_id", flat=True)),
                [uuid.UUID(str(self.visible.uuid))],
            )

    def test_links_to_unregistered_types_are_hidden(self):
        language_type = ContentType.objects.get_for_model(Language)
        ProgramLink(
            program=self.program, content_type=language_type, object_id=uuid.uuid4()
        ).save(user=self.user)
        visible = ProgramLink.get_queryset(ProgramLink.objects.all(), self.user)
        self.assertFalse(visible.filter(content_type=language_type).exists())

    def test_anonymous_sees_nothing(self):
        from django.contrib.auth.models import AnonymousUser

        self.assertFalse(ProgramLink.get_queryset(ProgramLink.objects.all(), AnonymousUser()).exists())


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class MutationSignalTest(TestCase):
    """Linking from the domain mutations, without the domain module knowing."""

    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user()
        cls.program_a, cls.program_b = programs()
        cls.product = product()
        cls.product_uuid = uuid.UUID(str(cls.product.uuid))

    def setUp(self):
        signals._applied.clear()

    def _kwargs(self, data, mutation_class="UpdateProductMutation", **extra):
        return {
            "user": self.user,
            "mutation_module": "product",
            "mutation_class": mutation_class,
            "mutation_log_id": extra.pop("mutation_log_id", uuid.uuid4()),
            "data": data,
            **extra,
        }

    def test_extract_program_ids(self):
        self.assertEqual(signals.extract_program_ids({}), (False, []))
        self.assertEqual(
            signals.extract_program_ids({"mutation_extensions": {"program_id": 3}}), (True, [3])
        )
        self.assertEqual(
            signals.extract_program_ids({"json_ext": '{"programIds": [1, 2]}'}), (True, [1, 2])
        )
        self.assertEqual(
            signals.extract_program_ids({"json_ext": {"programId": None}}), (True, [])
        )

    def test_after_mutation_links_the_updated_element(self):
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        signals.on_mutation_after(None, **self._kwargs(data, error_messages=None))
        links = links_of_element(_product_entry(), self.product_uuid)
        self.assertEqual(list(links.values_list("program_id", flat=True)), [self.program_a.pk])

    def test_failed_mutation_links_nothing(self):
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        signals.on_mutation_after(None, **self._kwargs(data, error_messages=[{"message": "x"}]))
        self.assertFalse(ProgramLink.objects.exists())

    def test_other_mutations_are_ignored(self):
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        signals.on_mutation_after(
            None, **self._kwargs(data, mutation_class="DuplicateProductMutation", error_messages=None)
        )
        self.assertFalse(ProgramLink.objects.exists())

    def test_created_element_found_through_the_mutation_log(self):
        from core.models import MutationLog
        from product.models import ProductMutation

        log = MutationLog.objects.create(json_content="{}", user=self.user, client_mutation_id="plt-1")
        ProductMutation.object_mutated(self.user, mutation_log_id=log.id, product=self.product)
        data = {"mutation_extensions": {"program_ids": [self.program_a.pk]}}
        signals.on_mutation_after(None, **self._kwargs(
            data, mutation_class="CreateProductMutation", mutation_log_id=log.id, error_messages=None
        ))
        self.assertTrue(links_of_element(_product_entry(), self.product_uuid).exists())

    def test_validate_refuses_beyond_max_programs(self):
        data = {"uuid": str(self.product.uuid),
                "mutation_extensions": {"program_ids": [self.program_a.pk, self.program_b.pk]}}
        errors = signals.on_mutation_validate(None, **self._kwargs(data))
        self.assertEqual(len(errors), 1)

    def test_validate_refuses_unknown_program(self):
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": 999999}}
        self.assertTrue(signals.on_mutation_validate(None, **self._kwargs(data)))

    def test_validate_accepts(self):
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        self.assertEqual(signals.on_mutation_validate(None, **self._kwargs(data)), [])

    def test_async_path_links_on_commit_once(self):
        # Older cores: the Celery worker sends before_mutating but never
        # after_mutating. Since openimis-be-core_py#524 it sends both, like the
        # synchronous path: either way the link is written once.
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        kwargs = self._kwargs(data)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            signals.on_mutation_before(None, **kwargs)
        self.assertEqual(len(callbacks), 1)
        # A synchronous mutation sends both: the second call is a no-op.
        signals.on_mutation_after(None, error_messages=None, **kwargs)
        self.assertEqual(ProgramLink.objects.count(), 1)

    def test_after_mutating_in_another_process_does_not_duplicate_the_link(self):
        # The in-process guard (_applied) is lost between processes; set_programs
        # itself keeps the call idempotent.
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        kwargs = self._kwargs(data)
        with self.captureOnCommitCallbacks(execute=True):
            signals.on_mutation_before(None, **kwargs)
        signals._applied.clear()
        signals.on_mutation_after(None, error_messages=None, **kwargs)
        self.assertEqual(ProgramLink.objects.count(), 1)

    def test_rolled_back_mutation_links_nothing(self):
        data = {"uuid": str(self.product.uuid), "mutation_extensions": {"program_id": self.program_a.pk}}
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            try:
                with transaction.atomic():
                    signals.on_mutation_before(None, **self._kwargs(data))
                    raise RuntimeError("mutation failed")
            except RuntimeError:
                pass
        self.assertEqual(callbacks, [])
        self.assertFalse(ProgramLink.objects.exists())


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class CleanupTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user()
        cls.program = programs(1)[0]

    def test_deleted_product_ends_its_links(self):
        prod = product("PLTDEL")
        create_test_program_link(self.program, prod, self.user)
        entry = _product_entry()
        prod_uuid = uuid.UUID(str(prod.uuid))
        prod.delete_history()
        self.assertFalse(links_of_element(entry, prod_uuid).exists())
        self.assertIsNotNone(ProgramLink.objects.get(object_id=prod_uuid).date_valid_to)

    def test_updated_product_keeps_its_links(self):
        prod = product("PLTUPD")
        create_test_program_link(self.program, prod, self.user)
        prod.save_history()
        prod.name = "renamed"
        prod.save()
        self.assertTrue(links_of_element(_product_entry(), uuid.UUID(str(prod.uuid))).exists())

    @skipUnless(SOCIAL_PROTECTION_INSTALLED, "needs the social_protection module")
    def test_soft_deleted_benefit_plan_ends_its_links(self):
        plan = benefit_plan(self.user.username)
        create_test_program_link(self.program, plan, self.user)
        entry = registry.get_entry(type(plan))
        self.assertTrue(links_of_element(entry, plan.id).exists())
        plan.delete(user=self.user)
        self.assertFalse(links_of_element(entry, plan.id).exists())


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class GetElementTest(TestCase):
    def test_get_element_resolves_an_integer_pk_model(self):
        user = admin_user()
        prod = product("PLTGET")
        link = create_test_program_link(programs(1, prefix="PLE")[0], prod, user)
        self.assertEqual(ProgramLink.objects.get(id=link.id).get_element().id, prod.id)
