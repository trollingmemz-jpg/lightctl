#!/usr/bin/env python3
"""
Standalone test: prints EVERY message BecomeMonitor captures, no filtering
by interface/member. Run this, then send a KDE Connect ping (or do
anything that triggers a notification) and watch for output.

If this prints nothing at all, BecomeMonitor itself isn't capturing
traffic (permissions/bus config issue). If it prints lots of unrelated
bus chatter but never a Notify call, the notification daemon might be
using a different interface/method than expected.
"""

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)

bus = dbus.SessionBus(private=True)
monitoring = dbus.Interface(
    bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"),
    "org.freedesktop.DBus.Monitoring",
)

try:
    # Empty match list = ALL messages on the bus, unfiltered.
    monitoring.BecomeMonitor([], dbus.UInt32(0))
    print("BecomeMonitor call succeeded - now monitoring ALL session bus traffic")
except Exception as e:
    print(f"BecomeMonitor call FAILED: {e}")
    raise SystemExit(1)


def handle(bus, message):
    print(f"[{message.get_type()}] {message.get_interface()}.{message.get_member()} "
          f"from={message.get_sender()} path={message.get_path()}")


bus.add_message_filter(handle)

print("Listening for ALL bus traffic. Send a notification now. Ctrl+C to stop.")
GLib.MainLoop().run()
