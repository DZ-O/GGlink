import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from gglink import file_tree, wire
from gglink.file_drop import FileDrop, move_exclusive
from gglink.peer import Peer


def until(condition):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(.01)
    raise AssertionError('等待拖放状态超时')


class Node:
    def __init__(self, path, system):
        self.peer = Peer(path, self.message, self.link, self.content,
                         port=0, discover=False, host='127.0.0.1', file_drag=True)
        self.peer.os = system
        self.drop = FileDrop(self.peer)
        self.peer.start()

    def message(self, message):
        self.drop.remote(message)

    def link(self, online):
        if not online:
            self.drop.reset()

    def content(self, sock, request):
        self.drop.serve(sock, request)

    def close(self):
        self.peer.close()
        self.drop.close()


class FileDropTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = Node(self.root / 'mac', 'Darwin')
        self.addCleanup(self.source.close)
        self.target = Node(self.root / 'win', 'Windows')
        self.addCleanup(self.target.close)
        for local, other in ((self.source, self.target), (self.target, self.source)):
            remote = other.peer.describe()
            local.peer.remember(remote, ('127.0.0.1', remote['port']))
        until(lambda: self.source.peer.file_drag and self.target.peer.file_drag)
        self.destination = self.root / '目标'
        self.destination.mkdir()

    def test_only_committed_offer_is_available(self):
        path = self.root / '样本.txt'
        path.write_bytes(b'GGlink')

        def request(token):
            with self.target.peer.connect_content() as sock:
                wire.send(sock, {'drag': True, 'id': token, 'tree': True})
                return wire.receive(sock)

        token = self.source.drop.offer([path])
        self.assertTrue(token)
        self.assertEqual(request(token), {'ok': False})
        self.assertTrue(self.source.drop.commit(token))
        self.source.drop.discard(token)
        self.assertEqual(request(token), {'ok': False})

        token = self.source.drop.offer([path])
        self.assertTrue(self.source.drop.commit(token))
        self.assertFalse(self.target.drop.receive(token, self.destination, expected_link=object()))
        self.assertTrue(self.target.drop.receive(token, self.destination, expected_link=self.target.peer.link))
        until(lambda: self.source.drop.state()['notice'] == '对方已接收拖放文件。')
        self.assertEqual((self.destination / path.name).read_bytes(), b'GGlink')
        self.assertEqual(request(token), {'ok': False})

    def test_folder_and_file_copy_keeps_existing_and_concurrent_entries(self):
        folder = self.root / '演示'
        folder.mkdir()
        (folder / '空目录').mkdir()
        (folder / '内层.txt').write_bytes(b'inside')
        path = self.root / '样本.txt'
        path.write_bytes(b'new')
        (self.destination / folder.name).mkdir()
        (self.destination / folder.name / '原稿.txt').write_bytes(b'old-folder')

        def collide(source, target):
            if target.name == path.name:
                target.write_bytes(b'other-app')
            move_exclusive(source, target)

        with patch('gglink.file_drop.move_exclusive', side_effect=collide):
            token = self.target.drop.offer([folder, path])
            self.assertTrue(self.target.drop.commit(token))
            self.assertTrue(self.source.drop.receive(token, self.destination))
            until(lambda: self.target.drop.state()['notice'] == '对方已接收拖放文件。')
        self.assertEqual((self.destination / folder.name / '原稿.txt').read_bytes(), b'old-folder')
        self.assertTrue((self.destination / '演示 (1)' / '空目录').is_dir())
        self.assertEqual((self.destination / '演示 (1)' / '内层.txt').read_bytes(), b'inside')
        self.assertEqual((self.destination / path.name).read_bytes(), b'other-app')
        self.assertEqual((self.destination / '样本 (2).txt').read_bytes(), b'new')
        self.assertFalse(list(self.destination.glob('.gglink-*')))

    def test_cancel_removes_staging_and_keeps_destination(self):
        source = self.root / '样本.txt'
        source.write_bytes(b'g' * 512_000)
        existing = self.destination / source.name
        existing.write_bytes(b'existing')
        sending = threading.Event()
        resume = threading.Event()
        original_send = file_tree.send_bytes

        def paused(sock, origin, size, check, advance=None):
            block = origin.read(4096)
            sock.sendall(block)
            advance(len(block))
            sending.set()
            if resume.wait(4):
                original_send(sock, origin, size - len(block), check, advance)

        with patch.object(file_tree, 'send_bytes', side_effect=paused):
            try:
                token = self.source.drop.offer([source])
                self.assertTrue(self.source.drop.commit(token))
                self.assertTrue(self.target.drop.receive(token, self.destination))
                self.assertTrue(sending.wait(4))
                self.assertTrue(self.target.drop.cancel())
                until(lambda: self.source.drop.state()['notice'] == '对方已取消文件拖放。')
            finally:
                resume.set()
            until(lambda: not self.target.drop.worker.is_alive())
        self.assertEqual(list(self.destination.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b'existing')

    def test_changed_source_is_refused(self):
        source = self.root / '样本.txt'
        source.write_bytes(b'original')
        token = self.source.drop.offer([source])
        source.write_bytes(b'changed after offer')
        self.assertTrue(self.source.drop.commit(token))
        self.assertTrue(self.target.drop.receive(token, self.destination))
        until(lambda: not self.target.drop.worker.is_alive())
        self.assertIn('失败', self.target.drop.state()['notice'])
        self.assertEqual(list(self.destination.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
