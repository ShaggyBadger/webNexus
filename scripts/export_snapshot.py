"""Stream a webNexus MySQL snapshot. Run through stdin in the deployed checkout."""

import base64
import datetime
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path


EXCLUDED_TABLES = {
    "atg_veederreadingpreflighttoken",
    "django_migrations",
    "django_session",
}


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError("Unexpected MySQL identifier")
    return f"`{value}`"


def encode(value):
    if isinstance(value, Decimal):
        return {"decimal": str(value)}
    if isinstance(value, datetime.datetime):
        return {"datetime": value.isoformat()}
    if isinstance(value, datetime.date):
        return {"date": value.isoformat()}
    if isinstance(value, datetime.time):
        return {"time": value.isoformat()}
    if isinstance(value, datetime.timedelta):
        return {
            "duration": (
                (value.days * 86_400 + value.seconds) * 1_000_000 + value.microseconds
            )
        }
    if isinstance(value, bytes):
        return {"binary": base64.b64encode(value).decode("ascii")}
    raise TypeError(f"Unsupported MySQL value type: {type(value).__name__}")


def write_line(output, value):
    print(
        json.dumps(value, default=encode, allow_nan=False, ensure_ascii=False),
        file=output,
    )


def source_migration_hashes():
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z"], stderr=subprocess.DEVNULL
    )
    hashes = {}
    for name in os.fsdecode(tracked).split("\0"):
        path = Path(name)
        if (
            len(path.parts) > 2
            and path.parent.name == "migrations"
            and path.suffix == ".py"
            and path.name != "__init__.py"
        ):
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def table_manifest(cursor):
    cursor.execute(
        "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
        "ORDER BY TABLE_NAME"
    )
    table_engines = dict(cursor.fetchall())
    if not table_engines or any(
        engine != "InnoDB" for engine in table_engines.values()
    ):
        raise ValueError("The source database must contain only InnoDB tables")
    if "django_migrations" not in table_engines:
        raise ValueError("The source is not a migrated Django database")

    cursor.execute(
        "SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() ORDER BY TABLE_NAME, ORDINAL_POSITION"
    )
    tables = {
        table: {"columns": [], "row_count": 0}
        for table in table_engines
        if table not in EXCLUDED_TABLES
    }
    for table, column, field_type in cursor.fetchall():
        if table in tables:
            tables[table]["columns"].append([column, field_type])
    for table, entry in tables.items():
        cursor.execute(f"SELECT COUNT(*) FROM {identifier(table)}")
        (entry["row_count"],) = cursor.fetchone()
    return tables


def export_snapshot(connection, output, *, preserve_passwords=False):
    with connection.cursor() as cursor:
        cursor.execute("SET SESSION time_zone = '+00:00'")
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        cursor.execute("SELECT app, name FROM django_migrations ORDER BY app, name")
        migrations = cursor.fetchall()
        tables = table_manifest(cursor)
        commit = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        write_line(
            output,
            {
                "version": 1,
                **({"purpose": "production"} if preserve_passwords else {}),
                "source_commit": commit,
                "django_version": importlib.metadata.version("Django"),
                "migrations": migrations,
                "migration_hashes": source_migration_hashes(),
                "tables": tables,
            },
        )
        for table, entry in tables.items():
            # Project out the password in SQL so a live hash never enters the export.
            columns = []
            for column, field_type in entry["columns"]:
                name = identifier(column)
                if (
                    table == "auth_user"
                    and column == "password"
                    and not preserve_passwords
                ):
                    columns.append("'!' AS `password`")
                elif field_type == "json":
                    # Keep the original JSON number precision and read MySQL's
                    # binary JSON field as text in the snapshot.
                    columns.append(f"CONVERT({name} USING utf8mb4)")
                else:
                    columns.append(name)
            cursor.execute(f"SELECT {', '.join(columns)} FROM {identifier(table)}")
            for row in cursor:
                write_line(output, [table, row])
        output.flush()


def main():
    import MySQLdb
    import dotenv

    config = os.environ | {
        key: value
        for key, value in dotenv.dotenv_values(".env").items()
        if value is not None
    }
    connection = MySQLdb.connect(
        host=config.get("MYSQL_HOST") or "localhost",
        port=int(config.get("MYSQL_PORT") or "3306"),
        user=config.get("MYSQL_USER", "root"),
        passwd=config.get("MYSQL_PASSWORD") or "",
        db=config.get("MYSQL_DB", "joshproject_db"),
        connect_timeout=8,
        charset="utf8mb4",
    )
    try:
        export_snapshot(connection, sys.stdout)
    finally:
        connection.rollback()
        connection.close()


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        # Database exceptions can expose account names, paths, or row data.
        print(f"MySQL snapshot failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
