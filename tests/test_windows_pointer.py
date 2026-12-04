import sys
import threading
import unittest
from unittest.mock import Mock, patch

from gglink.layout import Rect


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows 的原生输入结构。')
class WindowsPointerTests(unittest.TestCase):
    def setUp(self):
        from gglink import windows

        self.module = windows
        desktop = windows.Windows.__new__(windows.Windows)
        desktop.ready = desktop.active = desktop.raw_supported = desktop.raw_relative = True
        desktop.raw_capture = False
        desktop.raw_capture_tick = 0
        desktop.raw_waiting_since = None
        desktop.raw_retry_after = 0
        desktop.cursor_window = None
        desktop.cursor_anchor = desktop.pending_anchor = None
        desktop.thread = None
        desktop.injection_lock = threading.Lock()
        desktop.rect = lambda: Rect(0, 0, 2560, 1440)
        desktop.callback = Mock()
        desktop.inject = Mock(return_value=True)
        self.desktop = desktop

    def test_relative_capture_keeps_the_windows_cursor_at_the_left_edge(self):
        point = (0, 669)
        self.assertTrue(self.desktop.capture_cursor(point, 'left'))
        self.desktop.inject.assert_not_called()
        self.assertTrue(self.desktop.raw_capture)
        self.desktop.release_cursor((2, 669))
        self.desktop.inject.assert_called_once_with('move', 2, 669, abort_on_failure=False)
        self.assertFalse(self.desktop.raw_capture)

    def test_raw_mouse_forwards_relative_motion_without_replaying_a_warp(self):
        module = self.module

        def report(_handle, _command, buffer, _size, _header):
            mouse = buffer._obj.mouse
            mouse.dx = -12
            mouse.dy = 5
            mouse.extra = marker
            return module.C.sizeof(module.RawInput)

        marker = 0
        with (patch.object(module, 'get_raw_input', side_effect=report),
              patch.object(module, 'get_tick_count', return_value=10),
              patch.object(module, 'get_message_time', side_effect=(9, 11))):
            self.desktop.raw_mouse(1)
            self.desktop.capture_cursor((0, 669), 'left')
            self.desktop.raw_mouse(1)
            self.desktop.callback.assert_not_called()
            self.desktop.raw_mouse(1)
            marker = module.MARKER
            self.desktop.raw_mouse(1)
        self.desktop.callback.assert_called_once_with('relative-move', -12, 5)
        self.desktop.inject.assert_not_called()

    def test_absence_of_relative_input_keeps_the_existing_capture_fallback(self):
        self.desktop.raw_relative = False
        self.assertTrue(self.desktop.capture_cursor((0, 669), 'left'))
        self.desktop.inject.assert_called_once_with('move', 96, 669, anchor=(96, 669))
        self.assertFalse(self.desktop.raw_capture)

    def test_stalled_relative_input_releases_control_and_can_retry_later(self):
        module = self.module
        report = module.MouseHook()
        report.pt.x, report.pt.y = 0, 669
        with patch.object(module.time, 'monotonic', return_value=10), patch.object(module, 'next_hook', return_value=0):
            self.desktop.capture_cursor((0, 669), 'left')
            self.desktop.raw_waiting_since = 9
            self.assertEqual(self.desktop.mouse(0, 0x0200, module.C.addressof(report)), 0)
            self.desktop.callback.assert_called_once_with('capture-lost')
            self.desktop.release_cursor((2, 669))
            self.desktop.capture_cursor((0, 669), 'left')
            self.assertFalse(self.desktop.raw_capture)
            self.desktop.release_cursor((2, 669))
        with patch.object(module.time, 'monotonic', return_value=13):
            self.desktop.capture_cursor((0, 669), 'left')
        self.assertTrue(self.desktop.raw_capture)
