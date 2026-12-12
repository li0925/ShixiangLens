import unittest
from PyQt5.QtCore import Qt, QPoint, QPointF, QRect
from PyQt5.QtGui import QImage
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPlainTextEdit

from test_snaptext import APP
from snaptext.desktop import DesktopApp
from snaptext.document import ImageDocument, Mark


def blank(w=330, h=180):
    image = QImage(w, h, QImage.Format_RGB32)
    image.fill(Qt.white)
    return image


class NewEditor(unittest.TestCase):
    def setUp(self):
        self.app = DesktopApp(APP, False, False)
        self.pin = self.app.add_pin(blank(), QPoint(50, 70))
        self.canvas = self.pin.canvas
        APP.processEvents()

    def tearDown(self):
        self.app.shutdown()
        APP.processEvents()

    def test_toolbar_never_resizes_or_moves_image(self):
        self.pin.set_compact(True)
        before = self.pin.geometry()
        self.pin.set_compact(False)
        APP.processEvents()
        self.assertEqual(self.pin.geometry(), before)
        self.assertTrue(self.pin.toolbar.isVisible())
        self.pin.hide()
        self.assertFalse(self.pin.toolbar.isVisible())

    def test_keyboard_draw_and_inline_text(self):
        c = self.canvas
        QTest.keyClick(c, Qt.Key_A)
        self.assertEqual(c.tool, 'arrow')
        QTest.mousePress(c, Qt.LeftButton, pos=QPoint(25, 30))
        QTest.mouseRelease(c, Qt.LeftButton, pos=QPoint(115, 120))
        self.assertEqual(self.pin.document.marks[0].tool, 'arrow')
        QTest.keyClick(c, Qt.Key_T)
        QTest.mouseClick(c, Qt.LeftButton, pos=QPoint(35, 40))
        edit = c.findChild(QPlainTextEdit, 'markText')
        self.assertTrue(edit.isVisible())
        QTest.keyClicks(edit, 'A R T')
        QTest.keyClick(edit, Qt.Key_Return)
        self.assertEqual(self.pin.document.marks[-1].text, 'A R T')
        QTest.keyClick(c, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(len(self.pin.document.marks), 1)

    def test_opaque_mask_and_cache_invalidation(self):
        d = self.pin.document
        d.add(Mark('mask', [QPointF(10,10), QPointF(100,120)]))
        self.assertNotEqual(d.render().pixelColor(45,60).name(), '#ffffff')
        d.undo()
        self.assertEqual(d.render(), blank())

    def test_pin_preserves_document_and_undo(self):
        d = ImageDocument(blank())
        d.add(Mark('rect', [QPointF(5,5), QPointF(30,40)]))
        self.assertTrue(hasattr(self.app,'paste_selection'))
        self.app.capture_action(d, QPoint(70,95), 'pin')
        pin = self.app.pins[-1]
        self.assertIs(pin.document,d)
        pin.undo()
        self.assertEqual(pin.document.render(), blank())

    def test_zoom_anchor(self):
        self.assertTrue(hasattr(self.pin, 'zoom_at'))
        local=QPoint(80,55)
        before=self.canvas.mapToGlobal(local)
        self.pin.zoom_at(local,1.25)
        after=self.canvas.mapToGlobal(QPoint(100,69))
        self.assertLessEqual((after-before).manhattanLength(),1)

    def test_dual_pin_comparison(self):
        self.assertTrue(hasattr(self.app, 'compare'))
        other = self.app.add_pin(blank())
        pair = self.app.compare(self.pin,other)
        self.assertTrue(pair.isVisible())
        self.assertEqual(pair.split, .5)
        pair.swap()
        pair.close()
        self.assertFalse(self.app.pairs)

    def test_access_to_core_actions(self):
        self.assertTrue(hasattr(self.app,'home_buttons'))
        self.assertEqual(len(self.app.home_buttons),3)
        self.assertTrue('Ctrl+Alt+O' in self.app.home_buttons['ocr_key'].text())
        self.assertEqual(self.app.prefs.data['capture_key'], 'F1')

