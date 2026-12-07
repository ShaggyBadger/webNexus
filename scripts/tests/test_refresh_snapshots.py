import fcntl
import json
from pathlib import Path
from subprocess import CalledProcessError
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import refresh_snapshots as refresh


FIRST = "initial"
SECOND = "20261205123456_abcd0123"
THIRD = "20261205123457_abcd0123"


class RefreshSelectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        state = root / ".webnexus-local"
        copies = state / "copies"
        self.enterContext(
            patch.multiple(
                refresh,
                ROOT=root,
                STATE=state,
                COPIES=copies,
                REPORTS=state / "reports",
                SELECTION=state / "active.env",
                JOURNAL=state / "activation.json",
            )
        )
        for copy_id in (FIRST, SECOND, THIRD):
            (copies / copy_id / "media").mkdir(parents=True)
        self.compose = self.enterContext(patch.object(refresh, "compose"))
        self.start_web = self.enterContext(patch.object(refresh, "start_web"))
        refresh.select_copy(FIRST, "")

    def test_activation_switches_database_and_media_in_one_selection(self):
        self.start_web.side_effect = lambda current: self.assertEqual(
            refresh.selection(), (current, FIRST)
        )
        refresh.activate(SECOND, FIRST, "")
        self.assertEqual(refresh.selection(), (SECOND, FIRST))
        self.assertFalse(refresh.JOURNAL.exists())

    def test_unhealthy_activation_restores_current_and_previous(self):
        refresh.select_copy(SECOND, FIRST)
        self.start_web.side_effect = [refresh.RefreshError("health check failed"), None]
        with self.assertRaisesRegex(refresh.RefreshError, "health check failed"):
            refresh.activate(THIRD, SECOND, FIRST)
        self.assertEqual(refresh.selection(), (SECOND, FIRST))
        self.assertFalse(refresh.JOURNAL.exists())

    def test_interrupted_activation_restores_last_working_selection(self):
        refresh.select_copy(SECOND, FIRST)
        refresh.JOURNAL.write_text(json.dumps({"current": FIRST, "previous": ""}))
        refresh.restore_interrupted_activation()
        self.assertEqual(refresh.selection(), (FIRST, ""))
        self.start_web.assert_called_once_with(FIRST)
        self.assertFalse(refresh.JOURNAL.exists())

    def test_running_refresh_locks_out_a_second_attempt(self):
        with (refresh.STATE / "refresh.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with (
                patch.object(sys, "argv", ["refresh"]),
                patch.object(refresh, "require_local_docker"),
                self.assertRaisesRegex(refresh.RefreshError, "already running"),
            ):
                refresh.main()
        self.compose.assert_not_called()

    def test_rollback_does_not_connect_to_linode(self):
        refresh.select_copy(SECOND, FIRST)
        with (
            patch.object(sys, "argv", ["refresh", "--rollback"]),
            patch.object(refresh, "require_local_docker"),
            patch.object(refresh, "remote_connection") as connection,
        ):
            refresh.main()
        self.assertEqual(refresh.selection(), (FIRST, SECOND))
        connection.assert_not_called()

    def test_rollback_keeps_active_copy_when_previous_schema_is_outdated(self):
        refresh.select_copy(SECOND, FIRST)
        self.compose.side_effect = CalledProcessError(1, ["docker", "compose"])
        with (
            patch.object(sys, "argv", ["refresh", "--rollback"]),
            patch.object(refresh, "require_local_docker"),
            self.assertRaisesRegex(refresh.RefreshError, "migration check"),
        ):
            refresh.main()
        self.assertEqual(refresh.selection(), (SECOND, FIRST))
        self.start_web.assert_not_called()
