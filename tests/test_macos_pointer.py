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
        native.cursor_parked = False
        native.cursor_failures = 0
        native.cursor_capture = None
        native.cursor_release = None
        native.cursor_releasing = False
        native.cursor_motion_epoch = 0
        native.cursor_condition = threading.Condition()
        native.stop = threading.Event()
        native.worker = native.cursor_worker = native.loop = None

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
            'CGDisplayHideCursor': Mock(return_value=0),
            'CGDisplayShowCursor': Mock(return_value=0),
            'CGWarpMouseCursorPosition': Mock(side_effect=self.warp),
            'CGEventCreate': Mock(return_value=current),
            'CGEventGetLocation': Mock(side_effect=lambda item: self.cursor if item is current else item['point']),
            'CGEventGetIntegerValueField': Mock(side_effect=lambda event, field: event.get(field, 0)),
            'CGEventGetFlags': Mock(side_effect=lambda event: event.get('flags', 0)),
            'CGEventSourceKeyState': Mock(),
            'CGEventSetLocation': Mock(),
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

    def test_cursor_stays_parked_while_forwarding_moves(self):
        self.assertTrue(self.input.acquire())
        anchor = self.native.cursor_anchor
        self.assertLess(anchor[0], 1709)
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, anchor)

        self.cursor = (1710, 470.5)
        self.assertIsNone(self.move(anchor, 2, -41))
        self.assertEqual(self.messages[-1], {'type': 'move', 'transfer': 1, 'dx': 2, 'dy': -41})
        self.macos.Q.CGEventSetLocation.assert_called_once()
        self.assertEqual(self.macos.Q.CGEventSetLocation.call_args.args[1], anchor)
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, anchor)

        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, (1707, 278))
        self.assertEqual(self.input.mode, 'local')

    def test_zero_delta_cannot_move_captured_cursor_or_take_back_received_control(self):
        self.assertTrue(self.input.acquire())
        anchor = self.native.cursor_anchor
        self.cursor = (1710, 470.5)
        self.assertIsNone(self.move(anchor, 0, 0))
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, anchor)
        self.assertEqual(self.messages, [])
        self.input.reset(notify=False)
        self.input.mode = 'in'
        self.assertIsNotNone(self.move(self.cursor, 0, 0))
        self.assertEqual(self.input.mode, 'in')

    def test_fractional_absolute_approach_can_cross_when_normal_delta_is_zero(self):
        self.input.peer.input_handoff = True
        self.addCleanup(self.input.clear_deadline)

        self.assertIsNotNone(self.move((1706.9, 556.0), 1, 0))
        for x in (1707.49, 1708.14):
            self.assertIsNotNone(self.move((x, 556.0), 0, 0))
        self.assertEqual(self.messages, [])
        self.assertIsNone(self.move((1708.71, 557.0), 0, 1))
        self.assertEqual(self.input.mode, 'out-pending')
        self.assertEqual(self.messages[-1]['type'], 'enter')

    def test_stationary_zero_delta_does_not_claim_recent_local_input(self):
        self.input.position = (1709.0, 556.0)
        self.assertIsNotNone(self.move((1709.0, 556.0), 0, 0))
        self.assertEqual(self.input.last_local, 0)
        self.assertEqual(self.messages, [])

    def test_fractional_capture_ignores_parking_and_reparking_jumps(self):
        self.assertTrue(self.input.acquire())
        self.assertIsNone(self.move((1709, 556), 0, 0))
        self.assertTrue(self.native.check_cursor())
        x, y = self.native.cursor_anchor

        for offset in (0, 0.25, 0.5, 0.75):
            self.assertIsNone(self.move((x + offset, y), 0, 0))
        self.assertEqual(self.messages, [])
        self.cursor = (x + 20, y)
        self.assertTrue(self.native.check_cursor())

        self.assertIsNone(self.move((x, y), 0, 0))
        self.assertIsNone(self.move((x + 0.25, y), 0, 0))
        self.assertEqual(self.messages, [{'type': 'move', 'transfer': 1, 'dx': 1, 'dy': 0}])

    def test_cursor_checks_leave_room_for_continuous_fractional_motion(self):
        self.assertTrue(self.input.acquire())
        self.assertTrue(self.native.check_cursor())
        self.assertIsNone(self.move(self.cursor, 0, 0))
        for _ in range(48):
            self.cursor = (self.cursor[0] + 0.25, self.cursor[1])
            self.assertIsNone(self.move(self.cursor, 0, 0))
            self.assertTrue(self.native.check_cursor())

        self.assertEqual(self.macos.Q.CGWarpMouseCursorPosition.call_count, 2)
        self.assertGreaterEqual(sum(message['dx'] for message in self.messages), 11)

    def test_delayed_cursor_check_corrects_idle_drift_only_during_capture(self):
        self.assertTrue(self.input.acquire())
        self.assertTrue(self.native.check_cursor())
        anchor = self.native.cursor_anchor
        self.cursor = (1710, 470.5)
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, anchor)
        self.assertEqual(self.messages, [])

        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.assertTrue(self.native.check_cursor())
        self.cursor = (1600, 288)
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, (1600, 288))

    def test_repark_retries_transient_failure_and_releases_after_repeated_failure(self):
        self.assertTrue(self.input.acquire())
        self.assertTrue(self.native.check_cursor())
        self.cursor = (1710, 470.5)
        self.assertTrue(self.input.local('key', 'A', True))
        self.warp_result = 1
        for _ in range(self.macos.CURSOR_FAILURE_LIMIT - 1):
            self.assertFalse(self.native.check_cursor())
            self.assertEqual(self.input.mode, 'out')
        self.assertFalse(self.native.check_cursor())
        self.assertEqual(self.messages, [{'type': 'key', 'code': 'A', 'down': True, 'transfer': 1},
                                         {'type': 'cancel', 'transfer': 1}])
        self.assertEqual(self.input.mode, 'local')
        self.assertIsNone(self.native.cursor_anchor)
        self.assertTrue(self.input.local('key', 'A', False))

    def test_unmapped_input_keeps_press_ownership_across_screen_changes(self):
        quartz = self.macos.Q
        inputs = (
            (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp, {quartz.kCGKeyboardEventKeycode: 10}),
            (quartz.kCGEventOtherMouseDown, quartz.kCGEventOtherMouseUp, {quartz.kCGMouseEventButtonNumber: 10}),
        )

        for down, _, event in inputs:
            self.assertIs(self.native.event(None, down, event, None), event)
        self.assertTrue(self.input.acquire())
        # 两种设备键值相同，释放其中一个后也要保留另一个的归属。
        for down, up, event in inputs:
            self.assertIs(self.native.event(None, down, event, None), event)
            self.assertIs(self.native.event(None, up, event, None), event)
        self.assertEqual(self.input.mode, 'out')
        for down, _, event in inputs:
            self.assertIsNone(self.native.event(None, down, event, None))

        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        for down, up, event in inputs:
            self.assertIsNone(self.native.event(None, down, event, None))
            self.assertIsNone(self.native.event(None, up, event, None))
            self.assertIs(self.native.event(None, down, event, None), event)
            self.assertIs(self.native.event(None, up, event, None), event)
        self.assertEqual(self.input.mode, 'local')
        self.assertEqual(self.messages, [])

    def test_unmapped_fn_flags_keep_press_ownership_in_both_directions(self):
        quartz = self.macos.Q
        down = {quartz.kCGKeyboardEventKeycode: 63, 'flags': quartz.kCGEventFlagMaskSecondaryFn}
        up = {quartz.kCGKeyboardEventKeycode: 63}
        kind = quartz.kCGEventFlagsChanged

        self.assertIs(self.native.event(None, kind, down, None), down)
        self.assertTrue(self.input.acquire())
        self.assertIs(self.native.event(None, kind, down, None), down)
        self.assertIs(self.native.event(None, kind, up, None), up)
        self.assertIsNone(self.native.event(None, kind, down, None))
        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.assertIsNone(self.native.event(None, kind, up, None))
        self.assertIs(self.native.event(None, kind, down, None), down)
        self.assertEqual(self.messages, [])

    def test_flags_without_a_mapping_use_hid_key_state(self):
        quartz = self.macos.Q
        quartz.CGEventSourceKeyState.side_effect = (True, False)
        kind = quartz.kCGEventFlagsChanged
        event = {quartz.kCGKeyboardEventKeycode: 10}

        self.assertTrue(self.input.acquire())
        self.assertIsNone(self.native.event(None, kind, event, None))
        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.assertIsNone(self.native.event(None, kind, event, None))
        quartz.CGEventSourceKeyState.assert_called_with(quartz.kCGEventSourceStateHIDSystemState, 10)
        self.assertEqual(self.messages, [])

    def test_unmapped_input_can_take_back_local_control(self):
        quartz = self.macos.Q
        event = {quartz.kCGMouseEventButtonNumber: 5}
        for mode, message in (('in', 'takeback'), ('in-pending', 'takeback'), ('out-pending', 'cancel')):
            with self.subTest(mode=mode):
                self.input.mode, self.input.transfer = mode, 1
                self.assertIs(self.native.event(None, quartz.kCGEventOtherMouseDown, event, None), event)
                self.assertEqual(self.input.mode, 'local')
                self.assertEqual(self.messages[-1], {'type': message, 'transfer': 1})
                self.assertIs(self.native.event(None, quartz.kCGEventOtherMouseUp, event, None), event)

    def test_unmapped_release_keeps_incoming_control_when_the_press_was_blocked(self):
        quartz = self.macos.Q
        event = {quartz.kCGMouseEventButtonNumber: 5}
        self.assertTrue(self.input.acquire())
        self.assertIsNone(self.native.event(None, quartz.kCGEventOtherMouseDown, event, None))
        self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
        self.assertTrue(self.native.check_cursor())

        self.input.mode = 'in'
        self.assertIsNone(self.native.event(None, quartz.kCGEventOtherMouseUp, event, None))
        self.assertEqual(self.input.mode, 'in')
        self.assertEqual(self.messages, [])

    def test_mac_handoff_prepares_cursor_without_waiting_for_window_server(self):
        quartz = self.macos.Q
        self.assertTrue(self.input.acquire())
        quartz.CGWarpMouseCursorPosition.assert_not_called()
        self.assertTrue(self.native.check_cursor())
        quartz.CGWarpMouseCursorPosition.assert_called_once_with(self.native.cursor_anchor)

    def test_cursor_worker_does_not_block_outgoing_key_or_motion(self):
        quartz = self.macos.Q
        entered, release, delivered = threading.Event(), threading.Event(), threading.Event()

        def waiting_warp(point):
            entered.set()
            release.wait(2)
            return self.warp(point)

        def send_input():
            key = {quartz.kCGKeyboardEventKeycode: 0}
            results.append(self.native.event(None, quartz.kCGEventKeyDown, key, None))
            results.append(self.move((1615, 556), 2, 0))
            delivered.set()

        results = []
        quartz.CGWarpMouseCursorPosition.side_effect = waiting_warp
        self.assertTrue(self.input.acquire())
        worker = threading.Thread(target=self.native.check_cursor)
        worker.start()
        source = threading.Thread(target=send_input)
        try:
            self.assertTrue(entered.wait(1))
            source.start()
            self.assertTrue(delivered.wait(1))
        finally:
            release.set()
            worker.join(2)
            if source.ident is not None:
                source.join(2)
        self.assertEqual(results, [None, None])
        self.assertEqual([item['type'] for item in self.messages], ['key', 'move'])

    def test_legacy_enter_waits_for_the_first_successful_park(self):
        self.input.peer.input_handoff = False
        self.input.transfer = None
        self.addCleanup(self.input.clear_deadline)
        self.warp_result = 1

        self.assertIsNotNone(self.move((1707, 556), 1, 0))
        self.assertIsNone(self.move((1709, 556), 2, 0))
        self.assertEqual(self.input.mode, 'out-pending')
        for _ in range(self.macos.CURSOR_FAILURE_LIMIT - 1):
            self.assertFalse(self.native.check_cursor())
            self.assertEqual(self.input.mode, 'out-pending')
            self.assertEqual(self.messages, [])
        self.assertFalse(self.native.check_cursor())
        self.assertEqual(self.input.mode, 'local')
        self.assertEqual(self.messages, [])
        self.assertIsNone(self.native.cursor_anchor)

        self.assertTrue(self.native.check_cursor())
        self.warp_result = 0
        self.input.block_until = 0
        self.assertIsNotNone(self.move((1707, 556), 1, 0))
        self.assertIsNone(self.move((1709, 556), 2, 0))
        self.assertIsNone(self.move((1709, 556), 3, 0))
        self.assertEqual(self.messages, [])
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.input.mode, 'out')
        self.assertEqual([item['type'] for item in self.messages], ['enter', 'move'])
        self.assertNotIn('transfer', self.messages[0])

        receiver_native = SimpleNamespace(system='Windows', rect=lambda: Rect(0, 0, 100, 100), inject=Mock())
        receiver_peer = SimpleNamespace(id='b', config=self.input.peer.config, input_handoff=False,
                                        current=lambda: {'id': 'a', 'os': 'Darwin'})
        receiver = Input(receiver_native, receiver_peer, lambda: False)
        receiver.set_active(True)
        for message in self.messages:
            receiver.remote(message)
        self.assertEqual(receiver.mode, 'in')

        self.cursor, self.warp_result = (1709, 556), 1
        for _ in range(self.macos.CURSOR_FAILURE_LIMIT):
            self.assertFalse(self.native.check_cursor())
        self.assertEqual(self.input.mode, 'local')
        self.assertEqual(self.messages[-1], {'type': 'cancel'})
        receiver.remote(self.messages[-1])
        self.assertEqual(receiver.mode, 'local')

    def test_return_and_new_local_key_do_not_wait_for_an_old_park(self):
        quartz = self.macos.Q
        entered, allow_warp, returned = threading.Event(), threading.Event(), threading.Event()
        keys = []
        self.assertTrue(self.input.acquire())
        old_anchor = self.native.cursor_anchor

        def waiting_warp(point):
            if point == old_anchor:
                entered.set()
                allow_warp.wait(2)
            return self.warp(point)

        def return_and_type():
            self.input.remote({'type': 'return', 'transfer': 1, 'tangent': .25})
            key = {quartz.kCGKeyboardEventKeycode: 0}
            keys.append(self.native.event(None, quartz.kCGEventKeyDown, key, None))
            returned.set()

        quartz.CGWarpMouseCursorPosition.side_effect = waiting_warp
        worker = threading.Thread(target=self.native.check_cursor)
        source = threading.Thread(target=return_and_type)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            source.start()
            self.assertTrue(returned.wait(1))
            self.assertEqual(self.input.mode, 'local')
            self.assertIsNotNone(keys[0])
            self.assertEqual(self.messages, [])
            self.input.transfer, self.input.tangent = 2, .75
            self.assertTrue(self.input.acquire())
            self.assertNotEqual(self.native.cursor_anchor, old_anchor)
        finally:
            allow_warp.set()
            worker.join(2)
            if source.ident is not None:
                source.join(2)
        quartz.CGDisplayHideCursor.assert_not_called()
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, (1707, 278))
        self.assertTrue(self.native.check_cursor())
        self.assertEqual(self.cursor, self.native.cursor_anchor)
        quartz.CGDisplayHideCursor.assert_called_once_with(1)

    def test_incoming_control_waits_for_an_older_cursor_restore(self):
        self.input.peer.input_handoff = True
        self.input.peer.id = 'z'
        self.native.inject = Mock()
        self.assertTrue(self.input.acquire())
        self.assertTrue(self.native.check_cursor())
        enter = {'type': 'enter', 'side': 'left', 'tangent': .6}

        self.input.remote({**enter, 'transfer': 2})
        self.assertEqual(self.messages, [{'type': 'cancel', 'transfer': 1}, {'type': 'takeback', 'transfer': 2}])
        self.assertEqual(self.input.mode, 'local')
        self.input.remote({**enter, 'transfer': 3})
        self.assertEqual(self.messages[-1], {'type': 'takeback', 'transfer': 3})

        restoring, allow_restore = threading.Event(), threading.Event()

        def waiting_warp(point):
            restoring.set()
            allow_restore.wait(2)
            return self.warp(point)

        self.macos.Q.CGWarpMouseCursorPosition.side_effect = waiting_warp
        worker = threading.Thread(target=self.native.check_cursor)
        worker.start()
        try:
            self.assertTrue(restoring.wait(1))
            self.input.remote({**enter, 'transfer': 4})
            self.assertEqual(self.messages[-1], {'type': 'takeback', 'transfer': 4})
            self.native.inject.assert_not_called()
        finally:
            allow_restore.set()
            worker.join(2)

        self.input.remote({**enter, 'transfer': 5})
        self.assertEqual(self.messages[-1], {'type': 'entered', 'transfer': 5})
        self.input.remote({'type': 'start', 'transfer': 5})
        self.assertEqual(self.input.mode, 'in')
        self.native.inject.assert_called_once_with('move', 2, 667)

    def test_close_wakes_cursor_worker_even_when_tap_cleanup_also_releases(self):
        waiting, allow_wait, closing = threading.Event(), threading.Event(), threading.Event()
        condition = self.native.cursor_condition
        original_wait = condition.wait

        def before_wait(timeout=None):
            waiting.set()
            allow_wait.wait(2)
            return original_wait(timeout)

        def close():
            closing.set()
            self.native.close()

        worker = self.native.cursor_worker = threading.Thread(target=self.native.run_cursor, daemon=True)
        source = threading.Thread(target=close)
        self.native.loop = object()
        with patch.object(condition, 'wait', side_effect=before_wait), patch.object(
                self.macos, 'CFRunLoopStop', side_effect=lambda _: self.native.release_cursor(None)):
            worker.start()
            try:
                self.assertTrue(waiting.wait(1))
                source.start()
                self.assertTrue(closing.wait(1))
            finally:
                allow_wait.set()
                if source.ident is not None:
                    source.join(3)
        self.assertFalse(worker.is_alive())
