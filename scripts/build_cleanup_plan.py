#!/usr/bin/env python3
"""Build a reviewable HomeKit cleanup plan from the HomeKitDumper app export.

Use this after you have a backup export (homekit_export.json) and want to tidy
Apple Home while you migrate, or before you start: automations whose trigger
device was removed or re-paired, automations you switched off long ago, and
scenes that no longer control anything.

The plan is plain JSON. Read it, edit it, then copy it to
~/Documents/homekit_cleanup_plan.json and use "Preview cleanup" / "Apply
cleanup" in the app. The app re-checks every item against the live home by
uniqueIdentifier AND name, and skips anything that changed.

Selected by default:
  deleteTriggers     disabled automations, plus enabled event automations that
                     have no trigger events left (orphaned, they never fire)
  deleteEmptyScenes  user-defined scenes with no actions that no surviving
                     automation uses

Usage:
  python3 build_cleanup_plan.py --export homekit_export.json -o homekit_cleanup_plan.json
  python3 build_cleanup_plan.py --export homekit_export.json \\
      --keep "Night Light Schedule" --enable "Sunset, Daily" -o plan.json

Only Python stdlib is used.
"""

from __future__ import annotations

import argparse
import json
import sys


def is_orphaned(automation: dict) -> bool:
    """An event automation with no events left can never fire."""
    trigger = automation.get("trigger") or {}
    return automation.get("type", "event") == "event" and not trigger.get("events")


def build_plan(export: dict, keep: set[str] | None = None, enable: set[str] | None = None,
               include_orphaned: bool = True, include_scenes: bool = True) -> dict:
    keep = keep or set()
    enable = enable or set()
    autos = export.get("automations", [])
    names = {a.get("name") for a in autos}
    unknown = sorted((keep | enable) - names)
    if unknown:
        raise ValueError(f"not in export: {', '.join(unknown)}")

    delete, turn_on = [], []
    for a in autos:
        name = a.get("name", "")
        item = {"id": a["uniqueIdentifier"], "name": name}
        if name in keep:
            continue
        if name in enable:
            if a.get("enabled"):
                continue
            turn_on.append(item)
            continue
        if not a.get("enabled") or (include_orphaned and is_orphaned(a)):
            delete.append(item | {"reason": "disabled" if not a.get("enabled") else "no trigger left"})

    scenes = []
    if include_scenes:
        deleting = {d["id"] for d in delete}
        in_use = {s.get("uniqueIdentifier")
                  for a in autos if a["uniqueIdentifier"] not in deleting
                  for s in a.get("actionSets", [])}
        for s in export.get("scenes", []):
            if (s.get("actionSetType") == "userDefined" and not s.get("actions")
                    and s.get("uniqueIdentifier") not in in_use):
                scenes.append({"id": s["uniqueIdentifier"], "name": s.get("name", "")})

    return {"deleteTriggers": delete, "enableTriggers": turn_on, "deleteEmptyScenes": scenes}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--export", required=True, help="homekit_export.json from the app")
    p.add_argument("-o", "--output", default="homekit_cleanup_plan.json")
    p.add_argument("--keep", action="append", default=[], help="automation name to leave alone (repeatable)")
    p.add_argument("--enable", action="append", default=[], help="disabled automation to switch back on (repeatable)")
    p.add_argument("--no-orphaned", action="store_true", help="do not delete enabled automations with no trigger")
    p.add_argument("--no-scenes", action="store_true", help="do not delete empty scenes")
    args = p.parse_args()

    with open(args.export, encoding="utf-8") as fh:
        export = json.load(fh)
    try:
        plan = build_plan(export, set(args.keep), set(args.enable),
                          include_orphaned=not args.no_orphaned, include_scenes=not args.no_scenes)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=1, ensure_ascii=False)

    print(f"Plan written to {args.output}", file=sys.stderr)
    for d in plan["deleteTriggers"]:
        print(f"  delete   {d['name']}  ({d['reason']})", file=sys.stderr)
    for e in plan["enableTriggers"]:
        print(f"  enable   {e['name']}", file=sys.stderr)
    for s in plan["deleteEmptyScenes"]:
        print(f"  delete scene  {s['name']}", file=sys.stderr)
    print("Review it, then copy to ~/Documents/homekit_cleanup_plan.json and use Preview cleanup in the app.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
