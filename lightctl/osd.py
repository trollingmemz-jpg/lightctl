"""
Plasma-style brightness OSD popup: rounded dark card, icon, filled bar,
percent text. Auto-dismisses after a timeout.

Runs as a persistent background server (one process, one window) rather
than spawning a fresh process/window per keypress - repeated brightness_up
presses update the same window and reset its timer instead of stacking
new popups on screen.

The daemon starts this once via `python -m lightctl.osd server` and then
sends it "<percent> <timeout_ms>" messages over a Unix socket for every
brightness change.

Requires PyQt5 (pip install PyQt5).
"""

import os
import socket
import sys

from PyQt5.QtCore import Qt, QTimer, QRectF, QSocketNotifier
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QFont
from PyQt5.QtWidgets import QApplication, QWidget

CARD_BG = QColor(30, 32, 38, 235)      # near-black translucent, Breeze-dark-ish
BAR_BG = QColor(70, 74, 84)
BAR_FILL = QColor(61, 174, 233)        # Plasma default accent blue
TEXT_COLOR = QColor(255, 255, 255)

WIDTH, HEIGHT = 320, 64
RADIUS = 14
MARGIN_BOTTOM = 90  # distance from bottom of screen, roughly matching Plasma

SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/osd.sock")


class BrightnessOSD(QWidget):
    def __init__(self):
        super().__init__()
        self.percent = 0

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.X11BypassWindowManagerHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(WIDTH, HEIGHT)
        self._position_bottom_center()

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def _position_bottom_center(self):
        screen = QApplication.primaryScreen().geometry()
        x = screen.x() + (screen.width() - WIDTH) // 2
        y = screen.y() + screen.height() - HEIGHT - MARGIN_BOTTOM
        self.move(x, y)

    def show_value(self, percent, timeout_ms):
        """Update the same window in place and (re)start its auto-hide timer -
        called for every brightness change instead of creating a new window."""
        self.percent = max(0, min(100, percent))
        self.update()  # triggers repaint with the new percent
        self.show()
        self.raise_()
        self._hide_timer.start(timeout_ms)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # Card background
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, WIDTH, HEIGHT), RADIUS, RADIUS)
        painter.fillPath(path, CARD_BG)

        # Icon (simple bulb glyph - swap for a QIcon/SVG if you want the
        # exact Breeze icon set)
        painter.setPen(TEXT_COLOR)
        icon_font = QFont()
        icon_font.setPointSize(16)
        painter.setFont(icon_font)
        painter.drawText(QRectF(16, 0, 32, HEIGHT), Qt.AlignVCenter | Qt.AlignLeft, "\U0001F4A1")

        # Slider bar
        bar_x, bar_y, bar_w, bar_h = 58, HEIGHT / 2 - 4, 190, 8
        bar_path = QPainterPath()
        bar_path.addRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 4, 4)
        painter.fillPath(bar_path, BAR_BG)

        fill_w = bar_w * (self.percent / 100)
        if fill_w > 0:
            fill_path = QPainterPath()
            fill_path.addRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 4, 4)
            painter.fillPath(fill_path, BAR_FILL)

        # Percent text
        pct_font = QFont()
        pct_font.setPointSize(11)
        painter.setFont(pct_font)
        painter.drawText(
            QRectF(bar_x + bar_w + 10, 0, WIDTH - (bar_x + bar_w + 10) - 10, HEIGHT),
            Qt.AlignVCenter | Qt.AlignLeft,
            f"{self.percent}%",
        )


def run_server():
    """Persistent process: one Qt app, one window, listens on a Unix socket
    for '<percent> <timeout_ms>' messages and updates the window in place."""
    os.makedirs(os.path.dirname(SOCK_PATH), exist_ok=True)
    if os.path.exists(SOCK_PATH):
        os.remove(SOCK_PATH)

    app = QApplication(sys.argv)
    osd = BrightnessOSD()

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK_PATH)
    srv.listen(5)
    srv.setblocking(False)

    def handle_incoming(_fd=None):
        try:
            conn, _ = srv.accept()
        except BlockingIOError:
            return
        with conn:
            try:
                data = conn.recv(256).decode().strip()
                percent_str, timeout_str = data.split()
                osd.show_value(int(percent_str), int(timeout_str))
            except Exception as e:
                print(f"[osd server] bad message: {e}")

    # Integrates the raw socket's readability into Qt's own event loop -
    # no separate polling thread needed.
    notifier = QSocketNotifier(srv.fileno(), QSocketNotifier.Read)
    notifier.activated.connect(handle_incoming)

    print(f"[osd server] listening on {SOCK_PATH}")
    app.exec_()


def send_update(percent, timeout_ms):
    """Client side: send one update to an already-running OSD server.
    Returns True on success, False if nothing's listening (caller should
    then spawn the server)."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(1)
        s.connect(SOCK_PATH)
        s.sendall(f"{percent} {timeout_ms}".encode())
        s.close()
        return True
    except (ConnectionRefusedError, FileNotFoundError, OSError):
        return False


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "server":
        run_server()
    else:
        # One-off test popup, unchanged from before: python -m lightctl.osd 75
        value = int(sys.argv[1]) if len(sys.argv) > 1 else 50
        timeout = int(sys.argv[2]) if len(sys.argv) > 2 else 1500
        app = QApplication(sys.argv)
        osd = BrightnessOSD()
        osd.show_value(value, timeout)
        app.exec_()
