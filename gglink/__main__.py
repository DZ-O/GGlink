import argparse
import hmac
import json
import os
import platform
import secrets
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, wire
from .clipboard import Clipboard
from .clipboard_history import ClipboardHistory
from .file_drop import FileDrop
from .input import Input
from .instance import Instance, show_running_instance
from .layout import Layout
from .network import lan_candidate, local_address
from .peer import Peer


def data_directory():
    if platform.system() == 'Windows':
        return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'GGlink'
    return Path.home() / 'Library' / 'Application Support' / 'GGlink'


class App:
    def __init__(self, native, directory, port=wire.PORT, discover=True, file_drag=False):
        self.native = native
        self.history = ClipboardHistory(directory)
        self.history_action_lock = threading.Lock()
        self.clip = Clipboard(native, self.history.record)
        self.peer = Peer(directory, self.on_message, self.on_link, self.serve_content, port=port,
                         discover=discover, file_drag=file_drag and callable(getattr(native, 'drop_directory', None)))
        self.clip.peer = self.peer
        self.file_drop = FileDrop(self.peer)
        self.input = Input(native, self.peer, self.clip.request_paste, self.file_drop, self.drop_at)
        self.remote_rect = None
        self.remote_ready = False
        self.published = None
        self.paused = False
        self.tray_available = False
        self.startup = {'enabled': False, 'available': False, 'detail': ''}
        self.update_status = {}
        self.done = threading.Event()
        self.address = local_address(native.system)
        self.native.selected = str(self.peer.config.get('screen', native.selected))

    def start(self):
        self.peer.start()
        self.native.start(self.input.local, self.session)
        self.peer.spawn(self.clip.poll)
        self.peer.spawn(self.run)

    def run(self):
        next_address_check = time.monotonic() + 10
        while not self.done.wait(.6):
            self.native.refresh()
            self.update_screen()
            now = time.monotonic()
            if now >= next_address_check:
                self.address = local_address(self.native.system)
                next_address_check = now + 10

    def update_screen(self):
        if self.done.is_set():
            return
        rect = self.native.rect()
        status = (rect.w, rect.h, self.native.ready)
        if self.peer.link and self.published != status:
            self.published = status
            self.input.set_active(False)
            self.peer.send({'type': 'screen', 'w': rect.w, 'h': rect.h, 'ready': self.native.ready})
        self.input.set_active(bool(self.peer.link and self.native.ready and self.remote_ready and self.peer.available))

    def on_link(self, online):
        self.remote_ready = False
        self.remote_rect = None
        self.published = None
        self.input.set_active(False)
        self.clip.linked(online)
        if not online:
            self.file_drop.reset()
        if online:
            self.update_screen()
            if self.peer.config.get('layout'):
                self.peer.send({'type': 'layout', **self.peer.config['layout']})

    def session(self, _active):
        active = self.native.active and not self.paused
        if not active:
            # 先还原输入，再关闭连接，避免重连复用上一次跨屏状态。
            self.input.set_active(False)
        if not self.native.active:
            self.input.reset_physical()
        self.peer.set_available(active)

    def on_message(self, message):
        kind = message.get('type')
        if not self.peer.available:
            return
        if kind == 'screen':
            width, height, ready = message['w'], message['h'], message['ready']
            if (not all(type(n) is int and 1 <= n <= 32000 for n in (width, height)) or type(ready) is not bool):
                raise ValueError('屏幕尺寸无效')
            self.remote_rect = {'w': width, 'h': height}
            self.remote_ready = ready
            self.update_screen()
        elif kind == 'layout':
            self.accept_layout(message)
        elif kind in ('clipboard', 'clipboard-clear'):
            self.clip.remote(message)
        elif kind in ('drag-cancel', 'drag-result'):
            if self.peer.file_drag:
                self.file_drop.remote(message)
        else:
            self.input.remote(message)

    def serve_content(self, sock, request):
        if request.get('drag') is True:
            self.file_drop.serve(sock, request)
        else:
            self.clip.serve(sock, request)

    def drop_at(self, token, position):
        link = self.peer.link

        def resolve():
            if self.peer.link is not link or not link or not self.peer.available:
                return
            try:
                directory = self.native.drop_directory(position)
            except (OSError, RuntimeError, ValueError):
                directory = None
            if self.peer.link is link and self.peer.available:
                self.file_drop.receive(token, directory, expected_link=link)

        self.peer.spawn(resolve)

    def accept_layout(self, message):
        layout = Layout(message['side'], message['offset'])
        version = message['version']
        if (not isinstance(version, list) or len(version) != 2 or type(version[0]) is not int
                or not 0 < version[0] < 2**52 or version[1] not in (self.peer.id, self.peer.current().get('id'))):
            raise ValueError('屏幕排列版本无效')
        with self.input.lock, self.peer.lock:
            stored = self.peer.config.get('layout', {})
            if tuple(version) > tuple(stored.get('version', [0, ''])):
                self.input.reset()
                self.peer.config['layout'] = {**asdict(layout), 'version': version}
                self.peer.save()

    def set_layout(self, side, offset):
        info = self.peer.current()
        if not info:
            raise ValueError('请先配对两台电脑')
        relative = Layout(side, offset).relative(self.peer.id < info['id'])
        with self.input.lock, self.peer.lock:
            current = self.peer.config.get('layout', {}).get('version', [0, None])
            record = {'type': 'layout', **asdict(relative), 'version': [current[0] + 1, self.peer.id]}
            self.accept_layout(record)
            self.peer.send(record)

    def close_behavior(self):
        with self.peer.lock:
            desktop = self.peer.config.get('desktop')
            return 'tray' if isinstance(desktop, dict) and desktop.get('close') == 'tray' else 'taskbar'

    def history_entries(self):
        return self.history.entries()

    def history_command(self, action, item):
        with self.history_action_lock:
            try:
                if action == 'clipboard-history-enable':
                    enabled = item.get('enabled')
                    if type(enabled) is not bool:
                        raise ValueError('请选择是否记录剪贴板历史。')
                    self.history.set_enabled(enabled)
                elif action == 'clipboard-history-clear':
                    self.history.clear()
                else:
                    entry_id = item.get('id')
                    if type(entry_id) is not int or not 0 < entry_id < 2**63:
                        raise ValueError('请选择有效的剪贴板历史记录。')
                    entry = self.history.get(entry_id)
                    if entry is None:
                        raise ValueError('这条剪贴板历史记录已不存在。')
                    self.clip.restore_local(*entry)
            except (OSError, RuntimeError) as error:
                raise ValueError(str(error)) from error

    def state(self):
        with self.peer.lock:
            devices = [dict(value) for value in self.peer.devices.values()
                       if time.monotonic() - value['seen'] < 6]
            pending = {key: self.peer.pending[key] for key in ('name', 'code')} if self.peer.pending else None
        address = self.address
        link = self.peer.link
        if link:
            try:
                address = lan_candidate([link.getsockname()[0]]) or address
            except OSError:
                pass
        return {'version': __version__, 'name': self.peer.name, 'os': self.native.system,
                'address': address, 'port': self.peer.port,
                'warning': self.native.reason, 'permissions': getattr(self.native, 'permissions', {}),
                'ready': self.native.ready, 'connected': bool(self.peer.link),
                'folderClipboard': self.peer.clipboard_folders,
                'paused': self.paused, 'active': self.native.active, 'mode': self.input.mode,
                'remoteReady': self.remote_ready, 'other': self.peer.current(), 'devices': devices, 'pending': pending,
                'displays': {key: asdict(box) for key, box in self.native.bounds.items()},
                'display': self.native.selected, 'localScreen': asdict(self.native.rect()), 'remoteScreen': self.remote_rect,
                'layout': asdict(self.input.layout()), 'notice': self.clip.notice, 'progress': self.clip.progress,
                'clipboardHistory': self.history.state(),
                'fileDrag': self.peer.file_drag, 'dragTransfer': self.file_drop.state(),
                'error': self.peer.error, 'desktop': {'close': self.close_behavior(),
                                                       'trayAvailable': self.tray_available,
                                                       'startup': dict(self.startup), 'updates': dict(self.update_status)}}

    def command(self, item):
        action = item.get('action')
        if action == 'pair':
            host = item.get('host', '').strip()
            port = item.get('port', wire.PORT)
            if not host or len(host) > 253 or type(port) is not int or not 1 <= port <= 65535:
                raise ValueError('请输入有效的设备地址')
            self.peer.pair(host, port, item.get('id'))
        elif action == 'approve':
            if self.peer.pending and hmac.compare_digest(str(item.get('code')), self.peer.pending['code']):
                self.peer.approval(item.get('approved') is True)
        elif action == 'forget':
            self.input.set_active(False)
            self.clip.forget()
            self.file_drop.reset()
            self.peer.forget()
        elif action == 'toggle':
            self.paused = not self.paused
            self.session(self.native.active)
        elif action == 'cancel-drag-transfer':
            self.file_drop.cancel()
        elif action in ('clipboard-history-enable', 'clipboard-history-restore', 'clipboard-history-clear'):
            self.history_command(action, item)
        elif action == 'permissions':
            if self.native.system != 'Darwin':
                raise ValueError('此入口适用于 Mac 系统设置。')
            self.native.permission(item.get('permission'))
        elif action == 'layout':
            self.set_layout(item['side'], float(item['offset']))
        elif action == 'display':
            value = item.get('display')
            if value not in self.native.bounds:
                raise ValueError('显示器已断开，请重新选择')
            with self.input.lock, self.peer.lock:
                self.input.reset()
                self.native.selected = value
                self.peer.config['screen'] = value
                self.peer.save()
            self.update_screen()
        elif action == 'desktop-close':
            behavior = item.get('behavior')
            if behavior not in ('tray', 'taskbar'):
                raise ValueError('请选择关闭窗口后的行为。')
            if behavior == 'tray' and not self.tray_available:
                raise ValueError('系统托盘当前不可用。')
            with self.peer.lock:
                desktop = self.peer.config.get('desktop')
                desktop = dict(desktop) if isinstance(desktop, dict) else {}
                self.peer.config['desktop'] = {**desktop, 'close': behavior}
                self.peer.save()
        else:
            raise ValueError('操作无效')

    def close(self):
        self.done.set()
        self.input.set_active(False)
        self.peer.close()
        self.file_drop.close()
        self.clip.close()
        self.native.close()


def create_server(app):
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            return None

        def response(self, status, data):
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            return (self.headers.get('Host') == self.host()
                    and hmac.compare_digest(self.headers.get('X-GGlink', ''), token)
                    and self.headers.get('Origin', 'http://' + self.host()) == 'http://' + self.host())

        def host(self):
            return f'127.0.0.1:{self.server.server_port}'

        def do_GET(self):
            if self.headers.get('Host') != self.host():
                self.response(403, b'{}')
            elif self.path == '/api/state' and self.authorized():
                self.response(200, wire.encode(app.state()))
            else:
                self.response(404, b'{}')

        def do_POST(self):
            if self.path != '/api/action' or not self.authorized():
                self.response(403, b'{}')
                return
            try:
                size = int(self.headers.get('Content-Length', 0))
                if not 0 < size <= 4096:
                    raise ValueError('请求长度无效')
                item = json.loads(self.rfile.read(size))
                if not isinstance(item, dict):
                    raise ValueError('请求格式无效')
                if item.get('action') == 'quit':
                    self.response(200, b'{}')
                    threading.Thread(target=self.server.request_quit, daemon=True).start()
                    return
                if item.get('action') == 'show':
                    if self.server.request_show is None:
                        self.response(409, b'{}')
                        return
                    self.server.request_show()
                    self.response(200, b'{}')
                    return
                app.command(item)
                self.response(200, b'{}')
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                message = error.args[0] if type(error) is ValueError and error.args else '请求格式无效'
                self.response(400, wire.encode({'error': message}))

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.request_quit = server.shutdown
    server.request_show = None
    return server, f'http://127.0.0.1:{server.server_port}/#{token}'


def launch_error(directory, message, show_dialog):
    if sys.stderr:
        print(message, file=sys.stderr)
    try:
        (directory / 'startup-error.txt').write_text(message + '\n', encoding='utf-8')
    except OSError:
        pass
    if show_dialog and getattr(sys, 'frozen', False):
        if platform.system() == 'Windows':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, 'GGlink', 0x10)
        else:
            from AppKit import NSAlert
            alert = NSAlert.alloc().init()
            alert.setMessageText_('GGlink 无法启动')
            alert.setInformativeText_(message)
            alert.runModal()
    return 1


def run_app(instance, native, window, port, discover):
    app = App(native, instance.directory, port=port, discover=discover, file_drag=window)
    server = None
    try:
        server, url = create_server(app)
        app.start()
        instance.publish(url)
        (instance.directory / 'startup-error.txt').unlink(missing_ok=True)
        if window:
            from .desktop import run
            run(app, server)
        else:
            if sys.stdout:
                print('GGlink 已启动。', flush=True)
            server.serve_forever(poll_interval=.35)
    finally:
        try:
            instance.clear()
            if server:
                server.server_close()
        finally:
            app.close()


def main():
    parser = argparse.ArgumentParser(description='GGlink 局域网键鼠与剪贴板共享。')
    parser.add_argument('--data-dir', type=Path, default=data_directory(), help='使用指定的数据目录。')
    parser.add_argument('--headless', '--no-browser', action='store_true', help='仅运行共享服务。')
    parser.add_argument('--port', type=int, default=wire.PORT, help='局域网连接端口。')
    parser.add_argument('--no-discovery', action='store_true', help='关闭局域网广播发现。')
    arguments = parser.parse_args()
    if not 1024 <= arguments.port <= 65535:
        parser.error('请选择 1024 到 65535 之间的端口。')
    directory = arguments.data_dir.expanduser()
    try:
        with Instance(directory) as instance:
            if not instance.owned:
                url = instance.ready_url()
                if url:
                    if not arguments.headless:
                        show_running_instance(url)
                    return 0
                return launch_error(directory, 'GGlink 正在启动或退出，请稍后重试。', not arguments.headless)
            match platform.system():
                case 'Darwin':
                    from .macos import MacOS
                    native = MacOS()
                case 'Windows':
                    from .windows import Windows
                    native = Windows()
                case _:
                    parser.exit(1, 'GGlink 当前支持 macOS 和 Windows。\n')
            run_app(instance, native, not arguments.headless, arguments.port, not arguments.no_discovery)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        return launch_error(directory, f'GGlink 无法启动：{error}', not arguments.headless)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
