#!/usr/bin/env python3
"""Tests for homekit_state.py: summary from an invented home, wrapper with open/lsof mocked."""

import contextlib
import datetime
import io
import json
import os
import plistlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import homekit_state as hs

HAP = "-0000-1000-8000-0026BB765291"


def uuid(short):
    return short.rjust(8, "0") + HAP


def char(short, value, source="live", fmt="uint8", **extra):
    return dict({"type": uuid(short), "value": value, "source": source, "read_ok": source == "live",
                 "metadata": {"format": fmt}}, **extra)


def acc(name, room, service, chars, reachable=True):
    return {"name": name, "room": room, "isReachable": reachable, "category": {"localizedDescription": "Other"},
            "services": [{"type": uuid("3E"), "name": name, "characteristics": [char("23", name, fmt="string")]},
                         {"type": uuid(service), "name": name, "characteristics": chars}]}


def invented_home():
    accessories = [
        acc("Pendant", "Kitchen", "43", [char("25", True, fmt="bool"), char("8", 40, fmt="int")]),
        acc("Counter", "Kitchen", "43", [char("25", True, fmt="bool"), char("8", 1, fmt="int", raw_type="bool")]),
        acc("Sink", "Kitchen", "43", [char("25", False, fmt="bool"), char("8", 0, fmt="int", raw_type="bool")]),
        acc("Back Door", "Kitchen", "80", [char("6A", 1)]),
        acc("Window", "Kitchen", "80", [char("6A", 0)]),
        acc("Pantry", "Kitchen", "80", [char("6A", None, source="none")]),
        acc("Cellar", "Kitchen", "80", [char("6A", 7)]),
        acc("Front Door", "Hall", "45", [char("1D", 1), char("1E", 1)]),
        acc("Side Door", "Hall", "45", [char("1D", 0)]),
        acc("Shed Lock", "Hall", "45", [char("1D", 2)]),
        acc("Gate Lock", "Hall", "45", [char("1D", 3)]),
        acc("Heat Pump", "Hall", "4A", [char("11", 20.5, fmt="float"), char("35", 21.0, fmt="float"),
                                        char("33", 3), char("F", 2), char("36", 0)]),
        acc("Radiator", "Hall", "4A", [char("11", 18, fmt="float"), char("35", 19.5, fmt="float"),
                                       char("33", 0), char("F", 0)]),
        acc("Porch Light", "Porch", "49", [char("25", True, source="cached", fmt="bool")]),
        acc("Porch Motion", "Porch", "85", [char("22", True, fmt="bool")]),
        acc("Yard Motion", "Porch", "85", [char("22", 0, fmt="bool")]),
        acc("Carport", "Porch", "41", [char("E", 0)]),
        acc("Barn", "Porch", "41", [char("E", 1)]),
        acc("Buttons", "Porch", "89", [char("73", None, source="none")]),
        acc("Desk Lamp", "Study", "47", [char("25", False, fmt="bool")], reachable=False),
    ]
    return {"generatedAt": "2026-01-01T12:00:00Z", "complete": False, "readSeconds": 3.2,
            "counts": {}, "homes": [{"name": "Test Home", "accessories": accessories}]}


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.lines = hs.summarize(invented_home())
        self.text = "\n".join(self.lines)

    def test_header_and_incomplete_line(self):
        self.assertEqual(self.lines[0], "HomeKit state read at 2026-01-01T12:00:00Z (3.2 s)")
        # Pantry (no value), Porch Light (cached), Desk Lamp (unreachable).
        self.assertEqual(self.lines[-1], "incomplete: 3 values not read live (marked last known or unknown)")

    def test_non_live_values_are_marked(self):
        self.assertIn("  Porch Light: switch on (last known)", self.lines)
        self.assertIn("  Desk Lamp: outlet off (last known)", self.lines)
        self.assertIn("unreachable (values last known): Desk Lamp", self.lines)
        self.assertIn("  Pantry: contact unknown", self.lines)

    def test_lights_and_collapse(self):
        self.assertIn("Kitchen: 1 contact closed, 1 light off", self.lines)
        self.assertIn("  Pendant: light on 40%", self.lines)
        self.assertIn("  Counter: light on 1%", self.lines)
        self.assertNotIn("Sink", self.text)

    def test_enums_both_ends_and_unknown(self):
        for line in ["  Back Door: contact open", "  Cellar: contact unknown (7)",
                     "  Front Door: lock locked", "  Side Door: lock unlocked",
                     "  Shed Lock: lock jammed", "  Gate Lock: lock unknown",
                     "  Heat Pump: thermostat 20.5°C, target 21°C (auto mode, cooling)",
                     "  Radiator: thermostat 18°C, target 19.5°C (off mode, idle)",
                     "  Porch Motion: motion detected", "  Carport: garage open",
                     "Porch: 1 garage door closed, 1 motion sensor clear"]:
            self.assertIn(line, self.lines)
        self.assertNotIn("Buttons", self.text)

    def test_fahrenheit_when_display_units_say_so(self):
        doc = invented_home()
        doc["homes"][0]["accessories"][11]["services"][1]["characteristics"][4]["value"] = 1
        self.assertIn("  Heat Pump: thermostat 68.9°F, target 69.8°F (auto mode, cooling)", hs.summarize(doc))

    def test_name_filter_applies_to_unreachable_footer(self):
        self.assertIn("unreachable (values last known): Desk Lamp", hs.summarize(invented_home(), name="lamp"))
        self.assertFalse(any(l.startswith("unreachable") for l in hs.summarize(invented_home(), name="door")))

    def test_filters(self):
        lines = hs.summarize(invented_home(), room="KITCHEN")
        self.assertIn("Kitchen: 1 contact closed, 1 light off", lines)
        self.assertFalse(any(line.startswith(("Hall", "Porch")) for line in lines))
        lines = hs.summarize(invented_home(), name="door")
        self.assertEqual(sorted(l for l in lines if l.startswith("  ")),
                         ["  Back Door: contact open", "  Front Door: lock locked", "  Side Door: lock unlocked"])
        self.assertEqual(lines[-1], "complete: every value shown was read live")
        self.assertEqual(hs.summarize(invented_home(), room="Attic")[1], "no matching accessories")


def one(service, chars, reachable=True):
    """Summary lines for a home holding one accessory named X in room R."""
    doc = {"generatedAt": "t", "readSeconds": 1, "homes": [{"accessories": [acc("X", "R", service, chars, reachable)]}]}
    return hs.summarize(doc)


class MappingTest(unittest.TestCase):
    """Expected strings follow the meanings in HomeKit's HMCharacteristicDefines.h."""

    def check(self, service, chars, line, incomplete=0):
        lines = one(service, chars)
        self.assertIn(line, lines)
        self.assertEqual(lines[-1], f"incomplete: {incomplete} values not read live (marked last known or unknown)"
                         if incomplete else "complete: every value shown was read live")

    def test_security_system(self):
        for value, text in enumerate(["armed stay", "armed away", "armed night", "disarmed", "triggered"]):
            self.check("7E", [char("66", value)], f"  X: security {text}")

    def test_occupancy_leak_smoke(self):
        for service, ctype, kind in (("86", "71", "occupancy"), ("83", "70", "leak"), ("87", "76", "smoke")):
            self.check(service, [char(ctype, 1)], f"  X: {kind} detected")
            self.check(service, [char(ctype, 0)], f"R: 1 {kind} sensor clear")

    def test_window_covering_fan_humidity(self):
        self.check("8C", [char("6D", 40)], "  X: covering open 40%")
        self.check("8C", [char("6D", 0)], "R: 1 covering closed")
        self.check("B7", [char("B0", 1), char("29", 50, fmt="float")], "  X: fan on 50%")
        self.check("B7", [char("B0", 0)], "R: 1 fan off")
        self.check("82", [char("10", 45, fmt="float")], "  X: humidity 45%")
        self.check("82", [char("10", None, source="none", fmt="float")], "  X: humidity unknown", incomplete=1)
        self.check("8A", [char("11", "warm", fmt="float")], "  X: temperature unknown", incomplete=1)

    def test_thermostat_heat_and_cool(self):
        temps = [char("11", 19, fmt="float"), char("35", 21, fmt="float")]
        self.check("4A", temps + [char("33", 1), char("F", 1)], "  X: thermostat 19°C, target 21°C (heat mode, heating)")
        self.check("4A", temps + [char("33", 2), char("F", 0)], "  X: thermostat 19°C, target 21°C (cool mode, idle)")

    def test_cached_but_reachable_stays_listed(self):
        self.check("80", [char("6A", 0, source="cached")], "  X: contact closed (last known)", incomplete=1)
        self.check("43", [char("25", False, source="cached", fmt="bool")], "  X: light off (last known)", incomplete=1)

    def test_missing_characteristic_and_string_value(self):
        self.check("45", [], "  X: lock unknown", incomplete=1)
        self.check("80", [char("6A", "0")], "  X: contact unknown", incomplete=1)
        self.check("49", [char("25", "0", fmt="bool")], "  X: switch unknown", incomplete=1)


class FakeOpen:
    """Stands in for `open -n -g -W --stdout OUT --stderr ERR APP`: writes the app's output."""

    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode, self.dirs = stdout, stderr, returncode, []

    def __call__(self, args, **kwargs):
        out, err = args[args.index("--stdout") + 1], args[args.index("--stderr") + 1]
        self.dirs.append(os.path.dirname(out))
        for path, text in ((out, self.stdout), (err, self.stderr)):
            with open(path, "w") as fh:
                fh.write(text)
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = self.returncode
        return proc


NOISE = "2026-01-01 12:00:00.000 HomeKitState[1:2] Unable to find global key UIWindow\n" * 3


class WrapperTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = os.path.join(tmp.name, "HomeKitState.app")
        os.mkdir(self.app)

    def run_main(self, fake, *args, holders=None):
        out, err = io.StringIO(), io.StringIO()
        calls = iter(holders or [[4242]])
        with mock.patch.object(hs.subprocess, "Popen", fake), \
                mock.patch.object(hs, "holders", lambda path: next(calls, [])), \
                mock.patch.object(hs.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hs.main(["--app", self.app, *args])
        for d in fake.dirs:
            self.assertFalse(os.path.exists(d), "temp dir left behind")
        return code, out.getvalue(), err.getvalue()

    def test_success_summary_and_json_passthrough(self):
        text = json.dumps(invented_home(), indent=2)
        code, out, _ = self.run_main(FakeOpen(stdout=text))
        self.assertEqual(code, 0)
        self.assertIn("  Front Door: lock locked", out)
        code, out, _ = self.run_main(FakeOpen(stdout=text), "--json")
        self.assertEqual((code, out), (0, text))

    def test_app_missing(self):
        code, _, err = self.run_main(FakeOpen(), "--app", "/nonexistent/HomeKitState.app")
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

    def test_denied(self):
        stderr = NOISE + "HomeKitState: error=denied HomeKit access not authorized (authorizationStatus=1)\n"
        code, out, err = self.run_main(FakeOpen(stderr=stderr, returncode=1))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("System Settings > Privacy & Security > HomeKit", err)

    def test_homes_timeout_and_unknown_token(self):
        code, _, err = self.run_main(FakeOpen(stderr="HomeKitState: error=homes_timeout timed out\n"))
        self.assertEqual(code, 4)
        code, _, err = self.run_main(FakeOpen(stderr="HomeKitState: error=surprise odd\n"))
        self.assertEqual(code, 1)
        self.assertIn("app said: error=surprise odd", err)

    def test_malformed_output(self):
        code, _, err = self.run_main(FakeOpen(stdout='{"homes": [', stderr=NOISE))
        self.assertEqual(code, 6)
        self.assertIn("no valid JSON", err)

    def test_timeout_stops_the_app(self):
        with mock.patch.object(hs.os, "kill") as kill:
            code, _, err = self.run_main(FakeOpen(), "--timeout", "0.05", holders=iter(lambda: [4243], None))
        self.assertEqual(code, 7)
        kill.assert_any_call(4243, hs.signal.SIGTERM)
        self.assertIn("did not finish", err)

    def test_did_not_launch(self):
        with mock.patch.object(hs, "LAUNCH_GRACE", 0):
            code, _, err = self.run_main(FakeOpen(returncode=0), holders=[[]] * 1000)
            self.assertEqual(code, 8)
            self.assertIn("did not launch or crashed at start", err)
            # Never seen, but it wrote something: judge the output instead of waiting.
            code, _, err = self.run_main(FakeOpen(stdout="{", stderr=NOISE), holders=[[]] * 1000)
            self.assertEqual(code, 6)

    def test_profile_expiry(self):
        os.makedirs(os.path.join(self.app, "Contents"))
        open(os.path.join(self.app, "Contents", "embedded.provisionprofile"), "w").close()
        now = datetime.datetime(2026, 6, 1)
        for days, expired in ((-1, True), (10, False)):
            plist = plistlib.dumps({"ExpirationDate": now + datetime.timedelta(days=days)})
            err = io.StringIO()
            with mock.patch.object(hs.subprocess, "run", return_value=mock.Mock(stdout=plist)), \
                    contextlib.redirect_stderr(err):
                if expired:
                    with self.assertRaisesRegex(hs.StateError, "expired on 2026-05-31"):
                        hs.check_profile(self.app, now=now)
                else:
                    hs.check_profile(self.app, now=now)
                    self.assertIn("expires on 2026-06-11", err.getvalue())


if __name__ == "__main__":
    unittest.main()
