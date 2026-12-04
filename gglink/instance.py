import errno
import http.client
import json
import os
import re
import tempfile
import time
from pathlib import Path


SETTINGS_URL = re.compile(r'http://127\.0\.0\.1:([0-9]{1,5})/#([A-Za-z0-9_-]{43})')


def show_running_instance(url):
    target = SETTINGS_URL.fullmatch(url)
    if not target or not 0 < int(target[1]) <= 65535:
        raise ValueError('已运行实例的设置地址无效。')
    client = http.client.HTTPConnection('127.0.0.1', int(target[1]), timeout=2)
    try:
        client.request('POST', '/api/action', b'{"action":"show"}', {'X-GGlink': target[2]})
        response = client.getresponse()
        if response.status == 409:
            raise OSError('GGlink 正以无窗口模式运行，请先退出该进程再打开桌面应用。')
        if response.status != 200:
            raise OSError('无法打开已运行的 GGlink 窗口。')
    except http.client.HTTPException as error:
        raise OSError('无法打开已运行的 GGlink 窗口。') from error
    finally:
        client.close()


class Instance:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.record = self.directory / 'session.json'
        self.file = None
        self.owned = False

    def __enter__(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = (self.directory / 'instance.lock').open('a+b')
        try:
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.owned = True
            self.record.unlink(missing_ok=True)
        except OSError as error:
            if self.owned or error.errno not in (errno.EACCES, errno.EAGAIN):
                self.file.close()
                raise
        return self

    def publish(self, url):
        candidate = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.directory,
                                             prefix='.session-', delete=False) as staged:
                candidate = Path(staged.name)
                json.dump({'url': url, 'pid': os.getpid()}, staged)
            os.replace(candidate, self.record)
        finally:
            if candidate:
                candidate.unlink(missing_ok=True)

    def ready_url(self, wait=4):
        deadline = time.monotonic() + wait
        while True:
            try:
                url = json.loads(self.record.read_text(encoding='utf-8'))['url']
                target = SETTINGS_URL.fullmatch(url)
                if target and 0 < int(target[1]) <= 65535:
                    probe = http.client.HTTPConnection('127.0.0.1', int(target[1]), timeout=.25)
                    try:
                        probe.request('GET', '/api/state', headers={'X-GGlink': target[2]})
                        if probe.getresponse().status == 200:
                            return url
                    finally:
                        probe.close()
            except (OSError, TypeError, ValueError, KeyError, http.client.HTTPException):
                pass
            if time.monotonic() >= deadline:
                return None
            time.sleep(.10)

    def clear(self):
        if self.owned:
            self.record.unlink(missing_ok=True)

    def __exit__(self, *_exc):
        try:
            self.clear()
        finally:
            self.file.close()
