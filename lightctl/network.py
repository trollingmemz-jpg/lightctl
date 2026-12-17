"""LAN API for LightWatch pairing and authenticated control."""

import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE_PATH = os.path.expanduser("~/.config/lightctl/watch_devices.json")


class WatchRegistry:
    def __init__(self):
        self.lock = threading.RLock()
        self.pending = {}
        self.devices = {}
        self._load()

    def _load(self):
        try:
            with open(STATE_PATH) as f:
                data = json.load(f)
            self.devices = data.get("devices", {}) if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.devices = {}

    def _save(self):
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"devices": self.devices}, f, indent=2)
        os.replace(tmp, STATE_PATH)

    def request(self, device_id, name, code):
        with self.lock:
            self.pending[device_id] = {
                "device_id": device_id,
                "name": name or "LightWatch",
                "code": str(code),
            }
            return {"ok": True, "status": "pending"}

    def approve(self, device_id, code):
        with self.lock:
            req = self.pending.get(device_id)
            if not req or str(req["code"]) != str(code):
                return {"ok": False, "error": "invalid pairing code or request"}
            token = secrets.token_urlsafe(32)
            self.devices[device_id] = {
                "name": req["name"],
                "token": token,
                "bootstrap_code": str(code),
            }
            self.pending.pop(device_id, None)
            self._save()
            return {"ok": True, "status": "paired"}

    def status(self, device_id, code=None):
        with self.lock:
            if device_id in self.devices:
                d = self.devices[device_id]
                if code is not None and str(d.get("bootstrap_code", "")) == str(code):
                    token = d.pop("bootstrap_code", None)
                    self._save()
                    return {"ok": True, "status": "paired", "token": d["token"]}
                return {"ok": True, "status": "paired"}
            if device_id in self.pending:
                return {"ok": True, "status": "pending"}
            return {"ok": True, "status": "unknown"}

    def authenticate(self, device_id, token):
        with self.lock:
            d = self.devices.get(device_id)
            return bool(d and secrets.compare_digest(str(d.get("token", "")), str(token)))

    def pending_list(self):
        with self.lock:
            return [dict(v) for v in self.pending.values()]

    def paired_list(self):
        with self.lock:
            return [{"device_id": k, "name": v.get("name", "LightWatch")} for k, v in self.devices.items()]

    def revoke(self, device_id):
        with self.lock:
            existed = self.devices.pop(device_id, None) is not None
            if existed:
                self._save()
            return {"ok": existed, "status": "revoked" if existed else "not_found"}


class LightWatchServer:
    def __init__(self, host, port, registry, command_handler):
        self.host = host
        self.port = port
        self.registry = registry
        self.command_handler = command_handler

    def start(self):
        registry = self.registry
        command_handler = self.command_handler

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                print(f"[watch] {self.address_string()} - {fmt % args}")

            def reply(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def body(self):
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("invalid request size")
                return json.loads(self.rfile.read(length).decode())

            def do_OPTIONS(self):
                self.reply(204, {})
            
            def do_POST(self):
                try:
                    data = self.body()
                    if self.path == "/pair":
                        return self.reply(200, registry.request(
                            data.get("device_id"), data.get("name"), data.get("code")
                        ))

                    if self.path == "/pair/status":
                        return self.reply(200, registry.status(data.get("device_id"), data.get("code")))

                    if self.path == "/command":
                        device_id = data.pop("_device_id", None)
                        auth = self.headers.get("Authorization", "")
                        token = auth[7:] if auth.startswith("Bearer ") else ""
                        if not registry.authenticate(device_id, token):
                            return self.reply(401, {"ok": False, "error": "not paired"})
                        result = command_handler(data)
                        return self.reply(200 if result.get("ok", True) else 400, result)

                    self.reply(404, {"ok": False, "error": "not found"})
                except Exception as exc:
                    self.reply(400, {"ok": False, "error": str(exc)})

            def do_GET(self):
                if self.path == "/":
                    return self.reply(200, {"ok": True, "service": "lightctl", "watch": True})
                self.reply(404, {"ok": False, "error": "not found"})

        srv = ThreadingHTTPServer((self.host, self.port), Handler)
        print(f"[watch] LightWatch API listening on http://{self.host}:{self.port}")
        srv.serve_forever()
