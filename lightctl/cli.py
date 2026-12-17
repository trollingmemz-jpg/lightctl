#!/usr/bin/env python3
"""
Tiny client for the lightctl daemon's control socket. Bind these to KDE
global shortcuts (System Settings -> Shortcuts -> Custom Shortcuts) the
same way you'd bind volume up/down, e.g.:

    python -m lightctl.cli brightness_up
    python -m lightctl.cli brightness_down
    python -m lightctl.cli toggle
    python -m lightctl.cli set_brightness 50
    python -m lightctl.cli set_white            # current brightness, neutral
    python -m lightctl.cli set_white 80 15      # 80%, warm
    python -m lightctl.cli set_white 100 85     # 100%, cool
    python -m lightctl.cli visualizer_toggle    # audio visualiser on/off
    python -m lightctl.cli visualizer_start     # keeps the bulb's current colour
    python -m lightctl.cli visualizer_start 255 0 80   # ...or pick the colour (r g b)
    python -m lightctl.cli visualizer_stop
    python -m lightctl.cli visualizer_status
"""

import json
import os
import socket
import sys

SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/lightctl.sock")

# 10s, not 3s: a rule action (flash loop, restore) holds the daemon's
# device lock for several seconds. A 3s timeout made shortcuts silently
# give up mid-automation, so the bulb changed but the CLI printed nothing
# useful and the daemon logged a BrokenPipeError trying to reply.
SOCK_TIMEOUT = 10


def send(cmd, timeout=SOCK_TIMEOUT):
    """Connect first (blocking), retry EAGAIN, then apply the read timeout."""
    import errno, time
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.25)
    deadline = time.monotonic() + timeout
    while True:
        try:
            s.connect(SOCK_PATH); break
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK) or time.monotonic() >= deadline:
                s.close(); raise
            time.sleep(0.05)
    s.settimeout(timeout)
    try:
        s.sendall(json.dumps(cmd).encode())
        resp = s.recv(4096).decode()
    finally:
        s.close()
    return json.loads(resp) if resp else {}


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    action = sys.argv[1]
    try:
        if action == "watch_pair":
            pending = send({"action": "watch_pair_list"}).get("pending", [])
            if not pending:
                print("No pending LightWatch pairing requests.")
                return
            print("\nPending LightWatch requests:")
            for i, item in enumerate(pending, 1):
                print(f"  {i}. {item.get('name', 'LightWatch')}  [{item.get('device_id')}]  code: {item.get('code')}")
            choice = input("\nSelect watch number (or q): ").strip()
            if choice.lower() == "q":
                return
            try:
                item = pending[int(choice) - 1]
            except (ValueError, IndexError):
                print("Invalid selection.")
                sys.exit(1)
            code = input(f"Pairing code for {item.get('name', 'LightWatch')}: ").strip()
            result = send({
                "action": "watch_pair_approve",
                "device_id": item["device_id"],
                "code": code,
            })
            print(json.dumps(result))
        elif action == "watch_pair_list":
            result = send({"action": "watch_pair_list"})
        elif action == "watch_pair_approve":
            if len(sys.argv) < 4:
                print("usage: python -m lightctl.cli watch_pair_approve DEVICE_ID CODE")
                sys.exit(1)
            result = send({"action": "watch_pair_approve", "device_id": sys.argv[2], "code": sys.argv[3]})
        elif action == "watch_pair_revoke":
            if len(sys.argv) < 3:
                print("usage: python -m lightctl.cli watch_pair_revoke DEVICE_ID")
                sys.exit(1)
            result = send({"action": "watch_pair_revoke", "device_id": sys.argv[2]})
        if action == "set_brightness":
            result = send({"action": "set_brightness", "value": int(sys.argv[2])})
        elif action == "set_white":
            cmd = {"action": "set_white"}
            if len(sys.argv) > 2:
                cmd["brightness"] = int(sys.argv[2])
            if len(sys.argv) > 3:
                cmd["temp_percent"] = int(sys.argv[3])
            result = send(cmd)
        elif action in ("visualizer_start", "visualizer_toggle") and len(sys.argv) >= 5:
            result = send({"action": action,
                           "colour": [int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])]})
        elif action in ("brightness_up", "brightness_down", "toggle",
                        "visualizer_start", "visualizer_stop",
                        "visualizer_toggle", "visualizer_status"):
            result = send({"action": action})
        else:
            print(f"unknown action: {action}")
            sys.exit(1)
    except socket.timeout:
        print("lightctl daemon didn't respond in time (systemctl --user status lightctl)")
        sys.exit(1)
    except (ConnectionRefusedError, FileNotFoundError):
        print("lightctl daemon isn't running (systemctl --user status lightctl)")
        sys.exit(1)

    print(json.dumps(result))


if __name__ == "__main__":
    main()
