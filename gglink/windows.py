import ctypes as C
import io
import struct
import threading
import time
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as W
from pathlib import Path
from uuid import UUID

from PIL import Image

from .layout import Rect, clamp


U = C.WinDLL('user32', use_last_error=True)
K = C.WinDLL('kernel32', use_last_error=True)
S = C.WinDLL('shell32', use_last_error=True)
T = C.WinDLL('wtsapi32', use_last_error=True)
O = C.WinDLL('ole32')
LONG_PTR = C.c_ssize_t
ULONG_PTR = C.c_size_t
HOOK = C.WINFUNCTYPE(LONG_PTR, C.c_int, W.WPARAM, W.LPARAM)
WNDPROC = C.WINFUNCTYPE(LONG_PTR, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
MONITORENUM = C.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, C.POINTER(W.RECT), W.LPARAM)
MARKER = 0x47474C
WM_DESTROY, WM_QUIT, WM_END = 0x0002, 0x0012, 0x8002
WM_HIDE, WM_SHOW, WM_INJECT = 0x8003, 0x8004, 0x8005
WM_SETCURSOR, WM_INPUT = 0x0020, 0x00FF
WM_SESSION, WM_POWER = 0x02B1, 0x0218
MOUSE_MOVE_ABSOLUTE = 0x0001
RID_INPUT, RIDEV_INPUTSINK, RIDEV_REMOVE = 0x10000003, 0x00000100, 0x00000001
RAW_INPUT_TIMEOUT = .25
RAW_INPUT_RETRY_DELAY = 2
WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x0080, 0x80000, 0x08000000
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0004, 0x0010
SWP_SHOWWINDOW, SWP_HIDEWINDOW = 0x0040, 0x0080
LWA_ALPHA, HWND_TOPMOST = 0x0002, W.HWND(-1)
CF_UNICODETEXT, CF_DIB, CF_HDROP, CF_DIBV5 = 13, 8, 15, 17
GA_ROOT, PROCESS_QUERY_LIMITED_INFORMATION = 2, 0x1000
COINIT_APARTMENTTHREADED, CLSCTX_INPROC_OR_LOCAL_SERVER = 2, 5
RPC_E_CHANGED_MODE = -2147417850


def api(dll, name, result, *args):
    target = getattr(dll, name)
    target.restype = result
    target.argtypes = args
    return target


class MouseHook(C.Structure):
    _fields_ = [('pt', W.POINT), ('mouseData', W.DWORD), ('flags', W.DWORD), ('time', W.DWORD),
                ('extra', ULONG_PTR)]


class RawInputDevice(C.Structure):
    _fields_ = [('usage_page', W.USHORT), ('usage', W.USHORT), ('flags', W.DWORD), ('target', W.HWND)]


class RawInputHeader(C.Structure):
    _fields_ = [('kind', W.DWORD), ('size', W.DWORD), ('device', W.HANDLE), ('param', W.WPARAM)]


class RawMouse(C.Structure):
    _fields_ = [('flags', W.USHORT), ('buttons', W.ULONG), ('raw_buttons', W.ULONG),
                ('dx', W.LONG), ('dy', W.LONG), ('extra', W.ULONG)]


class RawInput(C.Structure):
    _fields_ = [('header', RawInputHeader), ('mouse', RawMouse)]


class KeyHook(C.Structure):
    _fields_ = [('vk', W.DWORD), ('scan', W.DWORD), ('flags', W.DWORD), ('time', W.DWORD),
                ('extra', ULONG_PTR)]


class MouseInput(C.Structure):
    _fields_ = [('x', W.LONG), ('y', W.LONG), ('data', W.DWORD), ('flags', W.DWORD),
                ('time', W.DWORD), ('extra', ULONG_PTR)]


class KeyInput(C.Structure):
    _fields_ = [('vk', W.WORD), ('scan', W.WORD), ('flags', W.DWORD), ('time', W.DWORD),
                ('extra', ULONG_PTR)]


class InputUnion(C.Union):
    _fields_ = [('mouse', MouseInput), ('key', KeyInput)]


class NativeInput(C.Structure):
    _fields_ = [('type', W.DWORD), ('value', InputUnion)]


class WindowClass(C.Structure):
    _fields_ = [('style', W.UINT), ('procedure', WNDPROC), ('cls_extra', C.c_int), ('wnd_extra', C.c_int),
                ('instance', W.HINSTANCE), ('icon', W.HANDLE), ('cursor', W.HANDLE), ('brush', W.HBRUSH),
                ('menu', W.LPCWSTR), ('name', W.LPCWSTR)]


class MonitorInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('monitor', W.RECT), ('work', W.RECT), ('flags', W.DWORD),
                ('name', W.WCHAR * 32)]


class Guid(C.Structure):
    _fields_ = [('data1', W.DWORD), ('data2', W.WORD), ('data3', W.WORD), ('data4', C.c_ubyte * 8)]

    @classmethod
    def parse(cls, value):
        return cls.from_buffer_copy(UUID(value).bytes_le)


class VariantValue(C.Union):
    # VARIANT 的联合体必须容纳两个指针的 VT_RECORD 结构，包括 64 位进程。
    _fields_ = [('integer', W.LONG), ('record', C.c_void_p * 2)]


class Variant(C.Structure):
    _fields_ = [('kind', W.WORD), ('reserved', W.WORD * 3), ('value', VariantValue)]

    @classmethod
    def index(cls, value):
        index = cls()
        index.kind = 3  # VT_I4
        index.value.integer = value
        return index


CLSID_SHELL_WINDOWS = Guid.parse('9BA05972-F6A8-11CF-A442-00A0C90A8F39')
IID_SHELL_WINDOWS = Guid.parse('85CB6900-4D95-11CF-960C-0080C7F4EE85')
IID_SERVICE_PROVIDER = Guid.parse('6D5140C1-7436-11CE-8034-00AA006009FA')
SID_TOP_LEVEL_BROWSER = Guid.parse('4C96BE40-915C-11CF-99D3-00AA004AE837')
IID_SHELL_BROWSER = Guid.parse('000214E2-0000-0000-C000-000000000046')
IID_FOLDER_VIEW = Guid.parse('CDE725B0-CCC9-4519-917E-325D72FAB4CE')
IID_PERSIST_FOLDER_2 = Guid.parse('1AC3D9F0-175C-11D1-95BE-00609797EA4F')


hook = api(U, 'SetWindowsHookExW', W.HANDLE, C.c_int, HOOK, W.HINSTANCE, W.DWORD)
next_hook = api(U, 'CallNextHookEx', LONG_PTR, W.HANDLE, C.c_int, W.WPARAM, W.LPARAM)
unhook = api(U, 'UnhookWindowsHookEx', W.BOOL, W.HANDLE)
send_input = api(U, 'SendInput', W.UINT, W.UINT, C.POINTER(NativeInput), C.c_int)
instance = api(K, 'GetModuleHandleW', W.HINSTANCE, W.LPCWSTR)
thread_id = api(K, 'GetCurrentThreadId', W.DWORD)
get_tick_count = api(K, 'GetTickCount', W.DWORD)
register_class = api(U, 'RegisterClassW', W.ATOM, C.POINTER(WindowClass))
def_window = api(U, 'DefWindowProcW', LONG_PTR, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
create_window = api(U, 'CreateWindowExW', W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                    C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p)
destroy_window = api(U, 'DestroyWindow', W.BOOL, W.HWND)
get_message = api(U, 'GetMessageW', C.c_int, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
get_message_time = api(U, 'GetMessageTime', W.LONG)
dispatch = api(U, 'DispatchMessageW', LONG_PTR, C.POINTER(W.MSG))
post_thread = api(U, 'PostThreadMessageW', W.BOOL, W.DWORD, W.UINT, W.WPARAM, W.LPARAM)
post_quit = api(U, 'PostQuitMessage', None, C.c_int)
register_raw_input = api(U, 'RegisterRawInputDevices', W.BOOL, C.POINTER(RawInputDevice), W.UINT, W.UINT)
get_raw_input = api(U, 'GetRawInputData', W.UINT, W.HANDLE, W.UINT, C.POINTER(RawInput), C.POINTER(W.UINT), W.UINT)
get_cursor_pos = api(U, 'GetCursorPos', W.BOOL, C.POINTER(W.POINT))
set_cursor = api(U, 'SetCursor', W.HANDLE, W.HANDLE)
set_window_pos = api(U, 'SetWindowPos', W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)
set_window_alpha = api(U, 'SetLayeredWindowAttributes', W.BOOL, W.HWND, W.DWORD, W.BYTE, W.DWORD)
get_metrics = api(U, 'GetSystemMetrics', C.c_int, C.c_int)
get_monitor = api(U, 'GetMonitorInfoW', W.BOOL, W.HANDLE, C.POINTER(MonitorInfo))
enum_monitors = api(U, 'EnumDisplayMonitors', W.BOOL, W.HDC, C.POINTER(W.RECT), MONITORENUM, W.LPARAM)
register_session = api(T, 'WTSRegisterSessionNotification', W.BOOL, W.HWND, W.DWORD)
unregister_session = api(T, 'WTSUnRegisterSessionNotification', W.BOOL, W.HWND)
foreground = api(U, 'GetForegroundWindow', W.HWND)
window_class = api(U, 'GetClassNameW', C.c_int, W.HWND, W.LPWSTR, C.c_int)
window_at = api(U, 'WindowFromPhysicalPoint', W.HWND, W.POINT)
ancestor = api(U, 'GetAncestor', W.HWND, W.HWND, W.UINT)
is_child = api(U, 'IsChild', W.BOOL, W.HWND, W.HWND)
is_visible = api(U, 'IsWindowVisible', W.BOOL, W.HWND)
window_process = api(U, 'GetWindowThreadProcessId', W.DWORD, W.HWND, C.POINTER(W.DWORD))
open_process = api(K, 'OpenProcess', W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
close_handle = api(K, 'CloseHandle', W.BOOL, W.HANDLE)
process_image = api(K, 'QueryFullProcessImageNameW', W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))
system_windows_directory = api(K, 'GetSystemWindowsDirectoryW', W.UINT, W.LPWSTR, W.UINT)
co_initialize = api(O, 'CoInitializeEx', W.LONG, C.c_void_p, W.DWORD)
co_uninitialize = api(O, 'CoUninitialize', None)
co_create = api(O, 'CoCreateInstance', W.LONG, C.POINTER(Guid), C.c_void_p, W.DWORD,
                C.POINTER(Guid), C.POINTER(C.c_void_p))
co_free = api(O, 'CoTaskMemFree', None, C.c_void_p)
path_from_id = api(S, 'SHGetPathFromIDListEx', W.BOOL, C.c_void_p, W.LPWSTR, W.DWORD, W.DWORD)
sequence = api(U, 'GetClipboardSequenceNumber', W.DWORD)
open_clip = api(U, 'OpenClipboard', W.BOOL, W.HWND)
close_clip = api(U, 'CloseClipboard', W.BOOL)
empty_clip = api(U, 'EmptyClipboard', W.BOOL)
get_clip = api(U, 'GetClipboardData', W.HANDLE, W.UINT)
set_clip = api(U, 'SetClipboardData', W.HANDLE, W.UINT, W.HANDLE)
has_clip = api(U, 'IsClipboardFormatAvailable', W.BOOL, W.UINT)
register_clip = api(U, 'RegisterClipboardFormatW', W.UINT, W.LPCWSTR)
alloc = api(K, 'GlobalAlloc', W.HGLOBAL, W.UINT, C.c_size_t)
mem_lock = api(K, 'GlobalLock', C.c_void_p, W.HGLOBAL)
mem_unlock = api(K, 'GlobalUnlock', W.BOOL, W.HGLOBAL)
mem_size = api(K, 'GlobalSize', C.c_size_t, W.HGLOBAL)
mem_free = api(K, 'GlobalFree', W.HGLOBAL, W.HGLOBAL)
drag_file = api(S, 'DragQueryFileW', W.UINT, W.HANDLE, W.UINT, W.LPWSTR, W.UINT)


def com_method(interface, slot, result, *arg_types):
    vtable = C.cast(interface, C.POINTER(C.POINTER(C.c_void_p)))[0]
    return C.WINFUNCTYPE(result, C.c_void_p, *arg_types)(vtable[slot])


def com_interface(references, interface, slot, *arguments):
    output = C.c_void_p()
    arg_types = [kind for kind, _ in arguments]
    values = [value for _, value in arguments]
    call = com_method(interface, slot, W.LONG, *arg_types, C.POINTER(C.c_void_p))
    if call(interface, *values, C.byref(output)) >= 0 and output:
        references.callback(com_method(output, 2, W.ULONG), output)  # IUnknown::Release
        return output
    return None


def explorer_window(hwnd):
    name = C.create_unicode_buffer(64)
    process_id = W.DWORD()
    if (not hwnd or not window_class(hwnd, name, len(name))
            or name.value not in ('CabinetWClass', 'ExploreWClass')
            or not window_process(hwnd, C.byref(process_id))):
        return False
    process = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
    if not process:
        return False
    try:
        image = C.create_unicode_buffer(32768)
        image_length = W.DWORD(len(image))
        system_dir = C.create_unicode_buffer(32768)
        return (0 < system_windows_directory(system_dir, len(system_dir)) < len(system_dir)
                and process_image(process, 0, image, C.byref(image_length))
                and Path(image.value) == Path(system_dir.value) / 'explorer.exe')
    finally:
        close_handle(process)


def view_at(view, hit):
    if not hit or not is_visible(view):
        return False
    if view == hit:
        return True
    if not is_child(view, hit):
        return False
    view_process, hit_process = W.DWORD(), W.DWORD()
    return bool(window_process(view, C.byref(view_process))
                and window_process(hit, C.byref(hit_process))
                and view_process.value == hit_process.value)


def explorer_view_directory(dispatch, point, root, hit):
    # COM 接口的槽位按 Windows SDK 的 exdisp.h、shobjidl_core.h 声明顺序。
    with ExitStack() as references:
        provider = com_interface(references, dispatch, 0,  # IUnknown::QueryInterface
                                 (C.POINTER(Guid), C.byref(IID_SERVICE_PROVIDER)))
        if not provider:
            return None
        browser = com_interface(references, provider, 3,  # IServiceProvider::QueryService
                                (C.POINTER(Guid), C.byref(SID_TOP_LEVEL_BROWSER)),
                                (C.POINTER(Guid), C.byref(IID_SHELL_BROWSER)))
        if not browser:
            return None
        frame = W.HWND()
        get_window = com_method(browser, 3, W.LONG, C.POINTER(W.HWND))  # IOleWindow::GetWindow
        if (get_window(browser, C.byref(frame)) < 0 or not frame.value
                or ancestor(frame, GA_ROOT) != root):
            return None
        view = com_interface(references, browser, 15)  # IShellBrowser::QueryActiveShellView
        if not view:
            return None
        hwnd = W.HWND()
        get_view_window = com_method(view, 3, W.LONG, C.POINTER(W.HWND))
        # 多个标签页可以共享外层窗口，实际命中可见的内容视图时才读取目录。
        if get_view_window(view, C.byref(hwnd)) < 0 or not hwnd.value or not view_at(hwnd.value, hit):
            return None
        directory = explorer_view_path(references, view)
        if not view_at(hwnd.value, window_at(point)):
            return None
        return hwnd.value, directory


def explorer_view_path(references, view):
    folder_view = com_interface(references, view, 0, (C.POINTER(Guid), C.byref(IID_FOLDER_VIEW)))
    if not folder_view:
        return None
    folder = com_interface(references, folder_view, 5,  # IFolderView::GetFolder
                           (C.POINTER(Guid), C.byref(IID_PERSIST_FOLDER_2)))
    if not folder:
        return None
    folder_id = C.c_void_p()
    get_folder_id = com_method(folder, 5, W.LONG, C.POINTER(C.c_void_p))  # IPersistFolder2::GetCurFolder
    if get_folder_id(folder, C.byref(folder_id)) < 0 or not folder_id:
        return None
    try:
        buffer = C.create_unicode_buffer(32768)
        if path_from_id(folder_id, buffer, len(buffer), 0):
            path = Path(buffer.value)
            try:
                if path.is_absolute() and path.is_dir():
                    return path
            except OSError:
                return None
    finally:
        co_free(folder_id)
    return None


def explorer_directory_at(position):
    point = W.POINT(*position)
    hit = window_at(point)
    root = ancestor(hit, GA_ROOT) if hit else None
    if not explorer_window(root):
        return None
    initialized = co_initialize(None, COINIT_APARTMENTTHREADED)
    if initialized < 0 and initialized != RPC_E_CHANGED_MODE:
        return None
    try:
        shell_windows = C.c_void_p()
        if co_create(C.byref(CLSID_SHELL_WINDOWS), None, CLSCTX_INPROC_OR_LOCAL_SERVER,
                     C.byref(IID_SHELL_WINDOWS), C.byref(shell_windows)) < 0 or not shell_windows:
            return None
        with ExitStack() as references:
            references.callback(com_method(shell_windows, 2, W.ULONG), shell_windows)
            count = W.LONG()
            get_count = com_method(shell_windows, 7, W.LONG, C.POINTER(W.LONG))
            if get_count(shell_windows, C.byref(count)) < 0:
                return None
            matches = set()
            for index in range(count.value):
                with ExitStack() as item:
                    dispatch = com_interface(item, shell_windows, 8, (Variant, Variant.index(index)))
                    if dispatch:
                        match = explorer_view_directory(dispatch, point, root, hit)
                        if match is not None:
                            matches.add(match)
                            if len(matches) > 1:
                                return None
            if len(matches) == 1:
                view, path = matches.pop()
                if view_at(view, window_at(point)):
                    return path
    finally:
        if initialized >= 0:
            co_uninitialize()
    return None


KEYS = {
    **{n: chr(n) for n in range(48, 58)}, **{n: chr(n) for n in range(65, 91)},
    **{0x70 + n: f'f{n + 1}' for n in range(24)}, **{0x60 + n: f'num-{n}' for n in range(10)},
    0x08: 'backspace', 0x09: 'tab', 0x0D: 'enter', 0x1B: 'escape', 0x20: 'space',
    0x21: 'page-up', 0x22: 'page-down', 0x23: 'end', 0x24: 'home', 0x25: 'left', 0x26: 'up',
    0x27: 'right', 0x28: 'down', 0x2D: 'insert', 0x2E: 'delete', 0x14: 'caps', 0x5B: 'cmd',
    0x5C: 'right-cmd', 0x6A: 'num-multiply', 0x6B: 'num-add', 0x6D: 'num-subtract',
    0x6E: 'num-decimal', 0x6F: 'num-divide', 0x90: 'num-lock', 0xA0: 'shift', 0xA1: 'right-shift',
    0xA2: 'ctrl', 0xA3: 'right-ctrl', 0xA4: 'alt', 0xA5: 'right-alt', 0xBA: ';', 0xBB: '=',
    0xBC: ',', 0xBD: '-', 0xBE: '.', 0xBF: '/', 0xC0: '`', 0xDB: '[', 0xDC: '\\',
    0xDD: ']', 0xDE: "'", 0x10: 'shift', 0x11: 'ctrl', 0x12: 'alt',
}
CODES = {name: code for code, name in KEYS.items() if code not in (0x10, 0x11, 0x12)}
CODES['num-enter'] = 0x0D
EXTENDED = {'num-enter', 'num-divide', 'right-ctrl', 'right-alt', 'page-up', 'page-down', 'home',
            'end', 'left', 'right', 'up', 'down', 'delete', 'insert', 'cmd', 'right-cmd'}
MOUSE_MESSAGES = {
    0x0201: ('left', True), 0x0202: ('left', False), 0x0204: ('right', True), 0x0205: ('right', False),
    0x0207: ('middle', True), 0x0208: ('middle', False), 0x020B: ('extra', True), 0x020C: ('extra', False),
}
MOUSE_FLAGS = {'left': (0x0002, 0x0004, 0), 'right': (0x0008, 0x0010, 0),
               'middle': (0x0020, 0x0040, 0), 'back': (0x0080, 0x0100, 1), 'forward': (0x0080, 0x0100, 2)}


class Windows:
    system = 'Windows'

    def __init__(self):
        if hasattr(U, 'SetProcessDpiAwarenessContext'):
            api(U, 'SetProcessDpiAwarenessContext', W.BOOL, C.c_void_p)(C.c_void_p(-4))
        self.ready = False
        self.active = True
        self.reason = '正在初始化 Windows 输入。'
        self.selected = None
        self.bounds = self.displays()
        self.thread = None
        self.worker = None
        self.stopping = threading.Event()
        self.hwnd = None
        self.cursor_window = None
        self.cursor_anchor = None
        self.pending_anchor = None
        self.raw_supported = False
        self.raw_relative = False
        self.raw_capture = False
        self.raw_capture_tick = 0
        self.raw_waiting_since = None
        self.raw_retry_after = 0
        self.drop_lock = threading.Lock()
        self.injection_lock = threading.Lock()
        self.injections = {}
        self.injection_serial = 0
        self.formats = {name: register_clip(name) for name in ('PNG', 'UniformResourceLocatorW')}

    def displays(self):
        result = {}

        @MONITORENUM
        def record(monitor, _dc, _rect, _value):
            info = MonitorInfo()
            info.size = C.sizeof(info)
            if get_monitor(monitor, C.byref(info)):
                box = info.monitor
                result[info.name] = Rect(box.left, box.top, box.right - box.left, box.bottom - box.top)
                if info.flags & 1 and self.selected is None:
                    self.selected = info.name
            return True

        enum_monitors(None, None, record, 0)
        return result or {'1': Rect(0, 0, get_metrics(0), get_metrics(1))}

    def refresh(self):
        self.bounds = self.displays()

    def rect(self):
        bounds = self.bounds
        return bounds.get(self.selected) or next(iter(bounds.values()))

    def permission(self):
        return None

    def start(self, callback, session):
        self.callback, self.session = callback, session
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def run(self):
        self.thread = thread_id()
        paused = set()

        @WNDPROC
        def window(hwnd, message, detail, param):
            if message == WM_INPUT:
                self.raw_mouse(param)
                return def_window(hwnd, message, detail, param)
            if message == WM_SETCURSOR and hwnd == self.cursor_window:
                set_cursor(None)
                return True
            if message in (WM_SESSION, WM_POWER):
                if message == WM_SESSION and detail in (6, 7):
                    paused.add('session')
                elif message == WM_SESSION and detail in (5, 8):
                    paused.discard('session')
                elif message == WM_POWER and detail == 4:
                    paused.add('sleep')
                elif message == WM_POWER and detail in (7, 18):
                    paused.discard('sleep')
                active = not paused
                if active != self.active:
                    self.active = active
                    self.session(active)
                return True if message == WM_POWER else 0
            if message == WM_END:
                destroy_window(hwnd)
                return 0
            if message == WM_DESTROY and hwnd == self.hwnd:
                post_quit(0)
                return 0
            return def_window(hwnd, message, detail, param)

        module = instance(None)
        name = 'GGlink.NativeWindow'
        config = WindowClass(0, window, 0, 0, module, None, None, None, None, name)
        if not register_class(C.byref(config)):
            self.reason = 'Windows 无法注册输入窗口。'
            return
        self.hwnd = create_window(0, name, 'GGlink', 0, 0, 0, 0, 0, None, None, module, None)
        if not self.hwnd:
            self.reason = 'Windows 无法创建输入窗口。'
            return
        raw_device = RawInputDevice(0x01, 0x02, RIDEV_INPUTSINK, self.hwnd)
        raw_registered = register_raw_input(C.byref(raw_device), 1, C.sizeof(raw_device))
        self.raw_supported = bool(raw_registered)
        cursor_window = create_window(WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE,
                                      name, 'GGlink', WS_POPUP, 0, 0, 1, 1, None, None, module, None)
        if cursor_window and set_window_alpha(cursor_window, 0, 1, LWA_ALPHA):
            self.cursor_window = cursor_window
        registered = register_session(self.hwnd, 0)
        mouse_cb, key_cb = HOOK(self.mouse), HOOK(self.key)
        mouse, key = hook(14, mouse_cb, module, 0), hook(13, key_cb, module, 0)
        prior_cursor = None
        try:
            if self.stopping.is_set():
                return
            self.ready = bool(mouse and key and registered)
            self.reason = '' if self.ready else 'Windows 输入钩子或锁屏通知不可用。请重新启动 GGlink。'
            message = W.MSG()
            while get_message(C.byref(message), None, 0, 0) > 0:
                if not message.hWnd and message.message == WM_INJECT:
                    self.dispatch_input(message.wParam)
                elif not message.hWnd and self.cursor_window:
                    if message.message == WM_HIDE:
                        x, y = C.c_ssize_t(message.wParam).value, C.c_ssize_t(message.lParam).value
                        if set_window_pos(self.cursor_window, HWND_TOPMOST, x - 1, y - 1, 3, 3,
                                          SWP_NOACTIVATE | SWP_SHOWWINDOW):
                            prior_cursor = set_cursor(None)
                    elif message.message == WM_SHOW:
                        set_window_pos(self.cursor_window, None, 0, 0, 0, 0,
                                       SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_HIDEWINDOW)
                        if prior_cursor:
                            set_cursor(prior_cursor)
                            prior_cursor = None
                dispatch(C.byref(message))
        finally:
            if prior_cursor:
                set_cursor(prior_cursor)
            self.ready = False
            self.cursor_window = None
            self.raw_capture = self.raw_supported = False
            if raw_registered:
                remove = RawInputDevice(raw_device.usage_page, raw_device.usage, RIDEV_REMOVE, None)
                register_raw_input(C.byref(remove), 1, C.sizeof(remove))
            with self.injection_lock:
                self.thread = None
                self.injections.clear()
            if cursor_window:
                destroy_window(cursor_window)
            if mouse:
                unhook(mouse)
            if key:
                unhook(key)
            if registered:
                unregister_session(self.hwnd)
            destroy_window(self.hwnd)

    def raw_mouse(self, handle):
        if not self.active or not self.raw_supported:
            return
        report = RawInput()
        size = W.UINT(C.sizeof(report))
        received = get_raw_input(handle, RID_INPUT, C.byref(report), C.byref(size), C.sizeof(RawInputHeader))
        if received != C.sizeof(report) or report.header.kind != 0:
            return
        mouse = report.mouse
        if mouse.extra == MARKER or not (mouse.dx or mouse.dy):
            return
        self.raw_relative = not (mouse.flags & MOUSE_MOVE_ABSOLUTE)
        if (self.raw_capture and self.raw_relative
                and C.c_int32(get_message_time() - self.raw_capture_tick).value >= 0):
            self.raw_waiting_since = None
            self.callback('relative-move', mouse.dx, mouse.dy)

    def mouse(self, code, message, pointer):
        if code >= 0 and self.active:
            data = C.cast(pointer, C.POINTER(MouseHook)).contents
            if not data.flags & 1 and data.extra != MARKER:
                blocked = False
                if message == 0x0200:
                    if self.raw_capture:
                        now = time.monotonic()
                        if self.raw_waiting_since is None:
                            self.raw_waiting_since = now
                        elif now - self.raw_waiting_since >= RAW_INPUT_TIMEOUT:
                            # 短暂回退到原有采样，继续监听设备恢复提交相对报告。
                            self.raw_retry_after = now + RAW_INPUT_RETRY_DELAY
                            self.callback('capture-lost')
                            return next_hook(None, code, message, pointer)
                    x, y = data.pt.x, data.pt.y
                    anchor = self.cursor_anchor
                    dx, dy = (x - anchor[0], y - anchor[1]) if anchor is not None else (0, 0)
                    blocked = self.callback('move', x, y, dx, dy)
                elif message in MOUSE_MESSAGES:
                    button, down = MOUSE_MESSAGES[message]
                    if button == 'extra':
                        button = 'back' if data.mouseData >> 16 == 1 else 'forward'
                    blocked = self.callback('button', button, down)
                elif message in (0x020A, 0x020E):
                    delta = C.c_int16(data.mouseData >> 16).value / 120
                    blocked = self.callback('scroll', delta if message == 0x020E else 0,
                                            delta if message == 0x020A else 0)
                if blocked:
                    return 1
        return next_hook(None, code, message, pointer)

    def key(self, code, message, pointer):
        if code >= 0 and self.active:
            data = C.cast(pointer, C.POINTER(KeyHook)).contents
            if not data.flags & 0x10 and data.extra != MARKER:
                key = 'num-enter' if data.vk == 0x0D and data.flags & 1 else KEYS.get(data.vk)
                if key and self.callback('key', key, not bool(data.flags & 0x80)):
                    return 1
        return next_hook(None, code, message, pointer)

    def dispatch_input(self, serial):
        with self.injection_lock:
            queued = self.injections.pop(serial, None)
        if queued is None:
            return
        event, abort_on_failure, anchor = queued
        if send_input(1, C.byref(event), C.sizeof(event)):
            if anchor is not None:
                with self.injection_lock:
                    if self.pending_anchor is anchor:
                        self.cursor_anchor = anchor
                        self.pending_anchor = None
        elif abort_on_failure:
            with self.injection_lock:
                self.injections.clear()
            self.callback('capture-lost')

    def queue_input(self, event, abort_on_failure=False, anchor=None):
        # 在安装钩子的线程执行 SendInput，避免网络线程持有输入锁时等待钩子回调。
        with self.injection_lock:
            if not self.thread:
                return False
            self.injection_serial += 1
            serial = self.injection_serial
            self.injections[serial] = event, abort_on_failure, anchor
            if post_thread(self.thread, WM_INJECT, serial, 0):
                return True
            self.injections.pop(serial)
            return False

    def inject(self, kind, *values, abort_on_failure=True, anchor=None):
        event = NativeInput()
        if kind == 'key':
            code, down = values
            vk = CODES.get(code)
            if vk is None:
                return
            event.type = 1
            flags = (0 if down else 2) | (1 if code in EXTENDED else 0)
            event.value.key = KeyInput(vk, 0, flags, 0, MARKER)
        else:
            if kind == 'move':
                x, y = values
                sx, sy, width, height = (get_metrics(i) for i in (76, 77, 78, 79))
                ax = round(clamp((x - sx) * 65535 / max(1, width - 1), 0, 65535))
                ay = round(clamp((y - sy) * 65535 / max(1, height - 1), 0, 65535))
                event.value.mouse = MouseInput(ax, ay, 0, 0xC001, 0, MARKER)
            elif kind == 'scroll':
                dx, dy = values
                if dx:
                    horizontal = NativeInput()
                    horizontal.value.mouse = MouseInput(0, 0, round(dx * 120), 0x1000, 0, MARKER)
                    self.queue_input(horizontal)
                if not dy:
                    return
                event.value.mouse = MouseInput(0, 0, round(dy * 120), 0x0800, 0, MARKER)
            else:
                button, down = values
                spec = MOUSE_FLAGS.get(button)
                if not spec:
                    return
                event.value.mouse = MouseInput(0, 0, spec[2], spec[0 if down else 1], 0, MARKER)
        return self.queue_input(event, abort_on_failure=kind == 'move' and abort_on_failure, anchor=anchor)

    def capture_cursor(self, point, _side):
        if not self.ready or not self.active:
            return False
        if self.raw_supported and self.raw_relative and time.monotonic() >= self.raw_retry_after:
            # 鼠标停在接缝处，相对设备的原始位移不受本机屏幕边缘限制。
            self.raw_capture_tick = get_tick_count()
            self.raw_waiting_since = None
            self.raw_capture = True
            cursor = W.POINT()
            if self.cursor_window and get_cursor_pos(C.byref(cursor)):
                post_thread(self.thread, WM_HIDE, ULONG_PTR(cursor.x).value, cursor.y)
            return True
        rect = self.rect()
        x, y = point
        # 两轴都留出采样距离，避免从屏角切换后横移或纵移被屏幕边缘截断。
        margin_x, margin_y = min(96, rect.w // 3), min(96, rect.h // 3)
        x = clamp(x, rect.x + margin_x, rect.x + rect.w - 1 - margin_x)
        y = clamp(y, rect.y + margin_y, rect.y + rect.h - 1 - margin_y)
        if self.cursor_window:
            post_thread(self.thread, WM_HIDE, ULONG_PTR(x).value, y)
        anchor = (x, y)
        with self.injection_lock:
            self.pending_anchor = anchor
        if not self.inject('move', x, y, anchor=anchor):
            self.release_cursor(point)
            return False
        return True

    def release_cursor(self, point):
        self.raw_capture = False
        self.raw_waiting_since = None
        with self.injection_lock:
            self.pending_anchor = None
            self.cursor_anchor = None
        if self.thread:
            post_thread(self.thread, WM_SHOW, 0, 0)
        self.inject('move', *point, abort_on_failure=False)

    def foreground(self):
        return foreground()

    def drop_directory(self, position):
        # 资源管理器响应缓慢时，避免在接收线程内积累新的 COM 查询。
        if not self.active or not self.drop_lock.acquire(blocking=False):
            return None
        try:
            return explorer_directory_at(position)
        finally:
            self.drop_lock.release()

    def can_paste_files(self):
        name = C.create_unicode_buffer(64)
        hwnd = self.foreground()
        return bool(hwnd and window_class(hwnd, name, len(name))
                    and name.value in ('CabinetWClass', 'ExploreWClass', 'Progman', 'WorkerW'))

    def paste(self):
        held = bool(U.GetAsyncKeyState(0x11) & 0x8000)
        if not held:
            self.inject('key', 'ctrl', True)
        self.inject('key', 'V', True)
        self.inject('key', 'V', False)
        if not held:
            self.inject('key', 'ctrl', False)

    @contextmanager
    def clipboard(self):
        for _ in range(4):
            if open_clip(self.hwnd):
                break
            time.sleep(.015)
        else:
            raise OSError('Windows 剪贴板正忙')
        try:
            yield
        finally:
            close_clip()

    @staticmethod
    def read_format(kind):
        handle = get_clip(kind)
        if not handle or not 0 < mem_size(handle) <= 80 * 1024 * 1024:
            return None
        pointer = mem_lock(handle)
        if not pointer:
            return None
        try:
            return C.string_at(pointer, mem_size(handle))
        finally:
            mem_unlock(handle)

    @staticmethod
    def write_format(kind, data):
        handle = alloc(0x0042, len(data))
        if not handle:
            raise OSError('无法分配 Windows 剪贴板内存')
        pointer = mem_lock(handle)
        if pointer:
            C.memmove(pointer, data, len(data))
            mem_unlock(handle)
            if set_clip(kind, handle):
                return
        mem_free(handle)
        raise OSError('写入 Windows 剪贴板失败')

    def clip_sequence(self):
        return sequence()

    def clip_read(self):
        with self.clipboard():
            file_handle = get_clip(CF_HDROP) if has_clip(CF_HDROP) else None
            if file_handle:
                files = []
                for i in range(min(251, drag_file(file_handle, 0xFFFFFFFF, None, 0))):
                    length = drag_file(file_handle, i, None, 0)
                    target = C.create_unicode_buffer(length + 1)
                    if drag_file(file_handle, i, target, length + 1):
                        files.append(target.value)
                return 'files', files
            png = self.read_format(self.formats['PNG']) if has_clip(self.formats['PNG']) else None
            if png:
                return 'image', png
            for kind in (CF_DIBV5, CF_DIB):
                if has_clip(kind):
                    dib = self.read_format(kind)
                    if dib:
                        with Image.open(io.BytesIO(dib), formats=('DIB',)) as image:
                            output = io.BytesIO()
                            image.save(output, 'PNG')
                            return 'image', output.getvalue()
            for kind in (CF_UNICODETEXT, self.formats['UniformResourceLocatorW']):
                if has_clip(kind):
                    value = self.read_format(kind)
                    if value:
                        return 'text', value.decode('utf-16-le', errors='replace').partition('\0')[0].encode()
        return None

    def clip_write(self, kind, data):
        with self.clipboard():
            if not self.hwnd or not empty_clip():
                raise OSError('无法取得 Windows 剪贴板所有权')
            if kind == 'text':
                self.write_format(CF_UNICODETEXT, (data.decode() + '\0').encode('utf-16-le'))
            elif kind == 'files':
                header = struct.pack('<IiiII', 20, 0, 0, 0, 1)
                self.write_format(CF_HDROP, header + ('\0'.join(data) + '\0\0').encode('utf-16-le'))
            else:
                self.write_format(self.formats['PNG'], data)
                with Image.open(io.BytesIO(data), formats=('PNG',)) as image:
                    output = io.BytesIO()
                    image.convert('RGB').save(output, 'BMP')
                    self.write_format(CF_DIB, output.getvalue()[14:])

    def close(self):
        self.stopping.set()
        if self.worker and self.worker.is_alive():
            thread = self.thread
            if thread:
                post_thread(thread, WM_SHOW, 0, 0)
                post_thread(thread, WM_QUIT, 0, 0)
            self.worker.join(timeout=2)
