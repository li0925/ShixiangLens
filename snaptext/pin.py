"""Floating pins share the same editor and OCR layer as screenshot selections."""
from PyQt5.QtCore import Qt, QPoint, QRect, pyqtSignal, QTimer
from PyQt5.QtGui import QImage, QKeySequence, QCursor
from PyQt5.QtWidgets import (QApplication, QWidget, QMenu, QFileDialog,
                             QInputDialog, QToolTip, QLabel, QMessageBox)
from .document import ImageDocument, ensure_paintable
from .editor import EditCanvas, EditBar, TOOLS, MENU
from .ui import app_icon


class PinWindow(QWidget):
    closed = pyqtSignal(object)
    changed = pyqtSignal()

    def __init__(self, image, position=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window | Qt.WindowStaysOnTopHint)
        self.document = image if isinstance(image,ImageDocument) else ImageDocument(image)
        self.locked = self.close_pending = self.show_boxes = False
        self.compact = True
        self.group_name = '默认'
        self.picked_color = ''
        self.thumbnail_zoom = self.movie = self.comparisons = None
        self.setWindowTitle('拾像 Lens · 桌面贴图')
        self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)
        self.setStyleSheet('PinWindow {background:#6aa9b4;}'+MENU)
        self.status = QLabel(self)
        self.status.hide()
        self.canvas = EditCanvas(self.document,self)
        self.canvas.pin = self
        self.canvas.move(1,1)
        self.setFocusProxy(self.canvas)
        self.toolbar = EditBar(self.canvas,self,capture=False)
        self.canvas.moving.connect(lambda delta:self.move(self.pos()+delta))
        self.canvas.moved.connect(self.changed)
        self.canvas.copyRequested.connect(self.copy_image)
        self.canvas.cancelRequested.connect(lambda:self.set_compact(True))
        self.canvas.saveRequested.connect(self.save_image)
        self.canvas.zoomRequested.connect(self.wheel_zoom)
        self.canvas.hideRequested.connect(lambda mini:self.toggle_thumbnail() if mini else self.hide())
        self.result_panel = self.result_editor = self.canvas.reader
        self.canvas.reader.finished.connect(self._read_done)
        self.canvas.reader.failed.connect(self.status.setText)
        self.canvas.reader.recognized.connect(
            lambda r:self.status.setText(f'识别完成 · {len(r.lines)} 行 · {r.seconds:.2f} 秒'))
        self.document.changed.connect(self.document_changed)
        self.document.changed.connect(self.changed)
        screen=QApplication.screenAt(position) if position is not None else None
        area=(screen or QApplication.primaryScreen()).availableGeometry()
        img=self.document.base
        if position is not None:
            self.move(position)
        self.set_zoom(min(1.,(area.width()-24)/img.width(),(area.height()-24)/img.height()))
        if position is None:
            self.move(area.center()-self.rect().center())
        self.keep_on_screen()

    @property
    def worker(self):
        return self.canvas.reader.worker

    @property
    def busy(self):
        return self.canvas.reader.busy

    @property
    def last_recognition(self):
        return self.canvas.reader.result

    @property
    def boxes(self):
        return self.canvas.reader.boxes

    def _read_done(self):
        if self.close_pending:
            QTimer.singleShot(0,self.close)

    def start_ocr(self,region=None):
        self.canvas.start_ocr(region)

    def copy_text(self):
        self.canvas.reader.copy_text()

    def save_text(self):
        self.canvas.reader.save_text()

    def hide_results(self):
        self.canvas.reader.stop()

    def _place(self):
        if self.isVisible() and not self.compact and not self.canvas.reader.active:
            self.toolbar.show_for(self.geometry())
        else:
            self.toolbar.hide()

    def moveEvent(self,event):
        self._place()

    def showEvent(self,event):
        self._place()
        self.changed.emit()

    def hideEvent(self,event):
        self.toolbar.hide()
        self.changed.emit()

    def set_compact(self,compact):
        self.compact=compact
        if compact and self.canvas.tool!='move':
            self.canvas.set_tool('move')
        self._place()

    def set_zoom(self,zoom):
        area=(QApplication.screenAt(self.pos()) or QApplication.primaryScreen()).availableGeometry()
        img=self.document.base
        hi=min(8.,(area.width()-4)/img.width(),(area.height()-4)/img.height())
        self.canvas.zoom=min(hi,max(min(1.,32/max(img.width(),img.height())),float(zoom)))
        self.canvas.setFixedSize(max(1,round(img.width()*self.canvas.zoom)), max(1,round(img.height()*self.canvas.zoom)))
        self.setFixedSize(self.canvas.width()+2,self.canvas.height()+2)
        self.keep_on_screen()
        self._place()
        self.changed.emit()

    def zoom_at(self,local,zoom):
        anchor=self.canvas.mapToGlobal(local)
        point=self.canvas.widget_to_image(local)
        self.set_zoom(zoom)
        projected=self.canvas.image_to_widget(point).toPoint()
        self.move(anchor-projected-self.canvas.pos())
        self.keep_on_screen()

    def wheel_zoom(self,point,delta,opacity):
        if opacity:
            self.set_alpha(self.windowOpacity()+(.05 if delta>0 else -.05))
        elif self.movie and self.movie.state()==self.movie.Running:
            self.movie.setSpeed(max(10,min(1000,self.movie.speed()+(10 if delta>0 else -10))))
        else:
            self.zoom_at(point,self.canvas.zoom*(1.12 if delta>0 else 1/1.12))

    def set_alpha(self,alpha):
        self.setWindowOpacity(max(.15,min(1,alpha)))
        self.changed.emit()

    def keep_on_screen(self):
        screen = QApplication.screenAt(self.pos()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.move(max(area.left(), min(self.x(), area.right() - self.width() + 1)),
                  max(area.top(), min(self.y(), area.bottom() - self.height() + 1)))


    def document_changed(self):
        self.set_zoom(self.canvas.zoom)
        self.status.setText('图片已更新')

    def load_movie(self,path):
        self.release_movie()
        from PyQt5.QtGui import QMovie
        self.movie=QMovie(path,parent=self)
        if not self.movie.isValid():
            self.movie=None
            return
        def frame():
            old_size=self.document.base.size()
            if self.movie.currentImage().isNull(): return
            self.document.base=ensure_paintable(self.movie.currentImage())
            self.document.marks=[]
            self.document._cache=None
            if old_size!=self.document.base.size(): self.set_zoom(self.canvas.zoom)
            self.canvas.update()
        self.movie.frameChanged.connect(frame)
        self.movie.start()

    def release_movie(self):
        if self.movie:
            self.movie.stop()
            self.movie.frameChanged.disconnect()
            self.movie.setFileName('')
            self.movie.deleteLater()
            self.movie=None

    def toggle_thumbnail(self):
        if self.thumbnail_zoom is None:
            self.thumbnail_zoom = self.canvas.zoom
            self.set_zoom(min(160/self.document.base.width(),100/self.document.base.height()))
        else:
            value,self.thumbnail_zoom = self.thumbnail_zoom,None
            self.set_zoom(value)


    def handle_key(self,event):
        key,mods=event.key(),event.modifiers()
        if self.canvas.handle_key(event):
            return True
        if mods & Qt.ControlModifier and key==Qt.Key_W:
            self.close()
        elif self.canvas.reader.active:
            return False
        elif key==Qt.Key_Escape:
            if self.compact: self.hide()
            else: self.set_compact(True)
        elif key==Qt.Key_Space:
            self.set_compact(not self.compact)
        elif key==Qt.Key_V and mods & Qt.ControlModifier:
            self.paste_image()
        elif key in (Qt.Key_Plus,Qt.Key_Equal,Qt.Key_Minus):
            self.wheel_zoom(self.canvas.rect().center(),-1 if key==Qt.Key_Minus else 1,bool(mods & Qt.ControlModifier))
        elif key in (Qt.Key_1,Qt.Key_2,Qt.Key_3,Qt.Key_4) and not self.busy and not self.locked:
            if self.movie and key in (Qt.Key_1,Qt.Key_2):
                self.movie.stop()
                count=max(1,self.movie.frameCount())
                self.movie.jumpToFrame((self.movie.currentFrameNumber()+(1 if key==Qt.Key_2 else -1))%count)
            elif key in (Qt.Key_1,Qt.Key_2): self.document.rotate(90 if key==Qt.Key_1 else -90)
            else: self.document.mirror(key==Qt.Key_3)
        elif key==Qt.Key_C and self.picked_color:
            QApplication.clipboard().setText(self.picked_color)
        else: return False
        return True

    def keyPressEvent(self,event):
        if not self.handle_key(event): super().keyPressEvent(event)


    def set_click_through(self, enabled):
        if enabled: self.set_compact(True)
        self.setWindowFlag(Qt.WindowTransparentForInput,enabled)
        self.show()

    def move_group(self):
        name,ok = QInputDialog.getText(self,'贴图分组','分组名称：',text=self.group_name)
        if ok and name.strip():
            self.group_name=name.strip()
            self.changed.emit()


    def undo(self):
        if not self.locked: self.document.undo()

    def redo(self):
        if not self.locked: self.document.redo()

    def copy_image(self):
        self.canvas.commit_text()
        QApplication.clipboard().setImage(self.document.render())
        QToolTip.showText(QCursor.pos(),'已复制图片',self,self.rect(),1000)

    def save_image(self):
        self.canvas.commit_text()
        path,_=QFileDialog.getSaveFileName(self,'保存标注图片','截图.png','PNG 图片 (*.png);;JPEG 图片 (*.jpg)')
        if path and not self.document.render().save(path):
            QMessageBox.warning(self,'保存失败','请检查路径和权限。')

    def paste_image(self):
        if self.busy or self.locked:
            return
        image = QApplication.clipboard().image()
        if not image.isNull():
            self.release_movie()
            self.document.replace(image)

    def set_topmost(self, checked):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, checked)
        self.show()

    def toggle_toolbar(self, checked):
        self.set_compact(not checked)


    def create_menu(self):
        menu = QMenu(self)
        menu.addAction('复制图像', self.copy_image, QKeySequence('Ctrl+C'))
        menu.addAction('图像另存为…', self.save_image, QKeySequence('Ctrl+S'))
        menu.addSeparator()
        menu.addAction('识别整张图片', lambda: self.start_ocr())
        menu.addAction('划选区域识别', lambda: self.canvas.set_tool('ocr'))
        menu.addAction('Ctrl + 拖动   ·   局部识字').setEnabled(False)
        if self.comparisons:
            self.comparisons(menu,self)
        menu.addSeparator()
        tools = menu.addMenu('标注工具')
        for key, label, tip in TOOLS:
            action = tools.addAction(label, lambda checked=False, tool=key: self.canvas.set_tool(tool))
            action.setEnabled(not self.locked or key == 'ocr')
        tools.addSeparator()
        tools.addAction('颜色…', self.toolbar.choose_color)
        widths = tools.addMenu('线条粗细 / 字号')
        for width in (2, 3, 5, 8, 12):
            action = widths.addAction(f'{width} px  ·  文字 {max(16, width * 6)} px')
            action.setCheckable(True)
            action.setChecked(width == self.canvas.stroke)
            action.triggered.connect(lambda checked=False, value=width: setattr(self.canvas, 'stroke', value))
        undo = menu.addAction('撤销', self.undo, QKeySequence('Ctrl+Z'))
        undo.setEnabled(bool(self.document.past) and not self.busy and not self.locked)
        redo = menu.addAction('重做', self.redo, QKeySequence('Ctrl+Y'))
        redo.setEnabled(bool(self.document.future) and not self.busy and not self.locked)
        menu.addSeparator()
        toolbar = menu.addAction('显示工具栏')
        toolbar.setCheckable(True)
        toolbar.setChecked(self.toolbar.isVisible())
        toolbar.triggered.connect(self.toggle_toolbar)
        topmost = menu.addAction('窗口置顶')
        topmost.setCheckable(True)
        topmost.setChecked(bool(self.windowFlags() & Qt.WindowStaysOnTopHint))
        topmost.triggered.connect(self.set_topmost)
        lock = menu.addAction('锁定位置和标注')
        lock.setCheckable(True)
        lock.setChecked(self.locked)
        lock.triggered.connect(self.lock)
        scale = menu.addMenu('缩放（也可滚轮）')
        for value in (.25, .5, .75, 1.0, 1.5, 2.0):
            scale.addAction(f'{value:.0%}', lambda checked=False, zoom=value: self.set_zoom(zoom))
        image = menu.addMenu('图像处理')
        rotate = image.addAction('顺时针旋转 90°', lambda:self.document.rotate())
        rotate.setEnabled(not self.busy and not self.locked)
        image.addAction('划选裁剪', lambda: self.canvas.set_tool('crop')).setEnabled(not self.busy and not self.locked)
        image.addAction('清除当前标注', self.document.reset).setEnabled(not self.busy and not self.locked)
        opacity = menu.addMenu('透明度')
        for value in (1.0, .85, .65, .4):
            opacity.addAction(f'{value:.0%}', lambda checked=False, alpha=value: self.set_alpha(alpha))
        menu.addSeparator()
        menu.addAction('移动到分组…',self.move_group)
        through = menu.addAction('鼠标穿透（托盘可取消）')
        through.setCheckable(True)
        through.setChecked(bool(self.windowFlags() & Qt.WindowTransparentForInput))
        through.triggered.connect(self.set_click_through)
        menu.addAction('缩略图 / 恢复',self.toggle_thumbnail)
        menu.addAction('隐藏（可从托盘找回）', self.hide)
        menu.addAction('关闭贴图', self.close, QKeySequence('Ctrl+W'))
        return menu

    def toggle_boxes(self, checked):
        self.show_boxes = checked
        self.canvas.update()

    def contextMenuEvent(self, event):
        menu = self.create_menu()
        menu.exec_(event.globalPos())
        menu.deleteLater()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.busy and not self.locked:
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.busy or self.locked:
            return
        urls = event.mimeData().urls()
        if urls and urls[0].isLocalFile():
            image = QImage(urls[0].toLocalFile())
            if not image.isNull():
                self.release_movie()
                self.document.replace(image)
                if urls[0].toLocalFile().lower().endswith('.gif'): self.load_movie(urls[0].toLocalFile())


    def lock(self,checked):
        self.canvas.set_tool('move')
        self.locked=checked
        self.toolbar.refresh()

    def closeEvent(self,event):
        self.canvas.shutdown()
        if self.busy:
            self.close_pending=True
            self.hide()
            event.ignore()
            return
        self.toolbar.hide()
        self.release_movie()
        event.accept()
        self.closed.emit(self)
