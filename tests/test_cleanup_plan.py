#!/usr/bin/env python3
"""Tests for build_cleanup_plan.py."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from build_cleanup_plan import build_plan  # noqa: E402

SENSOR_EVENT = {"eventType": "characteristic", "accessoryName": "Hall Motion"}


def auto(uid, name, enabled=True, events=None, scenes=()):
    return {
        "uniqueIdentifier": uid, "name": name, "enabled": enabled, "type": "event",
        "trigger": {"events": list(events or [])},
        "actionSets": [{"uniqueIdentifier": s, "name": s, "actionSetType": "userDefined"} for s in scenes],
    }


def scene(uid, name, actions=0, kind="userDefined"):
    return {"uniqueIdentifier": uid, "name": name, "actionSetType": kind,
            "actions": [{"type": "characteristicWrite"}] * actions}


EXPORT = {
    "automations": [
        auto("A1", "Hall lights on motion", events=[SENSOR_EVENT], scenes=["S-empty-used"]),
        auto("A2", "Old button press", enabled=False),
        auto("A3", "Lost its sensor", events=[]),
        auto("A4", "Seasonal sunset", enabled=False, events=[{"eventType": "significantTime"}]),
        auto("A5", "Uses dead scene", enabled=False, scenes=["S-empty-dead"]),
    ],
    "scenes": [
        scene("S-full", "Movie Night", actions=3),
        scene("S-empty-used", "Placeholder In Use"),
        scene("S-empty-dead", "Dead Scene"),
        scene("S-builtin", "Leave Home", kind="homeDeparture"),
    ],
}


class BuildPlanTest(unittest.TestCase):
    def ids(self, items):
        return sorted(i["id"] for i in items)

    def test_defaults(self):
        plan = build_plan(EXPORT)
        self.assertEqual(self.ids(plan["deleteTriggers"]), ["A2", "A3", "A4", "A5"])
        self.assertEqual(plan["enableTriggers"], [])
        # Used by a surviving automation, has actions, or built-in: all kept.
        self.assertEqual(self.ids(plan["deleteEmptyScenes"]), ["S-empty-dead"])

    def test_reasons(self):
        reasons = {d["id"]: d["reason"] for d in build_plan(EXPORT)["deleteTriggers"]}
        self.assertEqual(reasons["A2"], "disabled")
        self.assertEqual(reasons["A3"], "no trigger left")

    def test_keep_and_enable(self):
        plan = build_plan(EXPORT, keep={"Old button press"}, enable={"Seasonal sunset"})
        self.assertEqual(self.ids(plan["deleteTriggers"]), ["A3", "A5"])
        self.assertEqual(self.ids(plan["enableTriggers"]), ["A4"])

    def test_kept_automation_protects_its_scene(self):
        plan = build_plan(EXPORT, keep={"Uses dead scene"})
        self.assertEqual(plan["deleteEmptyScenes"], [])

    def test_no_orphaned_no_scenes(self):
        plan = build_plan(EXPORT, include_orphaned=False, include_scenes=False)
        self.assertEqual(self.ids(plan["deleteTriggers"]), ["A2", "A4", "A5"])
        self.assertEqual(plan["deleteEmptyScenes"], [])

    def test_unknown_name_is_an_error(self):
        with self.assertRaises(ValueError):
            build_plan(EXPORT, keep={"Not A Real Automation"})


if __name__ == "__main__":
    unittest.main()
