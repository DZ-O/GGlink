import io
import os
import stat
import struct
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from gglink import clipboard_history
from gglink.clipboard_history import ClipboardHistory


class ClipboardHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.history = ClipboardHistory(self.directory)

    def test_disabled_by_default_without_creating_files(self):
        self.assertEqual(self.history.state(), {'enabled': False, 'count': 0})
        self.assertFalse(self.history.record('text', b'ignored'))
        self.assertEqual(self.history.entries(), [])
        self.assertIsNone(self.history.get(1))
        self.history.clear()
        self.history.set_enabled(False)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_persists_settings_and_records_and_ignores_files(self):
        self.history.set_enabled(True)
        text = '第一行\n 第二行'.encode()
        link = b'https://example.test/path?a=1'
        for kind, data in (('text', text), ('text', link)):
            self.assertTrue(self.history.record(kind, data))
        self.assertFalse(self.history.record('files', b'local paths'))
        self.assertFalse(self.history.record('folders', b'local paths'))
        self.history.set_enabled(False)
        self.assertFalse(self.history.record('text', b'ignored'))

        reopened = ClipboardHistory(self.directory)
        self.assertEqual(reopened.state(), {'enabled': False, 'count': 2})
        first, second = reopened.entries()
        self.assertEqual(set(first), {'id', 'kind', 'label', 'recorded_at', 'thumbnail'})
        self.assertEqual((first['kind'], first['label']), ('link', link.decode()))
        self.assertEqual((second['kind'], second['label']), ('text', '第一行 第二行'))
        self.assertIsNone(first['thumbnail'])
        self.assertEqual(reopened.get(first['id']), ('text', link))
        self.assertEqual(reopened.get(second['id']), ('text', text))

    def test_duplicate_moves_to_front_with_same_identifier(self):
        self.history.set_enabled(True)
        self.history.record('text', b'one')
        first_id = self.history.entries()[0]['id']
        self.history.record('text', b'two')
        self.history.record('text', b'one')
        self.assertEqual([entry['label'] for entry in self.history.entries()], ['one', 'two'])
        self.assertEqual(self.history.entries()[0]['id'], first_id)
        self.assertEqual(self.history.state()['count'], 2)

    def test_eviction_keeps_most_recent_content_within_limits(self):
        self.history.set_enabled(True)
        with patch.object(clipboard_history, 'MAX_ENTRIES', 3), patch.object(clipboard_history, 'MAX_BYTES', 16):
            for text in (b'01', b'02', b'03', b'04'):
                self.assertTrue(self.history.record('text', text))
            self.assertEqual([entry['label'] for entry in self.history.entries()], ['04', '03', '02'])
            self.assertTrue(self.history.record('text', b'datadatadata123'))
            self.assertFalse(self.history.record('text', b'oversized content'))
            self.assertEqual([entry['label'] for entry in self.history.entries()], ['datadatadata123'])

    def test_image_preview_preserves_original_and_limits_decode(self):
        from PIL import Image

        image = io.BytesIO()
        with Image.new('RGB', (640, 320), (52, 69, 86)) as original:
            original.save(image, format='PNG')
        data = image.getvalue()
        self.history.set_enabled(True)
        self.assertTrue(self.history.record('image', data))
        entry = self.history.entries()[0]
        self.assertEqual(entry['kind'], 'image')
        with Image.open(io.BytesIO(entry['thumbnail'])) as preview:
            self.assertEqual(preview.size, (128, 64))
            self.assertEqual(preview.getpixel((20, 20)), (52, 69, 86, 255))
        self.assertEqual(self.history.get(entry['id']), ('image', data))

        oversized = clipboard_history.PNG_HEADER + struct.pack('>II', 8192, 8192) + b'0' * 20
        with patch('PIL.Image.open') as open_image:
            self.assertTrue(self.history.record('image', oversized))
            self.assertTrue(self.history.record('image', b'not a PNG'))
        open_image.assert_not_called()
        for entry in self.history.entries()[:2]:
            self.assertIsNone(entry['thumbnail'])

    def test_clear_deletes_items_without_reusing_identifiers(self):
        data = b'content used only as an isolated clear test fixture'
        self.history.set_enabled(True)
        self.history.record('text', data)
        entry_id = self.history.entries()[0]['id']
        self.assertIn(data, self.history.path.read_bytes())

        self.history.clear()
        self.assertNotIn(data, self.history.path.read_bytes())
        reopened = ClipboardHistory(self.directory)
        self.assertEqual(reopened.state(), {'enabled': True, 'count': 0})
        self.assertEqual(reopened.entries(), [])
        self.assertIsNone(reopened.get(entry_id))
        self.assertTrue(reopened.record('text', data))
        self.assertNotEqual(reopened.entries()[0]['id'], entry_id)

    def test_clear_and_disabling_cancel_in_flight_records(self):
        self.history.set_enabled(True)
        for action in (self.history.clear, lambda: self.history.set_enabled(False)):
            entered = threading.Event()
            resume = threading.Event()

            def slow_thumbnail(_data):
                entered.set()
                self.assertTrue(resume.wait(3))

            with ThreadPoolExecutor(max_workers=1) as worker, patch.object(
                    clipboard_history, '_image_thumbnail', slow_thumbnail):
                result = worker.submit(self.history.record, 'image', b'original content')
                try:
                    self.assertTrue(entered.wait(3))
                    action()
                finally:
                    resume.set()
                self.assertFalse(result.result(timeout=3))
            self.assertEqual(self.history.entries(), [])

    def test_corrupt_store_keeps_status_available(self):
        self.history.directory.mkdir()
        self.history.path.write_bytes(b'invalid database')
        reopened = ClipboardHistory(self.directory)
        self.assertEqual(reopened.state(), {'enabled': False, 'count': 0})
        self.assertFalse(reopened.record('text', b'ignored'))
        with self.assertRaisesRegex(OSError, '无法访问本机剪贴板历史'):
            reopened.set_enabled(True)

    @unittest.skipIf(os.name == 'nt', 'Windows 使用目录继承的访问控制。')
    def test_storage_is_private_and_does_not_follow_symlinks(self):
        self.history.set_enabled(True)
        self.assertEqual(stat.S_IMODE(self.history.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.history.path.stat().st_mode), 0o600)
        foreign = self.directory / 'outside.sqlite3'
        foreign.write_bytes(b'outside contents')
        self.history.path.unlink()
        self.history.path.symlink_to(foreign)
        with self.assertRaisesRegex(OSError, '无法访问本机剪贴板历史'):
            self.history.set_enabled(True)
        self.assertEqual(foreign.read_bytes(), b'outside contents')


if __name__ == '__main__':
    unittest.main()
