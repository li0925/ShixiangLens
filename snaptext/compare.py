"""Linked, aspect-preserving swipe comparison of two visible pin composites."""
from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QCursor, QPainter, QPen
from PyQt5.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton,
                             QWidget)

from .brand import icon


class PairWindow(QWidget):
    """Transient view. Source edits invalidate both snapshots, including redactions."""
    closing = pyqtSignal(object)

    def __init__(self, first_pin, second_pin):
        super().__init__(None, Qt.Window | Qt.WindowStaysOnTopHint)
        self.setWindowTitle('拾像 Lens · 双图对比')
        self.setWindowIcon(icon())
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.images = []
        for pin in (first_pin, second_pin):
            self.images.append(pin.document.render())
            pin.document.changed.connect(self.close)
            pin.closed.connect(self.close)
            pin.destroyed.connect(self.close)
        a, b = self.images
        self.mismatch = a.width() * b.height() != b.width() * a.height()
        self.labels = ['A', 'B']
        self.split = .5
        self.zoom = 1.
        self.offset = QPointF()
        self._drag = None
        self.header = QWidget(self)
        self.header.setObjectName('pairControls')
        self.header.setStyleSheet('''
            QWidget#pairControls {background:#f8fbfc; border-bottom:1px solid #ccdae4;}
            QLabel {font:14px "Microsoft YaHei UI"; color:#22445a; background:transparent;}
            QLabel#heading {font-weight:bold; font-size:16px;}
            QPushButton {font:14px "Microsoft YaHei UI"; border:none;
                border-radius:7px; padding:0 13px; min-height:34px;
                background:#e4f3f3; color:#00676e;}
            QPushButton:hover {background:#cce9e9;}
        ''')
        layout = QHBoxLayout(self.header)
        layout.setContentsMargins(16, 9, 16, 9)
        layout.setSpacing(9)
        heading = QLabel('双图卷帘')
        heading.setObjectName('heading')
        layout.addWidget(heading)
        layout.addStretch()
        self.level = QLabel('100%')
        layout.addWidget(self.level)
        for label, tip, action in [('交换', '交换左右图像  X', self.swap),
                                   ('复位', '复位缩放、平移和分界线  0', self.reset)]:
            button = QPushButton(label)
            button.setToolTip(tip)
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(action)
            layout.addWidget(button)
        self.note = QLabel(self)
        self.note.setStyleSheet('background:#11293c; color:#e5f6f6; padding: 3px 12px;'
                                'font:13px "Microsoft YaHei UI";')
        self.note.setAlignment(Qt.AlignCenter)
        self.note.setWordWrap(True)
        hint = '比例不同 · 等比居中，未配准' if self.mismatch else '仅作目视对照 · 未配准'
        self.note.setText(hint + '　｜　拖动分界线 · 滚轮缩放 · 放大后拖动平移')
        area = (QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()).availableGeometry()
        self.setMinimumSize(406, 230)
        self.resize(min(1120, int(area.width() * .8)), min(760, int(area.height() * .8)))
        self.move(area.center() - self.rect().center())

    def swap(self):
        self.images.reverse()
        self.labels.reverse()
        self.update()

    def reset(self):
        self.split = .5
        self.zoom = 1.
        self.offset = QPointF()
        self.level.setText('100%')
        self.update()

    def _viewport(self):
        return QRectF(0, self.header.height(), self.width(),
                      self.height() - self.header.height() - self.note.height())

    def _image_rect(self, image):
        area = self._viewport()
        fit = min(area.width() / image.width(), area.height() / image.height())
        rect = QRectF(0, 0, image.width() * fit * self.zoom, image.height() * fit * self.zoom)
        rect.moveCenter(area.center() + self.offset)
        return rect

    def _clamp(self):
        # Both centered, aspect-fitted images use the same offset in screen pixels.
        area = self._viewport()
        dx = area.width() * (self.zoom - 1) / 2
        dy = area.height() * (self.zoom - 1) / 2
        self.offset.setX(max(-dx, min(dx, self.offset.x())))
        self.offset.setY(max(-dy, min(dy, self.offset.y())))

    def _zoom_at(self, point, factor):
        new_zoom = max(1., min(16., self.zoom * factor))
        delta = QPointF(point) - self._viewport().center()
        self.offset = delta - (delta - self.offset) * (new_zoom / self.zoom)
        self.zoom = new_zoom
        self._clamp()
        self.level.setText(f'{self.zoom:.0%}')
        self.update()

    def resizeEvent(self, event):
        self.header.setGeometry(0, 0, self.width(), 52)
        h = 34 if self.width() > 580 else 52
        self.note.setGeometry(0, self.height() - h, self.width(), h)
        self._clamp()

    def wheelEvent(self, event):
        if self._viewport().contains(QPointF(event.pos())):
            self._zoom_at(event.pos(), 1.18 ** (event.angleDelta().y() / 120))
        event.accept()

    def _move_split(self, fraction):
        self.split = max(0., min(1., fraction))
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or not self._viewport().contains(QPointF(event.pos())):
            return
        self.setFocus()
        self._anchor = event.pos()
        self._start = QPointF(self.offset)
        if self.zoom > 1 and abs(event.x() - self.width() * self.split) > 18:
            self._drag = 'pan'
            self.setCursor(Qt.ClosedHandCursor)
        else:
            self._drag = 'swipe'
            self._move_split(event.x() / self.width())

    def mouseMoveEvent(self, event):
        if self._drag == 'pan':
            self.offset = self._start + QPointF(event.pos() - self._anchor)
            self._clamp()
            self.update()
        elif self._drag == 'swipe':
            self._move_split(event.x() / self.width())
        else:
            can_pan = self.zoom > 1 and abs(event.x() - self.width() * self.split) > 18
            self.setCursor(Qt.OpenHandCursor if can_pan else Qt.SplitHCursor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.mouseMoveEvent(event)
            self._drag = None
            self.mouseMoveEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self.close()
        elif key == Qt.Key_X:
            self.swap()
        elif key in (Qt.Key_0, Qt.Key_Home):
            self.reset()
        elif key in (Qt.Key_Left, Qt.Key_Right):
            self._move_split(self.split + (.01 if key == Qt.Key_Right else -.01))
        elif key in (Qt.Key_Minus, Qt.Key_Plus, Qt.Key_Equal):
            self._zoom_at(self._viewport().center(), 1 / 1.18 if key == Qt.Key_Minus else 1.18)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        area = self._viewport()
        x = self.width() * self.split
        y = area.center().y()
        painter = QPainter(self)
        painter.fillRect(area, QColor('#1b3547'))
        painter.setRenderHint(QPainter.SmoothPixmapTransform, self.zoom < 3)
        for image, clip in zip(self.images, (area.adjusted(0, 0, x - self.width(), 0),
                                             area.adjusted(x, 0, 0, 0))):
            painter.setClipRect(clip)
            painter.drawImage(self._image_rect(image), image)
        painter.setClipRect(area)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor('#153346'), 4))
        painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        painter.setPen(QPen(Qt.white, 2))
        painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        painter.setBrush(Qt.white)
        painter.drawEllipse(QPointF(x, y), 16, 16)
        painter.setPen(QPen(QColor('#006e76'), 2, Qt.SolidLine, Qt.RoundCap))
        for sign in [-1, 1]:
            for direction in [-1, 1]:
                painter.drawLine(QPointF(x + sign * 8, y),
                                 QPointF(x + sign * 4, y + direction * 4))
        for i, image in enumerate(self.images):
            text = f'{self.labels[i]}   {image.width()} × {image.height()}'
            width = painter.fontMetrics().horizontalAdvance(text) + 22
            rect = QRectF(13 if not i else self.width() - width - 13, area.top() + 12, width, 27)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(9, 34, 51, 230))
            painter.drawRoundedRect(rect, 6, 6)
            painter.setPen(Qt.white)
            painter.drawText(rect, Qt.AlignCenter, text)
        painter.end()

    def closeEvent(self, event):
        if self.images:
            self.closing.emit(self)
        self.images.clear()
        event.accept()

