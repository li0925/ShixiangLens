"""Conflict recovery and background session persistence, without user pins."""
import ctypes
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PyQt5.QtCore import QPointF
from PyQt5.QtGui import QImage, QColor
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QApplication

from snaptext import hotkeys, session
from snaptext.document import ImageDocument, Mark

APP = QApplication.instance() or QApplication([])


class WindowsKeys:
    def __init__(self):
        self.active = {}
        self.calls = []
        self.errors = {}

    def RegisterHotKey(self, hwnd, key_id, flags, vk):
        self.calls.append(vk)
        self.assert_unique((flags, vk))
        if vk in self.errors:
            ctypes.set_last_error(self.errors[vk])
            return False
        self.active[key_id] = flags, vk
        return True

    def assert_unique(self, item):
        if item in self.active.values():
            raise AssertionError('A working key was registered twice')

    def UnregisterHotKey(self, hwnd, key_id):
        self.active.pop(key_id)
        return True


@unittest.skipUnless(os.name == 'nt', 'Windows shortcut registration')
class HotkeyTests(unittest.TestCase):
    def setUp(self):
        self.api = WindowsKeys()
        fake = patch.object(hotkeys, '_win_api', return_value=self.api)
        fake.start()
        self.addCleanup(fake.stop)

    def make(self, *keys):
        keys = hotkeys.Hotkeys(APP, [(k, k, lambda: None) for k in keys])
        self.addCleanup(keys.close)
        return keys

    def test_only_temporarily_occupied_keys_retry(self):
        self.api.errors = {0x70: 1409, 0x72: 5}
        keys = self.make('F1', 'F3', 'Ctrl+Alt+O')
        self.assertEqual(keys.failed, ['F1', 'F3'])
        self.assertIn('被占用', keys.error_text)
        self.assertIn('系统错误 5', keys.error_text)
        self.assertTrue(keys._timer.isActive())
        updates = QSignalSpy(keys.status_changed)
        self.api.errors.clear()
        keys._timer.start(1)
        self.assertTrue(updates.wait(1000))
        self.assertEqual(self.api.calls, [0x70, 0x72, ord('O'), 0x70])
        self.assertEqual(keys.failed, ['F3'])
        self.assertFalse(keys._timer.isActive())
        self.assertTrue(keys.retry())
        self.assertEqual(self.api.calls[-1], 0x72)
        self.assertEqual(keys.error_text, '')
        self.assertEqual(len(updates), 2)
        keys.close()
        self.assertFalse(self.api.active)
        self.assertFalse(keys.retry())

    def test_swap_reuses_windows_keys_and_failure_rolls_back(self):
        keys = self.make('F1', 'F3')
        a, b = list(keys.handlers)
        self.assertTrue(keys.rebind([('', 'F3', lambda: 'capture'), ('', 'F1', lambda: 'pin')]))
        self.assertEqual(self.api.calls, [0x70, 0x72])
        self.assertEqual(keys.handlers[b](), 'capture')
        self.assertEqual(keys.handlers[a](), 'pin')
        before = dict(self.api.active)
        self.api.errors[0x75] = 1409
        self.assertFalse(keys.rebind([('', 'F5', None), ('', 'F6', None)]))
        self.assertIn('保留', keys.error_text)
        self.assertEqual(self.api.active, before)
        self.assertEqual(keys.failed, [])
        self.assertEqual(keys.handlers[b](), 'capture')
        self.assertFalse(keys._timer.isActive())
        self.assertTrue(keys.rebind([('', 'F5', lambda: True)]))
        self.assertEqual(list(self.api.active.values()), [(0x4000, 0x74)])

    def test_invalid_sequences_and_duplicate(self):
        keys = self.make('Ctrl+O, Ctrl+P', 'bad', 'F25', 'Alt+F1', 'Alt+F1')
        self.assertEqual(self.api.calls, [0x70])
        self.assertEqual(len(keys.failed), 4)
        self.assertFalse(keys._timer.isActive())
        self.assertIn('重复', keys.error_text)

    def test_qt_mapping(self):
        for name, expected in [('Ctrl+Shift+X', (6, ord('X'))), ('Alt+Win+F24', (9, 0x87)),
                               ('Meta+Ctrl+Left', (10, 0x25)), ('Ctrl+Num+1', (2, 0x61)),
                               ('Print', (0, 0x2C)), ('Ctrl+PgDown', (2, 0x22))]:
            self.assertEqual(hotkeys._shortcut(name, self.api), expected)


class FakePin:
    def __init__(self):
        image = QImage(128, 60, QImage.Format_RGB32)
        image.fill(QColor('white'))
        self.document = ImageDocument(image)
        self.left = 1
        self.canvas = SimpleNamespace(zoom=1.2)
        self.group_name = '测试'
        self.visible = True

    def x(self): return self.left
    def y(self): return 23
    def windowOpacity(self): return 0.9
    def isVisible(self): return self.visible


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / 'session'
        self.folder.mkdir()
        self.store = session.SessionStore()
        self.addCleanup(self.store.flush)
        self.pin = FakePin()

    def read(self):
        self.store.flush()
        return json.loads((self.folder / 'session.json').read_text(encoding='utf-8'))

    def test_legacy_restore_move_delete_redact(self):
        legacy = self.folder / 'pin-0.png'
        self.assertTrue(self.pin.document.render().save(str(legacy)))
        self.store.restored(self.pin, legacy)
        keep = ['mine.png', 'pin-100.png', 'pin-A.png', 'lens-user.png', 'keep.txt']
        for name in keep:
            (self.folder / name).write_bytes(b'untouched')
        with patch.object(session, '_write_image', wraps=session._write_image) as encoder:
            self.store.save(self.folder, [self.pin])
            self.assertEqual(self.read()[0]['file'], legacy.name)
            self.pin.left, self.pin.visible = 125, False
            self.store.save(self.folder, [self.pin])
            row = self.read()[0]
            self.assertEqual((row['x'], row['visible'], row['zoom'], row['group']),
                             (125, False, 1.2, '测试'))
            self.assertEqual(encoder.call_count, 0)
            self.pin.document.add(Mark('mask', [QPointF(0, 0), QPointF(60, 10)]))
            self.store.save(self.folder, [self.pin])
            protected = self.folder / self.read()[0]['file']
            self.assertFalse(legacy.exists())
            self.assertEqual(QImage(str(protected)).pixelColor(4, 4).name(), '#102432')
            self.pin.left = 500
            self.store.save(self.folder, [self.pin])
            self.assertEqual(self.read()[0]['x'], 500)
            self.assertEqual(encoder.call_count, 1)
        self.store.save(self.folder, [])
        self.assertEqual(self.read(), [])
        self.assertFalse(protected.exists())
        for name in keep:
            self.assertEqual((self.folder / name).read_bytes(), b'untouched')

    def test_async_coalescing_and_immutable_pixels(self):
        gate = Event()
        started = Event()
        background = []
        original = session._write_image

        def pause(path, image, marks):
            started.set()
            if not gate.wait(3):
                raise RuntimeError('worker timeout')
            background.append((get_ident(), image.pixelColor(0, 0).name()))
            original(path, image, marks)

        with patch.object(session, '_write_image', side_effect=pause):
            self.store.save(self.folder, [self.pin])
            try:
                self.assertTrue(started.wait(1))
                for i, color in enumerate(('red', 'green', 'blue')):
                    self.pin.document.base.fill(QColor(color))
                    self.pin.left = 30 + i
                    self.store.save(self.folder, [self.pin])
            finally:
                gate.set()
            record = self.read()[0]
        self.assertEqual([color for _, color in background], ['#ffffff', '#0000ff'])
        self.assertNotIn(get_ident(), [thread for thread, _ in background])
        self.assertEqual(record['x'], 32)
        self.assertEqual(len(list(self.folder.glob('*.png'))), 1)
        self.assertEqual(QImage(str(self.folder / record['file'])).pixelColor(0, 0).name(), '#0000ff')

    def test_failure_does_not_publish_partial_session(self):
        self.store.save(self.folder, [self.pin])
        old = self.read()
        errors = QSignalSpy(self.store.failed)
        self.pin.document.rotate()
        original = session._atomic_write

        def fail_manifest(path, encode):
            if path.name == 'session.json':
                raise OSError('test disk full')
            return original(path, encode)

        with patch.object(session, '_atomic_write', side_effect=fail_manifest):
            self.store.save(self.folder, [self.pin])
            self.assertEqual(self.read(), old)
        QTest.qWait(15)
        self.assertIn('test disk full', errors[0][0])
        self.assertEqual([p.name for p in self.folder.glob('*.png')], [old[0]['file']])
        self.store.save(self.folder, [self.pin])
        self.assertNotEqual(self.read(), old)

    def test_cap_and_no_reencode_on_remove(self):
        many = [FakePin() for _ in range(31)]
        self.store.save(self.folder, many)
        before = self.read()
        self.assertEqual(len(before), 30)
        with patch.object(session, '_write_image', wraps=session._write_image) as encoder:
            self.store.save(self.folder, many[1:])
            after = self.read()
            self.assertEqual(after[:-1], before[1:])
            self.assertEqual(encoder.call_count, 1)
        self.assertFalse((self.folder / before[0]['file']).exists())


if __name__ == '__main__':
    unittest.main()
