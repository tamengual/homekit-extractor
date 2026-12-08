#!/usr/bin/env python3
"""Tests for the --snapshot hook (homekit_snapshot.py); subprocess.run is mocked."""

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, os.path.join(HERE, "fixtures"))

import homed_extract
import homekit_snapshot
from homed_db import NUMBERING_MACOS27, build_db


def stamp(offset_seconds=0.0):
    now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=offset_seconds)
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.app = os.path.join(self.dir, "HomeKitSnapshot.app")
        os.mkdir(self.app)
        self.status_dir = os.path.join(self.dir, "snapshots")
        os.mkdir(self.status_dir)
        self.db = os.path.join(self.status_dir, "core-20260101-000000.sqlite")
        build_db(self.db, NUMBERING_MACOS27, values="opack")

    def fake_open(self, status, returncode=0):
        """A subprocess.run replacement that 'runs the app': writes *status* (a dict, or None for nothing)."""
        def run(cmd, **kwargs):
            self.assertEqual(cmd, ["open", "-W", self.app])
            if status is not None:
                with open(os.path.join(self.status_dir, "last-run.json"), "w") as fh:
                    json.dump(status, fh)
            return subprocess.CompletedProcess(cmd, returncode)
        return mock.patch("homekit_snapshot.subprocess.run", side_effect=run)

    def snapshot(self):
        return homekit_snapshot.take_snapshot(self.app, self.status_dir)

    def ok_status(self, **overrides):
        return {"ok": True, "snapshot": self.db, "error": None, "finishedAt": stamp(5), "appVersion": "1.0", **overrides}

    def test_success_extracts_same_as_db(self):
        with self.fake_open(self.ok_status()):
            path = self.snapshot()
        self.assertEqual(path, self.db)
        drop = ("extractionDate", "databasePath")
        via_snapshot = {k: v for k, v in homed_extract.extract(path).items() if k not in drop}
        via_db = {k: v for k, v in homed_extract.extract(self.db).items() if k not in drop}
        self.assertEqual(via_snapshot, via_db)
        self.assertEqual(via_db["stats"]["totalAutomations"], 2)

    def test_open_nonzero_exit_but_fresh_ok_status_succeeds(self):
        with self.fake_open(self.ok_status(), returncode=1):
            self.assertEqual(self.snapshot(), self.db)

    def test_stale_status_is_an_error(self):
        with self.fake_open(self.ok_status(finishedAt=stamp(-60))):
            with self.assertRaisesRegex(homekit_snapshot.SnapshotError, "stale"):
                self.snapshot()

    def test_failed_run_relays_error(self):
        message = "Full Disk Access is missing: grant it to HomeKitSnapshot.app"
        with self.fake_open(self.ok_status(ok=False, snapshot=None, error=message)):
            with self.assertRaisesRegex(homekit_snapshot.SnapshotError, message):
                self.snapshot()

    def test_missing_status_file(self):
        with self.fake_open(None):
            with self.assertRaisesRegex(homekit_snapshot.SnapshotError, "no status written"):
                self.snapshot()

    def test_app_not_found(self):
        with mock.patch("homekit_snapshot.subprocess.run") as run:
            with self.assertRaisesRegex(homekit_snapshot.SnapshotError, "app not found at"):
                homekit_snapshot.take_snapshot(os.path.join(self.dir, "nope.app"), self.status_dir)
        run.assert_not_called()

    def run_main(self, *argv):
        with mock.patch.object(sys, "argv", ["homed_extract.py", *argv]), \
                mock.patch("sys.stderr", io.StringIO()):
            homed_extract.main()

    def test_snapshot_with_db_is_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_main("--snapshot", "--db", self.db)
        self.assertEqual(ctx.exception.code, 2)

    def test_main_snapshot_failure_exits_nonzero_without_extracting(self):
        out = os.path.join(self.dir, "out.json")
        error = homekit_snapshot.SnapshotError("app not found at x")
        with mock.patch("homekit_snapshot.take_snapshot", side_effect=error):
            with self.assertRaises(SystemExit) as ctx:
                self.run_main("--snapshot", "-o", out)
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertFalse(os.path.exists(out))

    def test_main_snapshot_extracts_the_snapshot(self):
        out = os.path.join(self.dir, "out.json")
        with mock.patch("homekit_snapshot.take_snapshot", return_value=self.db) as take:
            self.run_main("--snapshot", "--snapshot-app", self.app, "-o", out)
        take.assert_called_once_with(self.app)
        with open(out) as fh:
            self.assertEqual(json.load(fh)["databasePath"], self.db)


if __name__ == "__main__":
    unittest.main()
