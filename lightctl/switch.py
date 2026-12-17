"""
Switch which light the power and brightness shortcuts act on (the same
choice the GUI's pages make).

    python3 -m lightctl.switch            # next light (wraps around)
    python3 -m lightctl.switch next
    python3 -m lightctl.switch prev
    python3 -m lightctl.switch cupboard   # a light by name
    ... --quiet                           # don't blink the light you land on

The daemon blinks the newly selected light briefly so you can see which one
you're on; --quiet skips that.
"""

import json
import os
import socket
import sys

SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/lightctl.sock")


def main(argv):
    quiet = "--quiet" in argv
    args = [a for a in argv if not a.startswith("--")]
    which = args[0] if args else "next"

    cmd = {"action": "select_device"}
    if which in ("next", "prev"):
        cmd["step"] = 1 if which == "next" else -1
    else:
        cmd["device"] = which
    if quiet:
        cmd["quiet"] = True

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(SOCK_PATH)
        s.sendall(json.dumps(cmd).encode())
        resp = json.loads(s.recv(4096).decode() or "{}")
    except (ConnectionRefusedError, FileNotFoundError):
        print("lightctl daemon isn't running", file=sys.stderr)
        return 1
    except socket.timeout:
        print("timed out waiting for the daemon", file=sys.stderr)
        return 1
    finally:
        s.close()

    if "error" in resp:
        print(resp["error"], file=sys.stderr)
        return 1
    print(resp.get("device", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
