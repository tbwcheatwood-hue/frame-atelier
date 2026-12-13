"""Canvas viewport, guides, timeline and polygon mask pad."""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QPainter, QPen, QPixmap, QPolygon,
                           QPolygonF)
from PySide6.QtWidgets import QWidget


class Timeline(QWidget):
    """Frame timeline with a seek bar and the top three layer rows."""

    seek = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(128)
        self.count = 300
        self.frame = 0
        self.rows = []
        self.fps = 30
        self.audio_peaks = []
        self.audio_seconds = 0.0
        self.audio_offset = 0.0
        self.audio_muted = False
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
        self._paint_audio(painter, left, span)
        x = round(left + span * self.frame / max(1, self.count - 1))
        painter.setPen(QPen(QColor("#ffcf76"), 2))
        painter.drawLine(x, 19, x, self.height() - 3)
        painter.setBrush(QColor("#ffcf76"))
        painter.drawPolygon(QPolygon([QPoint(x - 5, 19), QPoint(x + 5, 19), QPoint(x, 25)]))
        painter.end()


    def _paint_audio(self, painter, left, span):
        """Draw quiet waveform bars over the clip's span in the timeline."""
        if not self.audio_peaks:
            return
        project_seconds = max(0.001, self.count / max(1, self.fps))
        first = max(0.0, self.audio_offset)
        last = min(project_seconds, self.audio_offset + max(0.0, self.audio_seconds))
        if last <= first:
            return
        strip_top = self.height() - 25
        strip_bottom = self.height() - 6
        x0 = left + span * first / project_seconds
        x1 = left + span * last / project_seconds
        middle = (strip_top + strip_bottom) / 2
        painter.setPen(QColor("#2c3c43"))
        painter.drawLine(int(x0), int(middle), int(x1), int(middle))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#313f45" if self.audio_muted else "#50666f"))
        bucket_seconds = self.audio_seconds / len(self.audio_peaks)
        band = max(1.0, (x1 - x0) / len(self.audio_peaks) * .8)
        amplitude = (strip_bottom - strip_top) / 2
        for index, peak in enumerate(self.audio_peaks):
            moment = self.audio_offset + (index + .5) * bucket_seconds
            if moment < first or moment > last:
                continue
            x = left + span * moment / project_seconds
            height = max(1.0, min(1.0, float(peak)) * amplitude)
            painter.drawRect(QRectF(x, middle - height, band, height * 2))
        painter.setPen(QColor("#8aa0a8"))
        painter.drawText(12, strip_bottom, "AUDIO")


class MaskPad(QWidget):
    """Manual polygon selection drawn on an immutable local source.

    ``initial`` holds normalized points from a stored cutout. They are placed
    once the pad has a real size, because the pad scales the image to fit.
    """

    def __init__(self, img, initial=None):
        super().__init__()
        self.img = img
        self.points = []
        self._initial = list(initial or ())
        self.setMinimumSize(640, 370)
        self.setAccessibleName("Click polygon vertices")

    def bounds(self):
        size = self.img.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                     size.width(), size.height())

    def seed(self):
        """Place the stored points inside the image area, once."""
        if not self._initial or self.points:
            return
        rect = self.bounds()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        self.points = [QPoint(round(rect.x() + float(u) * rect.width()),
                              round(rect.y() + float(v) * rect.height()))
                       for u, v in self._initial]
        self._initial = []
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.seed()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.seed()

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
    nudgeRequested = Signal(float, float)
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
        self.setMinimumSize(320, 200)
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
        if self._pixmap is None or self._pixmap.isNull():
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

    @staticmethod
    def _rotate_point(point: QPointF, center: QPointF, degrees: float) -> QPointF:
        if not degrees:
            return QPointF(point)
        radians = math.radians(degrees)
        cos, sin = math.cos(radians), math.sin(radians)
        dx, dy = point.x() - center.x(), point.y() - center.y()
        return QPointF(center.x() + dx * cos - dy * sin,
                       center.y() + dx * sin + dy * cos)

    def _polygon_for(self, layer) -> QPolygonF:
        rect = self._layer_rect(layer)
        if rect.isEmpty():
            return QPolygonF()
        angle = float(layer.get("rotation", 0) or 0.0)
        center = rect.center()
        corners = (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
        return QPolygonF([self._rotate_point(corner, center, angle) for corner in corners])

    def _active_polygon(self) -> QPolygonF:
        layer = self._layer()
        return self._polygon_for(layer) if layer is not None else QPolygonF()

    def _layer_at(self, point):
        if not self._project:
            return None
        for layer in reversed(self._project.get("layers", ())):
            if layer.get("kind") == "group" or not layer.get("visible", True):
                continue
            polygon = self._polygon_for(layer)
            if not polygon.isEmpty() and polygon.containsPoint(
                    point, Qt.FillRule.WindingFill):
                return layer
        return None

    def _handle_points(self, rect: QRectF, rotation: float = 0.0):
        center = rect.center()
        points = {
            "tl": rect.topLeft(), "tr": rect.topRight(),
            "bl": rect.bottomLeft(), "br": rect.bottomRight(),
            "rotate": QPointF(rect.center().x(), rect.top() - 22),
        }
        return {name: self._rotate_point(point, center, rotation)
                for name, point in points.items()}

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
        layer = self._layer()
        rect = self._active_rect()
        polygon = self._active_polygon()
        if layer is None or rect.isEmpty() or polygon.isEmpty():
            return
        painter.setPen(QPen(QColor("#ffcf76"), 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(polygon)
        painter.setBrush(QColor("#10191e"))
        painter.setPen(QPen(QColor("#ffcf76"), 1.5))
        handles = self._handle_points(rect, float(layer.get("rotation", 0) or 0.0))
        for point in handles.values():
            painter.drawRect(QRectF(point.x() - self.HANDLE / 2, point.y() - self.HANDLE / 2,
                                    self.HANDLE, self.HANDLE))
        top = QPointF(rect.center().x(), rect.top())
        center = rect.center()
        angle = float(layer.get("rotation", 0) or 0.0)
        painter.drawLine(self._rotate_point(top, center, angle), handles["rotate"])

    # -- interaction ----------------------------------------------------

    def _hit(self, point: QPointF):
        layer = self._layer()
        rect = self._active_rect()
        polygon = self._active_polygon()
        if layer is None or rect.isEmpty() or polygon.isEmpty():
            return None
        handles = self._handle_points(rect, float(layer.get("rotation", 0) or 0.0))
        for name in ("rotate", "tl", "tr", "bl", "br"):
            handle = handles[name]
            if abs(point.x() - handle.x()) <= 10 and abs(point.y() - handle.y()) <= 10:
                return name
        if polygon.containsPoint(point, Qt.FillRule.WindingFill):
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
        mode = self._mode
        self._mode = None
        # Panning does not change the document, so it must not create an
        # undo step or trigger an extra render.
        if mode is not None and mode != "pan":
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
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        directions = {
            Qt.Key.Key_Left: (-1.0, 0.0), Qt.Key.Key_Right: (1.0, 0.0),
            Qt.Key.Key_Up: (0.0, -1.0), Qt.Key.Key_Down: (0.0, 1.0),
        }
        if event.key() in directions and self._layer() is not None:
            base = self._image_rect()
            if base.isEmpty():
                return
            step = 10.0 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
            dx, dy = directions[event.key()]
            self.nudgeRequested.emit(dx * step / max(1.0, base.width()),
                                     dy * step / max(1.0, base.height()))
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = False
            self.unsetCursor()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        # Space must not stay stuck when focus moves to a prompt or search box.
        self._space = False
        self.unsetCursor()
        super().focusOutEvent(event)

    def sizeHint(self):
        return QSize(854, 480)
