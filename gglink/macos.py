import ctypes
import io
import os
import subprocess
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import AppKit as A
import Quartz as Q
import objc
from CoreFoundation import (CFMachPortCreateRunLoopSource, CFRunLoopAddSource, CFRunLoopGetCurrent,
                            CFRunLoopRemoveSource, CFRunLoopRunInMode, CFRunLoopStop,
                            kCFRunLoopCommonModes, kCFRunLoopDefaultMode)
from Foundation import (NSAppleScript, NSBlockOperation, NSData, NSDistributedNotificationCenter,
                        NSOperationQueue, NSURL)
from Quartz import CGEventTapCreate, CGEventTapEnable, CGPreflightListenEventAccess, CGPreflightPostEventAccess
from PIL import Image

from .layout import Rect, clamp


KEYS = {
    0: 'A', 1: 'S', 2: 'D', 3: 'F', 4: 'H', 5: 'G', 6: 'Z', 7: 'X', 8: 'C', 9: 'V',
    11: 'B', 12: 'Q', 13: 'W', 14: 'E', 15: 'R', 16: 'Y', 17: 'T', 18: '1', 19: '2',
    20: '3', 21: '4', 22: '6', 23: '5', 24: '=', 25: '9', 26: '7', 27: '-', 28: '8',
    29: '0', 30: ']', 31: 'O', 32: 'U', 33: '[', 34: 'I', 35: 'P', 36: 'enter', 37: 'L',
    38: 'J', 39: "'", 40: 'K', 41: ';', 42: '\\', 43: ',', 44: '/', 45: 'N', 46: 'M',
    47: '.', 48: 'tab', 49: 'space', 50: '`', 51: 'backspace', 53: 'escape', 54: 'right-cmd',
    55: 'cmd', 56: 'shift', 57: 'caps', 58: 'alt', 59: 'ctrl', 60: 'right-shift',
    61: 'right-alt', 62: 'right-ctrl', 64: 'f17', 65: 'num-decimal', 67: 'num-multiply',
    69: 'num-add', 71: 'num-lock', 75: 'num-divide', 76: 'num-enter', 78: 'num-subtract',
    82: 'num-0', 83: 'num-1', 84: 'num-2', 85: 'num-3', 86: 'num-4', 87: 'num-5',
    88: 'num-6', 89: 'num-7', 91: 'num-8', 92: 'num-9', 96: 'f5', 97: 'f6', 98: 'f7',
    99: 'f3', 100: 'f8', 101: 'f9', 103: 'f11', 105: 'f13', 107: 'f14', 109: 'f10',
    111: 'f12', 113: 'f15', 115: 'home', 116: 'page-up', 117: 'delete', 118: 'f4',
    119: 'end', 120: 'f2', 121: 'page-down', 122: 'f1', 123: 'left', 124: 'right',
    125: 'down', 126: 'up',
}
CODES = {name: code for code, name in KEYS.items()}
FLAGS = {'ctrl': Q.kCGEventFlagMaskControl, 'cmd': Q.kCGEventFlagMaskCommand,
         'alt': Q.kCGEventFlagMaskAlternate, 'shift': Q.kCGEventFlagMaskShift}
MOUSE_TYPES = {
    Q.kCGEventLeftMouseDown: ('left', True), Q.kCGEventLeftMouseUp: ('left', False),
    Q.kCGEventRightMouseDown: ('right', True), Q.kCGEventRightMouseUp: ('right', False),
    Q.kCGEventOtherMouseDown: ('other', True), Q.kCGEventOtherMouseUp: ('other', False),
}
MOVES = (Q.kCGEventMouseMoved, Q.kCGEventLeftMouseDragged, Q.kCGEventRightMouseDragged,
         Q.kCGEventOtherMouseDragged)
KEY_TYPES = (Q.kCGEventKeyDown, Q.kCGEventKeyUp, Q.kCGEventFlagsChanged)
MARKER = 0x47474C494E4B
CURSOR_CHECK_INTERVAL = 1 / 120
CURSOR_FAILURE_LIMIT = 3
CURSOR_DRIFT_LIMIT = 8
FINDER_BUNDLE = 'com.apple.finder'
RENAME_EXCL = 0x00000004
CF_UTF8 = 0x08000100
AX_VALUE_RECT = 3
FINDER_AUTOMATION_CONSENT_REQUIRED = -1744
PRIVACY_PANES = {
    'accessibility': ('辅助功能', 'Privacy_Accessibility', CGPreflightPostEventAccess),
    'input-monitoring': ('输入监控', 'Privacy_ListenEvent', CGPreflightListenEventAccess),
}


def _system_function(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


_rename_exclusive = _system_function(ctypes.CDLL(None, use_errno=True), 'renamex_np', ctypes.c_int,
                                     ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)


def rename_drop_item(source, target):
    if _rename_exclusive(os.fsencode(source), os.fsencode(target), RENAME_EXCL):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


class _Accessibility:
    def __init__(self):
        services = ctypes.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
        foundation = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        ref, number, real = ctypes.c_void_p, ctypes.c_int, ctypes.c_float
        out_ref = ctypes.POINTER(ref)
        self.trusted = _system_function(services, 'AXIsProcessTrusted', ctypes.c_bool)
        self.system = _system_function(services, 'AXUIElementCreateSystemWide', ref)
        self.timeout = _system_function(services, 'AXUIElementSetMessagingTimeout', number, ref, real)
        self.element_at = _system_function(services, 'AXUIElementCopyElementAtPosition', number,
                                           ref, real, real, out_ref)
        self.get_pid = _system_function(services, 'AXUIElementGetPid', number, ref, ctypes.POINTER(number))
        self.get_attribute = _system_function(services, 'AXUIElementCopyAttributeValue', number, ref, ref, out_ref)
        self.get_value = _system_function(services, 'AXValueGetValue', ctypes.c_bool, ref, ctypes.c_uint, ref)
        self.make_string = _system_function(foundation, 'CFStringCreateWithCString', ref,
                                            ref, ctypes.c_char_p, ctypes.c_uint)
        self.type_id = _system_function(foundation, 'CFGetTypeID', ctypes.c_ulong, ref)
        self.string_type = _system_function(foundation, 'CFStringGetTypeID', ctypes.c_ulong)()
        self.url_type = _system_function(foundation, 'CFURLGetTypeID', ctypes.c_ulong)()
        self.value_type = _system_function(services, 'AXValueGetTypeID', ctypes.c_ulong)()
        self.equal = _system_function(foundation, 'CFEqual', ctypes.c_bool, ref, ref)
        self.release = _system_function(foundation, 'CFRelease', None, ref)

    def attribute(self, element, name, refs):
        key = self.make_string(None, name.encode('ascii'), CF_UTF8)
        if not key:
            return None
        try:
            value = ctypes.c_void_p()
            if self.get_attribute(element, key, ctypes.byref(value)) or not value.value:
                return None
        finally:
            self.release(key)
        refs.callback(self.release, value.value)
        return value.value

    def text(self, value):
        if value and self.type_id(value) == self.string_type:
            return str(objc.objc_object(c_void_p=value))
        return None

    def window_at(self, position, refs):
        if not self.trusted():
            return None
        system = self.system()
        if not system:
            return None
        refs.callback(self.release, system)
        # 系统范围的命中测试遵循窗口层叠顺序，防止落点穿透其他应用窗口。
        self.timeout(system, .15)
        element = ctypes.c_void_p()
        if self.element_at(system, *position, ctypes.byref(element)) or not element.value:
            return None
        refs.callback(self.release, element.value)
        pid = ctypes.c_int()
        if self.get_pid(element, ctypes.byref(pid)):
            return None
        app = A.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid.value)
        if not app or app.bundleIdentifier() != FINDER_BUNDLE:
            return None
        window = self.attribute(element, 'AXWindow', refs) or element.value
        role = self.text(self.attribute(window, 'AXRole', refs))
        subrole = self.text(self.attribute(window, 'AXSubrole', refs))
        top = self.attribute(element, 'AXTopLevelUIElement', refs)
        if role == 'AXWindow' and subrole == 'AXStandardWindow' and (not top or self.equal(top, window)):
            return pid.value, window
        return None

    def directory_url(self, window, refs):
        for name in ('AXDocument', 'AXURL'):
            value = self.attribute(window, name, refs)
            if value and self.type_id(value) == self.url_type:
                return objc.objc_object(c_void_p=value)
            text = self.text(value)
            if text:
                return NSURL.URLWithString_(text)
        return None

    def bounds(self, window, refs):
        # AXFrame 是全局屏幕矩形，与 Finder 脚本窗口的 bounds 均从左上角计。
        value = self.attribute(window, 'AXFrame', refs)
        rect = (ctypes.c_double * 4)()
        if value and self.type_id(value) == self.value_type and self.get_value(value, AX_VALUE_RECT, ctypes.byref(rect)):
            x, y, width, height = rect
            if width > 0 and height > 0:
                return tuple(round(side) for side in (x, y, x + width, y + height))
        return None


_AX = _Accessibility()


class _AppleEventAddress(ctypes.Structure):
    _fields_ = [('descriptor_type', ctypes.c_uint32), ('data_handle', ctypes.c_void_p)]


_apple_events = ctypes.CDLL('/System/Library/Frameworks/CoreServices.framework/CoreServices')
_address_pointer = ctypes.POINTER(_AppleEventAddress)
_create_ae_address = _system_function(_apple_events, 'AECreateDesc', ctypes.c_short,
                                      ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, _address_pointer)
_dispose_ae_address = _system_function(_apple_events, 'AEDisposeDesc', ctypes.c_short, _address_pointer)
_check_ae_access = _system_function(_apple_events, 'AEDeterminePermissionToAutomateTarget', ctypes.c_int32,
                                    _address_pointer, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_bool)


def _finder_automation_status(pid, ask=False):
    address, process = _AppleEventAddress(), ctypes.c_int(pid)
    error = _create_ae_address(int.from_bytes(b'kpid', 'big'), ctypes.byref(process), ctypes.sizeof(process),
                               ctypes.byref(address))
    if error:
        return error
    try:
        return _check_ae_access(ctypes.byref(address), int.from_bytes(b'core', 'big'),
                                int.from_bytes(b'getd', 'big'), ask)
    finally:
        _dispose_ae_address(ctypes.byref(address))


def _finder_directory_script(bounds):
    # Finder 的脚本窗口 ID 与辅助功能对象没有公开的对应关系。仅接受边界唯一匹配的窗口。
    frame = ', '.join(map(str, bounds))
    return f'''tell application id "{FINDER_BUNDLE}"
        with timeout of 1 second
            set expectedBounds to {{{frame}}}
            set exactMatches to {{}}
            set windowBounds to bounds of every Finder window
            set windowIDs to id of every Finder window
            if (count of windowBounds) is not (count of windowIDs) then return missing value
            repeat with windowIndex from 1 to (count of windowIDs)
                if ((item windowIndex of windowBounds) as list) is expectedBounds then
                    set viewerID to item windowIndex of windowIDs
                    if (get collapsed of Finder window id viewerID) is false then
                        set end of exactMatches to viewerID
                    end if
                end if
            end repeat
            if (count of exactMatches) is not 1 then return missing value
            set viewerID to item 1 of exactMatches
            if ((get bounds of Finder window id viewerID) as list) is not expectedBounds then return missing value
            set destinationFolder to target of Finder window id viewerID
            if (class of destinationFolder is folder) or (class of destinationFolder is disk) then
                return URL of destinationFolder
            end if
            return missing value
        end timeout
    end tell'''


def _finder_directory_url(bounds):
    completed = threading.Event()
    result = []

    def query():
        try:
            script = NSAppleScript.alloc().initWithSource_(_finder_directory_script(bounds))
            reply, _ = script.executeAndReturnError_(None)
            value = reply.stringValue() if reply else None
            if value:
                result.append(str(value))
        finally:
            completed.set()

    if threading.current_thread() is threading.main_thread():
        query()
    else:
        # Finder 脚本在主线程运行。网络线程只等待当前落点，超时即取消本次接收。
        operation = NSBlockOperation.blockOperationWithBlock_(query)
        NSOperationQueue.mainQueue().addOperation_(operation)
        if not completed.wait(1.5):
            operation.cancel()
            return None
    return NSURL.URLWithString_(result[0]) if result else None


def _file_directory(url):
    if (url is None or not url.isFileURL() or url.host() not in (None, '', 'localhost')
            or url.query() is not None or url.fragment() is not None or not url.path()):
        return None
    path = Path(str(url.path()))
    try:
        return path if path.is_absolute() and path.is_dir() else None
    except OSError:
        return None


class MacOS:
    system = 'Darwin'
    async_cursor_capture = True

    def __init__(self):
        self.selected = str(Q.CGMainDisplayID())
        self.bounds = self.displays()
        self.ready = False
        self.active = True
        self.reason = '等待启用辅助功能和输入监控权限。'
        self.permissions = dict.fromkeys(PRIVACY_PANES, False)
        self.hook = None
        self.loop = None
        self.worker = None
        self.stop = threading.Event()
        self.observers = []
        self.modifiers = set()
        self.buttons = set()
        self.click = {}
        self.physical_flags = set()
        self.cursor_display = None
        self.cursor_anchor = None
        self.cursor_parked = False
        self.cursor_failures = 0
        self.cursor_capture = None
        self.cursor_release = None
        self.cursor_releasing = False
        self.cursor_motion_epoch = 0
        self.cursor_condition = threading.Condition()
        self.cursor_worker = None
        self.finder_permission_lock = threading.Lock()
        self.event_source = Q.CGEventSourceCreate(Q.kCGEventSourceStatePrivate)
        if self.event_source:
            Q.CGEventSourceSetLocalEventsSuppressionInterval(self.event_source, 0)

    def displays(self):
        error, ids, _ = Q.CGGetActiveDisplayList(32, None, None)
        if error:
            ids = [Q.CGMainDisplayID()]
        result = {}
        for device in ids:
            box = Q.CGDisplayBounds(device)
            result[str(device)] = Rect(round(box.origin.x), round(box.origin.y),
                                       round(box.size.width), round(box.size.height))
        return result

    def refresh(self):
        current = self.displays()
        if current:
            self.bounds = current

    def rect(self):
        bounds = self.bounds
        return bounds.get(self.selected) or next(iter(bounds.values()), Rect(0, 0, 1600, 1000))

    def permission(self, kind):
        if kind not in PRIVACY_PANES:
            raise ValueError('请选择要打开的 Mac 权限。')
        label, pane, _ = PRIVACY_PANES[kind]
        try:
            subprocess.run(['/usr/bin/open', f'x-apple.systempreferences:com.apple.preference.security?{pane}'],
                           capture_output=True, timeout=4, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f'无法打开系统设置。请进入「隐私与安全性」中的「{label}」。') from error

    def check_permissions(self):
        self.permissions = {kind: bool(check()) for kind, (_, _, check) in PRIVACY_PANES.items()}
        missing = [PRIVACY_PANES[kind][0] for kind, granted in self.permissions.items() if not granted]
        if missing:
            self.reason = f'请在系统设置中允许 GGlink 使用{"和".join(missing)}。'
            return False
        return True

    def start(self, callback, session):
        self.callback, self.session = callback, session
        self.cursor_worker = threading.Thread(target=self.run_cursor, daemon=True)
        self.cursor_worker.start()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def set_session(self, active):
        if active != self.active:
            self.active = active
            self.physical_flags.clear()
            self.session(active)

    def run(self):
        with objc.autorelease_pool():
            self.loop = CFRunLoopGetCurrent()
            workspace = A.NSWorkspace.sharedWorkspace().notificationCenter()
            center = NSDistributedNotificationCenter.defaultCenter()
            names = (
                (workspace, A.NSWorkspaceWillSleepNotification, False),
                (workspace, A.NSWorkspaceDidWakeNotification, True),
                (workspace, A.NSWorkspaceSessionDidResignActiveNotification, False),
                (workspace, A.NSWorkspaceSessionDidBecomeActiveNotification, True),
                (center, 'com.apple.screenIsLocked', False),
                (center, 'com.apple.screenIsUnlocked', True),
            )
            paused = set()
            pairs = ('sleep', 'sleep', 'session', 'session', 'lock', 'lock')

            def notify(name, active):
                if active:
                    paused.discard(name)
                else:
                    paused.add(name)
                self.set_session(not paused)

            for (notification_center, name, active), category in zip(names, pairs):
                token = notification_center.addObserverForName_object_queue_usingBlock_(
                    name, None, None, lambda _, n=category, a=active: notify(n, a))
                self.observers.append((notification_center, token))
            mask = sum(1 << kind for kind in (*MOVES, *MOUSE_TYPES, *KEY_TYPES, Q.kCGEventScrollWheel))
            source = None
            try:
                while not self.stop.is_set():
                    if not self.hook and self.check_permissions():
                        self.hook = CGEventTapCreate(Q.kCGHIDEventTap, Q.kCGHeadInsertEventTap,
                                                     Q.kCGEventTapOptionDefault, mask, self.event, None)
                        if not self.hook:
                            self.hook = CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap,
                                                         Q.kCGEventTapOptionDefault, mask, self.event, None)
                        if self.hook:
                            source = CFMachPortCreateRunLoopSource(None, self.hook, 0)
                            CFRunLoopAddSource(self.loop, source, kCFRunLoopCommonModes)
                            CGEventTapEnable(self.hook, True)
                            self.ready = True
                            self.reason = ''
                        else:
                            self.reason = '权限已开启。请退出并重新打开 GGlink 以启用键鼠。'
                    CFRunLoopRunInMode(kCFRunLoopDefaultMode, .5, False)
                    if not source:
                        self.stop.wait(.35)
            finally:
                if source:
                    CFRunLoopRemoveSource(self.loop, source, kCFRunLoopCommonModes)
                if self.hook:
                    CGEventTapEnable(self.hook, False)
                self.release_cursor(None)
                for center, token in self.observers:
                    center.removeObserver_(token)

    def event(self, _proxy, kind, event, _context):
        if kind in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
            if self.hook:
                CGEventTapEnable(self.hook, True)
            self.physical_flags.clear()
            self.callback('capture-lost')
            return event
        value = lambda field: Q.CGEventGetIntegerValueField(event, field)
        if not self.active or value(Q.kCGEventSourceUserData) == MARKER:
            return event
        blocked = False
        if kind in MOVES:
            epoch = self.cursor_motion_epoch
            x, y = Q.CGEventGetLocation(event)
            dx, dy = value(Q.kCGMouseEventDeltaX), value(Q.kCGMouseEventDeltaY)
            if epoch != self.cursor_motion_epoch:
                epoch = None
            blocked = self.callback('move', x, y, dx, dy, epoch)
            anchor = self.cursor_anchor
            if blocked and anchor is not None:
                Q.CGEventSetLocation(event, anchor)
        elif kind in KEY_TYPES:
            keycode = value(Q.kCGKeyboardEventKeycode)
            code = KEYS.get(keycode)
            if code:
                down = kind == Q.kCGEventKeyDown
                if kind == Q.kCGEventFlagsChanged:
                    flag = FLAGS.get(code.removeprefix('right-'), Q.kCGEventFlagMaskAlphaShift)
                    down = bool(Q.CGEventGetFlags(event) & flag) and code not in self.physical_flags
                    if code == 'caps':
                        blocked = self.callback('key', code, True)
                        self.callback('key', code, False)
                        return None if blocked else event
                    if down:
                        self.physical_flags.add(code)
                    else:
                        self.physical_flags.discard(code)
                blocked = self.callback('key', code, down)
            else:
                down = kind == Q.kCGEventKeyDown
                if kind == Q.kCGEventFlagsChanged:
                    if keycode == 63:  # kVK_Function
                        down = bool(Q.CGEventGetFlags(event) & Q.kCGEventFlagMaskSecondaryFn)
                    else:
                        down = Q.CGEventSourceKeyState(Q.kCGEventSourceStateHIDSystemState, keycode)
                blocked = self.callback('unmapped', 'key', keycode, down)
        elif kind in MOUSE_TYPES:
            button, down = MOUSE_TYPES[kind]
            if button == 'other':
                number = value(Q.kCGMouseEventButtonNumber)
                button = {2: 'middle', 3: 'back', 4: 'forward'}.get(number)
                if button is None:
                    return None if self.callback('unmapped', 'button', number, down) else event
            blocked = self.callback('button', button, down)
        elif kind == Q.kCGEventScrollWheel:
            dy = value(Q.kCGScrollWheelEventDeltaAxis1)
            dx = value(Q.kCGScrollWheelEventDeltaAxis2)
            blocked = self.callback('scroll', dx, dy)
        return None if blocked else event

    def post(self, event, extra=0):
        if event is None:
            return
        Q.CGEventSetIntegerValueField(event, Q.kCGEventSourceUserData, MARKER)
        flags = extra
        for name in self.modifiers:
            flags |= FLAGS.get(name.removeprefix('right-'), 0)
        Q.CGEventSetFlags(event, flags)
        Q.CGEventPost(Q.kCGHIDEventTap, event)

    def inject(self, kind, *values):
        if kind == 'key':
            name, down = values
            code = CODES.get(name)
            if code is None:
                return
            event = Q.CGEventCreateKeyboardEvent(self.event_source, code, down)
            if name.removeprefix('right-') in FLAGS:
                if down:
                    self.modifiers.add(name)
                else:
                    self.modifiers.discard(name)
                Q.CGEventSetType(event, Q.kCGEventFlagsChanged)
            self.post(event)
            return
        if kind == 'scroll':
            dx, dy = values
            self.post(Q.CGEventCreateScrollWheelEvent(self.event_source, Q.kCGScrollEventUnitLine,
                                                     2, round(dy), round(dx)))
            return
        position = Q.CGEventGetLocation(Q.CGEventCreate(None))
        if kind == 'move':
            x, y = values
            drag = (Q.kCGEventLeftMouseDragged, 0) if 'left' in self.buttons else (
                (Q.kCGEventRightMouseDragged, 1) if 'right' in self.buttons else (
                    (Q.kCGEventOtherMouseDragged, 2) if 'middle' in self.buttons else (Q.kCGEventMouseMoved, 0)))
            self.post(Q.CGEventCreateMouseEvent(self.event_source, drag[0], (x, y), drag[1]))
            return
        button, down = values
        pair = {'left': (0, Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp),
                'right': (1, Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp),
                'middle': (2, Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp),
                'back': (3, Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp),
                'forward': (4, Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp)}.get(button)
        if not pair:
            return
        if down:
            self.buttons.add(button)
            now = time.monotonic()
            last, count = self.click.get(button, (0, 0))
            self.click[button] = (now, count + 1 if now - last < .4 else 1)
        else:
            self.buttons.discard(button)
        event = Q.CGEventCreateMouseEvent(self.event_source, pair[1 if down else 2], position, pair[0])
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, self.click.get(button, (0, 1))[1])
        self.post(event)

    def capture_cursor(self, point, _side):
        with self.cursor_condition:
            if not self.ready or not self.active or self.stop.is_set() or self.cursor_capture is not None:
                return False
            rect = self.rect()
            margin_x, margin_y = min(96, rect.w // 4), min(96, rect.h // 4)
            x, y = point
            # 向屏幕内侧停放，避开程序坞和菜单栏所在的边缘。
            self.cursor_anchor = (clamp(x, rect.x + margin_x, rect.x + rect.w - 1 - margin_x),
                                  clamp(y, rect.y + margin_y, rect.y + rect.h - 1 - margin_y))
            self.cursor_capture = object()
            self.cursor_failures = 0
            self.cursor_condition.notify()
            return self.cursor_capture

    def run_cursor(self):
        # Quartz 停放可能等待窗口服务器，不能阻塞键鼠事件拦截和转发。
        while True:
            with self.cursor_condition:
                self.cursor_condition.wait_for(lambda: self.stop.is_set() or self.cursor_capture is not None
                                               or self.cursor_release is not None)
                if self.stop.is_set() and self.cursor_release is None:
                    return
            with objc.autorelease_pool():
                self.check_cursor()
            self.stop.wait(CURSOR_CHECK_INTERVAL)

    def check_cursor(self):
        with self.cursor_condition:
            restore, self.cursor_release = self.cursor_release, None
            self.cursor_releasing = restore is not None
            capture, anchor = self.cursor_capture, self.cursor_anchor
            display = self.selected if self.selected in self.bounds else None
        if restore is not None:
            # 先完成上一次归还，再处理可能已排队的下一次捕获。
            try:
                self.restore_cursor(*restore)
            finally:
                with self.cursor_condition:
                    self.cursor_releasing = False
            return True
        if capture is None or self.cursor_capture is not capture:
            return True
        first = not self.cursor_parked
        if first:
            parked = self.warp_cursor(anchor)
            if parked and self.cursor_capture is capture:
                display = int(display) if display is not None else Q.CGMainDisplayID()
                if Q.CGDisplayHideCursor(display) == Q.kCGErrorSuccess:
                    self.cursor_display = display
                self.cursor_parked = True
        else:
            # 光标隐藏期间容许小幅漂移，避免每迈过一像素就打断慢移采样。
            # 漂移达到阈值时仍回停，给绝对坐标留出离屏幕边缘的空间。
            sample = Q.CGEventCreate(None)
            parked = False
            if sample is not None:
                x, y = Q.CGEventGetLocation(sample)
                drift = max(abs(x - anchor[0]), abs(y - anchor[1]))
                parked = drift < CURSOR_DRIFT_LIMIT
                if not parked and self.cursor_capture is capture:
                    parked = self.warp_cursor(anchor)
        with self.cursor_condition:
            if self.cursor_capture is not capture:
                return parked
            self.cursor_failures = 0 if parked else self.cursor_failures + 1
            lost = self.cursor_failures >= CURSOR_FAILURE_LIMIT
        if lost:
            self.callback('cursor-lost', capture)
        elif first and parked:
            self.callback('cursor-parked', capture)
        return parked

    @property
    def cursor_restoring(self):
        with self.cursor_condition:
            return self.cursor_release is not None or self.cursor_releasing

    def release_cursor(self, point):
        with self.cursor_condition:
            if self.cursor_capture is not None:
                self.cursor_anchor = self.cursor_capture = None
                self.cursor_release = (point,)
            self.cursor_condition.notify()

    def warp_cursor(self, point):
        # 输入钩子用移位代次排除跨越系统移位的绝对坐标差。
        self.cursor_motion_epoch += 1
        try:
            return Q.CGWarpMouseCursorPosition(point) == Q.kCGErrorSuccess
        finally:
            self.cursor_motion_epoch += 1

    def restore_cursor(self, point):
        self.cursor_parked = False
        if point is not None:
            self.warp_cursor(point)
        if self.cursor_display is not None:
            Q.CGDisplayShowCursor(self.cursor_display)
            self.cursor_display = None

    def foreground(self):
        with objc.autorelease_pool():
            app = A.NSWorkspace.sharedWorkspace().frontmostApplication()
            if not app:
                return None
            pid = app.processIdentifier()
            windows = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or ()
            for window in windows:
                if window.get(Q.kCGWindowOwnerPID) == pid and window.get(Q.kCGWindowLayer) == 0:
                    return pid, window.get(Q.kCGWindowNumber)
            return pid, None

    def paste(self):
        for down in (True, False):
            event = Q.CGEventCreateKeyboardEvent(self.event_source, CODES['V'], down)
            self.post(event, Q.kCGEventFlagMaskCommand)

    def clip_sequence(self):
        with objc.autorelease_pool():
            board = A.NSPasteboard.generalPasteboard()
            return board.changeCount() if board else None

    def can_paste_files(self):
        with objc.autorelease_pool():
            app = A.NSWorkspace.sharedWorkspace().frontmostApplication()
            return bool(app and app.bundleIdentifier() == FINDER_BUNDLE)

    def drop_directory(self, position):
        with objc.autorelease_pool(), ExitStack() as refs:
            hit = _AX.window_at(position, refs)
            if not hit:
                return None
            pid, window = hit
            url = _AX.directory_url(window, refs)
            if url is not None:
                return _file_directory(url)
            bounds = _AX.bounds(window, refs)
            if not bounds:
                return None
            status = _finder_automation_status(pid)
            if status == FINDER_AUTOMATION_CONSENT_REQUIRED:
                self.request_finder_permission(pid)
            if status:
                return None
            directory = _file_directory(_finder_directory_url(bounds))
            current = _AX.window_at(position, refs) if directory else None
            if current and current[0] == pid and _AX.equal(current[1], window):
                return directory
            return None

    def request_finder_permission(self, pid):
        if not self.finder_permission_lock.acquire(blocking=False):
            return

        def request():
            try:
                _finder_automation_status(pid, ask=True)
            finally:
                self.finder_permission_lock.release()

        threading.Thread(target=request, daemon=True).start()

    def clip_read(self):
        with objc.autorelease_pool():
            board = A.NSPasteboard.generalPasteboard()
            if not board:
                raise OSError('macOS 剪贴板不可用')
            urls = board.readObjectsForClasses_options_([NSURL], {A.NSPasteboardURLReadingFileURLsOnlyKey: True})
            if urls:
                return 'files', [str(url.path()) for url in urls if url.path()]
            data = board.dataForType_(A.NSPasteboardTypePNG)
            if data is not None:
                return 'image', bytes(data)
            data = board.dataForType_(A.NSPasteboardTypeTIFF)
            if data is not None:
                output = io.BytesIO()
                with Image.open(io.BytesIO(bytes(data))) as image:
                    image.save(output, format='PNG')
                return 'image', output.getvalue()
            value = board.stringForType_(A.NSPasteboardTypeString)
            if value is None:
                value = board.stringForType_(A.NSPasteboardTypeURL)
            return ('text', str(value).encode()) if value is not None else None

    def clip_write(self, kind, data):
        with objc.autorelease_pool():
            board = A.NSPasteboard.generalPasteboard()
            if not board:
                raise OSError('macOS 剪贴板不可用')
            board.clearContents()
            if kind == 'files':
                ok = board.writeObjects_([NSURL.fileURLWithPath_(path) for path in data])
            elif kind == 'text':
                ok = board.setString_forType_(data.decode(), A.NSPasteboardTypeString)
            else:
                ok = board.setData_forType_(NSData.dataWithBytes_length_(data, len(data)), A.NSPasteboardTypePNG)
            if not ok:
                raise OSError('写入 macOS 剪贴板失败')

    def close(self):
        with self.cursor_condition:
            self.stop.set()
            self.release_cursor(None)
        if self.loop:
            CFRunLoopStop(self.loop)
        if self.worker:
            self.worker.join(timeout=2)
        if self.cursor_worker:
            self.cursor_worker.join(timeout=2)
