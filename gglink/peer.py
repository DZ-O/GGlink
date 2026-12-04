import json
import os
import platform
import select
import socket
import struct
import threading
import time
from collections import deque
from pathlib import Path

from cryptography.exceptions import InvalidSignature

from . import wire


PROTOCOL_ERRORS = (OSError, EOFError, ValueError, KeyError, TypeError, InvalidSignature)
PAIR_UNFINISHED = '配对未完成，请确认对方在线后重试。'


class Peer:
    def __init__(self, directory, on_message, on_link, content, port=wire.PORT, discover=True, host='0.0.0.0',
                 file_drag=False):
        self.directory = Path(directory)
        self.identity = wire.Identity(self.directory)
        self.port = port
        self.host = host
        self.name = socket.gethostname().split('.')[0][:60]
        self.os = platform.system()
        self.on_message, self.on_link, self.content = on_message, on_link, content
        self.discovery_enabled = discover
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.available = True
        self.devices = {}
        self.pending = None
        self.link = None
        self.input_handoff = False
        self.clipboard_folders = False
        self.file_drag_enabled = file_drag
        self.file_drag = False
        self.error = ''
        self.outbox = deque()
        self.config = self.load()
        self.listener = None
        self.discovery = None

    @property
    def id(self):
        return self.identity.id

    def load(self):
        try:
            saved = json.loads((self.directory / 'settings.json').read_text(encoding='utf-8'))
            return saved if isinstance(saved, dict) else {}
        except (ValueError, OSError):
            return {}

    def save(self):
        with self.lock:
            target = self.directory / 'settings.json'
            staging = target.with_suffix('.new')
            staging.write_text(json.dumps(self.config, ensure_ascii=False), encoding='utf-8')
            os.replace(staging, target)

    def current(self):
        with self.lock:
            return dict(self.config.get('peer', {}))

    def remember(self, info, address):
        with self.lock:
            old = self.current()
            if old and old['id'] != info['id']:
                raise ValueError('请先取消现有设备配对')
            self.config['peer'] = {**info, 'host': address[0], 'port': address[1]}
            self.save()
            if self.error == PAIR_UNFINISHED:
                self.error = ''

    def start(self):
        listener = socket.socket()
        if os.name != 'nt':
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((self.host, self.port))
            listener.listen(12)
            listener.settimeout(.5)
        except OSError:
            listener.close()
            raise
        self.port = listener.getsockname()[1]
        self.listener = listener
        self.spawn(self.accept_loop)
        if self.discovery_enabled:
            self.spawn(self.discovery_loop)
        self.spawn(self.reconnect_loop)

    @staticmethod
    def spawn(function, *args):
        thread = threading.Thread(target=function, args=args, daemon=True)
        thread.start()
        return thread

    def describe(self):
        return {'id': self.id, 'name': self.name, 'os': self.os, 'port': self.port}

    def discovery_loop(self):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                self.discovery = sock
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(('', wire.DISCOVERY_PORT))
                sock.settimeout(.35)
                next_tick = 0
                while not self.stopped.is_set():
                    now = time.monotonic()
                    if now >= next_tick:
                        try:
                            sock.sendto(wire.encode({'version': wire.VERSION, **self.describe()}),
                                        ('255.255.255.255', wire.DISCOVERY_PORT))
                        except OSError:
                            pass
                        next_tick = now + 1.4
                    try:
                        data, address = sock.recvfrom(4096)
                        info = json.loads(data)
                        if info.get('version') != wire.VERSION or info.get('id') == self.id:
                            continue
                        peer = self.parse_info(info, info['id'])
                        with self.lock:
                            self.devices[peer['id']] = {**peer, 'host': address[0], 'seen': now}
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        continue
        except OSError:
            if not self.stopped.is_set():
                self.error = '局域网发现不可用，可以输入对方的 IP 地址。'

    @staticmethod
    def parse_info(data, peer_id):
        if not isinstance(peer_id, str) or len(peer_id) != 64 or len(bytes.fromhex(peer_id)) != 32:
            raise ValueError('设备标识无效')
        name, system, port = data.get('name'), data.get('os'), data.get('port')
        if not isinstance(name, str) or system not in ('Darwin', 'Windows') or type(port) is not int or not 0 < port < 65536:
            raise ValueError('设备信息无效')
        return {'id': peer_id, 'name': name[:60], 'os': system, 'port': port}

    def accept_loop(self):
        pool = threading.BoundedSemaphore(12)
        while not self.stopped.is_set():
            try:
                raw, address = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if not wire.local_ip(address[0]):
                raw.close()
                continue
            if not pool.acquire(blocking=False):
                raw.close()
                continue
            self.spawn(self.handle_incoming, raw, address, pool)

    def handle_incoming(self, raw, address, pool):
        try:
            with raw:
                raw.settimeout(3)
                raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with self.identity.server.wrap_socket(raw, server_side=True) as sock:
                    remote, purpose, code = self.identity.accept(sock)
                    if not self.available:
                        return
                    if purpose == 'pair':
                        request = self.parse_info(wire.receive(sock), remote)
                        wire.send(sock, self.describe())
                        self.confirm_pair(sock, request, address[0], code, outbound=False)
                    elif self.current().get('id') == remote:
                        if purpose == 'control' and remote < self.id:
                            self.run_control(sock)
                        elif purpose == 'content' and self.link:
                            self.content(sock, wire.receive(sock))
        except PROTOCOL_ERRORS:
            pass
        finally:
            pool.release()

    def pair(self, host, port, expected=None):
        def operation():
            try:
                sock, remote, code = self.identity.connect((host, port), 'pair', expected)
                with sock:
                    wire.send(sock, self.describe())
                    info = self.parse_info(wire.receive(sock), remote)
                    self.confirm_pair(sock, info, host, code, outbound=True)
            except PROTOCOL_ERRORS:
                with self.lock:
                    if not self.stopped.is_set() and not self.current():
                        self.error = PAIR_UNFINISHED
        with self.lock:
            if self.error == PAIR_UNFINISHED:
                self.error = ''
        self.spawn(operation)

    def confirm_pair(self, sock, info, host, code, outbound):
        with self.lock:
            if self.pending or self.current() or not self.available:
                raise ValueError('已有配对或等待确认的请求')
            session = {'name': info['name'], 'code': code, 'event': threading.Event(), 'approved': False}
            self.pending = session
        try:
            sock.settimeout(95)
            if outbound:
                if not session['event'].wait(90) or not session['approved']:
                    return
                wire.send(sock, {'approved': True})
                if wire.receive(sock).get('approved') is not True or not self.available:
                    return
                self.remember(info, (host, info['port']))
            else:
                if wire.receive(sock).get('approved') is not True:
                    return
                if not session['event'].wait(90) or not session['approved'] or not self.available:
                    return
                self.remember(info, (host, info['port']))
                wire.send(sock, {'approved': True})
        finally:
            with self.lock:
                self.pending = None

    def approval(self, approved):
        with self.lock:
            if self.pending:
                self.pending['approved'] = approved
                self.pending['event'].set()

    def reconnect_loop(self):
        while not self.stopped.wait(.7):
            info = self.current()
            if not info or not self.available or self.link or self.id >= info['id']:
                continue
            with self.lock:
                discovered = self.devices.get(info['id'], {})
                if time.monotonic() - discovered.get('seen', 0) < 6:
                    info = {**info, 'host': discovered['host'], 'port': discovered['port']}
            try:
                sock, _, _ = self.identity.connect((info['host'], info['port']), 'control', info['id'])
                with sock:
                    self.run_control(sock)
            except PROTOCOL_ERRORS:
                continue

    def run_control(self, sock):
        with self.lock:
            if self.link or not self.available or self.stopped.is_set() or not self.current():
                return
        sock.settimeout(1)
        wire.send(sock, {'type': 'ready', 'input_handoff': True, 'clipboard_folders': True,
                         'file_drag': self.file_drag_enabled})
        ready = wire.receive(sock)
        if ready.get('type') != 'ready':
            return
        with self.lock:
            if self.link or not self.available or not self.current():
                return
            self.link = sock
            self.input_handoff = ready.get('input_handoff') is True
            self.clipboard_folders = ready.get('clipboard_folders') is True
            self.file_drag = self.file_drag_enabled and self.input_handoff and ready.get('file_drag') is True
            self.outbox.clear()
        try:
            self.on_link(True)
            last_recv = time.monotonic()
            next_ping = 0
            pending = bytearray()
            while not self.stopped.is_set() and self.link is sock and self.available:
                now = time.monotonic()
                if now - last_recv > 2.6:
                    break
                with self.lock:
                    items = tuple(self.outbox)
                    self.outbox.clear()
                for item in items:
                    wire.send(sock, item)
                if now >= next_ping:
                    wire.send(sock, {'type': 'ping'})
                    next_ping = now + .7
                if not sock.pending() and not select.select([sock], [], [], .006)[0]:
                    continue
                chunk = sock.recv(65536)
                if not chunk:
                    break
                last_recv = time.monotonic()
                pending.extend(chunk)
                while len(pending) >= 4:
                    size = struct.unpack_from('!I', pending)[0]
                    if size < 2 or size > wire.MAX_FRAME:
                        raise ValueError('控制消息长度无效')
                    if len(pending) < size + 4:
                        break
                    item = json.loads(pending[4:4 + size])
                    del pending[:4 + size]
                    if not isinstance(item, dict):
                        raise ValueError('控制消息类型无效')
                    if item.get('type') != 'ping':
                        self.on_message(item)
        finally:
            with self.lock:
                self.link = None
                self.input_handoff = False
                self.clipboard_folders = False
                self.file_drag = False
                self.outbox.clear()
            self.on_link(False)

    def send(self, item):
        with self.lock:
            sock = self.link
            if not sock or not self.available:
                return False
            if item['type'] == 'move' and self.outbox:
                old = self.outbox[-1]
                if old['type'] == 'move' and old.get('transfer') == item.get('transfer'):
                    dx, dy = old['dx'] + item['dx'], old['dy'] + item['dy']
                    same_direction = old['dx'] * item['dx'] >= 0 and old['dy'] * item['dy'] >= 0
                    if same_direction and -16000 <= dx <= 16000 and -16000 <= dy <= 16000:
                        self.outbox.pop()
                        item = {**item, 'dx': dx, 'dy': dy}
            if len(self.outbox) >= 512:
                self.disconnect()
                return False
            self.outbox.append(item)
            return True

    def connect_content(self):
        with self.lock:
            info = self.current()
            link = self.link
            if not link or not info or not self.available:
                raise ConnectionError('配对设备已断开')
            discovered = self.devices.get(info['id'], {})
            if time.monotonic() - discovered.get('seen', 0) < 6:
                info = {**info, 'host': discovered['host'], 'port': discovered['port']}
            address = link.getpeername()[0]
        sock, _, _ = self.identity.connect((address, info['port']), 'content', info['id'])
        sock.settimeout(4)
        return sock

    def disconnect(self):
        sock = self.link
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def forget(self):
        with self.lock:
            self.config.pop('peer', None)
            self.config.pop('layout', None)
            self.save()
        self.disconnect()

    def set_available(self, available):
        self.available = available
        if not available:
            self.approval(False)
            self.disconnect()

    def close(self):
        self.stopped.set()
        self.set_available(False)
        if self.listener:
            self.listener.close()
        if self.discovery:
            self.discovery.close()
