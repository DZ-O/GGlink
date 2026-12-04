import os
import socket
import stat
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import file_tree, wire
from .peer import PROTOCOL_ERRORS


RESULT_TIMEOUT = 20


def valid_drop_token(token):
    return (isinstance(token, str) and len(token) == 32
            and all(char in '0123456789abcdef' for char in token))


def folder_identity(path):
    if not path.is_absolute():
        raise ValueError('拖放文件夹必须使用绝对路径')
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or file_tree.is_reparse_point(info):
        raise ValueError('请选择本地可写的文件夹')
    return info.st_dev, info.st_ino


def move_exclusive(source, target):
    if sys.platform == 'darwin':
        from .macos import rename_drop_item
        rename_drop_item(source, target)
    elif os.name == 'nt':
        source.rename(target)
    else:
        raise OSError('当前系统不支持放置拖放文件')


@dataclass
class Transfer:
    token: str
    link: object
    paths: tuple = ()
    progress: dict = None
    sock: object = None
    expires: float = None
    claimed: bool = False
    finishing: bool = False


class FileDrop:
    def __init__(self, peer):
        self.peer = peer
        self.lock = threading.RLock()
        self.transfer = None
        self.worker = None
        self.closed = False
        self.notice = ''

    def _connected(self, link):
        return (not self.closed and link is not None and self.peer.link is link
                and self.peer.available and getattr(self.peer, 'file_drag', False))

    def _check(self, transfer):
        if self.transfer is not transfer or not self._connected(transfer.link):
            raise ConnectionError('文件拖放已中止')

    def _stop(self, transfer, notice):
        self.transfer = None
        self.notice = notice
        if transfer.sock is not None:
            try:
                transfer.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _active(self):
        transfer = self.transfer
        if transfer and transfer.expires is not None and time.monotonic() >= transfer.expires:
            self._stop(transfer, '等待对方处理文件拖放超时。')
            return None
        return transfer

    def _notify(self, link, token, kind, **fields):
        with self.peer.lock:
            if self._connected(link):
                self.peer.send({'type': kind, 'id': token, **fields})

    def state(self):
        with self.lock:
            transfer = self._active()
            progress = transfer.progress if transfer else None
            return {'progress': dict(progress) if progress else None, 'notice': self.notice,
                    'cancellable': bool(transfer and progress and not transfer.finishing)}

    def offer(self, paths):
        with self.lock:
            link = self.peer.link
            if self._active() or not self._connected(link):
                return None
            try:
                paths = tuple(Path(path) for path in paths)
                if not 1 <= len(paths) <= file_tree.MAX_SELECTION:
                    self.notice = f'一次最多拖放 {file_tree.MAX_SELECTION} 个文件或文件夹。'
                    return None
                if any(not path.is_absolute() or not path.name for path in paths):
                    raise ValueError('文件拖放源路径无效')
                snapshots = tuple((path, file_tree.selection_stat(path)) for path in paths)
            except (OSError, ValueError, TypeError):
                self.notice = '无法读取拖放内容，请重新选择普通文件或文件夹。'
                return None
            if not self._connected(link):
                return None
            self.transfer = Transfer(uuid.uuid4().hex, link, paths=snapshots)
            self.notice = ''
            return self.transfer.token

    def commit(self, token):
        with self.lock:
            transfer = self._active()
            if (not transfer or transfer.token != token or not transfer.paths or transfer.progress is not None
                    or not self._connected(transfer.link)):
                return False
            transfer.progress = {'done': 0, 'total': None}
            transfer.expires = time.monotonic() + RESULT_TIMEOUT
            self.notice = '等待对方接收拖放文件。'
            return True

    def discard(self, token):
        with self.lock:
            transfer = self._active()
            if transfer and transfer.token == token and transfer.paths and not transfer.claimed:
                self._stop(transfer, '文件拖放已取消。')

    def receive(self, token, destination, *, expected_link=None):
        with self.lock:
            link = self.peer.link if expected_link is None else expected_link
            if not valid_drop_token(token) or not self._connected(link):
                return False
            transfer = self._active()
            if transfer and transfer.token == token and not transfer.paths:
                return True
            if not transfer and destination and not (self.worker and self.worker.is_alive()):
                self.transfer = transfer = Transfer(token, link, progress={'done': 0, 'total': None})
                self.notice = '正在准备接收拖放文件。'
                self.worker = self.peer.spawn(self._fetch, transfer, destination)
                return True
            if not transfer and not destination:
                self.notice = '请将文件放入已打开的文件夹。'
        self._notify(link, token, 'drag-result', ok=False)
        return False

    def _summary(self, transfer, summary):
        with self.lock:
            self._check(transfer)
            transfer.progress['total'] = sum(item['size'] for item in summary)
            self.notice = '正在发送拖放文件。' if transfer.paths else '正在接收拖放文件。'

    def _advance(self, transfer, size):
        with self.lock:
            transfer.progress['done'] += size

    def _finish(self, transfer):
        with self.lock:
            self._check(transfer)
            transfer.finishing = True
            self.notice = '等待对方确认拖放结果。' if transfer.paths else '正在放置拖放文件。'

    def serve(self, sock, request):
        with self.lock:
            transfer = self._active()
            accepted = (transfer and transfer.token == request.get('id') and request.get('drag') is True
                        and request.get('tree') is True
                        and transfer.paths and transfer.progress is not None and not transfer.claimed
                        and self._connected(transfer.link))
            if accepted:
                transfer.claimed = True
                transfer.expires = None
                transfer.sock = sock
                self.notice = '正在检查拖放文件。'
        if not accepted:
            wire.send(sock, {'ok': False})
            return

        def check():
            self._check(transfer)

        def send_file(stream, origin, size):
            file_tree.send_bytes(stream, origin, size, check, lambda size: self._advance(transfer, size))

        success = False
        try:
            try:
                summary, entries, snapshots = file_tree.scan(transfer.paths, require_directory=False, check=check)
                self._summary(transfer, summary)
            except (OSError, ValueError):
                wire.send(sock, {'ok': False})
                return
            success = file_tree.send_tree(sock, entries, snapshots, check, send_file,
                                          lambda: self._finish(transfer))
        except PROTOCOL_ERRORS:
            pass
        finally:
            with self.lock:
                transfer.sock = None
                if self.transfer is transfer:
                    if success:
                        transfer.expires = time.monotonic() + RESULT_TIMEOUT
                    else:
                        self._stop(transfer, '发送拖放文件失败，请检查源文件后重试。')

    def _fetch(self, transfer, destination):
        placed = []
        success = False

        def check():
            self._check(transfer)

        def receive_file(sock, output, size):
            file_tree.receive_bytes(sock, output, size, check, lambda size: self._advance(transfer, size))

        try:
            destination = Path(destination)
            expected = folder_identity(destination)
            destination = destination.resolve(strict=True)

            def check_destination():
                if folder_identity(destination) != expected:
                    raise ValueError('拖放目标文件夹已变化')

            check_destination()
            check()
            with tempfile.TemporaryDirectory(prefix='.gglink-', dir=destination) as directory:
                with self.peer.connect_content() as sock:
                    with self.lock:
                        self._check(transfer)
                        transfer.sock = sock
                    # 源设备在收到拉取请求后才扫描目录，目录首次响应需要更长的等待时间。
                    sock.settimeout(RESULT_TIMEOUT)

                    def accept(summary):
                        self._summary(transfer, summary)
                        sock.settimeout(4)

                    wire.send(sock, {'drag': True, 'tree': True, 'id': transfer.token})
                    outputs = file_tree.receive_tree(sock, Path(directory), check, receive_file, accept,
                                                     require_directory=False)
                self._finish(transfer)
                file_tree.move_roots(outputs, destination, move_exclusive, check_destination, placed)
                success = True
        except PROTOCOL_ERRORS:
            pass
        finally:
            with self.lock:
                transfer.sock = None
                notify = self.transfer is transfer
                if notify:
                    if success:
                        notice = f'已将 {len(placed)} 项放入目标文件夹。'
                    elif placed:
                        notice = f'已放入 {len(placed)} 项，其余项目放置失败。'
                    else:
                        notice = '接收拖放文件失败，请检查源文件和目标文件夹后重试。'
                    self._stop(transfer, notice)
            if notify:
                self._notify(transfer.link, transfer.token, 'drag-result', ok=success)

    def remote(self, message):
        with self.lock:
            transfer = self._active()
            if not transfer or transfer.token != message.get('id') or not self._connected(transfer.link):
                return
            if message.get('type') == 'drag-cancel':
                if transfer.paths or not transfer.finishing:
                    self._stop(transfer, '对方已取消文件拖放。')
            elif message.get('type') == 'drag-result' and transfer.paths and transfer.progress is not None:
                ok = message.get('ok')
                if ok is False or (ok is True and transfer.finishing):
                    self._stop(transfer, '对方已接收拖放文件。' if ok else '对方未完成拖放文件接收。')

    def cancel(self):
        with self.lock:
            transfer = self._active()
            if not transfer or transfer.finishing:
                return False
            self._stop(transfer, '文件拖放已取消。')
        self._notify(transfer.link, transfer.token, 'drag-cancel')
        return True

    def reset(self):
        with self.lock:
            transfer = self.transfer
            if transfer and (transfer.paths or not transfer.finishing):
                self._stop(transfer, '连接已断开，文件拖放已中止。')

    def close(self):
        with self.lock:
            self.closed = True
            self.reset()
            worker = self.worker
        if worker and worker.is_alive():
            worker.join(4.5)
