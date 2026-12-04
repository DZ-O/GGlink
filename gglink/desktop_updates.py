import shutil
import sys
import threading
import time

from PySide6.QtCore import QObject, Qt, Signal

from . import __version__, update_install, update_release


CHECK_INTERVAL = 24 * 60 * 60
RETRY_INTERVAL = 60 * 60
DOWNLOAD_LIFETIME = 7 * CHECK_INTERVAL


class DesktopUpdates(QObject):
    changed = Signal()
    found = Signal(str)
    quit_for_install = Signal()
    _completed = Signal(str, object, str)

    def __init__(self, peer, parent):
        super().__init__(parent)
        self.peer = peer
        self.directory = peer.directory / 'updates'
        self.available = bool(getattr(sys, 'frozen', False) and update_release.asset_suffix())
        with peer.lock:
            self.automatic = peer.config.get('automaticUpdates') is not False
        self.release = None
        self.busy = False
        self.detail = '安装版可在这里检查更新。' if not self.available else ''
        self.next_check = time.monotonic() + 3
        self.notified_version = None
        self.stopped = threading.Event()
        self._completed.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    def state(self):
        return {
            'available': self.available, 'automatic': self.automatic, 'busy': self.busy,
            'version': self.release.version if self.release else '', 'detail': self.detail,
        }

    def tick(self):
        if self.available and self.automatic and not self.busy and time.monotonic() >= self.next_check:
            self.check()

    def set_automatic(self, enabled):
        if type(enabled) is not bool or not self.available:
            raise ValueError('当前无法设置自动检查更新。')
        with self.peer.lock:
            previous = self.peer.config.copy()
            self.peer.config['automaticUpdates'] = enabled
            try:
                self.peer.save()
            except OSError:
                self.peer.config = previous
                raise
        self.automatic = enabled
        if enabled:
            self.next_check = time.monotonic()

    def check(self):
        self._start('check', '正在检查更新…', self._check_release)

    def install(self):
        if self.release:
            release = self.release
            self._start('install', f'正在下载并校验 GGlink {release.version}…',
                        lambda: self._install_release(release))

    def _start(self, operation, detail, work):
        if not self.available or self.busy or self.stopped.is_set():
            return
        self.busy = True
        self.detail = detail
        self.next_check = time.monotonic() + CHECK_INTERVAL
        threading.Thread(target=self._run, args=(operation, work), daemon=True).start()
        self.changed.emit()

    def _run(self, operation, work):
        try:
            result = work()
        except (OSError, RuntimeError, ValueError) as error:
            result, detail = None, str(error) or '更新操作失败，请重试。'
        else:
            detail = ''
        if not self.stopped.is_set():
            self._completed.emit(operation, result, detail)

    def _check_release(self):
        if self.directory.is_dir() and not self.directory.is_symlink():
            cutoff = time.time() - DOWNLOAD_LIFETIME
            for staged in self.directory.glob('download-*'):
                try:
                    if staged.is_dir() and not staged.is_symlink() and staged.stat().st_mtime < cutoff:
                        shutil.rmtree(staged, ignore_errors=True)
                except OSError:
                    continue
        return update_release.check_update(__version__)

    def _install_release(self, release):
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink():
            raise OSError('更新目录不可用。')
        path = update_release.download_update(release, self.directory)
        try:
            if not self.stopped.is_set():
                return update_install.install_update(path, release.version, data_directory=self.peer.directory)
        except (OSError, RuntimeError, ValueError):
            shutil.rmtree(path.parent, ignore_errors=True)
            raise
        shutil.rmtree(path.parent, ignore_errors=True)
        return False

    def _finish(self, operation, result, error):
        if self.stopped.is_set():
            return
        self.busy = False
        if error:
            self.detail = error
            if operation == 'check':
                self.next_check = time.monotonic() + RETRY_INTERVAL
        elif operation == 'check':
            self.release = result
            if result:
                self.detail = f'可更新到 GGlink {result.version}。安装时共享会暂时中断。'
                if self.notified_version != result.version:
                    self.notified_version = result.version
                    self.found.emit(result.version)
            else:
                self.detail = '当前已是最新版本。'
        elif result:
            self.quit_for_install.emit()
            return
        else:
            self.detail = '已打开更新磁盘映像。退出 GGlink 后，将新版拖到「应用程序」再打开。'
        self.changed.emit()
