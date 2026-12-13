from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError


class Command(BaseCommand):
    help = "Crée un compte MediaSmith ordinaire et demande le mot de passe sans l’afficher."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        user = get_user_model()(username=options["username"])
        password = getpass("Mot de passe : ")
        if password != getpass("Confirmation : "):
            raise CommandError("Les mots de passe diffèrent.")
        try:
            user.full_clean(exclude=["password"])
            validate_password(password, user)
            user.set_password(password)
            user.save(force_insert=True)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from None
        except IntegrityError:
            raise CommandError("Ce compte existe déjà.") from None
        self.stdout.write(self.style.SUCCESS(f"Compte créé : {user.username}"))
