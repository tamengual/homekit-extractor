"""Run HomeKitSnapshot.app and return the path of the snapshot it made.

The app holds Full Disk Access; callers need none. It must be started through
LaunchServices (`open`), never by executing the inner binary, or the terminal
becomes the responsible process. `open -W` relays no output or reliable exit
status, so only the app's last-run.json decides the outcome.
"""

import datetime
import json
import os
import subprocess

DEFAULT_APPS = ("~/Applications/HomeKitSnapshot.app", "/Applications/HomeKitSnapshot.app")
DEFAULT_STATUS_DIR = "~/Library/Application Support/homekit-extractor/snapshots"
TIMEOUT_SECONDS = 120


class SnapshotError(Exception):
    pass


def _parse_time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def take_snapshot(app=None, status_dir=DEFAULT_STATUS_DIR):
    """Run the app and return the new snapshot's path. Raises SnapshotError on any failure."""
    candidates = [app] if app else list(DEFAULT_APPS)
    app = next((p for p in map(os.path.expanduser, candidates) if os.path.isdir(p)), None)
    if app is None:
        raise SnapshotError("app not found at " + " or ".join(candidates))
    status_path = os.path.join(os.path.expanduser(status_dir), "last-run.json")

    started = datetime.datetime.now(datetime.timezone.utc)
    try:
        # open's exit code is ignored on purpose: only the status file decides.
        subprocess.run(["open", "-W", app], timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise SnapshotError(f"HomeKitSnapshot.app did not finish within {TIMEOUT_SECONDS} s")

    try:
        with open(status_path, encoding="utf-8") as fh:
            status = json.load(fh)
        finished = _parse_time(status["finishedAt"])
    except (OSError, ValueError, KeyError, TypeError):
        raise SnapshotError(f"no status written ({status_path} missing or unreadable)")
    if finished.tzinfo is None or finished <= started:
        raise SnapshotError(f"no status written by this run (last-run.json finishedAt {status['finishedAt']} is stale)")
    if not status.get("ok"):
        raise SnapshotError(status.get("error") or "snapshot failed without a message")
    if not status.get("snapshot"):
        raise SnapshotError("status says ok but names no snapshot")
    return status["snapshot"]
