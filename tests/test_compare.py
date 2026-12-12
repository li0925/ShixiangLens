import unittest

from PyQt5.QtCore import Qt, QPoint, QPointF, pyqtSignal
from PyQt5.QtGui import QImage, QColor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget
from test_snaptext import APP
from snaptext.compare import PairWindow
from snaptext.document import ImageDocument, Mark


class SamplePin(QWidget):
    closed = pyqtSignal(object)

    def __init__(self, color, w=320, h=200):
        super().__init__()
        image = QImage(w, h, QImage.Format_RGB32)
        image.fill(QColor(color))
        self.document = ImageDocument(image)


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.first = SamplePin('red')
        self.second = SamplePin('blue')
        self.pair = PairWindow(self.first, self.second)
        self.pair.show()
        APP.processEvents()

    def tearDown(self):
        self.pair.close()
        APP.processEvents()

    def test_drag_and_swap_render_correct_pixels(self):
        pair = self.pair
        center = pair._viewport().center().toPoint()
        move = center + QPoint(70, 0)
        QTest.mousePress(pair, Qt.LeftButton, pos=center)
        QTest.mouseRelease(pair, Qt.LeftButton, pos=move)
        self.assertAlmostEqual(pair.split, move.x() / pair.width())
        rendered = pair.grab().toImage()
        self.assertEqual(rendered.pixelColor(center), QColor('red'))
        self.assertEqual(rendered.pixelColor(move + QPoint(30, 0)), QColor('blue'))
        pair.swap()
        self.assertEqual(pair.grab().toImage().pixelColor(center), QColor('blue'))
        QTest.keyClick(pair, Qt.Key_0)
        self.assertEqual(pair.split, .5)

    def test_linked_zoom_followed_by_pan(self):
        pair = self.pair
        ref = pair._viewport().center() + QPointF(-80, 30)
        before = pair._image_rect(pair.images[0])
        pair._zoom_at(ref, 2)
        for image in pair.images:
            after = pair._image_rect(image)
            self.assertAlmostEqual((ref.x() - after.x()) / after.width(),
                                   (ref.x() - before.x()) / before.width())
        old = pair.offset
        QTest.mousePress(pair, Qt.LeftButton, pos=ref.toPoint())
        QTest.mouseRelease(pair, Qt.LeftButton, pos=ref.toPoint()+QPoint(20, 20))
        self.assertEqual(pair.offset, old + QPointF(20,20))

    def test_mismatched_ratio_never_stretches(self):
        self.pair.close()
        self.second = SamplePin('blue', w=200, h=330)
        self.pair = PairWindow(self.first, self.second)
        self.pair.show()
        APP.processEvents()
        self.assertTrue(self.pair.mismatch)
        for image in self.pair.images:
            rect = self.pair._image_rect(image)
            self.assertAlmostEqual(rect.width() / rect.height(), image.width() / image.height())

    def test_edited_source_disposes_comparison(self):
        self.first.document.add(Mark('rect', [QPointF(10,10), QPointF(70,70)]))
        self.assertFalse(self.pair.isVisible())
        self.assertFalse(self.pair.images)

    def test_closed_source_disposes_comparison(self):
        self.second.closed.emit(self.second)
        self.assertFalse(self.pair.isVisible())
        self.assertFalse(self.pair.images)

