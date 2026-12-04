# Repository Guidelines

## 项目结构

GGlink 的 Python 入口是 `gglink/__main__.py`。macOS 和 Windows 的系统适配器分别在 `gglink/macos.py` 和 `gglink/windows.py`，原生窗口在 `gglink/desktop_window.py`。测试放在 `tests/`。本地双机验收记录放在 `docs/verification/`，与生成物和本地依赖一同通过 `.gitignore` 排除。

## 构建、测试与本地开发

在项目根目录使用 Python 3.10 或更新版本。`python -m pip install -r requirements.txt` 安装依赖，`python -m gglink` 启动原生桌面窗口。在目标平台安装 `requirements-build.txt` 后，运行 `python packaging/build_desktop.py --output dist/native` 生成应用。两端的系统权限见 `README.md`。

## 代码风格与命名

Python 用四空格缩进，模块、函数与变量使用 `snake_case`，类名使用 `PascalCase`。保持平台相关调用在各自的适配器中。文档、注释和项目自行编写的错误提示使用中文，保留代码标识符和原始错误文本。

## 测试与验收

在根目录运行 `python -m unittest discover -s tests -v`，测试文件用 `test_*.py` 命名。网络测试需要本地回环监听权限。修改设置窗口时启动原生应用验证。键鼠、锁屏和文件粘贴体验用 Mac 与 Windows 两台实机验证，记录各场景结果。

## 提交与拉取请求

提交标题用简短动词说明变更，例如「添加贡献指南」。拉取请求写明变更目的、验证命令和结果，有关联议题时附链接。界面变更附截图或录屏，注明未执行的验证及原因。

## Agent skills

### Issue tracker

在 `.scratch/` 下用本地 Markdown 管理规格与工单。创建或读取工单时参阅[事项跟踪](docs/agents/issue-tracker.md)。

### Triage labels

给工单分类或修改分诊状态时，按[分诊标签](docs/agents/triage-labels.md)填写字段。

### Domain docs

项目采用单一业务上下文。涉及领域术语、业务边界或架构决策时，参阅[领域文档](docs/agents/domain.md)。
