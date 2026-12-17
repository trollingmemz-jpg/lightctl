"""
Main entry point. Run as:
    python -m lightctl.daemon

Loads config.yaml + rules.yaml, connects to the bulb, starts the CUPS
monitor and (if available) the notification listener, then serves a small
Unix socket that lightctl-cli / KDE shortcuts talk to for brightness
up/down/toggle, colour, white-channel, and manual event triggers.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time

import yaml

from .cups_monitor import CupsMonitor
from .device import Light
from .osd import send_update as send_osd_update
from .rules import RuleEngine
from .visualizer import Visualizer

SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/lightctl.sock")

_osd_process = None
_osd_lock = threading.Lock()


def load_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f)


def main():
    config_path = os.environ.get("LIGHTCTL_CONFIG", os.path.expanduser("~/.config/lightctl/config.yaml"))
    rules_path = os.environ.get("LIGHTCTL_RULES", os.path.expanduser("~/.config/lightctl/rules.yaml"))

    config = load_yaml(config_path)
    rules = load_yaml(rules_path).get("rules", [])
    print(f"[daemon] loaded {len(rules)} rule(s) from {rules_path}")
    for _r in rules:
        print(f"[daemon]   - {_r.get('name')} (event={_r.get('event')})")

    light = Light(config)
    engine = RuleEngine(light, rules)
    viz = Visualizer(light, config)

    def guarded_event(event, payload):
        # Automations (CUPS, notifications) would fight the visualiser for
        # the bulb, so they're skipped while it's running.
        if viz.active:
            print(f"[daemon] visualiser active, skipping event {event}")
            return
        engine.handle_event(event, payload)

    if config.get("cups", {}).get("enabled", True):
        cups_cfg = config.get("cups", {})
        cups_mon = CupsMonitor(
            callback=guarded_event,
            poll_interval=cups_cfg.get("poll_interval_seconds", 2),
            printers=cups_cfg.get("printers") or None,
        )
        threading.Thread(target=cups_mon.run, daemon=True).start()

    # Control socket runs in a background thread now - the notification
    # listener's GLib mainloop is the one that owns the main thread below.
    # (GLib's default main context is picky about which thread iterates it;
    # running it as a background thread alongside another blocking loop
    # was silently swallowing dispatched messages.)
    threading.Thread(target=run_control_socket, args=(light, engine, config, viz), daemon=True).start()

    # Pre-warm the OSD server so the first brightness keypress isn't
    # paying ~300ms of PyQt5 import + QApplication startup.
    _spawn_osd_server()

    try:
        from .notify_listener import NotificationListener

        listener = NotificationListener(callback=lambda payload: guarded_event("notification", payload))
        listener.run()  # blocks main thread - this is intentional now
    except Exception as e:
        print(f"[daemon] notification listener disabled ({e}); see README for dbus-python/PyGObject setup")
        # No GLib loop to own the main thread in this case - just block here
        # so the daemon (and its background threads) keeps running.
        threading.Event().wait()


def run_control_socket(light, engine, config, viz):
    os.makedirs(os.path.dirname(SOCK_PATH), exist_ok=True)
    if os.path.exists(SOCK_PATH):
        os.remove(SOCK_PATH)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK_PATH)
    srv.listen(5)
    print(f"[daemon] ready, listening on {SOCK_PATH}")

    osd_cfg = config.get("brightness", {}).get("osd", {})
    osd_enabled = osd_cfg.get("enabled", True)
    osd_timeout = osd_cfg.get("timeout_ms", 1500)

    while True:
        conn, _ = srv.accept()
        with conn:
            data = conn.recv(4096).decode().strip()
            try:
                cmd = json.loads(data)
                response = handle_command(cmd, light, engine, viz, osd_enabled, osd_timeout)
            except Exception as e:
                response = {"error": str(e)}
            try:
                conn.sendall(json.dumps(response).encode())
            except BrokenPipeError:
                # Client gave up waiting (usually the CLI's old 3s timeout
                # during a long rule action). Command already applied;
                # nothing to send the reply to.
                pass


# Manual commands that change the bulb. If the visualiser is running they
# stop it first (without restoring, since the command sets the state itself).
_BULB_ACTIONS = {"brightness_up", "brightness_down", "set_brightness",
                 "set_rgb", "set_white", "toggle"}


def handle_command(cmd, light, engine, viz, osd_enabled, osd_timeout):
    action = cmd.get("action")

    if action == "visualizer_start":
        return viz.start()
    if action == "visualizer_stop":
        return viz.stop()
    if action == "visualizer_toggle":
        return viz.toggle()
    if action == "visualizer_status":
        return viz.status()

    if viz.active:
        if action in _BULB_ACTIONS:
            viz.stop(restore=False)
        elif action == "trigger":
            return {"error": "visualiser is running; stop it first"}

    if action == "brightness_up":
        percent = light.step_brightness(cmd.get("step", light.step_percent))
        maybe_show_osd(percent, osd_enabled, osd_timeout)
        return {"ok": True, "percent": percent}

    if action == "brightness_down":
        percent = light.step_brightness(-cmd.get("step", light.step_percent))
        maybe_show_osd(percent, osd_enabled, osd_timeout)
        return {"ok": True, "percent": percent}

    if action == "set_brightness":
        percent = light.set_brightness(cmd["value"])
        maybe_show_osd(percent, osd_enabled, osd_timeout)
        return {"ok": True, "percent": percent}

    if action == "set_rgb":
        light.set_rgb(cmd["r"], cmd["g"], cmd["b"], cmd.get("brightness"))
        return {"ok": True}

    if action == "set_white":
        percent = light.set_white(
            brightness=cmd.get("brightness"),
            temp_percent=cmd.get("temp_percent", 50),
        )
        # No OSD here: white/colour picks come from the GUI, which closes
        # itself right after. Flashing the brightness bar up at that
        # moment looks like a stray artifact. Only brightness_up/down/
        # set_brightness pop the OSD.
        return {"ok": True, "percent": percent}

    if action == "toggle":
        light.toggle()
        return {"ok": True}

    if action == "trigger":
        engine.handle_event(cmd["event"], cmd.get("payload", {}))
        return {"ok": True}

    return {"error": f"unknown action: {action}"}


def maybe_show_osd(percent, enabled, timeout_ms):
    if not enabled:
        return

    # First try: an OSD server is probably already running (we started one
    # at daemon startup) - just send it the new value, updating the same
    # window in place instead of spawning a new popup per keypress.
    if send_osd_update(percent, timeout_ms):
        return

    # Nothing was listening (server not started yet, or crashed) - spawn
    # it, give it a moment to bind its socket, then retry once.
    with _osd_lock:
        # Re-check after acquiring the lock in case another thread already
        # spawned it while we were waiting.
        if send_osd_update(percent, timeout_ms):
            return
        _spawn_osd_server()

    time.sleep(0.3)
    send_osd_update(percent, timeout_ms)


def _spawn_osd_server():
    global _osd_process
    if _osd_process is not None and _osd_process.poll() is None:
        return  # already running
    _osd_process = subprocess.Popen(
        [sys.executable, "-m", "lightctl.osd", "server"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


if __name__ == "__main__":
    main()
