import datetime
import io
import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts import export_snapshot
from scripts import load_snapshot


class SnapshotFormatTests(unittest.TestCase):
    def test_scalar_types_keep_source_precision(self):
        utc = datetime.timezone.utc
        typed_values = (
            (Decimal("147.032500"), "numeric", Decimal("147.032500")),
            (
                datetime.datetime(2026, 1, 2, 3, 4, 5, 123457),
                "timestamp with time zone",
                datetime.datetime(2026, 1, 2, 3, 4, 5, 123457, tzinfo=utc),
            ),
            (
                datetime.timedelta(hours=6, microseconds=432109),
                "time without time zone",
                datetime.time(6, microsecond=432109),
            ),
            (b"\x00\xff", "bytea", b"\x00\xff"),
            (
                '{"value": 0.12345678901234567890}',
                "jsonb",
                '{"value": 0.12345678901234567890}',
            ),
            ("α", "text", "α"),
            (None, "jsonb", None),
            (1, "boolean", True),
        )
        for value, destination, expected in typed_values:
            with self.subTest(destination=destination):
                encoded = json.dumps(value, default=export_snapshot.encode)
                self.assertEqual(
                    load_snapshot.decode(json.loads(encoded), destination), expected
                )

    def test_export_replaces_passwords_and_reads_json_as_utf8_text(self):
        cursor = MagicMock()
        cursor.fetchall.return_value = [("auth", "0001_initial")]
        cursor.__iter__.side_effect = [iter([(1, "!")]), iter([(1, '{"amount": 0.1}')])]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        tables = {
            "auth_user": {
                "columns": [["id", "bigint"], ["password", "varchar"]],
                "row_count": 1,
            },
            "other": {"columns": [["id", "bigint"], ["data", "json"]], "row_count": 1},
        }
        output = io.StringIO()
        with (
            patch.object(export_snapshot, "table_manifest", return_value=tables),
            patch.object(export_snapshot, "source_migration_hashes", return_value={}),
            patch.object(
                export_snapshot.subprocess, "check_output", return_value="a" * 40
            ),
        ):
            export_snapshot.export_snapshot(connection, output)

        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY", queries)
        self.assertIn("SELECT `id`, '!' AS `password` FROM `auth_user`", queries)
        self.assertIn(
            "SELECT `id`, CONVERT(`data` USING utf8mb4) FROM `other`", queries
        )
        header, user, other = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(header["source_commit"], "a" * 40)
        self.assertEqual(user, ["auth_user", [1, "!"]])
        self.assertEqual(other, ["other", [1, '{"amount": 0.1}']])

    def test_only_known_legacy_entries_and_an_empty_retired_table_are_accepted(self):
        replacement = ("siteintel", "0011_handdrawnmap")
        graph = SimpleNamespace(nodes={replacement: object()})
        table = {"row_count": 0}
        header = {
            "migrations": [replacement, load_snapshot.LEGACY_SKETCH],
            "tables": {load_snapshot.LEGACY_SKETCH_TABLE: table},
        }

        self.assertEqual(
            load_snapshot.current_source_schema(header, graph), ({replacement}, {})
        )
        table["row_count"] = 1
        with self.assertRaisesRegex(ValueError, "contains records"):
            load_snapshot.current_source_schema(header, graph)

        table["row_count"] = 0
        header["migrations"].remove(replacement)
        with self.assertRaisesRegex(ValueError, "unavailable locally"):
            load_snapshot.current_source_schema(header, graph)

        header["migrations"] = [replacement, ("siteintel", "0011_unknown")]
        with self.assertRaisesRegex(ValueError, "unavailable locally"):
            load_snapshot.current_source_schema(header, graph)
