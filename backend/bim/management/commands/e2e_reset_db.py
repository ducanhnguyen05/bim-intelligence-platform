"""Prepare the database used by the full-stack end-to-end tests: create it if missing, migrate, empty it.

Refuses to run unless the configured database name ends in "_e2e", so it can never wipe a real database.
"""

import psycopg
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections


class Command(BaseCommand):
    help = "Create (if needed), migrate and flush the *_e2e database for end-to-end tests."

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        name = db["NAME"]
        if not name.endswith("_e2e"):
            raise CommandError(f"Refusing to reset database {name!r}: the name must end with '_e2e'.")
        conn = psycopg.connect(
            dbname="postgres",
            user=db["USER"],
            password=db["PASSWORD"],
            host=db["HOST"],
            port=db["PORT"],
            autocommit=True,
        )
        with conn:
            exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone()
            if not exists:
                conn.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
                self.stdout.write(f"created database {name}")
        connections.close_all()
        call_command("migrate", interactive=False, verbosity=0)
        call_command("flush", interactive=False, verbosity=0)
        self.stdout.write(f"database {name} is migrated and empty")
