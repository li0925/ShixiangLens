"""A frozen screen, adjustable selection and the same editor used for pins."""
import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import replace

from PyQt5.QtCore import QEvent, QPoint, QPointF, QRect, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import (QColor, QCursor, QFont, QImage, QKeySequence, QPainter,
                         QPen, QRegion)
from PyQt5.QtWidgets import QApplication, QShortcut, QWidget

from .document import ImageDocument
from .editor import EditBar, EditCanvas


TEAL = QColor('#20e1dc')
INK = QColor('#10283a')
MIN_EDGE = 4
DIRECTIONS = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0),
              Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
CURSORS = {'l': Qt.SizeHorCursor, 'r': Qt.SizeHorCursor,
           't': Qt.SizeVerCursor, 'b': Qt.SizeVerCursor,
           'lt': Qt.SizeFDiagCursor, 'rb': Qt.SizeFDiagCursor,
           'rt': Qt.SizeBDiagCursor, 'lb': Qt.SizeBDiagCursor}


def scale_rect(rect, source, target):
    """Round the two boundaries, not the offset and width independently."""
    sx, sy = target.width() / source.width(), target.height() / source.height()
    x, y = round(rect.x() * sx), round(rect.y() * sy)
    return QRect(x, y, round((rect.x() + rect.width()) * sx) - x,
                 round((rect.y() + rect.height()) * sy) - y)


def reframed_document(image, previous, offset):
    """Keep ink anchored to the same screen pixels when a crop changes.

    Rebase the undo/redo stacks too. No history entry handed off to a pin
    should hold a previous crop's unselected screen pixels.
    """
    doc = ImageDocument(image)
    if previous is None:
        return doc
    delta = QPointF(offset)
    moved = {}

    def translate(marks):
        if delta.isNull():
            return list(marks)
        for mark in marks:
            key = id(mark)
            if key not in moved:
                moved[key] = replace(mark, points=[point + delta for point in mark.points])
        return [moved[id(mark)] for mark in marks]

    doc.marks = translate(previous.marks)
    doc.past = [(doc.base, translate(marks)) for _, marks in previous.past]
    doc.future = [(doc.base, translate(marks)) for _, marks in previous.future]
    return doc


def grip_at(region, pos):
    if not region.adjusted(-6, -6, 6, 6).contains(pos):
        return ''
    dx, dy = pos.x() - region.left(), pos.y() - region.top()
    mx, my = region.width()-1, region.height()-1
    inset_x = min(4, region.width() // 4)
    inset_y = min(4, region.height() // 4)
    side = 'l' if dx < inset_x else 'r' if dx > mx - inset_x else ''
    return side + ('t' if dy < inset_y else 'b' if dy > my - inset_y else '')


class _SelectionFrame(QWidget):
    """The masked rim receives resize drags, leaving the interior to the editor."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.hide()

    def set_region(self, region):
        self.setGeometry(region.adjusted(-6, -6, 6, 6))
        self.inner = region.translated(-self.pos())
        dx, dy = min(4, region.width() // 4), min(4, region.height() // 4)
        hole = self.inner.adjusted(dx, dy, -dx, -dy)
        self.setMask(QRegion(self.rect()).subtracted(QRegion(hole)))
        self.show()
        self.update()

    def mouseMoveEvent(self, event):
        self.setCursor(CURSORS.get(grip_at(self.inner, event.pos()), Qt.CrossCursor))
        event.ignore()

    def paintEvent(self, event):
        rect = self.inner
        p = QPainter(self)
        p.setPen(QPen(TEAL, 1))
        p.drawRect(rect.adjusted(-1, -1, 0, 0))
        p.setPen(QPen(QColor('#007980'), 1))
        p.setBrush(Qt.white)
        points = [rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()]
        if rect.width() > 24:
            points.extend((QPoint(rect.center().x(), rect.top()), QPoint(rect.center().x(), rect.bottom())))
        if rect.height() > 24:
            points.extend((QPoint(rect.left(), rect.center().y()), QPoint(rect.right(), rect.center().y())))
        for pt in points:
            p.drawRect(QRect(pt.x()-3, pt.y()-3, 6, 6))


class CaptureOverlay(QWidget):
    completed = pyqtSignal(object, object, str)
    cancelled = pyqtSignal()
    history = []

    def __init__(self, screen, auto_detect=True, magnifier=True, ocr=False, paste_key='F3'):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.screen_geometry = screen.geometry()
        # Only the initial capture touches the display. All edits, sampling and
        # OCR operate on this immutable physical-pixel image.
        self.pixels = screen.grabWindow(0).toImage()
        self.valid = not self.pixels.isNull()
        if not self.valid:
            self.pixels = QImage(self.screen_geometry.size(), QImage.Format_RGB32)
            self.pixels.fill(INK)
        self.pixels.setDevicePixelRatio(1)
        self.setGeometry(self.screen_geometry)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setCursor(Qt.CrossCursor)
        font = QFont('Microsoft YaHei UI')
        font.setPixelSize(13)
        self.setFont(font)
        self.pointer = QCursor.pos() - self.screen_geometry.topLeft()
        self.selection = QRect()  # screen-local logical coordinates
        self._cut = QRect()       # exact physical pixels in the snapshot
        self._sample = None
        self.has_selection = False
        self.dragging = False
        self._done = self._shutdown = False
        QShortcut(QKeySequence('Alt+F4'), self, activated=self.close)
        self.handle = ''
        self._preview = None
        self.detect = auto_detect and sys.platform == 'win32'
        self.magnifier = magnifier
        self.ocr = ocr
        self.paste_key = paste_key
        self._paste_sequence = QKeySequence(paste_key)
        self.canvas = self.toolbar = None
        self.frame = _SelectionFrame(self)
        self.history_index = len(self.history)
        self.windows = []
        self.control_regions = {}
        self._enumerate = QTimer(self)
        self._enumerate.setSingleShot(True)
        self._enumerate.timeout.connect(self._detect_windows)
        self._inspect = QTimer(self)
        self._inspect.setSingleShot(True)
        self._inspect.timeout.connect(self._inspect_window)
        self._hover_hwnd = None

    def showEvent(self, event):
        super().showEvent(event)
        if self.detect and not self.windows:
            # Let all monitors grab their snapshots and paint the first frame.
            self._enumerate.start(16)

    def _detect_windows(self):
        if self._done or not self.isVisible() or self.dragging or self.has_selection:
            return
        self.windows = self.window_rects()
        self._hover()

    def window_rects(self, parent=None):
        """Read visible top-level HWNDs now, one hovered window's controls later."""
        if not self.detect:
            return []
        user = ctypes.WinDLL('user32')
        enum_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [wintypes.HWND]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        rectangles = []
        # Qt on Windows scales each screen's size, not its desktop origin.
        origin = self.screen_geometry.topLeft()

        @enum_type
        def collect(hwnd, _):
            if not user.IsWindowVisible(hwnd):
                return True
            if parent is None:
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == os.getpid() or user.IsIconic(hwnd):
                    return True
            native = wintypes.RECT()
            if not user.GetWindowRect(hwnd, ctypes.byref(native)):
                return True
            rect = QRect(native.left, native.top, native.right-native.left, native.bottom-native.top)
            physical = rect.translated(-origin).intersected(self.pixels.rect())
            if not physical.isEmpty():
                local = scale_rect(physical, self.pixels, self)
                if min(local.width(), local.height()) > (12 if parent else 40):
                    rectangles.append((hwnd, local))
            return True

        if parent is None:
            user.EnumWindows(collect, 0)
        else:
            user.EnumChildWindows(wintypes.HWND(parent), collect, 0)
        return rectangles

    def _inspect_window(self):
        hwnd = self._hover_hwnd
        if hwnd and not self.dragging and not self.has_selection and not self._done:
            children = (rect for _, rect in self.window_rects(hwnd))
            self.control_regions[hwnd] = sorted(children, key=lambda r: r.width()*r.height())
            self._hover()

    def _hover(self):
        hwnd, region = next(((key, r) for key, r in self.windows if r.contains(self.pointer)),
                            (None, QRect()))
        if hwnd != self._hover_hwnd:
            self._inspect.stop()
            self._hover_hwnd = hwnd
            if hwnd and hwnd not in self.control_regions:
                self._inspect.start(45)
        for item in self.control_regions.get(hwnd, ()):
            if item.contains(self.pointer):
                region = item.intersected(region)
                break
        self._preview_selection(region)

    def _physical(self, region):
        return scale_rect(region, self, self.pixels).intersected(self.pixels.rect())

    def pixel(self):
        if self._sample is not None:
            return self.pixels, self._sample.x(), self._sample.y()
        x = round(self.pointer.x() * self.pixels.width() / self.width())
        y = round(self.pointer.y() * self.pixels.height() / self.height())
        return self.pixels, max(0, min(self.pixels.width()-1, x)), max(0, min(self.pixels.height()-1, y))

    def _loupe(self):
        if not self.magnifier or self.has_selection or not self.rect().contains(self.pointer):
            return QRect()
        x, y = self.pointer.x()+22, self.pointer.y()+22
        if x + 164 > self.width():
            x = self.pointer.x()-186
        if y + 150 > self.height():
            y = self.pointer.y()-172
        return QRect(max(0, x), max(0, y), 164, 150)

    def _paint_loupe(self, p, box):
        image, x, y = self.pixel()
        p.setPen(Qt.NoPen)
        p.setBrush(INK)
        p.drawRoundedRect(box, 6, 6)
        # Pad at the outer edges rather than stretching the clipped image.
        grid = QRect(box.x()+6, box.y()+6, 152, 112)
        sample = QRect(x-9, y-6, 19, 14)
        clipped = sample.intersected(image.rect())
        output = QRect(grid.x() + 8*(clipped.x()-sample.x()), grid.y() + 8*(clipped.y()-sample.y()),
                       clipped.width()*8, clipped.height()*8)
        p.drawImage(output, image, clipped)
        cell = QRect(grid.left()+72, grid.top()+48, 8, 8)
        p.setPen(QPen(INK, 3))
        p.setBrush(Qt.NoBrush)
        p.drawRect(cell)
        p.setPen(QPen(TEAL, 1))
        p.drawRect(cell)
        color = image.pixelColor(x, y)
        p.fillRect(box.x()+9, box.bottom()-21, 14, 14, color)
        p.setPen(Qt.white)
        p.drawText(box.x()+30, box.bottom()-9, color.name().upper() + '    C 复制')

    def _paint_label(self, p, text, x, y):
        width = min(self.width(), p.fontMetrics().horizontalAdvance(text) + 22)
        rect = QRect(max(0, min(self.width()-width, x)), y, width, 26)
        p.setPen(Qt.NoPen)
        p.setBrush(INK)
        p.drawRoundedRect(rect, 5, 5)
        p.setPen(Qt.white)
        p.drawText(rect, Qt.AlignCenter, text)

    def paintEvent(self, event):
        p = QPainter(self)
        region = self.selection
        p.drawImage(self.rect(), self.pixels)
        p.save()
        p.setClipRegion(QRegion(self.rect()).subtracted(QRegion(region)))
        p.fillRect(self.rect(), QColor(5, 18, 32, 115))
        p.restore()
        if not region.isEmpty():
            if self._preview is not None:
                p.save()
                p.setClipRect(region)
                p.drawImage(self.original, self._preview)
                p.restore()
            if not self.has_selection:
                p.setPen(QPen(TEAL, 1))
                p.drawRect(region.adjusted(0, 0, -1, -1))
            pixels = self._cut if self.has_selection and not self.dragging else self._physical(region)
            label_y = region.top()-35
            if self.toolbar and self.toolbar.isVisible() and self.toolbar.y() < region.top():
                label_y = self.toolbar.y()-32
            if label_y >= 0:
                self._paint_label(p, f'{pixels.width()} × {pixels.height()}', region.left(), label_y)
        if not self.has_selection and not self.dragging:
            msg = '拖动框选，松手识字' if self.ocr else '拖动框选或点击窗口'
            text = msg + '    ·    C 取色    ·    , / . 历史    ·    Esc 取消'
            width = p.fontMetrics().horizontalAdvance(text) + 22
            self._paint_label(p, text, (self.width()-width)//2, 16)
        box = self._loupe()
        if not box.isEmpty():
            self._paint_loupe(p, box)
        p.end()

    def _preview_selection(self, rect):
        if rect == self.selection:
            return
        old, self.selection = self.selection, QRect(rect)
        # Only pixels entering/leaving the highlighted rectangle change.
        dirty = QRegion(old).xored(QRegion(rect))
        for r in (old, rect):
            if not r.isEmpty():
                edge = QRegion(r.adjusted(-2, -2, 2, 2)).subtracted(QRegion(r.adjusted(2, 2, -2, -2)))
                dirty |= edge | QRegion(QRect(max(0, min(r.x(), self.width()-160)), r.y()-36, 160, 30))
        if self.has_selection:
            self.frame.set_region(rect)
        self.update(dirty)

    def _attach(self, doc):
        self.canvas = EditCanvas(doc, self)
        self.canvas.installEventFilter(self)
        self.canvas.moving.connect(self._moving)
        self.canvas.moved.connect(self._moved)
        self.canvas.pinRequested.connect(lambda: self.finish('pin'))
        self.canvas.copyRequested.connect(lambda: self.finish('copy'))
        self.canvas.cancelRequested.connect(self._cancel)
        self.canvas.reader.copied.connect(self._copied_text)
        self.toolbar = EditBar(self.canvas, self, capture=True)
        if getattr(self,'theme_data',None):
            self.toolbar.apply_theme(self.theme_data)
        self.toolbar.paste_key = self.paste_key
        self.frame.raise_()
        self.toolbar.raise_()

    def _present(self, region, pixels=None, preserve=True, recognize=False):
        if pixels is None:
            pixels = self._physical(region)
        previous = self.canvas.document if self.has_selection and preserve else None
        if self.canvas is not None:
            self.canvas.commit_text()
            self.canvas.reader.stop()
        if previous is None or self._cut != pixels:
            doc = reframed_document(self.pixels.copy(pixels), previous, self._cut.topLeft()-pixels.topLeft())
            if self.canvas is None:
                self._attach(doc)
            else:
                self.canvas.set_document(doc)
        self._cut = QRect(pixels)
        self._preview = None
        self.selection = QRect(region)
        self.has_selection = True
        self.canvas.setGeometry(region)
        self.canvas.clearMask()
        self.canvas.show()
        if not preserve:
            self.canvas.set_tool('move')
        self.frame.set_region(region)
        self.canvas.setFocus()
        self.toolbar.show_for(region)
        if recognize:
            self.canvas.start_ocr()
        self.update()

    def _begin_adjustment(self):
        self.canvas.commit_text()
        self.canvas.reader.stop()
        self.toolbar.hide()
        self.original = QRect(self.selection)
        if self.canvas.document.marks:
            self._preview = self.canvas.document.render()
        # Keep Qt's implicit mouse grab on the canvas during a drag, but draw
        # directly from the frozen screen until release. No per-move image copy.
        self.canvas.setMask(QRegion(-2, -2, 1, 1))

    def _moving(self, delta):
        if self._done or not self.has_selection:
            return
        if not self.dragging:
            self.dragging = True
            self.handle = 'move'
            self.anchor = self.mapFromGlobal(self.canvas.last_global - delta)
            self._begin_adjustment()
        self._preview_selection(self._translated(self.selection, delta, self.rect()))

    def _moved(self):
        if self.dragging and self.handle == 'move':
            self.dragging = False
            self._present(self.selection)

    @staticmethod
    def _translated(region, delta, bounds):
        r = region.translated(delta)
        r.moveLeft(max(0, min(r.left(), bounds.width()-r.width())))
        r.moveTop(max(0, min(r.top(), bounds.height()-r.height())))
        return r

    def _clear(self):
        if self.canvas:
            self.canvas.shutdown()
            self.canvas.hide()
            self.toolbar.hide()
            self.frame.hide()
        self.has_selection = self.dragging = False
        self.selection = self._cut = QRect()
        self._preview = None
        self.setFocus()
        if self.detect and not self.windows:
            self._enumerate.start(16)
        self.update()

    def _cancel(self):
        if not self._done:
            self._done = True
            self.cancelled.emit()

    def _abort_drag(self):
        self.dragging = False
        if self.has_selection:
            self.canvas.cancel_gesture()
            self.canvas.setCursor(Qt.OpenHandCursor if self.canvas.tool == 'move' else Qt.CrossCursor)
            self._present(self.original, self._cut)
        else:
            self._clear()

    def eventFilter(self, obj, event):
        if obj is self.canvas and event.type() == QEvent.KeyPress and self.dragging:
            if event.key() == Qt.Key_Escape:
                self._abort_drag()
            return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if self._done:
            return
        if event.button() == Qt.RightButton:
            if self.dragging:
                self._abort_drag()
            elif self.has_selection:
                if self.canvas.reader.active:
                    self.canvas.reader.stop()
                elif self.canvas.tool != 'move':
                    self.canvas.set_tool('move')
                else:
                    self._clear()
            else:
                self._cancel()
            return
        if event.button() != Qt.LeftButton:
            return
        self._sample = None
        self.anchor = event.pos()
        self.pointer = event.pos()
        self.original = QRect(self.selection)
        self.handle = ''
        if self.has_selection:
            self.handle = grip_at(self.selection, event.pos())
            if not self.handle and self.selection.contains(event.pos()):
                self.handle = 'move'
            self._begin_adjustment()
        else:
            self._hover()
        self.dragging = True
        self.update()

    def _adjust(self, pos):
        delta = pos - self.anchor
        r = QRect(self.original)
        if self.handle == 'move':
            r = self._translated(r, delta, self.rect())
        elif self.handle:
            if 'l' in self.handle:
                r.setLeft(max(0, min(r.right()-MIN_EDGE+1, r.left()+delta.x())))
            if 'r' in self.handle:
                r.setRight(min(self.width()-1, max(r.left()+MIN_EDGE-1, r.right()+delta.x())))
            if 't' in self.handle:
                r.setTop(max(0, min(r.bottom()-MIN_EDGE+1, r.top()+delta.y())))
            if 'b' in self.handle:
                r.setBottom(min(self.height()-1, max(r.top()+MIN_EDGE-1, r.bottom()+delta.y())))
        elif delta.manhattanLength() > 2:
            r = QRect(self.anchor, pos).normalized().intersected(self.rect())
        else:
            return
        self._preview_selection(r)

    def mouseMoveEvent(self, event):
        if self._done:
            return
        if self.has_selection and not self.dragging:
            return
        old = self._loupe()
        if event.pos() != self.pointer:
            self._sample = None
        self.pointer = event.pos()
        if self.dragging:
            self._adjust(event.pos())
        else:
            self._hover()
        self.update(QRegion(old) | QRegion(self._loupe()))

    def leaveEvent(self, event):
        if not self.has_selection and not self.dragging:
            old = self._loupe()
            self.pointer = QPoint(-1, -1)
            self._hover()
            self.update(old)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.dragging or self._done:
            return
        if self.has_selection and not self.handle and (event.pos()-self.anchor).manhattanLength() <= 2:
            # A stray click in the dimmed area isn't a new crop.
            self._abort_drag()
            return
        self._adjust(event.pos())
        self.dragging = False
        if min(self.selection.width(), self.selection.height()) >= MIN_EDGE:
            new = not self.handle
            self._present(self.selection, preserve=not new, recognize=new and self.ocr)
        elif self.has_selection:
            self._present(self.original, self._cut)
        else:
            self._clear()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self.has_selection:
            self.finish('copy')

    def _copied_text(self, _):
        self.finish('text')

    def finish(self, mode):
        if mode == 'cancel':
            self._cancel()
            return
        if self._done or self.dragging or not self.has_selection:
            return
        if mode == 'ocr':
            self.canvas.start_ocr()
            return
        self.canvas.commit_text()
        doc = self.canvas.document
        self._done = True
        self.history.append(QRect(self.selection))
        del self.history[:-20]
        payload = doc if mode == 'pin' else doc.render() if mode == 'copy' else None
        self.completed.emit(payload, self.screen_geometry.topLeft()+self.selection.topLeft(), mode)

    def _nudge(self, dx, dy, resize):
        if self.has_selection:
            target = QRect(self._cut)
            if resize:
                target.adjust(0, 0, dx, dy)
                target = target.intersected(self.pixels.rect())
            else:
                target = self._translated(target, QPoint(dx, dy), self.pixels.rect())
            region = scale_rect(target, self.pixels, self)
            if min(region.width(), region.height()) >= MIN_EDGE:
                self._present(region, target)
            return
        # Advance an actual image pixel even when a logical pixel spans two.
        old = self._loupe()
        image, x, y = self.pixel()
        sample = QPoint(min(image.width()-1, max(0, x+dx)), min(image.height()-1, max(0, y+dy)))
        logical = QPoint(round(sample.x()*self.width()/image.width()), round(sample.y()*self.height()/image.height()))
        self.pointer = QPoint(min(self.width()-1, logical.x()), min(self.height()-1, logical.y()))
        self._sample = sample
        QCursor.setPos(self.mapToGlobal(self.pointer))
        self._hover()
        self.update(QRegion(old) | QRegion(self._loupe()))

    def keyPressEvent(self, event):
        if self._done:
            return
        key, mods = event.key(), event.modifiers()
        if self.dragging:
            if key == Qt.Key_Escape:
                self._abort_drag()
            return
        if self.has_selection:
            if self._paste_sequence.matches(QKeySequence(int(mods) | key)) == QKeySequence.ExactMatch:
                self.finish('pin')
                return
            if self.canvas.handle_key(event) or self.canvas.reader.active:
                return
        if key == Qt.Key_Escape:
            self._cancel()
        elif key == Qt.Key_C and mods == Qt.NoModifier:
            if self.has_selection:
                self.pointer = self.mapFromGlobal(QCursor.pos())
            image, x, y = self.pixel()
            QApplication.clipboard().setText(image.pixelColor(x, y).name().upper())
            self._cancel()
        elif key in (Qt.Key_Comma, Qt.Key_Period) and self.history:
            self.history_index = (self.history_index + (-1 if key == Qt.Key_Comma else 1)) % len(self.history)
            region = self.history[self.history_index].intersected(self.rect())
            if min(region.width(), region.height()) >= MIN_EDGE:
                self._present(region, preserve=False, recognize=self.ocr)
        elif key in DIRECTIONS:
            self._nudge(*DIRECTIONS[key], bool(mods & Qt.ShiftModifier))
        else:
            event.ignore()

    def shutdown(self):
        if self._shutdown:
            return
        self._done = self._shutdown = True
        self._enumerate.stop()
        self._inspect.stop()
        if self.canvas:
            self.canvas.shutdown()
            self.toolbar.hide()

    def closeEvent(self, event):
        # A native Alt+F4 closes a single window first. End every monitor's
        # overlay and restore hidden pins through the controller exactly once.
        notify = not self._done
        self.shutdown()
        super().closeEvent(event)
        if notify:
            self.cancelled.emit()

