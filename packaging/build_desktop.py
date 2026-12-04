import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def save_icon(path):
    icon = Image.new('RGBA', (1024, 1024))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((56, 56, 968, 968), radius=210, fill='#202226')
    draw.rounded_rectangle((180, 428, 632, 764), radius=59, fill='#757091')
    draw.rounded_rectangle((399, 238, 896, 633), radius=73, fill='#202226')
    draw.rounded_rectangle((443, 282, 852, 589), radius=44, fill='#b4a7ff')
    if path.suffix == '.ico':
        icon.save(path, sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])
    else:
        icon.save(path)


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description='在当前平台生成 GGlink 桌面验收包。')
    parser.add_argument('--output', type=Path, default=root / 'dist', help='指定打包产物目录。')
    args = parser.parse_args()
    if sys.platform not in ('darwin', 'win32'):
        parser.error('请在目标 Mac 或 Windows 上构建。')
    destination = args.output.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='gglink-build-', dir=destination.parent) as directory:
        temporary = Path(directory)
        icon = temporary / ('GGlink.icns' if sys.platform == 'darwin' else 'GGlink.ico')
        save_icon(icon)
        env = {**os.environ, 'GGLINK_BUILD_ICON': str(icon),
               'PYINSTALLER_CONFIG_DIR': str(temporary / 'cache')}
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
                        '--workpath', str(temporary / 'work'), '--distpath', str(destination),
                        str(root / 'packaging' / 'GGlink.spec')], cwd=root, env=env, check=True)


if __name__ == '__main__':
    main()
