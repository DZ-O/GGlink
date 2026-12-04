import math
import sys

from PySide6.QtCore import QObject, QRect, QTimer, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QLabel, QWidget


EDGE_WIDTH = 18
TOOL_FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
              | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)


def show_without_activation(window):
    window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    if sys.platform == 'darwin':
        window.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)


def edge_geometry(rect, layout):
    low, high = max(0, layout.offset), min(1, 1 + layout.offset)
    if layout.side in ('left', 'right'):
        start, end = math.ceil(low * (rect.height() - 1)), math.floor(high * (rect.height() - 1))
        width = min(EDGE_WIDTH, rect.width())
        x = rect.left() if layout.side == 'left' else rect.right() - width + 1
        return QRect(x, rect.top() + start, width, max(1, end - start + 1))
    start, end = math.ceil(low * (rect.width() - 1)), math.floor(high * (rect.width() - 1))
    height = min(EDGE_WIDTH, rect.height())
    y = rect.top() if layout.side == 'top' else rect.bottom() - height + 1
    return QRect(rect.left() + start, y, max(1, end - start + 1), height)


class DragEdge(QWidget):
    def __init__(self, start_drag):
        super().__init__(None, TOOL_FLAGS | Qt.WindowType.NoDropShadowWindowHint)
        self.start_drag = start_drag
        self.setAcceptDrops(True)
        self.setAccessibleName('跨屏拖放接缝')
        self.setStyleSheet('background: #b4a7ff;')
        self.setWindowOpacity(.70)
        show_without_activation(self)

    def dragEnterEvent(self, event):
        data = event.mimeData()
        urls = data.urls() if data.hasUrls() else []
        if (urls and all(url.isLocalFile() for url in urls)
                and event.possibleActions() & Qt.DropAction.CopyAction
                and self.start_drag(tuple(url.toLocalFile() for url in urls))):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        # 接缝只读取原生拖动来源，真正松手需要发生在对端目标窗口。
        event.ignore()


class DragOverlay(QObject):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.app = app
        self.edge = DragEdge(app.input.start_file_drag)
        self.hint = QLabel('拖到文件夹窗口松手', None, TOOL_FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.hint.setStyleSheet('color: #eeeafc; background: #292531; padding: 6px 10px;')
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        show_without_activation(self.hint)
        self.timer = QTimer(self)
        self.timer.setInterval(24)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def refresh(self):
        candidate = self.app.input.file_edge()
        incoming = self.app.input.incoming_file_drag()
        if not (candidate or incoming):
            self.edge.hide()
            self.hint.hide()
            return
        pointer = QCursor.pos()
        screen = QGuiApplication.screenAt(pointer)
        if screen is None:
            self.edge.hide()
            self.hint.hide()
            return
        if candidate and self.app.native.can_paste_files():
            geometry = edge_geometry(screen.geometry(), candidate[0])
            if not self.edge.isVisible() or self.edge.geometry() != geometry:
                self.edge.setGeometry(geometry)
                self.edge.show()
        else:
            self.edge.hide()
        if incoming:
            geometry = screen.availableGeometry()
            x = pointer.x() + 12
            y = pointer.y() + 16
            self.hint.adjustSize()
            if x + self.hint.width() > geometry.right():
                x = pointer.x() - self.hint.width() - 12
            if y + self.hint.height() > geometry.bottom():
                y = pointer.y() - self.hint.height() - 16
            self.hint.move(x, y)
            if not self.hint.isVisible():
                self.hint.show()
        else:
            self.hint.hide()

    def close(self):
        self.timer.stop()
        self.edge.close()
        self.hint.close()
