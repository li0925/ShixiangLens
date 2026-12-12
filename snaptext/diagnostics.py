"""Explicit --verify mode, also exercises the frozen executable's models."""
import json
from pathlib import Path
from PyQt5.QtCore import QTimer, Qt, QPoint, QRect
from PyQt5.QtGui import QImage, QPainter, QColor, QFont
from .desktop import DesktopApp
from .ocr import backend_info
from .brand import VERSION


def verify_editor(app, folder, controller, sample):
    """Exercise actual selection callbacks without reading any desktop pixels."""
    from PyQt5.QtTest import QTest
    from PyQt5.QtGui import QPixmap
    from .capture import CaptureOverlay
    class SyntheticScreen:
        def geometry(self):
            return QRect(0,0,1050,420)

        def grabWindow(self, handle):
            bg=QPixmap(self.geometry().size())
            bg.fill(QColor('#244559'))
            p=QPainter(bg)
            p.drawImage(45,74,sample)
            p.end()
            return bg
    capture=CaptureOverlay(SyntheticScreen(),False,False)
    controller.overlays.append(capture)
    capture.completed.connect(controller.capture_action)
    capture.show()
    QTest.mousePress(capture,Qt.LeftButton,pos=QPoint(45,74))
    QTest.mouseRelease(capture,Qt.LeftButton,pos=QPoint(1004,313))
    c=capture.canvas
    QTest.keyClick(c,Qt.Key_A)
    QTest.mousePress(c,Qt.LeftButton,pos=QPoint(729,141))
    QTest.mouseRelease(c,Qt.LeftButton,pos=QPoint(510,75))
    app.processEvents()
    capture.grab().save(str(folder/'selection.png'))
    doc=c.document
    controller.paste_selection()
    target=controller.pins[-1]
    ok=(target.document is doc and len(doc.marks)==1 and not controller.overlays)
    target.undo()
    ok=ok and not doc.marks and doc.render()==sample
    target.close()
    return ok


def verify(app, destination):
    folder = Path(destination)
    folder.mkdir(parents=True, exist_ok=True)
    controller = DesktopApp(app, enable_hotkeys=True, enable_tray=False, preload=True)
    image = QImage(960, 240, QImage.Format_RGB32)
    image.fill(QColor('white'))
    painter = QPainter(image)
    painter.setFont(QFont('Microsoft YaHei', 28))
    painter.setPen(QColor('#18243b'))
    painter.drawText(30, 80, '截图文字提取 2026')
    painter.drawText(30, 170, 'Shixiang Lens 5.0')
    painter.end()
    image.save(str(folder / 'sample.png'))
    editor_ok=verify_editor(app,folder,controller,image)
    window = controller.add_pin(image)
    timer = QTimer(window)
    timer.setInterval(100)
    runs = []

    def complete():
        if window.busy:
            return
        text = window.result_editor.toPlainText()
        runs.append({'seconds': window.last_recognition.seconds if window.last_recognition else None,
                     'text': text})
        if len(runs) == 1:
            window.start_ocr()
            return
        success = editor_ok and '截图文字提取' in text.replace(' ', '') and 'ShixiangLens5.0' in text.replace(' ', '')
        report = {'ok': success, 'editor_ok':editor_ok,'version':VERSION, 'text': text, 'status': window.status.text(),
                  'hotkeys_failed': controller.hotkeys.failed,
                  'inline_result': window.result_editor.window() is window,
                  'backend': backend_info(),
                  'seconds': window.last_recognition.seconds if window.last_recognition else None,
                  'runs': runs,
                  'name': window.windowTitle(),
                  'icon_loaded': not window.windowIcon().isNull(),
                  'menu_items': [action.text() for action in window.create_menu().actions()]}
        (folder / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        timer.stop()
        window.grab().save(str(folder / 'preview.png'))
        window.canvas.reader.bar.grab().save(str(folder / 'reader.png'))
        window.hide_results()
        window.set_compact(False)
        app.processEvents()
        window.toolbar.grab().save(str(folder / 'toolbar.png'))
        from .preferences import PreferencesDialog
        dialog=PreferencesDialog(controller.prefs)
        dialog.show()
        app.processEvents()
        dialog.grab().save(str(folder/'preferences.png'))
        dialog.close()
        timer.stop()
        controller.home.show()
        app.processEvents()
        controller.home.grab().save(str(folder/'welcome.png'))
        controller.home.hide()
        def capture_help():
            modal=app.activeModalWidget()
            if modal:
                modal.grab().save(str(folder/'help.png'))
                modal.reject()
        QTimer.singleShot(100,capture_help)
        controller.show_help()
        controller.shutdown()
        app.exit(0 if success else 1)

    timer.timeout.connect(complete)
    def begin():
        window.start_ocr()
        timer.start()
    QTimer.singleShot(200, begin)
    QTimer.singleShot(60000, lambda: app.exit(2))
    return app.exec_()
