"""Windows global shortcuts, with transactional changes and conflict recovery."""
import ctypes
from ctypes import wintypes
from itertools import cycle
import re
import sys

from PyQt5.QtCore import QObject, Qt, QAbstractNativeEventFilter, QTimer, pyqtSignal
from PyQt5.QtGui import QKeySequence


_OCCUPIED = 1409  # ERROR_HOTKEY_ALREADY_REGISTERED
_NO_REPEAT = 0x4000
_RETRY_MS = (2000, 5000, 15000, 25000)
# IDs must be distinct even for multiple controllers on one Qt event thread.
_IDS = cycle(range(0x5310, 0xC000))
_LIVE_IDS = set()
_SPECIAL = {
    Qt.Key_Backspace: 0x08, Qt.Key_Tab: 0x09, Qt.Key_Backtab: 0x09,
    Qt.Key_Return: 0x0D, Qt.Key_Enter: 0x0D, Qt.Key_Pause: 0x13,
    Qt.Key_Escape: 0x1B, Qt.Key_Space: 0x20, Qt.Key_PageUp: 0x21,
    Qt.Key_PageDown: 0x22, Qt.Key_End: 0x23, Qt.Key_Home: 0x24,
    Qt.Key_Left: 0x25, Qt.Key_Up: 0x26, Qt.Key_Right: 0x27, Qt.Key_Down: 0x28,
    Qt.Key_Print: 0x2C, Qt.Key_Insert: 0x2D, Qt.Key_Delete: 0x2E
}
_KEYPAD = {ord(ch): vk for ch, vk in zip('*+-./', (0x6A, 0x6B, 0x6D, 0x6E, 0x6F))}


def _shortcut(name, user32):
    """Convert a single Qt key combination to (MOD_*, virtual key)."""
    if not isinstance(name, str):
        raise ValueError('快捷键无效')
    sequence = QKeySequence(re.sub(r'\bwin(?:dows)?\+', 'Meta+', name, flags=re.I))
    if sequence.count() != 1 or not sequence.toString():
        raise ValueError('请输入单组快捷键')
    code = int(sequence[0])
    basic = code & ~int(Qt.KeyboardModifierMask)
    mods = sum(native for qt, native in (
        (Qt.ALT, 1), (Qt.CTRL, 2), (Qt.SHIFT, 4), (Qt.META, 8)) if code & int(qt))
    if code & int(Qt.KeypadModifier):
        vk = (0x60 + basic - ord('0') if ord('0') <= basic <= ord('9')
              else _KEYPAD.get(basic))
    elif Qt.Key_F1 <= basic <= Qt.Key_F24:
        vk = 0x70 + basic - Qt.Key_F1
    elif basic in _SPECIAL:
        vk = _SPECIAL[basic]
        if basic == Qt.Key_Backtab:
            mods |= 4
    elif ord('A') <= basic <= ord('Z') or ord('0') <= basic <= ord('9'):
        vk = basic
    elif 0x21 <= basic <= 0x7E:
        # Resolve punctuation against the current keyboard layout.
        scan = user32.VkKeyScanW(chr(basic))
        if scan == -1:
            raise ValueError('当前键盘布局不支持')
        mods |= (4 if scan & 0x100 else 0) | (2 if scan & 0x200 else 0) | (1 if scan & 0x400 else 0)
        vk = scan & 0xFF
    else:
        vk = None
    if not vk:
        raise ValueError('不支持此按键')
    if not (mods & 11) and 0x20 <= basic <= 0x7E:
        raise ValueError('普通字符请搭配 Ctrl、Alt 或 Win')
    return mods, int(vk)


def _win_api():
    if sys.platform != 'win32':
        return None
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    api.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    api.VkKeyScanW.argtypes = (wintypes.WCHAR,)
    api.VkKeyScanW.restype = ctypes.c_short
    return api


class _NativeFilter(QAbstractNativeEventFilter):
    def __init__(self, handlers):
        super().__init__()
        self.handlers = handlers

    def nativeEventFilter(self, event_type, message):
        if event_type in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam in self.handlers:
                self.handlers[msg.wParam]()
                return True, 0
        return False, 0


class Hotkeys(QObject):
    status_changed = pyqtSignal()

    def __init__(self, app, handlers):
        super().__init__()
        self.app = app
        self.user32 = _win_api()
        self.handlers = {}
        self.failed = []
        self.error_text = ''
        self._closed = False
        self._bindings = {}
        self._errors = {}
        self._retry_step = 0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._auto_retry)
        self._filter = _NativeFilter(self.handlers)
        if self.user32:
            app.installNativeEventFilter(self._filter)
        self._apply(handlers, atomic=False)

    def _register(self, combo):
        key_id = next(i for i in _IDS if i not in _LIVE_IDS)
        mods, vk = combo
        ctypes.set_last_error(0)
        if self.user32.RegisterHotKey(None, key_id, mods | _NO_REPEAT, vk):
            _LIVE_IDS.add(key_id)
            return key_id, 0
        return None, ctypes.get_last_error()

    def _release(self, key_id):
        self.user32.UnregisterHotKey(None, key_id)
        _LIVE_IDS.discard(key_id)

    @staticmethod
    def _describe(errors, automatic=True):
        lines = []
        for name, (reason, _, _) in errors.items():
            if reason == _OCCUPIED:
                reason = '被占用' + ('，将自动重试' if automatic else '')
            elif isinstance(reason, int):
                reason = f'注册失败（系统错误 {reason}）'
            lines.append(f'{name} {reason}')
        return '\n'.join(lines)

    def _refresh(self):
        self.failed = list(self._errors)
        self.error_text = self._describe(self._errors)
        if any(reason == _OCCUPIED for reason, _, _ in self._errors.values()):
            self._timer.start(_RETRY_MS[self._retry_step])
            self._retry_step = min(self._retry_step + 1, len(_RETRY_MS)-1)
        else:
            self._timer.stop()
            self._retry_step = 0

    def _apply(self, handlers, atomic):
        if self._closed:
            return False
        proposed, callbacks, errors = {}, {}, {}
        seen = set()
        for _, name, callback in handlers:
            try:
                if not self.user32:
                    raise ValueError('仅支持 Windows 系统热键')
                combo = _shortcut(name, self.user32)
                if combo in seen:
                    raise ValueError('与另一项重复')
            except ValueError as exc:
                errors[str(name)] = (str(exc), None, None)
                continue
            seen.add(combo)
            key_id = self._bindings.get(combo)
            if key_id is None:
                key_id, reason = self._register(combo)
                if key_id is None:
                    errors[name] = (reason, combo, callback)
                    continue
            proposed[combo] = key_id
            callbacks[key_id] = callback

        if errors and atomic:
            # Only roll back *new* reservations. Never drop a working old key.
            for combo in proposed.keys() - self._bindings.keys():
                self._release(proposed[combo])
            self.error_text = '改键未生效，已保留原设置\n' + self._describe(errors, False)
            self.status_changed.emit()
            return False

        for combo in self._bindings.keys() - proposed.keys():
            self._release(self._bindings[combo])
        self._bindings = proposed
        self.handlers.clear()
        self.handlers.update(callbacks)
        self._errors = errors
        self._retry_step = 0
        self._refresh()
        self.status_changed.emit()
        return not errors

    def rebind(self, handlers):
        """Swap callbacks on already held keys and reserve all new keys first."""
        return self._apply(handlers, atomic=True)

    def retry(self):
        """Retry failed registrations only, leaving working keys untouched."""
        self._retry_step = 0
        return self._retry(automatic=False)

    def _auto_retry(self):
        self._retry(automatic=True)

    def _retry(self, automatic):
        if self._closed:
            return False
        before = self.error_text
        for name, (reason, combo, callback) in list(self._errors.items()):
            if combo is None or (automatic and reason != _OCCUPIED):
                continue
            key_id, reason = self._register(combo)
            if key_id is None:
                self._errors[name] = (reason, combo, callback)
            else:
                self._bindings[combo] = key_id
                self.handlers[key_id] = callback
                del self._errors[name]
        self._refresh()
        if not automatic or before != self.error_text:
            self.status_changed.emit()
        return not self.failed

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        if self.user32:
            self.app.removeNativeEventFilter(self._filter)
            for key_id in self.handlers:
                self._release(key_id)
        self.handlers.clear()
        self._bindings.clear()
        self._errors.clear()

