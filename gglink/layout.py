from dataclasses import dataclass


def clamp(value, low, high):
    return min(high, max(low, value))


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def contains(self, x, y):
        return self.x <= x < self.x + self.w and self.y <= y < self.y + self.h

    def point(self, side, tangent):
        x = self.x + round(tangent * max(0, self.w - 1))
        y = self.y + round(tangent * max(0, self.h - 1))
        if side == 'left':
            return self.x, y
        if side == 'right':
            return self.x + self.w - 1, y
        if side == 'top':
            return x, self.y
        return x, self.y + self.h - 1

    def touch(self, side, x, y, dx, dy):
        if side == 'left' and x <= self.x and dx < 0:
            return (y - self.y) / max(1, self.h - 1)
        if side == 'right' and x >= self.x + self.w - 1 and dx > 0:
            return (y - self.y) / max(1, self.h - 1)
        if side == 'top' and y <= self.y and dy < 0:
            return (x - self.x) / max(1, self.w - 1)
        if side == 'bottom' and y >= self.y + self.h - 1 and dy > 0:
            return (x - self.x) / max(1, self.w - 1)
        return None


OPPOSITE = {'left': 'right', 'right': 'left', 'top': 'bottom', 'bottom': 'top'}


@dataclass(frozen=True)
class Layout:
    # side 和 offset 采用第一个设备的视角。偏移与鼠标坐标使用相同的归一化坐标系。
    side: str = 'right'
    offset: float = 0

    def __post_init__(self):
        if self.side not in OPPOSITE or not -0.9 <= self.offset <= 0.9:
            raise ValueError('屏幕排列无效')

    def relative(self, first):
        return self if first else Layout(OPPOSITE[self.side], -self.offset)

    def cross(self, tangent):
        if tangent is None or not 0 <= tangent <= 1:
            return None
        other = tangent - self.offset
        return other if 0 <= other <= 1 else None
