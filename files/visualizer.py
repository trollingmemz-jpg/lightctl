"""
Audio visualiser mode for the bulb, living inside the daemon so it shares
the daemon's single Light connection (Tuya bulbs generally only allow one
local connection at a time).

How it works:
  - `parec` captures the system's monitor source (what you hear).
  - A reader thread runs an FFT on each chunk and keeps the latest bass
    level. It never blocks on the bulb, so audio never goes stale.
  - A sender thread pushes the latest colour/brightness to the bulb at
    most `max_fps` times a second. If the bulb is slow, frames are simply
    skipped rather than queued.

Control it through the daemon socket (see daemon.py / cli.py):
    visualizer_start | visualizer_stop | visualizer_toggle | visualizer_status

Optional config.yaml block (all keys optional):

    visualizer:
      source: "@DEFAULT_MONITOR@"   # or e.g. alsa_output.pci-0000_0e_00.4.pro-output-0.monitor
      max_fps: 6                    # bulb commands per second
      min_brightness: 5             # percent, at silence
      max_brightness: 100           # percent, at loud bass
      hue_speed: 0.01               # colour drift per frame (faster when loud)
      restore:                      # bulb state when the visualiser stops
        brightness: 100
        temp_percent: 50            # 0 = warmest white, 100 = coolest

Needs numpy for the system python the daemon runs under:
    /usr/bin/python3 -m pip install --user numpy
"""

import colorsys
import subprocess
import threading
import time

try:
    import numpy as np
except ImportError:  # reported cleanly when start() is called
    np = None

RATE = 44100
CHUNK = 2048


class Visualizer:
    def __init__(self, light, config):
        cfg = (config or {}).get("visualizer", {}) or {}
        restore = cfg.get("restore", {}) or {}

        self.light = light
        self.source = cfg.get("source", "@DEFAULT_MONITOR@")
        self.max_fps = max(1.0, float(cfg.get("max_fps", 6)))
        self.min_brightness = int(cfg.get("min_brightness", 5))
        self.max_brightness = int(cfg.get("max_brightness", 100))
        self.hue_speed = float(cfg.get("hue_speed", 0.01))
        self.restore_brightness = int(restore.get("brightness", 100))
        self.restore_temp = int(restore.get("temp_percent", 50))

        self.active = False
        self._lock = threading.Lock()      # guards start/stop
        self._stop_evt = threading.Event()
        self._proc = None
        self._threads = []
        self._level = 0.0                  # written by reader, read by sender

    # -- public API -------------------------------------------------------

    def start(self):
        with self._lock:
            if self.active:
                return {"ok": True, "active": True}
            if np is None:
                return {"error": "numpy missing for the daemon's python: "
                                 "/usr/bin/python3 -m pip install --user numpy"}
            try:
                self._proc = subprocess.Popen(
                    ["parec", "-d", self.source, "--format=s16le",
                     f"--rate={RATE}", "--channels=1", "--latency-msec=20"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except FileNotFoundError:
                return {"error": "parec not found (needs pipewire-pulse/pulseaudio-utils)"}

            time.sleep(0.25)               # catch a bad source name right away
            if self._proc.poll() is not None:
                self._proc = None
                return {"error": f"could not open audio source '{self.source}'"}

            self._stop_evt.clear()
            self._level = 0.0
            self.active = True
            self._threads = [
                threading.Thread(target=self._reader, daemon=True),
                threading.Thread(target=self._sender, daemon=True),
            ]
            for t in self._threads:
                t.start()
            print(f"[visualizer] started (source={self.source})")
            return {"ok": True, "active": True}

    def stop(self, restore=True):
        with self._lock:
            if not self.active:
                return {"ok": True, "active": False}
            self.active = False
            self._stop_evt.set()
            proc, self._proc = self._proc, None

        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

        me = threading.current_thread()
        for t in self._threads:
            if t is not me:
                t.join(timeout=3)
        self._threads = []

        if restore:
            try:
                self.light.set_white(brightness=self.restore_brightness,
                                     temp_percent=self.restore_temp)
            except Exception as e:
                print(f"[visualizer] restore failed: {e}")
        print("[visualizer] stopped")
        return {"ok": True, "active": False}

    def toggle(self):
        return self.stop() if self.active else self.start()

    def status(self):
        return {"ok": True, "active": self.active}

    # -- worker threads ---------------------------------------------------

    def _reader(self):
        proc = self._proc
        win = np.hanning(CHUNK)
        freqs = np.fft.rfftfreq(CHUNK, 1.0 / RATE)
        bass = (freqs > 20) & (freqs < 250)
        peak, level = 1e-3, 0.0

        while not self._stop_evt.is_set():
            raw = proc.stdout.read(CHUNK * 2)
            if len(raw) < CHUNK * 2:
                break
            x = np.frombuffer(raw, dtype=np.int16) / 32768.0
            mag = np.abs(np.fft.rfft(x * win))
            b = float(mag[bass].mean())
            peak = max(peak * 0.995, b, 1e-3)      # slow-decay running max
            level = level * 0.5 + min(1.0, b / peak) * 0.5
            self._level = level

    def _sender(self):
        gap = 1.0 / self.max_fps
        hue = 0.0
        span = self.max_brightness - self.min_brightness

        while not self._stop_evt.is_set():
            t0 = time.time()
            proc = self._proc
            if proc is None or proc.poll() is not None:
                break                               # audio capture died

            level = self._level
            hue = (hue + self.hue_speed * (1 + 3 * level)) % 1.0
            r, g, b = (int(c * 255) for c in colorsys.hsv_to_rgb(hue, 1.0, 1.0))
            pct = int(self.min_brightness + level * span)
            try:
                self.light.set_rgb(r, g, b, pct)
            except Exception as e:
                print(f"[visualizer] bulb error: {e}")

            self._stop_evt.wait(max(0.0, gap - (time.time() - t0)))

        if not self._stop_evt.is_set():
            print("[visualizer] audio capture ended, stopping")
            self.stop()
