#!/usr/bin/env python3
"""
lightctl GUI - colour picker popup.

Frameless popup that sits just above the brightness OSD. The moment you
release on the wheel, the window disappears. The daemon command keeps
running in the background until the bulb confirms, then the process exits.
"""

import json
import math
import os
import socket
import sys

from PyQt5.QtCore import Qt, QThread, QTimer, QPointF, QRectF, pyqtSignal
from PyQt5.QtGui import (
    QBrush, QColor, QConicalGradient, QImage,
    QPainter, QPainterPath, QPen, QRadialGradient
)
from PyQt5.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QSlider, QVBoxLayout, QWidget
)

SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/lightctl.sock")
SEND_DEBOUNCE_MS = 80

OSD_WIDTH, OSD_HEIGHT = 320, 64
OSD_MARGIN_BOTTOM = 90
GAP_ABOVE_OSD = 12

CARD_BG = QColor(24, 25, 30, 248)
CARD_BORDER = QColor(255, 255, 255, 18)

WHITE_SAT_RATIO = 0.30
WHITE_MIN_BRIGHTNESS = 80

WARM_HUE = 30.0
COOL_HUE = 210.0


def send(cmd):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(SOCK_PATH)
    s.sendall(json.dumps(cmd).encode())
    resp = s.recv(4096).decode()
    s.close()
    return json.loads(resp) if resp else {}


def looks_white(r, g, b):
    mx, mn = max(r, g, b), min(r, g, b)
    if mx < WHITE_MIN_BRIGHTNESS:
        return False
    return ((mx - mn) / mx) < WHITE_SAT_RATIO


def hue_to_temp(hue_deg):
    delta = math.radians(hue_deg - WARM_HUE)
    return int(round((1 - math.cos(delta)) / 2 * 100))


class SendWorker(QThread):
    done = pyqtSignal(bool, str)

    def __init__(self, cmd):
        super().__init__()
        self.cmd = cmd

    def run(self):
        try:
            resp = send(self.cmd)
            if isinstance(resp, dict) and "error" in resp:
                self.done.emit(False, resp["error"])
            else:
                self.done.emit(True, "")
        except (ConnectionRefusedError, FileNotFoundError):
            self.done.emit(False, "daemon not running")
        except socket.timeout:
            self.done.emit(False, "timeout waiting for bulb")
        except Exception as e:
            self.done.emit(False, str(e))


class ColorWheel(QWidget):
    colorPicked = pyqtSignal(int, int, int)
    colorCommitted = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(240, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self._hue = 0
        self._sat = 255
        self._val = 255
        self._wheel_img = None
        self._wheel_size = 0
        self._pressed = False

    def set_value(self, val):
        self._val = val
        self.update()

    def set_rgb(self, r, g, b):
        c = QColor(r, g, b)
        self._hue, self._sat, self._val = c.getHsv()[:3]
        self.update()

    def _ensure_wheel(self, size):
        if self._wheel_img is not None and self._wheel_size == size:
            return

        img = QImage(
            size,
            size,
            QImage.Format_ARGB32_Premultiplied
        )
        img.fill(Qt.transparent)

        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(0, 0, size, size)

        conic = QConicalGradient(
            size / 2.0,
            size / 2.0,
            90.0
        )

        for i in range(0, 361, 5):
            p_pos = (i / 360.0) % 1.0
            hue = (360 - i) % 360
            conic.setColorAt(
                p_pos,
                QColor.fromHsv(hue, 255, 255)
            )

        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(conic))
        p.drawEllipse(rect)

        radial = QRadialGradient(
            size / 2.0,
            size / 2.0,
            size / 2.0
        )
        radial.setColorAt(
            0.0,
            QColor(255, 255, 255, 255)
        )
        radial.setColorAt(
            1.0,
            QColor(255, 255, 255, 0)
        )

        p.setBrush(QBrush(radial))
        p.drawEllipse(rect)

        # Very subtle outer ring.
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 24), 2))
        p.drawEllipse(
            QRectF(
                1,
                1,
                size - 2,
                size - 2
            )
        )

        p.end()

        self._wheel_img = img
        self._wheel_size = size

    def paintEvent(self, ev):
        size = min(self.width(), self.height())

        if size <= 0:
            return

        self._ensure_wheel(size)

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        x = (self.width() - size) / 2.0
        y = (self.height() - size) / 2.0

        p.drawImage(
            QPointF(x, y),
            self._wheel_img
        )

        cx = x + size / 2.0
        cy = y + size / 2.0

        angle = math.radians(self._hue - 90)
        r = (self._sat / 255.0) * (size / 2.0)

        mx = cx + math.cos(angle) * r
        my = cy + math.sin(angle) * r

        # Soft halo.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 90))
        p.drawEllipse(
            QPointF(mx, my),
            10,
            10
        )

        # Selector.
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 245), 2))
        p.drawEllipse(
            QPointF(mx, my),
            8,
            8
        )

    def _pick(self, pos):
        size = min(self.width(), self.height())

        x = (self.width() - size) / 2.0
        y = (self.height() - size) / 2.0

        cx = x + size / 2.0
        cy = y + size / 2.0

        dx = pos.x() - cx
        dy = pos.y() - cy

        radius = size / 2.0
        dist = math.hypot(dx, dy)

        if dist > radius:
            scale = radius / dist
            dx *= scale
            dy *= scale
            dist = radius

        self._sat = (
            int(round((dist / radius) * 255))
            if radius else 0
        )

        angle_deg = math.degrees(
            math.atan2(dy, dx)
        ) + 90.0

        self._hue = int(angle_deg) % 360

        c = QColor.fromHsv(
            self._hue,
            self._sat,
            self._val
        )

        self.colorPicked.emit(
            c.red(),
            c.green(),
            c.blue()
        )

        self.update()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._pressed = True
            self._pick(ev.pos())

    def mouseMoveEvent(self, ev):
        if self._pressed:
            self._pick(ev.pos())

    def mouseReleaseEvent(self, ev):
        if not self._pressed:
            return

        self._pressed = False
        self._pick(ev.pos())
        self.colorCommitted.emit()


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()

        self.setObjectName("root")

        self.setAttribute(
            Qt.WA_TranslucentBackground
        )

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )

        self.setFocusPolicy(Qt.StrongFocus)

        self._pending = None
        self._last_rgb = (255, 255, 255)
        self._commit_worker = None
        self._commit_pending = False
        self._preview_workers = []

        self._send_timer = QTimer(self)
        self._send_timer.setSingleShot(True)
        self._send_timer.setInterval(
            SEND_DEBOUNCE_MS
        )
        self._send_timer.timeout.connect(
            self._flush_preview
        )

        self._build_ui()
        self._apply_style()
        self._position_above_osd()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        layout.setContentsMargins(
            22,
            20,
            22,
            20
        )

        layout.setSpacing(16)

        # Header ----------------------------------------------------------

        header = QHBoxLayout()
        header.setSpacing(10)

        title_box = QVBoxLayout()
        title_box.setSpacing(2)

        title = QLabel("lightctl")
        title.setObjectName("title")

        subtitle = QLabel("Lighting control")
        subtitle.setObjectName("subtitle")

        title_box.addWidget(title)
        title_box.addWidget(subtitle)

        header.addLayout(title_box)
        header.addStretch(1)

        layout.addLayout(header)

        # Colour wheel ---------------------------------------------------

        wheel_box = QVBoxLayout()
        wheel_box.setContentsMargins(
            0,
            4,
            0,
            0
        )

        self.wheel = ColorWheel()
        self.wheel.colorPicked.connect(
            self._on_color_picked
        )
        self.wheel.colorCommitted.connect(
            self._commit_on_release
        )

        wheel_box.addWidget(
            self.wheel,
            1
        )

        layout.addLayout(
            wheel_box,
            1
        )

        # Brightness -----------------------------------------------------

        brightness_title = QHBoxLayout()
        brightness_title.setSpacing(8)

        brightness_text = QLabel("Brightness")
        brightness_text.setObjectName(
            "sectionLabel"
        )

        brightness_title.addWidget(
            brightness_text
        )
        brightness_title.addStretch(1)

        self.bright_label = QLabel("100%")
        self.bright_label.setObjectName(
            "valueLabel"
        )
        self.bright_label.setMinimumWidth(48)
        self.bright_label.setAlignment(
            Qt.AlignRight | Qt.AlignVCenter
        )

        brightness_title.addWidget(
            self.bright_label
        )

        layout.addLayout(
            brightness_title
        )

        self.bright_slider = QSlider(
            Qt.Horizontal
        )

        self.bright_slider.setRange(
            1,
            100
        )

        self.bright_slider.setValue(100)

        self.bright_slider.valueChanged.connect(
            self._on_brightness_changed
        )

        layout.addWidget(
            self.bright_slider
        )

        # Controls -------------------------------------------------------

        controls = QHBoxLayout()
        controls.setSpacing(10)

        self.power_btn = QPushButton("Power")
        self.power_btn.setCheckable(True)
        self.power_btn.setChecked(True)
        self.power_btn.setObjectName(
            "controlButton"
        )
        self.power_btn.clicked.connect(
            self._toggle_power
        )

        self.viz_btn = QPushButton("Visualizer")
        self.viz_btn.setCheckable(True)
        self.viz_btn.setObjectName(
            "controlButton"
        )
        self.viz_btn.clicked.connect(
            self._toggle_visualizer
        )

        controls.addWidget(
            self.power_btn
        )
        controls.addWidget(
            self.viz_btn
        )

        layout.addLayout(
            controls
        )

        self._init_visualizer_state()

        # Footer ---------------------------------------------------------

        footer = QLabel("Esc to close")
        footer.setObjectName("footer")
        footer.setAlignment(
            Qt.AlignCenter
        )

        layout.addWidget(
            footer
        )

    def _apply_style(self):
        self.setStyleSheet("""
            QWidget#root {
                background: transparent;
            }

            QLabel {
                color: #e7e8eb;
                font-size: 12px;
            }

            QLabel#title {
                color: #f4f4f5;
                font-size: 18px;
                font-weight: 600;
            }

            QLabel#subtitle {
                color: #8f929a;
                font-size: 11px;
            }

            QLabel#sectionLabel {
                color: #aeb1b8;
                font-size: 11px;
                font-weight: 500;
            }

            QLabel#valueLabel {
                color: #f0f0f2;
                font-size: 12px;
                font-weight: 600;
            }

            QLabel#footer {
                color: #686b73;
                font-size: 10px;
                padding-top: 2px;
            }

            QPushButton#controlButton {
                background: rgba(255, 255, 255, 10);
                color: #cfd1d6;
                border: 1px solid rgba(255, 255, 255, 16);
                border-radius: 9px;
                padding: 9px 14px;
                font-size: 11px;
                font-weight: 500;
            }

            QPushButton#controlButton:hover {
                background: rgba(255, 255, 255, 18);
                border-color: rgba(255, 255, 255, 28);
            }

            QPushButton#controlButton:pressed {
                background: rgba(255, 255, 255, 24);
            }

            QPushButton#controlButton:checked {
                background: rgba(255, 255, 255, 22);
                color: #ffffff;
                border-color: rgba(255, 255, 255, 38);
            }

            QSlider::groove:horizontal {
                height: 6px;
                background: rgba(255, 255, 255, 16);
                border-radius: 3px;
            }

            QSlider::sub-page:horizontal {
                background: rgba(255, 255, 255, 155);
                border-radius: 3px;
            }

            QSlider::add-page:horizontal {
                background: rgba(255, 255, 255, 9);
                border-radius: 3px;
            }

            QSlider::handle:horizontal {
                background: #f4f4f5;
                width: 16px;
                height: 16px;
                margin: -5px 0;
                border-radius: 8px;
                border: none;
            }

            QSlider::handle:horizontal:hover {
                background: #ffffff;
            }
        """)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(
            QPainter.Antialiasing
        )

        # Outer shadow.
        shadow_path = QPainterPath()
        shadow_path.addRoundedRect(
            QRectF(
                3,
                4,
                self.width() - 6,
                self.height() - 5
            ),
            18,
            18
        )

        p.fillPath(
            shadow_path,
            QColor(0, 0, 0, 80)
        )

        # Main surface.
        path = QPainterPath()
        path.addRoundedRect(
            QRectF(
                0.5,
                0.5,
                self.width() - 1,
                self.height() - 1
            ),
            18,
            18
        )

        p.fillPath(
            path,
            CARD_BG
        )

        # Subtle border.
        p.setStyle(
            Qt.SolidLine
        )
        p.setBrush(Qt.NoBrush)
        p.setPen(
            QPen(
                CARD_BORDER,
                1
            )
        )

        p.drawPath(path)

    def _position_above_osd(self):
        screen = QApplication.primaryScreen().geometry()

        osd_top = (
            screen.y()
            + screen.height()
            - OSD_HEIGHT
            - OSD_MARGIN_BOTTOM
        )

        self.adjustSize()

        w = max(
            self.width(),
            OSD_WIDTH
        )

        h = self.height()

        x = (
            screen.x()
            + (screen.width() - w) // 2
        )

        y = (
            osd_top
            - h
            - GAP_ABOVE_OSD
        )

        self.setGeometry(
            x,
            y,
            w,
            h
        )

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        if not self._commit_pending:
            QApplication.instance().quit()

        ev.accept()

    # -- live previews ----------------------------------------------------

    def _queue_preview(self, cmd):
        self._pending = cmd
        self._send_timer.start()

    def _flush_preview(self):
        cmd = self._pending

        if cmd is None:
            return

        self._pending = None

        w = SendWorker(cmd)

        w.done.connect(
            w.deleteLater
        )

        self._preview_workers.append(w)

        w.finished.connect(
            lambda: (
                self._preview_workers.remove(w)
                if w in self._preview_workers
                else None
            )
        )

        w.start()

    # -- commit -----------------------------------------------------------

    def _commit(self, cmd):
        if self._commit_pending:
            return

        if self._send_timer.isActive():
            self._send_timer.stop()

        self._pending = None
        self._commit_pending = True

        self.hide()

        self._commit_worker = SendWorker(cmd)

        self._commit_worker.done.connect(
            self._on_commit_done
        )

        self._commit_worker.start()

    def _on_commit_done(self, ok, err):
        self._commit_pending = False

        if not ok:
            print(
                f"[gui] commit failed: {err}",
                file=sys.stderr
            )

        QApplication.instance().quit()

    # -- handlers ---------------------------------------------------------

    def _toggle_power(self):
        on = self.power_btn.isChecked()

        self._commit({
            "action": "toggle"
        })

    def _init_visualizer_state(self):
        try:
            active = bool(
                send({
                    "action": "visualizer_status"
                }).get("active")
            )
        except Exception:
            active = False

        self._set_viz_ui(active)

    def _set_viz_ui(self, active):
        self.viz_btn.setChecked(active)

    def _toggle_visualizer(self):
        self._set_viz_ui(
            self.viz_btn.isChecked()
        )

        self._commit({
            "action": "visualizer_toggle"
        })

    def _cmd_for_pick(self, r, g, b):
        if looks_white(r, g, b):
            hue = QColor(
                r,
                g,
                b
            ).hue()

            if hue < 0:
                temp = 50
            else:
                temp = hue_to_temp(hue)

            return {
                "action": "set_white",
                "brightness": self.bright_slider.value(),
                "temp_percent": temp,
            }

        return {
            "action": "set_rgb",
            "r": r,
            "g": g,
            "b": b,
            "brightness": self.bright_slider.value(),
        }

    def _on_color_picked(self, r, g, b):
        self._last_rgb = (
            r,
            g,
            b
        )

        self._set_viz_ui(False)

        self._queue_preview(
            self._cmd_for_pick(r, g, b)
        )

    def _on_brightness_changed(self, value):
        self.bright_label.setText(
            f"{value}%"
        )

        self.wheel.set_value(
            int(value * 2.55)
        )

        self._set_viz_ui(False)

        self._queue_preview({
            "action": "set_brightness",
            "value": value
        })

    def _commit_on_release(self):
        r, g, b = self._last_rgb

        self._commit(
            self._cmd_for_pick(r, g, b)
        )


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("lightctl")
    app.setQuitOnLastWindowClosed(False)

    win = MainWindow()
    win.resize(360, 500)
    win.show()

    sys.exit(
        app.exec_()
    )


if __name__ == "__main__":
    main()
