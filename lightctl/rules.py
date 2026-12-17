"""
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
