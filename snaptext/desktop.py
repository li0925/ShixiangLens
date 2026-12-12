"""Resident desktop application: screenshot -> editable pin -> inline OCR."""
from PyQt5.QtCore import QObject, Qt, QTimer, QPoint
from PyQt5.QtGui import QImage, QCursor, QKeySequence, QIcon
from PyQt5.QtWidgets import (QApplication, QSystemTrayIcon, QMenu, QWidget,
    QVBoxLayout, QLabel, QPushButton, QFileDialog, QShortcut)

from .hotkeys import Hotkeys
from .pin import PinWindow
from .session import SessionStore
from .document import ImageDocument
from .editor import MENU
from PyQt5.QtWidgets import QHBoxLayout, QFrame, QToolTip
import ctypes
import sys
import re
from .ui import app_icon, WarmupWorker
from .capture import CaptureOverlay
from .preferences import Preferences, PreferencesDialog
from .clipboard import clipboard_image
from .brand import NAME, VERSION, TEAM, TAGLINE, guide
from pathlib import Path
import json


class DesktopApp(QObject):
    def __init__(self, app, enable_hotkeys=True, enable_tray=True, preload=False, persist=False):
        super().__init__()
        self.app = app
        self.pins = []
        self.overlays = []
        self.restore_pins = []
        self.capture_pending = False
        self.ocr_after_capture = False
        self.quitting = False
        self.hotkeys = None
        self.tray = None
        self.preload_worker = None
        self.prefs = Preferences()
        self.persist = persist
        self.session_timer = QTimer(self)
        self.session_timer.setSingleShot(True)
        self.session_timer.setInterval(1500)
        self.session_timer.timeout.connect(self.backup_session)
        self.store = SessionStore(self)
        self.store.failed.connect(lambda error:self.message.setText('贴图备份失败  '+error))
        self.pairs = []
        self.tray_actions = {}
        self.home = self.make_home()
        self.restore_pending = bool(persist and self.prefs.data['restore'])
        if enable_hotkeys:
            self.hotkeys = Hotkeys(app,self.bindings())
            self.hotkeys.status_changed.connect(self.refresh_shortcuts)
        if enable_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.tray_icon(),self)
            menu = self.tray_menu = QMenu()
            menu.setStyleSheet(MENU)
            for key,name,callback in self.bindings():
                self.tray_actions[key]=menu.addAction('',callback)
            menu.addAction('打开图片并贴图…', self.open_image)
            menu.addSeparator()
            menu.addAction('显示全部贴图', self.show_pins)
            menu.addAction('隐藏全部贴图', self.hide_pins)
            menu.addAction('关闭全部贴图', self.close_pins)
            menu.addAction('取消所有鼠标穿透', self.clear_click_through)
            groups=menu.addMenu('贴图分组')
            groups.aboutToShow.connect(lambda:self.group_menu(groups))
            menu.addSeparator()
            self.retry_action=menu.addAction('重试快捷键',self.retry)
            menu.addAction('使用说明', self.show_help)
            menu.addAction('关于拾像 Lens',self.about)
            menu.addAction('首选项…', self.preferences)
            menu.addAction('退出', self.quit)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self.tray_click)
            self.tray.show()
        self.refresh_shortcuts()
        if preload:
            QTimer.singleShot(100,self.start_preload)
        if self.restore_pending:
            QTimer.singleShot(250,self.restore_session)

    def tray_icon(self):
        icon=QIcon(self.prefs.data['tray_icon'])
        return app_icon() if icon.isNull() else icon

    def tray_click(self,reason):
        if reason==QSystemTrayIcon.Trigger and not self.overlays:
            self.show_home()
        elif reason==QSystemTrayIcon.DoubleClick:
            self.capture()

    def bindings(self):
        return [(key,self.prefs.data[key],callback) for key,callback in (
            ('capture_key',self.capture),('paste_key',self.paste_selection),('ocr_key',self.capture_ocr))]

    def retry(self):
        if self.hotkeys:
            self.hotkeys.retry()
            self.refresh_shortcuts()

    def refresh_shortcuts(self):
        message=self.hotkeys.error_text if self.hotkeys else ''
        self.message.setText(message or '已就绪    ·    本机离线识别')
        self.message.setStyleSheet('color:#93470c; background:#fff3d9; padding:8px; border-radius:6px;' if message else 'color:#08736f;')
        self.retry_button.setVisible(bool(message))
        labels=('截图','贴出剪贴板','划选识字')
        for label,(key,name,_) in zip(labels,self.bindings()):
            self.home_buttons[key].setText(label+'      '+name)
            if key in self.tray_actions:
                self.tray_actions[key].setText(label+'\t'+name)
        if self.tray:
            self.retry_action.setVisible(bool(message))
            self.tray.setToolTip(NAME+' '+VERSION+'\n'+(message or '   '.join(
                a+' '+b[1] for a,b in zip(labels,self.bindings()))))

    def preferences(self):
        before={k:v for k,v,_ in self.bindings()}
        dialog=PreferencesDialog(self.prefs,self.home)
        if dialog.exec_():
            if self.hotkeys and not self.hotkeys.rebind(self.bindings()):
                self.prefs.data.update(before)
                try:
                    self.prefs.save()
                except OSError as exc:
                    self.notify(str(exc))
                self.show_home()
            self.refresh_shortcuts()
            for pin in self.pins:
                self.style_pin(pin)
            if self.tray:
                self.tray.setIcon(self.tray_icon())
            self.session_timer.start()
        dialog.deleteLater()

    def style_pin(self,pin):
        was_visible=pin.isVisible()
        data=self.prefs.data
        pin.setWindowFlag(Qt.NoDropShadowWindowHint,not data['shadow'])
        pin.set_compact(not data['toolbar'])
        pin.toolbar.apply_theme(data)
        if was_visible: pin.show()

    def clear_click_through(self):
        for pin in self.pins: pin.set_click_through(False)

    def group_menu(self,menu):
        menu.clear()
        for name in sorted(set(pin.group_name for pin in self.pins)):
            menu.addAction('显示 '+name,lambda checked=False,n=name:self.show_group(n))

    def show_group(self,name):
        for pin in self.pins: pin.setVisible(pin.group_name==name)


    def backup_session(self):
        if (not self.persist or not self.prefs.data['restore'] or self.restore_pending
                or self.capture_pending or self.overlays or self.quitting):
            return
        self.store.save(self.prefs.path.parent/'session',self.pins)

    def write_session(self):
        self.backup_session()
        self.store.flush()

    def restore_session(self):
        if self.quitting: return
        if self.capture_pending or self.overlays:
            QTimer.singleShot(250,self.restore_session)
            return
        folder=self.prefs.path.parent/'session'
        show_home=self.home.isVisible()
        try:
            if not self.prefs.data['restore'] or not (folder/'session.json').is_file(): return
            records=json.loads((folder/'session.json').read_text(encoding='utf-8'))
            if not isinstance(records,list): raise ValueError('无效的备份')
            for record in records[:30]:
                if not isinstance(record,dict): continue
                name=record.get('file','')
                if not isinstance(name,str) or not re.fullmatch(r'(pin-[0-9]{1,2}|lens-[0-9a-f]{32})\.png',name): continue
                path=folder/name
                if path.is_symlink() or not path.is_file(): continue
                image=QImage(str(path))
                if image.isNull(): continue
                pin=self.add_pin(image,QPoint(int(record['x']),int(record['y'])),show=False)
                if pin:
                    self.store.restored(pin,path)
                    pin.set_zoom(float(record.get('zoom',1)))
                    pin.group_name=str(record.get('group','默认'))
                    pin.set_alpha(float(record.get('opacity',1)))
                    pin.setVisible(record.get('visible',True) is True)
        except (OSError,ValueError,KeyError,TypeError,OverflowError):
            self.message.setText('贴图备份读取失败，已暂停本次自动保存。')
            self.persist=False
        finally:
            self.restore_pending=False
            if show_home: self.show_home()

    def start_preload(self):
        if self.quitting or self.preload_worker:
            return
        self.preload_worker = WarmupWorker(self)
        self.preload_worker.failure.connect(lambda error: self.message.setText('识别引擎加载失败：' + error))
        self.preload_worker.finished.connect(self.preload_finished)
        self.preload_worker.start()

    def preload_finished(self):
        if self.preload_worker:
            self.preload_worker.deleteLater()
            self.preload_worker = None


    def make_home(self):
        home=QWidget()
        home.setWindowTitle(NAME+'  '+VERSION)
        home.setWindowIcon(app_icon())
        home.setFixedWidth(394)
        home.setStyleSheet("""
          QWidget { background:#ffffff; color:#102f46; font:14px "Microsoft YaHei UI"; }
          QPushButton { background:#eef4f7; border:0; border-radius:8px; padding:10px 13px; }
          QPushButton:hover { background:#dbedee; color:#006970; }
          QPushButton#shot { background:#10374f; color:white; font-weight:600; }
          QPushButton#shot:hover { background:#006d77; }
          QPushButton#link { background:transparent; color:#006d77; padding:6px; font-size:13px; }
          QPushButton#link:hover { background:#e6f5f5; }
        """)
        layout=QVBoxLayout(home)
        layout.setContentsMargins(22,20,22,16)
        layout.setSpacing(9)
        header=QHBoxLayout()
        logo=QLabel()
        logo.setPixmap(app_icon().pixmap(42,42))
        header.addWidget(logo)
        title=QLabel(NAME)
        title.setStyleSheet('font-size:21px; font-weight:700;')
        header.addWidget(title)
        header.addWidget(QLabel('  '+VERSION))
        header.addStretch()
        def link(label,callback):
            b=QPushButton(label)
            b.setObjectName('link')
            b.clicked.connect(callback)
            return b
        header.addWidget(link('首选项',self.preferences))
        layout.addLayout(header)
        layout.addSpacing(5)
        self.home_buttons={}
        for key,name,callback in self.bindings():
            b=QPushButton()
            b.setObjectName('shot' if key=='capture_key' else key)
            b.setMinimumHeight(44)
            b.clicked.connect(callback)
            layout.addWidget(b)
            self.home_buttons[key]=b
        links=QHBoxLayout()
        links.addWidget(link('打开图片',self.open_image))
        links.addWidget(link('找回贴图',self.show_pins))
        links.addWidget(link('使用说明',self.show_help))
        layout.addLayout(links)
        tip=QLabel('框选后按 A 画箭头，T 写字，Enter 复制。\n按住 Ctrl 拖选文字，点选行后按 Ctrl+C。')
        tip.setStyleSheet('font-size:13px; color:#476479; background:#f1f6f8; border-radius:8px; padding:12px;')
        layout.addWidget(tip)
        status=QHBoxLayout()
        self.message=QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        status.addWidget(self.message,1)
        self.retry_button=link('重试',self.retry)
        status.addWidget(self.retry_button)
        layout.addLayout(status)
        team=QLabel(TEAM)
        team.setStyleSheet('font-size:12px; color:#647e90;')
        layout.addWidget(team)
        QShortcut(QKeySequence('Ctrl+V'),home,activated=self.paste_pin)
        return home

    def about(self):
        from PyQt5.QtWidgets import QMessageBox
        box=QMessageBox(self.home)
        box.setWindowTitle('关于 '+NAME)
        box.setWindowIcon(app_icon())
        box.setIconPixmap(app_icon().pixmap(96,96))
        box.setText(NAME+'  '+VERSION)
        box.setInformativeText(TAGLINE+'\n\n'+TEAM+'\n\n三拱门 · 空天轨道\n离线文字识别，图片留在本机。')
        box.exec_()

    def show_help(self):
        from PyQt5.QtWidgets import QDialog,QTextBrowser,QDialogButtonBox
        dialog=QDialog(self.home)
        dialog.setWindowTitle(NAME+' · 使用说明')
        dialog.setWindowIcon(app_icon())
        dialog.resize(540,450)
        layout=QVBoxLayout(dialog)
        browser=QTextBrowser()
        browser.setPlainText(NAME+' · 一分钟上手\n\n'+guide(
            self.prefs.data['capture_key'],self.prefs.data['paste_key'],self.prefs.data['ocr_key'])+'\n\n'+TEAM)
        layout.addWidget(browser)
        buttons=QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec_()

    def show_home(self):
        self.home.showNormal()
        self.home.raise_()
        self.home.activateWindow()

    def notify(self, text):
        self.message.setText(text)
        if self.tray:
            self.tray.showMessage('拾像 Lens', text, QSystemTrayIcon.Information, 3000)
        else:
            self.show_home()


    def compare_menu(self,menu,pin):
        others=[p for p in self.pins if p!=pin and not p.close_pending]
        if not others:
            menu.addAction('双图对比  ·  需要另一张贴图').setEnabled(False)
            return
        sub=menu.addMenu('双图卷帘对比')
        for i,p in enumerate(self.pins):
            if p in others:
                im=p.document.base
                action=sub.addAction(f'贴图 {i+1}  ·  {p.group_name}  ·  {im.width()} × {im.height()}',
                    lambda checked=False,target=p:self.compare(pin,target))
                from PyQt5.QtGui import QPixmap
                action.setIcon(QIcon(QPixmap.fromImage(p.document.render().scaled(40,40,Qt.KeepAspectRatio))))

    def compare(self,first,second):
        from .compare import PairWindow
        if first not in self.pins or second not in self.pins: return
        pair=PairWindow(first,second)
        pair.setAttribute(Qt.WA_DeleteOnClose)
        self.pairs.append(pair)
        pair.closing.connect(self.pairs.remove)
        pair.show()
        return pair

    def add_pin(self,image,position=None,show=True):
        base=image.base if isinstance(image,ImageDocument) else image
        if base.isNull() or base.width()*base.height()>40_000_000:
            self.notify('图片无效或超过 4000 万像素，请重新选择。')
            return None
        pin=PinWindow(image,position)
        pin.comparisons=self.compare_menu
        self.style_pin(pin)
        pin.changed.connect(self.session_timer.start)
        pin.closed.connect(self.remove_pin)
        self.pins.append(pin)
        if show:
            pin.show()
            pin.raise_()
            pin.activateWindow()
            pin.canvas.setFocus()
            self.home.hide()
        self.session_timer.start()
        return pin

    def remove_pin(self, pin):
        if pin in self.pins:
            self.pins.remove(pin)
            if not self.quitting: self.session_timer.start()
            pin.deleteLater()


    def paste_selection(self):
        if self.overlays:
            focused=QApplication.activeWindow()
            selected=[o for o in self.overlays if o.has_selection]
            target=focused if focused in selected else next((o for o in selected if o.geometry().contains(QCursor.pos())),None)
            if target is None and selected: target=selected[-1]
            if target is not None:
                target.finish('pin')
        elif not self.capture_pending:
            self.paste_pin()

    def paste_pin(self):
        if self.capture_pending or self.overlays:
            return
        image = clipboard_image(QApplication.clipboard().mimeData())
        if image.isNull():
            if self.pins: self.show_pins()
            else: self.notify('剪贴板没有可贴出的内容。支持图像、文本、HTML、颜色和图片文件。')
        else:
            pin=self.add_pin(image, QCursor.pos() + QPoint(18, 18))
            mime=QApplication.clipboard().mimeData()
            if pin and mime and mime.hasUrls() and mime.urls() and mime.urls()[0].toLocalFile().lower().endswith('.gif'):
                pin.load_movie(mime.urls()[0].toLocalFile())

    def open_image(self):
        path, _ = QFileDialog.getOpenFileName(self.home, '打开图片并贴图', '',
            '图片 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.ico *.gif)')
        if path:
            pin=self.add_pin(QImage(path))
            if pin and path.lower().endswith('.gif'): pin.load_movie(path)

    def capture(self):
        self.begin_capture(False)

    def capture_ocr(self):
        self.begin_capture(True)


    def begin_capture(self,ocr=False):
        if self.capture_pending or self.overlays or self.quitting or QApplication.activeModalWidget():
            return
        self.capture_pending=True
        self.ocr_after_capture=ocr
        self.restore_pins=[pin for pin in self.pins if pin.isVisible()]
        self.home_was_visible=self.home.isVisible()
        self.home.hide()
        for pin in self.restore_pins:
            pin.hide()
        hidden=self.home_was_visible or self.restore_pins
        if not hidden:
            QTimer.singleShot(0,self.show_capture)
        elif sys.platform=='win32':
            QTimer.singleShot(0,self.after_hide)
        else:
            QTimer.singleShot(35,self.show_capture)

    def after_hide(self):
        try:
            if ctypes.WinDLL('dwmapi').DwmFlush()!=0: raise OSError
        except (OSError,AttributeError):
            QTimer.singleShot(50,self.show_capture)
            return
        self.show_capture()

    def show_capture(self):
        if self.quitting or not self.capture_pending: return
        self.capture_pending=False
        for screen in QApplication.screens():
            overlay=CaptureOverlay(screen,self.prefs.data['auto_detect'],self.prefs.data['magnifier'],
                ocr=self.ocr_after_capture,paste_key=self.prefs.data['paste_key'])
            overlay.theme_data=self.prefs.data
            if not overlay.valid:
                overlay.deleteLater()
                continue
            overlay.completed.connect(self.capture_action)
            overlay.cancelled.connect(self.cancel_capture)
            self.overlays.append(overlay)
        if not self.overlays:
            self.cancel_capture()
            self.notify('屏幕暂时无法读取，请重试。')
            return
        for overlay in self.overlays:
            overlay.show()
            if overlay.geometry().contains(QCursor.pos()):
                overlay.activateWindow()

    def end_capture(self):
        self.capture_pending=False
        for overlay in self.overlays:
            overlay.shutdown()
            overlay.close()
            overlay.deleteLater()
        self.overlays.clear()
        for pin in self.restore_pins:
            if pin in self.pins:
                pin.show()
        self.restore_pins.clear()
        if not self.quitting:
            self.session_timer.start()

    def capture_complete(self,image,position):
        self.end_capture()
        pin=self.add_pin(image,position)
        if pin and self.ocr_after_capture: pin.start_ocr()

    def capture_action(self,image,position,mode):
        self.end_capture()
        if mode=='pin':
            self.add_pin(image,position)
        elif mode=='copy':
            rendered=image.render() if isinstance(image,ImageDocument) else image
            QApplication.clipboard().setImage(rendered)
            self.message.setText('截图已复制')
        elif mode=='text':
            self.message.setText('文字已复制')
        self.ocr_after_capture=False

    def cancel_capture(self):
        self.end_capture()
        if getattr(self,'home_was_visible',False):
            self.show_home()

    def show_pins(self):
        for pin in self.pins:
            if not pin.close_pending:
                pin.show()
                pin.raise_()

    def hide_pins(self):
        for pin in self.pins:
            pin.hide()

    def close_pins(self):
        for pin in list(self.pins):
            pin.close()


    def quit(self):
        self.shutdown()
        self.app.quit()

    def shutdown(self):
        if self.quitting: return
        self.end_capture()
        for pin in self.pins:
            pin.canvas.commit_text()
            pin.canvas.reader.shutdown()
        self.session_timer.stop()
        self.write_session()
        self.quitting=True
        if self.preload_worker and self.preload_worker.isRunning():
            self.preload_worker.wait()
        if self.hotkeys:
            self.hotkeys.close()
            self.hotkeys=None
        if self.tray: self.tray.hide()
        for pair in list(self.pairs): pair.close()
        self.close_pins()
        self.home.close()
        self.session_timer.stop()
