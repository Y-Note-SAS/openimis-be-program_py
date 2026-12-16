import graphene
from core import ExtendedConnection, prefix_filterset
from core.schema import OrderedDjangoFilterConnectionField, DjangoObjectType
import datetime
from program.models import Program
import graphene_django_optimizer as gql_optimizer
from insuree import models as insuree_models
from policy import models as policy_models
from .gql_mutations import *
from django.db.models import Q
from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext as _
from core.gql import ScopedQuerysetMixin
from program.models import ProgramLink
from program.gql_mutations import (
    CreateProgramLinkMutation,
    DeleteProgramLinkMutation,
    UpdateProgramLinkMutation,
)

class ProgramGQLType(DjangoObjectType):
    class Meta:
        model = Program
        interfaces = (graphene.relay.Node,)
        filter_fields = {
            "nameProgram": ["exact", "icontains"],
            "code": ["exact", "icontains"]
        }
        connection_class = ExtendedConnection


class ProgramLinkGQLType(ScopedQuerysetMixin, DjangoObjectType):
    """
    A link between a program and one domain element, identified by its
    content type and its UUID (objectId). Row security is the element's: a
    link is only listed when its element is readable (ProgramLink.get_queryset).
    """
    content_type = graphene.Int(description="The element content type id")
    content_type_name = graphene.String(description="The element model name, e.g. 'product'")
    content_type_label = graphene.String(description="'app_label.model', e.g. 'product.product'")
    object_id = graphene.UUID(description="The element UUID")

    class Meta:
        model = ProgramLink
        interfaces = (graphene.relay.Node,)
        fields = (
            "id", "program", "object_id", "date_valid_from", "date_valid_to",
            "is_deleted", "date_created", "date_updated", "version",
        )
        filter_fields = {
            "id": ["exact"],
            "object_id": ["exact"],
            "is_deleted": ["exact"],
        }
        connection_class = ExtendedConnection

    def resolve_content_type(root, info):
        return root.content_type_id

    def resolve_content_type_name(root, info):
        return root.content_type.model

    def resolve_content_type_label(root, info):
        return f"{root.content_type.app_label}.{root.content_type.model}"

    def resolve_object_id(root, info):
        return root.object_id


class Query(graphene.ObjectType):
    program_links = OrderedDjangoFilterConnectionField(
        ProgramLinkGQLType,
        program=graphene.Int(description="The program id (idProgram)"),
        content_type=graphene.String(
            description="'app_label.model', a model name, or a content type id"
        ),
        active_only=graphene.Boolean(default_value=True),
        orderBy=graphene.List(of_type=graphene.String),
    )

    def resolve_program_links(self, info, **kwargs):
        from program.apps import require
        from program import registry

        user = info.context.user
        if not require(user, "programLink", "query"):
            raise PermissionDenied(_("unauthorized"))
        queryset = ProgramLink.objects.all()
        if kwargs.get("active_only", True):
            queryset = queryset.filter(ProgramLink.active_q())
        if kwargs.get("program") is not None:
            queryset = queryset.filter(program_id=kwargs["program"])
        if kwargs.get("content_type"):
            entry = registry.resolve_content_type(kwargs["content_type"])
            if entry is None:
                return ProgramLink.objects.none()
            queryset = queryset.filter(content_type=entry.content_type)
        # Row security (ProgramLink.get_queryset) is applied by
        # ScopedQuerysetMixin when the connection resolves this queryset.
        return gql_optimizer.query(queryset, info)

    program = OrderedDjangoFilterConnectionField(
        ProgramGQLType,
        diagnosisVariance=graphene.Int(),
        code_is_not=graphene.String(),
        orderBy=graphene.List(of_type=graphene.String),
        items=graphene.List(of_type=graphene.String),
        services=graphene.List(of_type=graphene.String),
        insureeId=graphene.Int(),
        visitDateFrom=graphene.Date(),
        hfId=graphene.Int(),
    )

    def resolve_program(self, info, **kwargs):
        query = Program.objects
        insuree_id = kwargs.get("insureeId", None)
        visit_date_from = kwargs.get("visitDateFrom", None)
        hfId = kwargs.get("hfId", None)
        today = datetime.datetime.now()
        if insuree_id and visit_date_from and hfId:
            program_facilies_ids = []
            program_facilies = Program.objects.filter(
                healthfacility=hfId).filter(
                validityDateFrom__lte=today).filter(
                Q(validityDateTo__isnull=True) | Q(validityDateTo__gte=today))
            for program_facility in program_facilies:
                program_facilies_ids.append(program_facility.idProgram)

            insuree = insuree_models.Insuree.objects.get(id=insuree_id)
            family_id = insuree.family_id
            policies = policy_models.Policy.objects.filter(
                family_id=family_id).filter(
                    start_date__lte=visit_date_from).filter(status__in=([2,8])) 
            program_products_ids = []
            products_programs = []
            for policy in policies:
                if policy.product:
                    if policy.product.program_id:
                        products_programs.append(policy.product.program_id)
            programs_fetch = Program.objects.filter(
                idProgram__in=products_programs).filter(
                validityDateFrom__lte=today).filter(
                Q(validityDateTo__isnull=True) | Q(validityDateTo__gte=today))
            for prog in programs_fetch:
                program_products_ids.append(prog.idProgram)
            intersect = list(set(program_products_ids) & set(program_facilies_ids))
            query=query.filter(idProgram__in=intersect)
        else:
            lst = []
            program_lst = Program.objects.filter(
                validityDateFrom__lte=today).filter(
                Q(validityDateTo__isnull=True) | Q(validityDateTo__gte=today))
            for p in program_lst:
                lst.append(p.idProgram)
            query=query.filter(idProgram__in=lst)
        return gql_optimizer.query(query.all(), info)

class Mutation(graphene.ObjectType):
    create_program = CreateProgramMutation.Field()
    update_program = UpdateProgramMutation.Field()
    delete_program = DeleteProgramMutation.Field()
    create_program_link = CreateProgramLinkMutation.Field()
    update_program_link = UpdateProgramLinkMutation.Field()
    delete_program_link = DeleteProgramLinkMutation.Field()


def bind_signals():
    from program.signals import bind_mutation_signals

    bind_mutation_signals()
