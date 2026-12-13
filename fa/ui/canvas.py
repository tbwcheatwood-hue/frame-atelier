"""Canvas viewport, guides, timeline, layer graph and polygon mask pad."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygon, QPolygonF
from PySide6.QtWidgets import QWidget

from fa.contracts import LAYER_DEFAULTS


class Timeline(QWidget):
    """Frame timeline with a seek bar and the top three layer rows."""

    seek = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(102)
        self.count = 300
        self.frame = 0
        self.rows = []
        self.fps = 30
        self.setAccessibleName("Frame timeline")

    def _geometry(self):
        return 110, max(1, self.width() - 128)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._seek(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._seek(event)

    def _seek(self, event):
        left, span = self._geometry()
        self.seek.emit(max(0, min(self.count - 1, round((event.position().x() - left) / span * (self.count - 1)))))

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#111c22"))
        left, span = self._geometry()
        painter.setFont(QFont("DejaVu Sans", 9))
        for index in range(6):
            x = round(left + span * index / 5)
            painter.setPen(QColor("#3e5662"))
            painter.drawLine(x, 21, x, self.height() - 6)
            painter.setPen(QColor("#bfced1"))
            painter.drawText(min(x + 4, self.width() - 42), 15, f"{index / 5 * self.count / self.fps:0.1f}s")
        for index, (name, visible, kind) in enumerate(self.rows[:3]):
            color = ("#776347" if kind == "text" else "#38647a") if visible else "#26343b"
            y = 26 + index * 23
            painter.setPen(QColor("#dee6e7"))
            painter.drawText(12, y + 15, painter.fontMetrics().elidedText(
                name, Qt.TextElideMode.ElideRight, left - 20))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(left, y, span, 16, 3, 3)
        x = round(left + span * self.frame / max(1, self.count - 1))
        painter.setPen(QPen(QColor("#ffcf76"), 2))
        painter.drawLine(x, 19, x, self.height() - 3)
        painter.setBrush(QColor("#ffcf76"))
        painter.drawPolygon(QPolygon([QPoint(x - 5, 19), QPoint(x + 5, 19), QPoint(x, 25)]))
        painter.end()


class Graph(QWidget):
    """Small diagram of the current compositing order."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(149)
        self.nodes = []
        self.setToolTip("Current layer order, back to front.")
        self.setAccessibleName("Layer compositing order")

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#0d171d"))
        for x in range(10, self.width(), 13):
            for y in range(9, self.height(), 13):
                painter.setPen(QColor("#253840"))
                painter.drawPoint(x, y)
        nodes = self.nodes
        if not nodes:
            painter.end()
            return
        width = self.width()
        box_w = max(68, min(126, width // 2 - 8))
        nodes = nodes[-4:]
        for index, name in enumerate(nodes):
            y = 12 + index * 29
            painter.setPen(QPen(QColor("#4f8c96"), 1.2))
            painter.drawLine(10 + box_w, y + 10, width - 69, 61)
            painter.setBrush(QColor("#1b3039"))
            painter.setPen(QColor("#53727d"))
            painter.drawRoundedRect(10, y, box_w, 22, 5, 5)
            painter.setPen(QColor("#eeeee3"))
            painter.drawText(QRect(15, y, box_w - 9, 22), Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, box_w - 9))
        painter.setBrush(QColor("#684e2a"))
        painter.setPen(QColor("#eab967"))
        painter.drawRoundedRect(width - 70, 49, 62, 25, 5, 5)
        painter.setPen(QColor("#ffebc9"))
        painter.drawText(QRect(width - 70, 49, 62, 25), Qt.AlignmentFlag.AlignCenter, "Output")
        painter.end()


class MaskPad(QWidget):
    """Manual polygon selection drawn on an immutable local source."""

    def __init__(self, img):
        super().__init__()
        self.img = img
        self.points = []
        self.setMinimumSize(640, 370)
        self.setAccessibleName("Click polygon vertices")

    def bounds(self):
        size = self.img.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                     size.width(), size.height())

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position().toPoint()
        if self.bounds().contains(point):
            self.points.append(point)
            self.update()

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#090f14"))
        painter.drawPixmap(self.bounds(), self.img)
        painter.setPen(QPen(QColor("#ffcc63"), 2))
        if len(self.points) > 1:
            painter.drawPolyline(QPolygon(self.points))
        for point in self.points:
            painter.drawEllipse(point, 3, 3)
        painter.end()


class CanvasView(QWidget):
    """Pan/zoom viewport with guides, selection handles and snapping.

    The viewport never owns the project: it emits normalized edits and the
    studio applies them to the model and records one undo snapshot per drag.
    """

    layerDragStarted = Signal(str)
    layerDragged = Signal(str, float, float)
    layerScaled = Signal(str, float)
    layerRotated = Signal(str, float)
    layerSelected = Signal(str)
    editFinished = Signal()
    zoomChanged = Signal(float)
    filesDropped = Signal(list)

    HANDLE = 7

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        self._project = None
        self._active_id = None
        self._fit = True
        self._zoom = 1.0
        self._pan = QPointF(0, 0)
        self._space = False
        self._mode = None
        self._start = QPointF()
        self._start_value = 0.0
        self._start_x = 0.0
        self._start_y = 0.0
        self._start_angle = 0.0
        self._snap = True
        self.guides = {"thirds": False, "center": False, "safe": False}
        self.setMinimumSize(430, 260)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.setAccessibleName("Rendered shot preview")

    # -- public API -----------------------------------------------------

    def setPixmap(self, pixmap: QPixmap):
        self._pixmap = pixmap
        self.update()

    def pixmap(self):
        return self._pixmap

    def set_project(self, project, active_id=None):
        self._project = project
        self._active_id = active_id
        self.update()

    def set_active(self, layer_id):
        self._active_id = layer_id
        self.update()

    def set_guides(self, name: str, enabled: bool):
        if name in self.guides:
            self.guides[name] = bool(enabled)
            self.update()

    def fit(self):
        self._fit = True
        self._pan = QPointF(0, 0)
        self.update()
        self.zoomChanged.emit(self.zoom_percent())

    def set_zoom_percent(self, percent: float):
        self._fit = False
        self._zoom = max(0.02, float(percent) / 100.0)
        self._pan = QPointF(0, 0)
        self.update()
        self.zoomChanged.emit(self.zoom_percent())

    def zoom_percent(self) -> float:
        if self._pixmap is None:
            return 100.0
        rect = self._image_rect()
        return 100.0 * rect.width() / max(1, self._pixmap.width())

    def image_rect(self) -> QRectF:
        return self._image_rect()

    # -- geometry -------------------------------------------------------

    def _image_rect(self) -> QRectF:
        if self._pixmap is None or self._pixmap.isNull():
            return QRectF()
        width, height = self._pixmap.width(), self._pixmap.height()
        if self._fit:
            scale = min(max(1, self.width() - 18) / width, max(1, self.height() - 18) / height)
        else:
            scale = self._zoom
        out_w, out_h = width * scale, height * scale
        cx = self.width() / 2 + self._pan.x()
        cy = self.height() / 2 + self._pan.y()
        return QRectF(cx - out_w / 2, cy - out_h / 2, out_w, out_h)

    def _layer(self):
        if not self._project:
            return None
        return next((layer for layer in self._project.get("layers", ())
                     if layer.get("id") == self._active_id), None)

    def _layer_rect(self, layer) -> QRectF:
        if layer is None or self._pixmap is None:
            return QRectF()
        base = self._image_rect()
        cx = base.center().x() + float(layer.get("x", 0)) * base.width()
        cy = base.center().y() + float(layer.get("y", 0)) * base.height()
        scale = max(0.02, float(layer.get("scale", 1)))
        width = base.width() * scale
        height = base.height() * scale
        return QRectF(cx - width / 2, cy - height / 2, width, height)

    def _active_rect(self) -> QRectF:
        return self._layer_rect(self._layer())

    def _layer_at(self, point):
        if not self._project:
            return None
        for layer in reversed(self._project.get("layers", ())):
            if layer.get("kind") == "group" or not layer.get("visible", True):
                continue
            if self._layer_rect(layer).contains(point):
                return layer
        return None

    def _handle_points(self, rect: QRectF):
        return {
            "tl": rect.topLeft(), "tr": rect.topRight(),
            "bl": rect.bottomLeft(), "br": rect.bottomRight(),
            "rotate": QPointF(rect.center().x(), rect.top() - 22),
        }

    # -- painting -------------------------------------------------------

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#080e13"))
        rect = self._image_rect()
        if self._pixmap is not None and not rect.isEmpty():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(rect, self._pixmap, QRectF(self._pixmap.rect()))
        self._paint_guides(painter, rect)
        self._paint_selection(painter)
        painter.end()

    def _paint_guides(self, painter, rect):
        if rect.isEmpty():
            return
        if self.guides.get("thirds"):
            painter.setPen(QPen(QColor(255, 207, 118, 120), 1, Qt.PenStyle.DashLine))
            for fraction in (1 / 3, 2 / 3):
                painter.drawLine(QPointF(rect.left() + rect.width() * fraction, rect.top()),
                                 QPointF(rect.left() + rect.width() * fraction, rect.bottom()))
                painter.drawLine(QPointF(rect.left(), rect.top() + rect.height() * fraction),
                                 QPointF(rect.right(), rect.top() + rect.height() * fraction))
        if self.guides.get("center"):
            painter.setPen(QPen(QColor(120, 220, 230, 150), 1))
            painter.drawLine(QPointF(rect.center().x(), rect.top()),
                             QPointF(rect.center().x(), rect.bottom()))
            painter.drawLine(QPointF(rect.left(), rect.center().y()),
                             QPointF(rect.right(), rect.center().y()))
        if self.guides.get("safe"):
            inset = QRectF(rect.left() + rect.width() * .05, rect.top() + rect.height() * .05,
                           rect.width() * .9, rect.height() * .9)
            painter.setPen(QPen(QColor(255, 120, 120, 130), 1, Qt.PenStyle.DotLine))
            painter.drawRect(inset)

    def _paint_selection(self, painter):
        rect = self._active_rect()
        if rect.isEmpty():
            return
        painter.setPen(QPen(QColor("#ffcf76"), 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.setBrush(QColor("#10191e"))
        painter.setPen(QPen(QColor("#ffcf76"), 1.5))
        for point in self._handle_points(rect).values():
            painter.drawRect(QRectF(point.x() - self.HANDLE / 2, point.y() - self.HANDLE / 2,
                                    self.HANDLE, self.HANDLE))
        painter.drawLine(QPointF(rect.center().x(), rect.top()),
                         QPointF(rect.center().x(), rect.top() - 22))

    # -- interaction ----------------------------------------------------

    def _hit(self, point: QPointF):
        rect = self._active_rect()
        if rect.isEmpty():
            return None
        handles = self._handle_points(rect)
        for name in ("rotate", "tl", "tr", "bl", "br"):
            handle = handles[name]
            if abs(point.x() - handle.x()) <= 10 and abs(point.y() - handle.y()) <= 10:
                return name
        if rect.contains(point):
            return "move"
        return None

    def mousePressEvent(self, event):
        self.setFocus()
        point = event.position()
        if event.button() == Qt.MouseButton.MiddleButton or (
                event.button() == Qt.MouseButton.LeftButton and self._space):
            self._mode = "pan"
            self._start = point
            self._pan_start = QPointF(self._pan)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self._hit(point)
        if hit is None:
            selected = self._layer_at(point)
            if selected is not None and selected.get("id") != self._active_id:
                self._active_id = selected.get("id")
                self.layerSelected.emit(selected.get("id"))
                self.update()
            return
        layer = self._layer()
        if layer is None or layer.get("locked"):
            return
        self._mode = hit
        self._start = point
        self._start_x = float(layer.get("x", 0))
        self._start_y = float(layer.get("y", 0))
        self._start_value = max(0.02, float(layer.get("scale", 1)))
        self._start_rotation = float(layer.get("rotation", 0))
        center = self._active_rect().center()
        self._start_angle = math.degrees(math.atan2(point.y() - center.y(), point.x() - center.x()))
        self.layerDragStarted.emit(layer["id"])

    def mouseMoveEvent(self, event):
        point = event.position()
        if self._mode == "pan":
            self._pan = self._pan_start + (point - self._start)
            self.update()
            return
        layer = self._layer()
        if layer is None or self._mode is None:
            return
        if self._mode == "move":
            base = self._image_rect()
            dx = (point.x() - self._start.x()) / max(1.0, base.width())
            dy = (point.y() - self._start.y()) / max(1.0, base.height())
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                if abs(dx) > abs(dy):
                    dy = 0.0
                else:
                    dx = 0.0
            x, y = self._start_x + dx, self._start_y + dy
            if self._snap:
                x, y = self._snap_xy(x, y, base)
            self.layerDragged.emit(layer["id"], x, y)
        elif self._mode in ("tl", "tr", "bl", "br"):
            base = self._image_rect()
            center = self._active_rect().center()
            start_dist = max(1.0, math.hypot(self._start.x() - center.x(), self._start.y() - center.y()))
            dist = math.hypot(point.x() - center.x(), point.y() - center.y())
            scale = self._start_value * dist / start_dist
            self.layerScaled.emit(layer["id"], max(0.02, min(10.0, scale)))
        elif self._mode == "rotate":
            center = self._active_rect().center()
            angle = math.degrees(math.atan2(point.y() - center.y(), point.x() - center.x()))
            delta = angle - self._start_angle
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                delta = round(delta / 15) * 15
            self.layerRotated.emit(layer["id"], self._start_rotation + delta)

    def _snap_xy(self, x, y, base):
        threshold = 8.0 / max(1.0, base.width())
        layer = self._layer()
        scale = max(0.02, float(layer.get("scale", 1))) if layer is not None else 1.0
        edge = (1.0 - scale) / 2
        for target in (0.0, .5, -.5, .25, -.25, edge, -edge):
            if abs(x - target) < threshold:
                x = target
            if abs(y - target) < threshold:
                y = target
        return x, y

    def mouseReleaseEvent(self, event):
        if self._mode is not None:
            self._mode = None
            self.editFinished.emit()

    def wheelEvent(self, event):
        current = self.zoom_percent()
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        new = max(2.0, min(800.0, current * factor))
        cursor = event.position()
        before = self._image_rect()
        self._fit = False
        self._zoom = new / 100.0
        after = self._image_rect()
        anchor = QPointF((cursor.x() - before.left()) / max(1.0, before.width()),
                         (cursor.y() - before.top()) / max(1.0, before.height()))
        self._pan += QPointF(cursor.x() - (after.left() + anchor.x() * after.width()),
                             cursor.y() - (after.top() + anchor.y() * after.height()))
        self.update()
        self.zoomChanged.emit(self.zoom_percent())

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.filesDropped.emit(paths)
            event.acceptProposedAction()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self._space = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self._space = False
            self.unsetCursor()
            return
        super().keyReleaseEvent(event)

    def sizeHint(self):
        return QSize(854, 480)
