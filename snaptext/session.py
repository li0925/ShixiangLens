"""Incremental, serialized session writes. Only composed PNGs persist to disk."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import re
from threading import Lock
from uuid import uuid4
from weakref import WeakKeyDictionary

from PyQt5.QtCore import QIODevice, QObject, QPointF, QSaveFile, pyqtSignal
from PyQt5.QtGui import QImage

from .document import draw_mark


# Only remove names used by our own 4.x / 5.x writers, never paths from JSON.
_MANAGED = re.compile(r'(?:pin-(?:[0-9]|[12][0-9])\.(?:png|tmp)|lens-[0-9a-f]{32}\.png)')


def _atomic_write(path, encode):
    if path.is_symlink():
        raise OSError('备份路径不可为链接')
    target = QSaveFile(str(path))
    if not target.open(QIODevice.WriteOnly):
        raise OSError(target.errorString())
    try:
        if not encode(target):
            raise OSError('写入失败 ' + path.name)
    except Exception:
        target.cancelWriting()
        raise
    if not target.commit():
        raise OSError(target.errorString())


def _write_image(path, pixels, marks):
    # A separate QImage wrapper detaches on first write, never mutating the UI.
    image = QImage(pixels)
    for mark in marks:
        draw_mark(image, mark)
    _atomic_write(path, lambda out: image.save(out, 'PNG'))


def _write_session(folder, frames):
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink():
        raise OSError('备份目录不可为链接')
    records = []
    created = []
    keep = set()
    try:
        for record, pixels, marks in frames:
            path = folder / record['file']
            if path.is_symlink():
                raise OSError('贴图备份不可为链接')
            if not path.is_file():
                _write_image(path, pixels, marks)
                created.append(path)
            records.append(record)
            keep.add(path.name)
        payload = json.dumps(records, ensure_ascii=False).encode('utf-8')
        _atomic_write(folder / 'session.json', lambda out: out.write(payload) == len(payload))
    except Exception:
        # The previous manifest remains valid, even if the disk filled up.
        for path in created:
            path.unlink(missing_ok=True)
        raise
    # Publish the new manifest first. A crash between commits can leave files
    # behind, so repeat this exact-name cleanup on the next successful backup.
    for path in folder.iterdir():
        if (path.name not in keep and _MANAGED.fullmatch(path.name)
                and not path.is_symlink() and path.is_file()):
            path.unlink(missing_ok=True)


class _Revision:
    """Each base replacement or annotation change gets a new immutable filename."""
    def __init__(self, doc):
        self.key = doc.base.cacheKey()
        self.path = None
        doc.changed.connect(self.invalidate)

    def invalidate(self):
        self.path = None


class SessionStore(QObject):
    failed = pyqtSignal(str)

    def __init__(self, owner=None):
        super().__init__(owner)
        self._revisions = WeakKeyDictionary()
        self._lock = Lock()
        self._pending = {}
        self._executor = None
        self._running = False

    def _revision(self, doc):
        state = self._revisions.get(doc)
        if state is None:
            state = self._revisions[doc] = _Revision(doc)
        elif state.key != doc.base.cacheKey():  # e.g. an animated frame
            state.key = doc.base.cacheKey()
            state.invalidate()
        return state

    def restored(self, pin, path):
        """Called after loading a valid PNG. Reuse it on the first move."""
        path = Path(path)
        if path.suffix == '.png' and _MANAGED.fullmatch(path.name):
            self._revision(pin.document).path = path

    def _snapshot(self, folder, pin):
        doc = pin.document
        state = self._revision(doc)
        if state.path is None or state.path.parent != folder:
            state.path = folder / ('lens-' + uuid4().hex + '.png')
        record = dict(file=state.path.name, x=pin.x(), y=pin.y(), zoom=pin.canvas.zoom,
                      opacity=pin.windowOpacity(), group=pin.group_name, visible=pin.isVisible())
        # The cache can be cold for a hidden pin. Avoid doing a full render in
        # the event loop. No QWidget, QObject or mutable marks cross threads.
        if doc._cache is not None:
            return record, QImage(doc._cache), ()
        marks = tuple(replace(m, points=[QPointF(p) for p in m.points]) for m in doc.marks)
        return record, QImage(doc.base), marks

    def save(self, folder, pins):
        """Capture UI state and coalesce rapid updates while a write is running."""
        folder = Path(folder)
        frames = [self._snapshot(folder, pin) for pin in pins[:30]]
        with self._lock:
            self._pending[folder] = frames
            if self._running:
                return
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='LensSession')
            self._running = True
            self._executor.submit(self._drain)

    def _drain(self):
        while True:
            with self._lock:
                if not self._pending:
                    self._running = False
                    return
                folder, frames = self._pending.popitem()
            try:
                _write_session(folder, frames)
            except Exception as exc:
                self.failed.emit(str(exc))

    def flush(self):
        """Wait for the active job and the most recent queued session on exit."""
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = None

