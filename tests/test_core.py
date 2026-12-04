import hashlib
import io
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from gglink import file_tree, wire
from gglink.__main__ import App
from gglink.clipboard import Clipboard, portable_name
from gglink.input import Input
from gglink.layout import Layout, Rect
from gglink.network import lan_candidate, mac_interface_addresses
from gglink.peer import PAIR_UNFINISHED, Peer


def until(condition, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(.018)
    raise AssertionError('等待测试条件超时')


class DesktopStub:
    def __init__(self, system):
        self.system = system
        self.events = []
        self.version = 0
        self.item = None
        self.pastes = 0

    def rect(self):
        return Rect(0, 0, 1000, 750)

    def inject(self, *event):
        self.events.append(event)

    def release_cursor(self, _point):
        self.events.append(('show',))

    def capture_cursor(self, _point, _side):
        self.events.append(('hide',))
        return True

    def clip_sequence(self):
        return self.version

    def clip_read(self):
        return self.item

    def clip_write(self, kind, data):
        self.item = kind, data
        self.version += 1

    def foreground(self):
        return 1

    def can_paste_files(self):
        return True

    def paste(self):
        self.pastes += 1


class Node:
    def __init__(self, path, system):
        self.desktop = DesktopStub(system)
        self.clipboard = Clipboard(self.desktop)
        self.peer = Peer(path, self.message, self.link, self.clipboard.serve,
                         port=0, discover=False, host='127.0.0.1')
        self.peer.os = system
        self.clipboard.peer = self.peer
        self.input = Input(self.desktop, self.peer, self.clipboard.request_paste)
        self.peer.start()
        self.worker = self.peer.spawn(self.clipboard.poll)

    def message(self, item):
        if item['type'] in ('clipboard', 'clipboard-clear'):
            self.clipboard.remote(item)
        else:
            self.input.remote(item)

    def link(self, online):
        self.clipboard.linked(online)
        self.input.set_active(online)

    def close(self):
        self.peer.close()
        self.clipboard.close()
        self.worker.join(1)


class LayoutTests(unittest.TestCase):
    def test_offset_round_trip_and_contact_segment(self):
        layout = Layout('right', .25)
        self.assertIsNone(layout.cross(.10))
        self.assertEqual(layout.cross(.75), .5)
        self.assertEqual(layout.relative(False).cross(.5), .75)
        self.assertEqual(Rect(-100, -50, 100, 101).point('right', .5), (-1, 0))

    def test_portable_file_names(self):
        self.assertEqual(portable_name('../A:B', 0), '.._A_B')
        self.assertEqual(portable_name('CON.txt', 0), '_CON.txt')


class AppPairTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.destination = self.root / '目标'
        self.destination.mkdir()
        self.mac = self.start_app('mac', 'Darwin')
        self.win = self.start_app('win', 'Windows')
        for app, other in ((self.mac, self.win), (self.win, self.mac)):
            record = other.peer.describe()
            app.peer.remember(record, ('127.0.0.1', record['port']))
        until(lambda: self.mac.input.active and self.win.input.active)

    def start_app(self, name, system):
        native = DesktopStub(system)
        native.active = native.ready = True
        native.selected = '1'
        native.item = ('text', b'clipboard')
        native.start = lambda *_: None
        native.refresh = native.close = lambda: None
        native.drop_directory = lambda point: self.destination if point[0] > 30 else None
        app = App(native, self.root / name, port=0, discover=False, file_drag=True)
        self.addCleanup(app.close)
        app.peer.host = '127.0.0.1'
        app.peer.os = system
        app.start()
        return app

    def test_file_manager_drag_copies_after_release_without_changing_clipboard(self):
        mac, win = self.mac, self.win
        source_file = self.root / '中文样本.txt'
        source_file.write_bytes(b'gglink drag')
        mac.set_layout('right', 0)
        until(lambda: win.peer.config.get('layout') == mac.peer.config.get('layout'))
        until(lambda: time.monotonic() >= max(mac.input.block_until, win.input.block_until))
        mac.input.local('button', 'left', True)
        mac.input.local('move', 980, 375, 12, 0)
        self.assertTrue(mac.input.start_file_drag([str(source_file)]))
        until(lambda: mac.input.mode == 'out' and win.input.incoming_file_drag())
        self.assertFalse((self.destination / source_file.name).exists())
        mac.input.local('move', 999, 375, 45, 0)
        self.assertTrue(mac.input.local('button', 'left', False))
        until(lambda: mac.file_drop.state()['notice'] == '对方已接收拖放文件。')
        self.assertEqual((self.destination / source_file.name).read_bytes(), source_file.read_bytes())
        self.assertEqual((mac.input.mode, win.input.mode), ('local', 'local'))
        self.assertEqual((mac.native.version, win.native.version), (0, 0))

    def test_clipboard_history_is_opt_in_and_replay_is_local(self):
        mac, win = self.mac, self.win
        mac.native.clip_write('text', b'before history')
        until(lambda: win.native.item == ('text', b'before history'))
        self.assertEqual((mac.history_entries(), win.history_entries()), ([], []))
        for app in (mac, win):
            app.command({'action': 'clipboard-history-enable', 'enabled': True})

        mac.native.clip_write('text', b'saved text')
        until(lambda: win.native.item == ('text', b'saved text') and
              all(len(app.history_entries()) == 1 for app in (mac, win)))
        url = b'https://example.invalid/guide'
        win.native.clip_write('text', url)
        until(lambda: mac.native.item == ('text', url) and
              all(len(app.history_entries()) == 2 for app in (mac, win)))
        records = mac.history_entries()
        self.assertEqual([entry['kind'] for entry in records], ['link', 'text'])
        saved_id = records[1]['id']
        mac.command({'action': 'clipboard-history-restore', 'id': saved_id})
        self.assertEqual(mac.native.item, ('text', b'saved text'))
        # 等待两轮剪贴板轮询，确保恢复动作未被识别为新的跨端复制。
        time.sleep(.40)
        self.assertEqual(win.native.item, ('text', url))
        self.assertEqual(mac.history_entries()[0]['id'], records[0]['id'])

        mac.command({'action': 'clipboard-history-enable', 'enabled': False})
        self.assertEqual(len(mac.history_entries()), 2)
        win.native.clip_write('text', b'after turning history off')
        until(lambda: mac.native.item == ('text', b'after turning history off') and len(win.history_entries()) == 3)
        self.assertEqual(len(mac.history_entries()), 2)
        mac.command({'action': 'clipboard-history-clear'})
        self.assertEqual(mac.history_entries(), [])
        self.assertEqual(mac.native.item, ('text', b'after turning history off'))
        self.assertEqual(len(win.history_entries()), 3)
        with self.assertRaisesRegex(ValueError, '已不存在'):
            mac.command({'action': 'clipboard-history-restore', 'id': saved_id})


class FolderSourceTests(unittest.TestCase):
    def test_path_and_descriptor_with_distinct_ctime_can_read_unchanged_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '样本.txt'
            path.write_bytes(b'GGlink')
            expected = file_tree.selection_stat(path)
            fstat = file_tree.os.fstat

            def descriptor_stat(fd):
                info = fstat(fd)
                keys = ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns')
                return SimpleNamespace(**{key: getattr(info, key) for key in keys}, st_ctime_ns=info.st_ctime_ns + 1)

            # Windows 可能为路径和已打开的文件分别报告创建时间与变更时间。
            with patch.object(file_tree.os, 'fstat', side_effect=descriptor_stat):
                with file_tree.open_source(path, expected) as contents:
                    self.assertEqual(contents.read(), b'GGlink')


class NetworkTests(unittest.TestCase):
    def test_mac_manual_pairing_uses_active_ethernet_address(self):
        adapters = ('utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500\n'
                    '\tinet 198.18.0.1 --> 198.18.0.1 netmask 0xffffffff\n'
                    'en4: flags=8822<BROADCAST,SMART,SIMPLEX,MULTICAST> mtu 1500\n'
                    '\tinet 10.83.4.12 netmask 0xffffff00\n'
                    'en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n'
                    '\tinet 10.84.3.4 netmask 0xffffff00 broadcast 10.84.3.255\n')
        self.assertEqual(lan_candidate(mac_interface_addresses(adapters)), '10.84.3.4')
        self.assertEqual(lan_candidate(['198.18.0.1', '127.0.0.1']), '')


class PeerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.mac = Node(root / 'mac', 'Darwin')
        self.addCleanup(self.mac.close)
        self.win = Node(root / 'win', 'Windows')
        self.addCleanup(self.win.close)

    def pair(self):
        self.mac.peer.pair('127.0.0.1', self.win.peer.port, self.win.peer.id)
        until(lambda: self.mac.peer.pending and self.win.peer.pending)
        self.assertEqual(self.mac.peer.pending['code'], self.win.peer.pending['code'])
        self.mac.peer.approval(True)
        time.sleep(.12)
        self.assertFalse(self.mac.peer.link)
        self.assertFalse(self.win.peer.link)
        self.win.peer.approval(True)
        until(lambda: self.mac.input.active and self.win.input.active)

    def test_trust_rejects_other_fingerprint(self):
        with self.assertRaisesRegex(ValueError, '设备身份'):
            self.mac.peer.identity.connect(('127.0.0.1', self.win.peer.port), 'pair', '0' * 64)
        self.assertFalse(self.win.peer.pending)

    def test_pair_input_takeback_and_reconnect(self):
        self.win.peer.error = PAIR_UNFINISHED
        self.pair()
        self.assertEqual(self.win.peer.error, '')
        time.sleep(.24)
        side = self.mac.input.layout().side
        if side == 'right':
            self.mac.input.local('move', 990, 375, 1, 0)
            self.assertTrue(self.mac.input.local('move', 999, 375, 9, 0))
        else:
            self.mac.input.local('move', 9, 375, -1, 0)
            self.assertTrue(self.mac.input.local('move', 0, 375, -9, 0))
        until(lambda: self.win.input.mode == 'in')
        for key, down in (('cmd', True), ('shift', True), ('C', True),
                          ('C', False), ('shift', False), ('cmd', False)):
            self.mac.input.local('key', key, down)
        until(lambda: ('key', 'cmd', False) in self.win.desktop.events)
        self.assertIn(('key', 'shift', True), self.win.desktop.events)
        self.assertNotIn(('key', 'ctrl', True), self.win.desktop.events)
        self.win.desktop.events.clear()
        self.mac.input.local('key', 'cmd', True)
        self.mac.input.local('key', 'C', True)
        until(lambda: ('key', 'C', True) in self.win.desktop.events)
        self.assertIn(('key', 'ctrl', True), self.win.desktop.events)
        self.win.input.local('button', 'left', True)
        until(lambda: self.mac.input.mode == 'local')
        self.assertIn(('key', 'C', False), self.win.desktop.events)
        self.assertIn(('key', 'ctrl', False), self.win.desktop.events)
        self.win.peer.set_available(False)
        until(lambda: not self.mac.peer.link)
        self.win.peer.set_available(True)
        until(lambda: self.mac.peer.link and self.win.peer.link)

    def test_bidirectional_text_image_and_on_paste_file_stream(self):
        self.pair()
        for index, (source, target) in enumerate(((self.mac, self.win), (self.win, self.mac))):
            text = f'方向 {index} https://example.test'.encode()
            source.desktop.clip_write('text', text)
            until(lambda: target.desktop.item == ('text', text))
            buffer = io.BytesIO()
            Image.new('RGB', (20 + index, 16), 'orange').save(buffer, 'PNG')
            image = buffer.getvalue()
            source.desktop.clip_write('image', image)
            until(lambda: target.desktop.item == ('image', image))
            data = bytes(range(256)) * 16384
            file = Path(self.temp.name) / f'{index}-样本.bin'
            second = Path(self.temp.name) / f'{index}-空白.txt'
            file.write_bytes(data)
            second.touch()
            files = [str(file)] if index == 0 else [str(file), str(second)]
            source.desktop.clip_write('files', files)
            until(lambda: bool(target.clipboard.offer and target.clipboard.offer['kind'] == 'files'))
            self.assertIsNone(target.clipboard.progress)
            self.assertEqual(target.desktop.item, ('image', image))
            self.assertTrue(target.clipboard.request_paste())
            until(lambda: target.desktop.pastes == 1)
            self.assertEqual(len(target.desktop.item[1]), len(files))
            received = Path(target.desktop.item[1][0])
            self.assertEqual(hashlib.sha256(received.read_bytes()).digest(), hashlib.sha256(data).digest())
            if index == 1:
                self.assertEqual(Path(target.desktop.item[1][1]).read_bytes(), b'')

    def test_bidirectional_folder_and_file_selection_transfers_only_on_paste(self):
        self.pair()
        for source, target in ((self.mac, self.win), (self.win, self.mac)):
            with self.subTest(source=source.desktop.system, target=target.desktop.system):
                sample = Path(self.temp.name) / f'样本-{source.desktop.system}'
                folder = sample / '资料'
                nested = folder / '第二层' / '第三层'
                nested.mkdir(parents=True)
                (nested / '空的子目录').mkdir()
                payload = bytes(range(256)) * 2049
                (nested / '内容.bin').write_bytes(payload)
                (folder / '空白.txt').touch()
                standalone = sample / '备注.txt'
                standalone.write_bytes('单独复制的备注'.encode())
                empty = sample / '空目录'
                empty.mkdir()

                before = target.desktop.item
                with patch.object(target.peer, 'connect_content', wraps=target.peer.connect_content) as connect:
                    source.desktop.clip_write('files', [str(folder), str(standalone), str(empty)])
                    until(lambda: bool(target.clipboard.offer and target.clipboard.offer['kind'] == 'folders'))
                    with target.clipboard.lock:
                        connect.assert_not_called()
                        self.assertIsNone(target.clipboard.progress)
                        self.assertIsNone(target.clipboard.transfer)
                        self.assertEqual(target.desktop.item, before)
                        self.assertEqual(target.desktop.pastes, 0)

                    shortcut = 'ctrl' if target.desktop.system == 'Windows' else 'cmd'
                    target.input.local('key', shortcut, True)
                    self.assertTrue(target.input.local('key', 'V', True))
                    self.assertTrue(target.input.local('key', 'V', False))
                    target.input.local('key', shortcut, False)
                    until(lambda: target.desktop.pastes == 1 and target.clipboard.progress is None)
                    self.assertGreater(connect.call_count, 0)

                kind, outputs = target.desktop.item
                self.assertEqual(kind, 'files')
                received_folder, received_file, received_empty = map(Path, outputs)
                self.assertEqual((received_folder.name, received_file.name, received_empty.name),
                                 ('资料', '备注.txt', '空目录'))
                self.assertEqual(received_file.read_bytes(), standalone.read_bytes())
                self.assertEqual(list(received_empty.iterdir()), [])
                received_nested = received_folder / '第二层' / '第三层'
                self.assertEqual((received_nested / '内容.bin').read_bytes(), payload)
                self.assertEqual(list((received_nested / '空的子目录').iterdir()), [])
                self.assertEqual((received_folder / '空白.txt').read_bytes(), b'')

    def test_legacy_handshake_keeps_ordinary_file_wire_format(self):
        current, legacy = sorted((self.mac, self.win), key=lambda node: node.peer.id)
        send_frame = wire.send

        def send_legacy_ready(sock, message):
            if message.get('type') == 'ready' and sock.getsockname()[1] == legacy.peer.port:
                message = {key: value for key, value in message.items() if key != 'clipboard_folders'}
            send_frame(sock, message)

        # 控制连接由设备标识较小的一端发起，旧版握手从监听端发出。
        with patch.object(wire, 'send', side_effect=send_legacy_ready):
            self.pair()
        self.assertFalse(current.peer.clipboard_folders)
        self.assertTrue(legacy.peer.clipboard_folders)

        folder = Path(self.temp.name) / '目录'
        folder.mkdir()
        file = Path(self.temp.name) / '单文件.txt'
        data = '普通文件'.encode()
        file.write_bytes(data)

        with patch.object(current.peer, 'send', wraps=current.peer.send) as send:
            current.desktop.clip_write('files', [str(file)])
            until(lambda: bool(legacy.clipboard.offer and legacy.clipboard.offer['kind'] == 'files'))
            send.assert_any_call({'type': 'clipboard', 'id': legacy.clipboard.offer['id'], 'kind': 'files',
                                  'files': [{'name': file.name, 'size': len(data)}]})
            send.reset_mock()

            current.desktop.clip_write('files', [str(folder)])
            until(lambda: legacy.clipboard.offer is None)
            send.assert_called_once_with({'type': 'clipboard-clear'})

        current.desktop.clip_write('files', [str(file)])
        until(lambda: bool(legacy.clipboard.offer and legacy.clipboard.offer['kind'] == 'files'))
        self.assertTrue(legacy.clipboard.request_paste())
        until(lambda: legacy.desktop.pastes == 1 and legacy.clipboard.progress is None)
        kind, outputs = legacy.desktop.item
        self.assertEqual(kind, 'files')
        self.assertEqual(Path(outputs[0]).read_bytes(), data)

    def test_changed_source_leaves_no_partial_folder_and_recopy_succeeds(self):
        self.pair()
        folder = Path(self.temp.name) / '源目录'
        folder.mkdir()
        (folder / 'a.txt').write_bytes(b'first')
        changed = folder / 'z.txt'
        changed.write_bytes(b'old')
        source, target = self.mac, self.win
        original_clipboard = target.desktop.item

        source.desktop.clip_write('files', [str(folder)])
        until(lambda: bool(target.clipboard.offer and target.clipboard.offer['kind'] == 'folders'))
        original_id = target.clipboard.offer['id']
        send_bytes = source.clipboard.send_bytes

        def change_during_transfer(sock, origin, remaining, link):
            send_bytes(sock, origin, remaining, link)
            changed.write_bytes(b'updated content')

        with patch.object(source.clipboard, 'send_bytes', side_effect=change_during_transfer) as send:
            self.assertTrue(target.clipboard.request_paste())
            until(lambda: target.clipboard.transfer and not target.clipboard.transfer.is_alive())
            send.assert_called_once()
        self.assertEqual(changed.read_bytes(), b'updated content')
        self.assertEqual(target.desktop.pastes, 0)
        self.assertEqual(target.desktop.item, original_clipboard)
        self.assertEqual(list(Path(target.clipboard.cache.name).iterdir()), [])

        source.desktop.clip_write('files', [str(folder)])
        until(lambda: bool(target.clipboard.offer and target.clipboard.offer['id'] != original_id))
        self.assertTrue(target.clipboard.request_paste())
        until(lambda: target.desktop.pastes == 1 and target.clipboard.progress is None)
        kind, outputs = target.desktop.item
        self.assertEqual(kind, 'files')
        received, = map(Path, outputs)
        self.assertEqual((received / 'a.txt').read_bytes(), b'first')
        self.assertEqual((received / 'z.txt').read_bytes(), b'updated content')


if __name__ == '__main__':
    unittest.main()
