# GGlink

[English](README.md) · 简体中文

## 下载 GGlink

- **[下载 Mac 安装包（.dmg）](https://github.com/DZ-O/GGlink/releases/latest/download/GGlink-macOS-arm64.dmg)** · Apple 芯片，macOS 13 或更新版本
- **[下载 Windows 安装包（.exe）](https://github.com/DZ-O/GGlink/releases/latest/download/GGlink-Windows-x64-Setup.exe)** · x64，Windows 10 1809 或更新版本

[查看所有版本与安装说明](https://github.com/DZ-O/GGlink/releases)

GGlink 让同一局域网内的 Mac 与 Windows 像相邻的两块屏幕。鼠标越过配置好的屏幕接缝时，键盘也会切到另一台电脑。两边都能发起切换，操作一台电脑自己的键鼠即可收回本机控制权。

## 功能

- 选择两端参与共享的显示器，设置上下左右位置与偏移。
- 双向共享文字、链接、图片、文件和文件夹，文件在对端目标目录按粘贴后传输。
- 可开启本机剪贴板历史，点选旧记录即可恢复。历史默认关闭，可清空。
- 支持登录时启动、Windows 系统托盘和 macOS 菜单栏。收起设置窗口后共享继续。Mac 的登录自启功能需要 macOS 13 或更新版本及打包的 `GGlink.app`。
- 跨屏文件拖放已接入源码。两端均使用支持该功能的桌面版时，可以拖到对端打开的文件夹窗口后松手，传输时可查看进度或取消。真实双机拖放仍待验收。

## 从源码启动

在两台电脑上下载本仓库并进入项目根目录。需要带 `pip` 的 Python 3.10 或更新版本。

**macOS**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m gglink
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m gglink
```

## 配对与使用

1. 在两台电脑启动 GGlink。Mac 在「设备」页开启辅助功能和输入监控。系统询问时允许本地网络访问。Windows 防火墙询问时，允许专用网络访问。
2. 在「设备」中选择发现的电脑，也可输入另一端显示的局域网地址。核对两台电脑显示的配对码，然后在两边确认。
3. 在「屏幕排列」中选择显示器并拖动设置位置。鼠标从高亮的接缝跨过去即可操作对端。
4. 在 Finder 或文件资源管理器复制文件或文件夹，在另一台电脑的目标目录粘贴。可以一次选取多个项目，粘贴后开始传输，进度显示在窗口中。文件夹传输要求两端均使用 GGlink 0.3.0 或更新版本，会保留嵌套目录和空目录。文字、链接和图片使用系统复制粘贴快捷键。
5. 在「设置」开启剪贴板历史后，可从菜单栏、托盘或设置页恢复最近共享的文字、链接和图片。历史仅保存在本机，最多 20 条，数据总量上限为 64 MiB。关闭记录后仍可查找已有记录，使用「清空历史」可删除这些记录。

设备配对与加密连接使用 TCP `48361`，局域网发现使用 UDP `48362`。配对后保存对端的证书指纹，重启应用时会自动连接已配对设备。更换设备前，在两端点击「解除配对」。

Mac 首次接收跨屏拖放时，系统可能会要求授权 GGlink 读取 Finder 的目标目录。

## 软件更新

从 GGlink 0.3.2 起，安装版默认在启动后检查更新，并在运行期间每天检查一次。在「设置 → 软件更新」中可关闭「自动检查更新」或点「检查更新」立即查询。发现新版本后，点「下载并安装」确认更新。GGlink 会在安装前校验安装包的 SHA-256。更新需要能够访问 GitHub。

## 构建桌面应用

页首提供 GitHub 发布的安装包。如需本地构建，请在目标系统上进入项目根目录，使用上面创建的虚拟环境中的 Python 解释器运行以下命令。

```sh
python -m pip install -r requirements-build.txt
python packaging/build_desktop.py --output dist/native
```

- **macOS** 可直接打开 `dist/native/GGlink.app`，也可先移到「应用程序」。替换临时签名的应用后，如果系统显示缺少输入权限，请在系统设置中移除旧条目，再为当前应用授予辅助功能和输入监控权限。
- **Windows** 运行 `dist/native/GGlink/GGlink.exe`。移动时请保留完整的 `GGlink` 目录。

## 运行测试

安装 `requirements.txt` 中的运行依赖后，在项目根目录运行测试。网络测试需要允许本机回环监听。

```sh
python -m unittest discover -s tests -v
```

测试通过本机 TLS 连接检查配对、重连、剪贴板同步和文件传输。键鼠切换、锁屏和文件粘贴需要分别在两台电脑的桌面会话中验证。

## 许可证

[MIT](LICENSE)
