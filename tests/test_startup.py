import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from gglink import startup


class StartupTests(unittest.TestCase):
    def test_windows_registers_and_removes_only_its_own_run_value(self):
        registry = Mock(HKEY_CURRENT_USER=1, KEY_QUERY_VALUE=2, KEY_SET_VALUE=4, REG_SZ=1, REG_EXPAND_SZ=2)
        registry.CreateKeyEx.return_value = nullcontext('写入')
        registry.OpenKey.return_value = nullcontext('读取或删除')
        registry.QueryValueEx.side_effect = [('注册命令', registry.REG_SZ), FileNotFoundError(), FileNotFoundError()]
        executable = r'C:\Program Files\GGlink\GGlink.exe'
        with (patch.object(startup.platform, 'system', return_value='Windows'),
              patch.object(startup.sys, 'frozen', True, create=True),
              patch.object(startup.sys, 'executable', executable),
              patch.object(startup, 'Path', return_value=Mock(absolute=Mock(return_value=PureWindowsPath(executable)))),
              patch.dict(sys.modules, winreg=registry)):
            self.assertTrue(startup.set_startup(True)['enabled'])
            self.assertFalse(startup.set_startup(False)['enabled'])

        path = r'Software\Microsoft\Windows\CurrentVersion\Run'
        registry.CreateKeyEx.assert_called_once_with(registry.HKEY_CURRENT_USER, path, 0, registry.KEY_SET_VALUE)
        registry.SetValueEx.assert_called_once_with('写入', 'GGlink', 0, registry.REG_SZ, f'"{executable}"')
        registry.DeleteValue.assert_called_once_with('读取或删除', 'GGlink')

    def test_windows_respects_its_startup_apps_setting(self):
        registry = Mock(HKEY_CURRENT_USER=1, KEY_QUERY_VALUE=2, REG_SZ=1, REG_EXPAND_SZ=2, REG_BINARY=3)
        registry.OpenKey.side_effect = lambda _user, path, *_arguments: nullcontext(path)
        run = ('GGlink.exe', registry.REG_SZ)
        approval_key = r'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'
        examples = (
            ((2).to_bytes(12, 'little'), True, ''),
            ((6).to_bytes(12, 'little'), True, ''),
            ((3).to_bytes(4, 'little') + bytes.fromhex('03d351ae9e37dd01'), False, 'Windows 已关闭'),
            ((7).to_bytes(12, 'little'), False, 'Windows 已关闭'),
            (b'\x03', False, '确认是否开启'),
            ((0x103).to_bytes(12, 'little'), False, '确认是否开启'),
            (PermissionError(), False, '确认是否开启'),
        )
        with (patch.object(startup.platform, 'system', return_value='Windows'),
              patch.dict(sys.modules, winreg=registry)):
            for approval, enabled, hint in examples:
                with self.subTest(approval=approval):
                    if isinstance(approval, OSError):
                        registry.QueryValueEx.side_effect = [run, approval]
                    else:
                        registry.QueryValueEx.side_effect = [run, (approval, registry.REG_BINARY)]
                    state = startup.startup_status()
                    self.assertIs(state['enabled'], enabled)
                    self.assertTrue(state['available'])
                    self.assertIs(state.get('pendingApproval', False), not enabled)
                    self.assertIn(hint, state['detail'])
        registry.OpenKey.assert_has_calls([call(registry.HKEY_CURRENT_USER, approval_key, 0, registry.KEY_QUERY_VALUE)])
        registry.SetValueEx.assert_not_called()
        registry.DeleteValue.assert_not_called()

    def test_windows_source_registration_uses_absolute_paths(self):
        with tempfile.TemporaryDirectory(prefix='GGlink 启动 ') as directory:
            python = Path(directory) / 'Python 目录' / 'python.exe'
            python.parent.mkdir()
            python.with_name('pythonw.exe').touch()
            source = Path(directory) / '源码 目录' / 'gglink' / 'startup.py'
            with (patch.object(startup.sys, 'frozen', False, create=True),
                  patch.object(startup.sys, 'executable', str(python)),
                  patch.object(startup, '__file__', str(source))):
                command = startup._windows_command()
            self.assertEqual(command, f'"{python.with_name("pythonw.exe")}" "{source.resolve()}"')

    def test_macos_reads_approval_and_can_remove_pending_registration(self):
        service = Mock()
        service.status.side_effect = [3, 2, 2, 2, 0]
        service.registerAndReturnError_.return_value = False, None
        service.unregisterAndReturnError_.return_value = True, None
        framework = self.mac_framework(service)
        with (patch.object(startup.platform, 'system', return_value='Darwin'),
              patch.object(startup, '_mac_framework', return_value=framework)):
            pending = startup.set_startup(True)
            self.assertFalse(pending['enabled'])
            self.assertTrue(pending['available'])
            self.assertTrue(pending['pendingApproval'])
            self.assertIn('系统设置', pending['detail'])
            self.assertEqual(startup.startup_status(), pending)
            disabled = startup.set_startup(False)
            self.assertFalse(disabled['enabled'])
            self.assertNotIn('pendingApproval', disabled)
        service.registerAndReturnError_.assert_called_once_with(None)
        service.unregisterAndReturnError_.assert_called_once_with(None)

    def test_macos_reports_rejected_signature_without_enabling(self):
        service = Mock()
        service.status.return_value = 0
        service.registerAndReturnError_.return_value = False, Mock(code=Mock(return_value=3))
        framework = self.mac_framework(service)
        with (patch.object(startup.platform, 'system', return_value='Darwin'),
              patch.object(startup, '_mac_framework', return_value=framework)):
            with self.assertRaisesRegex(OSError, '签名'):
                startup.set_startup(True)
            self.assertFalse(startup.startup_status()['enabled'])

    def test_macos_uses_system_status_and_does_not_register_twice(self):
        service = Mock()
        service.status.side_effect = [0, 1, 1, 1]
        service.registerAndReturnError_.return_value = True, None
        framework = self.mac_framework(service)
        with (patch.object(startup.platform, 'system', return_value='Darwin'),
              patch.object(startup, '_mac_framework', return_value=framework)):
            self.assertTrue(startup.set_startup(True)['enabled'])
            self.assertTrue(startup.set_startup(True)['enabled'])
            self.assertTrue(startup.startup_status()['enabled'])
        service.registerAndReturnError_.assert_called_once_with(None)

    @staticmethod
    def mac_framework(service):
        objc = SimpleNamespace(autorelease_pool=nullcontext, error=RuntimeError)
        framework = SimpleNamespace(SMAppService=Mock(mainAppService=Mock(return_value=service)),
                                    SMAppServiceStatusNotRegistered=0, SMAppServiceStatusEnabled=1,
                                    SMAppServiceStatusRequiresApproval=2, SMAppServiceStatusNotFound=3,
                                    kSMErrorInvalidSignature=3)
        return objc, framework
