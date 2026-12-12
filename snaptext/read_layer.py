"""Select and verify OCR lines in place on either a capture or a desktop pin."""
from html import escape
from pathlib import Path

from PyQt5.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, Qt, QThread,
                          QTimer, pyqtSignal)
from PyQt5.QtGui import (QColor, QImage, QKeySequence, QPainter, QPen,
                         QPolygonF, QTransform)
from PyQt5.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout,
                             QLabel, QLineEdit, QMenu, QPushButton, QToolTip,
                             QWidget)

from .ocr import Recognition, recognize


class _ReadJob(QThread):
    """Keep a running inference alive even if the originating canvas is deleted."""

    def __init__(self, serial, image, region):
        app = QApplication.instance()
        super().__init__(app)
        app.aboutToQuit.connect(self.join)
        self.serial = serial
        self.image = QImage(image)  # immutable snapshot, implicit sharing
        self.region = region
        self.result = self.error = None

    def join(self):
        self.requestInterruption()
        self.wait()

    def run(self):
        try:
            offset = QPoint()
            source = self.image
            if self.region is not None:
                # Surround cropped text with blank context, never neighbouring pixels.
                area = self.region
                border = 48
                if (area.width() + 96) * (area.height() + 96) > 40_000_000:
                    border = 0
                source = QImage(area.width() + border * 2, area.height() + border * 2,
                                QImage.Format_RGB32)
                source.fill(Qt.white)
                painter = QPainter(source)
                painter.drawImage(QRect(QPoint(border, border), area.size()), self.image, area)
                painter.end()
                offset = area.topLeft() - QPoint(border, border)
            if self.isInterruptionRequested():
                return
            result = recognize(source)
            if not self.isInterruptionRequested():
                lines = [([[x + offset.x(), y + offset.y()] for x, y in box], text, score)
                         for box, text, score in result.lines]
                self.result = Recognition(result.text, lines, result.seconds, result.stages)
        except Exception as error:
            self.error = str(error)
        finally:
            self.image = None


class _ReadingOrder:
    """Conservative spatial grouping. TSV is offered only for a regular grid."""

    def __init__(self, polygons):
        bounds = [poly.boundingRect() for poly in polygons]
        self.rows = []
        self.columns = []
        self.table = False
        for i in sorted(range(len(bounds)), key=lambda k: bounds[k].center().y()):
            rect = bounds[i]
            if self.rows:
                first = bounds[self.rows[-1][0]]
                gap = rect.center().y() - first.center().y()
                if gap < .55 * min(first.height(), rect.height()):
                    self.rows[-1].append(i)
                    continue
            self.rows.append([i])
        for row in self.rows:
            row.sort(key=lambda k: bounds[k].left())

        right = None
        for i in sorted(range(len(bounds)), key=lambda k: bounds[k].left()):
            rect = bounds[i]
            if right is None or rect.left() > right + max(3, rect.height() * .3):
                self.columns.append([])
            self.columns[-1].append(i)
            right = max(rect.right(), right) if right is not None else rect.right()
        for col in self.columns:
            col.sort(key=lambda k: bounds[k].top())
        if len(self.columns) < 2 or any(len(col) < 2 for col in self.columns):
            self.columns = []
        elif all(len(row) == len(self.columns) for row in self.rows):
            self.table = all(list(col) == lines for col, lines in zip(zip(*self.rows), self.columns))

    def text(self, lines, selected, mode):
        if mode == 'table' and self.table:
            # Keep gaps in a partial selection so values don't shift into adjacent columns.
            rows = [row for row in self.rows if selected.intersection(row)]
            cols = [j for j, col in enumerate(self.columns) if selected.intersection(col)]
            def cell(i):
                value = lines[i][1].replace('\t', ' ') if i in selected else ''
                # Spreadsheet formula prefixes are data, never commands.
                if value.lstrip().startswith(('=', '+', '-', '@')):
                    try:
                        float(value)
                    except ValueError:
                        return "'" + value
                return value
            return '\n'.join('\t'.join(cell(row[j]) for j in cols) for row in rows)
        groups = self.columns if mode == 'columns' and self.columns else self.rows
        return '\n'.join(lines[i][1] for group in groups for i in group if i in selected)


class _ReadBar(QFrame):
    def paintEvent(self, event):
        # A translucent Windows tool window has no automatic background fill.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QColor('#c0d3dd'))
        painter.setBrush(Qt.white)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)
        painter.end()


class ReadLayer(QWidget):
    """Overlay on a canvas using its image_rect(), or its full rect, as image bounds."""

    copied = pyqtSignal(str)
    dismissed = pyqtSignal()
    recognized = pyqtSignal(object)
    failed = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.hide()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.IBeamCursor)
        self.active = self.busy = False
        self.worker = self._pending = None
        self._serial = 0
        self._source = QImage()
        self._region = None
        self._editing = None
        self.editor = QLineEdit(self)
        self.editor.setStyleSheet(
            'QLineEdit { background: white; color:#112c44; font: 15px "Microsoft YaHei UI";'
            'border: 2px solid #007877; border-radius: 5px; padding: 2px 5px; }')
        self.editor.setAccessibleName('校对当前行')
        self.editor.hide()
        self.editor.installEventFilter(self)
        self.editor.editingFinished.connect(self._commit)
        self._bar_init()
        self._reset_result()
        self._host = parent.window()
        for widget in {parent, self._host}:
            widget.installEventFilter(self)

    def _bar_init(self):
        self.bar = _ReadBar(self, Qt.Tool | Qt.FramelessWindowHint |
                            Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.bar.setObjectName('readBar')
        self.bar.setAttribute(Qt.WA_ShowWithoutActivating)
        self.bar.setAttribute(Qt.WA_TranslucentBackground)
        self.bar.setStyleSheet('''
            QFrame#readBar QLabel {background:transparent; color:#506778;
                font: 13px "Microsoft YaHei UI"; padding: 0 6px;}
            QFrame#readBar QPushButton {border:none; color:#14364b;
                background:transparent; font: 14px "Microsoft YaHei UI";
                padding: 0 10px; min-height:36px; border-radius:7px;}
            QFrame#readBar QPushButton:hover {background:#e0f4f2; color:#006d72;}
            QFrame#readBar QPushButton#copyText {color:white; background:#006e76;}
            QFrame#readBar QPushButton#copyText:hover {background:#005560;}
            QFrame#readBar QPushButton#copyText:disabled {background:#d9e5e9; color:#617989;}
        ''')
        layout = QHBoxLayout(self.bar)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(2)

        def button(text, tip, callback):
            btn = QPushButton(text, self.bar)
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.clicked.connect(callback)
            layout.addWidget(btn)
            return btn

        button('返回', '退出识字  Esc', self.stop)
        self.select_button = button('取消全选', '全选或取消选择  Ctrl+A', self._toggle_all)
        self.select_button.setFixedWidth(self.select_button.sizeHint().width())
        self.status = QLabel(self.bar)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.order_button = button('按行', '切换按行、按列或表格格式', self._cycle_order)
        self.copy_button = button('复制文字', '复制选中的文字  Ctrl+C', self.copy_text)
        self.copy_button.setObjectName('copyText')
        self.more_button = button('···', '重新识别、校对、保存 TXT', self._more)
        self._notice = QTimer(self)
        self._notice.setSingleShot(True)
        self._notice.timeout.connect(self._refresh)

    def _reset_result(self):
        self._notice.stop()
        self._cancel_edit()
        self.result = None
        self.lines = []
        self.boxes = []
        self._polygons = []
        self._order = _ReadingOrder([])
        self.mode = 'rows'
        self.selected = set()
        self._edited = set()
        self._hover = None
        self._origin = None
        self._drag = QRect()
        self._redraw = False
        self._error = ''
        self.setCursor(Qt.CrossCursor)

    def start(self, image, region=None):
        """Begin or replace a request. Only one pending request per layer survives."""
        if region is not None:
            region = region.normalized().intersected(image.rect())
            if region.width() < 4 or region.height() < 4:
                self._message('区域太小，请重新划选')
                return
        self._serial += 1
        self._reset_result()
        self._source = QImage(image)
        self._region = region
        self.active = self.busy = True
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.setFocus()
        self._refresh()
        self._pending = (self._serial, self._source, region)
        if self.worker:
            self.worker.requestInterruption()
        else:
            self._launch()

    def _launch(self):
        self.worker = _ReadJob(*self._pending)
        self._pending = None
        self.worker.finished.connect(self._complete)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.start()

    def _complete(self):
        job = self.worker
        self.worker = None
        if self._pending:
            self._launch()
            return
        self.busy = False
        if self.active and job.serial == self._serial:
            if job.result is None:
                self._error = job.error or '未能识别文字'
                self._refresh()
                self.failed.emit(self._error)
            else:
                self.result = job.result
                self.lines = self.result.lines
                self.boxes = [line[0] for line in self.lines]
                self._polygons = [QPolygonF([QPointF(x, y) for x, y in box])
                                  for box in self.boxes]
                self._order = _ReadingOrder(self._polygons)
                self.selected = set(range(len(self.lines)))
                self.setCursor(Qt.IBeamCursor if self.lines else Qt.CrossCursor)
                self._refresh()
                self.recognized.emit(self.result)
        if not self.busy:
            self.finished.emit()

    def stop(self):
        if not self.active:
            return
        self.active = False
        self._serial += 1
        self._pending = None
        if self.worker:
            self.worker.requestInterruption()
        self._reset_result()
        self._source = QImage()
        self._region = None
        self.bar.hide()
        self.hide()
        self.parentWidget().setFocus()
        self.dismissed.emit()

    def shutdown(self):
        self.stop()
        if self.worker:
            self.worker.join()

    def selected_text(self):
        return self._order.text(self.lines, self.selected, self.mode)

    def toPlainText(self):
        """Compatibility with the 4.x result editor and diagnostics."""
        return self.result.text if self.result else ''

    def copy_text(self):
        self._commit()
        text = self.selected_text()
        if not text.strip():
            self._message('请先选中文字')
            return
        QApplication.clipboard().setText(text)
        self._message('已复制 ' + str(len(self.selected)) + ' 行')
        self.copied.emit(text)

    def save_text(self):
        self._commit()
        text = self.selected_text()
        if not text.strip():
            self._message('请先选中文字')
            return
        serial = self._serial
        path, _ = QFileDialog.getSaveFileName(self, '保存选中文字', '识别结果.txt', '文本 (*.txt)')
        if path and serial == self._serial:
            try:
                Path(path).write_text(text, encoding='utf-8-sig')
                self._message('文字已保存')
            except OSError as exc:
                self._message('未能保存文字', str(exc))

    def _toggle_all(self):
        self.selected = (set() if len(self.selected) == len(self.lines)
                         else set(range(len(self.lines))))
        self._refresh()

    def _cycle_order(self):
        modes = ['rows', 'columns']
        if self._order.table:
            modes.append('table')
        self.mode = modes[(modes.index(self.mode) + 1) % len(modes)]
        self._refresh()

    def _more(self):
        self._show_menu(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))

    def _show_menu(self, point):
        menu = QMenu(self)
        menu.setStyleSheet('QMenu {background:white;color:#183047;border:1px solid #c0d3dd;'
                           'padding:4px;} QMenu::item {padding:7px 18px;}'
                           'QMenu::item:selected {background:#dbf2ef;color:#006e76;}'
                           'QMenu::item:disabled {color:#91a2af;}')
        index = self._hover if self._hover is not None else min(self.selected, default=None)
        edit = menu.addAction('校对这一行    双击')
        edit.setEnabled(index is not None)
        save = menu.addAction('保存选中文字为 TXT…')
        save.setEnabled(bool(self.selected))
        menu.addSeparator()
        whole = menu.addAction('识别整张图片')
        again = menu.addAction('重新划选区域    Ctrl + 拖动')
        back = menu.addAction('退出识字    Esc')
        serial = self._serial
        action = menu.exec_(point)
        menu.deleteLater()
        if not self.active or serial != self._serial:
            return
        if action == edit:
            self._edit(index)
        elif action == save:
            self.save_text()
        elif action == whole:
            self.start(self._source)
        elif action == again:
            self._redraw = True
            self.setCursor(Qt.CrossCursor)
            self._message('在图上重新划选')
        elif action == back:
            self.stop()

    def _message(self, text, tip=''):
        if self.active:
            self.status.setText(text)
            self.status.setToolTip(escape(tip))
            self._place_bar()
            self._notice.start(1800)

    def _refresh(self):
        if not self.active:
            return
        self._notice.stop()
        if self.busy:
            status = '正在本机识别…'
        elif self._error:
            status = '识别失败，请重试'
        elif not self.lines:
            status = '未找到文字，请重新划选'
        else:
            status = f'已选 {len(self.selected)} 行'
        self.status.setText(status)
        self.status.setToolTip(escape(self._error) if self._error else
                               '点选或拖选文字，双击校对，按 Ctrl 拖动重新识别')
        self.select_button.setText('取消全选' if len(self.selected) == len(self.lines) else '全选')
        self.select_button.setVisible(bool(self.lines))
        self.copy_button.setVisible(bool(self.lines))
        self.copy_button.setEnabled(bool(self.selected))
        self.order_button.setVisible(bool(self._order.columns))
        self.order_button.setText({'rows': '按行', 'columns': '按列', 'table': '表格'}[self.mode])
        self._place_bar()
        self.update()

    def _image_rect(self):
        canvas = self.parentWidget()
        return QRectF(canvas.image_rect()) if hasattr(canvas, 'image_rect') else QRectF(canvas.rect())

    def _transform(self):
        rect = self._image_rect()
        transform = QTransform()
        transform.translate(rect.x(), rect.y())
        transform.scale(rect.width() / max(1, self._source.width()),
                        rect.height() / max(1, self._source.height()))
        return transform

    def _place_bar(self):
        if not self.active or not self.isVisible():
            self.bar.hide()
            return
        area = self._image_rect().toAlignedRect()
        if self._region is not None:
            area = self._transform().mapRect(self._region)
        area.translate(self.mapToGlobal(QPoint()))
        screen = QApplication.screenAt(area.center()) or QApplication.primaryScreen()
        available = screen.availableGeometry().adjusted(6, 6, -6, -6)
        self.bar.adjustSize()
        w, h = self.bar.width(), self.bar.height()
        x = area.right() - w + 1
        y = area.bottom() + 11
        if y + h > available.bottom() and area.top() - h - 10 >= available.top():
            y = area.top() - h - 10
        self.bar.move(max(available.left(), min(x, available.right() - w + 1)),
                      max(available.top(), min(y, available.bottom() - h + 1)))
        if not self.bar.isVisible():
            self.bar.show()

    def eventFilter(self, obj, event):
        if self.active:
            if obj is self.editor:
                edit_keys = (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter)
                if event.type() == QEvent.ShortcutOverride and event.key() in edit_keys:
                    event.accept()
                    return True
                if event.type() == QEvent.KeyPress and event.key() in edit_keys:
                    if event.key() == Qt.Key_Escape:
                        self._cancel_edit()
                    else:
                        self._commit()
                    self.setFocus()
                    return True
            elif event.type() in (QEvent.Resize, QEvent.Move, QEvent.Show):
                self.setGeometry(self.parentWidget().rect())
                self._place_bar()
                self._position_editor()
            elif event.type() == QEvent.Hide:
                self.bar.hide()
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        self._place_bar()

    def hideEvent(self, event):
        self.bar.hide()

    def _position_editor(self):
        if self._editing is None:
            return
        cell = self._transform().map(self._polygons[self._editing]).boundingRect().toAlignedRect()
        w = min(self.width(), max(180, cell.width() + 24))
        h = min(self.height(), max(31, self.editor.sizeHint().height()))
        self.editor.setGeometry(max(0, min(cell.x() - 5, self.width() - w)),
                                max(0, min(cell.center().y() - h // 2, self.height() - h)), w, h)

    def _edit(self, index):
        if index is None:
            return
        self._editing = index
        self.editor.setText(self.lines[index][1])
        self._position_editor()
        self.editor.show()
        self.editor.setFocus()
        self.editor.selectAll()

    def _cancel_edit(self):
        self._editing = None
        self.editor.hide()
        self.editor.clear()

    def _commit(self):
        index = self._editing
        if index is None:
            return
        value = self.editor.text()
        self._cancel_edit()
        if value.strip() and value != self.lines[index][1]:
            box, _, score = self.lines[index]
            self.lines[index] = (box, value, score)
            self._edited.add(index)
            self.result.text = '\n'.join(line[1] for line in self.lines)
            self.selected.add(index)
            self._refresh()
        self.setFocus()

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and self.active:
            if (event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter)
                    or event.matches(QKeySequence.Copy) or event.matches(QKeySequence.SelectAll)
                    or event.matches(QKeySequence.Save)):
                event.accept()
                return True
        if event.type() == QEvent.ToolTip and self._hover is not None:
            _, value, score = self.lines[self._hover]
            note = '已校对' if self._hover in self._edited else ('建议核对' if score < .85 else '双击校对')
            QToolTip.showText(event.globalPos(), f'<b>{escape(value)}</b><br>{note}', self)
            return True
        return super().event(event)

    def handle_key(self, event):
        if not self.active or self._editing is not None:
            return False
        if event.key() == Qt.Key_Escape:
            if self._origin is not None or self._redraw:
                self._origin = None
                self._drag = QRect()
                self._redraw = False
                self.setCursor(Qt.IBeamCursor if self.lines else Qt.CrossCursor)
                self._refresh()
            else:
                self.stop()
        elif event.matches(QKeySequence.Copy) or event.key() in (Qt.Key_Enter, Qt.Key_Return):
            self.copy_text()
        elif event.matches(QKeySequence.Save):
            self.save_text()
        elif event.matches(QKeySequence.SelectAll):
            self.selected = set(range(len(self.lines)))
            self._refresh()
        else:
            return False
        return True

    def keyPressEvent(self, event):
        if not self.handle_key(event):
            super().keyPressEvent(event)

    def _hit(self, pos):
        point = self._transform().inverted()[0].map(QPointF(pos))
        return next((i for i, p in enumerate(self._polygons)
                     if p.containsPoint(point, Qt.OddEvenFill)), None)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setFocus()
            self._origin = event.pos()
            self._drag = QRect()
            self._redraw = self._redraw or not self.lines or bool(event.modifiers() & Qt.ControlModifier)

    def mouseMoveEvent(self, event):
        if self._origin is not None:
            self._drag = QRect(self._origin, event.pos()).normalized()
            self.update()
            return
        index = self._hit(event.pos())
        if self._hover != index:
            self._hover = index
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or self._origin is None:
            return
        rect = QRect(self._origin, event.pos()).normalized()
        redraw = self._redraw
        self._origin = None
        self._redraw = False
        self._drag = QRect()
        if rect.width() + rect.height() <= 6:
            index = self._hit(event.pos())
            if index is not None:
                if len(self.selected) == len(self.lines) and len(self.lines) > 1:
                    self.selected = {index}
                else:
                    self.selected.symmetric_difference_update({index})
        elif redraw:
            region = self._transform().inverted()[0].mapRect(QRectF(rect)).toAlignedRect()
            self.start(self._source, region)
            self.update()
            return
        else:
            area = self._transform().inverted()[0].mapRect(QRectF(rect))
            self.selected = {i for i, polygon in enumerate(self._polygons)
                             if area.intersects(polygon.boundingRect())}
        self.setCursor(Qt.IBeamCursor if self.lines else Qt.CrossCursor)
        self._refresh()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._origin = None
            self._edit(self._hit(event.pos()))

    def contextMenuEvent(self, event):
        self._hover = self._hit(event.pos())
        self._show_menu(event.globalPos())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        transform = self._transform()
        for index, polygon in enumerate(self._polygons):
            selected = index in self.selected
            color = QColor('#00747a' if selected else '#688293')
            if self.lines[index][2] < .85 and index not in self._edited:
                color = QColor('#b16c16')
            color.setAlpha(245 if index == self._hover else 170 if selected else 90)
            painter.setPen(QPen(color, 1.7 if index == self._hover else 1))
            painter.setBrush(QColor(5, 198, 190, 62 if selected else 4))
            painter.drawPolygon(transform.map(polygon))
        if self.busy and self._region is not None:
            painter.setPen(QPen(QColor('#006e76'), 1, Qt.DashLine))
            painter.setBrush(QColor(5, 198, 190, 25))
            painter.drawRect(transform.mapRect(self._region))
        if not self._drag.isEmpty():
            painter.setPen(QPen(QColor('#006e76'), 1, Qt.DashLine))
            painter.setBrush(QColor(5, 198, 190, 50))
            painter.drawRect(self._drag)

