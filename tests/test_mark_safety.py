"""Regression coverage for opaque redaction and erasing long annotations."""
import unittest

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtWidgets import QApplication

from snaptext.document import ImageDocument, Mark, ensure_paintable

APP = QApplication.instance() or QApplication([])


def sample():
    img = QImage(400, 140, QImage.Format_RGB32)
    img.fill(Qt.white)
    return img


def area(tool, x, y, x2, y2, **kwargs):
    return Mark(tool, [QPointF(x, y), QPointF(x2, y2)], **kwargs)


class MarkSafetyTests(unittest.TestCase):
    def test_indexed_and_mono_inputs_support_redaction_and_undo(self):
        for fmt in (QImage.Format_Indexed8, QImage.Format_Mono, QImage.Format_MonoLSB,
                    QImage.Format_Grayscale8, QImage.Format_Grayscale16):
            with self.subTest(fmt=fmt):
                src = sample().convertToFormat(fmt)
                src.setDevicePixelRatio(2)
                doc = ImageDocument(src)
                self.assertEqual(doc.base.devicePixelRatio(), 1)
                self.assertEqual(src.devicePixelRatio(), 2)
                self.assertEqual(src.format(), fmt)
                before = doc.render()
                doc.add(area('mask', 10, 10, 100, 50))
                self.assertEqual(doc.render().pixelColor(80, 25), QColor('#102432'))
                self.assertEqual(src.pixelColor(80, 25), QColor('white'))
                doc.undo()
                self.assertEqual(doc.render(), before)
                doc.redo()
                self.assertEqual(doc.render().pixelColor(80, 25), QColor('#102432'))

    def test_replacing_with_a_transparent_palette_image(self):
        src = QImage(40, 30, QImage.Format_Indexed8)
        src.setColorTable([QColor(70, 20, 120, 32).rgba(), QColor(0, 0, 0, 0).rgba()])
        src.fill(0)
        src.setPixel(1, 1, 1)
        doc = ImageDocument(sample())
        doc.replace(src)
        doc.add(area('mask', 16.1, 15.1, 5.9, 4.9, color='#00000000'))
        out = doc.render()
        self.assertEqual(out.pixelColor(1, 1).alpha(), 0)
        self.assertEqual(out.pixelColor(20, 16).alpha(), 32)
        for x in range(5, 17):
            for y in range(4, 16):
                self.assertEqual(out.pixelColor(x, y).getRgb(), (16, 36, 50, 255))
        doc.undo()
        self.assertEqual(doc.render().pixelColor(8, 10).alpha(), 32)
        doc.undo()
        self.assertEqual(doc.render(), sample())
        self.assertTrue(ensure_paintable(QImage()).isNull())

    def test_erase_closed_pen_at_midpoint_preserves_unrelated_mask(self):
        doc = ImageDocument(sample())
        doc.add(Mark('pen', [QPointF(5, 5), QPointF(300, 5), QPointF(300, 90),
                             QPointF(5, 90), QPointF(5, 5)]))
        doc.add(area('mask', 80, 20, 100, 65))
        doc.add(area('eraser', 145, 25, 165, 55))
        self.assertEqual(len(doc.past), 2)  # empty center must not invalidate history
        doc.add(area('eraser', 275, 30, 315, 50))
        self.assertEqual([m.tool for m in doc.marks], ['mask'])
        self.assertEqual(doc.render().pixelColor(300, 40), QColor('white'))
        doc.undo()
        self.assertEqual([m.tool for m in doc.marks], ['pen', 'mask'])

    def test_erase_long_text_away_from_origin(self):
        doc = ImageDocument(sample())
        doc.add(Mark('text', [QPointF(6, 10)], text='A long piece of text\nSecond line of text'))
        doc.add(area('eraser', 80, 23, 110, 60))
        self.assertFalse(doc.marks)

    def test_erase_touches_arrow_head_but_not_hollow_shapes(self):
        doc = ImageDocument(sample())
        doc.add(area('rect', 10, 10, 300, 110))
        doc.add(area('ellipse', 10, 10, 300, 110))
        doc.add(area('arrow', 20, 50, 200, 50, width=9))
        doc.add(area('eraser', 167, 60, 171, 62))
        self.assertEqual([m.tool for m in doc.marks], ['rect', 'ellipse'])


if __name__ == '__main__':
    unittest.main()
