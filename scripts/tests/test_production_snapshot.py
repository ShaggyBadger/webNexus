import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import export_snapshot, load_production_snapshot, load_snapshot
from scripts.production_snapshot_files import (
    require_private_file,
    require_private_output,
)


class ProductionSnapshotTests(unittest.TestCase):
    def test_production_export_preserves_password_and_marks_artifact(self):
        cursor = MagicMock()
        cursor.fetchall.return_value = [("auth", "0001_initial")]
        cursor.__iter__.return_value = iter([(1, "synthetic-password-hash")])
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        tables = {
            "auth_user": {
                "columns": [["id", "bigint"], ["password", "varchar"]],
                "row_count": 1,
            }
        }
        output = io.StringIO()
        with (
            patch.object(export_snapshot, "table_manifest", return_value=tables),
            patch.object(export_snapshot, "source_migration_hashes", return_value={}),
            patch.object(
                export_snapshot.subprocess, "check_output", return_value="a" * 40
            ),
        ):
            export_snapshot.export_snapshot(connection, output, preserve_passwords=True)

        cursor.execute.assert_any_call("SELECT `id`, `password` FROM `auth_user`")
        header, user = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(header["purpose"], "production")
        self.assertEqual(user, ["auth_user", [1, "synthetic-password-hash"]])

    def test_laptop_loader_rejects_production_snapshot_before_migration(self):
        snapshot = MagicMock()
        snapshot.open.return_value.__enter__.return_value = io.StringIO(
            '{"purpose": "production"}'
        )
        with (
            patch.object(load_snapshot, "require_empty_staging_database"),
            patch.object(load_snapshot, "migration_baseline") as baseline,
            self.assertRaisesRegex(ValueError, "purpose"),
        ):
            load_snapshot.load(snapshot, Path("media.jsonl"))
        baseline.assert_not_called()

    def test_laptop_row_import_rejects_unmarked_password_hash(self):
        manifest = {
            "auth_user": {"columns": [["id", "bigint"], ["password", "varchar"]]}
        }
        commands = {"auth_user": ("INSERT", ["bigint", "varchar"])}
        rows = io.StringIO('["auth_user", [1, "synthetic-password-hash"]]')
        cursor = MagicMock()

        with self.assertRaisesRegex(ValueError, "Source passwords"):
            load_snapshot.import_rows(cursor, rows, manifest, commands)

        cursor.executemany.assert_not_called()

    def test_production_loader_requires_correct_target_name(self):
        name = "webnexus_import_20261206150000_cafe4dad"
        connection = MagicMock(vendor="postgresql")
        connection.settings_dict = {"HOST": "db", "NAME": "webnexus"}
        with (
            patch.object(load_production_snapshot, "connection", connection),
            patch.dict(
                load_production_snapshot.os.environ,
                {
                    "DJANGO_SETTINGS_MODULE": load_production_snapshot.PRODUCTION_SETTINGS,
                    "WEBNEXUS_DB_NAME": name,
                },
            ),
            self.assertRaisesRegex(ValueError, "explicitly"),
        ):
            load_production_snapshot.lock_empty_database(name)
        connection.cursor.assert_not_called()

    def test_production_loader_refuses_nonempty_target(self):
        name = "webnexus_import_20261206150000_cafe4dad"
        connection = MagicMock(vendor="postgresql")
        connection.settings_dict = {"HOST": "db", "NAME": name}
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [(name, True), (True,)]
        with (
            patch.object(load_production_snapshot, "connection", connection),
            patch.dict(
                load_production_snapshot.os.environ,
                {
                    "DJANGO_SETTINGS_MODULE": load_production_snapshot.PRODUCTION_SETTINGS,
                    "WEBNEXUS_DB_NAME": name,
                },
            ),
            self.assertRaisesRegex(ValueError, "not empty"),
        ):
            load_production_snapshot.lock_empty_database(name)

    def test_private_artifacts_reject_public_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "snapshot.jsonl"
            require_private_output(snapshot)
            snapshot.touch(mode=0o600)
            require_private_file(snapshot)
            with self.assertRaisesRegex(ValueError, "exists"):
                require_private_output(snapshot)
            snapshot.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private"):
                require_private_file(snapshot)
            link = snapshot.with_name("linked.jsonl")
            link.symlink_to(snapshot)
            with self.assertRaisesRegex(ValueError, "private"):
                require_private_file(link)
