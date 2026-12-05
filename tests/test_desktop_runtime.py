import os
import time
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from gglink import desktop
from gglink.__main__ import App
from gglink.desktop_updates import update_install, update_release
from gglink.drag_overlay import DragEdge
from gglink.layout import Rect


class DesktopRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['GGlink'])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        directory = TemporaryDirectory(prefix='gglink-desktop-')
        self.addCleanup(directory.cleanup)
        bounds = Rect(0, 0, 1280, 800)
        native = SimpleNamespace(system='Windows', active=True, reason='', ready=True, selected='1',
                                 bounds={'1': bounds}, rect=lambda: bounds, close=lambda: None)
        self.app = App(native, directory.name, discover=False)
        self.addCleanup(self.app.close)
        tray = patch.object(QSystemTrayIcon, 'isSystemTrayAvailable', return_value=True)
        self.addCleanup(tray.stop)
        tray.start()
        startup = patch.object(desktop.startup, 'startup_status', return_value={'enabled': False, 'available': True})
        self.addCleanup(startup.stop)
        startup.start()
        self.runtime = desktop.DesktopRuntime(self.app, SimpleNamespace(), self.qt)
        self.runtime.activate_dock = lambda _visible: None
        self.addCleanup(self.dispose_runtime)
        self.runtime.show_window()

    def dispose_runtime(self):
        self.runtime.updates.stopped.set()
        self.runtime.tray.hide()
        self.runtime.window.hide()
        self.runtime.window.deleteLater()

    def test_close_behavior_minimizes_or_hides_and_can_reopen(self):
        window = self.runtime.window
        window.close()
        self.qt.processEvents()
        self.assertTrue(window.isMinimized())
        self.assertFalse(self.runtime.quitting)
        self.runtime.show_window()
        self.runtime.command({'action': 'desktop-close', 'behavior': 'tray'})
        window.close()
        self.qt.processEvents()
        self.assertFalse(window.isVisible())
        self.assertTrue(self.runtime.tray.isVisible())
        self.assertEqual(self.app.peer.load()['desktop']['close'], 'tray')
        self.runtime.server.request_show()
        self.qt.processEvents()
        self.assertTrue(window.isVisible())
        self.assertFalse(window.isMinimized())

    def test_automatic_check_waits_for_install_confirmation(self):
        updates = self.runtime.updates
        updates.available = True
        updates.next_check = 0
        window = self.runtime.window
        window._show_page(2)
        release = SimpleNamespace(version='0.3.3')

        def download(_release, directory):
            staged = directory / 'download-test'
            staged.mkdir()
            package = staged / 'GGlink-macOS-arm64.dmg'
            package.touch()
            return package

        def wait_for_update():
            deadline = time.monotonic() + 3
            while updates.busy and time.monotonic() < deadline:
                QTest.qWait(5)
            self.assertFalse(updates.busy)

        with (patch.object(update_release, 'check_update', return_value=release) as check,
              patch.object(update_release, 'download_update', side_effect=download) as transfer,
              patch.object(update_install, 'install_update', return_value=False) as install):
            self.runtime.refresh()
            wait_for_update()
            check.assert_called_once()
            transfer.assert_not_called()
            install.assert_not_called()
            self.assertIn(release.version, window._update_detail.text())
            self.assertFalse(window._update_install.isHidden())

            window._update_install.click()
            wait_for_update()
            install.assert_called_once_with(updates.directory / 'download-test/GGlink-macOS-arm64.dmg', release.version,
                                            data_directory=self.app.peer.directory)
            self.assertIn('已打开更新磁盘映像', window._update_detail.text())
            self.assertFalse(self.runtime.quitting)

        window._update_automatic.click()
        self.assertFalse(self.app.peer.load()['automaticUpdates'])

    def test_drag_edge_passes_local_mixed_paths_and_refuses_links(self):
        begin = Mock(return_value=True)
        edge = DragEdge(begin)
        self.addCleanup(edge.close)
        mime = QMimeData()
        event = SimpleNamespace(mimeData=lambda: mime, possibleActions=lambda: Qt.DropAction.CopyAction,
                                accept=Mock(), ignore=Mock(), setDropAction=Mock())
        paths = ('/验收/报告.txt', '/验收/照片')
        mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
        edge.dragEnterEvent(event)
        begin.assert_called_once_with(paths)
        event.accept.assert_called_once_with()
        mime.setUrls([QUrl('https://example.invalid/文档')])
        edge.dragEnterEvent(event)
        begin.assert_called_once()
        event.ignore.assert_called_once_with()

    def test_history_menu_restores_local_clipboard_and_clears_entries(self):
        native = self.app.native
        native.clip_write = Mock()
        native.clip_sequence = lambda: native.clip_write.call_count
        window = self.runtime.window
        self.assertFalse(window._history_switch.isChecked())
        window._history_switch.click()
        self.assertTrue(self.app.history.state()['enabled'])
        content = b'https://a/?&y=2'
        self.assertTrue(self.app.history.record('text', content))

        tray_history = self.runtime.history_menu
        settings_history = window._history_button.menu()
        self.assertIsNot(tray_history, settings_history)
        full_preview = '链接 · https://a/?&&y=2'
        for menu_name, menu in (('托盘', tray_history), ('设置', settings_history)):
            # 固定像素字号分别覆盖完整和省略预览，避开平台默认字体差异。
            for pixel_size, elided in ((10, False), (48, True)):
                with self.subTest(menu=menu_name, pixel_size=pixel_size):
                    menu.setStyleSheet(f'QMenu {{ font-size: {pixel_size}px; }}')
                    menu.aboutToShow.emit()
                    record = next(action for action in menu.actions() if action.text().startswith('链接 ·'))
                    preview, _ = record.text().rsplit('    ', 1)
                    if elided:
                        self.assertTrue(preview.endswith('…'), preview)
                    else:
                        self.assertEqual(preview, full_preview)
                    record.trigger()
        restores = [call('text', content)] * 4
        self.assertEqual(native.clip_write.call_args_list, restores)

        next(action for action in tray_history.actions() if action.text() == '清空历史').trigger()
        self.assertEqual(self.app.history_entries(), [])
        self.assertEqual(native.clip_write.call_args_list, restores)
        settings_history.aboutToShow.emit()
        empty = next(action for action in settings_history.actions() if action.text() == '暂无剪贴板记录')
        self.assertFalse(empty.isEnabled())
