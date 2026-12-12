"""Editable image and non-destructive annotation history in physical pixels."""
from dataclasses import dataclass
import math

from PyQt5.QtCore import QObject, pyqtSignal, QPointF, QRectF, Qt
from PyQt5.QtGui import (QImage, QPainter, QPen, QColor, QPolygonF, QFont, QTransform,
                         QFontMetricsF, QPainterPath, QPainterPathStroker)


@dataclass
class Mark:
    tool: str
    points: list
    color: str = '#ed4141'
    width: int = 3
    text: str = ''


def ensure_paintable(image):
    """Make palette and monochrome inputs usable as color annotation surfaces."""
    if image.format() in (QImage.Format_Indexed8, QImage.Format_Mono, QImage.Format_MonoLSB,
                          QImage.Format_Grayscale8, QImage.Format_Alpha8):
        # Qt silently rejects painting on Indexed8, including opaque masks.
        target = QImage.Format_ARGB32 if image.hasAlphaChannel() else QImage.Format_RGB32
        result = image.convertToFormat(target)
    elif image.format() == QImage.Format_Grayscale16:
        result = image.convertToFormat(QImage.Format_RGBA64)
    else:
        result = QImage(image)
    if result.devicePixelRatio() != 1:
        result.setDevicePixelRatio(1)
    return result


def _arrow_head(a, b, width):
    angle = math.atan2(b.y() - a.y(), b.x() - a.x())
    length = max(14, width * 4)
    return QPolygonF([b] + [QPointF(b.x() - length * math.cos(direction),
                                   b.y() - length * math.sin(direction))
                           for direction in (angle - .45, angle + .45)])


def _text_layout(mark, size):
    origin = mark.points[0]
    font = QFont('Microsoft YaHei')
    font.setPixelSize(max(16, mark.width * 6))
    return font, QRectF(origin.x(), origin.y(), max(1, size.width() - origin.x()),
                        max(1, size.height() - origin.y()))


def _hits_mark(mark, area, size):
    """Hit-test the rendered stroke, not just its first and last control points."""
    if not mark.points:
        return False
    a, b = mark.points[0], mark.points[-1]
    bounds = QRectF(a, b).normalized()
    if mark.tool == 'text':
        font, limits = _text_layout(mark, size)
        text_rect = QFontMetricsF(font).boundingRect(limits, Qt.TextWrapAnywhere, mark.text)
        return area.intersects(text_rect.intersected(limits))
    if mark.tool in ('mask', 'mosaic', 'blur', 'highlight'):
        return area.intersects(QRectF(bounds.toAlignedRect()))
    path = QPainterPath()
    if mark.tool == 'pen':
        path.addPolygon(QPolygonF(mark.points))
    elif mark.tool == 'ellipse':
        path.addEllipse(bounds)
    elif mark.tool == 'rect':
        path.addRect(bounds)
    else:
        path.moveTo(a)
        path.lineTo(b)
        if mark.tool == 'arrow' and a != b:
            head = _arrow_head(a, b, mark.width)
            if head.intersects(QPolygonF(area)):
                return True
            path.addPolygon(head)
            path.closeSubpath()
    if path.isEmpty():
        pad = mark.width / 2
        return area.adjusted(-pad, -pad, pad, pad).contains(a)
    stroke = QPainterPathStroker()
    stroke.setWidth(mark.width)
    stroke.setCapStyle(Qt.RoundCap)
    stroke.setJoinStyle(Qt.RoundJoin)
    return stroke.createStroke(path).intersects(area)


def draw_mark(image, mark):
    if not mark.points:
        return
    a, b = mark.points[0], mark.points[-1]
    rect = QRectF(a, b).normalized()
    if mark.tool in ('mosaic', 'blur'):
        region = rect.toAlignedRect().intersected(image.rect())
        if region.isEmpty():
            return
        # Apply mosaic in image space so zoom never changes the export.
        patch = image.copy(region).scaled(max(1, region.width() // 14),
            max(1, region.height() // 14), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        patch = patch.scaled(region.size(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
        if mark.tool == 'blur':
            import numpy as np
            import cv2
            source = image.copy(region).convertToFormat(QImage.Format_RGBA8888)
            ptr = source.bits()
            ptr.setsize(source.byteCount())
            pixels = np.frombuffer(ptr,np.uint8).reshape(source.height(),source.width(),4)
            blurred = cv2.GaussianBlur(pixels,(0,0),max(2,mark.width))
            patch = QImage(blurred.data,source.width(),source.height(),source.width()*4,QImage.Format_RGBA8888).copy()
        painter = QPainter(image)
        painter.drawImage(region.topLeft(), patch)
        painter.end()
        return
    painter = QPainter(image)
    paint_vector(painter, mark, image.size())
    painter.end()


def paint_vector(painter, mark, size):
    """Render the vector directly to a live canvas or an exported image."""
    a, b = mark.points[0], mark.points[-1]
    rect = QRectF(a, b).normalized()
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor(mark.color), mark.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if mark.tool == 'rect':
        painter.drawRect(rect)
    elif mark.tool == 'ellipse':
        painter.drawEllipse(rect)
    elif mark.tool in ('line', 'arrow'):
        painter.drawLine(a, b)
        if mark.tool == 'arrow' and a != b:
            painter.setBrush(QColor(mark.color))
            painter.drawPolygon(_arrow_head(a, b, mark.width))
    elif mark.tool == 'pen':
        if len(mark.points) == 1:
            painter.drawPoint(a)
        else:
            painter.drawPolyline(QPolygonF(mark.points))
    elif mark.tool == 'highlight':
        color = QColor(mark.color)
        color.setAlpha(85)
        painter.fillRect(rect,color)
    elif mark.tool == 'mask':
        # Fully replace every covered pixel, including subpixel drag boundaries.
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.setOpacity(1.)
        painter.fillRect(rect.toAlignedRect(), QColor('#102432'))
    elif mark.tool == 'eraser':
        painter.fillRect(rect, Qt.white)
    elif mark.tool == 'text':
        font, limits = _text_layout(mark, size)
        painter.setFont(font)
        painter.drawText(limits, Qt.TextWrapAnywhere, mark.text)
    painter.restore()


class ImageDocument(QObject):
    changed = pyqtSignal()

    def __init__(self, image):
        super().__init__()
        self.base = ensure_paintable(image)
        if self.base.isNull():
            raise ValueError('图片无效')
        self.marks = []
        self.past = []
        self.future = []
        self._cache = None

    def _checkpoint(self):
        self.past.append((self.base, list(self.marks)))
        self.past = self.past[-30:]
        self.future.clear()

    def _changed(self):
        self._cache = None
        self.changed.emit()

    def render(self):
        if self._cache is None:
            self._cache = QImage(self.base)
            for mark in self.marks:
                draw_mark(self._cache, mark)
        return QImage(self._cache)

    def add(self, mark):
        if not mark.points:
            return
        if mark.tool == 'eraser':
            region = QRectF(mark.points[0], mark.points[-1]).normalized()
            keep = [m for m in self.marks if not _hits_mark(m, region, self.base.size())]
            if len(keep) == len(self.marks):
                return
            self._checkpoint()
            self.marks = keep
            self._changed()
            return
        self._checkpoint()
        self.marks.append(mark)
        if self._cache is not None:
            draw_mark(self._cache, mark)
        self.changed.emit()

    def undo(self):
        if self.past:
            self.future.append((self.base, list(self.marks)))
            self.base, self.marks = self.past.pop()
            self._changed()

    def redo(self):
        if self.future:
            self.past.append((self.base, list(self.marks)))
            self.base, self.marks = self.future.pop()
            self._changed()

    def replace(self, image):
        image = ensure_paintable(image)
        if image.isNull():
            return
        self._checkpoint()
        self.base = image
        self.marks = []
        self._changed()

    def crop(self, region):
        region = region.intersected(self.base.rect())
        if region.width() >= 2 and region.height() >= 2:
            self.replace(self.render().copy(region))

    def rotate(self, degrees=90):
        self.replace(self.render().transformed(QTransform().rotate(degrees)))

    def mirror(self, horizontal=True):
        self.replace(self.render().mirrored(horizontal, not horizontal))

    def reset(self):
        if self.marks:
            self._checkpoint()
            self.marks = []
            self._changed()
