import errno
import os
import plistlib
import re
import select
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from xml.parsers.expat import ExpatError


BUNDLE_ID = 'io.gglink.desktop.native'
DISK_IMAGE_MOUNTER = '/System/Library/CoreServices/DiskImageMounter.app'
INSTALL_LOCK = Lock()
_mac_handoff = None

# 系统自带的 JavaScript for Automation 可以在旧应用退出后调用原子的目录交换。
# 参数由当前应用传入，路径作为数据传递给系统接口。
_MAC_HELPER = r"""
ObjC.import('Foundation');
ObjC.import('AppKit');
ObjC.bindFunction('getppid', ['int', []]);
ObjC.bindFunction('renamex_np', ['int', ['char *', 'char *', 'unsigned int']]);

const files = $.NSFileManager.defaultManager;

function fileIdentity(info) {
    return info.objectForKey($.NSFileSystemNumber).stringValue.js + ':' +
        info.objectForKey($.NSFileSystemFileNumber).stringValue.js;
}

function identity(path) {
    const info = files.attributesOfItemAtPathError(path, null);
    if (info.isNil() || !info.objectForKey($.NSFileType).isEqual($.NSFileTypeDirectory)) {
        return '';
    }
    return fileIdentity(info);
}

function launch(path, args) {
    try {
        const task = $.NSTask.alloc.init;
        task.launchPath = path;
        task.arguments = $(args);
        task.standardOutput = $.NSFileHandle.fileHandleWithNullDevice;
        task.standardError = $.NSFileHandle.fileHandleWithNullDevice;
        if (!task.launchAndReturnError(null)) return false;
        task.waitUntilExit;
        return task.terminationStatus === 0;
    } catch (error) {
        return false;
    }
}

function alert(message) {
    launch('/usr/bin/osascript', ['-e', 'on run argv', '-e',
        'display alert "GGlink 软件更新" message (item 1 of argv) as warning', '-e',
        'end run', '--', message]);
}

function isRunningAt(application, bundle) {
    return !application.isNil() && !application.isTerminated && !application.bundleURL.isNil() &&
        application.bundleURL.URLByResolvingSymlinksInPath.path.js ===
            $.NSURL.fileURLWithPath(bundle).URLByResolvingSymlinksInPath.path.js;
}

function isReady(sessionPath, oldPID, oldSession, started, bundle) {
    try {
        const attributes = files.attributesOfItemAtPathError(sessionPath, null);
        if (attributes.isNil() || !attributes.objectForKey($.NSFileType).isEqual($.NSFileTypeRegular) ||
            attributes.objectForKey($.NSFileSize).unsignedLongLongValue > 8192 ||
            fileIdentity(attributes) === oldSession ||
            attributes.objectForKey($.NSFileModificationDate).timeIntervalSince1970 * 1000 < started - 1000) {
            return false;
        }
        const data = $.NSData.dataWithContentsOfFile(sessionPath);
        if (data.isNil()) return false;
        const session = JSON.parse($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding).js);
        if (!Number.isInteger(session.pid) || session.pid <= 1 || session.pid === oldPID) return false;
        return isRunningAt($.NSRunningApplication.runningApplicationWithProcessIdentifier(session.pid), bundle);
    } catch (error) {
        return false;
    }
}

function run(argv) {
    const [parentPID, current, expected, work, stagedIdentity, sessionPath, bundleID, ...args] = argv;
    const staged = work + '/GGlink.app';
    const parent = Number(parentPID);
    const open = path => launch('/usr/bin/open', ['-n', '-a', path, '--args', ...args]);
    const swap = () => $.renamex_np(current, staged, 2) === 0; // RENAME_SWAP
    let preserveBackup = false;
    let failure = '';

    if ($.getppid() !== parent || identity(current) !== expected || identity(staged) !== stagedIdentity) {
        throw Error('安装位置已改变。');
    }
    const sessionInfo = files.attributesOfItemAtPathError(sessionPath, null);
    const oldSession = sessionInfo.isNil() ? '' : fileIdentity(sessionInfo);
    $.NSFileHandle.fileHandleWithStandardOutput.writeData($('ready\n').dataUsingEncoding($.NSUTF8StringEncoding));
    try {
        const deadline = Date.now() + 120000;
        while ($.getppid() === parent && Date.now() < deadline) {
            $.NSThread.sleepForTimeInterval(0.15);
        }
        if ($.getppid() === parent) {
            failure = '旧版 GGlink 尚未退出，本次更新已取消。';
        } else if (identity(current) !== expected || identity(staged) !== stagedIdentity) {
            failure = '安装位置在更新期间发生变化，请重新打开 GGlink 检查更新。';
        } else if (!swap()) {
            open(current);
            failure = '无法替换 GGlink，旧版仍保存在原位置。';
        } else {
            preserveBackup = true;
            const started = Date.now();
            let ready = false;
            try {
                if (open(current)) {
                    while (!(ready = isReady(sessionPath, parent, oldSession, started, current)) &&
                           Date.now() - started < 15000) {
                        $.NSThread.sleepForTimeInterval(0.25);
                    }
                    if (ready) {
                        $.NSThread.sleepForTimeInterval(0.5);
                        ready = isReady(sessionPath, parent, oldSession, started, current);
                    }
                }
            } finally {
                if (ready) {
                    preserveBackup = false;
                } else if (ObjC.unwrap($.NSRunningApplication.runningApplicationsWithBundleIdentifier(bundleID))
                               .some(app => isRunningAt(app, current))) {
                    failure = '无法确认新版 GGlink 已就绪。请先退出当前应用，旧版备份位于：' + staged;
                } else if (identity(current) === stagedIdentity && identity(staged) === expected && swap()) {
                    preserveBackup = false;
                    open(current);
                    failure = '新版 GGlink 无法打开，已恢复旧版。';
                } else {
                    failure = '新版 GGlink 无法打开，旧版备份位于：' + staged;
                }
            }
        }
    } finally {
        if (!preserveBackup) files.removeItemAtPathError(work, null);
        if (failure) alert(failure);
    }
}
"""


def install_update(path: Path, version: str, *, data_directory: Path | None = None) -> bool:
    """接管已校验的安装包，返回是否可退出当前应用。"""
    if not getattr(sys, 'frozen', False):
        raise ValueError('请从 GGlink 安装版运行软件更新。')
    if not isinstance(version, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('更新版本无效。')
    asset = {'darwin': 'macOS-arm64.dmg', 'win32': 'Windows-x64-Setup.exe'}.get(sys.platform)
    if not asset:
        raise ValueError('当前系统不支持安装 GGlink 更新。')
    path = Path(path)
    if (path.name not in (f'GGlink-{asset}', f'GGlink-{version}-{asset}')
            or path.is_symlink() or not path.is_file()):
        raise ValueError('找不到对应平台的 GGlink 安装包。')
    path = path.resolve(strict=True)
    with INSTALL_LOCK:
        if sys.platform == 'win32':
            _launch_windows_installer(path)
            return True
        return _install_mac_update(path, version, data_directory)


def _launch_windows_installer(path):
    import ctypes

    # PyInstaller 修改的 DLL 搜索位置供 GGlink 使用，安装程序应使用系统默认位置。
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    length = kernel.GetDllDirectoryW(0, None)
    directory = ctypes.create_unicode_buffer(length) if length else None
    if directory is not None and not kernel.GetDllDirectoryW(length, directory):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.SetDllDirectoryW(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        subprocess.Popen([str(path)], cwd=path.parent)
    except OSError as error:
        raise OSError(f'无法打开 GGlink 安装程序：{error}') from error
    finally:
        kernel.SetDllDirectoryW(directory)


def _mac_command(arguments, error_message, timeout=120):
    try:
        subprocess.run(arguments, check=True, capture_output=True, timeout=timeout)
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode(errors='replace').strip()
        raise OSError(f'{error_message} {detail}'.rstrip()) from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError(f'{error_message} {error}') from error


@contextmanager
def _mount_image(path):
    directory = Path(tempfile.mkdtemp(prefix='gglink-image-')).resolve()
    mountpoint = directory / 'volume'
    mountpoint.mkdir()
    try:
        _mac_command(['/usr/bin/hdiutil', 'attach', '-readonly', '-nobrowse', '-noautoopen',
                      '-mountpoint', mountpoint, path], '无法打开 GGlink 更新磁盘映像。')
        if not mountpoint.is_mount():
            raise OSError('无法确定 GGlink 更新磁盘映像的挂载位置。')
        yield mountpoint
    finally:
        if mountpoint.is_mount():
            try:
                _mac_command(['/usr/bin/hdiutil', 'detach', mountpoint], '无法卸载更新磁盘映像。', 15)
            except OSError:
                _mac_command(['/usr/bin/hdiutil', 'detach', '-force', mountpoint],
                             '无法卸载更新磁盘映像。', 15)
        mountpoint.rmdir()
        directory.rmdir()


def _bundle_info(bundle):
    plist = bundle / 'Contents' / 'Info.plist'
    if bundle.is_symlink() or not bundle.is_dir() or plist.resolve() != plist or not plist.is_file():
        raise ValueError('更新磁盘映像中的 GGlink 应用程序无效。')
    with plist.open('rb') as stream:
        try:
            info = plistlib.load(stream)
        except (ValueError, TypeError, OverflowError, ExpatError) as error:
            raise ValueError('无法读取 GGlink 应用程序信息。') from error
    if (not isinstance(info, dict) or info.get('CFBundleIdentifier') != BUNDLE_ID
            or info.get('CFBundleExecutable') != 'GGlink'
            or info.get('CFBundlePackageType') != 'APPL'):
        raise ValueError('安装包中的应用程序与 GGlink 不匹配。')
    return info


def _validate_bundle(bundle, version):
    if _bundle_info(bundle).get('CFBundleShortVersionString') != version:
        raise ValueError('安装包中的 GGlink 版本与下载的版本不一致。')
    _mac_command(['/usr/bin/codesign', '--verify', '--deep', '--strict',
                  '-R', f'=identifier "{BUNDLE_ID}"', bundle], 'GGlink 应用签名校验失败。')


def _current_mac_bundle():
    executable = Path(sys.executable).resolve()
    if len(executable.parents) < 3:
        raise ValueError('找不到当前 GGlink 应用程序。')
    bundle = executable.parents[2]
    if bundle.suffix != '.app' or executable != bundle / 'Contents' / 'MacOS' / 'GGlink':
        raise ValueError('找不到当前 GGlink 应用程序。')
    _bundle_info(bundle)
    return bundle


def _make_work_directory(bundle):
    if (os.statvfs(bundle).f_flag & os.ST_RDONLY
            or bundle.stat().st_dev != bundle.parent.stat().st_dev):
        return None
    try:
        return Path(tempfile.mkdtemp(prefix='.gglink-update-', dir=bundle.parent))
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return None
        raise


def _relaunch_arguments(data_directory):
    arguments = list(sys.argv[1:])
    if data_directory is None:
        data_directory = Path.home() / 'Library' / 'Application Support' / 'GGlink'
        for index, argument in enumerate(arguments):
            if argument == '--data-dir' and index + 1 < len(arguments):
                data_directory = arguments[index + 1]
            elif argument.startswith('--data-dir='):
                data_directory = argument.split('=', 1)[1]
    directory = Path(data_directory).expanduser().absolute()
    if arguments[-1:] == ['--']:
        arguments.pop()
    arguments.append(f'--data-dir={directory}')
    return arguments, directory / 'session.json'


def _bundle_identity(path):
    metadata = path.lstat()
    return f'{metadata.st_dev}:{metadata.st_ino}'


def _start_mac_handoff(current, expected, work, staged, data_directory=None):
    global _mac_handoff

    arguments, session = _relaunch_arguments(data_directory)
    helper = subprocess.Popen(
        ['/usr/bin/osascript', '-l', 'JavaScript', '-e', _MAC_HELPER, '--',
         str(os.getpid()), current, expected, work, _bundle_identity(staged), session, BUNDLE_ID, *arguments],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        ready, _, _ = select.select([helper.stdout], [], [], 8)
        if not ready or os.read(helper.stdout.fileno(), 6) != b'ready\n':
            raise OSError('无法启动 GGlink 更新安装程序。')
    except (OSError, ValueError):
        helper.kill()
        helper.wait()
        raise
    finally:
        helper.stdout.close()
    _mac_handoff = helper


def _install_mac_update(path, version, data_directory):
    if _mac_handoff is not None and _mac_handoff.poll() is None:
        raise ValueError('GGlink 已准备安装更新，请稍候。')
    current = _current_mac_bundle()
    expected = _bundle_identity(current)
    work = None
    transferred = False
    try:
        with _mount_image(path) as mounted:
            candidate = mounted / 'GGlink.app'
            _validate_bundle(candidate, version)
            work = _make_work_directory(current)
            if work is not None:
                staged = work / 'GGlink.app'
                _mac_command(['/usr/bin/ditto', candidate, staged], '无法暂存新版 GGlink。')
                _validate_bundle(staged, version)
        if work is None:
            _mac_command(['/usr/bin/open', '-a', DISK_IMAGE_MOUNTER, path],
                         '无法在访达中打开更新磁盘映像。', 30)
            return False
        _start_mac_handoff(current, expected, work, staged, data_directory)
        transferred = True
        return True
    finally:
        if work is not None and not transferred:
            shutil.rmtree(work, ignore_errors=True)
