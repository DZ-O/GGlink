import sys
import threading
import time

from PySide6.QtCore import QDateTime, QEvent, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import startup
from .desktop_updates import DesktopUpdates
from .desktop_window import DesktopWindow
from .drag_overlay import DragOverlay


CLIPBOARD_HISTORY_KINDS = {'text': '文字', 'link': '链接', 'image': '图片'}
CLIPBOARD_HISTORY_ERRORS = {
    'clipboard-history-enable': '无法更改剪贴板历史设置。',
    'clipboard-history-restore': '无法恢复这条记录，请重新打开剪贴板历史后重试。',
    'clipboard-history-clear': '无法清空剪贴板历史。',
}


def application_icon(tray=False):
    picture = QPixmap(64, 64)
    picture.fill(Qt.GlobalColor.transparent)
    with QPainter(picture) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if tray and sys.platform == 'darwin':
            painter.setBrush(QColor('#111111'))
            painter.drawRoundedRect(QRectF(6, 29, 32, 22), 4, 4)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.drawRoundedRect(QRectF(23, 12, 38, 26), 5, 5)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.drawRoundedRect(QRectF(26, 14, 32, 21), 4, 4)
        else:
            painter.setBrush(QColor('#202226'))
            painter.drawRoundedRect(QRectF(1, 1, 62, 62), 13, 13)
            painter.setBrush(QColor('#757091'))
            painter.drawRoundedRect(QRectF(9, 26, 31, 23), 4, 4)
            painter.setBrush(QColor('#202226'))
            painter.drawRoundedRect(QRectF(24, 13, 34, 27), 5, 5)
            painter.setBrush(QColor('#b4a7ff'))
            painter.drawRoundedRect(QRectF(27, 16, 28, 21), 3, 3)
    icon = QIcon(picture)
    if tray and sys.platform == 'darwin':
        icon.setIsMask(True)
    return icon


class DesktopRuntime(QObject):
    show_requested = Signal()
    quit_requested = Signal()

    def __init__(self, app, server, qt):
        super().__init__()
        self.app, self.server, self.qt = app, server, qt
        self.quitting = False
        self.next_startup_check = 0
        self.window = DesktopWindow(self.command)
        self.drag_overlay = DragOverlay(app, self) if app.peer.file_drag_enabled else None
        self.window.setWindowIcon(qt.windowIcon())
        self.window.close_requested.connect(self.close_window, Qt.ConnectionType.QueuedConnection)
        self.show_requested.connect(self.show_window, Qt.ConnectionType.QueuedConnection)
        self.quit_requested.connect(self.quit, Qt.ConnectionType.QueuedConnection)
        self.server.request_show = self.show_requested.emit
        self.server.request_quit = self.quit_requested.emit

        self.tray = QSystemTrayIcon(application_icon(tray=True), self)
        self.tray.setToolTip('GGlink')
        self.menu = QMenu(self.window)
        self.menu.addAction('打开 GGlink', self.show_window)
        self.pause_action = self.menu.addAction('暂停共享', lambda: self.command({'action': 'toggle'}))
        self.history_menu = self._new_history_menu(self.menu)
        self.menu.addMenu(self.history_menu)
        self.window.set_history_menu(self._new_history_menu(self.window))
        self.cancel_drag_action = self.menu.addAction('取消拖放传输', lambda: self.command({'action': 'cancel-drag-transfer'}))
        self.cancel_drag_action.setVisible(False)
        self.menu.addSeparator()
        self.menu.addAction('退出 GGlink', self.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.on_tray_activated)
        self.updates = DesktopUpdates(app.peer, self)
        self.updates.changed.connect(self.refresh)
        self.updates.found.connect(self._notify_update)
        self.updates.quit_for_install.connect(self.quit)
        self.timer = QTimer(self)
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.refresh)
        qt.installEventFilter(self)

    def _new_history_menu(self, parent):
        menu = QMenu('剪贴板历史', parent)
        menu.aboutToShow.connect(lambda: self._populate_history_menu(menu))
        return menu

    def _populate_history_menu(self, menu):
        menu.clear()
        history = self.app.state().get('clipboardHistory', {})
        try:
            entries = self.app.history_entries()
        except Exception:
            entries = None
            menu.addAction('暂时无法读取剪贴板历史').setEnabled(False)
        else:
            for entry in entries:
                kind = CLIPBOARD_HISTORY_KINDS[entry['kind']]
                preview = ' '.join(entry['label'].split())
                title = f'{kind} · {preview}' if preview and preview != kind else kind
                title = menu.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, 310)
                recorded_at = QDateTime.fromSecsSinceEpoch(int(entry['recorded_at'])).toString('MM-dd HH:mm')
                action = menu.addAction(f"{title.replace('&', '&&')}    {recorded_at}")
                action.triggered.connect(lambda checked=False, entry_id=entry['id']:
                                         self._history_command('clipboard-history-restore', id=entry_id))
                if entry['thumbnail']:
                    picture = QPixmap()
                    if picture.loadFromData(entry['thumbnail']):
                        action.setIcon(QIcon(picture))
                        action.setIconVisibleInMenu(True)
            if not entries:
                menu.addAction('暂无剪贴板记录').setEnabled(False)

        menu.addSeparator()
        enabled = bool(history.get('enabled'))
        menu.addAction('停止记录' if enabled else '开启记录',
                       lambda: self._history_command('clipboard-history-enable', enabled=not enabled))
        clear = menu.addAction('清空历史', lambda: self._history_command('clipboard-history-clear'))
        clear.setEnabled(bool(history.get('count') if entries is None else entries))

    def _history_command(self, action, **fields):
        self.window.show_error('')
        try:
            self.command({'action': action, **fields})
        except Exception:
            message = CLIPBOARD_HISTORY_ERRORS[action]
            if self.window.isVisible() and not self.window.isMinimized():
                self.window.show_error(message)
            else:
                self.tray.showMessage('GGlink', message, QSystemTrayIcon.MessageIcon.Warning)

    def eventFilter(self, target, event):
        if target is self.qt and event.type() == QEvent.Type.Quit:
            self.quit()
            return True
        return super().eventFilter(target, event)

    def _notify_update(self, version):
        if self.tray.isVisible():
            self.tray.showMessage('GGlink 有新版本', f'可在设置中更新到 GGlink {version}。')

    def refresh(self):
        self.updates.tick()
        self.app.tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        now = time.monotonic()
        if now >= self.next_startup_check:
            self.next_startup_check = now + 3
            try:
                self.app.startup = startup.startup_status()
            except (OSError, RuntimeError, ValueError) as error:
                self.app.startup = {'enabled': False, 'available': False, 'detail': str(error)}
        prefer_tray = self.app.close_behavior() == 'tray'
        use_tray = prefer_tray and self.app.tray_available
        if self.tray.isVisible() != use_tray:
            self.tray.setVisible(use_tray)
        if prefer_tray and not use_tray and not self.window.isVisible():
            self.activate_dock(True)
            self.window.showMinimized()
        self.pause_action.setText('恢复共享' if self.app.paused else '暂停共享')
        self.pause_action.setEnabled(bool(self.app.peer.current()) or self.app.paused)
        self.app.update_status = self.updates.state()
        state = self.app.state()
        drag = state['dragTransfer']
        self.cancel_drag_action.setVisible(drag['cancellable'])
        progress = drag['progress']
        if progress and progress['total']:
            percent = min(100, round(progress['done'] / progress['total'] * 100))
            self.tray.setToolTip(f'GGlink · 文件拖放 {percent}%')
        else:
            self.tray.setToolTip('GGlink')
        self.window.set_state(state)

    def command(self, item):
        action = item.get('action')
        if action == 'quit':
            self.quit()
            return
        if action == 'startup':
            enabled = item.get('enabled')
            if type(enabled) is not bool:
                raise ValueError('请选择是否在登录后启动 GGlink。')
            self.app.startup = startup.set_startup(enabled)
            self.next_startup_check = time.monotonic() + 3
        elif action == 'update-automatic':
            self.updates.set_automatic(item.get('enabled'))
        elif action == 'update-check':
            self.updates.check()
        elif action == 'update-install':
            self.updates.install()
        else:
            self.app.command(item)
        self.refresh()

    @staticmethod
    def activate_dock(visible):
        if sys.platform == 'darwin':
            from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory,
                                NSApplicationActivationPolicyRegular)
            NSApplication.sharedApplication().setActivationPolicy_(
                NSApplicationActivationPolicyRegular if visible else NSApplicationActivationPolicyAccessory)

    def show_window(self):
        self.activate_dock(True)
        if self.window.isMinimized():
            self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized)
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        self.refresh()

    def close_window(self):
        if self.quitting:
            return
        if self.app.close_behavior() == 'tray' and self.app.tray_available:
            self.tray.show()
            self.window.hide()
            self.activate_dock(False)
        else:
            self.activate_dock(True)
            self.window.showMinimized()

    def on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def quit(self):
        self.quitting = True
        self.updates.stopped.set()
        self.timer.stop()
        if self.drag_overlay:
            self.drag_overlay.close()
        self.tray.hide()
        self.qt.exit(0)


def run(app, server):
    qt = QApplication([sys.argv[0]])
    qt.setApplicationName('GGlink')
    qt.setApplicationDisplayName('GGlink')
    qt.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    qt.setStyle('Fusion')
    qt.setWindowIcon(application_icon())
    qt.setQuitOnLastWindowClosed(False)
    desktop = DesktopRuntime(app, server, qt)
    worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .25}, daemon=True)
    worker.start()
    try:
        desktop.show_window()
        desktop.timer.start()
        qt.exec()
    finally:
        desktop.updates.stopped.set()
        if desktop.drag_overlay:
            desktop.drag_overlay.close()
        desktop.tray.hide()
        server.shutdown()
