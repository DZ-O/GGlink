import math
import threading
import time

from .file_drop import valid_drop_token
from .layout import Layout, OPPOSITE, clamp


MODIFIERS = {'ctrl', 'cmd', 'alt', 'shift', 'right-ctrl', 'right-cmd', 'right-alt', 'right-shift'}
EDIT_KEYS = {'A', 'C', 'V', 'X', 'Z'}
LOCAL_PRIORITY = .18
HANDOFF_TIMEOUT = .65
HANDOFF_RETREAT = 4
WINDOWS_MAC_ENTRY_INSET = 6
INWARD = {'left': (1, 0), 'right': (-1, 0), 'top': (0, 1), 'bottom': (0, -1)}
DRAG_EDGE_WIDTH = 48
LEFT_BUTTON = ('button', 'left')


def modifier(system):
    return 'cmd' if system == 'Darwin' else 'ctrl'


def inside_edge(rect, side, tangent, inset=2):
    x, y = rect.point(side, tangent)
    dx, dy = INWARD[side]
    return x + min(inset, rect.w - 1) * dx, y + min(inset, rect.h - 1) * dy


class Input:
    def __init__(self, native, peer, paste, file_drop=None, drop_at=None):
        self.native, self.peer, self.paste = native, peer, paste
        self.file_drop, self.drop_at = file_drop, drop_at
        self.lock = threading.RLock()
        self.mode = 'local'
        self.active = False
        self.block_until = 0
        self.last_local = 0
        self.position = None
        self.tangent = .5
        self.transfer = None
        self.serial = 0
        self.deadline = None
        self.pending_move = (0, 0)
        self.pending_retreat = 0
        self.mac_motion_sample = None
        self.mac_motion_remainder = (0, 0)
        self.cursor_capture = None
        self.legacy_enter = None
        self.physical = set()
        self.swallowed = set()
        self.unmapped_presses = {}
        self.injected = set()
        self.incoming_modifier = None
        self.output_modifier = None
        self.remote_shortcut = None
        self.remote_paste = False
        self.drag_token = None
        self.drag_motion = False

    def layout(self):
        record = self.peer.config.get('layout', {})
        return Layout(record.get('side', 'right'), record.get('offset', 0)).relative(
            self.peer.id < self.peer.current().get('id', self.peer.id))

    def set_active(self, active):
        with self.lock:
            if self.active and not active:
                self.reset()
            self.active = active

    def reset(self, tangent=None, notify=True):
        prior = self.mode
        captured = self.cursor_capture
        if notify:
            if prior in ('in', 'in-pending'):
                self.send_input('takeback')
            elif prior == 'out' or (prior == 'out-pending' and self.transfer is not None):
                self.send_input('cancel')
        if self.drag_token is not None and prior in ('out', 'out-pending'):
            self.file_drop.discard(self.drag_token)
        self.drag_token = None
        self.drag_motion = False
        self.mode = 'local'
        self.transfer = None
        self.cursor_capture = self.legacy_enter = None
        self.clear_deadline()
        self.pending_move = (0, 0)
        self.pending_retreat = 0
        self.mac_motion_sample = None
        self.mac_motion_remainder = (0, 0)
        self.block_until = time.monotonic() + LOCAL_PRIORITY if tangent is None else 0
        for kind, code in tuple(self.injected):
            self.native.inject(kind, code, False)
        self.injected.clear()
        self.incoming_modifier = None
        self.output_modifier = None
        self.remote_paste = False
        self.position = None
        if captured:
            rect = self.native.rect()
            self.position = inside_edge(rect, self.layout().side, self.tangent if tangent is None else tangent)
            self.native.release_cursor(self.position)

    def clear_deadline(self):
        if self.deadline:
            self.deadline.cancel()
            self.deadline = None

    def expire(self, serial):
        with self.lock:
            if self.mode == 'out-pending' and self.serial == serial:
                self.reset()

    def send_input(self, kind, **fields):
        if self.transfer is not None:
            fields['transfer'] = self.transfer
        return self.peer.send({'type': kind, **fields})

    def file_edge(self):
        with self.lock:
            if (self.file_drop is None or not getattr(self.peer, 'file_drag', False)
                    or not self.active or not self.peer.link or self.mode != 'local'
                    or self.physical != {LEFT_BUTTON} or not self.drag_motion
                    or time.monotonic() < self.block_until or self.position is None):
                return None
            rect, layout = self.native.rect(), self.layout()
            x, y = self.position
            if not rect.contains(x, y):
                return None
            if layout.side in ('left', 'right'):
                tangent = (y - rect.y) / max(1, rect.h - 1)
                edge_x, _ = rect.point(layout.side, tangent)
                distance = abs(x - edge_x)
            else:
                tangent = (x - rect.x) / max(1, rect.w - 1)
                _, edge_y = rect.point(layout.side, tangent)
                distance = abs(y - edge_y)
            if distance >= DRAG_EDGE_WIDTH or layout.cross(tangent) is None:
                return None
            return layout, tangent

    def start_file_drag(self, paths):
        with self.lock:
            edge = self.file_edge()
            if edge is None:
                return False
            layout, self.tangent = edge
            token = self.file_drop.offer(paths)
            if token is None:
                return False
            self.drag_token = token
            return self.request_handoff(layout, layout.cross(self.tangent), drag=token)

    def incoming_file_drag(self):
        with self.lock:
            return self.mode == 'in' and self.drag_token is not None

    def local_drag_action(self, kind, code, down):
        physical = (kind, code)
        if physical == LEFT_BUTTON and not down:
            token = self.drag_token
            self.swallowed.discard(physical)
            # 服务端只在这个实际松手事件后接受本次文件读取。
            if self.file_drop.commit(token) and self.send_input('drop', drag=token):
                self.drag_token = None
                self.reset(notify=False)
            else:
                self.reset()
        else:
            if kind in ('key', 'button'):
                if down:
                    self.swallowed.add(physical)
                else:
                    self.swallowed.discard(physical)
            if kind == 'key' and code == 'escape' and down:
                self.reset()
        return True

    def local(self, kind, *values):
        """由原生钩子调用，返回是否拦截本次物理输入。"""
        with self.lock:
            if kind == 'unmapped':
                return self.local_unmapped(*values)
            if (kind == 'move' and self.native.system == 'Darwin' and not any(values[2:4])
                    and (self.mode in ('in', 'in-pending')
                         or (self.mode == 'out-pending' and self.drag_token is not None))):
                return False
            if kind == 'relative-move':
                if self.mode == 'out':
                    return self.forward_move(*values, time.monotonic())
                return False
            if kind in ('cursor-lost', 'cursor-parked'):
                self.cursor_event(kind, values[0])
                return False
            if kind == 'capture-lost':
                self.reset()
                self.reset_physical()
                return False
            code, down = None, False
            if kind in ('key', 'button'):
                code, down = values
                physical = (kind, code)
                if physical == LEFT_BUTTON:
                    self.drag_motion = False
                if down:
                    self.physical.add(physical)
                else:
                    self.physical.discard(physical)
            now = time.monotonic()
            if self.mode in ('in', 'in-pending') or (not self.peer.link and self.mode != 'local'):
                self.reset()
            if kind == 'move':
                return self.local_move(*values, now=now)
            if self.mode == 'out-pending':
                self.reset()
            if self.mode == 'out':
                if self.drag_token is not None:
                    return self.local_drag_action(kind, code, down)
                fields = ({'code': code, 'down': down} if kind in ('key', 'button')
                          else {'dx': values[0], 'dy': values[1]})
                if self.send_input(kind, **fields):
                    if kind in ('key', 'button'):
                        if down:
                            self.swallowed.add(physical)
                        else:
                            self.swallowed.discard(physical)
                    return True
                self.reset()
            self.last_local = now
            if kind in ('key', 'button') and not down and physical in self.swallowed:
                self.swallowed.discard(physical)
                return True
            if kind == 'key' and down and code == 'V' and self.active:
                keys = {value for group, value in self.physical if group == 'key' and value in MODIFIERS}
                shortcut = modifier(self.native.system)
                if keys and keys <= {shortcut, 'right-' + shortcut} and self.paste():
                    self.swallowed.add(physical)
                    return True
            return False

    def local_unmapped(self, kind, code, down):
        physical = (kind, code)
        local_event = not self.unmapped_presses.get(physical, False)
        if ((local_event and self.mode in ('in', 'in-pending', 'out-pending'))
                or (self.mode == 'out' and not self.peer.link)):
            self.reset()
        # 未映射输入不参与转发，重复按下和松开都沿用首次按下的处理结果。
        if down:
            blocked = self.unmapped_presses.setdefault(physical, self.mode == 'out')
        else:
            blocked = self.unmapped_presses.pop(physical, False)
        if not blocked:
            self.last_local = time.monotonic()
        return blocked

    def forward_move(self, dx, dy, now):
        if self.native.system == 'Darwin':
            # 旧端逐帧取整。在源端攒满一像素再发送，未满的位移留给下一笔。
            total_x = clamp(dx + self.mac_motion_remainder[0], -16000, 16000)
            total_y = clamp(dy + self.mac_motion_remainder[1], -16000, 16000)
            dx, dy = math.trunc(total_x), math.trunc(total_y)
            self.mac_motion_remainder = (total_x - dx, total_y - dy)
        if not (dx or dy) or self.send_input('move', dx=clamp(dx, -16000, 16000),
                                             dy=clamp(dy, -16000, 16000)):
            return True
        self.reset()
        self.last_local = now
        return False

    def mac_pointer_delta(self, x, y, dx, dy, epoch):
        previous = self.mac_motion_sample
        self.mac_motion_sample = (epoch, x, y)
        if epoch is None or epoch % 2 or previous is None or epoch != previous[0]:
            return dx, dy
        delta_x, delta_y = x - previous[1], y - previous[2]
        if self.mode == 'out':
            # 出站时也可能遇到已排队的停放前坐标，只补偿可信的亚像素位移。
            delta_x = delta_x if abs(delta_x) < 1 else 0
            delta_y = delta_y if abs(delta_y) < 1 else 0
        return dx or delta_x, dy or delta_y

    def local_move(self, x, y, dx, dy, epoch=0, *, now):
        if self.native.system == 'Darwin':
            dx, dy = self.mac_pointer_delta(x, y, dx, dy, epoch)
        if self.mode == 'out':
            return self.forward_move(dx, dy, now)
        previous = self.position
        self.position = (x, y)
        if self.native.system == 'Windows' and previous and not (dx or dy):
            dx, dy = x - previous[0], y - previous[1]
        if self.mode == 'out-pending':
            ix, iy = INWARD[self.layout().side]
            edge = self.native.rect().point(self.layout().side, self.tangent)
            allowance = DRAG_EDGE_WIDTH if self.drag_token is not None else HANDOFF_RETREAT
            retreat = (x - edge[0]) * ix + (y - edge[1]) * iy > allowance
            mac_pointer = self.native.system == 'Darwin' and self.drag_token is None
            if mac_pointer:
                # 拦截后系统坐标可能停在接缝。累计向内位移，也保留对滞后坐标的保护。
                inward = dx * ix + dy * iy
                self.pending_retreat = max(0, self.pending_retreat + inward)
                retreat = self.pending_retreat > allowance or (
                    self.cursor_capture is None and retreat and inward > 0)
            if retreat:
                self.reset()
                self.last_local = now
                return False
            self.pending_move = (clamp(self.pending_move[0] + dx, -16000, 16000),
                                 clamp(self.pending_move[1] + dy, -16000, 16000))
            # Mac 将这些移动留给对端。Windows 需要本机绝对坐标落地以继续采样。
            return mac_pointer
        if self.native.system == 'Darwin' and not (dx or dy):
            return False
        self.last_local = now
        if LEFT_BUTTON in self.physical and (dx or dy):
            self.drag_motion = True
        if not self.active or not self.peer.link or self.physical or now < self.block_until or not previous:
            return False
        rect = self.native.rect()
        if not rect.contains(*previous):
            return False
        layout = self.layout()
        if self.native.system == 'Darwin':
            # 保留像素触边判定，绝对坐标基线使用未经舍入的原始值。
            inside = rect.contains(x, y)
            x, y = round(x), round(y)
            if inside:
                x = clamp(x, rect.x, rect.x + rect.w - 1)
                y = clamp(y, rect.y, rect.y + rect.h - 1)
        source_tangent = rect.touch(layout.side, x, y, dx, dy)
        destination = layout.cross(source_tangent)
        if destination is None:
            return False
        self.tangent = source_tangent
        if self.peer.input_handoff:
            # Windows 用绝对坐标算位移，首次触边应落到本机，后续坐标才有正确起点。
            return self.request_handoff(layout, destination) and self.native.system != 'Windows'
        return self.request_legacy_handoff(layout, destination)

    def begin_handoff(self):
        self.serial += 1
        self.mode = 'out-pending'
        self.deadline = threading.Timer(HANDOFF_TIMEOUT, self.expire, (self.serial,))
        self.deadline.daemon = True
        self.deadline.start()

    def request_handoff(self, layout, tangent, **fields):
        self.begin_handoff()
        self.transfer = self.serial
        if self.send_input('enter', tangent=tangent, side=OPPOSITE[layout.side], **fields):
            return True
        self.reset(notify=False)
        return False

    def request_legacy_handoff(self, layout, tangent):
        side = OPPOSITE[layout.side]
        if getattr(self.native, 'async_cursor_capture', False):
            # 旧协议的 enter 会直接启用对端输入，等 Quartz 首次停车成功再发送。
            self.transfer = None
            self.legacy_enter = side, tangent
            self.begin_handoff()
            if self.capture_cursor():
                return True
        elif self.acquire() and self.send_input('enter', tangent=tangent, side=side):
            return True
        self.reset(notify=False)
        return False

    def cursor_event(self, kind, capture):
        if capture is not self.cursor_capture:
            return
        if kind == 'cursor-lost':
            self.reset()
        elif self.legacy_enter is not None:
            side, tangent = self.legacy_enter
            self.legacy_enter = None
            if not self.active or not self.peer.link or capture is not self.native.cursor_capture:
                self.reset(notify=False)
                return
            if self.acquire() and self.send_input('enter', tangent=tangent, side=side):
                self.flush_pending_move()
            else:
                self.reset(notify=False)

    def capture_cursor(self):
        side = self.layout().side
        edge = self.native.rect().point(side, self.tangent)
        self.cursor_capture = self.native.capture_cursor(edge, side)
        return self.cursor_capture

    def acquire(self):
        if not self.cursor_capture and not self.capture_cursor():
            return False
        self.mode = 'out'
        self.last_local = 0
        self.clear_deadline()
        return True

    def reset_physical(self):
        with self.lock:
            self.physical.clear()
            self.swallowed.clear()
            self.unmapped_presses.clear()

    def flush_pending_move(self):
        dx, dy = self.pending_move
        self.pending_move = (0, 0)
        if self.native.system == 'Darwin' and self.drag_token is None:
            # 接缝容差内的反向抖动不能成为对端收到的第一笔回程移动。
            ix, iy = INWARD[self.layout().side]
            reverse = max(0, dx * ix + dy * iy)
            dx, dy = dx - reverse * ix, dy - reverse * iy
        self.forward_move(dx, dy, time.monotonic())

    def remote(self, message):
        kind = message.get('type')
        with self.lock:
            if not self.active:
                return
            if kind == 'enter':
                self.enter(message)
                return
            if message.get('transfer') != self.transfer:
                return
            if kind == 'entered' and self.mode == 'out-pending' and self.transfer is not None:
                if (self.acquire() and (self.drag_token is None or self.stop_native_drag())
                        and self.send_input('start')):
                    self.flush_pending_move()
                    return
                self.reset()
            elif kind == 'start' and self.mode == 'in-pending':
                self.activate_incoming()
            elif kind == 'cancel' and self.mode in ('in', 'in-pending'):
                self.reset(notify=False)
            elif kind == 'takeback' and self.mode in ('out', 'out-pending'):
                self.reset(notify=False)
            elif kind == 'return' and self.mode == 'out':
                tangent = self.coordinate(message['tangent'], 0, 1)
                self.reset(tangent, notify=False)
            elif self.mode == 'in':
                if kind == 'move':
                    self.remote_move(message)
                elif self.drag_token is not None:
                    if kind == 'drop':
                        if message.get('drag') != self.drag_token:
                            raise ValueError('文件拖放凭据不匹配')
                        token, position = self.drag_token, self.position
                        self.reset(notify=False)
                        self.drop_at(token, position)
                elif kind in ('key', 'button'):
                    code, down = message['code'], message['down']
                    if not isinstance(code, str) or len(code) > 24 or type(down) is not bool:
                        raise ValueError('输入事件无效')
                    if kind == 'key':
                        self.remote_key(code, down)
                    elif code in ('left', 'right', 'middle', 'back', 'forward'):
                        self.track(kind, code, down)
                elif kind == 'scroll':
                    self.native.inject('scroll', self.coordinate(message['dx'], -1200, 1200),
                                       self.coordinate(message['dy'], -1200, 1200))

    @staticmethod
    def coordinate(value, low, high):
        if type(value) not in (float, int) or not low <= value <= high:
            raise ValueError('输入坐标无效')
        return value

    def enter(self, message):
        tangent = self.coordinate(message['tangent'], 0, 1)
        side = message.get('side')
        transfer = message.get('transfer')
        token = message.get('drag')
        if token is not None and not valid_drop_token(token):
            raise ValueError('文件拖放凭据无效')
        if self.peer.input_handoff:
            if type(transfer) is not int or not 1 <= transfer < 2**52:
                raise ValueError('输入切换编号无效')
        elif transfer is not None:
            return
        info = self.peer.current()
        occupied = (self.mode in ('out', 'out-pending') and self.peer.id < info['id']
                    or self.mode in ('in', 'in-pending'))
        local_busy = (self.physical or getattr(self.native, 'cursor_restoring', False)
                      or (self.mode == 'local' and time.monotonic() - self.last_local < LOCAL_PRIORITY))
        drag_unavailable = token is not None and (not getattr(self.peer, 'file_drag', False) or self.drop_at is None)
        reply = {'type': 'takeback'}
        if transfer is not None:
            reply['transfer'] = transfer
        if side != self.layout().side or occupied or local_busy or drag_unavailable:
            # 旧端同时切换时由身份靠前的一端继续，另一端收到其 enter 后主动退出。
            if transfer is not None or not (self.mode == 'out' and occupied):
                self.peer.send(reply)
            return
        self.reset()
        if getattr(self.native, 'cursor_restoring', False):
            # 退出同时发起的捕获后，先让 Quartz 恢复本机光标，再接收入站定位。
            self.peer.send(reply)
            return
        self.transfer = transfer
        self.mode = 'in-pending'
        self.drag_token = token
        self.remote_shortcut = modifier(info['os'])
        # 让 Mac 发送的第一笔轻微反向位移到达 Windows 时留在接缝内。
        from_mac = self.native.system == 'Windows' and info['os'] == 'Darwin' and token is None
        self.position = inside_edge(self.native.rect(), side, tangent, WINDOWS_MAC_ENTRY_INSET if from_mac else 2)
        if transfer is None:
            self.activate_incoming()
        elif not self.send_input('entered'):
            self.reset(notify=False)

    def stop_native_drag(self):
        # 结束源端文件管理器的拖动。实际鼠标松手由 GGlink 用于提交跨屏拖放。
        if self.native.inject('key', 'escape', True) is False:
            return False
        if self.native.inject('key', 'escape', False) is False:
            return False
        if self.native.inject('button', 'left', False) is False:
            return False
        self.swallowed.add(LEFT_BUTTON)
        return True

    def activate_incoming(self):
        self.mode = 'in'
        if self.native.inject('move', *self.position) is False:
            self.reset()

    def remote_move(self, message):
        dx = self.coordinate(message['dx'], -16000, 16000)
        dy = self.coordinate(message['dy'], -16000, 16000)
        x, y = self.position[0] + dx, self.position[1] + dy
        rect = self.native.rect()
        x = round(clamp(x, rect.x, rect.x + rect.w - 1))
        y = round(clamp(y, rect.y, rect.y + rect.h - 1))
        current = self.layout()
        destination = current.cross(rect.touch(current.side, x, y, dx, dy))
        if destination is not None and not self.injected and self.incoming_modifier is None:
            self.send_input('return', tangent=destination)
            self.reset(notify=False)
            self.native.inject('move', x, y)
            return
        self.position = (x, y)
        if self.native.inject('move', x, y) is False:
            self.reset()

    def track(self, kind, code, down):
        if down:
            self.injected.add((kind, code))
        else:
            self.injected.discard((kind, code))
        self.native.inject(kind, code, down)

    def remote_key(self, code, down):
        if code in (self.remote_shortcut, 'right-' + self.remote_shortcut):
            if down:
                self.incoming_modifier = code
            else:
                self.incoming_modifier = None
                if self.output_modifier:
                    self.track('key', self.output_modifier, False)
                    self.output_modifier = None
            return
        if not down and code == 'V' and self.remote_paste:
            self.remote_paste = False
            return
        if down and self.incoming_modifier:
            other = any(group == 'key' and value in MODIFIERS and value != self.output_modifier
                        for group, value in self.injected)
            editing = code in EDIT_KEYS and not other
            output = modifier(self.native.system) if editing else self.incoming_modifier
            if output != self.output_modifier:
                if self.output_modifier:
                    self.track('key', self.output_modifier, False)
                self.track('key', output, True)
                self.output_modifier = output
            if code == 'V' and editing and self.paste():
                self.remote_paste = True
                return
        self.track('key', code, down)
