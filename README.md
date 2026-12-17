# lightctl

A small daemon that controls a Tuya RGB(W) smart bulb directly over your
local network (no Home Assistant, no cloud dependency once set up) and
triggers lighting automations from PC events: CUPS print jobs and desktop
notifications. Also ships brightness up/down/toggle you can bind to KDE
global shortcuts, with a Plasma-style OSD popup.

## 1. Install system packages (Bazzite / Fedora atomic)

`dbus-python` and `PyGObject` need system GLib/D-Bus headers to build, so
they're much easier to get as layered rpm-ostree packages than via pip:

```bash
rpm-ostree install python3-dbus python3-gobject python3-devel cups-devel
systemctl reboot   # rpm-ostree changes need a reboot on Bazzite
```

(`cups-devel` is needed to build `pycups`.)

If you'd rather not layer packages, the daemon still runs without
`dbus-python`/`PyGObject` installed - you just lose the notification
listener. CUPS automations and brightness shortcuts work either way.

## 2. Set up a venv and install Python deps

```bash
mkdir -p ~/.local/share/lightctl
python3 -m venv ~/.local/share/lightctl/venv --system-site-packages
source ~/.local/share/lightctl/venv/bin/activate
pip install -r requirements.txt
```

`--system-site-packages` matters here - it's what lets the venv see the
`dbus`/`gi` modules you just layered with rpm-ostree, since those aren't
pip-installable in the usual way.

Copy this project's `lightctl/` package into the venv's install, e.g.:

```bash
cp -r lightctl ~/.local/share/lightctl/venv/lib/python3*/site-packages/
```

(Or just run everything from this project directory with the venv
activated - whichever's less annoying for you.)

## 3. Get your bulb's local key

```bash
python -m tinytuya wizard
```

This walks you through linking a free developer account at
[iot.tuya.com](https://iot.tuya.com) to the Smart Life / Tuya Smart app
account your bulb is already registered under, then pulls each device's
`id`, `ip`, and `local_key`. This is a one-time cloud round-trip to fetch
the key - after that, `lightctl` talks to the bulb locally.

## 4. Configure

```bash
mkdir -p ~/.config/lightctl
cp config.example.yaml ~/.config/lightctl/config.yaml
cp rules.example.yaml ~/.config/lightctl/rules.yaml
```

Edit `config.yaml` with the `id` / `ip` / `local_key` from step 3.
Edit `rules.yaml` to taste - it's read fresh on every daemon restart.

## 5. Run it

Test it directly first:

```bash
python -m lightctl.daemon
```

You should see it connect and start watching CUPS (and notifications, if
you installed those system packages). Ctrl+C to stop.

Once it looks right, install as a systemd user service so it starts on
login:

```bash
mkdir -p ~/.config/systemd/user
cp systemd/lightctl.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now lightctl
systemctl --user status lightctl     # check it started clean
journalctl --user -u lightctl -f     # tail logs
```

## 6. Wire up KDE shortcuts

System Settings -> Shortcuts -> Custom Shortcuts -> New -> Global Shortcut
-> Command/URL. Create three, pointing at:

```
~/.local/share/lightctl/venv/bin/python -m lightctl.cli brightness_up
~/.local/share/lightctl/venv/bin/python -m lightctl.cli brightness_down
~/.local/share/lightctl/venv/bin/python -m lightctl.cli toggle
```

Bind them to whatever keys you like (media keys, a spare Fn combo, etc).
Each brightness command pops the OSD automatically.

## Notes / things you'll likely need to tweak

- **DPS mapping**: `device.py` assumes the common Tuya bulb DPS layout
  (`20`=power, `22`=brightness). The vast majority of RGBW bulbs match
  this, but if `get_brightness()` looks wrong, run
  `python -c "import tinytuya,yaml; ..."` against `bulb.status()` and check
  what DPS index actually holds brightness on your unit.
- **tinytuya version**: if the bulb won't connect, try `version: 3.4` or
  `3.5` in config.yaml - newer Tuya firmware sometimes needs it.
- **OSD look**: `osd.py` draws a rounded dark card that approximates the
  Breeze volume OSD (icon, blue-filled bar, `%` text). It's not pulling
  the actual Breeze SVG icon set - swap the emoji for a real QIcon if you
  want a pixel-perfect match.
- **Notification triggers**: rules can match on `app_name`, `summary`,
  `body`, `urgency` - use `<field>_contains` for substring matching, or the
  bare field name for exact match.
- **Manual/custom triggers**: anything on your system can fire a rule
  without a notification, e.g. from a script:
  `python -m lightctl.cli` doesn't expose this yet, but the daemon accepts
  `{"action": "trigger", "event": "cups.job_error", "payload": {...}}`
  over the socket at `~/.local/run/lightctl/lightctl.sock` - handy for
  wiring up things that have no D-Bus notification at all.
