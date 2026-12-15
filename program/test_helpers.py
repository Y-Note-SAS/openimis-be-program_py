from program.models import Program
from django.utils import timezone
from core import datetime

class DummyUser:
    def __init__(self):
      self.id_for_audit = 1 

def create_test_program(code="PRG001", name="Test Program", users=None, custom_props=None):
    """
    Creates a Program objet for testing.
    """
    if custom_props is None:
        custom_props = {}

    program = Program.objects.create(
        code=code,
        nameProgram=name,
        validityDateFrom=custom_props.get("validityDateFrom", datetime.datetime(2019, 1, 1)),
        **custom_props
    )

    if users:
        program.user.set(users)

    return program


def create_test_program_link(program, element, user, date_valid_from=None):
    """
    Links ``element`` (an instance of a model registered in program.registry)
    to ``program``, bypassing rights and limits: for test data only.
    """
    from program import registry
    from program.models import ProgramLink

    entry = registry.get_entry(type(element))
    if entry is None:
        raise ValueError(f"{type(element).__name__} is not registered as linkable")
    link = ProgramLink(
        program=program,
        content_type=entry.content_type,
        object_id=entry.element_uuid(element),
    )
    if date_valid_from is not None:
        link.date_valid_from = date_valid_from
    link.save(user=user)
    return link
