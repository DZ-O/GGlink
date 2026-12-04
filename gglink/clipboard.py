import os
import shutil
import stat
import tempfile
import threading
import uuid
from pathlib import Path

from . import file_tree, wire
from .file_tree import portable_name
from .peer import PROTOCOL_ERRORS


MAX_INLINE_CONTENT = 40 * 1024 * 1024
FOLDER_UPGRADE_NOTICE = '对方版本暂不支持文件夹，请升级两台设备上的 GGlink 后重试。'


class Clipboard:
    def __init__(self, native, on_shared=None):
        self.native = native
        self.on_shared = on_shared
        self.peer = None
        self.lock = threading.RLock()
        self.sequence = None
        self.source = None
        self.preparation = None
        self.offer = None
        self.received_inline_id = None
        self.clear_on_reconnect = False
        self.progress = None
        self.notice = ''
        self.closed = threading.Event()
        self.cache = tempfile.TemporaryDirectory(prefix='gglink-')
        self.transfer = None
        self.sending_files = 0

    def linked(self, online):
        shared = None
        with self.lock:
            current = self.native.clip_sequence()
            if self.sequence != current:
                self.source = None
                self.offer = None
            self.sequence = current
            if not online and self.progress is not None:
                self.notice = '连接已断开，重连后可以重新粘贴。'
            if online and self.source:
                shared = self.publish(self.source)
            elif online and self.clear_on_reconnect:
                self.peer.send({'type': 'clipboard-clear'})
        self.remember_shared(shared)

    def forget(self):
        with self.lock:
            self.source = None
            self.preparation = None
            self.offer = None
            self.received_inline_id = None
            self.clear_on_reconnect = False
            self.notice = ''

    def restore_local(self, kind, data):
        if kind not in ('text', 'image') or not isinstance(data, bytes) or not 0 < len(data) <= MAX_INLINE_CONTENT:
            raise ValueError('剪贴板历史内容无效。')
        with self.lock:
            if self.progress is not None or self.sending_files:
                raise RuntimeError('剪贴板正在传输文件，请等传输结束后再恢复历史记录。')
            before = self.native.clip_sequence()
            written = False
            try:
                self.native.clip_write(kind, data)
                written = True
            finally:
                current = self.native.clip_sequence()
                # 原生写入失败时也可能已清空剪贴板，避免将部分写入发布给对方。
                if written or current != before:
                    self.sequence = current
                    retire_offer = self.source is not None or self.preparation is not None
                    self.source = None
                    self.preparation = None
                    self.offer = None
                    self.notice = ''
                    if retire_offer:
                        # 控制消息没有送达确认，重连时再发一次撤销。
                        self.clear_on_reconnect = True
                        if self.peer is not None:
                            self.peer.send({'type': 'clipboard-clear'})

    def remember_shared(self, item):
        if item and self.on_shared is not None:
            try:
                self.on_shared(*item)
            except Exception:
                # 历史记录失败不影响剪贴板共享。
                pass

    def publish(self, payload):
        if payload['kind'] == 'folders':
            if not getattr(self.peer, 'clipboard_folders', False):
                self.notice = FOLDER_UPGRADE_NOTICE
                self.peer.send({'type': 'clipboard-clear'})
                return
            if self.notice == FOLDER_UPGRADE_NOTICE:
                self.notice = ''
        queued = self.peer.send({'type': 'clipboard', 'id': payload['id'], 'kind': payload['kind'],
                                 'files': payload.get('files', [])})
        if not queued:
            return
        self.clear_on_reconnect = False
        if payload['kind'] in ('text', 'image') and not payload.get('published'):
            payload['published'] = True
            return payload['kind'], payload['data']

    def poll(self):
        while not self.closed.wait(.18):
            if not self.peer.link or not self.peer.available:
                continue
            try:
                with self.lock:
                    current = self.native.clip_sequence()
                    if self.sequence == current:
                        continue
                    item = self.native.clip_read()
                    if current != self.native.clip_sequence():
                        continue
                    self.sequence = current
                    self.source = None
                    self.offer = None
                    self.preparation = preparation = object()
                    if self.progress is None:
                        self.notice = ''
                notice = ''
                try:
                    payload = self.prepare(item)
                except file_tree.InvalidSelection as exc:
                    payload, notice = None, str(exc)
                except OSError:
                    payload, notice = None, '无法读取复制内容，请检查源文件后重新复制。'
                shared = None
                with self.lock:
                    if self.preparation is not preparation:
                        continue
                    self.preparation = None
                    if self.closed.is_set() or self.sequence != current or self.native.clip_sequence() != current:
                        continue
                    self.source = payload
                    if notice:
                        self.notice = notice
                    if payload:
                        shared = self.publish(payload)
                    else:
                        self.peer.send({'type': 'clipboard-clear'})
                self.remember_shared(shared)
            except (OSError, RuntimeError, ValueError):
                continue

    def prepare(self, item):
        if not item:
            return None
        kind, data = item
        token = uuid.uuid4().hex
        if kind in ('text', 'image'):
            if not data or len(data) > MAX_INLINE_CONTENT:
                return None
            return {'id': token, 'kind': kind, 'data': data}
        if kind != 'files' or not data:
            return None
        if len(data) > file_tree.MAX_SELECTION:
            raise file_tree.InvalidSelection(f'一次最多复制 {file_tree.MAX_SELECTION} 个文件或文件夹，请分批复制。')
        paths = [Path(item) for item in data]
        snapshots = [(path, path.lstat()) for path in paths]
        if any(stat.S_ISDIR(info.st_mode) for _, info in snapshots):
            files, entries, snapshots = file_tree.scan(snapshots)
            return {'id': token, 'kind': 'folders', 'files': files, 'entries': entries, 'paths': snapshots}
        if any(not stat.S_ISREG(info.st_mode) for _, info in snapshots):
            raise file_tree.InvalidSelection('请选择普通文件或文件夹，请勿复制符号链接。')
        files = [{'name': path.name, 'size': info.st_size} for path, info in snapshots]
        return {'id': token, 'kind': kind, 'files': files, 'paths': snapshots}

    def remote(self, message):
        with self.lock:
            if message['type'] == 'clipboard-clear':
                self.offer = None
                return
            kind, token = message['kind'], message['id']
            if (kind not in ('text', 'image', 'files', 'folders') or not isinstance(token, str)
                    or len(bytes.fromhex(token)) != 16):
                raise ValueError('剪贴板类型无效')
            files = message.get('files', [])
            if kind in ('files', 'folders'):
                if not isinstance(files, list) or not 1 <= len(files) <= file_tree.MAX_SELECTION:
                    raise ValueError('文件数量无效')
                if not all(file_tree.valid_file(item) for item in files):
                    raise ValueError('剪贴板文件信息无效')
            if kind == 'folders':
                if (not getattr(self.peer, 'clipboard_folders', False)
                        or not all(item['name'] and type(item.get('directory')) is bool for item in files)
                        or not any(item['directory'] for item in files)
                        or sum(item['size'] for item in files) >= file_tree.MAX_FILE_SIZE):
                    raise ValueError('剪贴板文件夹信息无效')
            current = self.native.clip_sequence()
            if self.sequence != current:
                return
            if self.offer and self.offer['id'] == token and self.offer['sequence'] == current:
                return
            offer = {'id': token, 'kind': kind, 'files': files, 'sequence': current}
            self.offer = offer
            if kind == 'files':
                self.notice = f'收到 {len(files)} 个文件。在目标文件夹按粘贴开始传输。'
            elif kind == 'folders':
                self.notice = f'收到 {len(files)} 个文件或文件夹。在目标文件夹按粘贴开始传输。'
            else:
                self.peer.spawn(self.fetch_inline, offer)

    def request_paste(self):
        with self.lock:
            offer = self.offer
            if (not offer or offer['kind'] not in ('files', 'folders') or not self.peer.link or not self.peer.available
                    or self.native.clip_sequence() != offer['sequence'] or not self.native.can_paste_files()):
                return False
            if self.transfer and self.transfer.is_alive():
                return True
            self.progress = {'done': 0, 'total': sum(item['size'] for item in offer['files'])}
            self.notice = ('正在接收剪贴板文件夹。' if offer['kind'] == 'folders' else '正在接收剪贴板文件。')
            foreground = self.native.foreground()
            self.transfer = self.peer.spawn(self.fetch_files, offer, foreground)
            return True

    def serve(self, sock, request):
        with self.lock:
            source = self.source
            link = self.peer.link
            if not source or request.get('id') != source['id'] or not self.peer.available:
                source = None
            sending_files = source is not None and source['kind'] in ('files', 'folders')
            if sending_files:
                self.sending_files += 1
        if source is None:
            wire.send(sock, {'ok': False})
        elif sending_files:
            try:
                self.serve_files(sock, request, source, link)
            finally:
                with self.lock:
                    self.sending_files -= 1
        elif request.get('tree') is True:
            wire.send(sock, {'ok': False})
        else:
            data = source['data']
            wire.send(sock, {'ok': True, 'size': len(data)})
            sock.sendall(data)

    def serve_files(self, sock, request, source, link):
        if source['kind'] == 'folders':
            if request.get('tree') is True and getattr(self.peer, 'clipboard_folders', False):
                self.serve_tree(sock, source, link)
            else:
                wire.send(sock, {'ok': False})
            return
        if request.get('tree') is True:
            wire.send(sock, {'ok': False})
            return
        index = request.get('index')
        if type(index) is not int or not 0 <= index < len(source['paths']):
            wire.send(sock, {'ok': False})
            return
        path, expected = source['paths'][index]
        with path.open('rb') as origin:
            actual = os.fstat(origin.fileno())
            if (actual.st_ino, actual.st_dev, actual.st_size, actual.st_mtime_ns) != (
                    expected.st_ino, expected.st_dev, expected.st_size, expected.st_mtime_ns):
                wire.send(sock, {'ok': False})
                return
            wire.send(sock, {'ok': True, 'size': actual.st_size})
            self.send_bytes(sock, origin, actual.st_size, link)

    def check_connection(self, link):
        if self.closed.is_set() or not self.peer.available or not link or self.peer.link is not link:
            raise ConnectionError('共享已暂停')

    def send_bytes(self, sock, origin, remaining, link):
        file_tree.send_bytes(sock, origin, remaining, lambda: self.check_connection(link))

    def serve_tree(self, sock, source, link):
        def check():
            self.check_connection(link)
            if self.source is not source:
                raise ValueError('剪贴板源已更新')

        file_tree.send_tree(sock, source['entries'], source['paths'], check,
                            lambda sock, origin, size: self.send_bytes(sock, origin, size, link))

    def fetch_inline(self, offer):
        try:
            with self.peer.connect_content() as sock:
                wire.send(sock, {'id': offer['id']})
                reply = wire.receive(sock)
                size = reply.get('size')
                if reply.get('ok') is not True or type(size) is not int or not 0 < size <= MAX_INLINE_CONTENT:
                    return
                data = wire.recv_exact(sock, size)
            shared = None
            with self.lock:
                if (self.offer is offer and self.peer.available and self.peer.link
                        and self.native.clip_sequence() == offer['sequence']):
                    self.native.clip_write(offer['kind'], data)
                    self.sequence = self.native.clip_sequence()
                    self.notice = '剪贴板已同步。'
                    self.offer = None
                    if self.received_inline_id != offer['id']:
                        self.received_inline_id = offer['id']
                        shared = offer['kind'], data
            self.remember_shared(shared)
        except PROTOCOL_ERRORS:
            pass

    def fetch_files(self, offer, foreground):
        path = Path(self.cache.name) / uuid.uuid4().hex
        link = self.peer.link
        keep = False
        try:
            path.mkdir()
            outputs = (self.fetch_tree(path, offer, link) if offer['kind'] == 'folders'
                       else self.fetch_regular_files(path, offer, link))
            with self.lock:
                self.check_connection(link)
                if self.offer is not offer or self.native.clip_sequence() != offer['sequence']:
                    self.notice = '剪贴板已更新。请重新复制需要传输的文件。'
                    return
                self.native.clip_write('files', outputs)
                self.sequence = self.native.clip_sequence()
                self.offer = None
                keep = True
                if (self.peer.available and self.native.can_paste_files()
                        and self.native.foreground() == foreground and foreground is not None):
                    self.native.paste()
                    self.notice = '文件已接收，系统正在粘贴。'
                else:
                    self.notice = '文件已接收，回到目标文件夹再按一次粘贴。'
        except (*PROTOCOL_ERRORS, RuntimeError):
            with self.lock:
                if self.offer is offer:
                    self.notice = '文件传输中断，请重试粘贴。源文件若已变化，请重新复制。'
        finally:
            if not keep:
                shutil.rmtree(path, ignore_errors=True)
            with self.lock:
                self.progress = None

    def fetch_regular_files(self, path, offer, link):
        outputs = []
        for index, item in enumerate(offer['files']):
            folder = path / str(index)
            folder.mkdir()
            output = folder / portable_name(item['name'], index)
            with self.peer.connect_content() as sock:
                wire.send(sock, {'id': offer['id'], 'index': index})
                reply = wire.receive(sock)
                if reply.get('ok') is not True or reply.get('size') != item['size']:
                    raise ValueError('源文件已变化')
                self.receive_file(sock, output, item['size'], link)
            outputs.append(str(output))
        return outputs

    def fetch_tree(self, path, offer, link):
        def accept(summary):
            if summary != offer['files']:
                raise ValueError('源文件夹已变化')

        with self.peer.connect_content() as sock:
            wire.send(sock, {'id': offer['id'], 'tree': True})
            return file_tree.receive_tree(sock, path, lambda: self.check_connection(link),
                                          lambda sock, output, size: self.receive_file(sock, output, size, link),
                                          accept)

    def receive_file(self, sock, output, remaining, link):
        def advance(size):
            with self.lock:
                self.progress['done'] += size

        file_tree.receive_bytes(sock, output, remaining, lambda: self.check_connection(link), advance)

    def close(self):
        self.closed.set()
        if self.transfer and self.transfer.is_alive():
            self.transfer.join(4.5)
        self.cache.cleanup()
