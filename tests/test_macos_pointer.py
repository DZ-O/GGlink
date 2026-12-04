import sys
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gglink.input import Input
from gglink.layout import Rect


@unittest.skipUnless(sys.platform == 'darwin', '需要 macOS 的 Quartz 输入适配器。')
class MacPointerTests(unittest.TestCase):
    def setUp(self):
        from gglink import macos

        self.macos = macos
        native = macos.MacOS.__new__(macos.MacOS)
        native.ready = native.active = True
        native.selected = '1'
        native.bounds = {'1': Rect(0, 0, 1710, 1112)}
        native.cursor_display = native.cursor_anchor = None
        native.cursor_detached = False
        native.cursor_timer = native.loop = None
        native.cursor_lock = threading.Lock()

        self.messages = []
        peer = SimpleNamespace(id='a', config={'layout': {'side': 'right', 'offset': 0}}, link=True,
                               send=self.send, current=lambda: {'id': 'b', 'os': 'Windows'})
        self.input = Input(native, peer, lambda: False)
        self.input.active = True
        self.input.transfer = 1
        native.callback = self.input.local
        self.native = native
        self.cursor = (1710.0, 512.0)
        self.warp_result = 0
        quartz = macos.Q
        current = object()
        fixtures = {
            'CGAssociateMouseAndMouseCursorPosition': Mock(return_value=0),
            'CGDisplayHideCursor': Mock(return_value=0),
            'CGDisplayShowCursor': Mock(return_value=0),
            'CGWarpMouseCursorPosition': Mock(side_effect=self.warp),
            'CGEventCreate': Mock(return_value=current),
            'CGEventGetLocation': Mock(side_effect=lambda item: self.cursor if item is current else item['point']),
            'CGEventGetIntegerValueField': Mock(side_effect=lambda event, field: event.get(field, 0)),
        }
        patches = ExitStack()
        self.addCleanup(patches.close)
        for name, fixture in fixtures.items():
            patches.enter_context(patch.object(quartz, name, fixture))

    def send(self, message):
        self.messages.append(message)
        return True

    def warp(self, point):
        if not self.warp_result:
            self.cursor = point
        return self.warp_result

    def move(self, point, dx, dy):
        quartz = self.macos.Q
        event = {'point': point, quartz.kCGMouseEventDeltaX: dx, quartz.kCGMouseEventDeltaY: dy}
        return self.native.event(None, quartz.kCGEventMouseMoved, event, None)

    def test_cursor_stays_parked_while_forwarding_moves_after_detach(self):
        self.assertTrue(self.input.acquire())
        anchor = self.native.cursor_anchor
        self.assertLess(anchor[0], 1709)
        self.assertEqual(self.cursor, anchor)

        self.cursor = (1710, 470.5)
        self.assertIsNone(self.move(anchor, 2, -41))
        self.assertEqual(self.messages[-1], {'type': 'move', 'transfer': 1, 'dx': 2, 'dy': -41})
        self.assertEqual(self.cursor, anchor)

        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.assertEqual(self.cursor, (1707, 278))
        self.assertEqual(self.input.mode, 'local')

    def test_zero_delta_cannot_move_captured_cursor_or_take_back_received_control(self):
        self.assertTrue(self.input.acquire())
        anchor = self.native.cursor_anchor
        self.cursor = (1710, 470.5)
        self.assertIsNone(self.move(anchor, 0, 0))
        self.assertEqual(self.cursor, anchor)
        self.assertEqual(self.messages, [])
        self.input.reset(notify=False)
        self.input.mode = 'in'
        self.assertIsNotNone(self.move(self.cursor, 0, 0))
        self.assertEqual(self.input.mode, 'in')

    def test_delayed_cursor_check_corrects_idle_drift_only_during_capture(self):
        self.assertTrue(self.input.acquire())
        anchor = self.native.cursor_anchor
        self.cursor = (1710, 470.5)
        self.native.check_cursor(None, None)
        self.assertEqual(self.cursor, anchor)
        self.assertEqual(self.messages, [])

        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.cursor = (1600, 288)
        self.native.check_cursor(None, None)
        self.assertEqual(self.cursor, (1600, 288))

    def test_failed_repark_releases_control_before_sending_motion(self):
        self.assertTrue(self.input.acquire())
        self.cursor = (1710, 470.5)
        self.warp_result = 1
        self.assertIsNotNone(self.move(self.native.cursor_anchor, 1, 7))
        self.assertEqual(self.messages, [{'type': 'cancel', 'transfer': 1}])
        self.assertEqual(self.input.mode, 'local')
        self.assertIsNone(self.native.cursor_anchor)
