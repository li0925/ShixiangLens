"""Shared capture / pin editor. Marks live in physical image coordinates."""
from PyQt5.QtCore import Qt, QEvent, QPoint, QPointF, QRectF, QRect, QSize, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QFont, QIcon, QPixmap, QTextOption
from PyQt5.QtWidgets import (QWidget, QPlainTextEdit, QFrame, QHBoxLayout, QToolButton,
    QMenu, QApplication, QColorDialog, QToolTip, QFileDialog, QWidgetAction, QSlider, QLabel)
from .document import Mark, paint_vector
from .icons import tool_icon
from .read_layer import ReadLayer


TOOLS = [
    ('move','移动','拖动图片或选区'), ('arrow','箭头','箭头  A'), ('rect','矩形','矩形  R'),
    ('text','文字','原位文字  T'), ('pen','画笔','自由画笔  P'), ('mask','遮挡','实色遮挡  M'),
    ('ellipse','椭圆','椭圆'), ('line','直线','直线'), ('highlight','马克笔','半透明高亮'),
    ('mosaic','马赛克','马赛克'), ('blur','模糊','高斯模糊'), ('eraser','橡皮','移除框内标注'),
    ('ocr','划选识字','按住 Ctrl 拖选'), ('crop','裁剪','裁剪图片')]
KEYS = {Qt.Key_A:'arrow', Qt.Key_R:'rect', Qt.Key_T:'text', Qt.Key_P:'pen', Qt.Key_M:'mask'}
TOOLS_BY_KEY = {k: (name, tip) for k, name, tip in TOOLS}
MENU = """
QMenu { background:#fff; color:#173245; padding:5px; border:1px solid #cbd8df;
        font-family:"Microsoft YaHei UI"; font-size:13px; }
QMenu::item { padding:7px 24px 7px 13px; border-radius:5px; }
QMenu::item:selected { background:#ddf4f4; color:#00686e; }
QMenu::item:disabled { color:#82939e; }
QMenu::separator { height:1px; background:#e4ecf0; margin:4px 8px; }
"""


class EditCanvas(QWidget):
    moving = pyqtSignal(object)
    moved = pyqtSignal()
    copyRequested = pyqtSignal()
    cancelRequested = pyqtSignal()
    pinRequested = pyqtSignal()
    stateChanged = pyqtSignal()
    zoomRequested = pyqtSignal(object, int, bool)
    hideRequested = pyqtSignal(bool)
    saveRequested = pyqtSignal()

    def __init__(self, document, parent):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setCursor(Qt.OpenHandCursor)
        self.pin = None
        self.tool = 'move'
        self.color = '#fa533f'
        self.stroke = 3
        self.zoom = 1.
        self.current = self.active_tool = self.text_box = None
        self.dragging = False
        self.document = None
        self.reader = ReadLayer(self)
        self.reader.dismissed.connect(self._reader_closed)
        self.set_document(document)

    def set_document(self, doc):
        if self.document is doc:
            return
        if self.document is not None:
            self.document.changed.disconnect(self._invalidate)
        self.document = doc
        doc.changed.connect(self._invalidate)
        self._invalidate()

    def _invalidate(self):
        if self.reader.active:
            self.reader.stop()
        self.update()
        self.stateChanged.emit()

    def _reader_closed(self):
        self.stateChanged.emit()
        if self.isVisible():
            self.setFocus()

    def shutdown(self):
        self.cancel_gesture()
        self.commit_text(False)
        self.reader.stop()

    def image_rect(self):
        return QRectF(self.rect())

    def widget_to_image(self, point):
        w,h = self.document.base.width(), self.document.base.height()
        return QPointF(max(0,min(w,point.x()*w/max(1,self.width()))),
                       max(0,min(h,point.y()*h/max(1,self.height()))))

    def image_to_widget(self, point):
        img = self.document.base
        return QPointF(point.x()*self.width()/img.width(), point.y()*self.height()/img.height())

    def locked(self):
        return self.pin is not None and self.pin.locked

    def pause_movie(self):
        if self.pin and self.pin.movie:
            self.pin.movie.stop()

    def set_tool(self, tool):
        if self.locked() and tool not in ('move','ocr'):
            return
        if tool != 'move':
            self.pause_movie()
        self.commit_text()
        if self.reader.active:
            self.reader.stop()
        self.cancel_gesture()
        self.tool = tool
        self.setCursor(Qt.OpenHandCursor if tool=='move' else Qt.IBeamCursor if tool=='text' else Qt.CrossCursor)
        self.setFocus()
        self.stateChanged.emit()

    def start_ocr(self, region=None):
        self.commit_text()
        self.cancel_gesture()
        self.pause_movie()
        self.reader.start(self.document.render(), region)
        self.stateChanged.emit()

    def cancel_gesture(self):
        self.dragging = False
        self.current = self.active_tool = None
        self.update()

    def commit_text(self, save=True):
        box, self.text_box = self.text_box, None
        if box is None:
            return
        value = box.toPlainText().rstrip()
        box.removeEventFilter(self)
        box.hide()
        box.deleteLater()
        if save and value.strip() and not self.locked():
            self.document.add(Mark('text',[self.origin],self.color,self.stroke,value))
        self.setFocus()

    def _begin_text(self, point):
        self.commit_text()
        img = self.document.base
        # Keep the first line and caret visible close to a screen edge.
        height = max(16,self.stroke*6)
        self.origin = QPointF(min(point.x(),max(0,img.width()-height*2)),
                              min(point.y(),max(0,img.height()-height*1.6)))
        box = self.text_box = QPlainTextEdit(self)
        box.setObjectName('markText')
        box.setPlaceholderText('输入文字')
        box.setWordWrapMode(QTextOption.WrapAnywhere)
        box.setStyleSheet('QPlainTextEdit#markText{border:1px solid #00a6ae; padding:0;'
                          'background:rgba(255,255,255,222);color:'+self.color+';}')
        font = QFont('Microsoft YaHei')
        font.setPixelSize(max(10,round(height*self.width()/img.width())))
        box.setFont(font)
        box.document().setDocumentMargin(0)
        pos = self.image_to_widget(self.origin).toPoint()
        box.setGeometry(pos.x(),pos.y(),max(1,self.width()-pos.x()),
                        min(self.height()-pos.y(),max(34,box.fontMetrics().height()+8)))
        def grow():
            if self.text_box is box:
                lines = sum(box.document().findBlockByNumber(i).layout().lineCount() or 1
                            for i in range(box.blockCount()))
                box.resize(box.width(),min(self.height()-pos.y(),max(34,lines*box.fontMetrics().height()+8)))
        box.textChanged.connect(grow)
        box.installEventFilter(self)
        box.show()
        box.setFocus()

    def eventFilter(self, obj, event):
        if obj is self.text_box and event.type()==QEvent.KeyPress:
            if event.key()==Qt.Key_Escape:
                self.commit_text(False)
                return True
            if event.key() in (Qt.Key_Return,Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
                self.commit_text()
                return True
        return super().eventFilter(obj,event)

    def paintEvent(self, event):
        p=QPainter(self)
        image=self.document.render()
        p.fillRect(event.rect(),Qt.white)
        if image.size()!=self.size():
            p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(self.rect(),image)
        p.scale(self.width()/image.width(),self.height()/image.height())
        if self.pin and self.pin.show_boxes and not self.reader.active:
            from PyQt5.QtGui import QPolygonF
            p.setPen(QPen(QColor('#008990'),1))
            for box in self.pin.boxes:
                p.drawPolygon(QPolygonF([QPointF(x,y) for x,y in box]))
        mark=self.current
        if mark:
            if mark.tool in ('ocr','crop','eraser','mosaic','blur'):
                r=QRectF(mark.points[0],mark.points[-1]).normalized()
                p.fillRect(r,QColor(6,184,182,55))
                pen=QPen(QColor('#008a92'),2,Qt.DashLine)
                pen.setCosmetic(True)
                p.setPen(pen)
                p.drawRect(r)
            else:
                paint_vector(p,mark,image.size())
        p.end()

    def mousePressEvent(self,event):
        if event.button()!=Qt.LeftButton:
            event.ignore()
            return
        self.commit_text()
        self.setFocus()
        tool='ocr' if event.modifiers() & Qt.ControlModifier else self.tool
        if self.locked() and tool!='ocr':
            return
        if tool!='move':
            self.pause_movie()
        if tool=='move':
            self.last_global=event.globalPos()
            self.setCursor(Qt.ClosedHandCursor)
        else:
            a=self.widget_to_image(event.pos())
            if tool=='text':
                self._begin_text(a)
                return
            self.current=Mark(tool,[a,a],self.color,self.stroke)
        self.dragging=True
        self.active_tool=tool

    def _bounds(self):
        m=self.current
        r=QRectF(self.image_to_widget(m.points[0]),self.image_to_widget(m.points[-1])).normalized()
        pad=round(max(19,5*m.width)*self.width()/self.document.base.width())+4
        return r.toAlignedRect().adjusted(-pad,-pad,pad,pad)

    def mouseMoveEvent(self,event):
        if not self.dragging:
            if event.modifiers() & Qt.AltModifier and self.pin:
                img=self.document.render()
                pt=self.widget_to_image(event.pos()).toPoint()
                self.pin.picked_color=img.pixelColor(min(img.width()-1,pt.x()),min(img.height()-1,pt.y())).name().upper()
                QToolTip.showText(event.globalPos(),self.pin.picked_color+'   C 复制颜色',self)
            return
        if self.active_tool=='move':
            delta=event.globalPos()-self.last_global
            self.last_global=event.globalPos()
            if not delta.isNull():
                self.moving.emit(delta)
        elif self.current:
            old=self._bounds()
            pt=self.widget_to_image(event.pos())
            if self.active_tool=='pen':
                self.current.points.append(pt)
            else:
                self.current.points[-1]=pt
            self.update(old.united(self._bounds()))

    def mouseReleaseEvent(self,event):
        if event.button()!=Qt.LeftButton or not self.dragging:
            return
        self.dragging=False
        if self.active_tool=='move':
            delta=event.globalPos()-self.last_global
            if not delta.isNull():
                self.moving.emit(delta)
            self.setCursor(Qt.OpenHandCursor)
            self.moved.emit()
            return
        mark,self.current=self.current,None
        if not mark:
            return
        pt=self.widget_to_image(event.pos())
        if mark.tool=='pen':
            mark.points.append(pt)
        else:
            mark.points[-1]=pt
        r=QRectF(mark.points[0],pt).normalized().toAlignedRect()
        if mark.tool in ('ocr','crop'):
            if self.tool==mark.tool:
                self.set_tool('move')
            if min(r.width(),r.height())>=4:
                if mark.tool=='ocr':
                    self.start_ocr(r)
                else:
                    self.document.crop(r)
        elif mark.tool=='pen' or max(r.width(),r.height())>1:
            self.document.add(mark)
        self.update()

    def wheelEvent(self,event):
        if self.pin and event.angleDelta().y():
            self.commit_text()
            self.zoomRequested.emit(event.pos(),event.angleDelta().y(),bool(event.modifiers() & Qt.ControlModifier))
            event.accept()
        else:
            event.ignore()

    def mouseDoubleClickEvent(self,event):
        if event.button()==Qt.LeftButton and self.tool=='move':
            self.cancel_gesture()
            if self.pin:
                self.hideRequested.emit(bool(event.modifiers() & Qt.ShiftModifier))
            else:
                self.copyRequested.emit()

    def handle_key(self,event):
        key,mods=event.key(),event.modifiers()
        if self.reader.active:
            return self.reader.handle_key(event)
        if self.text_box:
            if key in (Qt.Key_Return,Qt.Key_Enter,Qt.Key_Escape):
                self.commit_text(key!=Qt.Key_Escape)
            return True
        if key==Qt.Key_Escape:
            if self.dragging:
                self.cancel_gesture()
                self.setCursor(Qt.OpenHandCursor if self.tool=='move' else Qt.CrossCursor)
            elif self.tool!='move':
                self.set_tool('move')
            else:
                return False
        elif mods==Qt.ControlModifier and key in (Qt.Key_Z,Qt.Key_Y):
            if not self.locked():
                self.cancel_gesture()
                (self.document.undo if key==Qt.Key_Z else self.document.redo)()
        elif key in (Qt.Key_Return,Qt.Key_Enter) and mods & Qt.ControlModifier:
            self.start_ocr()
        elif key in (Qt.Key_Return,Qt.Key_Enter) or (mods==Qt.ControlModifier and key==Qt.Key_C):
            self.copyRequested.emit()
        elif mods==Qt.ControlModifier and key==Qt.Key_S:
            self.saveRequested.emit()
        elif key in KEYS and mods==Qt.NoModifier:
            self.set_tool(KEYS[key])
        else:
            return False
        return True

    def keyPressEvent(self,event):
        if not self.handle_key(event):
            event.ignore()

    def contextMenuEvent(self,event):
        if self.pin:
            self.pin.contextMenuEvent(event)
        else:
            event.ignore()


class EditBar(QFrame):
    """One toolbar, attached to a selection or floating beside a desktop pin."""
    def __init__(self,canvas,parent,capture=True):
        flags=Qt.Widget if capture else (Qt.Tool | Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        super().__init__(parent,flags)
        self.canvas=canvas
        self.capture=capture
        self.paste_key='F3'
        self.anchor=QRect()
        self.setObjectName('editBar')
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet("""
        QFrame#editBar { background:#fbfdff; border:1px solid #b6ced5; border-radius:8px; }
        QToolButton { font: 13px "Microsoft YaHei UI"; border:0; border-radius:6px;
                      color:#143047; background:transparent; padding:0 7px; }
        QToolButton:hover { background:#e9f0f5; }
        QToolButton:checked { background:#b8edec; color:#005d65; }
        QToolButton#primary { color:white; background:#006d77; font-weight:bold; padding:0 13px; }
        QToolButton#primary:hover { background:#005d67; }
        QToolButton:disabled { color:#98aab2; }
        """+MENU)
        self.row=QHBoxLayout(self)
        self._base_theme=self.styleSheet()
        self.row.setContentsMargins(6,6,6,6)
        self.row.setSpacing(2)
        self.actions={}
        self.tool_buttons={}
        for name in ('move','arrow','rect','text','pen','mask'):
            label,tip=TOOLS_BY_KEY[name]
            btn=self.button(name,'',tip,lambda checked=False,t=name:self.choose_tool(t))
            btn.setAccessibleName(label)
            btn.setIcon(tool_icon(name))
            btn.setCheckable(True)
            self.tool_buttons[name]=btn
        self.color_button=self.button('color','','颜色和粗细',self.palette_menu)
        self.button('more','•••','更多工具',self.more_menu)
        self.undo_button=self.button('undo','','撤销  Ctrl+Z',self.undo)
        self.undo_button.setIcon(tool_icon('undo'))
        self.button('read','识字','识别全部  Ctrl+Enter  ·  按住 Ctrl 拖选局部',lambda: canvas.start_ocr())
        if capture:
            self.button('pin','贴图','贴到桌面',self.pin)
            canvas.saveRequested.connect(self.save)
        else:
            self.button('save','保存','保存图片  Ctrl+S',self.save)
        self.button('copy','复制','复制图片  Enter',self.copy).setObjectName('primary')
        self.button('close','×','取消截图' if capture else '收起工具栏',canvas.cancelRequested.emit)
        canvas.stateChanged.connect(self.refresh)
        self.refresh()
        self.hide()

    def apply_theme(self,data):
        color=QColor(data['theme'])
        if not color.isValid(): color=QColor('#006d77')
        tone='#102f46' if color.lightness()>158 else 'white'
        font=QFont(data['font'],max(8,min(14,data['font_size'])))
        self.setStyleSheet(self._base_theme+f"""
        QToolButton {{ font-family:"{font.family()}"; font-size:{font.pointSize()}pt; }}
        QToolButton#primary {{background:{color.name()};color:{tone};}}
        """)
        self.refresh()

    def button(self,name,text,tip,callback):
        b=QToolButton(self)
        b.setObjectName(name)
        b.setAccessibleName(tip)
        b.setToolTip(tip)
        b.setText(text)
        b.setFocusPolicy(Qt.NoFocus)
        b.setFixedHeight(36)
        b.setMinimumWidth(36)
        b.setIconSize(QSize(21,21))
        b.clicked.connect(lambda checked=False:callback())
        self.row.addWidget(b)
        self.actions[name]=b
        return b

    def choose_tool(self,name):
        if self.canvas.tool==name and name!='move':
            self.palette_menu()
        else:
            self.canvas.set_tool(name)

    def undo(self):
        self.canvas.commit_text()
        if not self.canvas.locked():
            self.canvas.document.undo()
        self.canvas.setFocus()

    def copy(self):
        self.canvas.commit_text()
        self.canvas.copyRequested.emit()

    def pin(self):
        self.canvas.commit_text()
        self.canvas.pinRequested.emit()

    def save(self):
        self.canvas.commit_text()
        if self.canvas.pin:
            self.canvas.pin.save_image()
        else:
            path,_=QFileDialog.getSaveFileName(self,'保存截图','截图.png','PNG (*.png);;JPEG (*.jpg)')
            if path:
                if self.canvas.document.render().save(path):
                    self.canvas.cancelRequested.emit()
                else:
                    QToolTip.showText(self.mapToGlobal(QPoint()),'图片保存失败，请检查路径',self)

    def palette_menu(self):
        menu=QMenu(self)
        action=QWidgetAction(menu)
        controls=QWidget()
        row=QHBoxLayout(controls)
        row.setContentsMargins(6,6,6,6)
        row.setSpacing(5)
        for color in ('#fa533f','#ffb605','#18ae73','#2385ee','#8952e2','#122839','#ffffff'):
            b=QToolButton()
            b.setFixedSize(24,24)
            b.setAccessibleName(color)
            b.setStyleSheet('background:'+color+';border:1px solid #b1c0c9;border-radius:12px;')
            b.clicked.connect(lambda _,value=color:self.set_color(value,menu))
            row.addWidget(b)
        action.setDefaultWidget(controls)
        menu.addAction(action)
        slider_action=QWidgetAction(menu)
        panel=QWidget()
        opts=QHBoxLayout(panel)
        label=QLabel()
        def resize_stroke(n):
            self.canvas.stroke=n
            label.setText(f'粗细 {n}  ·  文字 {max(16,n*6)} px')
        slider=QSlider(Qt.Horizontal)
        slider.setRange(1,16)
        slider.setValue(self.canvas.stroke)
        slider.valueChanged.connect(resize_stroke)
        resize_stroke(self.canvas.stroke)
        opts.addWidget(label)
        opts.addWidget(slider)
        slider_action.setDefaultWidget(panel)
        menu.addAction(slider_action)
        menu.addAction('自定义颜色…',self.choose_color)
        self.popup(menu,'color')

    def set_color(self,color,menu=None):
        self.canvas.color=color
        self.refresh()
        if menu:
            menu.close()

    def choose_color(self):
        color=QColorDialog.getColor(QColor(self.canvas.color),self,'标注颜色')
        if color.isValid():
            self.set_color(color.name())

    def more_menu(self):
        menu=QMenu(self)
        for key,label,tip in TOOLS:
            if key in self.tool_buttons and self.tool_buttons[key].isVisible():
                continue
            if key=='crop' and self.capture:
                continue
            action=menu.addAction(tool_icon(key),label,lambda checked=False,k=key:self.canvas.set_tool(k))
            action.setEnabled(not self.canvas.locked() or key in ('move','ocr'))
        menu.addSeparator()
        menu.addAction('颜色和粗细…',self.palette_menu)
        menu.addAction('重做    Ctrl+Y',self.canvas.document.redo).setEnabled(
            bool(self.canvas.document.future) and not self.canvas.locked())
        menu.addAction('保存图片…    Ctrl+S',self.save)
        self.popup(menu,'more')

    def popup(self,menu,name):
        btn=self.actions[name]
        menu.exec_(btn.mapToGlobal(QPoint(0,btn.height()+5)))
        menu.deleteLater()
        self.canvas.setFocus()

    def refresh(self):
        c=self.canvas
        self.undo_button.setEnabled(bool(c.document.past) and not c.locked())
        for name,b in self.tool_buttons.items():
            b.setChecked(c.tool==name)
            b.setEnabled(not c.locked() or name=='move')
        swatch=QPixmap(20,20)
        swatch.fill(Qt.transparent)
        p=QPainter(swatch)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(c.color))
        p.setPen(QColor('#9baeb8'))
        p.drawEllipse(2,2,16,16)
        p.end()
        self.color_button.setIcon(QIcon(swatch))
        if c.reader.active:
            self.hide()
        elif self.anchor.isValid() and c.isVisible() and (self.capture or not self.parentWidget().compact):
            self.show_for(self.anchor)

    def show_for(self,rect):
        self.anchor=QRect(rect)
        if self.canvas.reader.active:
            self.hide()
            return
        if self.capture:
            space=self.parentWidget().rect()
            self.actions['pin'].setToolTip('贴到桌面  '+self.paste_key)
        else:
            space=(QApplication.screenAt(rect.center()) or QApplication.primaryScreen()).availableGeometry()
        for name,limit in [('pen',510),('mask',470),('color',430),('move',390),('text',350),('rect',310)]:
            self.actions[name].setVisible(space.width()>=limit)
        self.adjustSize()
        width,height=self.sizeHint().width(),self.sizeHint().height()
        self.resize(width,height)
        x=max(space.left()+2,min(rect.right()+1-width,space.right()-width-1))
        y=rect.bottom()+11
        if y+height>space.bottom():
            y=rect.top()-height-10
            if y<space.top():
                y=space.bottom()-height-6
        self.move(x,y)
        if not self.isVisible():
            self.show()
            self.raise_()


