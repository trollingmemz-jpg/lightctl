"""
Listens for every desktop notification (KDE Plasma's notification daemon
implements org.freedesktop.Notifications) so rules.yaml can match on
app_name / summary / body / urgency.

Uses org.freedesktop.DBus.Monitoring.BecomeMonitor() rather than the older
eavesdrop=true match-rule trick: modern distros (Bazzite/Fedora included)
run dbus-broker, which deprecated and disabled eavesdrop=true entirely.
BecomeMonitor() is the replacement dbus-broker actually supports - it has
to run on its own dedicated bus connection, separate from any connection
used to make normal calls.

Requires dbus-python + PyGObject, which are best installed as system
packages on Bazzite (see README) rather than via pip, since they need
system libdbus/glib dev headers to build.

If these aren't available, the daemon still runs fine without this module -
CUPS automations keep working, you just lose generic notification triggers.
"""

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

_URGENCY_NAMES = {0: "low", 1: "normal", 2: "critical"}


class NotificationListener:
    def __init__(self, callback):
        self.callback = callback
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)

        # Dedicated connection, per BecomeMonitor()'s requirements - this
        # connection is only ever used for monitoring, never for calls.
        self.bus = dbus.SessionBus(private=True)
        monitoring = dbus.Interface(
            self.bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"),
            "org.freedesktop.DBus.Monitoring",
        )
        monitoring.BecomeMonitor(
            ["interface='org.freedesktop.Notifications',member='Notify'"],
            dbus.UInt32(0),
        )
        self.bus.add_message_filter(self._handle)

    def _handle(self, bus, message):
        if message.get_member() != "Notify":
            return
        args = message.get_args_list()
        # Notify signature: app_name, replaces_id, app_icon, summary, body,
        #                    actions, hints, expire_timeout
        try:
            app_name = str(args[0])
            summary = str(args[3])
            body = str(args[4])
            hints = args[6] if len(args) > 6 else {}
            urgency_raw = int(hints.get("urgency", 1)) if hints else 1
        except (IndexError, TypeError, ValueError):
            return

        payload = {
            "app_name": app_name,
            "summary": summary,
            "body": body,
            "urgency": _URGENCY_NAMES.get(urgency_raw, "normal"),
        }
        print(f"[notify_listener] received: {payload}")
        self.callback(payload)

    def run(self):
        print("[notify_listener] watching desktop notifications (BecomeMonitor)")
        loop = GLib.MainLoop()
        loop.run()


if __name__ == "__main__":
    # Standalone test: python3 -m lightctl.notify_listener
    # Isolates the listener from the daemon's threading/CUPS/socket setup.
    def _print_payload(payload):
        print(f"[test] rule would see this payload: {payload}")

    listener = NotificationListener(callback=_print_payload)
    listener.run()
