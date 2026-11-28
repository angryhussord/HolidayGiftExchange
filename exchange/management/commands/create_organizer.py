from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from exchange.models import Family, Member
from exchange.services import audit


class Command(BaseCommand):
    help = "Create the initial family and organizer (password is prompted, never an argument)."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--family", default="Our family")

    @transaction.atomic
    def handle(self, *args, **options):
        if Family.objects.exists():
            raise CommandError("A family already exists. Use set_organizer for an existing member.")
        user_model = get_user_model()
        if user_model.objects.filter(username=options["username"]).exists():
            raise CommandError("That username is already in use.")
        password = getpass("Password: ")
        if password != getpass("Password (again): "):
            raise CommandError("Passwords do not match.")
        user = user_model(username=options["username"])
        try:
            validate_password(password, user)
        except ValidationError as error:
            raise CommandError("; ".join(error.messages)) from error
        user.set_password(password)
        user.save()
        family = Family.objects.create(name=options["family"])
        Member.objects.create(
            family=family, name=options["name"], user=user, is_organizer=True
        )
        audit(family, user, "Family created", {"name": family.name})
        self.stdout.write(self.style.SUCCESS("Organizer created. Sign in to add your family."))
