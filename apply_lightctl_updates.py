#!/usr/bin/env python3
"""
apply_lightctl_updates.py

Applies three fixes to a lightctl install:

  1. rules.py    - full replacement: cooldown, bounded queue, snapshot
                   inside the action lock, and a "none matched" log line
                   so silence is never ambiguous.
  2. daemon.py   - logs how many rules loaded at startup, one line each.
  3. rules.yaml  - appends a KDE Connect "Ping!" test rule so you can
                   verify the end-to-end chain without needing a real
                   call or SMS.

Backs up every file it touches as <name>.bak-YYYYMMDD-HHMMSS before
writing. Idempotent: re-running is a no-op for anything already applied.

Usage:
    python3 apply_lightctl_updates.py             # apply
    python3 apply_lightctl_updates.py --dry-run   # show what would change
"""

import argparse
import glob
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

TIMESTAMP = datetime.now().strftime("%Y%m%d-%H%M%S")

# ---------------------------------------------------------------------------
# 1. Full replacement content for rules.py
# ---------------------------------------------------------------------------

NEW_RULES_PY = '''"""
Matches incoming events (from CUPS, D-Bus notifications, or manual triggers)
against rules.yaml and runs the corresponding light action.

Key behaviours:
  - Each action runs in its own thread, but a global lock serializes them
    so two automations can't fight over the bulb.
  - The pre-action snapshot is taken *inside* that lock, so a queued
    action always restores to the state that existed before *it* ran,
    not the state left behind by the action before it.
  - Per-rule cooldown drops repeat events (e.g. ten Discord messages in
    five seconds -> one flash, not ten). Override with `cooldown_seconds`.
  - A bounded queue prevents notification storms from building up a
    minute-long backlog of flashes.
  - Every event that any rule watches leaves a log line, even when no
    rule matched - so silence always means "no rule watches this", never
    "the engine silently did nothing".

Rules support these action types (see rules.example.yaml):
    flash      - color, times, interval_ms, brightness
    pulse      - color, duration_ms, brightness
    set_color  - color, duration_ms, brightness
  All accept restore: true to return the bulb to its prior state.
"""

import threading
import time
from collections import defaultdict


class RuleEngine:
    DEFAULT_COOLDOWN = 3.0
    MAX_QUEUE = 8

    def __init__(self, light, rules):
        self.light = light
        self.rules = rules
        self._lock = threading.Lock()
        self._pending = 0
        self._pending_lock = threading.Lock()
        self._last_fired = defaultdict(float)
        self._cooldown_lock = threading.Lock()

    # ---- event intake --------------------------------------------------

    def handle_event(self, event_name, payload=None):
        payload = payload or {}
        candidates = [r for r in self.rules if r.get("event") == event_name]
        if not candidates:
            return  # no rule watches this event type at all - stay quiet

        matched_any = False
        for rule in candidates:
            if "match" in rule and not self._matches(rule["match"], payload):
                continue
            if "action" not in rule:
                print(f"[rules] skipping malformed rule (no action): {rule.get('name', event_name)}")
                continue

            name = rule.get("name", event_name)

            if self._on_cooldown(name, rule):
                print(f"[rules] '{name}' matched but is on cooldown, skipping")
                matched_any = True
                continue

            with self._pending_lock:
                if self._pending >= self.MAX_QUEUE:
                    print(f"[rules] '{name}' matched but queue is full ({self._pending}), dropping")
                    matched_any = True
                    continue
                self._pending += 1

            matched_any = True
            print(f"[rules] '{name}' matched -> queued")
            threading.Thread(
                target=self._run_action,
                args=(name, rule["action"]),
                daemon=True,
            ).start()

        if not matched_any:
            print(
                f"[rules] '{event_name}' received, {len(candidates)} rule(s) watch it, "
                f"none matched. payload={payload}"
            )

    def _on_cooldown(self, name, rule):
        cooldown = float(rule.get("cooldown_seconds", self.DEFAULT_COOLDOWN))
        if cooldown <= 0:
            return False
        now = time.monotonic()
        with self._cooldown_lock:
            last = self._last_fired.get(name, 0.0)
            if now - last < cooldown:
                return True
            self._last_fired[name] = now
            return False

    def _matches(self, match, payload):
        for key, expected in match.items():
            if key.endswith("_contains"):
                field = key[: -len("_contains")]
                if str(expected).lower() not in str(payload.get(field, "")).lower():
                    return False
            else:
                if str(payload.get(key, "")).lower() != str(expected).lower():
                    return False
        return True

    # ---- action execution ----------------------------------------------

    def _run_action(self, name, action):
        try:
            with self._lock:
                restore = action.get("restore", False)
                snapshot = self.light.snapshot() if restore else None
                try:
                    self._execute(action)
                finally:
                    if restore and snapshot:
                        self.light.restore(snapshot)
                    print(f"[rules] '{name}' done")
        except Exception as e:
            print(f"[rules] '{name}' failed: {e}")
        finally:
            with self._pending_lock:
                self._pending -= 1

    def _execute(self, action):
        kind = action["type"]

        if kind == "flash":
            r, g, b = action["color"]
            times = action.get("times", 3)
            interval = action.get("interval_ms", 300) / 1000
            brightness = action.get("brightness")
            for _ in range(times):
                self.light.set_rgb(r, g, b, brightness)
                time.sleep(interval)
                self.light.turn_off()
                time.sleep(interval)
            self.light.set_rgb(r, g, b, brightness)

        elif kind == "pulse":
            r, g, b = action["color"]
            self.light.set_rgb(r, g, b, action.get("brightness"))
            time.sleep(action.get("duration_ms", 2000) / 1000)

        elif kind == "set_color":
            r, g, b = action["color"]
            self.light.set_rgb(r, g, b, action.get("brightness"))
            if "duration_ms" in action:
                time.sleep(action["duration_ms"] / 1000)

        else:
            raise ValueError(f"unknown action type: {kind}")
'''

# ---------------------------------------------------------------------------
# 2. daemon.py patch: add rule-load logging
# ---------------------------------------------------------------------------

DAEMON_ANCHOR = '    rules = load_yaml(rules_path).get("rules", [])\n'

DAEMON_REPLACEMENT = (
    '    rules = load_yaml(rules_path).get("rules", [])\n'
    '    print(f"[daemon] loaded {len(rules)} rule(s) from {rules_path}")\n'
    '    for _r in rules:\n'
    '        print(f"[daemon]   - {_r.get(\'name\')} (event={_r.get(\'event\')})")\n'
)

# ---------------------------------------------------------------------------
# 3. rules.yaml addition: KDE Connect Ping test rule
# ---------------------------------------------------------------------------

PING_RULE = '''
  # --- sanity-check rule: fires on KDE Connect "Ping!" notifications ---
  - name: kdeconnect_ping_test
    event: notification
    match:
      app_name: "KDE Connect"
      body_contains: "Ping!"
    action:
      type: flash
      color: [255, 255, 0]
      times: 2
      interval_ms: 300
      restore: true
'''


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def backup(path):
    bak = path.with_name(path.name + f".bak-{TIMESTAMP}")
    shutil.copy2(path, bak)
    return bak


def find_files(name):
    """Return every plausible location for a lightctl source file."""
    found = []

    # Project source, when run from the project root
    for base in (Path.cwd() / "lightctl", Path.cwd()):
        cand = base / name
        if cand.is_file() and cand not in found:
            found.append(cand)

    # Installed into a venv's site-packages (per README)
    pattern = os.path.expanduser(
        f"~/.local/share/lightctl/venv/lib/python*/site-packages/lightctl/{name}"
    )
    for p in glob.glob(pattern):
        pp = Path(p)
        if pp not in found:
            found.append(pp)

    return found


def apply_rules_py(dry_run):
    paths = find_files("rules.py")
    if not paths:
        print("  rules.py       : NOT FOUND (run from the lightctl project dir?)")
        return

    for path in paths:
        content = path.read_text()
        if "DEFAULT_COOLDOWN" in content and "none matched" in content:
            print(f"  rules.py       : {path}  [already patched, skipped]")
            continue
        if dry_run:
            print(f"  rules.py       : {path}  [would replace]")
            continue
        bak = backup(path)
        path.write_text(NEW_RULES_PY)
        print(f"  rules.py       : {path}  [replaced; backup: {bak.name}]")


def apply_daemon_py(dry_run):
    paths = find_files("daemon.py")
    if not paths:
        print("  daemon.py      : NOT FOUND")
        return

    for path in paths:
        content = path.read_text()
        if "[daemon] loaded" in content:
            print(f"  daemon.py      : {path}  [already patched, skipped]")
            continue
        if DAEMON_ANCHOR not in content:
            print(f"  daemon.py      : {path}  [anchor line not found, skipped]")
            continue
        if dry_run:
            print(f"  daemon.py      : {path}  [would patch]")
            continue
        bak = backup(path)
        new_content = content.replace(DAEMON_ANCHOR, DAEMON_REPLACEMENT, 1)
        path.write_text(new_content)
        print(f"  daemon.py      : {path}  [patched; backup: {bak.name}]")


def apply_rules_yaml(dry_run):
    path = Path(os.path.expanduser("~/.config/lightctl/rules.yaml"))
    if not path.is_file():
        print(f"  rules.yaml     : {path}  [NOT FOUND]")
        return

    content = path.read_text()
    if "kdeconnect_ping_test" in content:
        print(f"  rules.yaml     : {path}  [already contains ping test rule, skipped]")
        return
    if dry_run:
        print(f"  rules.yaml     : {path}  [would append ping test rule]")
        return
    bak = backup(path)
    if not content.endswith("\n"):
        content += "\n"
    content += PING_RULE
    path.write_text(content)
    print(f"  rules.yaml     : {path}  [appended ping test rule; backup: {bak.name}]")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1].strip())
    ap.add_argument("--dry-run", action="store_true",
                    help="show what would change without touching any file")
    args = ap.parse_args()

    if args.dry_run:
        print("DRY RUN - no files will be modified.\n")
    else:
        print(f"Applying lightctl updates (timestamp {TIMESTAMP}).\n")

    apply_rules_py(args.dry_run)
    apply_daemon_py(args.dry_run)
    apply_rules_yaml(args.dry_run)

    print()
    if args.dry_run:
        print("Re-run without --dry-run to apply.")
    else:
        print("Done. Next steps:")
        print("  systemctl --user restart lightctl")
        print("  journalctl --user -u lightctl -f")
        print()
        print("Then send yourself a KDE Connect Ping from your phone. You should see:")
        print("  [notify_listener] received: {... 'body': 'Ping!'}")
        print("  [rules] 'kdeconnect_ping_test' matched -> queued")
        print("  [rules] 'kdeconnect_ping_test' done")
        print("...and the bulb should flash yellow twice.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)