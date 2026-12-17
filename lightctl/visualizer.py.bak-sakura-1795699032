"""
Audio visualiser mode for the lights, living inside the daemon so it shares
the daemon's single Light connection per device (Tuya devices generally only
allow one local connection at a time).

Holds ONE colour and pulses its brightness with the bass, like the RAM's
OpenRGB audio effect. Every light being driven pulses the same colour in
time. Which colour:
  1. one passed in the command (`visualizer_start 255 0 80` / "colour": [r,g,b])
  2. otherwise the first driven light that is currently showing a real colour
  3. otherwise `colour` from config.yaml (default purple)

How it works:
  - `parec` captures the system's monitor source (what you hear).
  - A reader thread runs an FFT on each chunk and keeps the latest bass
    level. It never blocks on a light, so audio never goes stale.
  - One sender thread PER LIGHT pushes the latest brightness to that light
    at most `max_fps` times a second, so a slow light can't hold up another.
  - Speed: in `fast` mode commands are sent without waiting for the light's
    reply, and only the brightness field (colour DP) is written. Replies pile
    up in the socket, so they're drained every half second and once more
    on stop. Set `fast: false` to go back to one blocking command at a time.
  - Each light's state is snapshotted on start and restored exactly on stop.
    A light that was off is switched on for the duration, then put back.

Control it through the daemon socket (see daemon.py / cli.py):
    visualizer_start | visualizer_stop | visualizer_toggle | visualizer_status

Optional config.yaml block (all keys optional):

    visualizer:
      devices: [bulb, cupboard]     # which lights to drive (default: all of them)
      source: "@DEFAULT_MONITOR@"   # or e.g. alsa_output.pci-0000_0e_00.4.pro-output-0.monitor
      colour: [180, 0, 255]         # fallback colour when nothing is in colour mode
      max_fps: 25                   # upper limit on commands per second, per light
      fast: true                    # fire-and-forget sends (don't wait for each reply)
      min_brightness: 8             # percent, at silence
      max_brightness: 100           # percent, at loud bass
      restore:                      # only used if a light's state couldn't be saved
        brightness: 100
        temp_percent: 50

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
CHUNK = 1024


class _Channel:
    """Everything the visualiser keeps for ONE light."""

    def __init__(self, name, light, nowait):
        self.name = name
        self.light = light
        self.nowait = nowait
        self.enabled = True
        self.saved = None      # state to restore on stop
        self.direct = False    # can write the colour DP directly
        self.h = self.s = 0

    def drain(self):
        """Throw away replies the light has queued up (fast mode never reads them)."""
        bulb = self.light.bulb
        with self.light._device_lock:
            sock = getattr(bulb, "socket", None)
            if sock is None:
                return
            try:
                sock.setblocking(False)
                while sock.recv(65536):
                    pass
            except (BlockingIOError, InterruptedError):
                pass
            except OSError:
                pass                                # tinytuya reconnects on next send
            finally:
                try:
                    sock.settimeout(getattr(bulb, "connection_timeout", 5))
                except OSError:
                    pass

    def send(self, v, scaled_rgb):
        """Send one frame. v is brightness 10-1000."""
        bulb = self.light.bulb
        with self.light._device_lock:
            if self.nowait:
                try:
                    if self.direct:
                        bulb.set_value(self.light.dp_colour,
                                       f"{self.h:04x}{self.s:04x}{v:04x}",
                                       nowait=True)
                    else:
                        bulb.set_colour(*scaled_rgb, nowait=True)
                    return
                except TypeError:                   # old tinytuya without nowait
                    print(f"[visualizer] {self.name}: tinytuya has no nowait; "
                          "using blocking sends")
                    self.nowait = False
            bulb.set_colour(*scaled_rgb)


class Visualizer:
    def __init__(self, lights, config):
        """lights: {name: Light}. Drives all of them unless the config's
        visualizer.devices list names a subset."""
        cfg = (config or {}).get("visualizer", {}) or {}
        restore = cfg.get("restore", {}) or {}

        self.source = cfg.get("source", "@DEFAULT_MONITOR@")
        self.default_colour = tuple(cfg.get("colour", (180, 0, 255)))
        self.max_fps = max(1.0, float(cfg.get("max_fps", 25)))
        nowait = bool(cfg.get("fast", True))
        self.min_brightness = int(cfg.get("min_brightness", 8))
        self.max_brightness = int(cfg.get("max_brightness", 100))
        self.restore_brightness = int(restore.get("brightness", 100))
        self.restore_temp = int(restore.get("temp_percent", 50))

        names = cfg.get("devices") or list(lights)
        for n in names:
            if n not in lights:
                print(f"[visualizer] ignoring unknown device '{n}' in config")
        self.channels = [_Channel(n, lights[n], nowait) for n in names if n in lights]
        if not self.channels:
            first = next(iter(lights))
            self.channels = [_Channel(first, lights[first], nowait)]

        self.external = False
        self.external_at = 0.0
        self.active = False
        self._lock = threading.Lock()      # guards start/stop
        self._stop_evt = threading.Event()
        self._proc = None
        self._threads = []
        self._level = 0.0                  # written by reader, read by senders
        self._base = self.default_colour   # full-brightness colour being pulsed

    def drives(self, light):
        """True if this light is one the visualiser is (or would be) driving."""
        return any(ch.enabled and ch.light is light for ch in self.channels)

    # -- colour -----------------------------------------------------------

    def _pick_colour(self, requested):
        if requested:
            try:
                r, g, b = (max(0, min(255, int(c))) for c in requested)
                return (r, g, b)
            except (TypeError, ValueError):
                pass
        for ch in self.channels:
            dps = (ch.saved or {}).get("dps", {}) or {}
            if dps.get(ch.light.dp_mode) == "colour":
                h, s, _ = ch.light._parse_dps24(dps.get(ch.light.dp_colour))
                if h is not None and s >= 100:      # skip near-white/grey
                    r, g, b = colorsys.hsv_to_rgb(h / 360.0, s / 1000.0, 1.0)
                    return (int(round(r * 255)), int(round(g * 255)),
                            int(round(b * 255)))
        return self.default_colour

    # -- public API -------------------------------------------------------

    def sakura_frame(self, colour, level, devices):
        names = tuple(devices)
        available = {ch.name: ch for ch in self.channels}
        if not names or any(n not in available for n in names):
            return {"error": "Unknown or excluded visualizer device"}
        if self.active and not self.external:
            return {"error": "Stop the standalone visualizer first"}
        if self.active and tuple(ch.name for ch in self.channels if ch.enabled) != names:
            self.stop()
        self._base = tuple(max(0,min(255,int(c))) for c in colour)
        self._level = max(0.,min(1.,float(level)))
        self.external_at = time.monotonic()
        if self.active:
            return {"ok": True}
        for ch in self.channels:
            ch.enabled = ch.name in names
        return self.start(self._base, external=True)

    def sakura_stop(self):
        return self.stop() if self.external and self.active else {"ok": True}

    def _external_watch(self):
        while not self._stop_evt.wait(.25):
            if time.monotonic()-self.external_at > 5:
                self.stop()
                break

    def start(self, colour=None, external=False):
        with self._lock:
            if self.active:
                return {"ok": True, "active": True}
            self.external = external
            if not external:
                for ch in self.channels: ch.enabled = True
            if np is None and not external:
                return {"error": "numpy missing for the daemon's python: "
                                 "/usr/bin/python3 -m pip install --user numpy"}
            if not external:
                try:
                    self._proc = subprocess.Popen(
                        ["parec", "-d", self.source, "--format=s16le",
                         f"--rate={RATE}", "--channels=1", "--latency-msec=10"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                except FileNotFoundError:
                    return {"error": "parec not found (needs pipewire-pulse/pulseaudio-utils)"}

                time.sleep(0.25)               # catch a bad source name right away
                if self._proc.poll() is not None:
                    self._proc = None
                    return {"error": f"could not open audio source '{self.source}'"}

            # Remember what each light was doing so stop() can put it back.
            for ch in self.channels:
                if not ch.enabled: continue
                try:
                    ch.saved = ch.light.snapshot()
                except Exception as e:
                    print(f"[visualizer] couldn't snapshot {ch.name}: {e}")
                    ch.saved = None
            self._base = self._pick_colour(colour)

            self._stop_evt.clear()
            if not external: self._level = 0.0
            self.active = True
            self._threads = [threading.Thread(target=self._external_watch if external else self._reader, daemon=True)]
            self._threads += [
                threading.Thread(target=self._sender, args=(ch,), daemon=True)
                for ch in self.channels if ch.enabled
            ]
            for t in self._threads:
                t.start()
            print(f"[visualizer] started (source={self.source}, colour={self._base}, "
                  f"lights={[ch.name for ch in self.channels]})")
            return {"ok": True, "active": True, "colour": list(self._base)}

    def stop(self, restore=True, only=None):
        """Stop the visualiser. restore=True puts each light back as it was;
        `only` (a list of Lights) limits that to those lights, for callers
        that are about to overwrite the rest anyway."""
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

        for ch in self.channels:
            if ch.nowait:
                ch.drain()                 # clear queued replies before the next command
        if restore:
            for ch in self.channels:
                if not ch.enabled: continue
                if only is not None and ch.light not in only:
                    continue
                try:
                    # SAKURA_STATIC_RESTORE: never restore internal music mode on cupboard.
                    dps = (ch.saved or {}).get("dps", {}) or {}
                    mode = dps.get(ch.light.dp_mode)
                    if ch.name == "cupboard" and mode not in ("white", "colour"):
                        ch.light.set_rgb(*self._base)
                        if not dps.get(ch.light.dp_power, True):
                            ch.light.turn_off()
                    elif ch.saved and ch.saved.get("dps"):
                        ch.light.restore(ch.saved)
                    else:
                        ch.light.set_white(brightness=self.restore_brightness,
                                           temp_percent=self.restore_temp)
                except Exception as e:
                    print(f"[visualizer] restore of {ch.name} failed: {e}")
        for ch in self.channels:
            ch.saved = None
        print("[visualizer] stopped")
        return {"ok": True, "active": False}

    def toggle(self, colour=None):
        return self.stop() if self.active else self.start(colour)

    def status(self):
        return {"ok": True, "active": self.active,
                "devices": [ch.name for ch in self.channels]}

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
            peak = max(peak * 0.9975, b, 1e-3)     # slow-decay running max
            target = min(1.0, b / peak)
            # instant attack so beats hit immediately, quick smoothed release
            level = target if target > level else level * 0.7 + target * 0.3
            self._level = level

    def _sender(self, ch):
        gap = 1.0 / self.max_fps
        span = self.max_brightness - self.min_brightness
        br, bg, bb = self._base

        # Exact hue/saturation for direct colour-DP writes (colour_data_v2,
        # HHHHSSSSVVVV). Only valid for 'B'-type devices, which both of
        # these are.
        h, s, _ = colorsys.rgb_to_hsv(br / 255.0, bg / 255.0, bb / 255.0)
        ch.h = int(round(h * 360)) % 360
        ch.s = int(round(s * 1000))
        ch.direct = getattr(ch.light.bulb, "bulb_type", None) == "B"

        # First frame the safe way: powers the light on and puts it into
        # colour mode.
        k0 = self.min_brightness / 100.0
        try:
            ch.light.turn_on()
            ch.light.set_rgb(int(round(br * k0)), int(round(bg * k0)),
                             int(round(bb * k0)))
        except Exception as e:
            print(f"[visualizer] {ch.name} error: {e}")

        last_v, frames = None, 0
        last_colour = None
        t_drain = t_report = time.time()

        while not self._stop_evt.is_set():
            t0 = time.time()
            proc = self._proc
            if not self.external and (proc is None or proc.poll() is not None):
                break                               # audio capture died

            br, bg, bb = self._base
            h, s, _ = colorsys.rgb_to_hsv(br/255., bg/255., bb/255.)
            ch.h = int(round(h*360)) % 360
            ch.s = int(round(s*1000))
            pct = self.min_brightness + self._level * span
            v = max(10, min(1000, int(round(pct * 10))))
            if last_v is None or abs(v - last_v) >= 8 or last_colour != (br,bg,bb):   # skip near-identical frames
                k = v / 1000.0
                try:
                    ch.send(v, (int(round(br * k)), int(round(bg * k)),
                                int(round(bb * k))))
                    last_v = v
                    last_colour = (br,bg,bb)
                    frames += 1
                except Exception as e:
                    print(f"[visualizer] {ch.name} error: {e}")

            now = time.time()
            if ch.nowait and now - t_drain >= 0.5:
                ch.drain()
                t_drain = now
            if now - t_report >= 5:
                print(f"[visualizer] {ch.name}: ~{frames / (now - t_report):.1f} frames/s")
                frames, t_report = 0, now

            self._stop_evt.wait(max(0.0, gap - (time.time() - t0)))

        if not self._stop_evt.is_set():
            print(f"[visualizer] audio capture ended ({ch.name}), stopping")
            self.stop()
