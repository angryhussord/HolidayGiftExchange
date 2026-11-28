from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from exchange.models import Member
from exchange.services import audit, lock_family


class Command(BaseCommand):
    help = "Grant or revoke organizer access for an existing family account."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--revoke", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        member = Member.objects.filter(user__username=options["username"]).first()
        if not member:
            raise CommandError("No family member has that username.")
        lock_family(member.family)
        member.refresh_from_db()
        if options["revoke"] and not Member.objects.filter(
            family=member.family, is_organizer=True
        ).exclude(pk=member.pk).exists():
            raise CommandError("Cannot revoke the last organizer.")
        member.is_organizer = not options["revoke"]
        member.save(update_fields=["is_organizer"])
        audit(member.family, member.user, "Organizer access changed by operator", {
            "member": member.name, "is_organizer": member.is_organizer,
        })
        self.stdout.write(self.style.SUCCESS("Organizer access updated."))
