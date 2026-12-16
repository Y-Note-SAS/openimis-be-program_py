import graphene
from core import datetime, datetimedelta
from core.schema import OpenIMISMutation
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from program.models import Program

class ProgramInputType(OpenIMISMutation.Input):
    idProgram = graphene.String(required=False, read_only=True)
    nameProgram = graphene.String(required=True)
    validityDateFrom = graphene.Date(required=False)
    validityDateTo = graphene.Date(required=False)
    id = graphene.Int(required=False)
    code = graphene.String(required=True)

def update_or_create_program(data, user):
    if "client_mutation_id" in data:
        data.pop('client_mutation_id')
    if "client_mutation_label" in data:
        data.pop('client_mutation_label')
    program_id = data.pop('id') if 'id' in data else None
    if program_id:
        program = Program.objects.get(idProgram=program_id)
        [setattr(program, key, data[key]) for key in data]
    else:
        program = Program.objects.create(**data)
    program.save()
    return program
   
class CreateProgramMutation(OpenIMISMutation):
    """
    Create a new program
    """
    _mutation_module = "program"
    _mutation_class = "CreateProgramMutation"

    class Input(ProgramInputType):
        pass

    @classmethod
    def async_mutate(cls, user, **data):
        try:
            update_or_create_program(data, user)
            return None
        except Exception as exc:
            return [
                    {
                        'message': _("Failed to create program"),
                        'detail': str(exc)
                    }
                ]

class UpdateProgramMutation(OpenIMISMutation):
    """
    Update a program
    """
    _mutation_module = "product"
    _mutation_class = "UpdateProgramMutation"

    class Input(ProgramInputType):
        pass

    @classmethod
    def async_mutate(cls, user, **data):
        try:
            update_or_create_program(data, user)
            return None
        except Exception as exc:
            return [
                {
                    'message': _("Failed to update program"),
                    'detail': str(exc)
                }
            ]

class DeleteProgramMutation(OpenIMISMutation):
    """
    Delete program (update validityDateTo)
    """

    class Input(ProgramInputType):
        pass

    _mutation_module = "product"
    _mutation_class = "DeleteProgramMutation"

    @classmethod
    def async_mutate(cls, user, **data):
        try:
            yesterday = datetime.datetime.now() - datetimedelta(days=1)
            if "nameProgram" in data:
                data.pop("nameProgram")
            data['validityDateTo'] = yesterday
            update_or_create_program(data, user)
            return None
        except Exception as exc:
            return [
                {
                    'message': _("Failed to delete program"),
                    'detail': str(exc)
                }
            ]


# --- program links -----------------------------------------------------------
class CreateProgramLinkInputType(OpenIMISMutation.Input):
    program_id = graphene.Int(required=True)
    content_type = graphene.String(
        required=True,
        description="The element model: 'app_label.model', a model name, or a content type id",
    )
    object_id = graphene.UUID(required=True, description="The element UUID")
    date_valid_from = graphene.Date(required=False)
    date_valid_to = graphene.Date(required=False)


class UpdateProgramLinkInputType(OpenIMISMutation.Input):
    id = graphene.UUID(required=True)
    date_valid_from = graphene.Date(required=False)
    date_valid_to = graphene.Date(required=False)


def _link_mutation_data(data):
    data.pop("client_mutation_id", None)
    data.pop("client_mutation_label", None)
    return data


def _service_errors(result):
    if result.get("success"):
        return None
    return [{"message": result.get("message"), "detail": result.get("detail")}]


class CreateProgramLinkMutation(OpenIMISMutation):
    """Attach a domain element (product, benefit plan...) to a program."""
    _mutation_module = "program"
    _mutation_class = "CreateProgramLinkMutation"

    class Input(CreateProgramLinkInputType):
        pass

    @classmethod
    def async_mutate(cls, user, **data):
        from program.services import ProgramLinkService

        return _service_errors(ProgramLinkService(user).create(_link_mutation_data(data)))


class UpdateProgramLinkMutation(OpenIMISMutation):
    """Change the validity dates of a program link (e.g. end it)."""
    _mutation_module = "program"
    _mutation_class = "UpdateProgramLinkMutation"

    class Input(UpdateProgramLinkInputType):
        pass

    @classmethod
    def async_mutate(cls, user, **data):
        from program.services import ProgramLinkService

        return _service_errors(ProgramLinkService(user).update(_link_mutation_data(data)))


class DeleteProgramLinkMutation(OpenIMISMutation):
    """Delete program links."""
    _mutation_module = "program"
    _mutation_class = "DeleteProgramLinkMutation"

    class Input(OpenIMISMutation.Input):
        ids = graphene.List(graphene.UUID, required=True)

    @classmethod
    def async_mutate(cls, user, **data):
        from program.services import ProgramLinkService

        service = ProgramLinkService(user)
        errors = []
        for link_id in data.get("ids") or []:
            result_errors = _service_errors(service.delete({"id": link_id}))
            if result_errors:
                errors.append({"title": str(link_id), "list": result_errors})
        if len(errors) == 1:
            errors = errors[0]["list"]
        return errors or None
