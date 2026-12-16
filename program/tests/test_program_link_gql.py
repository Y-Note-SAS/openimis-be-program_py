import json
import uuid
from unittest import mock, skipUnless

from core.models.openimis_graphql_test_case import BaseTestContext, openIMISGraphQLTestCase
from core.test_helpers import create_test_interactive_user, create_test_role
from program import registry
from program.models import ProgramLink
from program.services import links_of_element
from program.test_helpers import create_test_program_link
from program.tests.helpers import (
    PRODUCT_INSTALLED,
    SOCIAL_PROTECTION_INSTALLED,
    admin_user,
    product,
    programs,
)

PROGRAM_LINKS_QUERY = """
query ($program: Int, $contentType: String) {
  programLinks(program: $program, contentType: $contentType) {
    totalCount
    edges { node { id objectId contentType contentTypeName contentTypeLabel program { idProgram } } }
  }
}
"""


class _GQLTestCase(openIMISGraphQLTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user("ProgramLinkGqlAdmin")
        cls.token = BaseTestContext(user=cls.user).get_jwt()
        cls.program_a, cls.program_b = programs(prefix="PLG")

    def _query(self, query, variables, token=None):
        response = self.query(
            query,
            variables=variables,
            headers={"HTTP_AUTHORIZATION": f"Bearer {token or self.token}"},
        )
        return json.loads(response.content)

    def _mutate(self, query, variables, token=None):
        response = self.query(
            query,
            variables=variables,
            headers={"HTTP_AUTHORIZATION": f"Bearer {token or self.token}"},
        )
        self.assertResponseNoErrors(response)
        content = json.loads(response.content)
        mutation = list(content["data"].keys())[0]
        return self.get_mutation_result(
            content["data"][mutation]["internalId"], token or self.token, internal=True,
            allow_exceptions=False,
        )

    @staticmethod
    def _log_error(result):
        return result["data"]["mutationLogs"]["edges"][0]["node"]["error"]


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class ProgramLinksQueryTest(_GQLTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.visible = product("PLGVIS")
        cls.hidden = product("PLGHID")
        create_test_program_link(cls.program_a, cls.visible, cls.user)
        create_test_program_link(cls.program_a, cls.hidden, cls.user)

    def test_lists_content_type_and_object_id(self):
        content = self._query(PROGRAM_LINKS_QUERY, {"program": self.program_a.pk, "contentType": "product"})
        self.assertNotIn("errors", content)
        nodes = [e["node"] for e in content["data"]["programLinks"]["edges"]]
        self.assertEqual(len(nodes), 2)
        self.assertEqual({n["contentTypeLabel"] for n in nodes}, {"product.product"})
        self.assertEqual({n["contentTypeName"] for n in nodes}, {"product"})
        self.assertIn(str(self.visible.uuid), {n["objectId"] for n in nodes})

    def test_element_row_security_applies(self):
        hidden_id = self.hidden.id

        def get_queryset(cls, queryset, user=None, **kwargs):
            return queryset.exclude(id=hidden_id)

        with mock.patch.object(type(self.visible), "get_queryset", classmethod(get_queryset)):
            content = self._query(PROGRAM_LINKS_QUERY, {"program": self.program_a.pk})
        nodes = [e["node"] for e in content["data"]["programLinks"]["edges"]]
        self.assertEqual([n["objectId"] for n in nodes], [str(self.visible.uuid)])

    def test_query_right_required(self):
        no_right = create_test_interactive_user(
            username="ProgramLinkGqlNoRight", password="Str0ng!Passw0rd#",
            roles=[create_test_role(name="ProgramLinkGqlNoRightRole").id],
        )
        token = BaseTestContext(user=no_right).get_jwt()
        content = self._query(PROGRAM_LINKS_QUERY, {"program": self.program_a.pk}, token)
        self.assertIn("errors", content)


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class ProgramLinkMutationTest(_GQLTestCase):
    CREATE = """
    mutation ($input: CreateProgramLinkMutationInput!) {
      createProgramLink(input: $input) { internalId clientMutationId }
    }"""
    DELETE = """
    mutation ($input: DeleteProgramLinkMutationInput!) {
      deleteProgramLink(input: $input) { internalId clientMutationId }
    }"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.product = product("PLGMUT")
        cls.product_uuid = uuid.UUID(str(cls.product.uuid))

    def _create(self, program):
        return self._mutate(self.CREATE, {"input": {
            "programId": program.pk,
            "contentType": "product.product",
            "objectId": str(self.product_uuid),
            "clientMutationId": str(uuid.uuid4()),
        }})

    def test_create_and_delete(self):
        result = self._create(self.program_a)
        self.assertIsNone(self._log_error(result))
        link = ProgramLink.objects.get(object_id=self.product_uuid)
        result = self._mutate(self.DELETE, {"input": {"ids": [str(link.id)], "clientMutationId": "d1"}})
        self.assertIsNone(self._log_error(result))
        link.refresh_from_db()
        self.assertTrue(link.is_deleted)

    def test_max_programs_reported_in_the_mutation_log(self):
        self._create(self.program_a)
        result = self._create(self.program_b)
        self.assertIsNotNone(self._log_error(result))
        self.assertEqual(ProgramLink.objects.filter(object_id=self.product_uuid).count(), 1)


@skipUnless(PRODUCT_INSTALLED, "needs the product module")
class ProductFormLinkTest(_GQLTestCase):
    """updateProduct links through mutationExtensions: Product's input has no jsonExt."""

    UPDATE = """
    mutation ($input: UpdateProductMutationInput!) {
      updateProduct(input: $input) { internalId clientMutationId }
    }"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.product = product("PLGFRM")

    def _update(self, extensions):
        return self._mutate(self.UPDATE, {"input": {
            "uuid": str(self.product.uuid),
            "code": self.product.code,
            "name": "Program link form test",
            "dateFrom": "2019-01-01",
            "dateTo": "2035-12-31",
            "insurancePeriod": 12,
            "clientMutationId": str(uuid.uuid4()),
            "mutationExtensions": json.dumps(extensions),
        }})

    def test_update_links_and_unlinks(self):
        entry = registry.get_entry(type(self.product))
        product_uuid = uuid.UUID(str(self.product.uuid))
        result = self._update({"programId": self.program_a.pk})
        self.assertIsNone(self._log_error(result))
        self.assertEqual(
            list(links_of_element(entry, product_uuid).values_list("program_id", flat=True)),
            [self.program_a.pk],
        )
        result = self._update({"programId": None})
        self.assertIsNone(self._log_error(result))
        self.assertFalse(links_of_element(entry, product_uuid).exists())

    def test_refused_link_refuses_the_mutation(self):
        result = self._update({"programIds": [self.program_a.pk, self.program_b.pk]})
        self.assertIsNotNone(self._log_error(result))
        self.assertFalse(ProgramLink.objects.exists())


@skipUnless(SOCIAL_PROTECTION_INSTALLED, "needs the social_protection module")
class BenefitPlanFormLinkTest(_GQLTestCase):
    """createBenefitPlan links through jsonExt, the element found via its mutation log."""

    CREATE = """
    mutation ($input: CreateBenefitPlanMutationInput!) {
      createBenefitPlan(input: $input) { internalId clientMutationId }
    }"""

    def test_create_links_the_new_plan(self):
        from social_protection.models import BenefitPlan

        result = self._mutate(self.CREATE, {"input": {
            "code": "PLGBP1",
            "name": "Program link benefit plan",
            "type": "INDIVIDUAL",
            "dateValidFrom": "2026-01-01",
            "dateValidTo": "2026-12-31",
            "maxBeneficiaries": 0,
            "jsonExt": json.dumps({"programId": self.program_a.pk}),
            "clientMutationId": str(uuid.uuid4()),
        }})
        self.assertIsNone(self._log_error(result))
        plan = BenefitPlan.objects.get(code="PLGBP1", is_deleted=False)
        entry = registry.get_entry(BenefitPlan)
        self.assertEqual(
            list(links_of_element(entry, plan.id).values_list("program_id", flat=True)),
            [self.program_a.pk],
        )
