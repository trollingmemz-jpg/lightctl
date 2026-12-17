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
from .network import LightWatchServer, WatchRegistry

SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/lightctl.sock")
# The GUI writes its dropdown choice here; the power shortcut follows it.
GUI_STATE_PATH = os.path.expanduser("~/.config/lightctl/gui_state.json")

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

    # `light` is the default device (the bulb): rules, the visualiser and
    # any command without a "device" field all use it. Extra devices are
    # only reachable by naming them in a command.
    light = Light(config)
    lights = {light.name: light}
    for name, dcfg in (config.get("extra_devices") or {}).items():
        try:
            lights[name] = Light(config, dcfg, name)
            print(f"[daemon] extra device '{name}' ready")
        except Exception as e:
            print(f"[daemon] extra device '{name}' failed to init: {e}")
    engine = RuleEngine(light, rules)
    viz = Visualizer(lights, config)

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
    registry = WatchRegistry()
    threading.Thread(
        target=run_watch_api,
        args=(registry, lights, light, engine, config, viz),
        daemon=True,
    ).start()

    threading.Thread(target=run_control_socket, args=(lights, light, engine, config, viz, registry), daemon=True).start()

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


def run_watch_api(registry, lights, light, engine, config, viz):
    port = int(config.get("watch", {}).get("port", 8780))
    server = LightWatchServer(
        "0.0.0.0",
        port,
        registry,
        lambda cmd: handle_command(cmd, lights, light, engine, viz, False, 0, registry),
    )
    server.start()


def run_control_socket(lights, light, engine, config, viz, registry=None):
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
                response = handle_command(cmd, lights, light, engine, viz, osd_enabled, osd_timeout, registry)
            except Exception as e:
                import traceback
                print(f"[daemon] command failed: {data!r}")
                traceback.print_exc()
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
                 "set_rgb", "set_white", "toggle", "turn_on", "turn_off"}


_FOLLOWS_GUI_PICK = {"toggle", "turn_on", "turn_off", "brightness_up", "brightness_down", "set_brightness"}


def last_selected_light(lights, default_light):
    """The light most recently chosen in the GUI dropdown, or the default
    light if nothing was saved or that light is no longer configured."""
    try:
        with open(GUI_STATE_PATH) as f:
            name = json.load(f).get("device")
        if name in lights:
            return lights[name]
    except (OSError, ValueError, AttributeError):
        pass
    return default_light


def save_selected_light(name):
    """Remember `name` as the selected light. The GUI reads the same file,
    so it opens on this light and the shortcuts keep following it."""
    state = {}
    try:
        with open(GUI_STATE_PATH) as f:
            state = json.load(f)
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        pass
    state["device"] = name
    os.makedirs(os.path.dirname(GUI_STATE_PATH), exist_ok=True)
    with open(GUI_STATE_PATH, "w") as f:
        json.dump(state, f)


def blink_light(light, gap=0.18):
    """Quick off/on so you can see which light was just selected. Skipped
    if the light is off. It resumes its colour and brightness by itself."""
    with light._device_lock:
        _, dps = light._mode_and_dps()
        if not dps.get(light.dp_power, True):
            return
        light.bulb.turn_off()
        time.sleep(gap)
        light.bulb.turn_on()


def handle_command(cmd, lights, default_light, engine, viz, osd_enabled, osd_timeout, registry=None):
    action = cmd.get("action")

    if action == "watch_pair_list":
        return {
            "ok": True,
            "pending": registry.pending_list() if registry else [],
            "paired": registry.paired_list() if registry else [],
        }

    if action == "watch_pair_approve":
        if not registry:
            return {"ok": False, "error": "watch pairing unavailable"}
        return registry.approve(cmd["device_id"], cmd["code"])

    if action == "watch_pair_revoke":
        if not registry:
            return {"ok": False, "error": "watch pairing unavailable"}
        return registry.revoke(cmd["device_id"])

    if action == "sakura_frame":
        return viz.sakura_frame(cmd["colour"], cmd["level"], cmd["devices"])
    if action == "sakura_stop":
        return viz.sakura_stop()
    if action == "visualizer_start":
        return viz.start(cmd.get("colour"))
    if action == "visualizer_stop":
        return viz.stop()
    if action == "visualizer_toggle":
        return viz.toggle(cmd.get("colour"))
    if action == "visualizer_status":
        return viz.status()

    if action == "list_devices":
        return {"ok": True, "devices": list(lights), "default": default_light.name}

    if action == "select_device":
        # Switch which light the power/brightness shortcuts follow: either a
        # named one, or step through them (next/prev wrap around).
        names = list(lights)
        wanted = cmd.get("device")
        if wanted:
            if wanted not in lights:
                return {"error": f"unknown device: {wanted}"}
            name = wanted
        else:
            current = last_selected_light(lights, default_light).name
            step = int(cmd.get("step", 1))
            name = names[(names.index(current) + step) % len(names)]
        save_selected_light(name)
        if not cmd.get("quiet") and not viz.active:
            blink_light(lights[name])
        return {"ok": True, "device": name}

    target = default_light
    dev_name = cmd.get("device")
    if dev_name:
        target = lights.get(dev_name)
        if target is None:
            return {"error": f"unknown device: {dev_name}"}
    elif action in _FOLLOWS_GUI_PICK:
        # The power and brightness shortcuts send no device: they follow
        # the light last viewed in the GUI.
        target = last_selected_light(lights, default_light)

    if action == "match_devices":
        # Copy the named device's colour (default: the bulb) to every other
        # device. If the visualiser is running it's stopped first; only the
        # source is restored to its pre-visualiser colour, since every other
        # light is about to be overwritten anyway.
        if viz.active:
            viz.stop(restore=True, only=[target])
        state = target.get_colour_state()
        print(f"[daemon] match from {target.name}: {state}")
        if state is None:
            return {"error": f"can't read a colour from {target.name} (scene/music mode?)"}
        matched = []
        for name, other in lights.items():
            if other is target:
                continue
            other.apply_colour_state(state)
            time.sleep(0.4)
            print(f"[daemon] match: {name} now reports {other.get_colour_state()}")
            matched.append(name)
        return {"ok": True, "source": target.name, "matched": matched}

    # A manual command to a light the visualiser is driving stops it.
    # Commands to any other light leave it running.
    if viz.active and viz.drives(target):
        if action in _BULB_ACTIONS:
            viz.stop(restore=False)
        elif action == "trigger":
            return {"error": "visualiser is running; stop it first"}

    if action == "brightness_up":
        percent = target.step_brightness(cmd.get("step", target.step_percent))
        maybe_show_osd(percent, osd_enabled, osd_timeout)
        return {"ok": True, "percent": percent}

    if action == "brightness_down":
        percent = target.step_brightness(-cmd.get("step", target.step_percent))
        maybe_show_osd(percent, osd_enabled, osd_timeout)
        return {"ok": True, "percent": percent}

    if action == "set_brightness":
        percent = target.set_brightness(cmd["value"])
        maybe_show_osd(percent, osd_enabled, osd_timeout)
        return {"ok": True, "percent": percent}

    if action == "set_rgb":
        target.set_rgb(cmd["r"], cmd["g"], cmd["b"], cmd.get("brightness"))
        return {"ok": True}

    if action == "set_white":
        percent = target.set_white(
            brightness=cmd.get("brightness"),
            temp_percent=cmd.get("temp_percent", 50),
        )
        # No OSD here: white/colour picks come from the GUI, which closes
        # itself right after. Flashing the brightness bar up at that
        # moment looks like a stray artifact. Only brightness_up/down/
        # set_brightness pop the OSD.
        return {"ok": True, "percent": percent}

    # JARVIS_LIGHTCTL_POWER_V2: deterministic power actions, never guess by toggling.
    if action == "turn_on":
        target.turn_on()
        return {"ok": True, "device": target.name, "power": True}

    if action == "turn_off":
        target.turn_off()
        return {"ok": True, "device": target.name, "power": False}

    if action == "toggle":
        target.toggle()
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
