"""Create the laptop-only admin for the selected local database."""

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
USERNAME = "webnexus-local-admin"
DOCKER_SETTINGS = "thejoshproject.settings_docker"


def prompt_password_hash(use_stdin):
    from django.contrib.auth.hashers import make_password
    from django.contrib.auth.password_validation import validate_password

    if use_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    elif sys.stdin.isatty():
        password = getpass.getpass("Choose a password for webnexus-local-admin: ")
        if password != getpass.getpass("Confirm the local password: "):
            raise ValueError("Passwords do not match.")
    else:
        raise ValueError("Initialize the local admin from an interactive terminal.")

    validate_password(password)
    return make_password(password)


def save_credentials(path, credentials):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as pending:
        json.dump(credentials, pending)
    Path(pending.name).replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    if os.environ.get("DJANGO_SETTINGS_MODULE") != DOCKER_SETTINGS:
        parser.error("Run this command in the local Compose web service.")
    sys.path.insert(0, str(ROOT))

    import django

    django.setup()

    from django.contrib.auth import get_user_model
    from django.contrib.auth.hashers import is_password_usable
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from django.db.models import Q

    path = ROOT / ".webnexus-local" / "admin.json"
    try:
        if path.is_file():
            credentials = json.loads(path.read_text())
        elif args.reset:
            raise ValueError("The local admin credentials do not exist.")
        else:
            credentials = {"password_hash": prompt_password_hash(args.password_stdin)}
            save_credentials(path, credentials)
        password_hash = credentials["password_hash"]
        if args.reset:
            password_hash = prompt_password_hash(args.password_stdin)
    except (ValueError, ValidationError) as exc:
        parser.error(str(exc))

    users = get_user_model().objects
    with transaction.atomic():
        collisions = users.filter(
            Q(username__iexact=USERNAME) | Q(email__iexact=USERNAME)
        ).exclude(username=USERNAME)
        if collisions.exists():
            parser.error("A copied account matches the reserved local admin username.")
        admin, created = users.get_or_create(
            username=USERNAME,
            defaults={
                "password": password_hash,
                "is_staff": True,
                "is_superuser": True,
            },
        )
        # Every copied source password is unusable, including a reserved-name collision.
        if not created and not (
            is_password_usable(admin.password)
            and admin.is_active
            and admin.is_staff
            and admin.is_superuser
        ):
            parser.error(
                "The copied database already contains the reserved local admin username."
            )
        if args.reset:
            save_credentials(path, {"password_hash": password_hash})
        if admin.password != password_hash:
            users.filter(pk=admin.pk).update(password=password_hash)
    print(f"Local admin is available as {USERNAME}.")


if __name__ == "__main__":
    main()
