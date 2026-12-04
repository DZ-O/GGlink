import platform
import subprocess
import sys
import threading
from pathlib import Path


RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_APPROVAL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'
RUN_VALUE = 'GGlink'
UNSUPPORTED = '当前系统不支持登录时启动 GGlink。'
WINDOWS_SETTINGS = '可在 Windows 设置的「应用 > 启动」中管理。'
WINDOWS_DISABLED = 'Windows 已关闭 GGlink 自启，可在系统设置的「应用 > 启动」中开启。'
WINDOWS_UNCONFIRMED = 'GGlink 已登记，请在 Windows 设置的「应用 > 启动」中确认是否开启。'
MAC_APPROVAL = '请在系统设置的「通用 > 登录项与扩展」中允许 GGlink 登录时打开。'
CHANGE_LOCK = threading.Lock()


def startup_status():
    try:
        match platform.system():
            case 'Windows':
                return _windows_status()
            case 'Darwin':
                return _mac_startup()
            case _:
                return _status(False, False, UNSUPPORTED)
    except (OSError, ValueError) as error:
        return _status(False, False, str(error))


def set_startup(enabled):
    if type(enabled) is not bool:
        raise ValueError('登录时启动的状态无效。')
    with CHANGE_LOCK:
        match platform.system():
            case 'Windows':
                _set_windows_startup(enabled)
                return _windows_status()
            case 'Darwin':
                return _mac_startup(enabled)
            case _:
                raise ValueError(UNSUPPORTED)


def _status(enabled, available=True, detail=''):
    return {'enabled': enabled, 'available': available, 'detail': detail}


def _windows_command():
    executable = Path(sys.executable).absolute()
    arguments = [str(executable)]
    if not getattr(sys, 'frozen', False):
        windowless = executable.with_name('pythonw.exe')
        if windowless.is_file():
            arguments[0] = str(windowless)
        arguments.append(str(Path(__file__).resolve()))
    command = subprocess.list2cmdline(arguments)
    if len(command.encode('utf-16-le')) // 2 > 260:
        raise ValueError('GGlink 的启动命令过长，请将程序移到路径较短的位置。')
    return command


def _windows_status():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, kind = winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return _status(False, detail=WINDOWS_SETTINGS)
    except OSError as error:
        raise OSError(f'无法查询 Windows 启动项：{error}') from error
    registered = kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and bool(value.strip())
    if registered:
        detail = _windows_approval_detail(winreg)
        if detail:
            return {**_status(False, detail=detail), 'pendingApproval': True}
    return _status(registered, detail=WINDOWS_SETTINGS)


def _windows_approval_detail(winreg):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_APPROVAL_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, kind = winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return ''
    except OSError:
        return WINDOWS_UNCONFIRMED

    # Explorer 的此格式未公开。识别已知的四字节状态及八字节时间结构。
    if kind == winreg.REG_BINARY and len(value) == 12:
        state = int.from_bytes(value[:4], 'little')
        if state in (3, 7):
            return WINDOWS_DISABLED
        if state in (2, 6):
            return ''
    return WINDOWS_UNCONFIRMED


def _set_windows_startup(enabled):
    import winreg

    try:
        if enabled:
            command = _windows_command()
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass
    except OSError as error:
        raise OSError(f'无法修改 Windows 启动项：{error}') from error


def _mac_framework():
    if not getattr(sys, 'frozen', False):
        raise ValueError('请打开打包后的 GGlink.app 来设置登录时启动。')
    try:
        import objc

        if not objc.macos_available(13, 0):
            raise ValueError('登录时启动需要 macOS 13 或更新版本。')
        import ServiceManagement
    except ImportError as error:
        raise ValueError('当前 GGlink 缺少 macOS 登录项组件。') from error
    return objc, ServiceManagement


def _mac_startup(enabled=None):
    objc, framework = _mac_framework()
    try:
        with objc.autorelease_pool():
            service = framework.SMAppService.mainAppService()
            registered = (framework.SMAppServiceStatusEnabled, framework.SMAppServiceStatusRequiresApproval)
            not_found = framework.SMAppServiceStatusNotFound
            # 初次运行时，系统可能尚未找到此登录项。仍可尝试登记。
            unregistered = (framework.SMAppServiceStatusNotRegistered, not_found)
            current = service.status()
            if current not in (*registered, *unregistered):
                detail = 'macOS 无法识别此 GGlink 登录项，请从固定位置打开 GGlink.app。'
                if enabled is not None:
                    raise ValueError(detail)
                return _status(False, False, detail)
            if enabled is not None and enabled != (current in registered):
                operation = service.registerAndReturnError_ if enabled else service.unregisterAndReturnError_
                success, error = operation(None)
                current = service.status()
                if current not in (registered if enabled else unregistered) or (not success and current == not_found):
                    if error is not None and error.code() == framework.kSMErrorInvalidSignature:
                        raise OSError('macOS 拒绝了当前应用的签名，请使用符合系统要求的 GGlink.app。')
                    detail = str(error.localizedDescription()) if error is not None else '系统尚未确认状态变更。'
                    raise OSError(f'无法修改 macOS 登录项：{detail}')
            if current == framework.SMAppServiceStatusRequiresApproval:
                return {**_status(False, detail=MAC_APPROVAL), 'pendingApproval': True}
            return _status(current == framework.SMAppServiceStatusEnabled)
    except (AttributeError, objc.error) as error:
        raise OSError(f'无法访问 macOS 登录项：{error}') from error


if __name__ == '__main__':
    # Windows 从 Run 启动源码时，进程的工作目录由系统决定。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gglink.__main__ import main

    raise SystemExit(main())
