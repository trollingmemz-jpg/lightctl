#!/usr/bin/env python3
"""
lightctl GUI - colour / brightness popup.

Frameless popup for Tuya lights. The daemon owns all device connections;
this GUI only sends commands over the lightctl Unix socket.
"""

import json
import math
import os
import socket
import sys

from PyQt5.QtCore import (
    Qt, QEasingCurve, QPointF, QPropertyAnimation, QRectF,
    QSize, QThread, QTimer, pyqtProperty, pyqtSignal
)
from PyQt5.QtGui import (
    QBrush, QColor, QConicalGradient, QImage,
    QPainter, QPainterPath, QPen, QRadialGradient
)
from PyQt5.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget
)


SOCK_PATH = os.path.expanduser("~/.local/run/lightctl/lightctl.sock")

SEND_DEBOUNCE_MS = 80
GLIDE_MS = 260

WIN_W, WIN_H = 380, 520

STATE_PATH = os.path.expanduser(
    "~/.config/lightctl/gui_state.json"
)

OSD_WIDTH, OSD_HEIGHT = 320, 64
OSD_MARGIN_BOTTOM = 90
GAP_ABOVE_OSD = 12

CARD_BG = QColor(18, 19, 23, 250)
CARD_BORDER = QColor(255, 255, 255, 20)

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
        self.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Expanding
        )

        self._hue = 0
        self._sat = 255
        self._val = 255

        self._wheel_img = None
        self._wheel_size = 0
        self._pressed = False

    def set_value(self, val):
        self._val = max(0, min(255, int(val)))
        self.update()

    def set_rgb(self, r, g, b):
        c = QColor(r, g, b)
        self._hue, self._sat, self._val = c.getHsv()[:3]
        self.update()

    def _ensure_wheel(self, size):
        if (
            self._wheel_img is not None
            and self._wheel_size == size
        ):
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

        for i in range(361):
            pos = i / 360.0
            hue = (360 - i) % 360
            conic.setColorAt(
                pos,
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
            0.82,
            QColor(255, 255, 255, 35)
        )

        radial.setColorAt(
            1.0,
            QColor(255, 255, 255, 0)
        )

        p.setBrush(QBrush(radial))
        p.drawEllipse(rect)

        p.end()

        self._wheel_img = img
        self._wheel_size = size

    def paintEvent(self, ev):
        size = min(
            self.width(),
            self.height()
        )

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

        angle = math.radians(
            self._hue - 90
        )

        radius = (
            self._sat / 255.0
        ) * (size / 2.0)

        mx = cx + math.cos(angle) * radius
        my = cy + math.sin(angle) * radius

        p.setPen(
            QPen(
                QColor(0, 0, 0, 210),
                4
            )
        )

        p.drawEllipse(
            QPointF(mx, my),
            9,
            9
        )

        p.setPen(
            QPen(
                QColor(255, 255, 255, 245),
                2
            )
        )

        p.drawEllipse(
            QPointF(mx, my),
            8,
            8
        )

    def _pick(self, pos):
        size = min(
            self.width(),
            self.height()
        )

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

        angle_deg = (
            math.degrees(
                math.atan2(dy, dx)
            ) + 90.0
        )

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


class BrightnessRing(QWidget):
    """
    Radial brightness control.

    The active arc and handle use the exact same angle mapping,
    so the handle always sits precisely at the end of the line.

    Brightness runs through a 300-degree arc, leaving a small gap
    at the bottom so 1% and 100% never overlap.
    """

    brightnessChanged = pyqtSignal(int)
    brightnessCommitted = pyqtSignal()

    START_DEG = 120.0
    SWEEP_DEG = 300.0

    def __init__(self):
        super().__init__()

        self.setMinimumSize(240, 240)

        self.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Expanding
        )

        self._value = 100
        self._pressed = False

    def set_value(self, value):
        self._value = max(
            1,
            min(100, int(value))
        )

        self.update()

    def value(self):
        return self._value

    def _geometry(self):
        size = min(
            self.width(),
            self.height()
        )

        x = (self.width() - size) / 2.0
        y = (self.height() - size) / 2.0

        cx = x + size / 2.0
        cy = y + size / 2.0

        radius = size * 0.36

        return cx, cy, radius

    def _angle_for_value(self, value=None):
        if value is None:
            value = self._value

        return (
            self.START_DEG
            + (value / 100.0) * self.SWEEP_DEG
        )

    def _point_for_value(self):
        cx, cy, radius = self._geometry()

        angle = math.radians(
            self._angle_for_value()
        )

        return (
            cx + math.cos(angle) * radius,
            cy + math.sin(angle) * radius
        )

    def _value_from_pos(self, pos):
        cx, cy, radius = self._geometry()

        dx = pos.x() - cx
        dy = pos.y() - cy

        if math.hypot(dx, dy) < 1:
            return self._value

        angle = math.degrees(
            math.atan2(dy, dx)
        ) % 360.0

        start = self.START_DEG
        sweep = self.SWEEP_DEG

        delta = (angle - start) % 360.0

        if delta <= sweep:
            value = (
                delta / sweep
            ) * 100.0

        else:
            # Outside the usable arc: snap to whichever endpoint
            # is physically closer.
            distance_to_start = min(
                delta,
                360.0 - delta
            )

            distance_to_end = min(
                abs(delta - sweep),
                360.0 - abs(delta - sweep)
            )

            value = (
                0.0
                if distance_to_start < distance_to_end
                else 100.0
            )

        return max(
            1,
            min(
                100,
                int(round(value))
            )
        )

    def _set_from_pos(self, pos):
        value = self._value_from_pos(pos)

        if value == self._value:
            return

        self._value = value

        self.brightnessChanged.emit(
            value
        )

        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)

        p.setRenderHint(
            QPainter.Antialiasing
        )

        cx, cy, radius = self._geometry()

        rect = QRectF(
            cx - radius,
            cy - radius,
            radius * 2,
            radius * 2
        )

        # ----------------------------------------------------------
        # Soft glow track.
        # ----------------------------------------------------------

        p.setPen(
            QPen(
                QColor(255, 255, 255, 8),
                18,
                Qt.SolidLine,
                Qt.RoundCap
            )
        )

        p.drawArc(
            rect,
            int(self.START_DEG * 16),
            int(-self.SWEEP_DEG * 16)
        )

        # ----------------------------------------------------------
        # Track.
        # ----------------------------------------------------------

        p.setPen(
            QPen(
                QColor(255, 255, 255, 24),
                8,
                Qt.SolidLine,
                Qt.RoundCap
            )
        )

        p.drawArc(
            rect,
            int(self.START_DEG * 16),
            int(-self.SWEEP_DEG * 16)
        )

        # ----------------------------------------------------------
        # Active arc.
        #
        # Same start angle + same sweep mapping as the handle.
        # ----------------------------------------------------------

        active_span = (
            -self._value
            * self.SWEEP_DEG
            * 16.0
            / 100.0
        )

        p.setPen(
            QPen(
                QColor(235, 237, 242, 225),
                8,
                Qt.SolidLine,
                Qt.RoundCap
            )
        )

        p.drawArc(
            rect,
            int(self.START_DEG * 16),
            int(active_span)
        )

        # ----------------------------------------------------------
        # Centre value.
        # ----------------------------------------------------------

        value_text = f"{self._value}%"

        p.setPen(
            QColor(255, 255, 255, 245)
        )

        font = p.font()
        font.setPointSize(22)
        font.setBold(True)
        p.setFont(font)

        text_rect = QRectF(
            cx - 70,
            cy - 22,
            140,
            44
        )

        p.drawText(
            text_rect,
            Qt.AlignCenter,
            value_text
        )

        # ----------------------------------------------------------
        # Label.
        # ----------------------------------------------------------

        p.setPen(
            QColor(255, 255, 255, 90)
        )

        font = p.font()
        font.setPointSize(9)
        font.setBold(False)
        p.setFont(font)

        p.drawText(
            QRectF(
                cx - 70,
                cy + 20,
                140,
                20
            ),
            Qt.AlignCenter,
            "BRIGHTNESS"
        )

        # ----------------------------------------------------------
        # Handle.
        # ----------------------------------------------------------

        hx, hy = self._point_for_value()

        p.setPen(
            QPen(
                QColor(0, 0, 0, 190),
                4
            )
        )

        p.setBrush(
            QColor(245, 246, 248, 255)
        )

        p.drawEllipse(
            QPointF(hx, hy),
            10,
            10
        )

        p.setPen(
            QPen(
                QColor(255, 255, 255, 220),
                2
            )
        )

        p.setBrush(Qt.NoBrush)

        p.drawEllipse(
            QPointF(hx, hy),
            10,
            10
        )

    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton:
            return

        self._pressed = True
        self._set_from_pos(ev.pos())

    def mouseMoveEvent(self, ev):
        if self._pressed:
            self._set_from_pos(ev.pos())

    def mouseReleaseEvent(self, ev):
        if not self._pressed:
            return

        self._pressed = False
        self._set_from_pos(ev.pos())
        self.brightnessCommitted.emit()


class ControlSwap(QWidget):
    """
    Two control widgets occupying the same area.

    Switching modes slides the old control out while the new
    control slides in from the opposite side.
    """

    def __init__(self, first, second):
        super().__init__()

        self.first = first
        self.second = second

        self.first.setParent(self)
        self.second.setParent(self)

        self._current = 0
        self._anim = None
        self._swap_progress = 0.0

        self.first.show()
        self.second.hide()

    def current(self):
        return self._current

    def resizeEvent(self, ev):
        w = self.width()
        h = self.height()

        if self._anim and self._anim.state() == QPropertyAnimation.Running:
            return

        current = (
            self.first
            if self._current == 0
            else self.second
        )

        current.setGeometry(
            0,
            0,
            w,
            h
        )

        other = (
            self.second
            if self._current == 0
            else self.first
        )

        other.hide()

    def set_current(self, index, animate=True):
        index = 0 if index == 0 else 1

        if index == self._current:
            return

        outgoing = (
            self.first
            if self._current == 0
            else self.second
        )

        incoming = (
            self.first
            if index == 0
            else self.second
        )

        w = self.width()
        h = self.height()

        if w <= 0 or h <= 0:
            self._current = index
            incoming.setGeometry(
                0,
                0,
                w,
                h
            )
            incoming.show()
            outgoing.hide()
            return

        if self._anim is not None:
            self._anim.stop()

        # Colour -> Brightness:
        # outgoing moves left, incoming enters from right.
        #
        # Brightness -> Colour:
        # outgoing moves right, incoming enters from left.
        if index == 1:
            incoming_start = QPointF(w, 0)
            outgoing_end = QPointF(-w, 0)

        else:
            incoming_start = QPointF(-w, 0)
            outgoing_end = QPointF(w, 0)

        incoming.setGeometry(
            int(incoming_start.x()),
            int(incoming_start.y()),
            w,
            h
        )

        outgoing.setGeometry(
            0,
            0,
            w,
            h
        )

        incoming.show()
        incoming.raise_()

        self._current = index

        anim_out = QPropertyAnimation(
            outgoing,
            b"pos",
            self
        )

        anim_in = QPropertyAnimation(
            incoming,
            b"pos",
            self
        )

        anim_out.setDuration(
            GLIDE_MS
        )

        anim_in.setDuration(
            GLIDE_MS
        )

        anim_out.setEasingCurve(
            QEasingCurve.OutCubic
        )

        anim_in.setEasingCurve(
            QEasingCurve.OutCubic
        )

        anim_out.setStartValue(
            QPointF(0, 0)
        )

        anim_out.setEndValue(
            outgoing_end
        )

        anim_in.setStartValue(
            incoming_start
        )

        anim_in.setEndValue(
            QPointF(0, 0)
        )

        # Keep both animations alive.
        self._anim = QPropertyAnimation(
            self,
            b"swapProgress",
            self
        )

        self._swap_out = anim_out
        self._swap_in = anim_in

        self._swap_progress = 0.0

        self._anim.setDuration(
            GLIDE_MS
        )

        self._anim.setEasingCurve(
            QEasingCurve.OutCubic
        )

        self._anim.setStartValue(
            0.0
        )

        self._anim.setEndValue(
            1.0
        )

        self._anim.valueChanged.connect(
            lambda value: self._update_swap(
                value,
                outgoing,
                incoming,
                outgoing_end,
                incoming_start
            )
        )

        self._anim.finished.connect(
            lambda: self._finish_swap(
                outgoing,
                incoming
            )
        )

        self._anim.start()

    def _get_swap_progress(self):
        return self._swap_progress

    def _set_swap_progress(self, value):
        self._swap_progress = value

    swapProgress = pyqtProperty(
        float,
        _get_swap_progress,
        _set_swap_progress
    )

    def _update_swap(
        self,
        value,
        outgoing,
        incoming,
        outgoing_end,
        incoming_start
    ):
        t = float(value)

        outgoing_x = (
            outgoing_end.x() * t
        )

        incoming_x = (
            incoming_start.x()
            * (1.0 - t)
        )

        outgoing.move(
            int(round(outgoing_x)),
            0
        )

        incoming.move(
            int(round(incoming_x)),
            0
        )

    def _finish_swap(
        self,
        outgoing,
        incoming
    ):
        outgoing.hide()

        incoming.setGeometry(
            0,
            0,
            self.width(),
            self.height()
        )

        incoming.show()
        incoming.raise_()

        self._anim = None


class PageStack(QWidget):

    def __init__(self):
        super().__init__()

        self._pages = []
        self._index = 0
        self._offset = 0.0

        self._anim = QPropertyAnimation(
            self,
            b"offset",
            self
        )

        self._anim.setDuration(GLIDE_MS)

        self._anim.setEasingCurve(
            QEasingCurve.OutCubic
        )

    @property
    def index(self):
        return self._index

    def add_page(self, page):
        page.setParent(self)
        self._pages.append(page)
        self._layout_pages()

    def set_index(self, i, animate=True):
        i = max(
            0,
            min(
                len(self._pages) - 1,
                i
            )
        )

        self._index = i
        self._anim.stop()

        if animate:
            self._anim.setStartValue(
                self._offset
            )

            self._anim.setEndValue(
                float(i)
            )

            self._anim.start()

        else:
            self._set_offset(float(i))

    def _get_offset(self):
        return self._offset

    def _set_offset(self, value):
        self._offset = value
        self._layout_pages()

    offset = pyqtProperty(
        float,
        _get_offset,
        _set_offset
    )

    def _layout_pages(self):
        w, h = self.width(), self.height()

        for i, page in enumerate(self._pages):
            x = int(
                round(
                    (i - self._offset) * w
                )
            )

            page.setGeometry(
                x,
                0,
                w,
                h
            )

            page.setVisible(
                -w < x < w
            )

    def resizeEvent(self, ev):
        self._layout_pages()

    def sizeHint(self):
        return QSize(
            max(
                (
                    p.sizeHint().width()
                    for p in self._pages
                ),
                default=0
            ),
            max(
                (
                    p.sizeHint().height()
                    for p in self._pages
                ),
                default=0
            )
        )

    def minimumSizeHint(self):
        return QSize(
            max(
                (
                    p.minimumSizeHint().width()
                    for p in self._pages
                ),
                default=0
            ),
            max(
                (
                    p.minimumSizeHint().height()
                    for p in self._pages
                ),
                default=0
            )
        )


class Dots(QWidget):

    def __init__(self):
        super().__init__()

        self._count = 0
        self._index = 0

        self.setFixedHeight(8)

    def set_state(self, count, index):
        self._count = count
        self._index = index

        self.setFixedWidth(
            max(1, count * 13)
        )

        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)

        p.setRenderHint(
            QPainter.Antialiasing
        )

        p.setPen(Qt.NoPen)

        for i in range(self._count):
            if i == self._index:
                p.setBrush(
                    QColor(235, 235, 240, 230)
                )

                radius = 3.5

            else:
                p.setBrush(
                    QColor(255, 255, 255, 55)
                )

                radius = 2.5

            p.drawEllipse(
                QPointF(
                    6 + i * 13,
                    4
                ),
                radius,
                radius
            )


class DevicePanel(QWidget):

    def __init__(self, name, host):
        super().__init__()

        self.name = name
        self.host = host

        self._last_rgb = (
            255,
            255,
            255
        )

        self._brightness = 100
        self._mode = "colour"

        layout = QVBoxLayout(self)

        layout.setContentsMargins(
            0,
            0,
            0,
            0
        )

        layout.setSpacing(12)

        # --------------------------------------------------------------
        # Power
        # --------------------------------------------------------------

        power_row = QHBoxLayout()
        power_row.setSpacing(10)

        power_text = QVBoxLayout()
        power_text.setSpacing(1)

        label = QLabel("Power")
        label.setObjectName(
            "sectionTitle"
        )

        sub = QLabel("Light output")
        sub.setObjectName(
            "sectionSub"
        )

        power_text.addWidget(label)
        power_text.addWidget(sub)

        power_row.addLayout(power_text)
        power_row.addStretch(1)

        self.power_btn = QPushButton("On")
        self.power_btn.setObjectName(
            "pillButton"
        )

        self.power_btn.setCheckable(True)
        self.power_btn.setChecked(True)

        self.power_btn.setFixedSize(
            72,
            32
        )

        self.power_btn.setFocusPolicy(
            Qt.NoFocus
        )

        self.power_btn.clicked.connect(
            self._toggle_power
        )

        power_row.addWidget(
            self.power_btn
        )

        layout.addLayout(power_row)

        # --------------------------------------------------------------
        # Mode switch
        # --------------------------------------------------------------

        mode_frame = QWidget()
        mode_frame.setObjectName(
            "modeFrame"
        )

        mode_layout = QHBoxLayout(
            mode_frame
        )

        mode_layout.setContentsMargins(
            4,
            4,
            4,
            4
        )

        mode_layout.setSpacing(4)

        self.colour_btn = QPushButton(
            "Colour"
        )

        self.brightness_btn = QPushButton(
            "Brightness"
        )

        for button in (
            self.colour_btn,
            self.brightness_btn
        ):
            button.setObjectName(
                "modeButton"
            )

            button.setCheckable(True)
            button.setFocusPolicy(
                Qt.NoFocus
            )

            button.setFixedHeight(
                30
            )

            mode_layout.addWidget(
                button,
                1
            )

        self.colour_btn.setChecked(True)

        self.colour_btn.clicked.connect(
            lambda: self._set_mode("colour")
        )

        self.brightness_btn.clicked.connect(
            lambda: self._set_mode("brightness")
        )

        layout.addWidget(
            mode_frame
        )

        # --------------------------------------------------------------
        # Control area
        # --------------------------------------------------------------

        self.control_frame = QWidget()
        self.control_frame.setObjectName(
            "controlFrame"
        )

        control_layout = QVBoxLayout(
            self.control_frame
        )

        control_layout.setContentsMargins(
            8,
            8,
            8,
            8
        )

        control_layout.setSpacing(0)

        self.wheel = ColorWheel()

        self.wheel.colorPicked.connect(
            self._on_color_picked
        )

        self.wheel.colorCommitted.connect(
            self._commit_color
        )

        self.brightness_ring = BrightnessRing()

        self.brightness_ring.set_value(
            self._brightness
        )

        self.brightness_ring.brightnessChanged.connect(
            self._on_brightness_changed
        )

        self.brightness_ring.brightnessCommitted.connect(
            self._commit_brightness
        )

        # Both controls occupy the same area and slide between
        # one another.
        self.control_swap = ControlSwap(
            self.wheel,
            self.brightness_ring
        )

        control_layout.addWidget(
            self.control_swap
        )

        layout.addWidget(
            self.control_frame,
            1
        )

    # --------------------------------------------------------------
    # Mode
    # --------------------------------------------------------------

    def _set_mode(self, mode):
        self._mode = mode

        colour = mode == "colour"

        self.colour_btn.setChecked(
            colour
        )

        self.brightness_btn.setChecked(
            not colour
        )

        self.control_swap.set_current(
            0 if colour else 1,
            animate=True
        )

        self.host.update_status(
            "Colour" if colour else "Brightness"
        )

    # --------------------------------------------------------------
    # Commands
    # --------------------------------------------------------------

    def _tag(self, cmd):
        return dict(
            cmd,
            device=self.name
        )

    def _toggle_power(self):
        on = self.power_btn.isChecked()

        self.power_btn.setText(
            "On" if on else "Off"
        )

        self.host.commit(
            self._tag({
                "action": "toggle"
            })
        )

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

            return self._tag({
                "action": "set_white",
                "brightness": self._brightness,
                "temp_percent": temp
            })

        return self._tag({
            "action": "set_rgb",
            "r": r,
            "g": g,
            "b": b,
            "brightness": self._brightness
        })

    # --------------------------------------------------------------
    # Colour
    # --------------------------------------------------------------

    def _on_color_picked(self, r, g, b):
        self._last_rgb = (
            r,
            g,
            b
        )

        self.host.set_viz_ui(False)

        self.host.update_status(
            "Colour"
        )

        self.host.queue_preview(
            self._cmd_for_pick(
                r,
                g,
                b
            )
        )

    def _commit_color(self):
        r, g, b = self._last_rgb

        self.host.commit(
            self._cmd_for_pick(
                r,
                g,
                b
            )
        )

    # --------------------------------------------------------------
    # Brightness
    # --------------------------------------------------------------

    def _on_brightness_changed(self, value):
        self._brightness = value

        self.host.set_viz_ui(False)

        self.host.update_status(
            f"Brightness · {value}%"
        )

        self.host.queue_preview(
            self._tag({
                "action": "set_brightness",
                "value": value
            })
        )

    def _commit_brightness(self):
        self.host.commit(
            self._tag({
                "action": "set_brightness",
                "value": self._brightness
            })
        )


class MainWindow(QWidget):

    def __init__(self):
        super().__init__()

        self.setObjectName(
            "root"
        )

        self.setAttribute(
            Qt.WA_TranslucentBackground
        )

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )

        self.setFocusPolicy(
            Qt.StrongFocus
        )

        self._pending = None
        self._commit_worker = None
        self._commit_pending = False
        self._preview_workers = []

        self._status_text = "Ready"

        self._send_timer = QTimer(self)

        self._send_timer.setSingleShot(
            True
        )

        self._send_timer.setInterval(
            SEND_DEBOUNCE_MS
        )

        self._send_timer.timeout.connect(
            self._flush_preview
        )

        self._build_ui()
        self._apply_style()
        self._position_above_osd()

    # --------------------------------------------------------------
    # UI
    # --------------------------------------------------------------

    def _build_ui(self):
        layout = QVBoxLayout(self)

        layout.setContentsMargins(
            20,
            18,
            20,
            18
        )

        layout.setSpacing(10)

        self._devices, self._default_device = (
            self._fetch_devices()
        )

        self.device = self._initial_device()

        self.header = QWidget()

        header = QHBoxLayout(
            self.header
        )

        header.setContentsMargins(
            0,
            0,
            0,
            0
        )

        header.setSpacing(8)

        self.prev_btn = QPushButton("‹")
        self.next_btn = QPushButton("›")

        for button, delta in (
            (self.prev_btn, -1),
            (self.next_btn, 1)
        ):
            button.setObjectName(
                "navBtn"
            )

            button.setFixedSize(
                34,
                34
            )

            button.setFocusPolicy(
                Qt.NoFocus
            )

            button.clicked.connect(
                lambda _=False, d=delta:
                self._step_page(d)
            )

        self.title = QLabel()
        self.title.setObjectName(
            "title"
        )

        self.title.setAlignment(
            Qt.AlignCenter
        )

        self.device_caption = QLabel(
            "LIGHT"
        )

        self.device_caption.setObjectName(
            "caption"
        )

        self.device_caption.setAlignment(
            Qt.AlignCenter
        )

        self.status_label = QLabel(
            "●  Ready"
        )

        self.status_label.setObjectName(
            "statusLabel"
        )

        self.status_label.setAlignment(
            Qt.AlignCenter
        )

        self.dots = Dots()

        centre = QVBoxLayout()
        centre.setSpacing(1)

        centre.addWidget(
            self.device_caption
        )

        centre.addWidget(
            self.title
        )

        centre.addWidget(
            self.status_label
        )

        centre.addWidget(
            self.dots,
            0,
            Qt.AlignHCenter
        )

        header.addWidget(
            self.prev_btn
        )

        header.addLayout(
            centre,
            1
        )

        header.addWidget(
            self.next_btn
        )

        layout.addWidget(
            self.header
        )

        self.header.setVisible(
            len(self._devices) > 1
        )

        self.stack = PageStack()

        self.panels = []

        for name in self._devices:
            panel = DevicePanel(
                name,
                self
            )

            self.stack.add_page(
                panel
            )

            self.panels.append(
                panel
            )

        layout.addWidget(
            self.stack,
            1
        )

        footer = QWidget()
        footer.setObjectName(
            "footer"
        )

        footer_layout = QHBoxLayout(
            footer
        )

        footer_layout.setContentsMargins(
            12,
            8,
            12,
            8
        )

        footer_layout.setSpacing(8)

        self.viz_btn = QPushButton(
            "Visualiser"
        )

        self.viz_btn.setObjectName(
            "footerButton"
        )

        self.viz_btn.setCheckable(
            True
        )

        self.viz_btn.setFixedHeight(
            34
        )

        self.viz_btn.setFocusPolicy(
            Qt.NoFocus
        )

        self.viz_btn.setToolTip(
            "Pulse all lights to music"
            if len(self._devices) > 1
            else ""
        )

        self.viz_btn.clicked.connect(
            self._toggle_visualizer
        )

        footer_layout.addWidget(
            self.viz_btn,
            1
        )

        self.match_btn = QPushButton(
            "Match lights"
        )

        self.match_btn.setObjectName(
            "footerButton"
        )

        self.match_btn.setFixedHeight(
            34
        )

        self.match_btn.setFocusPolicy(
            Qt.NoFocus
        )

        self.match_btn.setToolTip(
            "Copy this light's colour "
            "to the other light(s)"
        )

        self.match_btn.setEnabled(
            len(self._devices) > 1
        )

        self.match_btn.clicked.connect(
            self._match_lights
        )

        footer_layout.addWidget(
            self.match_btn,
            1
        )

        layout.addWidget(
            footer
        )

        self._init_visualizer_state()

        start = self._devices.index(
            self.device
        )

        self.stack.set_index(
            start,
            animate=False
        )

        self._refresh_header()

    # --------------------------------------------------------------
    # Devices
    # --------------------------------------------------------------

    def _fetch_devices(self):
        try:
            resp = send({
                "action": "list_devices"
            })

            names = resp.get(
                "devices"
            ) or []

            if names:
                return (
                    names,
                    resp.get(
                        "default",
                        names[0]
                    )
                )

        except Exception:
            pass

        return [
            "bulb"
        ], "bulb"

    def _initial_device(self):
        try:
            with open(STATE_PATH) as f:
                last = json.load(f).get(
                    "device"
                )

            if last in self._devices:
                return last

        except Exception:
            pass

        return self._default_device

    def _save_device(self):
        try:
            os.makedirs(
                os.path.dirname(
                    STATE_PATH
                ),
                exist_ok=True
            )

            with open(
                STATE_PATH,
                "w"
            ) as f:
                json.dump(
                    {
                        "device":
                        self.device
                    },
                    f
                )

        except OSError:
            pass

    def _step_page(self, delta):
        target = (
            self.stack.index
            + delta
        )

        if 0 <= target < len(
            self._devices
        ):
            self._go_to(target)

    def _go_to(self, index):
        if self._send_timer.isActive():
            self._send_timer.stop()
            self._flush_preview()

        self.stack.set_index(
            index,
            animate=True
        )

        self.device = (
            self._devices[index]
        )

        self._save_device()
        self._refresh_header()

    def _refresh_header(self):
        idx = self.stack.index
        name = self._devices[idx]

        self.title.setText(
            name[:1].upper()
            + name[1:]
        )

        self.dots.set_state(
            len(self._devices),
            idx
        )

        self.prev_btn.setEnabled(
            idx > 0
        )

        self.next_btn.setEnabled(
            idx < len(self._devices) - 1
        )

    # --------------------------------------------------------------
    # Status
    # --------------------------------------------------------------

    def update_status(self, text):
        self._status_text = text

        self.status_label.setText(
            f"●  {text}"
        )

    # --------------------------------------------------------------
    # Commands
    # --------------------------------------------------------------

    def _match_lights(self):
        self.commit({
            "action": "match_devices",
            "device": self.device
        })

    # --------------------------------------------------------------
    # Styling
    # --------------------------------------------------------------

    def _apply_style(self):
        self.setStyleSheet("""
            QWidget#root {
                background: transparent;
            }

            QLabel {
                color: #c9cbd1;
                font-size: 12px;
            }

            QLabel#caption {
                color: rgba(255,255,255,110);
                font-size: 9px;
                font-weight: 700;
                letter-spacing: 2px;
            }

            QLabel#title {
                color: #ffffff;
                font-size: 16px;
                font-weight: 600;
            }

            QLabel#statusLabel {
                color: rgba(235,237,242,145);
                font-size: 9px;
                font-weight: 500;
            }

            QLabel#sectionTitle {
                color: #eeeeF2;
                font-size: 12px;
                font-weight: 600;
            }

            QLabel#sectionSub {
                color: rgba(255,255,255,95);
                font-size: 10px;
            }

            QPushButton {
                color: #eeeeF2;
                background: rgba(255,255,255,18);
                border: 1px solid rgba(255,255,255,18);
                border-radius: 10px;
                padding: 4px 10px;
                font-size: 11px;
            }

            QPushButton:hover {
                background: rgba(255,255,255,28);
                border: 1px solid rgba(255,255,255,28);
            }

            QPushButton:pressed {
                background: rgba(255,255,255,35);
            }

            QPushButton:checked {
                color: #ffffff;
                background: rgba(255,255,255,42);
                border: 1px solid rgba(255,255,255,55);
            }

            QPushButton:disabled {
                color: rgba(255,255,255,35);
                background: transparent;
                border-color: transparent;
            }

            QPushButton#pillButton {
                border-radius: 16px;
                font-weight: 600;
            }

            QPushButton#navBtn {
                background: rgba(255,255,255,14);
                border-radius: 17px;
                border: 1px solid rgba(255,255,255,15);
                padding: 0 0 3px 0;
                font-size: 22px;
            }

            QPushButton#navBtn:disabled {
                background: transparent;
                color: rgba(255,255,255,35);
                border-color: transparent;
            }

            QWidget#modeFrame {
                background: rgba(255,255,255,7);
                border: 1px solid rgba(255,255,255,12);
                border-radius: 13px;
            }

            QPushButton#modeButton {
                background: transparent;
                border: 1px solid transparent;
                border-radius: 9px;
                font-size: 10px;
                font-weight: 600;
            }

            QPushButton#modeButton:hover {
                background: rgba(255,255,255,12);
            }

            QPushButton#modeButton:checked {
                background: rgba(255,255,255,30);
                border-color: rgba(255,255,255,30);
            }

            QWidget#controlFrame {
                background: rgba(255,255,255,7);
                border: 1px solid rgba(255,255,255,14);
                border-radius: 18px;
            }

            QWidget#footer {
                background: rgba(255,255,255,7);
                border: 1px solid rgba(255,255,255,12);
                border-radius: 14px;
            }

            QPushButton#footerButton {
                background: transparent;
                border: 1px solid transparent;
                border-radius: 9px;
                font-weight: 600;
            }

            QPushButton#footerButton:hover {
                background: rgba(255,255,255,16);
            }

            QPushButton#footerButton:checked {
                background: rgba(255,255,255,30);
                border-color: rgba(255,255,255,30);
            }
        """)

    # --------------------------------------------------------------
    # Window
    # --------------------------------------------------------------

    def paintEvent(self, ev):
        p = QPainter(self)

        p.setRenderHint(
            QPainter.Antialiasing
        )

        path = QPainterPath()

        path.addRoundedRect(
            QRectF(
                0,
                0,
                self.width(),
                self.height()
            ),
            18,
            18
        )

        p.fillPath(
            path,
            CARD_BG
        )

        p.setPen(
            QPen(
                CARD_BORDER,
                1
            )
        )

        p.drawPath(path)

    def _position_above_osd(self):
        screen = (
            QApplication
            .primaryScreen()
            .geometry()
        )

        osd_top = (
            screen.y()
            + screen.height()
            - OSD_HEIGHT
            - OSD_MARGIN_BOTTOM
        )

        w = max(
            WIN_W,
            OSD_WIDTH,
            self.sizeHint().width()
        )

        h = max(
            WIN_H,
            self.sizeHint().height()
        )

        x = (
            screen.x()
            + (
                screen.width()
                - w
            ) // 2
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

        elif ev.key() == Qt.Key_Left:
            self._step_page(-1)

        elif ev.key() == Qt.Key_Right:
            self._step_page(1)

        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        if not self._commit_pending:
            QApplication.instance().quit()

        ev.accept()

    # --------------------------------------------------------------
    # Previews
    # --------------------------------------------------------------

    def queue_preview(self, cmd):
        self._pending = cmd
        self._send_timer.start()

    def _flush_preview(self):
        cmd = self._pending

        if cmd is None:
            return

        self._pending = None

        w = SendWorker(cmd)

        w.finished.connect(
            w.deleteLater
        )

        self._preview_workers.append(
            w
        )

        w.finished.connect(
            lambda:
            self._preview_workers.remove(w)
            if w in self._preview_workers
            else None
        )

        w.start()

    # --------------------------------------------------------------
    # Commits
    # --------------------------------------------------------------

    def commit(self, cmd):
        if self._commit_pending:
            return

        if self._send_timer.isActive():
            self._send_timer.stop()

        self._pending = None
        self._commit_pending = True

        self.hide()

        self._commit_worker = SendWorker(
            cmd
        )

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

    # --------------------------------------------------------------
    # Visualiser
    # --------------------------------------------------------------

    def _init_visualizer_state(self):
        try:
            active = bool(
                send({
                    "action":
                    "visualizer_status"
                }).get("active")
            )

        except Exception:
            active = False

        self.set_viz_ui(active)

    def set_viz_ui(self, active):
        self.viz_btn.setChecked(
            active
        )

        self.viz_btn.setText(
            "Visualiser  •  On"
            if active
            else "Visualiser"
        )

        if active:
            self.update_status(
                "Visualiser"
            )

        else:
            self.update_status(
                "Ready"
            )

    def _toggle_visualizer(self):
        self.set_viz_ui(
            self.viz_btn.isChecked()
        )

        self.commit({
            "action":
            "visualizer_toggle"
        })


def main():
    app = QApplication(sys.argv)

    app.setApplicationName(
        "lightctl"
    )

    app.setQuitOnLastWindowClosed(
        False
    )

    win = MainWindow()
    win.show()

    sys.exit(
        app.exec_()
    )


if __name__ == "__main__":
    main()
