"""Capture and shared editor integration with synthetic high-DPI screens."""
import unittest
from threading import Event
from unittest.mock import patch

from PyQt5.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt5.QtGui import QImage, QMouseEvent, QPixmap
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from test_snaptext import APP
from snaptext.capture import CaptureOverlay, scale_rect
from snaptext.document import ImageDocument
from snaptext.ocr import Recognition


class Screen:
    def __init__(self, scale):
        self.bounds = QRect(-800, 0, 800, 600)
        self.image = QImage(round(800*scale), round(600*scale), QImage.Format_RGB32)
        self.image.fill(Qt.white)
        self.image.setDevicePixelRatio(scale)
        self.shots = 0

    def geometry(self):
        return self.bounds

    def grabWindow(self, handle):
        self.shots += 1
        return QPixmap.fromImage(self.image)


class CaptureTests(unittest.TestCase):
    def make(self, scale=1, **kwargs):
        self.screen = Screen(scale)
        self.overlay = overlay = CaptureOverlay(self.screen, auto_detect=False, **kwargs)
        self.results = []
        self.cancels = []
        overlay.completed.connect(lambda *args: self.results.append(args))
        overlay.cancelled.connect(lambda: self.cancels.append(True))
        overlay.show()
        APP.processEvents()
        return overlay

    def setUp(self):
        self.history = CaptureOverlay.history[:]
        CaptureOverlay.history.clear()

    def tearDown(self):
        self.overlay.close()
        APP.processEvents()
        CaptureOverlay.history[:] = self.history

    def select(self, origin=QPoint(100, 110), end=QPoint(399, 309)):
        o = self.overlay
        QTest.mousePress(o, Qt.LeftButton, pos=origin)
        QTest.mouseRelease(o, Qt.LeftButton, pos=end)
        APP.processEvents()
        self.assertTrue(o.has_selection)
        self.assertEqual(o.canvas.geometry(), QRect(origin, end).normalized())
        return o.canvas

    @staticmethod
    def arrow(canvas):
        QTest.keyClick(canvas, Qt.Key_A)
        QTest.mousePress(canvas, Qt.LeftButton, pos=QPoint(35, 40))
        QTest.mouseRelease(canvas, Qt.LeftButton, pos=QPoint(140, 90))

    def test_annotate_then_pin_with_undo_history_and_unique_dispatch(self):
        o = self.make(1.5)
        canvas = self.select()
        self.assertTrue(o.toolbar.isVisible())
        self.arrow(canvas)
        QTest.keyClick(canvas, Qt.Key_F3)
        o.finish('pin')  # a second dispatch from the global hotkey must do nothing
        self.assertEqual(len(self.results), 1)
        doc, where, mode = self.results[0]
        self.assertEqual((where, mode), (QPoint(-700, 110), 'pin'))
        self.assertIsInstance(doc, ImageDocument)
        self.assertEqual((doc.base.width(), doc.base.height()), (450, 300))
        self.assertEqual(doc.base.devicePixelRatio(), 1)
        self.assertEqual(doc.marks[0].points[0], QPointF(52.5, 60))
        self.assertNotEqual(doc.render(), doc.base)
        doc.undo()
        self.assertEqual(doc.render(), doc.base)
        self.assertEqual(self.screen.shots, 1)

    def test_escape_preserves_marks_then_enter_copies_visible_pixels(self):
        o = self.make()
        canvas = self.select()
        self.arrow(canvas)
        QTest.keyClick(canvas, Qt.Key_Escape)
        self.assertEqual(canvas.tool, 'move')
        self.assertFalse(self.cancels)
        QTest.keyClick(canvas, Qt.Key_Return)
        self.assertEqual(self.results[0][0], canvas.document.render())
        self.assertEqual(self.results[0][2], 'copy')

    def test_resize_via_grip_rebases_history_and_preserves_coordinates(self):
        o = self.make(2)
        canvas = self.select()
        self.arrow(canvas)
        QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
        rim = o.frame
        corner = rim.inner.topLeft()
        self.assertIs(o.childAt(o.selection.topLeft()), rim)
        self.assertIs(o.childAt(o.selection.center()), canvas)
        QTest.mousePress(rim, Qt.LeftButton, pos=corner)
        QTest.mouseRelease(rim, Qt.LeftButton, pos=corner-QPoint(10, 20))
        self.assertEqual(o.selection, QRect(90, 90, 310, 220))
        QTest.keyClick(canvas, Qt.Key_Y, Qt.ControlModifier)
        self.assertEqual(canvas.document.marks[0].points[0], QPointF(90, 120))
        QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(canvas.document.base.size(), o._cut.size())

    def test_fractional_display_pixel_nudging_and_toolbar_above(self):
        o = self.make(1.25)
        canvas = self.select(QPoint(37, 400), QPoint(300, 594))
        self.assertLess(o.toolbar.geometry().bottom(), o.selection.top())
        self.assertTrue(o.rect().contains(o.toolbar.geometry()))
        exact = scale_rect(o.selection, o, o.pixels)
        QTest.keyClick(canvas, Qt.Key_Right, Qt.ShiftModifier)
        self.assertEqual(canvas.document.base.width(), exact.width()+1)
        QTest.keyClick(canvas, Qt.Key_Left)
        self.assertEqual(o._cut.left(), exact.left()-1)
        self.assertEqual(o._cut.right(), exact.right())

    def test_move_preview_can_be_cancelled_and_never_shrinks_at_edges(self):
        o = self.make()
        c = self.select()
        initial = QRect(o.selection)
        start = QPoint(50, 50)
        end = QPoint(580, 460)
        QTest.mousePress(c, Qt.LeftButton, pos=start)
        APP.sendEvent(c, QMouseEvent(QEvent.MouseMove, end, c.mapToGlobal(end),
                                    Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        self.assertTrue(o.dragging)
        self.assertEqual(o.selection.bottomRight(), o.rect().bottomRight())
        QTest.keyClick(c, Qt.Key_Escape)
        self.assertEqual(o.selection, initial)
        self.assertFalse(o.dragging)
        self.assertTrue(o.toolbar.isVisible())
        QTest.mousePress(c, Qt.LeftButton, pos=start)
        QTest.mouseRelease(c, Qt.LeftButton, pos=QPoint(-140, -105))
        self.assertEqual(o.selection, QRect(0, 0, 300, 200))
        self.assertEqual(o.canvas.geometry(), o.selection)
        self.assertTrue(o.canvas.mask().isEmpty())

    def test_rebound_key_and_history(self):
        o = self.make(paste_key='Ctrl+Alt+V')
        c = self.select()
        QTest.keyClick(c, Qt.Key_F3)
        self.assertFalse(self.results)
        QTest.keyClick(c, Qt.Key_V, Qt.ControlModifier | Qt.AltModifier)
        self.assertEqual(self.results[0][2], 'pin')
        previous = QRect(o.selection)
        o.close()
        o = self.make()
        QTest.keyClick(o, Qt.Key_Comma)
        self.assertEqual(o.selection, previous)
        self.assertTrue(o.toolbar.isVisible())
        QTest.mouseClick(o, Qt.RightButton)
        self.assertFalse(o.has_selection)
        self.assertFalse(o.toolbar.isVisible())

    def test_in_place_edit_keeps_shortcut_letters_as_text(self):
        o = self.make()
        c = self.select()
        QTest.keyClick(c, Qt.Key_T)
        QTest.mouseClick(c, Qt.LeftButton, pos=QPoint(62, 58))
        QTest.keyClicks(c.text_box, 'A study')
        QTest.keyClick(c.text_box, Qt.Key_Return)
        self.assertFalse(self.results)
        self.assertEqual(c.document.marks[0].text, 'A study')
        o.toolbar.actions['copy'].click()
        self.assertEqual(self.results[0][2], 'copy')

    def test_ocr_shortcut_on_release_only_text_is_copied(self):
        o = self.make(ocr=True)
        result = Recognition('answer', [([[1, 2], [100, 2], [100, 28], [1, 28]], 'answer', .9)], .001)
        with patch('snaptext.read_layer.recognize', return_value=result), \
                patch.object(QApplication, 'clipboard') as clipboard:
            c = self.select()
            for _ in range(100):
                if not c.reader.busy:
                    break
                QTest.qWait(5)
            self.assertTrue(c.reader.active)
            self.assertFalse(o.toolbar.isVisible())
            self.assertFalse(self.results)
            clipboard.return_value.setText.assert_not_called()
            QTest.keyClick(c.reader, Qt.Key_C, Qt.ControlModifier)
            self.assertEqual(self.results[0][2], 'text')
            clipboard.return_value.setText.assert_called_once_with('answer')
            clipboard.return_value.setImage.assert_not_called()

    def test_ctrl_drag_and_cancel_does_not_copy(self):
        self.make()
        c = self.select()
        self.arrow(c)
        with patch('snaptext.read_layer.recognize', return_value=Recognition('', [], .001)), \
                patch.object(QApplication, 'clipboard') as clipboard:
            QTest.mousePress(c, Qt.LeftButton, Qt.ControlModifier, QPoint(20, 20))
            QTest.mouseRelease(c, Qt.LeftButton, Qt.ControlModifier, QPoint(130, 120))
            self.assertTrue(c.reader.active)
            QTest.keyClick(c.reader, Qt.Key_Escape)
            self.assertFalse(c.reader.active)
            self.assertTrue(self.overlay.toolbar.isVisible())
            self.assertEqual(c.tool, 'arrow')
            self.assertFalse(self.results)
            self.assertFalse(self.cancels)
            clipboard.return_value.setText.assert_not_called()
            clipboard.return_value.setImage.assert_not_called()
            c.reader.shutdown()

    def test_alt_f4_releases_pending_ocr_and_restores_controller_without_waiting(self):
        from snaptext.desktop import DesktopApp
        controller = DesktopApp(APP, enable_hotkeys=False, enable_tray=False)
        controller.home_was_visible = False
        o = self.make(ocr=True)
        controller.overlays = [o]
        o.cancelled.connect(controller.cancel_capture)
        ready, release = Event(), Event()

        def pending(_):
            ready.set()
            release.wait(3)
            return Recognition('discard', [], 0)

        with patch('snaptext.read_layer.recognize', side_effect=pending):
            c = self.select()
            job = c.reader.worker
            try:
                self.assertTrue(ready.wait(1))
                o.activateWindow()
                APP.processEvents()
                QTest.keyClick(c.reader, Qt.Key_F4, Qt.AltModifier)
                self.assertEqual(self.cancels, [True])
                self.assertEqual(controller.overlays, [])
                self.assertFalse(self.results)
                self.assertTrue(job.isInterruptionRequested())
                self.assertTrue(job.isRunning())
            finally:
                release.set()
                job.wait(3000)
                controller.shutdown()

    def test_controller_close_cannot_recursively_cancel(self):
        o = self.make()
        self.select()
        o.shutdown()
        o.close()
        self.assertFalse(self.cancels)

    def test_accidental_click_outside_selection_keeps_edits(self):
        o = self.make()
        c = self.select()
        self.arrow(c)
        doc = c.document
        QTest.mouseClick(o, Qt.LeftButton, pos=QPoint(20, 20))
        self.assertIs(c.document, doc)
        self.assertEqual(len(doc.marks), 1)
        self.assertTrue(o.toolbar.isVisible())

    def test_toolbar_pin_handoff_keeps_document_undoable(self):
        from snaptext.desktop import DesktopApp
        controller = DesktopApp(APP, enable_hotkeys=False, enable_tray=False)
        o = self.make()
        controller.overlays = [o]
        o.completed.connect(controller.capture_action)
        try:
            c = self.select()
            self.arrow(c)
            doc = c.document
            QTest.mouseClick(o.toolbar.actions['pin'], Qt.LeftButton)
            self.assertEqual(len(controller.pins), 1)
            self.assertIs(controller.pins[0].document, doc)
            self.assertFalse(controller.overlays)
            controller.pins[0].document.undo()
            self.assertEqual(doc.render(), doc.base)
            self.assertFalse(self.cancels)
        finally:
            controller.shutdown()

