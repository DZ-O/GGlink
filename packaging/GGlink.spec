# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from pathlib import Path
from runpy import run_path


root = Path(SPECPATH).parent
mac = sys.platform == 'darwin'
icon = os.environ['GGLINK_BUILD_ICON']
version = run_path(str(root / 'gglink' / '__init__.py'))['__version__']
windows_version = None
if sys.platform == 'win32':
    from PyInstaller.utils.win32 import versioninfo

    parts = (*map(int, version.split('.')), 0)
    strings = [versioninfo.StringStruct(name, value) for name, value in (
        ('ProductName', 'GGlink'), ('FileDescription', 'GGlink'),
        ('ProductVersion', version), ('FileVersion', version),
    )]
    windows_version = versioninfo.VSVersionInfo(
        ffi=versioninfo.FixedFileInfo(filevers=parts, prodvers=parts),
        kids=[versioninfo.StringFileInfo([versioninfo.StringTable('080404b0', strings)]),
              versioninfo.VarFileInfo([versioninfo.VarStruct('Translation', [0x0804, 1200])])],
    )
analysis = Analysis(
    [str(root / 'packaging' / 'desktop.py')],
    pathex=[str(root)],
    excludes=['gglink.windows'] if mac else ['gglink.macos'],
)
bundled = PYZ(analysis.pure)
executable = EXE(
    bundled,
    analysis.scripts,
    exclude_binaries=True,
    name='GGlink',
    console=False,
    upx=False,
    icon=icon,
    version=windows_version,
)
portable = COLLECT(executable, analysis.binaries, analysis.datas, strip=False, upx=False, name='GGlink')

if mac:
    application = BUNDLE(
        portable,
        name='GGlink.app',
        icon=icon,
        bundle_identifier='io.gglink.desktop.native',
        version=version,
        info_plist={
            'CFBundleDisplayName': 'GGlink',
            'NSAppleEventsUsageDescription': 'GGlink 需要读取光标下 Finder 窗口打开的文件夹，以接收跨设备拖放的文件。',
            'NSLocalNetworkUsageDescription': 'GGlink 使用局域网连接你配对的电脑。',
        },
    )
