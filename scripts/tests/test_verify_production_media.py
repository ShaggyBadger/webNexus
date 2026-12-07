from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.verify_production_media import verify_copy


class VerifyProductionMediaTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source = root / "source"
        self.destination = root / "destination"
        self.references = root / "references.jsonl"
        self.report = root / "report.json"
        for media in (self.source, self.destination):
            media.mkdir()
            (media / "chart.pdf").write_bytes(b"example PDF")
        self.references.write_text(
            "\n".join(
                json.dumps(
                    {
                        "path": name,
                        "kind": "document",
                        "status": "ACTIVE",
                        "sha256": checksum,
                    }
                )
                for name, checksum in (
                    ("chart.pdf", sha256(b"example PDF").hexdigest()),
                    ("previously-missing.pdf", None),
                )
            )
        )

    def test_reports_missing_source_file_when_the_copies_match(self):
        verify_copy(self.source, self.destination, self.references, self.report)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["files"], 1)
        self.assertEqual(report["missing_source"][0]["path"], "previously-missing.pdf")

    def test_rejects_changed_staged_contents_and_writes_no_report(self):
        (self.destination / "chart.pdf").write_bytes(b"changed PDF")
        with self.assertRaisesRegex(ValueError, "staged media does not match"):
            verify_copy(self.source, self.destination, self.references, self.report)
        self.assertFalse(self.report.exists())

    def test_rejects_a_stale_database_checksum(self):
        for media in (self.source, self.destination):
            (media / "chart.pdf").write_bytes(b"changed PDF")
        with self.assertRaisesRegex(ValueError, "does not match the checksum"):
            verify_copy(self.source, self.destination, self.references, self.report)
        self.assertFalse(self.report.exists())
