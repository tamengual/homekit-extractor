#!/usr/bin/env python3
"""Print the live state of every HomeKit accessory, read by HomeKitState.app.

Default: a room-by-room summary. --json: the app's JSON document unchanged.
Read-only; nothing is stored (the app's output goes to a private temp dir that
is deleted). Values not read live this run are marked "last known" or
"unknown", never shown as current.

The app must be started through LaunchServices (`open`), not by running the
inner binary. `open -W` relays no exit code, so the outcome comes from the
app's stdout (JSON) or its one `HomeKitState: error=<token> ...` stderr line.

Exit codes: 0 ok, 1 app missing / profile expired / other, 2 HomeKit access
denied, 3 no homes, 4 HomeKit timed out, 5 app could not encode JSON,
6 no valid output, 7 timed out (app stopped), 8 app did not launch.
"""

import argparse
import datetime
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

DEFAULT_APPS = ("~/Applications/HomeKitState.app", "/Applications/HomeKitState.app")
DEFAULT_TIMEOUT = 300  # first run waits for the HomeKit prompt; app limits are 180 s + 60 s
LAUNCH_GRACE = 5
POLL_SECONDS = 0.25
PROFILE_WARN_DAYS = 30
REBUILD = "rebuild with scripts/build_homekitstate.sh and reinstall"

APP_ERRORS = {
    "denied": (2, "HomeKit access is not allowed for HomeKitState. Allow it in "
                  "System Settings > Privacy & Security > HomeKit, then run again."),
    "no_homes": (3, "HomeKit returned no homes for this Mac's Apple Account."),
    "homes_timeout": (4, "HomeKit did not deliver homes in time. If a HomeKit permission "
                         "prompt is showing, allow it and run again; otherwise homed may be stuck."),
    "encoding": (5, "HomeKitState could not encode the state as JSON (app bug)."),
}


class StateError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


# ---- running the app ----------------------------------------------------

def find_app(path=None):
    candidates = [path] if path else list(DEFAULT_APPS)
    for candidate in map(os.path.expanduser, candidates):
        if os.path.isdir(candidate):
            return candidate
    raise StateError("HomeKitState.app not found at " + " or ".join(candidates)
                     + f"; {REBUILD} (see README, Live state)")


def check_profile(app, now=None):
    """Fail if the app's development profile has expired; warn within 30 days."""
    path = os.path.join(app, "Contents", "embedded.provisionprofile")
    if not os.path.exists(path):
        return
    result = subprocess.run(["security", "cms", "-D", "-i", path], capture_output=True)
    try:
        expires = plistlib.loads(result.stdout)["ExpirationDate"]
    except Exception:
        print("homekit_state: warning: could not read the app's provisioning profile", file=sys.stderr)
        return
    now = now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)  # plistlib: naive UTC
    if expires <= now:
        raise StateError(f"HomeKitState's development profile expired on {expires:%Y-%m-%d}; {REBUILD}")
    if expires - now < datetime.timedelta(days=PROFILE_WARN_DAYS):
        print(f"homekit_state: warning: HomeKitState's development profile expires on "
              f"{expires:%Y-%m-%d}; {REBUILD} before then", file=sys.stderr)


def holders(path):
    """PIDs of processes that have `path` open (the app writing this run's stdout)."""
    result = subprocess.run(["lsof", "-t", path], capture_output=True, text=True)
    return [int(pid) for pid in result.stdout.split()]


def app_error(err_text):
    for line in err_text.splitlines():
        if line.startswith("HomeKitState: "):
            return line[len("HomeKitState: "):]
    return None


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _parses(text):
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


def _stop(pids):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(1)


def run_app(app, timeout=DEFAULT_TIMEOUT):
    """Run the app once; return its JSON text. Raises StateError on any failure."""
    tmp = tempfile.mkdtemp(prefix="homekit_state.")
    try:
        out, err = os.path.join(tmp, "out.json"), os.path.join(tmp, "err.txt")
        for path in (out, err):
            open(path, "w").close()
        # open's exit code and its "Unable to block on application" message are
        # ignored: completion is "no process holds out.json any more".
        opener = subprocess.Popen(
            ["open", "-n", "-g", "-W", "--stdout", out, "--stderr", err, app],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        start, seen = time.monotonic(), False
        while True:
            pids = holders(out)
            seen = seen or bool(pids)
            if not pids and (app_error(_read(err)) is not None or _parses(_read(out))
                             or (seen and opener.poll() is not None)):
                break
            elapsed = time.monotonic() - start
            if not seen and elapsed > LAUNCH_GRACE and opener.poll() is not None:
                if not _read(out) and not _read(err):
                    raise StateError("HomeKitState did not launch or crashed at start (check signing/"
                                     "profile, or Console for a crash report)", 8)
                break  # it ran and exited between polls: judge what it wrote
            if elapsed > timeout:
                _stop(pids + ([opener.pid] if opener.poll() is None else []))
                raise StateError(f"HomeKitState did not finish within {timeout:g} s and was stopped", 7)
            time.sleep(POLL_SECONDS)
        try:
            opener.wait(timeout=5)
        except subprocess.TimeoutExpired:
            opener.kill()
        line = app_error(_read(err))
        if line is not None:
            token = line.split(" ", 1)[0][len("error="):] if line.startswith("error=") else ""
            code, message = APP_ERRORS.get(token, (1, "HomeKitState failed."))
            raise StateError(f"{message}\n  app said: {line}", code)
        text = _read(out)
        if not _parses(text):
            raise StateError("HomeKitState produced no valid JSON (it may have crashed); run again", 6)
        return text
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- summary --------------------------------------------------------------

HAP_SUFFIX = "-0000-1000-8000-0026BB765291"

# Service type (short HAP UUID) -> category. Other types (89 Stateless
# Programmable Switch, CC Label, D9 Input Source, custom) are not summarized.
SERVICES = {"43": "light", "49": "switch", "47": "outlet", "45": "lock", "4A": "thermostat",
            "8C": "covering", "41": "garage", "40": "fan", "B7": "fan", "7E": "security",
            "80": "contact", "85": "motion", "86": "occupancy", "83": "leak", "87": "smoke",
            "8A": "temperature", "82": "humidity"}

# Enum values from HomeKit's HMCharacteristicDefines.h (iOS 27.2 SDK):
# HMCharacteristicValueLockMechanismState, ContactState (0 = contact detected,
# i.e. closed), CurrentHeatingCooling, HeatingCooling, DoorState,
# CurrentSecuritySystemState; Occupancy/Leak/Smoke statuses are 0 none, 1 detected.
LOCK = {0: "unlocked", 1: "locked", 2: "jammed", 3: "unknown"}
CONTACT = {0: "closed", 1: "open"}
HC_CURRENT = {0: "idle", 1: "heating", 2: "cooling"}
HC_TARGET = {0: "off", 1: "heat", 2: "cool", 3: "auto"}
DOOR = {0: "open", 1: "closed", 2: "opening", 3: "closing", 4: "stopped"}
SECURITY = {0: "armed stay", 1: "armed away", 2: "armed night", 3: "disarmed", 4: "triggered"}
DETECTED = {0: "clear", 1: "detected"}

# Category -> (state that collapses into a count, singular, plural).
COLLAPSE = {"light": ("off", "light off", "lights off"),
            "switch": ("off", "switch off", "switches off"),
            "outlet": ("off", "outlet off", "outlets off"),
            "fan": ("off", "fan off", "fans off"),
            "contact": ("closed", "contact closed", "contacts closed"),
            "motion": ("clear", "motion sensor clear", "motion sensors clear"),
            "occupancy": ("clear", "occupancy sensor clear", "occupancy sensors clear"),
            "leak": ("clear", "leak sensor clear", "leak sensors clear"),
            "smoke": ("clear", "smoke sensor clear", "smoke sensors clear"),
            "garage": ("closed", "garage door closed", "garage doors closed"),
            "covering": ("closed", "covering closed", "coverings closed")}


def short_type(uuid):
    uuid = (uuid or "").upper()
    return (uuid[:8].lstrip("0") or "0") if uuid.endswith(HAP_SUFFIX) else None


class Reader:
    """Reads one service's values; counts those shown that are not current
    (missing, null, wrong type, cached, or from an unreachable accessory)."""

    def __init__(self, service, reachable):
        self.chars = {}
        for char in service.get("characteristics") or []:
            self.chars.setdefault(short_type(char.get("type")), char)
        self.reachable = reachable
        self.not_live = 0
        self.last_known = False

    def has(self, ctype):
        return ctype in self.chars

    def get(self, ctype, types=(int,)):
        """The value if it is one of `types` (states: int; levels: int or float), else None."""
        char = self.chars.get(ctype)
        value = None if char is None or char.get("source") == "none" else char.get("value")
        if isinstance(value, bool):
            value = int(value)
        if not isinstance(value, types):
            self.not_live += 1
            return None
        if char.get("source") != "live" or not self.reachable:
            self.not_live += 1
            self.last_known = True
        return value


def _enum(table, value):
    return "unknown" if value is None else table.get(value, f"unknown ({value})")


def _num(value):
    if isinstance(value, float):
        return f"{value:.1f}".rstrip("0").rstrip(".")
    return "unknown" if value is None else str(value)


NUMBER = (int, float)


def _temp(celsius, fahrenheit):
    if celsius is None:
        return "unknown"
    return _num(float(celsius * 9 / 5 + 32)) + "°F" if fahrenheit else _num(float(celsius)) + "°C"


def _on_off(r, on_type, level_type=None):
    on = r.get(on_type)
    if on is None:
        return "unknown"
    if not on:
        return "off"
    if level_type and r.has(level_type):
        level = r.get(level_type, NUMBER)
        return f"on {_num(level)}%" if level is not None else "on (level unknown)"
    return "on"


def describe(category, r, fahrenheit):
    """State text for one service of the given category."""
    if category == "light":
        return _on_off(r, "25", "8")
    if category in ("switch", "outlet"):
        return _on_off(r, "25")
    if category == "fan":
        return _on_off(r, "B0" if r.has("B0") else "25", "29")
    if category == "lock":
        return _enum(LOCK, r.get("1D"))
    if category == "thermostat":
        return (f"{_temp(r.get('11', NUMBER), fahrenheit)}, target {_temp(r.get('35', NUMBER), fahrenheit)} "
                f"({_enum(HC_TARGET, r.get('33'))} mode, {_enum(HC_CURRENT, r.get('F'))})")
    if category == "security":
        return _enum(SECURITY, r.get("66"))
    if category == "contact":
        return _enum(CONTACT, r.get("6A"))
    if category in ("motion", "occupancy", "leak", "smoke"):
        return _enum(DETECTED, r.get({"motion": "22", "occupancy": "71", "leak": "70", "smoke": "76"}[category]))
    if category == "temperature":
        return _temp(r.get("11", NUMBER), fahrenheit)
    if category == "humidity":
        humidity = r.get("10", NUMBER)
        return "unknown" if humidity is None else f"{_num(humidity)}%"
    if category == "garage":
        return _enum(DOOR, r.get("E"))
    if category == "covering":
        position = r.get("6D", NUMBER)
        return "unknown" if position is None else "closed" if position == 0 else f"open {_num(position)}%"
    return "unknown"


def _fold(text):
    return (text or "").replace("’", "'").casefold()


def summarize(doc, room=None, name=None):
    """Summary lines for a parsed HomeKitState document, optionally filtered."""
    fahrenheit = any(short_type(c.get("type")) == "36" and c.get("value") == 1
                     for h in doc.get("homes", []) for a in h.get("accessories", [])
                     for s in a.get("services", []) for c in s.get("characteristics", []))
    lines = [f"HomeKit state read at {doc.get('generatedAt', '?')} ({_num(doc.get('readSeconds'))} s)"]
    not_live, unreachable, shown = 0, [], 0
    for home in doc.get("homes", []):
        rooms = {}
        for acc in home.get("accessories", []):
            room_name = acc.get("room") or "(no room)"
            if room and _fold(room) != _fold(room_name):
                continue
            reachable = acc.get("isReachable") is not False
            labels = [s.get("name") or acc.get("name") or "?" for s in acc.get("services", [])]
            wanted = lambda label: not name or _fold(name) in _fold(label) or _fold(name) in _fold(acc.get("name"))
            if not reachable and (any(map(wanted, labels)) or wanted(acc.get("name"))):
                unreachable.append(acc.get("name") or "?")
            for service, label in zip(acc.get("services", []), labels):
                category = SERVICES.get(short_type(service.get("type")))
                if category is None or not wanted(label):
                    continue
                r = Reader(service, reachable)
                state = describe(category, r, fahrenheit)
                not_live += r.not_live
                entry = rooms.setdefault(room_name, ([], {}))
                rule = COLLAPSE.get(category)
                if rule and state == rule[0] and r.not_live == 0:
                    entry[1][category] = entry[1].get(category, 0) + 1
                else:
                    mark = " (last known)" if r.last_known else ""
                    entry[0].append(f"  {label}: {category} {state}{mark}")
        if len(doc.get("homes", [])) > 1:
            lines.append(f"Home: {home.get('name')}")
        for room_name in sorted(rooms, key=_fold):
            items, counts = rooms[room_name]
            folded = ", ".join(f"{n} {COLLAPSE[c][1] if n == 1 else COLLAPSE[c][2]}"
                               for c, n in sorted(counts.items()))
            lines.append(room_name + (f": {folded}" if folded else ""))
            lines.extend(items)
            shown += 1
    if not shown:
        lines.append("no matching accessories")
    if unreachable:
        lines.append("unreachable (values last known): " + ", ".join(unreachable))
    if not_live:
        lines.append(f"incomplete: {not_live} values not read live (marked last known or unknown)")
    else:
        lines.append("complete: every value shown was read live")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print the live state of every HomeKit accessory (read-only).")
    parser.add_argument("--json", action="store_true", help="print the app's full JSON instead of the summary")
    parser.add_argument("--room", help="only this room (case-insensitive)")
    parser.add_argument("--name", help="only accessories whose name contains this (case-insensitive)")
    parser.add_argument("--app", help="path to HomeKitState.app (default: ~/Applications, then /Applications)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds (default %(default)s)")
    args = parser.parse_args(argv)
    try:
        app = find_app(args.app)
        check_profile(app)
        text = run_app(app, args.timeout)
    except StateError as error:
        print(f"homekit_state: {error}", file=sys.stderr)
        return error.code
    if args.json:
        sys.stdout.write(text)
    else:
        print("\n".join(summarize(json.loads(text), room=args.room, name=args.name)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
