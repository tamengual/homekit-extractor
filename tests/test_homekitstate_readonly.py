"""The HomeKitState app must never reference a HomeKit API that changes a home."""

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "check_homekitstate_readonly.sh"


def run(*args):
    return subprocess.run([str(SCRIPT), *args], capture_output=True, text=True)


def test_app_sources_are_read_only():
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr


def test_checker_catches_mutating_calls(tmp_path):
    for line in [
        "characteristic.writeValue(true) { _ in }",
        "home.addAccessory(accessory) { _ in }",
        "home.executeActionSet(set) { _ in }",
        "accessory.identify { _ in }",
        "characteristic.enableNotification(true) { _ in }",
    ]:
        (tmp_path / "Bad.swift").write_text(line + "\n")
        assert run(str(tmp_path)).returncode == 1, line
