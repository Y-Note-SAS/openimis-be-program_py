"""Program membership from core UserBusinessAccess (link type PROGRAM).

Three paths, by what the installed core offers (program.uba): the link-type
registry, the UBA table alone (a plain link_type query), or no UBA table at all
(the deprecated Program.user).
"""
import datetime
from io import StringIO
from unittest import mock, skipUnless

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from core.test_helpers import create_test_interactive_user
from program import uba
from program.services import programs_filter, user_programs
from program.test_helpers import create_test_program_link
from program.tests.helpers import PRODUCT_INSTALLED, admin_user, product, programs
from program.uba import (
    PROGRAM_LINK_TYPE,
    add_program_member,
    register_program_link_type,
    uba_available,
    uba_program_ids,
)

REGISTRY = uba.link_type_registry() is not None


def _yesterday():
    return datetime.datetime.now() - datetime.timedelta(days=1)


def _tomorrow():
    return datetime.datetime.now() + datetime.timedelta(days=1)


@skipUnless(uba_available(), "needs a core with the UserBusinessAccess table")
class ProgramMembershipFromUbaTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_test_interactive_user(username="prg_uba_member")
        cls.other = create_test_interactive_user(username="prg_uba_other")
        cls.program_a, cls.program_b, cls.program_c = programs(3, prefix="PUB")

    def setUp(self):
        cache.clear()

    def ids(self, user=None):
        return sorted(p.pk for p in user_programs(user or self.user))

    def test_a_program_link_makes_a_member(self):
        add_program_member(self.program_a, self.user)
        self.assertEqual([self.program_a.pk], self.ids())

    def test_adding_twice_keeps_one_row(self):
        from core.models import UserBusinessAccess

        add_program_member(self.program_a, self.user)
        add_program_member(self.program_a, self.user)
        self.assertEqual(1, UserBusinessAccess.objects.filter(
            user=self.user, link_type=PROGRAM_LINK_TYPE).count())

    def test_only_valid_links_count(self):
        add_program_member(self.program_a, self.user, active=False)
        add_program_member(self.program_b, self.user, date_valid_to=_yesterday())
        add_program_member(self.program_c, self.user, date_valid_from=_tomorrow())
        self.assertEqual([], self.ids())

    def test_links_of_another_user_or_type_do_not_count(self):
        from django.contrib.contenttypes.models import ContentType
        from core.models import UserBusinessAccess

        add_program_member(self.program_a, self.other)
        UserBusinessAccess.objects.create(
            user=self.user, link_type="SOMETHING_ELSE",
            content_type=ContentType.objects.get_for_model(type(self.program_b)),
            object_id=str(self.program_b.pk))
        self.assertEqual([], self.ids())
        self.assertEqual([self.program_a.pk], self.ids(self.other))

    def test_program_user_is_ignored_when_uba_exists(self):
        self.program_a.user.add(self.user.i_user)
        self.assertEqual([], self.ids())

    def test_an_interactive_user_is_accepted_too(self):
        add_program_member(self.program_b, self.user)
        self.assertEqual([self.program_b.pk], self.ids(self.user.i_user))

    def test_an_expired_program_is_not_returned(self):
        expired = programs(1, prefix="PUX")[0]
        type(expired).objects.filter(pk=expired.pk).update(validityDateTo=_yesterday())
        add_program_member(expired, self.user)
        self.assertEqual([], self.ids())

    def test_registry_and_plain_query_agree(self):
        add_program_member(self.program_a, self.user)
        add_program_member(self.program_b, self.user, active=False)
        with mock.patch.object(uba, "link_type_registry", return_value=None):
            plain = uba_program_ids(self.user)
        self.assertEqual([self.program_a.pk], plain)
        self.assertEqual(plain, uba_program_ids(self.user))

    def test_anonymous_has_no_program(self):
        from django.contrib.auth.models import AnonymousUser

        self.assertEqual([], list(user_programs(AnonymousUser())))


class ProgramUserFallbackTest(TestCase):
    """A core without the UBA table: the deprecated Program.user is read."""

    @classmethod
    def setUpTestData(cls):
        cls.user = create_test_interactive_user(username="prg_uba_legacy")
        cls.program_a, cls.program_b = programs(2, prefix="PUL")

    def test_program_user_is_read_without_uba(self):
        with mock.patch.object(uba, "_uba_model", return_value=None):
            add_program_member(self.program_a, self.user)
            self.assertEqual([self.program_a.pk], [p.pk for p in user_programs(self.user)])
        self.assertEqual([self.user.i_user.pk], list(self.program_a.user.values_list("pk", flat=True)))


@skipUnless(REGISTRY, "needs core's UBA link-type registry (core PR 'UBA: ... link-type registry')")
class ProgramLinkTypeRegistryTest(TestCase):
    def test_program_is_registered_on_program_program(self):
        from core.uba_link_types import get_uba_link_type, is_valid_for

        self.assertTrue(register_program_link_type())
        link_type = get_uba_link_type(PROGRAM_LINK_TYPE)
        self.assertEqual(("program.program",), link_type.models)
        self.assertTrue(is_valid_for(PROGRAM_LINK_TYPE, "program.program"))
        self.assertFalse(is_valid_for(PROGRAM_LINK_TYPE, "core.user"))

    def test_the_uba_bag_grants_a_right_on_a_member_program_only(self):
        from core.test_helpers import create_test_role_with_rights

        role = create_test_role_with_rights(name="Program UBA role", uba_rights=[111002])
        user = create_test_interactive_user(
            username="prg_uba_bag", roles=[role.id], custom_props={"is_superuser": False})
        member, outsider = programs(2, prefix="PUR")
        add_program_member(member, user)
        cache.clear()
        self.assertTrue(user.has_perms(
            ["111002"], access_requirements=["program.program", member.pk, PROGRAM_LINK_TYPE]))
        self.assertFalse(user.has_perms(
            ["111002"], access_requirements=["program.program", outsider.pk, PROGRAM_LINK_TYPE]))

    def test_without_the_registry_nothing_is_registered(self):
        with mock.patch.object(uba, "link_type_registry", return_value=None):
            self.assertFalse(register_program_link_type())


@skipUnless(uba_available() and PRODUCT_INSTALLED, "needs UBA and the product module")
class ProgramsFilterFromUbaTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = admin_user("PrgUbaFilterAdmin")
        cls.program_a, cls.program_b = programs(2, prefix="PUF")
        cls.product = product("PUFPRD")
        cls.other_product = product("PUFOTH")

    def test_programs_filter_keeps_the_elements_of_member_programs(self):
        create_test_program_link(self.program_a, self.product, self.user)
        create_test_program_link(self.program_b, self.other_product, self.user)
        model = type(self.product)
        queryset = model.objects.filter(validity_to__isnull=True)
        self.assertEqual([], list(programs_filter(queryset, self.user)))
        add_program_member(self.program_a, self.user)
        self.assertEqual([self.product.id], [p.id for p in programs_filter(queryset, self.user)])


@skipUnless(uba_available(), "needs a core with the UserBusinessAccess table")
class ProgramUsersToUbaCommandTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_test_interactive_user(username="prg_uba_cmd")
        cls.program_a, cls.program_b = programs(2, prefix="PUC")
        cls.program_a.user.add(cls.user.i_user)
        cls.program_b.user.add(cls.user.i_user)

    def run_command(self, *args):
        out = StringIO()
        call_command("program_users_to_uba", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_nothing(self):
        out = self.run_command("--dry-run")
        self.assertIn("Would create 2", out)
        self.assertEqual([], uba_program_ids(self.user))

    def test_copies_and_is_idempotent(self):
        self.assertIn("Created 2", self.run_command())
        self.assertEqual(sorted([self.program_a.pk, self.program_b.pk]), uba_program_ids(self.user))
        out = self.run_command()
        self.assertIn("Created 0", out)
        self.assertIn("2 already in UBA", out)
