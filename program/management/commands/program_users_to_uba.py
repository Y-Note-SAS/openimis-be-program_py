"""Copy the deprecated Program.user memberships into core UserBusinessAccess rows."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    help = (
        "Copy every Program.user membership into a UserBusinessAccess row of link type "
        "PROGRAM. Idempotent: a membership already held through a valid PROGRAM link is "
        "skipped. Program.user itself is left untouched."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Report what would be created, write nothing."
        )

    def handle(self, *args, dry_run=False, **options):
        from core.models import User
        from program.models import Program
        from program.uba import add_program_member, uba_available, uba_program_ids

        if not uba_available():
            raise CommandError("The installed core has no UserBusinessAccess table.")

        created = skipped = without_user = 0
        memberships = Program.user.through.objects.select_related("program", "interactiveuser")
        with transaction.atomic():
            for membership in memberships:
                program = membership.program
                core_user = User.objects.filter(i_user=membership.interactiveuser).first()
                if core_user is None:
                    without_user += 1
                    continue
                if program.pk in uba_program_ids(core_user):
                    skipped += 1
                    continue
                created += 1
                if not dry_run:
                    add_program_member(program, core_user)
            if dry_run:
                transaction.set_rollback(True)
        self.stdout.write(
            f"{'Would create' if dry_run else 'Created'} {created} PROGRAM link(s); "
            f"{skipped} already in UBA; {without_user} interactive user(s) without a core user."
        )
