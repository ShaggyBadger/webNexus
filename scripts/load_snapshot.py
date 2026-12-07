"""Load a webNexus snapshot into a new local PostgreSQL database."""

import argparse
import base64
import datetime
import hashlib
import inspect
import json
import os
import re
import subprocess
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

import django
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

if __package__:
    from .export_snapshot import EXCLUDED_TABLES
else:
    from export_snapshot import EXCLUDED_TABLES


ROOT = Path(__file__).resolve().parent.parent
STAGING_NAME = re.compile(r"webnexus_[0-9]{14}_[a-f0-9]{8}")
IDENTIFIER = re.compile(r"[a-zA-Z0-9_]+")
LEGACY_MIGRATIONS = {
    ("dms", "0006_add_search_indexes"): {
        ("dms", "0005_search_indexes"),
        ("dms", "0006_document_email_count"),
    },
    ("dms", "0006_remove_document_dms_doc_gfk_idx_and_more"): {
        ("dms", "0005_search_indexes"),
        ("dms", "0006_document_email_count"),
    },
    ("siteintel", "0011_tacticalsketch"): {
        ("siteintel", "0011_handdrawnmap"),
    },
    ("tankgauge", "0014_remove_store_tankgauge_s_state_98018f_idx_and_more"): {
        ("tankgauge", "0013_search_indexes"),
        ("tankgauge", "0014_correct_site_111_regular_tank"),
    },
    ("tankgauge", "0015_add_search_indexes"): {
        ("tankgauge", "0013_search_indexes"),
        ("tankgauge", "0015_storetype"),
    },
}
LEGACY_SKETCH = ("siteintel", "0011_tacticalsketch")
LEGACY_SKETCH_TABLE = "siteintel_tacticalsketch"
MEDIA_FIELDS = (
    ("dms_document", "file_path", "document", "status", "sha256"),
    ("siteintel_ustpermit", "permit_image", "permit_image", "is_active", None),
    ("dms_temporaryupload", "file", "temporary_upload", None, "sha256"),
)


def quote(value):
    if not IDENTIFIER.fullmatch(value):
        raise ValueError("Unexpected PostgreSQL identifier")
    return connection.ops.quote_name(value)


def schema_columns(cursor):
    cursor.execute(
        "SELECT c.table_name, c.column_name, c.data_type "
        "FROM information_schema.columns c "
        "JOIN information_schema.tables t USING (table_catalog, table_schema, table_name) "
        "WHERE c.table_schema = current_schema() AND t.table_type = 'BASE TABLE' "
        "ORDER BY c.table_name, c.ordinal_position"
    )
    tables = {}
    for table, column, field_type in cursor:
        tables.setdefault(table, {})[column] = field_type
    return tables


def require_empty_staging_database():
    config = connection.settings_dict
    if (
        connection.vendor != "postgresql"
        or config["HOST"] != "db"
        or not STAGING_NAME.fullmatch(config["NAME"])
        or config["NAME"] != os.environ.get("WEBNEXUS_DB_NAME")
    ):
        raise ValueError(
            "The loader requires an explicitly selected local staging database"
        )
    with connection.cursor() as cursor:
        if schema_columns(cursor):
            raise ValueError("The staging database is not empty")


def git(*args, checkout=ROOT):
    return subprocess.check_output(
        ["git", "-c", f"safe.directory={checkout}", *args],
        cwd=checkout,
        stderr=subprocess.DEVNULL,
    )


def current_source_schema(header, graph):
    recorded = {tuple(key) for key in header["migrations"]}
    current = set()
    legacy = set()
    for key in sorted(recorded):
        if key in graph.nodes:
            current.add(key)
        elif key in LEGACY_MIGRATIONS and LEGACY_MIGRATIONS[key] <= recorded:
            legacy.add(key)
        else:
            raise ValueError(
                f"An applied source migration is unavailable locally: {key}"
            )

    tables = header["tables"].copy()
    if LEGACY_SKETCH in legacy and LEGACY_SKETCH_TABLE in tables:
        if tables[LEGACY_SKETCH_TABLE]["row_count"] != 0:
            raise ValueError("The retired tactical sketch table contains records")
        # The checked replacement has its own table. There are no retired rows
        # to import, and the new table must still match through normal validation.
        del tables[LEGACY_SKETCH_TABLE]
    return current, tables


def migration_baseline(header, executor, *, checkout=ROOT):
    if header["version"] != 1:
        raise ValueError("Unsupported snapshot version")
    if header["django_version"] != django.get_version():
        raise ValueError("The local Django version differs from the source")
    commit = header["source_commit"]
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise ValueError("Invalid source commit")
    git("cat-file", "-e", f"{commit}^{{commit}}", checkout=checkout)

    graph = executor.loader.graph
    source, tables = current_source_schema(header, graph)
    if not source:
        raise ValueError("The source has no applied migrations")
    for key in sorted(source):
        node = graph.node_map[key]
        if any(parent.key not in source for parent in node.parents):
            raise ValueError(
                f"The source migration history has a missing dependency: {key}"
            )
        path = Path(inspect.getfile(type(graph.nodes[key]))).resolve()
        if path.is_relative_to(ROOT):
            relative = path.relative_to(ROOT).as_posix()
            deployed = header["migration_hashes"].get(relative)
            committed = hashlib.sha256(
                git("show", f"{commit}:{relative}", checkout=checkout)
            ).hexdigest()
            current = hashlib.sha256(path.read_bytes()).hexdigest()
            if deployed != committed or current != committed:
                raise ValueError(
                    f"An applied migration differs from the source: {relative}"
                )

    targets = [
        key
        for key in sorted(source)
        if all(child.key not in source for child in graph.node_map[key].children)
    ]
    baseline = executor.migrate(targets)
    with connection.cursor() as cursor:
        cursor.execute("SELECT app, name FROM django_migrations")
        if set(cursor.fetchall()) != source:
            raise ValueError("Local migrations did not produce the source baseline")
    return baseline.apps, tables


def decode(value, target_type):
    if isinstance(value, dict):
        ((name, data),) = value.items()
        if name == "decimal":
            return Decimal(data)
        if name == "binary":
            return base64.b64decode(data, validate=True)
        if name == "date":
            return datetime.date.fromisoformat(data)
        if name == "datetime":
            value = datetime.datetime.fromisoformat(data)
            return (
                value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)
            )
        if name == "time":
            return datetime.time.fromisoformat(data)
        if name == "duration":
            if target_type == "time without time zone":
                if not 0 <= data < 86_400_000_000:
                    raise ValueError(
                        "A MySQL time is outside the PostgreSQL time range"
                    )
                return (
                    datetime.datetime.min + datetime.timedelta(microseconds=data)
                ).time()
            return datetime.timedelta(microseconds=data)
        raise ValueError("Unknown snapshot value encoding")
    if target_type == "boolean" and value is not None:
        if type(value) is not int or value not in (0, 1):
            raise ValueError("Expected a MySQL boolean stored as 0 or 1")
        return bool(value)
    if target_type == "interval" and type(value) is int:
        return datetime.timedelta(microseconds=value)
    return value


def insert_commands(manifest, schema):
    if manifest.keys() != schema.keys() - EXCLUDED_TABLES:
        raise ValueError("The source and staged database have different table sets")
    commands = {}
    for table, entry in manifest.items():
        columns = [column for column, _ in entry["columns"]]
        target = schema[table]
        if len(columns) != len(target) or set(columns) != target.keys():
            raise ValueError(f"The source and staged columns differ for {table}")
        types = [target[column] for column in columns]
        placeholders = [
            "%s::" + value if value in {"jsonb", "json", "uuid"} else "%s"
            for value in types
        ]
        names = ", ".join(quote(column) for column in columns)
        statement = (
            f"INSERT INTO {quote(table)} ({names}) VALUES ({', '.join(placeholders)})"
        )
        commands[table] = (statement, types)
    return commands


def import_rows(cursor, rows, manifest, commands, *, production_verifier=None):
    counts = Counter()
    table = None
    pending = []
    password_column = [name for name, _ in manifest["auth_user"]["columns"]].index(
        "password"
    )

    for line in rows:
        name, values = json.loads(line)
        if name != table or len(pending) >= 1000:
            if pending:
                cursor.executemany(commands[table][0], pending)
                pending.clear()
            table = name
        types = commands[table][1]
        if len(values) != len(types):
            raise ValueError(f"Incorrect number of values for {table}")
        if (
            table == "auth_user"
            and production_verifier is None
            and values[password_column] != "!"
        ):
            raise ValueError("Source passwords are not allowed in a snapshot")
        decoded = tuple(decode(value, field) for value, field in zip(values, types))
        if production_verifier is not None:
            production_verifier.record_source_row(table, manifest[table], decoded)
        pending.append(decoded)
        counts[table] += 1
    if pending:
        cursor.executemany(commands[table][0], pending)

    for name, entry in manifest.items():
        cursor.execute(f"SELECT COUNT(*) FROM {quote(name)}")
        if cursor.fetchone()[0] != counts[name] or counts[name] != entry["row_count"]:
            raise ValueError(f"Row count mismatch for {name}")
    for table in EXCLUDED_TABLES - {"django_migrations"}:
        cursor.execute(f"SELECT COUNT(*) FROM {quote(table)}")
        if cursor.fetchone()[0] != 0:
            raise ValueError(f"An excluded table contained rows: {table}")
    return sum(counts.values())


def sequence_columns(cursor):
    cursor.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() "
        "AND (is_identity = 'YES' OR column_default LIKE 'nextval(%')"
    )
    return cursor.fetchall()


def reset_sequences(cursor):
    for table, column in sequence_columns(cursor):
        cursor.execute(
            f"SELECT setval(pg_get_serial_sequence(%s, %s), "
            f"GREATEST(COALESCE(MAX({quote(column)}), 1), 1), "
            f"COALESCE(MAX({quote(column)}) >= 1, false)) FROM {quote(table)}",
            [quote(table), column],
        )


def unresolved_document_links(cursor, baseline):
    cursor.execute(
        "SELECT c.app_label, c.model, d.object_id FROM dms_document d "
        "LEFT JOIN django_content_type c ON c.id = d.content_type_id "
        "WHERE d.content_type_id IS NOT NULL"
    )
    counts = Counter(cursor.fetchall())
    unresolved = 0
    for (app, model, object_id), count in counts.items():
        if not app or not model or not object_id:
            unresolved += count
            continue
        try:
            target = baseline.get_model(app, model)
            exists = target._base_manager.filter(pk=object_id).exists()
        except (LookupError, TypeError, ValueError, ValidationError):
            exists = False
        if not exists:
            unresolved += count
    return unresolved


def write_media_references(path, schema):
    with path.open("x", encoding="utf-8") as output, connection.cursor() as cursor:
        for table, field, kind, status_field, hash_field in MEDIA_FIELDS:
            selection = [quote(field)]
            for optional in (status_field, hash_field):
                selection.append(quote(optional) if optional else "NULL")
            if field not in schema[table]:
                raise ValueError(f"A known media column is missing for {table}")
            cursor.execute(
                f"SELECT {', '.join(selection)} FROM {quote(table)} "
                f"WHERE {quote(field)} IS NOT NULL AND {quote(field)} <> ''"
            )
            for file_path, status, checksum in cursor:
                if kind == "permit_image":
                    status = "ACTIVE" if status else "INACTIVE"
                if status is None:
                    status = "TEMPORARY" if kind == "temporary_upload" else "ACTIVE"
                json.dump(
                    {
                        "path": file_path,
                        "kind": kind,
                        "status": status,
                        "sha256": checksum or None,
                    },
                    output,
                    ensure_ascii=False,
                )
                output.write("\n")


def load(snapshot, media_references, *, production_verifier=None, checkout=ROOT):
    if production_verifier is None:
        require_empty_staging_database()
    with snapshot.open(encoding="utf-8") as rows:
        header = json.loads(next(rows))
        expected_purpose = "production" if production_verifier is not None else None
        if header.get("purpose") != expected_purpose:
            raise ValueError("Snapshot purpose does not match the selected importer")
        baseline, manifest = migration_baseline(
            header, MigrationExecutor(connection), checkout=checkout
        )
        with transaction.atomic(), connection.cursor() as cursor:
            schema = schema_columns(cursor)
            commands = insert_commands(manifest, schema)
            tables = ", ".join(
                quote(table) for table in schema if table != "django_migrations"
            )
            cursor.execute(f"TRUNCATE {tables} RESTART IDENTITY")
            imported = import_rows(
                cursor,
                rows,
                manifest,
                commands,
                production_verifier=production_verifier,
            )
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            unresolved = unresolved_document_links(cursor, baseline)
            reset_sequences(cursor)
            if production_verifier is None:
                write_media_references(media_references, schema)
            else:
                production_verifier.record_imported_database(cursor, schema)
    call_command("migrate", interactive=False, verbosity=0)
    if production_verifier is not None:
        with connection.cursor() as cursor:
            migrated_schema = schema_columns(cursor)
            production_verifier.verify_migrated_database(cursor, migrated_schema)
        write_media_references(media_references, migrated_schema)
    print(
        f"Imported {imported} source rows into PostgreSQL. "
        f"Preserved {unresolved} document links without a matching source object."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--media-references", required=True, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    django.setup()
    load(args.snapshot, args.media_references)


if __name__ == "__main__":
    main()
