"""Interaction tests never use the system clipboard or real screen pixels."""
import threading
import unittest
from unittest.mock import patch, MagicMock

from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, QRect, QRectF, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtTest import QTest, QSignalSpy
from PyQt5.QtWidgets import QWidget

from test_snaptext import APP
from snaptext.ocr import Recognition
from snaptext.read_layer import ReadLayer


def fixture(texts=('A1', 'B1', 'A2', 'B2')):
    lines = []
    for i, text in enumerate(texts):
        x, y = 20 + 200 * (i % 2), 20 + (i // 2) * 50
        lines.append(([[x,y], [x+70,y], [x+70,y+24], [x,y+24]], text, .99))
    return Recognition('\n'.join(texts), lines, .1)


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.canvas = QWidget()
        self.canvas.resize(400, 160)
        self.canvas.show()
        self.layer = ReadLayer(self.canvas)
        self.image = QImage(400, 160, QImage.Format_RGB32)
        self.image.fill(Qt.white)
        self.clipboard = MagicMock()
        patcher = patch('snaptext.read_layer.QApplication.clipboard', return_value=self.clipboard)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        if self.canvas:
            self.layer.shutdown()
            self.canvas.close()
            self.canvas.deleteLater()
        APP.processEvents()

    def wait(self):
        for _ in range(300):
            APP.processEvents()
            if not self.layer.busy:
                return
            QTest.qWait(10)
        self.fail('worker timeout')

    def start(self):
        with patch('snaptext.read_layer.recognize', return_value=fixture()):
            self.layer.start(self.image)
            self.wait()

    def test_region_drag_click_copy_escape(self):
        self.start()
        layer = self.layer
        self.clipboard.setText.assert_not_called()
        self.assertEqual(layer.bar.grab().toImage().pixelColor(15, 2).alpha(), 255)
        copied = QSignalSpy(layer.copied)
        QTest.mousePress(layer, Qt.LeftButton, pos=QPoint(5, 5))
        QTest.mouseRelease(layer, Qt.LeftButton, pos=QPoint(100, 150))
        self.assertEqual(layer.selected_text(), "A1\nA2")
        QTest.mouseClick(layer, Qt.LeftButton, pos=QPoint(25, 25))
        self.assertEqual(layer.selected_text(), 'A2')
        QTest.keyClick(layer, Qt.Key_C, Qt.ControlModifier)
        self.clipboard.setText.assert_called_once_with('A2')
        self.assertEqual(copied[0][0], 'A2')
        QTest.keyClick(layer, Qt.Key_Escape)
        self.assertEqual(layer.selected_text(), '')
        self.assertFalse(layer.active)
        self.assertFalse(layer.bar.isVisible())

    def test_edited_line_and_cancel(self):
        self.start()
        layer = self.layer
        QTest.mouseDClick(layer, Qt.LeftButton, pos=QPoint(25, 25))
        self.assertTrue(layer.editor.isVisible())
        layer.editor.setText('修改一')
        QTest.keyClick(layer.editor, Qt.Key_Escape)
        self.assertTrue(layer.active)
        self.assertEqual(layer.lines[0][1], 'A1')
        QTest.mouseDClick(layer, Qt.LeftButton, pos=QPoint(25, 25))
        layer.editor.setText('修改二')
        QTest.keyClick(layer.editor, Qt.Key_Return)
        self.assertEqual(layer.lines[0][1], '修改二')
        self.assertIn('修改二', layer.selected_text())
        self.clipboard.setText.assert_not_called()

    def test_reading_modes_table_gaps_and_safe_spreadsheet_text(self):
        self.start()
        layer = self.layer
        self.assertEqual(layer.selected_text(), 'A1\nB1\nA2\nB2')
        layer.order_button.click()
        self.assertEqual(layer.selected_text(), 'A1\nA2\nB1\nB2')
        layer.order_button.click()
        self.assertEqual(layer.selected_text(), 'A1\tB1\nA2\tB2')
        layer.selected.remove(1)
        self.assertEqual(layer.selected_text(), 'A1\t\nA2\tB2')
        layer.lines[0] = (layer.boxes[0], '=A2', 1)
        self.assertTrue(layer.selected_text().startswith("'=A2"))
        layer.select_button.click()
        layer.select_button.click()
        self.assertFalse(layer.selected_text())
        layer.copy_text()
        self.clipboard.setText.assert_not_called()

    def test_ctrl_reselection_maps_zoom_and_padding(self):
        self.canvas.image_rect = lambda: QRectF(60, 15, 200, 80)
        self.start()
        with patch('snaptext.read_layer.recognize', return_value=fixture(('single',))) as read:
            QTest.mousePress(self.layer, Qt.LeftButton, Qt.ControlModifier, QPoint(100, 45))
            QTest.mouseRelease(self.layer, Qt.LeftButton, Qt.ControlModifier, QPoint(200, 80))
            self.wait()
        self.assertEqual(read.call_args.args[0].width(), 202 + 96)
        self.assertEqual(self.layer.boxes[0][0], [80 - 48 + 20, 60 - 48 + 20])
        self.assertEqual(self.layer.selected_text(), 'single')
        self.canvas.hide()
        self.assertFalse(self.layer.bar.isVisible())
        self.canvas.show()
        self.assertTrue(self.layer.bar.isVisible())

    def test_last_region_wins_and_document_change_invalidates(self):
        started, resume = threading.Event(), threading.Event()
        def run(image):
            started.set()
            resume.wait(2)
            return fixture((str(image.width()),))
        with patch('snaptext.read_layer.recognize', side_effect=run) as read:
            results = QSignalSpy(self.layer.recognized)
            self.layer.start(self.image)
            self.assertTrue(started.wait(1))
            self.layer.start(self.image, QRect(0,0,50,60))
            self.layer.start(self.image, QRect(0,0,90,100))
            resume.set()
            self.wait()
            self.assertEqual(read.call_count, 2)
            self.assertEqual(len(results), 1)
            self.assertEqual(self.layer.selected_text(), str(90+96))
            self.layer.stop()
            self.assertEqual(self.layer.lines, [])
            self.assertFalse(self.layer.result)
            self.layer.start(self.image)
            self.layer.stop()
            self.wait()
            self.assertEqual(len(results), 1)
            self.clipboard.setText.assert_not_called()

    def test_parent_can_die_before_inference(self):
        started, resume = threading.Event(), threading.Event()
        def read(image):
            started.set()
            resume.wait(2)
            return fixture()
        with patch('snaptext.read_layer.recognize', side_effect=read):
            self.layer.start(self.image)
            self.assertTrue(started.wait(1))
            job = self.layer.worker
            self.canvas.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            self.canvas = None
            resume.set()
            self.assertTrue(job.wait(3000))
            APP.processEvents()
        self.clipboard.setText.assert_not_called()

    def test_failure_never_copies(self):
        with patch('snaptext.read_layer.recognize', side_effect=ValueError('failed')):
            failed = QSignalSpy(self.layer.failed)
            self.layer.start(self.image)
            self.wait()
            self.assertEqual(failed[0][0], 'failed')
            self.layer.copy_text()
            self.clipboard.setText.assert_not_called()

