import math

from PySide6.QtCore import QLineF, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QStyle, QStyleOptionButton,
    QStackedWidget, QStyleOptionComboBox, QVBoxLayout, QWidget,
)

from .layout import Layout, clamp
from .peer import PAIR_UNFINISHED


STYLE = '''
QWidget { color: #e9eaee; font-size: 14px; }
QWidget#desktop, QWidget#pageBody, QDialog { background: #181a1d; }
QWidget#sidebar { background: #202226; border-right: 1px solid #2e3137; }
QScrollArea { background: #181a1d; border: none; }
QFrame#stageFrame { background: #202226; border: 1px solid #2c2f35; border-radius: 13px; }
QFrame#rule { border: none; background: #303238; min-height: 1px; max-height: 1px; }
QLabel#brand { font-size: 21px; font-weight: 720; }
QLabel#pageTitle { font-size: 30px; font-weight: 720; }
QLabel#section { font-size: 17px; font-weight: 690; }
QLabel#strong { font-size: 14px; font-weight: 660; }
QLabel#muted { color: #a6aab3; }
QLabel#fine, QLabel#status { color: #a6aab3; font-size: 13px; }
QLabel#code {
    background: #22212a; color: #d8d0ff; border: 1px solid #403952;
    border-radius: 9px; padding: 14px 10px; font-size: 28px; font-weight: 700;
}
QLabel#error {
    background: #2a2227; color: #f4ccd5; border: 1px solid #4c343e;
    border-radius: 7px; padding: 8px 10px;
}
QPushButton, QLineEdit, QComboBox {
    background: #25272d; border: 1px solid #3a3d46; border-radius: 7px;
}
QPushButton { min-height: 33px; padding: 0 12px; font-weight: 580; }
QPushButton:hover { background: #31343b; border-color: #50535f; }
QPushButton:pressed { background: #343740; }
QPushButton:disabled { background: #25272c; color: #787c86; border-color: #33353b; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QListWidget:focus { border-color: #a99cff; }
QPushButton[primary="true"] { background: #a99cff; color: #201a36; border-color: #a99cff; font-weight: 700; }
QPushButton[primary="true"]:hover { background: #bdb1ff; }
QPushButton[primary="true"]:focus { border-color: #e4dcff; }
QPushButton[primary="true"]:disabled { background: #37323f; color: #9d96ae; border-color: #454052; }
QPushButton[direction="true"] { min-width: 32px; padding: 0; font-size: 16px; }
QPushButton[direction="true"]:checked { background: #3a334d; color: #d9d0ff; border-color: #645583; }
QPushButton[direction="true"]:checked:focus { border-color: #ad9cf9; }
QPushButton[nav="true"], QPushButton[subtle="true"] {
    background: transparent; border: 1px solid transparent; color: #bcbdc6;
    padding: 0 10px; text-align: left;
}
QPushButton[nav="true"] { min-height: 39px; }
QPushButton[nav="true"]:hover, QPushButton[subtle="true"]:hover { background: #2a2d33; color: #f0eff4; }
QPushButton[nav="true"]:checked { background: #342e43; color: #dfd6ff; }
QPushButton[nav="true"]:focus, QPushButton[subtle="true"]:focus { border-color: #a99cff; }
QPushButton[subtle="true"]:disabled { color: #838791; background: transparent; border-color: transparent; }
QPushButton[link="true"] { background: transparent; color: #c7baff; border-color: transparent; }
QPushButton[link="true"]:hover { background: #2d2937; }
QPushButton[link="true"]:focus { border-color: #a99cff; }
QPushButton#historyButton::menu-indicator { subcontrol-position: center right; right: 6px; }
QLineEdit { min-height: 35px; padding: 0 10px; selection-background-color: #5d507c; }
QComboBox { min-height: 33px; padding: 0 27px 0 9px; }
QComboBox::drop-down { width: 24px; border: none; }
QComboBox QAbstractItemView, QListWidget { background: #222429; selection-background-color: #373045; }
QComboBox QAbstractItemView::item:disabled { color: #8e919c; }
QListWidget { border: 1px solid #34363e; border-radius: 8px; padding: 4px; outline: none; }
QListWidget::item { padding: 5px 7px; min-height: 22px; border-radius: 5px; }
QListWidget::item:hover { background: #30313a; }
QListWidget::item:selected { background: #3b344d; color: #eadfff; }
QScrollBar:vertical { width: 9px; background: transparent; margin: 0; }
QScrollBar::handle:vertical { min-height: 24px; background: #494c57; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #656874; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QCheckBox::indicator { width: 36px; height: 20px; background: transparent; }
QSlider { background: transparent; min-height: 24px; }
QSlider::groove:horizontal { height: 4px; background: #454751; border-radius: 2px; }
QSlider::handle:horizontal { width: 12px; margin: -4px 0; background: #a99cff; border-radius: 6px; }
QSlider::handle:horizontal:focus { background: #e2d9ff; }
QProgressBar { min-height: 5px; max-height: 5px; background: #3c3f47; border: none; border-radius: 2px; }
QProgressBar::chunk { background: #a99cff; border-radius: 2px; }
'''


DIRECTIONS = {
    'left': ('←', '左侧'), 'top': ('↑', '上方'),
    'bottom': ('↓', '下方'), 'right': ('→', '右侧'),
}


def label(text='', style='', wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    widget.setWordWrap(wrap)
    return widget


def button(text, callback, primary=False):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setProperty('primary', primary)
    widget.clicked.connect(callback)
    return widget


def rule():
    line = QFrame()
    line.setObjectName('rule')
    return line


def system_name(system):
    return 'macOS' if system == 'Darwin' else system or ''


def connection_status(state):
    if state['paused']:
        return '已暂停', 'attention'
    if not state['active']:
        return '等待系统解锁', 'attention'
    if state['connected']:
        if state['ready'] and state['remoteReady']:
            return '已连接', 'ready'
        return '已配对，等待权限', 'attention'
    if state['other'].get('id'):
        return '等待重连', ''
    return '未配对', ''


class CompactComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        button_area = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, self,
        )
        x, y = button_area.center().x(), button_area.center().y()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor('#bcbdc7' if self.isEnabled() else '#787b87')
            painter.setPen(QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QLineF(x - 3.5, y - 1.5, x, y + 2))
            painter.drawLine(QLineF(x, y + 2, x + 3.5, y - 1.5))


class ToggleCheckBox(QCheckBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        box = QRectF(self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self))
        state = self.checkState()
        selected = state != Qt.CheckState.Unchecked
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.hasFocus():
                painter.setPen(QPen(QColor('#ded5ff'), 1))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#a99cff' if selected and self.isEnabled() else '#555862'))
            painter.drawRoundedRect(box.adjusted(.5, .5, -.5, -.5), 9, 9)
            x = {Qt.CheckState.Unchecked: box.left() + 10, Qt.CheckState.PartiallyChecked: box.center().x(),
                 Qt.CheckState.Checked: box.right() - 10}[state]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#272132' if selected else '#e2e2e9'))
            painter.drawEllipse(QPointF(x, box.center().y()), 6, 6)


def glyph(name, color='#b9bbc4'):
    picture = QPixmap(40, 40)
    picture.setDevicePixelRatio(2)
    picture.fill(Qt.GlobalColor.transparent)
    with QPainter(picture) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if name in ('brand', 'layout', 'device'):
            if name == 'brand':
                painter.drawRoundedRect(QRectF(8.5, 2.5, 9, 8), 1.8, 1.8)
                painter.setBrush(QColor('#202226'))
                screen = QRectF(2, 6, 11, 8.5)
            elif name == 'layout':
                painter.drawRoundedRect(QRectF(11, 5.5, 7, 7), 1.5, 1.5)
                screen = QRectF(2, 5.5, 7, 7)
            else:
                screen = QRectF(2.5, 4, 15, 10)
            painter.drawRoundedRect(screen, 1.6, 1.6)
            x, y = screen.center().x(), screen.bottom()
            painter.drawLine(QLineF(x, y + 1, x, y + 3))
            painter.drawLine(QLineF(x - 2, y + 3, x + 2, y + 3))
        elif name == 'settings':
            for y, x in ((5, 7), (10, 13), (15, 8)):
                painter.drawLine(QLineF(3, y, x - 2, y))
                painter.drawLine(QLineF(x + 2, y, 17, y))
                painter.drawEllipse(QPointF(x, y), 1.7, 1.7)
        elif name == 'exit':
            painter.drawLine(QLineF(9.5, 4, 4.5, 4))
            painter.drawLine(QLineF(4.5, 4, 4.5, 16))
            painter.drawLine(QLineF(4.5, 16, 9.5, 16))
            painter.drawLine(QLineF(8.5, 10, 16.5, 10))
            painter.drawLine(QLineF(13.5, 7, 16.5, 10))
            painter.drawLine(QLineF(16.5, 10, 13.5, 13))
        else:
            painter.drawLine(QLineF(7.5, 5.5, 7.5, 14.5))
            painter.drawLine(QLineF(12.5, 5.5, 12.5, 14.5))
    return QIcon(picture)


class LinkDot(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(11, 11)
        self._tone = ''

    def set_tone(self, tone):
        if tone != self._tone:
            self._tone = tone
            self.update()

    def paintEvent(self, _event):
        color = {'ready': '#8fbd9f', 'attention': '#d2ae7b'}.get(self._tone, '#8a8e97')
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(QRectF(2, 2, 7, 7))


class DeviceRow(QWidget):
    def __init__(self, remote=False):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 9, 0, 9)
        row.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(glyph('device', '#b1a5ed' if remote else '#afb0bc').pixmap(23, 23))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setFixedSize(36, 36)
        icon.setStyleSheet('background: #282a30; border-radius: 8px;')
        row.addWidget(icon)
        copy = QVBoxLayout()
        copy.setSpacing(3)
        self.title = label('', 'strong', True)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail = label('', 'fine', True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy.addWidget(self.title)
        copy.addWidget(self.detail)
        row.addLayout(copy, 1)
        self.tag = label('', 'fine')
        row.addWidget(self.tag, 0, Qt.AlignmentFlag.AlignVCenter)
        self.actions = row

    def set_device(self, name, detail, tag):
        self.title.setText(name)
        self.detail.setText(detail)
        self.tag.setText(tag)


class ScreenTopology(QWidget):
    layout_preview = Signal(object)
    layout_committed = Signal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setAccessibleName('屏幕排列示意图')
        self.setAccessibleDescription('可拖动对方屏幕，也可使用下方方向和错开位置控件。')
        self.layout_position = Layout()
        self.drag = None
        self.local_screen = {}
        self.remote_screen = {}
        self.local_os = ''
        self.remote = {}
        self.live = False

    def sizeHint(self):
        return QSize(610, 245)

    def set_view(self, state, live):
        local_screen, remote_screen = state['localScreen'], state['remoteScreen'] or {}
        local_os, remote = system_name(state['os']), state['other']
        if (local_screen, remote_screen, local_os, remote, live) == (
            self.local_screen, self.remote_screen, self.local_os, self.remote, self.live,
        ):
            return
        self.local_screen, self.remote_screen = local_screen, remote_screen
        self.local_os, self.remote, self.live = local_os, remote, live
        if not self.remote.get('id'):
            self.drag = None
            self.unsetCursor()
        self._describe_position()
        self.update()

    def set_position(self, position):
        if self.layout_position != position:
            self.layout_position = position
            self._describe_position()
            self.update()

    def _describe_position(self):
        if self.remote.get('id'):
            side = DIRECTIONS[self.layout_position.side][1]
            offset = round(self.layout_position.offset * 100)
            name = self.remote.get('name') or '对方电脑'
            self.setAccessibleDescription(
                f'{name}位于本机{side}，错开 {offset}%。可拖动对方屏幕或使用下方控件。'
            )
        else:
            self.setAccessibleDescription('配对后可以排列两块屏幕。')

    @staticmethod
    def _aspect(screen):
        return clamp((screen.get('w') or 1600) / (screen.get('h') or 1000), .5, 3.2)

    def _measure(self):
        width, height = self.width(), self.height()
        local_ratio = self._aspect(self.local_screen)
        if not self.remote.get('id'):
            w = min(330, width * .58, (height - 58) * local_ratio)
            h = w / local_ratio
            return QRectF((width - w) / 2, (height - h) / 2 - 6, w, h), QRectF()

        remote_ratio = self._aspect(self.remote_screen)
        side, offset = self.layout_position.side, self.layout_position.offset
        horizontal = side in ('left', 'right')
        if horizontal:
            local = QRectF(0, 0, local_ratio, 1)
            remote = QRectF(-remote_ratio if side == 'left' else local_ratio, offset, remote_ratio, 1)
        else:
            local = QRectF(0, 0, 1, 1 / local_ratio)
            remote = QRectF(offset, -1 / remote_ratio if side == 'top' else 1 / local_ratio, 1, 1 / remote_ratio)
        bounds = local.united(remote)
        scale = min((width - 84) / bounds.width(), (height - 62) / bounds.height(), 163 if horizontal else 235)
        origin = QPointF(width / 2, height / 2 - 5) - bounds.center() * scale
        local = self._scale_rect(local, scale, origin)
        remote = self._scale_rect(remote, scale, origin)
        dx, dy = {'left': (-10, 0), 'right': (10, 0), 'top': (0, -10), 'bottom': (0, 10)}[side]
        return local.translated(-dx / 2, -dy / 2), remote.translated(dx / 2, dy / 2)

    @staticmethod
    def _scale_rect(rect, scale, origin):
        return QRectF(rect.topLeft() * scale + origin, rect.size() * scale)

    def paintEvent(self, _event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            local, remote = self._measure()
            stands = remote.isEmpty() or self.layout_position.side in ('left', 'right')
            self._paint_screen(painter, local, '本机', self.local_os, self.local_screen, False, stands)
            if not remote.isEmpty():
                title = self.remote.get('name') or '对方电脑'
                self._paint_screen(painter, remote, title, system_name(self.remote.get('os')),
                                   self.remote_screen, True, stands)
                self._paint_seam(painter, local, remote)

    def _paint_screen(self, painter, rect, title, system, screen, remote, stand):
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        if stand and rect.height() >= 76:
            base = rect.center().x()
            stem = QRectF(base - 8, rect.bottom() - 2, 16, 14)
            painter.setBrush(QColor('#34363d'))
            painter.drawRoundedRect(stem, 2, 2)
            painter.setBrush(QColor('#454752'))
            painter.drawRoundedRect(QRectF(base - 29, rect.bottom() + 11, 58, 4), 2, 2)
        for spread, alpha in ((5, 15), (2, 32)):
            painter.setBrush(QColor(0, 0, 0, alpha))
            shadow = rect.adjusted(-spread, -spread / 2, spread, spread).translated(0, 5)
            painter.drawRoundedRect(shadow, 9 + spread, 9 + spread)
        painter.setBrush(QColor('#27282d'))
        painter.setPen(QPen(QColor('#67616f' if remote else '#575a65'), 1))
        painter.drawRoundedRect(rect, 9, 9)

        panel = rect.adjusted(5, 5, -5, -7)
        fill = QLinearGradient(panel.topLeft(), panel.bottomRight())
        fill.setColorAt(0, QColor('#504a60' if remote else '#3c404a'))
        fill.setColorAt(1, QColor('#36313f' if remote else '#2d2f36'))
        shape = QPainterPath()
        shape.addRoundedRect(panel, 5, 5)
        painter.fillPath(shape, QBrush(fill))
        painter.save()
        painter.setClipPath(shape)
        folds = QPainterPath(QPointF(panel.left(), panel.bottom() - panel.height() * .17))
        folds.cubicTo(panel.center().x(), panel.top() + panel.height() * .18,
                      panel.right(), panel.top() + panel.height() * .73, panel.right() + 2, panel.top())
        folds.lineTo(panel.right() + 2, panel.bottom() + 2)
        folds.lineTo(panel.left(), panel.bottom() + 2)
        folds.closeSubpath()
        painter.fillPath(folds, QColor('#493f59' if remote else '#383b46'))
        painter.restore()

        centered = Qt.AlignmentFlag.AlignCenter
        roomy = panel.height() >= 55 and panel.width() >= 54
        font = painter.font()
        font.setPixelSize(16 if roomy else 12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor('#f0edf6'))
        title = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, max(1, round(panel.width() - 12)))
        title_y = panel.center().y() - (21 if roomy else 10)
        painter.drawText(QRectF(panel.left() + 5, title_y, panel.width() - 10, 20), centered, title)
        if roomy:
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(QColor('#d3cdda' if remote else '#c6c9d1'))
            size = f"{screen['w']} × {screen['h']}" if screen.get('w') and screen.get('h') else ''
            detail = '  ·  '.join(part for part in (system, size) if part)
            detail_rect = QRectF(panel.left() + 5, panel.center().y() + 3, panel.width() - 10, 16)
            if painter.fontMetrics().horizontalAdvance(detail) > detail_rect.width():
                detail = system
            painter.drawText(detail_rect, centered, detail)
        painter.restore()

    def _paint_seam(self, painter, local, remote):
        side = self.layout_position.side
        if side in ('left', 'right'):
            overlap = (max(local.top(), remote.top()) + min(local.bottom(), remote.bottom())) / 2
            inner, outer = (local.left(), remote.right()) if side == 'left' else (local.right(), remote.left())
            line = QLineF(inner - 1 if side == 'left' else inner + 1, overlap, outer, overlap)
        else:
            overlap = (max(local.left(), remote.left()) + min(local.right(), remote.right())) / 2
            inner, outer = (local.top(), remote.bottom()) if side == 'top' else (local.bottom(), remote.top())
            line = QLineF(overlap, inner - 1 if side == 'top' else inner + 1, overlap, outer)
        color = QColor('#b3a3ff' if self.live else '#83818e')
        painter.setPen(QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(line)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(line.center(), 2.5, 2.5)


    def mousePressEvent(self, event):
        local, remote = self._measure()
        if event.button() == Qt.MouseButton.LeftButton and remote.contains(event.position()):
            self.drag = local, remote, event.position(), self.layout_position
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def _move_screen(self, point):
        local, remote, start, original = self.drag
        movement = point - start
        if movement.manhattanLength() < QApplication.startDragDistance():
            position = original
        else:
            center = remote.center() + movement - local.center()
            x = center.x() / (local.width() + remote.width())
            y = center.y() / (local.height() + remote.height())
            corner = remote.topLeft() + movement - local.topLeft()
            if abs(x) >= abs(y):
                side = 'left' if x < 0 else 'right'
                relative = corner.y() / local.height()
            else:
                side = 'top' if y < 0 else 'bottom'
                relative = corner.x() / local.width()
            position = Layout(side, round(clamp(relative, -.9, .9), 2))
        self.set_position(position)
        self.layout_preview.emit(position)

    def mouseMoveEvent(self, event):
        if self.drag:
            self._move_screen(event.position())
            event.accept()
            return
        _, remote = self._measure()
        if remote.contains(event.position()):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if not self.drag or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._move_screen(event.position())
        _, _, _, original = self.drag
        self.drag = None
        self.unsetCursor()
        if original != self.layout_position:
            self.layout_committed.emit(self.layout_position)
        event.accept()

    def leaveEvent(self, event):
        if not self.drag:
            self.unsetCursor()
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        if self.drag and event.key() == Qt.Key.Key_Escape:
            _, _, _, original = self.drag
            self.drag = None
            self.unsetCursor()
            self.set_position(original)
            self.layout_preview.emit(original)
            event.accept()
            return
        super().keyPressEvent(event)


class DesktopWindow(QMainWindow):
    close_requested = Signal()

    def __init__(self, command):
        super().__init__()
        self._command = command
        self._state = None
        self._action_error = ''
        self._display_entries = None
        self._discovered_devices = None
        self._pair_dialog = None
        self._seen_pair_code = None
        self._forget_dialog = None
        self._offset_timer = QTimer(self, singleShot=True, interval=180)
        self._offset_timer.timeout.connect(self._commit_offset)
        self._pair_timer = QTimer(self, singleShot=True, interval=8000)
        self._pair_timer.timeout.connect(self._refresh_pair_actions)
        self.setWindowTitle('GGlink 设置')
        self.setMinimumSize(780, 490)
        self.resize(1040, 690)
        self.setStyleSheet(STYLE)

        central = QWidget()
        central.setObjectName('desktop')
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._make_sidebar())

        work = QWidget()
        body = QVBoxLayout(work)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self._error_area = QWidget()
        error_layout = QVBoxLayout(self._error_area)
        error_layout.setContentsMargins(30, 12, 30, 0)
        self._error = label('', 'error', True)
        error_layout.addWidget(self._error)
        self._error_area.hide()
        body.addWidget(self._error_area)
        self._stack = QStackedWidget()
        self._stack.addWidget(self._make_arrangement())
        self._stack.addWidget(self._make_devices())
        self._stack.addWidget(self._make_preferences())
        body.addWidget(self._stack, 1)
        self._activity = self._make_transfer()
        body.addWidget(self._activity)
        root.addWidget(work, 1)
        self.setCentralWidget(central)
        self._show_page(0)

    def _make_sidebar(self):
        sidebar = QWidget()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(182)
        column = QVBoxLayout(sidebar)
        column.setContentsMargins(14, 23, 14, 15)
        column.setSpacing(5)
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(8, 0, 0, 0)
        brand_row.setSpacing(8)
        mark = QLabel()
        mark.setPixmap(glyph('brand', '#c5b7ff').pixmap(24, 24))
        brand_row.addWidget(mark)
        brand_row.addWidget(label('GGlink', 'brand'), 1)
        column.addLayout(brand_row)
        column.addSpacing(19)

        group = QButtonGroup(self)
        self._navigation = []
        for index, (name, symbol) in enumerate((('屏幕排列', 'layout'), ('设备', 'device'), ('设置', 'settings'))):
            item = button(name, lambda checked=False, value=index: self._show_page(value))
            item.setProperty('nav', True)
            item.setCheckable(True)
            item.setIcon(glyph(symbol))
            item.setIconSize(QSize(18, 18))
            group.addButton(item)
            self._navigation.append(item)
            column.addWidget(item)
        column.addStretch(1)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(10, 0, 0, 0)
        status_row.setSpacing(6)
        self._link_dot = LinkDot()
        self._status = label('正在读取', 'status', True)
        status_row.addWidget(self._link_dot)
        status_row.addWidget(self._status, 1)
        column.addLayout(status_row)
        column.addSpacing(7)
        column.addWidget(rule())
        self._pause = button('暂停共享', lambda: self._dispatch('toggle'))
        self._pause.setProperty('subtle', True)
        self._pause.setIcon(glyph('pause'))
        self._pause.setIconSize(QSize(17, 17))
        self._pause.setEnabled(False)
        column.addWidget(self._pause)
        quit_button = button('退出 GGlink', lambda: self._dispatch('quit'))
        quit_button.setProperty('subtle', True)
        quit_button.setIcon(glyph('exit'))
        quit_button.setIconSize(QSize(17, 17))
        column.addWidget(quit_button)
        return sidebar

    def _show_page(self, page):
        self._navigation[page].setChecked(True)
        self._stack.setCurrentIndex(page)
        self._show_transfer()

    def _show_add_device(self):
        self._show_page(1)
        target = self._nearby_devices if self._nearby_devices.isVisible() else self._host
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def _show_permissions(self):
        self._show_page(1)
        self._stack.currentWidget().ensureWidgetVisible(self._permissions, 0, 16)
        for control in self._permission_buttons.values():
            if control.isVisible():
                control.setFocus(Qt.FocusReason.OtherFocusReason)
                break

    def _page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName('pageBody')
        column = QVBoxLayout(body)
        column.setContentsMargins(30, 24, 30, 13)
        column.setSpacing(0)
        scroll.setWidget(body)
        return scroll, column

    def _make_permissions(self):
        self._permissions = QWidget()
        column = QVBoxLayout(self._permissions)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(rule())
        column.addSpacing(8)
        column.addWidget(label('键鼠权限', 'section'))
        self._warning = label('', 'muted', True)
        self._permission_help = label('', 'muted', True)
        self._permission_help.hide()
        column.addWidget(self._warning)
        column.addWidget(self._permission_help)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._permission_buttons = {}
        for kind, name in (('accessibility', '打开辅助功能'), ('input-monitoring', '打开输入监控')):
            control = button(name, lambda checked=False, value=kind: self._request_permission(value))
            self._permission_buttons[kind] = control
            actions.addWidget(control)
        actions.addStretch(1)
        column.addLayout(actions)
        return self._permissions

    def _make_arrangement(self):
        page, column = self._page()
        header = QHBoxLayout()
        header.setSpacing(9)
        header.addWidget(label('屏幕排列', 'pageTitle'), 1)
        display_label = label('本机显示器', 'fine')
        self._display = CompactComboBox()
        self._display.setAccessibleName('本机显示器')
        display_label.setBuddy(self._display)
        self._display.activated.connect(self._select_display)
        header.addWidget(display_label)
        header.addWidget(self._display)
        column.addLayout(header)
        column.addSpacing(5)
        self._arrangement_help = label('拖动对方屏幕，设定鼠标从哪一侧跨屏。', 'muted', True)
        column.addWidget(self._arrangement_help)
        column.addSpacing(16)

        self._arrangement_warning = QWidget()
        warning_row = QHBoxLayout(self._arrangement_warning)
        warning_row.setContentsMargins(0, 0, 0, 8)
        warning_row.addWidget(label('键鼠共享需要系统权限。', 'muted'), 1)
        link = button('查看权限', self._show_permissions)
        link.setProperty('link', True)
        warning_row.addWidget(link)
        column.addWidget(self._arrangement_warning)
        self._arrangement_warning.hide()

        stage = QFrame()
        stage.setObjectName('stageFrame')
        stage_layout = QVBoxLayout(stage)
        stage_layout.setContentsMargins(1, 1, 1, 1)
        stage_layout.setSpacing(0)
        self._topology = ScreenTopology()
        self._topology.layout_preview.connect(self._paint_position)
        self._topology.layout_committed.connect(self._commit_position)
        stage_layout.addWidget(self._topology, 1)
        self._empty_action = button('添加设备', self._show_add_device, primary=True)
        stage_layout.addWidget(self._empty_action, 0, Qt.AlignmentFlag.AlignHCenter)
        self._empty_spacing = QWidget()
        self._empty_spacing.setFixedHeight(28)
        stage_layout.addWidget(self._empty_spacing)
        column.addWidget(stage, 1)

        self._layout_controls = QWidget()
        tools = QHBoxLayout(self._layout_controls)
        tools.setContentsMargins(0, 12, 0, 0)
        tools.setSpacing(5)
        direction_group = QButtonGroup(self)
        self._directions = {}
        for side, (arrow, title) in DIRECTIONS.items():
            control = button(arrow, lambda checked=False, value=side: self._select_direction(value))
            control.setProperty('direction', True)
            control.setCheckable(True)
            control.setToolTip(title)
            control.setAccessibleName(f'将对方屏幕放在{title}')
            direction_group.addButton(control)
            self._directions[side] = control
            tools.addWidget(control)
        tools.addStretch(1)
        offset_label = label('错开位置', 'fine')
        self._offset = QSlider(Qt.Orientation.Horizontal)
        self._offset.setRange(-90, 90)
        self._offset.setPageStep(10)
        self._offset.setMinimumWidth(75)
        self._offset.setMaximumWidth(158)
        self._offset.setAccessibleName('错开位置')
        self._offset.valueChanged.connect(self._preview_offset)
        self._offset.sliderReleased.connect(self._commit_offset)
        offset_label.setBuddy(self._offset)
        self._offset_value = label('0%', 'fine')
        self._offset_value.setMinimumWidth(36)
        self._offset_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tools.addWidget(offset_label)
        tools.addSpacing(5)
        tools.addWidget(self._offset, 1)
        tools.addWidget(self._offset_value)
        tools.addWidget(button('对齐', self._align_screens))
        column.addWidget(self._layout_controls)
        self._layout_controls.hide()
        return page

    def _make_devices(self):
        page, column = self._page()
        column.addWidget(label('设备', 'pageTitle'))
        column.addSpacing(5)
        column.addWidget(label('配对后，两台电脑可以共享键鼠和剪贴板。', 'muted', True))
        column.addSpacing(24)
        column.addWidget(label('我的设备', 'section'))
        column.addSpacing(6)
        self._local_device = DeviceRow()
        self._local_device.set_device('本机', '', '本机')
        column.addWidget(self._local_device)
        column.addWidget(rule())

        self._paired = DeviceRow(remote=True)
        self._paired.actions.addSpacing(6)
        self._paired.actions.addWidget(button('解除配对', self._confirm_forget), 0, Qt.AlignmentFlag.AlignVCenter)
        column.addWidget(self._paired)
        self._paired.hide()

        self._discovery = QWidget()
        discovery = QVBoxLayout(self._discovery)
        discovery.setContentsMargins(0, 14, 0, 0)
        discovery.setSpacing(8)
        discovery.addWidget(label('添加设备', 'section'))
        discovery.addWidget(label('在另一台电脑打开 GGlink，并连接到同一局域网。', 'muted', True))
        discovery.addSpacing(4)
        discovery.addWidget(label('附近的电脑', 'strong'))
        self._discovery_status = label('正在查找局域网设备…', 'fine', True)
        discovery.addWidget(self._discovery_status)
        self._nearby_devices = QListWidget()
        self._nearby_devices.setAccessibleName('附近的电脑')
        self._nearby_devices.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._nearby_devices.setFixedHeight(70)
        self._nearby_devices.currentItemChanged.connect(self._refresh_pair_actions)
        self._nearby_devices.itemActivated.connect(self._pair_discovered)
        self._nearby_devices.hide()
        discovery.addWidget(self._nearby_devices)
        self._nearby_pair = button('配对所选电脑', lambda: self._pair_discovered(self._nearby_devices.currentItem()))
        self._nearby_pair.hide()
        discovery.addWidget(self._nearby_pair, 0, Qt.AlignmentFlag.AlignRight)
        manual_label = label('手动输入对方的 IP 地址', 'strong')
        discovery.addWidget(manual_label)
        manual = QHBoxLayout()
        manual.setSpacing(7)
        self._host = QLineEdit()
        self._host.setAccessibleName('对方的 IP 地址')
        self._host.setMaxLength(253)
        self._host.setMaximumWidth(380)
        self._host.setPlaceholderText('例如 192.168.1.12')
        self._host.textChanged.connect(self._refresh_pair_actions)
        self._host.returnPressed.connect(self._pair_manual)
        manual_label.setBuddy(self._host)
        manual.addWidget(self._host, 1)
        self._manual_pair = button('配对', self._pair_manual, primary=True)
        self._manual_pair.setEnabled(False)
        manual.addWidget(self._manual_pair)
        manual.addStretch(1)
        discovery.addLayout(manual)
        self._network_help = label('若对方在线，请在 Mac 的「系统设置 → 隐私与安全性 → 本地网络」中允许 GGlink 后重试。',
                                   'muted', True)
        self._network_help.hide()
        discovery.addWidget(self._network_help)
        column.addWidget(self._discovery)
        column.addSpacing(19)
        column.addWidget(self._make_permissions())
        column.addStretch(1)
        return page

    def _preference_row(self, title, description, control):
        line = QHBoxLayout()
        line.setContentsMargins(0, 14, 0, 14)
        line.setSpacing(14)
        copy = QVBoxLayout()
        copy.setSpacing(5)
        copy.addWidget(label(title, 'strong'))
        copy.addWidget(label(description, 'muted', True))
        line.addLayout(copy, 1)
        line.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        return line

    def _make_preferences(self):
        page, column = self._page()
        column.addWidget(label('设置', 'pageTitle'))
        column.addSpacing(27)
        self._startup = ToggleCheckBox()
        self._startup.setAccessibleName('登录系统时启动 GGlink')
        self._startup.setEnabled(False)
        self._startup.clicked.connect(self._toggle_startup)
        column.addLayout(self._preference_row('登录时启动', '登录系统后自动启动 GGlink。', self._startup))
        self._startup_detail = label('', 'muted', True)
        self._startup_detail.hide()
        column.addWidget(self._startup_detail)
        column.addWidget(rule())

        self._close_behavior = CompactComboBox()
        self._close_behavior.setAccessibleName('关闭窗口时')
        self._close_behavior.addItem('最小化窗口', 'taskbar')
        self._close_behavior.addItem('收起到托盘', 'tray')
        self._close_behavior.setEnabled(False)
        self._close_behavior.activated.connect(self._select_close_behavior)
        column.addLayout(self._preference_row('关闭窗口时', '关闭窗口后继续共享，可从所选位置重新打开。', self._close_behavior))
        self._tray_detail = label('', 'muted', True)
        self._tray_detail.hide()
        column.addWidget(self._tray_detail)
        column.addWidget(rule())

        controls = QWidget()
        history_controls = QHBoxLayout(controls)
        history_controls.setContentsMargins(0, 0, 0, 0)
        history_controls.setSpacing(10)
        self._history_button = QPushButton('查看历史')
        self._history_button.setObjectName('historyButton')
        self._history_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._history_button.setAccessibleName('查看剪贴板历史')
        self._history_switch = ToggleCheckBox()
        self._history_switch.setAccessibleName('记录剪贴板历史')
        self._history_switch.clicked.connect(
            lambda enabled: self._preference('clipboard-history-enable', enabled=enabled),
        )
        history_controls.addWidget(self._history_button)
        history_controls.addWidget(self._history_switch)
        column.addLayout(self._preference_row(
            '剪贴板历史', '在本机保存经 GGlink 同步的文字、链接和图片。关闭后停止记录，保留已有历史。', controls,
        ))
        column.addWidget(rule())

        self._update_automatic = ToggleCheckBox()
        self._update_automatic.setAccessibleName('自动检查更新')
        self._update_automatic.clicked.connect(lambda enabled: self._preference('update-automatic', enabled=enabled))
        column.addLayout(self._preference_row('软件更新', '自动检查更新', self._update_automatic))
        self._update_detail = label('', 'muted', True)
        column.addWidget(self._update_detail)
        update_actions = QHBoxLayout()
        self._update_check = button('检查更新', lambda: self._preference('update-check'))
        self._update_install = button('下载并安装', lambda: self._preference('update-install'), primary=True)
        update_actions.addWidget(self._update_check)
        update_actions.addWidget(self._update_install)
        update_actions.addStretch(1)
        column.addLayout(update_actions)
        column.addStretch(1)
        return page

    def set_history_menu(self, menu):
        self._history_button.setMenu(menu)

    def _make_transfer(self):
        footer = QWidget()
        column = QVBoxLayout(footer)
        column.setContentsMargins(30, 0, 30, 15)
        column.setSpacing(10)
        column.addWidget(rule())
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(label('剪贴板', 'strong'))
        self._clipboard = label('连接后可在两台电脑之间复制和粘贴。', 'fine', True)
        row.addWidget(self._clipboard, 1)
        self._progress = QWidget()
        progress_layout = QHBoxLayout(self._progress)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(9)
        self._bar = QProgressBar()
        self._bar.setAccessibleName('剪贴板文件传输进度')
        self._bar.setTextVisible(False)
        self._bar.setFixedWidth(105)
        self._percent = label('0%', 'fine')
        self._percent.setMinimumWidth(35)
        progress_layout.addWidget(self._bar)
        progress_layout.addWidget(self._percent)
        row.addWidget(self._progress)
        self._progress.hide()
        column.addLayout(row)

        self._drag_activity = QWidget()
        drag_row = QHBoxLayout(self._drag_activity)
        drag_row.setContentsMargins(0, 0, 0, 0)
        drag_row.setSpacing(12)
        drag_row.addWidget(label('文件拖放', 'strong'))
        self._drag_notice = label('', 'fine', True)
        drag_row.addWidget(self._drag_notice, 1)
        self._drag_bar = QProgressBar()
        self._drag_bar.setAccessibleName('拖放文件传输进度')
        self._drag_bar.setTextVisible(False)
        self._drag_bar.setFixedWidth(105)
        self._drag_percent = label('', 'fine')
        drag_row.addWidget(self._drag_bar)
        drag_row.addWidget(self._drag_percent)
        self._cancel_drag = button('取消', lambda: self._dispatch('cancel-drag-transfer'))
        self._cancel_drag.setAccessibleName('取消拖放文件传输')
        drag_row.addWidget(self._cancel_drag)
        self._drag_activity.hide()
        column.addWidget(self._drag_activity)
        return footer

    def _show_transfer(self):
        state = self._state or {}
        drag = state.get('dragTransfer', {})
        active = state.get('notice') or state.get('progress') or drag.get('notice') or drag.get('progress')
        self._activity.setVisible(self._stack.currentIndex() == 0 or bool(active))


    def closeEvent(self, event):
        event.ignore()
        self.close_requested.emit()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._update_pair_dialog)

    def show_error(self, message):
        self._action_error = str(message)
        self._paint_error()

    def _paint_error(self):
        state = self._state or {}
        backend_error = state.get('error') or ''
        if state.get('other', {}).get('id') and backend_error == PAIR_UNFINISHED:
            backend_error = ''
        message = self._action_error or backend_error
        self._error.setText(message)
        self._error_area.setVisible(bool(message))

    def _dispatch(self, action, **fields):
        self.show_error('')
        try:
            self._command({'action': action, **fields})
        except Exception as error:
            self.show_error(str(error) or '操作未完成。')
            return False
        return True

    def set_state(self, state):
        self._state = state
        status, tone = connection_status(state)
        self._status.setText(status)
        self._link_dot.set_tone(tone)
        paired = bool(state['other'].get('id'))
        self._pause.setText('恢复共享' if state['paused'] else '暂停共享')
        self._pause.setEnabled(paired or state['paused'])
        self._set_permissions(state)
        self._set_displays(state)
        self._set_devices(state, status)
        self._set_preferences(state)
        self._set_clipboard(state)
        self._paint_error()
        self._update_pair_dialog()

        self._topology.set_view(state, tone == 'ready')
        self._layout_controls.setVisible(paired)
        self._empty_action.setVisible(not paired)
        self._empty_spacing.setVisible(not paired)
        self._arrangement_help.setText(
            '拖动对方屏幕，设定鼠标从哪一侧跨屏。' if paired else '添加另一台电脑后即可排列屏幕。'
        )
        if not paired:
            self._offset_timer.stop()
        if not (self._topology.drag or self._offset.isSliderDown() or self._offset_timer.isActive()):
            self._paint_position(Layout(**state['layout']))

    def _set_permissions(self, state):
        warning = state['warning'] or ''
        mac = state['os'] == 'Darwin'
        ready_text = '已允许辅助功能和输入监控。' if mac else '键鼠共享已就绪。'
        self._warning.setText(warning or ready_text)
        self._permissions.setVisible(bool(warning or state['ready']))
        self._arrangement_warning.setVisible(bool(warning) and mac)
        permissions = state.get('permissions') or {}
        missing = False
        for kind, control in self._permission_buttons.items():
            show_control = bool(warning) and mac and not permissions.get(kind)
            control.setVisible(show_control)
            missing = missing or show_control
        if not warning or not missing:
            self._permission_help.hide()

    def _set_displays(self, state):
        entries = list(state['displays'].items())
        if entries != self._display_entries:
            self._display_entries = entries
            self._display.clear()
            for number, (key, screen) in enumerate(entries, 1):
                resolution = f"{screen['w']} × {screen['h']}"
                self._display.addItem(f'显示器 {number}（{resolution}）', key)
        index = self._display.findData(state['display'])
        if index >= 0:
            self._display.setCurrentIndex(index)
        self._display.setEnabled(bool(entries))

    def _set_devices(self, state, status):
        local_detail = '  ·  '.join((system_name(state['os']), state['address'] or '未获取到局域网地址'))
        self._local_device.set_device(state['name'], local_detail, '本机')
        remote = state['other']
        paired = bool(remote.get('id'))
        self._paired.setVisible(paired)
        self._discovery.setVisible(not paired)
        if paired:
            detail = '  ·  '.join(part for part in (system_name(remote.get('os')), remote.get('host')) if part)
            self._paired.set_device(remote.get('name') or '对方电脑', detail, status)
        error = state['error'] or ''
        self._network_help.setVisible(not paired and state['os'] == 'Darwin' and error == PAIR_UNFINISHED)

        keys = ('id', 'name', 'os', 'host', 'port')
        observed = [tuple(device[key] for key in keys) for device in state['devices']]
        if observed != self._discovered_devices:
            self._discovered_devices = observed
            selected = self._nearby_devices.currentItem()
            selected_id = selected.data(Qt.ItemDataRole.UserRole)['id'] if selected else None
            with QSignalBlocker(self._nearby_devices):
                self._nearby_devices.clear()
                for observed_device in observed:
                    device = dict(zip(keys, observed_device))
                    item = QListWidgetItem(f"{device['name']} / {system_name(device['os'])}")
                    item.setData(Qt.ItemDataRole.UserRole, device)
                    item.setToolTip(f"{device['name']} ({device['host']})")
                    self._nearby_devices.addItem(item)
                    if device['id'] == selected_id:
                        self._nearby_devices.setCurrentItem(item)
                if observed and not self._nearby_devices.currentItem():
                    self._nearby_devices.setCurrentRow(0)
        if paired or state['pending'] or state['error']:
            self._pair_timer.stop()
        self._refresh_pair_actions()

    def _set_preferences(self, state):
        desktop = state.get('desktop') or {}
        settings = desktop.get('startup') or {}
        pending = bool(settings.get('pendingApproval'))
        self._startup.setTristate(pending)
        if pending:
            self._startup.setCheckState(Qt.CheckState.PartiallyChecked)
        else:
            self._startup.setChecked(bool(settings.get('enabled')))
        self._startup.setEnabled(bool(settings.get('available')))
        detail = settings.get('detail') or ''
        self._startup_detail.setText(detail)
        self._startup_detail.setVisible(bool(detail))
        tray = bool(desktop.get('trayAvailable'))
        tray_index = self._close_behavior.findData('tray')
        self._close_behavior.model().item(tray_index).setEnabled(tray)
        choice = desktop.get('close') if tray else 'taskbar'
        index = self._close_behavior.findData(choice)
        self._close_behavior.setCurrentIndex(max(0, index))
        self._close_behavior.setEnabled(tray)
        taskbar = '程序坞（Dock）' if state['os'] == 'Darwin' else '任务栏'
        self._close_behavior.setItemText(0, f'最小化到{taskbar}')
        tray_label = '菜单栏' if state['os'] == 'Darwin' else '系统托盘'
        self._close_behavior.setItemText(tray_index, f'收起到{tray_label}')
        self._tray_detail.setText(f'{tray_label}暂不可用，关闭窗口时将最小化。')
        self._tray_detail.setVisible(not tray)
        self._history_switch.setChecked(bool((state.get('clipboardHistory') or {}).get('enabled')))
        updates = desktop.get('updates') or {}
        available = bool(updates.get('available'))
        newer = bool(updates.get('version'))
        idle = not updates.get('busy')
        self._update_automatic.setEnabled(available)
        self._update_automatic.setChecked(available and bool(updates.get('automatic')))
        self._update_check.setVisible(available)
        self._update_check.setEnabled(idle)
        self._update_install.setVisible(available and newer)
        self._update_install.setEnabled(idle)
        self._update_detail.setText(f"当前版本 {state['version']}。{updates.get('detail') or ''}")
        self._navigation[2].setText('设置 · 有更新' if newer else '设置')

    def _set_clipboard(self, state):
        available = '可双向复制文字、链接、图片和文件。' if state['connected'] else '连接后可在两台电脑之间复制和粘贴。'
        self._clipboard.setText(state['notice'] or available)
        progress = state['progress']
        self._progress.setVisible(progress is not None)
        self._set_transfer_progress(progress, self._bar, self._percent)
        drag = state.get('dragTransfer', {})
        drag_progress = drag.get('progress')
        self._drag_notice.setText(drag.get('notice', ''))
        self._cancel_drag.setVisible(bool(drag.get('cancellable')))
        self._drag_bar.setVisible(drag_progress is not None)
        self._drag_percent.setVisible(drag_progress is not None and drag_progress['total'] is not None)
        self._set_transfer_progress(drag_progress, self._drag_bar, self._drag_percent)
        self._drag_activity.setVisible(bool(drag.get('notice')) or drag_progress is not None)
        self._show_transfer()

    @staticmethod
    def _set_transfer_progress(progress, bar, percent_label):
        if progress is None:
            return
        total = progress['total']
        if total is None:
            bar.setRange(0, 0)
            return
        bar.setRange(0, 100)
        percent = clamp(math.floor(100 * progress['done'] / total + .5), 0, 100) if total else 0
        bar.setValue(percent)
        percent_label.setText(f'{percent}%')

    def _request_permission(self, permission):
        if self._dispatch('permissions', permission=permission):
            self._permission_help.setText('在系统设置中开启 GGlink。列表里没有时，点「+」选取 GGlink.app。')
            self._permission_help.show()

    def _select_display(self, index):
        if not self._dispatch('display', display=self._display.itemData(index)) and self._state:
            self._set_displays(self._state)

    def _select_close_behavior(self, index):
        self._preference('desktop-close', behavior=self._close_behavior.itemData(index))

    def _toggle_startup(self, enabled):
        startup = ((self._state or {}).get('desktop') or {}).get('startup') or {}
        if startup.get('pendingApproval'):
            self._startup.setTristate(False)
            self._startup.setChecked(False)
            enabled = False
        self._preference('startup', enabled=enabled)

    def _preference(self, action, **fields):
        if not self._dispatch(action, **fields) and self._state:
            self._set_preferences(self._state)

    def _refresh_pair_actions(self, *_args):
        pending = (self._state or {}).get('pending')
        connecting = self._pair_timer.isActive()
        busy = connecting or bool(pending)
        nearby = bool(self._discovered_devices)
        self._nearby_devices.setVisible(nearby)
        self._nearby_pair.setVisible(nearby)
        self._nearby_pair.setEnabled(not busy and self._nearby_devices.currentItem() is not None)
        self._manual_pair.setEnabled(not busy and bool(self._host.text().strip()))
        self._discovery_status.setVisible(busy or not nearby)
        if pending and pending['code'] == self._seen_pair_code:
            message = '已回应配对请求，正在等待结果…'
        elif pending:
            message = '等待确认设备配对…'
        elif connecting:
            message = '正在联系对方电脑…'
        else:
            message = '还未发现附近的电脑。'
        self._discovery_status.setText(message)

    def _pair_discovered(self, item):
        if not item:
            return
        device = item.data(Qt.ItemDataRole.UserRole)
        self._request_pair(host=device['host'], port=device['port'], id=device['id'])

    def _pair_manual(self):
        host = self._host.text().strip()
        if host:
            self._request_pair(host=host)

    def _request_pair(self, **fields):
        if self._pair_timer.isActive() or (self._state or {}).get('pending'):
            return
        self._pair_timer.start()
        if not self._dispatch('pair', **fields):
            self._pair_timer.stop()
        self._refresh_pair_actions()

    def _new_dialog(self, title):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumWidth(350)
        column = QVBoxLayout(dialog)
        column.setContentsMargins(20, 17, 20, 17)
        column.setSpacing(10)
        column.addWidget(label(title, 'section'))
        return dialog, column

    def _dialog_actions(self, dialog, column, cancel, accept):
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        cancel_button = button(cancel, dialog.reject)
        cancel_button.setAutoDefault(False)
        accept_button = button(accept, dialog.accept, primary=True)
        accept_button.setAutoDefault(False)
        actions.addWidget(cancel_button)
        actions.addWidget(accept_button)
        column.addLayout(actions)
        # 确认配对或移除设备需要明确按下确认按钮。
        cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _update_pair_dialog(self):
        pending = (self._state or {}).get('pending')
        code = pending['code'] if pending else None
        if self._pair_dialog and self._pair_dialog.property('code') != code:
            expired = self._pair_dialog
            self._pair_dialog = None
            expired.reject()
        if not pending:
            self._seen_pair_code = None
            return
        if self._pair_dialog or self._seen_pair_code == code or not self.isVisible() or self.isMinimized():
            return
        dialog, column = self._new_dialog('确认设备配对')
        dialog.setProperty('code', code)
        self._pair_dialog = dialog
        column.addWidget(label(f"确认 {pending['name']} 上显示同一组代码。", 'muted', True))
        pairing_code = label(code, 'code')
        pairing_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pairing_code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(pairing_code)
        self._dialog_actions(dialog, column, '拒绝', '确认配对')
        dialog.finished.connect(lambda result: self._finish_pair(dialog, result))
        dialog.open()

    def _finish_pair(self, dialog, result):
        code = dialog.property('code')
        dialog.deleteLater()
        if dialog is not self._pair_dialog:
            return
        self._pair_dialog = None
        self._seen_pair_code = code
        if not self._dispatch('approve', approved=result == QDialog.DialogCode.Accepted, code=code):
            self._seen_pair_code = None
        self._refresh_pair_actions()

    def _confirm_forget(self):
        if self._forget_dialog:
            return
        dialog, column = self._new_dialog('解除配对')
        self._forget_dialog = dialog
        column.addWidget(label('两台电脑会断开连接。下次连接时需要重新确认配对。', 'muted', True))
        self._dialog_actions(dialog, column, '取消', '解除配对')
        dialog.finished.connect(lambda result: self._finish_forget(dialog, result))
        dialog.open()

    def _finish_forget(self, dialog, result):
        self._forget_dialog = None
        dialog.deleteLater()
        if result == QDialog.DialogCode.Accepted:
            self._dispatch('forget')

    def _paint_position(self, position):
        self._topology.set_position(position)
        self._directions[position.side].setChecked(True)
        percent = round(position.offset * 100)
        with QSignalBlocker(self._offset):
            self._offset.setValue(percent)
        self._offset_value.setText(f'{percent:+d}%' if percent else '0%')
        self._offset.setToolTip(f'错开位置 {percent}%')

    def _preview_offset(self, value):
        self._paint_position(Layout(self._topology.layout_position.side, value / 100))
        self._offset_timer.start()

    def _commit_offset(self):
        if not self._offset.isSliderDown():
            self._commit_position(self._topology.layout_position)

    def _align_screens(self):
        self._commit_position(Layout(self._topology.layout_position.side))

    def _select_direction(self, side):
        self._commit_position(Layout(side, self._topology.layout_position.offset))

    def _commit_position(self, position):
        self._offset_timer.stop()
        self._paint_position(position)
        if self._state and position != Layout(**self._state['layout']):
            if not self._dispatch('layout', side=position.side, offset=position.offset):
                self._paint_position(Layout(**self._state['layout']))
