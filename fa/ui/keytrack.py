"""On-timeline motion editor for one keyframe property track.

The widget only draws keys and reports user intent. It never changes the
project: the studio turns ``keyMoved`` and ``addRequested`` into undoable
edits, and seeks the playhead on ``seekRequested``.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QToolTip, QWidget

LEFT = 110          # aligns with Timeline's label column
RIGHT = 18
BAND_TOP = 10
BAND_HEIGHT = 18
DIAMOND = 6
HIT_RADIUS = 8
MIN_GAP = 0.001


def _number(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


class KeyframeTrack(QWidget):
    """One property's keys as diamonds over the shot duration."""

    keySelected = Signal(str, int)
    keyMoved = Signal(str, int, float)
    dragFinished = Signal()
    seekRequested = Signal(int)
    addRequested = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.prop = ""
        self._keys: list[dict] = []
        self._duration = 10.0
        self._fps = 30.0
        self._frame = 0
        self._selected = -1
        self._drag: tuple[int, float] | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(34)
        self.setToolTip("Click a key to select it, drag it to retime, "
                        "double-click empty space to add one.")
        self.setAccessibleName("Motion key track")

    # -- state ----------------------------------------------------------

    def set_track(self, prop, keys, duration, fps=30.0, frame=0):
        """Show ``keys`` for ``prop``; tolerant of legacy or odd values."""
        self.prop = str(prop or "")
        self._duration = max(0.0, _number(duration, 0.0))
        self._fps = max(1.0, _number(fps, 30.0))
        cleaned = []
        for key in keys or ():
            if not isinstance(key, dict):
                continue
            moment = min(self._duration, max(0.0, _number(key.get("t"), 0.0)))
            cleaned.append({"t": moment, "v": key.get("v"),
                            "ease": str(key.get("ease") or "linear")})
        cleaned.sort(key=lambda item: item["t"])
        self._keys = cleaned
        self._selected = min(self._selected, len(cleaned) - 1)
        self._frame = max(0, int(_number(frame, 0)))
        self.update()

    def set_playhead(self, frame):
        frame = int(_number(frame, 0))
        if frame != self._frame:
            self._frame = max(0, frame)
            self.update()

    def keys(self):
        """Return a copy of the shown keys, for callers and tests."""
        return [dict(key) for key in self._keys]

    def selected_index(self):
        return self._selected

    def select(self, index):
        self._selected = index if 0 <= index < len(self._keys) else -1
        self.update()

    def sizeHint(self):
        return QSize(480, 34)

    # -- geometry -------------------------------------------------------

    def _band(self):
        left = LEFT
        span = max(1, self.width() - LEFT - RIGHT)
        return left, span

    def key_x(self, index):
        left, span = self._band()
        if not 0 <= index < len(self._keys) or self._duration <= 0:
            return None
        return left + span * min(1.0, self._keys[index]["t"] / self._duration)

    def x_to_seconds(self, x):
        left, span = self._band()
        if self._duration <= 0:
            return 0.0
        return min(self._duration, max(0.0, (x - left) / span * self._duration))

    def key_index_at(self, x, y=None):
        """Return the nearest key within the hit radius, or -1."""
        if y is not None and not (BAND_TOP - HIT_RADIUS <= y
                                  <= BAND_TOP + BAND_HEIGHT + HIT_RADIUS):
            return -1
        best, distance = -1, HIT_RADIUS
        for index in range(len(self._keys)):
            position = self.key_x(index)
            if position is None:
                continue
            gap = abs(x - position)
            if gap <= distance:
                best, distance = index, gap
        return best

    def _frame_at(self, x):
        left, span = self._band()
        seconds = self.x_to_seconds(x)
        if self._duration <= 0:
            return 0
        return max(0, round(seconds * self._fps))

    # -- interaction ----------------------------------------------------

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        position = event.position()
        index = self.key_index_at(position.x(), position.y())
        if index >= 0:
            self._selected = index
            self._drag = (index, position.x())
            self.keySelected.emit(self.prop, index)
            self.update()
            return
        self.seekRequested.emit(self._frame_at(position.x()))

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        position = event.position()
        if self.key_index_at(position.x(), position.y()) >= 0:
            return
        self.addRequested.emit(self.x_to_seconds(position.x()))

    def mouseMoveEvent(self, event):
        position = event.position()
        if self._drag is None:
            index = self.key_index_at(position.x(), position.y())
            if index >= 0:
                key = self._keys[index]
                QToolTip.showText(
                    event.globalPosition().toPoint(),
                    f"{key['t']:.2f} s · {key['v']} · {key['ease']}", self)
            return
        index, _ = self._drag
        if not 0 <= index < len(self._keys):
            return
        low = self._keys[index - 1]["t"] + MIN_GAP if index > 0 else 0.0
        high = (self._keys[index + 1]["t"] - MIN_GAP
                if index + 1 < len(self._keys) else self._duration)
        moment = min(high, max(low, self.x_to_seconds(position.x())))
        key = self._keys[index]
        if abs(moment - key["t"]) > 1e-9:
            key["t"] = moment
            self.keyMoved.emit(self.prop, index, moment)
            self.update()
        self._drag = (index, position.x())

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._drag is None:
            return
        self._drag = None
        self.dragFinished.emit()
        self.update()

    # -- painting -------------------------------------------------------

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#0d171d"))
        left, span = self._band()
        band = QRectF(left, BAND_TOP, span, BAND_HEIGHT)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#18262d"))
        painter.drawRoundedRect(band, 3, 3)
        painter.setFont(QFont("DejaVu Sans", 8))
        label = f"MOTION · {self.prop.upper()}" if self.prop else "MOTION"
        painter.setPen(QColor("#8aa0a8"))
        painter.drawText(12, BAND_TOP + 13, label)
        if not self._keys:
            hint = "no keys — add ◆ in the inspector or double-click here"
            painter.setPen(QColor("#5d747d"))
            painter.drawText(int(left) + 6, BAND_TOP + 13, hint)
            self._paint_playhead(painter, left, span)
            painter.end()
            return
        for index in range(len(self._keys)):
            x = self.key_x(index)
            if x is None:
                continue
            selected = index == self._selected
            colour = QColor("#ffcf76") if selected else QColor("#9fc6d0")
            painter.setPen(QPen(QColor("#0d171d"), 1))
            painter.setBrush(colour)
            centre = QPointF(x, BAND_TOP + BAND_HEIGHT / 2)
            diamond = QPolygonF([
                QPointF(centre.x(), centre.y() - DIAMOND),
                QPointF(centre.x() + DIAMOND, centre.y()),
                QPointF(centre.x(), centre.y() + DIAMOND),
                QPointF(centre.x() - DIAMOND, centre.y()),
            ])
            painter.drawPolygon(diamond)
            ease = self._keys[index].get("ease") or "linear"
            if span >= 260 and len(self._keys) <= 16:
                painter.setPen(QColor("#8aa0a8"))
                painter.drawText(QRectF(x - 30, BAND_TOP + BAND_HEIGHT + 2, 60, 12),
                                 Qt.AlignmentFlag.AlignHCenter, ease)
        self._paint_playhead(painter, left, span)
        painter.end()

    def _paint_playhead(self, painter, left, span):
        if self._fps <= 0:
            return
        seconds = self._frame / self._fps
        if self._duration > 0:
            fraction = min(1.0, max(0.0, seconds / self._duration))
        else:
            fraction = 0.0
        x = left + span * fraction
        painter.setPen(QPen(QColor("#ffcf76"), 1))
        painter.drawLine(QPointF(x, BAND_TOP - 3), QPointF(x, BAND_TOP + BAND_HEIGHT + 3))
