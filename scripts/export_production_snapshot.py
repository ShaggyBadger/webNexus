"""Export a private production snapshot from a MySQL restore on the server."""

import argparse
import os
import sys
from pathlib import Path

if __package__:
    from .export_snapshot import export_snapshot
    from .production_snapshot_files import require_private_file, require_private_output
else:
    from export_snapshot import export_snapshot
    from production_snapshot_files import require_private_file, require_private_output


def export(mysql_config, snapshot):
    import MySQLdb
    from dotenv import dotenv_values

    require_private_file(mysql_config)
    require_private_output(snapshot)
    config = dotenv_values(mysql_config, interpolate=False)
    for key in ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DB"):
        if not config.get(key):
            raise ValueError(f"MySQL source configuration requires {key}")
    connection = MySQLdb.connect(
        host=config["MYSQL_HOST"],
        port=int(config["MYSQL_PORT"]),
        user=config["MYSQL_USER"],
        passwd=config["MYSQL_PASSWORD"],
        db=config["MYSQL_DB"],
        connect_timeout=8,
        charset="utf8mb4",
    )
    try:
        output = open(snapshot, "x", encoding="utf-8", opener=private_opener)
        try:
            with output:
                export_snapshot(connection, output, preserve_passwords=True)
        except BaseException:
            snapshot.unlink()
            raise
    finally:
        connection.rollback()
        connection.close()


def private_opener(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql-config", required=True, type=Path)
    parser.add_argument("--snapshot", required=True, type=Path)
    args = parser.parse_args()
    try:
        export(args.mysql_config, args.snapshot)
    except (Exception, KeyboardInterrupt) as error:
        print(
            f"Production snapshot export failed ({type(error).__name__})",
            file=sys.stderr,
        )
        return 1
    print("Private production snapshot exported")
    return 0


if __name__ == "__main__":
    sys.exit(main())
