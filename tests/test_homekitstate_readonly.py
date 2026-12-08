"""The HomeKitState app must never reference a HomeKit API that changes a home."""

import os
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "scripts", "check_homekitstate_readonly.sh")


def run(*args):
    return subprocess.run([SCRIPT, *args], capture_output=True, text=True)


class ReadOnlyCheckerTest(unittest.TestCase):
    def test_app_sources_are_read_only(self):
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_checker_catches_mutating_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            for line in [
                "characteristic.writeValue(true) { _ in }",
                "home.addAccessory(accessory) { _ in }",
                "home.executeActionSet(set) { _ in }",
                "accessory.identify { _ in }",
                "characteristic.enableNotification(true) { _ in }",
                "home.unblockAccessory(accessory) { _ in }",
                "trigger.enable(true) { _ in }",
            ]:
                with open(os.path.join(tmp, "Bad.swift"), "w") as fh:
                    fh.write(line + "\n")
                self.assertEqual(run(tmp).returncode, 1, line)


if __name__ == "__main__":
    unittest.main()
