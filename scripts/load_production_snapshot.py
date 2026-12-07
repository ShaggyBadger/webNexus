"""Load a private production snapshot into a new server PostgreSQL database."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import django
from django.db import connection

if __package__:
    from .export_snapshot import encode
    from .load_snapshot import ROOT, load, quote, sequence_columns
    from .production_snapshot_files import require_private_file, require_private_output
else:
    from export_snapshot import encode
    from load_snapshot import ROOT, load, quote, sequence_columns
    from production_snapshot_files import require_private_file, require_private_output


PRODUCTION_SETTINGS = "thejoshproject.settings_production"
IMPORT_DATABASE = re.compile(r"webnexus_import_[0-9]{14}_[a-f0-9]{8}")
IMPORT_LOCK = 54173049
LOGIN_AND_ROLE_TABLES = {
    "auth_user",
    "auth_group",
    "auth_group_permissions",
    "auth_user_groups",
    "auth_user_user_permissions",
}
VEEDER_BATCH_TABLES = ("atg_veederticket", "atg_veederreadingbatch")
VEEDER_BATCH_FIELDS = (
    "id",
    "store_id",
    "notes",
    "ticket_timestamp",
    "uploaded_by_id",
    "uploaded_at",
)
VEEDER_READING_RETIRED = {"raw_line_text", "confidence_score"}
MEDIA_LINK_FIELDS = {
    "dms_document": ("id", "file_path", "status", "sha256"),
    "dms_temporaryupload": ("id", "file", "sha256"),
    "siteintel_ustpermit": ("id", "permit_image", "is_active"),
}


def row_digest(values):
    return hashlib.sha256(json.dumps(values, default=encode).encode()).digest()


def ordered_values(cursor, table, fields):
    selection = ", ".join(quote(field) for field in fields)
    cursor.execute(f"SELECT {selection} FROM {quote(table)} ORDER BY id")
    return cursor


def table_fingerprint(cursor, table, fields):
    digest = hashlib.sha256()
    count = 0
    for values in ordered_values(cursor, table, fields):
        digest.update(row_digest(values))
        count += 1
    return count, digest.digest()


def current_batch_table(schema):
    matches = [name for name in VEEDER_BATCH_TABLES if name in schema]
    if len(matches) != 1:
        raise ValueError("Expected exactly one Veeder batch or ticket table")
    return matches[0]


def current_batch_link(schema):
    fields = schema["atg_veederreading"]
    matches = [name for name in ("batch_id", "ticket_id") if name in fields]
    if len(matches) != 1:
        raise ValueError("Expected exactly one Veeder reading parent foreign key")
    return matches[0]


class ProductionVerification:
    """Compare sensitive records in-process and report only success or failure."""

    def __init__(self):
        self.role_rows = {}
        self.reading_fields = []
        self.retained = {}

    def record_source_row(self, table, entry, values):
        if table not in LOGIN_AND_ROLE_TABLES:
            return
        # Django IDs are the first order key irrespective of MySQL column order.
        fields = [column for column, _ in entry["columns"]]
        if table not in self.role_rows:
            self.role_rows[table] = (fields, {})
        expected_rows = self.role_rows[table][1]
        row_id = values[fields.index("id")]
        expected_rows[row_id] = row_digest(values)

    def verify_roles(self, cursor):
        for table in sorted(LOGIN_AND_ROLE_TABLES):
            fields, expected = self.role_rows.get(table, (["id"], {}))
            actual = {
                values[fields.index("id")]: row_digest(values)
                for values in ordered_values(cursor, table, fields)
            }
            if actual != expected:
                raise ValueError(
                    f"Authentication or permission data changed in {table}"
                )

    def retained_fingerprints(self, cursor, schema):
        tables = {
            "veeder_batch": (current_batch_table(schema), VEEDER_BATCH_FIELDS),
            "veeder_reading": (
                "atg_veederreading",
                [*self.reading_fields, current_batch_link(schema)],
            ),
            **{name: (name, fields) for name, fields in MEDIA_LINK_FIELDS.items()},
        }
        return {
            kind: table_fingerprint(cursor, name, fields)
            for kind, (name, fields) in tables.items()
        }

    def record_imported_database(self, cursor, schema):
        self.verify_roles(cursor)
        ignored_fields = VEEDER_READING_RETIRED | {current_batch_link(schema)}
        self.reading_fields = sorted(
            schema["atg_veederreading"].keys() - ignored_fields
        )
        self.retained = self.retained_fingerprints(cursor, schema)

    def verify_migrated_database(self, cursor, schema):
        self.verify_roles(cursor)
        if self.retained_fingerprints(cursor, schema) != self.retained:
            raise ValueError(
                "Retained Veeder or upload references changed in migrations"
            )
        for table, column in sequence_columns(cursor):
            cursor.execute(
                f"SELECT MAX({quote(column)}), pg_get_serial_sequence(%s, %s) "
                f"FROM {quote(table)}",
                [quote(table), column],
            )
            max_id, sequence = cursor.fetchone()
            if max_id is None:
                continue
            qualified_sequence = ".".join(quote(part) for part in sequence.split("."))
            cursor.execute(f"SELECT last_value, is_called FROM {qualified_sequence}")
            last_value, called = cursor.fetchone()
            if last_value < max_id or (last_value == max_id and not called):
                raise ValueError(f"The next identifier can collide in {table}")


def lock_empty_database(target_database):
    config = connection.settings_dict
    if (
        connection.vendor != "postgresql"
        or config["HOST"] != "db"
        or not IMPORT_DATABASE.fullmatch(target_database)
        or config["NAME"] != target_database
        or os.environ.get("WEBNEXUS_DB_NAME") != target_database
        or os.environ.get("DJANGO_SETTINGS_MODULE") != PRODUCTION_SETTINGS
    ):
        raise ValueError("Select a new production import database explicitly")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), pg_try_advisory_lock(%s)", [IMPORT_LOCK]
        )
        actual_database, locked = cursor.fetchone()
        if actual_database != target_database or not locked:
            raise ValueError(
                "The target database is incorrect or another import is active"
            )
        cursor.execute(
            "SELECT EXISTS ("
            "SELECT 1 FROM pg_namespace "
            "WHERE nspname NOT IN ('information_schema', 'public') "
            "AND left(nspname, 3) <> 'pg_' "
            "UNION ALL "
            "SELECT 1 FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
            "WHERE n.nspname = 'public')"
        )
        if cursor.fetchone()[0]:
            raise ValueError("The production import target is not empty")


def import_snapshot(snapshot, media_references, release_checkout, target_database):
    require_private_file(snapshot)
    require_private_output(media_references)
    sys.path.insert(0, str(ROOT))
    django.setup()
    previous_umask = os.umask(0o077)
    try:
        lock_empty_database(target_database)
        load(
            snapshot,
            media_references,
            production_verifier=ProductionVerification(),
            checkout=release_checkout.resolve(),
        )
    finally:
        connection.close()
        os.umask(previous_umask)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--media-references", required=True, type=Path)
    parser.add_argument("--release-checkout", required=True, type=Path)
    parser.add_argument("--target-database", required=True)
    args = parser.parse_args()
    try:
        import_snapshot(
            args.snapshot,
            args.media_references,
            args.release_checkout,
            args.target_database,
        )
    except (Exception, KeyboardInterrupt) as error:
        print(
            f"Production snapshot import failed ({type(error).__name__})",
            file=sys.stderr,
        )
        return 1
    print(
        "Verified login data, role relationships, Veeder history, media references and sequences"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
