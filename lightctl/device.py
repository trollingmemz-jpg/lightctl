"""
Thin wrapper around tinytuya.BulbDevice for a Tuya RGB(W) smart bulb.

Key detail: this bulb has two independent brightness paths.
  - In white mode, brightness lives in DPS 22 (bright_value_v2).
  - In colour mode, DPS 22 is IGNORED and brightness lives in the "v"
    field of DPS 24 (colour_data_v2, packed as HHHHSSSSVVVV hex).

set_brightness() and get_brightness() detect the current mode and use
the right one. Without this, brightness shortcuts appear to do nothing
after any colour has been set, because they keep writing a DPS the bulb
is no longer listening to.

set_white() uses the bulb's dedicated white emitter (DPS 21="white",
22=brightness, 23=temp) instead of RGB (255,255,255), which on RGBW
hardware shows a slight pink/purple tint because it's a mixed
approximation rather than a neutral white LED.

Every device call goes through self._device_lock. tinytuya's persistent
socket is not thread-safe; the rule-action thread and the control-socket
thread both call into the bulb, and two concurrent send/receive pairs
on one socket corrupt its framing.

restore() splits the DPS payload: work_mode-critical values (power, mode,
temp, colour) go in their own packet first, then everything else. Some
Tuya firmware silently drops work_mode when it arrives in a mixed
set_multiple_values() call.
"""

import colorsys
import json
import math
import threading
import time

import tinytuya


class Light:
    def __init__(self, config, device_cfg=None, name=None):
        d = device_cfg or config["device"]
        self.name = name or d.get("name") or "bulb"

        # Data-point map. Defaults match the "v2" scheme the bulb uses;
        # override per device under `dps:` in config if a device differs.
        dps_map = d.get("dps", {}) or {}
        self.dp_power = str(dps_map.get("power", "20"))
        self.dp_mode = str(dps_map.get("mode", "21"))
        self.dp_bright = str(dps_map.get("bright", "22"))
        self.dp_temp = str(dps_map.get("temp", "23"))
        self.dp_colour = str(dps_map.get("colour", "24"))
        # Plain RGB strips have no white emitter; set has_white: false and
        # white picks are drawn as scaled neutral RGB instead.
        self.has_white = bool(d.get("has_white", True))

        self.bulb = tinytuya.BulbDevice(
            dev_id=d["id"],
            address=d.get("ip") or "Auto",
            local_key=d["local_key"],
            version=float(d.get("version", 3.3)),
        )
        bulb_type = d.get("bulb_type") or ("B" if self.name == "bulb" and self.dp_power == "20" and self.dp_bright == "22" else None)
        if bulb_type:
            self.bulb.set_bulb_type(bulb_type)
        self.bulb.set_socketPersistent(True)

        b_cfg = config.get("brightness", {})
        self.min_percent = b_cfg.get("min_percent", 1)
        self.max_percent = b_cfg.get("max_percent", 100)
        self.step_percent = b_cfg.get("step_percent", 10)

        self._last_percent = None
        self._snapshot = None
        self._device_lock = threading.RLock()

    # ---- helpers --------------------------------------------------------

    @staticmethod
    def _parse_dps24(raw):
        """Tuya DPS 24 is packed as HHHHSSSSVVVV, 12 hex chars.
        Returns (h, s, v) with h in 0-360 and s/v in 0-1000, or
        (None, None, None) if the value isn't in the expected format."""
        if isinstance(raw, str) and len(raw) == 12:
            try:
                return int(raw[0:4], 16), int(raw[4:8], 16), int(raw[8:12], 16)
            except ValueError:
                pass
        # Some firmware reports colour_data_v2 as JSON instead of packed hex.
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                pass
        if isinstance(raw, dict):
            try:
                return int(raw["h"]), int(raw["s"]), int(raw["v"])
            except (KeyError, TypeError, ValueError):
                pass
        return None, None, None

    def _temp_to_rgb(self, temp_percent, brightness):
        t = max(0, min(100, temp_percent)) / 100.0
        if t < 0.5:
            k = t / 0.5
            r, g, b = 255, int(round(215 + 20 * k)), int(round(170 + 45 * k))
        else:
            k = (t - 0.5) / 0.5
            r, g, b = int(round(255 - 40 * k)), int(round(235 - 10 * k)), int(round(215 + 35 * k))
        lvl = max(0.0, min(1.0, brightness / 100.0))
        return (int(round(r * lvl)), int(round(g * lvl)), int(round(b * lvl)))

    def _mode_and_dps(self):
        """Call status() and return (work_mode, dps_dict)."""
        status = self.bulb.status()
        dps = status.get("dps", {}) or {}
        return dps.get(self.dp_mode, "white"), dps

    # ---- basic control --------------------------------------------------

    def turn_on(self):
        with self._device_lock:
            self.bulb.turn_on()

    def turn_off(self):
        with self._device_lock:
            self.bulb.turn_off()

    def toggle(self):
        with self._device_lock:
            _, dps = self._mode_and_dps()
            if dps.get(self.dp_power, True):
                self.bulb.turn_off()
            else:
                self.bulb.turn_on()

    def set_rgb(self, r, g, b, brightness=None):
        """Set a colour. tinytuya's set_colour packs RGB->HSV->DPS24,
        where V is the visible brightness in colour mode. Do NOT call
        set_brightness_percentage here - DPS 22 is ignored in colour mode
        and writing it confuses later get_brightness reads."""
        with self._device_lock:
            self.bulb.set_colour(r, g, b)
            if brightness is not None:
                self._last_percent = max(
                    self.min_percent, min(self.max_percent, brightness)
                )

    def set_white(self, brightness=None, temp_percent=50):
        """Switch to the bulb's dedicated white channel.

        Avoids the slight purple/pink tint that RGB white (255,255,255)
        shows on RGBW bulbs - the white LED is a separate emitter, so it
        produces actual neutral/warm/cool white instead of a mix.

        temp_percent: 0 = warmest (~2700K), 100 = coolest (~6500K).
        If your firmware has these inverted, swap the values at the
        call site - the method itself doesn't need changing.
        Returns the brightness actually applied (0-100).
        """
        if brightness is None:
            brightness = self._last_percent or 100
        brightness = max(self.min_percent, min(self.max_percent, brightness))
        temp_percent = max(0, min(100, temp_percent))
        if not self.has_white:
            r, g, b = self._temp_to_rgb(temp_percent, brightness)
            with self._device_lock:
                self.bulb.set_colour(r, g, b)
                self._last_percent = brightness
            return brightness
        with self._device_lock:
            self.bulb.set_value(int(self.dp_mode), "white")
            self.bulb.set_value(
                int(self.dp_bright),
                max(10, min(1000, round(brightness * 10)))
            )
            self.bulb.set_value(
                int(self.dp_temp),
                max(0, min(1000, round(temp_percent * 10)))
            )
            self._last_percent = brightness
        return brightness

    def set_brightness(self, percent):
        percent = max(self.min_percent, min(self.max_percent, percent))
        with self._device_lock:
            mode, dps = self._mode_and_dps()
            # A strip with no white channel has no DPS 22 either, so its
            # brightness always lives in the colour V field.
            if mode == "colour" or not self.has_white:
                h, s, _ = self._parse_dps24(dps.get(self.dp_colour))
                if h is not None:
                    v = int(round(percent / 100.0 * 1000))
                    r, g, b = colorsys.hsv_to_rgb(
                        h / 360.0, s / 1000.0, v / 1000.0
                    )
                    self.bulb.set_colour(
                        int(round(r * 255)),
                        int(round(g * 255)),
                        int(round(b * 255)),
                    )
                    self._last_percent = percent
                    return percent
                # Fall through if DPS 24 wasn't parseable.
            self.bulb.set_brightness_percentage(percent)
            self._last_percent = percent
        return percent

    def get_brightness(self):
        with self._device_lock:
            mode, dps = self._mode_and_dps()

        if mode == "colour" or not self.has_white:
            _, _, v = self._parse_dps24(dps.get(self.dp_colour))
            if v is not None:
                percent = int(round(v / 10.0))
                self._last_percent = percent
                return percent

        raw = dps.get(self.dp_bright)
        if raw is None:
            return self._last_percent or 0
        percent = int(round((raw / 1000.0) * 100))
        self._last_percent = percent
        return percent

    def step_brightness(self, delta_percent):
        current = self.get_brightness()
        return self.set_brightness(current + delta_percent)

    # ---- colour matching --------------------------------------------------

    def get_colour_state(self):
        """What this device is currently showing, in a device-neutral form:
          {"mode": "colour", "h", "s", "v", "on"}   (h 0-360, s/v 0-1000)
          {"mode": "white", "brightness", "temp_percent", "on"}
        or None if it can't be read (scene/music mode, odd payload)."""
        with self._device_lock:
            mode, dps = self._mode_and_dps()
        on = bool(dps.get(self.dp_power, True))

        if mode == "colour":
            h, s, v = self._parse_dps24(dps.get(self.dp_colour))
            if h is None:
                print(f"[device] {self.name}: can't parse colour, dps={dps}")
                return None
            return {"mode": "colour", "h": h, "s": s, "v": v, "on": on}

        if mode == "white" and self.has_white:
            bright = dps.get(self.dp_bright)
            if bright is None:
                return None
            temp = dps.get(self.dp_temp) or 0
            return {
                "mode": "white",
                "brightness": max(1, int(round(bright / 10.0))),
                "temp_percent": int(round(temp / 10.0)),
                "on": on,
            }
        print(f"[device] {self.name}: unreadable mode {mode!r}, dps={dps}")
        return None

    def apply_colour_state(self, state):
        """Show a state captured by get_colour_state(), on any device.
        A white state on a strip with no white emitter is drawn as scaled
        neutral RGB (see set_white). Only turns the light on, never off."""
        if state.get("on"):
            self.turn_on()
        if state["mode"] == "colour":
            if self.has_white and state["s"] < 300:
                # Near-white: use the white emitter, since RGB white tints
                # pink on RGBW bulbs. Same warm/cool-from-hue rule as the GUI.
                temp = 50 if state["s"] == 0 else int(round(
                    (1 - math.cos(math.radians(state["h"] - 30))) / 2 * 100))
                self.set_white(max(1, int(round(state["v"] / 10.0))), temp)
                return
            r, g, b = colorsys.hsv_to_rgb(
                state["h"] / 360.0, state["s"] / 1000.0, state["v"] / 1000.0
            )
            self.set_rgb(int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))
            self._last_percent = max(
                self.min_percent, min(self.max_percent, int(round(state["v"] / 10.0)))
            )
        else:
            self.set_white(state["brightness"], state["temp_percent"])

    # ---- automation support ---------------------------------------------

    def snapshot(self):
        with self._device_lock:
            self._snapshot = self.bulb.status()
        return self._snapshot

    def restore(self, state=None):
        state = state or self._snapshot
        if not state:
            return
        dps = state.get("dps", {})
        if not dps:
            return

        MODE_KEYS = (self.dp_power, self.dp_mode, self.dp_temp, self.dp_colour)
        mode_dps = {k: dps[k] for k in MODE_KEYS if k in dps}
        rest_dps = {k: v for k, v in dps.items() if k not in mode_dps}

        with self._device_lock:
            if mode_dps:
                self.bulb.set_multiple_values(mode_dps)
                time.sleep(0.15)
            if rest_dps:
                self.bulb.set_multiple_values(rest_dps)
