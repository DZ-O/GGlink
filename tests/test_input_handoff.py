import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gglink.input import Input
from gglink.layout import Rect


class Desktop:
    def __init__(self, system):
        self.system = system
        self.events = []
        self.captured = False
        self.capture_allowed = True
        self.injection_allowed = True

    def rect(self):
        return Rect(0, 0, 100, 100)

    def capture_cursor(self, point, side):
        self.events.append(('capture', point, side))
        self.captured = self.capture_allowed
        return self.captured

    def release_cursor(self, point):
        self.events.append(('release', point))
        self.captured = False

    def inject(self, *event):
        self.events.append(event)
        return self.injection_allowed


class Peer:
    def __init__(self, identity, system, queue):
        self.id = identity
        self.system = system
        self.queue = queue
        self.link = True
        self.input_handoff = True
        self.config = {'layout': {'side': 'right', 'offset': .1}}

    def current(self):
        return {'id': self.other.id, 'os': self.other.system}

    def send(self, item):
        if not self.link:
            return False
        self.queue.append((self.other.input, item))
        return True


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.clock = 10
        clock = patch('gglink.input.time', SimpleNamespace(monotonic=lambda: self.clock))
        clock.start()
        self.addCleanup(clock.stop)
        self.queue = deque()
        self.win_peer = Peer('a', 'Windows', self.queue)
        self.mac_peer = Peer('b', 'Darwin', self.queue)
        self.win_peer.other, self.mac_peer.other = self.mac_peer, self.win_peer
        self.win = self.win_peer.input = Input(Desktop('Windows'), self.win_peer, lambda: False)
        self.mac = self.mac_peer.input = Input(Desktop('Darwin'), self.mac_peer, lambda: False)
        for controller in (self.win, self.mac):
            controller.set_active(True)
            self.addCleanup(controller.set_active, False)
        self.clock += 1

    def deliver(self):
        while self.queue:
            target, message = self.queue.popleft()
            target.remote(message)

    def leave_win(self):
        self.win.local('move', 92, 60, 7, 0)
        return self.win.local('move', 99, 60, 7, 0)

    def test_refusing_entry_keeps_source_cursor_visible(self):
        self.mac.local('key', 'A', True)
        self.leave_win()
        self.assertFalse(self.win.native.captured)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertEqual(self.win.native.events, [])

    def test_round_trip_restores_cursor_at_crossing_edge(self):
        self.leave_win()
        self.assertFalse(self.win.native.captured)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('out', 'in'))
        self.assertTrue(self.win.native.captured)
        self.assertEqual(self.win.native.events[0], ('capture', (99, 60), 'right'))
        self.win.local('move', 99, 60, 25, 10)
        self.win.local('move', 99, 60, -32, 0)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertFalse(self.win.native.captured)
        self.assertIn(('release', (97, 70)), self.win.native.events)

    def test_continued_windows_leftward_motion_does_not_return_control(self):
        for peer in (self.win_peer, self.mac_peer):
            peer.config['layout'] = {'side': 'left', 'offset': 0}
        self.win.local('move', 8, 60, 0, 0)
        blocked = self.win.local('move', 0, 60, 0, 0)
        # 低级钩子拦截时，下一次向左移动从上一次真正落地的位置计算。
        cursor_x = 8 if blocked else 0
        self.win.local('move', max(0, cursor_x - 6), 60, 0, 0)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('out', 'in'))
        self.assertFalse(blocked)
        self.assertEqual(self.win.native.events, [('capture', (0, 60), 'left')])
        self.assertTrue(self.win.local('relative-move', -6, 0))
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('out', 'in'))
        self.assertEqual(self.mac.position, (91, 60))

    def test_failed_capture_cancels_target_control(self):
        self.win.native.capture_allowed = False
        self.leave_win()
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertFalse(self.win.native.captured)

    def test_mac_pending_retreat_jitter_does_not_send_an_immediate_return(self):
        self.mac.local('move', 8, 50, -1, 0)
        self.assertTrue(self.mac.local('move', 0, 50, -6, 0))
        self.assertTrue(self.mac.local('move', 3, 51, 3, 1))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('out', 'in'))
        self.assertEqual(self.win.position[0], 93)

        self.assertTrue(self.mac.local('move', 3, 51, 8, 0))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('local', 'local'))

    def test_mac_keeps_outward_motion_when_quartz_position_lags_during_handoff(self):
        self.mac.local('move', 8, 50, -1, 0)
        self.assertTrue(self.mac.local('move', 0, 50, -6, 0))
        self.assertTrue(self.mac.local('move', 6, 50, -4, 0))
        self.assertEqual(self.mac.mode, 'out-pending')
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('out', 'in'))
        self.assertEqual(self.win.position[0], 89)

    def test_mac_retreat_cancels_handoff_when_blocking_holds_the_absolute_position(self):
        self.mac.local('move', 8, 50, -1, 0)
        self.assertTrue(self.mac.local('move', 0, 50, -6, 0))
        for _ in range(4):
            self.assertTrue(self.mac.local('move', 1, 50, 1, 0))

        self.assertFalse(self.mac.local('move', 1, 50, 1, 0))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('local', 'local'))
        self.assertEqual(self.win.native.events, [])

    def test_mac_retreat_with_zero_integer_deltas_cancels_handoff(self):
        self.mac.local('move', 1.0, 50, -1, 0)
        self.assertTrue(self.mac.local('move', 0.4, 50, 0, 0))
        for x in (0.9, 1.4, 2.4, 3.4):
            self.assertTrue(self.mac.local('move', x, 50, 0, 0))

        self.assertFalse(self.mac.local('move', 4.6, 50, 0, 0))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('local', 'local'))

    def test_mac_fractional_moves_accumulate_during_and_after_handoff(self):
        self.mac.local('move', 1.0, 50, -1, 0)
        self.assertTrue(self.mac.local('move', 0.25, 50, 0, 0))
        self.assertTrue(self.mac.local('move', 0, 50, 0, 0))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('out', 'in'))
        self.assertEqual(self.win.position, (93, 60))

        for x in (24, 23.75, 23.5, 23.25, 23.25):
            self.assertTrue(self.mac.local('move', x, 50, 0, 0, 2))
            self.deliver()
        self.assertEqual(self.win.position, (92, 60))
        self.assertEqual(self.win.native.events, [('move', 93, 60), ('move', 92, 60)])

    def test_windows_keeps_control_when_mac_jitters_just_after_ack(self):
        self.mac.local('move', 8, 50, -1, 0)
        self.assertTrue(self.mac.local('move', 0, 50, -6, 0))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('out', 'in'))

        for _ in range(3):
            self.assertTrue(self.mac.local('move', 0, 50, 1, 0))
            self.deliver()
            self.assertEqual((self.mac.mode, self.win.mode), ('out', 'in'))

        self.assertTrue(self.mac.local('move', 0, 50, 6, 0))
        self.deliver()
        self.assertEqual((self.mac.mode, self.win.mode), ('local', 'local'))

    def test_failed_destination_placement_returns_control(self):
        self.mac.native.injection_allowed = False
        self.leave_win()
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertFalse(self.win.native.captured)
        self.assertIn(('release', (97, 60)), self.win.native.events)

    def test_stale_takeback_does_not_end_next_handoff(self):
        self.leave_win()
        old = self.queue[0][1]
        self.deliver()
        self.mac.local('key', 'A', True)
        self.mac.local('key', 'A', False)
        self.deliver()
        self.clock += 1
        self.leave_win()
        self.deliver()
        self.win.remote({'type': 'takeback', 'transfer': old['transfer']})
        self.assertEqual((self.win.mode, self.mac.mode), ('out', 'in'))
        self.assertTrue(self.win.native.captured)

    def test_pending_cancel_keeps_click_local_and_releases_target(self):
        self.leave_win()
        self.assertFalse(self.win.local('button', 'left', True))
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertFalse(self.win.native.captured)
        self.assertEqual(self.mac.native.events, [])

    def test_timed_out_reservation_ignores_late_confirmation(self):
        self.leave_win()
        target, request = self.queue.popleft()
        target.remote(request)
        self.assertEqual(self.mac.mode, 'in-pending')
        self.win.expire(request['transfer'])
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertEqual(self.win.native.events, [])
        self.assertEqual(self.mac.native.events, [])

    def test_simultaneous_cross_has_one_winner(self):
        self.leave_win()
        self.mac.local('move', 9, 50, -8, 0)
        self.mac.local('move', 0, 50, -9, 0)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('out', 'in'))
        self.assertTrue(self.win.native.captured)
        self.assertFalse(self.mac.native.captured)

    def test_legacy_frames_keep_basic_cross_and_return(self):
        self.win_peer.input_handoff = self.mac_peer.input_handoff = False
        self.assertTrue(self.leave_win())
        self.assertNotIn('transfer', self.queue[0][1])
        self.deliver()
        self.win.local('move', 99, 60, 25, 10)
        self.win.local('move', 99, 60, -30, 0)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertFalse(self.win.native.captured)

    def test_capture_loss_releases_both_ends(self):
        self.leave_win()
        self.deliver()
        self.assertFalse(self.win.local('capture-lost'))
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.assertFalse(self.win.native.captured)

    def test_immediate_recross_and_return_in_both_directions(self):
        for controller, source, other in ((self.win, (99, 60), self.mac), (self.mac, (0, 50), self.win)):
            x, y = source
            direction = 1 if x == 99 else -1
            self.clock += 1
            controller.local('move', x - 6 * direction, y, direction, 0)
            for _ in range(20):
                blocked = controller.local('move', x, y, 6 * direction, 0)
                self.assertEqual(blocked, controller is self.mac)
                self.deliver()
                self.assertEqual((controller.mode, other.mode), ('out', 'in'))
                self.assertTrue(controller.local('move', x, y, -8 * direction, 0))
                self.deliver()
                self.assertEqual((controller.mode, other.mode), ('local', 'local'))
                self.assertFalse(controller.native.captured)

    def test_disconnection_releases_cursor_and_remote_button(self):
        self.leave_win()
        self.deliver()
        self.assertTrue(self.win.local('button', 'left', True))
        self.deliver()
        for controller in (self.win, self.mac):
            controller.peer.link = False
            controller.set_active(False)
        self.assertFalse(self.win.native.captured)
        self.assertIn(('button', 'left', False), self.mac.native.events)
        self.assertTrue(self.win.local('button', 'left', False))

    def prepare_file_drag(self):
        for peer in (self.win_peer, self.mac_peer):
            peer.file_drag = True
        token = 'a' * 32
        self.win.file_drop = Mock()
        self.win.file_drop.offer.return_value = token
        self.win.file_drop.commit.return_value = True
        self.mac.drop_at = Mock()
        self.win.local('button', 'left', True)
        self.win.local('move', 84, 60, 12, 0)
        self.assertTrue(self.win.start_file_drag(['/样本.txt']))
        return token

    def test_file_drag_uses_destination_pointer_on_release(self):
        token = self.prepare_file_drag()
        self.win.local('move', 92, 61, 8, 1)
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('out', 'in'))
        self.assertIn(('key', 'escape', True), self.win.native.events)
        self.assertIn(('button', 'left', False), self.win.native.events)
        self.assertTrue(self.mac.incoming_file_drag())
        self.win.file_drop.commit.assert_not_called()
        self.win.local('relative-move', 20, 6)
        self.deliver()
        position = self.mac.position
        self.assertGreater(position[0], 2)
        self.assertTrue(self.win.local('button', 'left', False))
        self.deliver()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
        self.win.file_drop.commit.assert_called_once_with(token)
        self.win.file_drop.discard.assert_not_called()
        self.mac.drop_at.assert_called_once_with(token, position)
        self.assertTrue(all(event[0] == 'move' for event in self.mac.native.events))

    def test_file_drag_released_before_target_ack_is_not_committed(self):
        token = self.prepare_file_drag()
        self.assertFalse(self.win.local('button', 'left', False))
        self.deliver()
        self.win.file_drop.commit.assert_not_called()
        self.win.file_drop.discard.assert_called_once_with(token)
        self.mac.drop_at.assert_not_called()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))

    def test_file_drag_escape_only_cancels_local_gesture(self):
        token = self.prepare_file_drag()
        self.deliver()
        self.assertTrue(self.win.local('key', 'escape', True))
        self.assertTrue(self.win.local('key', 'escape', False))
        self.assertTrue(self.win.local('button', 'left', False))
        self.deliver()
        self.win.file_drop.commit.assert_not_called()
        self.win.file_drop.discard.assert_called_once_with(token)
        self.mac.drop_at.assert_not_called()
        self.assertEqual((self.win.mode, self.mac.mode), ('local', 'local'))
