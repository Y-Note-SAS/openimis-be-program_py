"""Shared fixtures of the program link tests."""
from django.apps import apps

from core.test_helpers import create_test_interactive_user
from program.test_helpers import create_test_program

PRODUCT_INSTALLED = apps.is_installed("product")
SOCIAL_PROTECTION_INSTALLED = apps.is_installed("social_protection")


def admin_user(username="ProgramLinkAdmin"):
    """A user holding every declared right (the helper's admin role)."""
    return create_test_interactive_user(username=username, password="Str0ng!Passw0rd#")


def programs(count=2, prefix="PLT"):
    return [
        create_test_program(code=f"{prefix}{i}", name=f"Program link test {i}")
        for i in range(count)
    ]


def product(code="PLTPRD"):
    from product.test_helpers import create_test_product

    return create_test_product(code)


def benefit_plan(username, code="PLTBP"):
    from social_protection.tests.test_helpers import create_benefit_plan

    return create_benefit_plan(username, payload_override={"code": code})
