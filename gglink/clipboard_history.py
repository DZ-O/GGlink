import hashlib
import io
import os
import sqlite3
import stat
import struct
import threading
import time
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit


MAX_ENTRIES = 20
MAX_BYTES = 64 * 1024 * 1024
MAX_PREVIEW_BYTES = 16 * 1024 * 1024
MAX_PREVIEW_PIXELS = 12_000_000
MAX_PREVIEW_EDGE = 8192
PNG_HEADER = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
STORE_ERROR = '无法访问本机剪贴板历史。'


def _text_item(data):
    kind = 'text'
    if len(data) <= 8192:
        candidate = data.decode('utf-8', errors='replace').strip()
        if candidate.lower().startswith(('https://', 'http://')) and all(
                char.isprintable() and not char.isspace() for char in candidate):
            try:
                if urlsplit(candidate).hostname:
                    kind = 'link'
            except ValueError:
                pass
    preview = data[:512].decode('utf-8', errors='replace')
    preview = ''.join(' ' if char.isspace() else char for char in preview
                      if char.isspace() or unicodedata.category(char) not in ('Cc', 'Cf'))
    preview = ' '.join(preview.split())
    if len(preview) > 72 or len(data) > 512:
        preview = preview[:72].rstrip() + '…'
    return kind, preview or '空白文本'


def _image_thumbnail(data):
    if not 33 <= len(data) <= MAX_PREVIEW_BYTES or not data.startswith(PNG_HEADER):
        return None
    width, height = struct.unpack_from('>II', data, 16)
    if (not 1 <= width <= MAX_PREVIEW_EDGE or not 1 <= height <= MAX_PREVIEW_EDGE
            or width * height > MAX_PREVIEW_PIXELS):
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=('PNG',)) as image:
            image.thumbnail((128, 128))
            preview = image.convert('RGBA')
            preview.info.clear()
            result = io.BytesIO()
            preview.save(result, format='PNG')
            return result.getvalue()
    except (OSError, ValueError, SyntaxError, EOFError, struct.error,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None


def _restrict_path(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or (not directory and info.st_nlink != 1)
            or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
        raise OSError(STORE_ERROR)
    if os.name != 'nt':
        if info.st_uid != os.getuid():
            raise OSError(STORE_ERROR)
        mode = 0o700 if directory else 0o600
        if stat.S_IMODE(info.st_mode) != mode:
            path.chmod(mode)


class ClipboardHistory:
    def __init__(self, directory):
        self.directory = Path(directory).absolute() / 'clipboard-history'
        self.path = self.directory / 'history.sqlite3'
        self._lock = threading.Lock()
        self._status = (False, 0, 0)
        try:
            with self._database() as db:
                self._status = self._read_status(db)
        except (OSError, sqlite3.Error):
            pass

    @contextmanager
    def _database(self, create=False):
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _restrict_path(self.directory, directory=True)
        if create:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        _restrict_path(self.path)
        with closing(sqlite3.connect(f'{self.path.as_uri()}?mode=rw', uri=True, timeout=.5)) as db:
            yield db

    @staticmethod
    def _read_status(db):
        row = db.execute('''
            SELECT enabled, (SELECT COUNT(*) FROM entries), generation FROM settings WHERE id = 1
        ''').fetchone()
        if row is None:
            raise sqlite3.DatabaseError('剪贴板历史设置缺失。')
        enabled, count, generation = row
        return bool(enabled), count, generation

    @contextmanager
    def _write(self, create=False):
        with self._lock, self._database(create) as db:
            with db:
                # 删除时覆盖空闲页，并在提交时回收磁盘空间。
                db.execute('PRAGMA secure_delete = ON')
                if create:
                    db.execute('PRAGMA auto_vacuum = FULL')
                db.execute('BEGIN IMMEDIATE')
                if create:
                    db.execute('''
                        CREATE TABLE IF NOT EXISTS settings (
                            id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL,
                            generation INTEGER NOT NULL
                        )
                    ''')
                    db.execute('''
                        CREATE TABLE IF NOT EXISTS entries (
                            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, digest BLOB NOT NULL,
                            size INTEGER NOT NULL, label TEXT NOT NULL, recorded_at REAL NOT NULL,
                            sequence INTEGER NOT NULL, thumbnail BLOB, data BLOB NOT NULL, UNIQUE (kind, digest)
                        )
                    ''')
                    db.execute('INSERT OR IGNORE INTO settings VALUES (1, 0, 0)')
                yield db
                status = self._read_status(db)
            self._status = status

    def state(self):
        enabled, count, _generation = self._status
        return {'enabled': enabled, 'count': count}

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('剪贴板历史开关无效。')
        try:
            with self._write(create=enabled) as db:
                db.execute('UPDATE settings SET enabled = ?, generation = generation + 1 WHERE enabled != ?',
                           (enabled, enabled))
        except FileNotFoundError as exc:
            if enabled:
                raise OSError(STORE_ERROR) from exc
        except (OSError, sqlite3.Error) as exc:
            raise OSError(STORE_ERROR) from exc

    def record(self, kind, data):
        enabled, _count, generation = self._status
        if not enabled or kind not in ('text', 'image') or not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
            return False
        if kind == 'image':
            label = '图片'
            thumbnail = _image_thumbnail(data)
        else:
            kind, label = _text_item(data)
            thumbnail = None
        digest = hashlib.sha256(data).digest()
        size = len(data) + (len(thumbnail) if thumbnail else 0)
        if size > MAX_BYTES:
            return False
        try:
            with self._write() as db:
                # 清空或切换开关后，丢弃正在准备写入的旧内容。
                if db.execute('SELECT enabled, generation FROM settings WHERE id = 1').fetchone() != (1, generation):
                    return False
                (sequence,) = db.execute('SELECT COALESCE(MAX(sequence), 0) + 1 FROM entries').fetchone()
                recorded_at = time.time()
                changed = db.execute('''
                    UPDATE entries SET recorded_at = ?, sequence = ? WHERE kind = ? AND digest = ?
                ''', (recorded_at, sequence, kind, digest))
                if not changed.rowcount:
                    db.execute('''
                        INSERT INTO entries (kind, digest, data, label, thumbnail, size, recorded_at, sequence)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (kind, digest, data, label, thumbnail, size, recorded_at, sequence))
                used_bytes = 0
                for index, (old_id, old_size) in enumerate(db.execute('SELECT id, size FROM entries ORDER BY sequence DESC')):
                    used_bytes += old_size
                    if index >= MAX_ENTRIES or used_bytes > MAX_BYTES:
                        db.execute('DELETE FROM entries WHERE sequence <= (SELECT sequence FROM entries WHERE id = ?)',
                                   (old_id,))
                        break
        except (OSError, sqlite3.Error):
            return False
        return True

    def entries(self):
        try:
            with self._database() as db:
                db.row_factory = sqlite3.Row
                rows = db.execute('SELECT id, kind, label, recorded_at, thumbnail FROM entries ORDER BY sequence DESC')
                return [dict(row) for row in rows]
        except FileNotFoundError:
            return []
        except (OSError, sqlite3.Error) as exc:
            raise OSError(STORE_ERROR) from exc

    def get(self, entry_id):
        if type(entry_id) is not int or not 0 < entry_id < 2 ** 63:
            return None
        try:
            with self._database() as db:
                row = db.execute('SELECT kind, data FROM entries WHERE id = ?', (entry_id,)).fetchone()
                if row:
                    kind, data = row
                    return ('image' if kind == 'image' else 'text'), data
                return None
        except FileNotFoundError:
            return None
        except (OSError, sqlite3.Error) as exc:
            raise OSError(STORE_ERROR) from exc

    def clear(self):
        try:
            with self._write() as db:
                db.execute('UPDATE settings SET generation = generation + 1')
                db.execute('DELETE FROM entries')
        except FileNotFoundError:
            pass
        except (OSError, sqlite3.Error) as exc:
            raise OSError(STORE_ERROR) from exc
