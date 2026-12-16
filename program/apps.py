import logging

from django.apps import AppConfig

from core.rights_declaration import RightsDeclaration

logger = logging.getLogger(__name__)

MODULE_NAME = "program"

# Rights, by entity then by action. A link also needs the right registered for
# the element's model (e.g. updating a product): see program.registry.
#
# The 162xxx block is not used by any openIMIS module today; it is proposed for
# review, not yet agreed.
DJANGO_PERMS = {
    "programLink": {
        "query": ("program.view_programlink", 162001),
        "create": ("program.add_programlink", 162002),
        "update": ("program.change_programlink", 162003),
        "delete": ("program.delete_programlink", 162004),
    },
}

_PERM_CFG = {
    "gql_query_program_links_perms": ("programLink", "query"),
    "gql_mutation_create_program_links_perms": ("programLink", "create"),
    "gql_mutation_update_program_links_perms": ("programLink", "update"),
    "gql_mutation_delete_program_links_perms": ("programLink", "delete"),
}

RIGHTS = RightsDeclaration(MODULE_NAME, DJANGO_PERMS, _PERM_CFG)

perms = RIGHTS.perms
django_perms = RIGHTS.django_perm_names
configured_perms = RIGHTS.configured
require = RIGHTS.require

DEFAULT_CFG = {
    # Register product.Product and social_protection.BenefitPlan as linkable
    # when their modules are installed.
    "register_default_linkables": True,
}


class ProgramConfig(AppConfig):
    name = MODULE_NAME

    gql_query_program_links_perms = RIGHTS.perms("programLink", "query")
    gql_mutation_create_program_links_perms = RIGHTS.perms("programLink", "create")
    gql_mutation_update_program_links_perms = RIGHTS.perms("programLink", "update")
    gql_mutation_delete_program_links_perms = RIGHTS.perms("programLink", "delete")
    register_default_linkables = True

    def __load_config(self, cfg):
        for field in cfg:
            if hasattr(ProgramConfig, field):
                setattr(ProgramConfig, field, cfg[field])

    def ready(self):
        from core.models import ModuleConfiguration

        cfg = ModuleConfiguration.get_or_default(MODULE_NAME, DEFAULT_CFG)
        self.__load_config(cfg)
        if ProgramConfig.register_default_linkables:
            from program.registry import register_default_linkables

            register_default_linkables()

        # Program membership is a core UserBusinessAccess link of type PROGRAM;
        # registered when core has the link-type registry (program.uba).
        from program.uba import register_program_link_type

        register_program_link_type()
