# ThermoLab / HP-ATP 项目协作规则

ThermoLab（HP-ATP）是热泵自动化试验与控制的桌面应用，使用 Python 3.12、PySide6 和 `src` 布局。当前版本以 `pyproject.toml` 为准。项目以模拟运行和只读监测为主；真实控制写入尚未实现且默认禁用。

## 目录结构

- `src/hp_atp/`：应用源码。`core/` 负责会话、模式、保护与记录；`gui/` 只做装配和展示；`storage/` 管理数据与归档；`communication/` 处理设备通信；`bench/` 提供设备单体测试的模拟服务；`thermodynamics/` 封装 ctREFPROP 后端。
- `tests/`：pytest 测试。`scripts/`：环境、启动、构建与验收脚本。`docs/`：需求、架构、路线图、部署及 AI 协作说明。
- `runtime/`：本机运行数据，已被 Git 忽略，不提交。
- `.github/workflows/`：轻量检查与 Windows 打包工作流。

## 开发与验证命令

Windows（Python 3.12，含 Python Launcher）：

```bat
scripts\setup.bat
scripts\run.bat
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m ruff check src tests scripts
.venv\Scripts\python.exe main.py --check
```

Linux（README 已记录的命令）：

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python main.py
.venv/bin/python -m pytest
```

- 无桌面会话时设置 `QT_QPA_PLATFORM=offscreen`。
- 完整回归和 Windows 打包在 Windows Actions 或具备条件的 Windows 机器执行；`.github/workflows/checks.yml` 只运行部署相关的轻量检查。
- 安装、离线包、签名和发布步骤见 `docs/deployment.md`，普通开发任务不执行、也不修改发布流程。
- README 只记录 Windows 与 Linux 的用法；其他系统按等价的 Python 3.12 方式操作，但项目尚无验证记录。

## 开始任务前

- 阅读本文件、`docs/AI_WORKFLOW.md` 以及任务直接相关的文档，例如 `docs/requirements.md`、`docs/architecture.md`、`docs/development_roadmap.md`、`docs/developer-guide.md`。
- 从 Issue、PR 或用户描述中确认目标、范围和可验证的验收条件。验收条件缺失时先询问或写入 handoff，不要自行扩大范围。
- 确认当前目录是目标仓库根目录（含 `pyproject.toml` 和 `.git`），不要把改动写到同机的其他仓库副本。
- 检查 Git 状态和当前分支，确认工作区既有改动的归属，不覆盖他人未提交的修改。
- 检查当前环境是否具备 Python、依赖、REFPROP、设备或网络。不得假定这些能力一定存在；无法实机验证时说明限制，改用模拟或离线方式。

## 完成任务后

- 总结改动内容、涉及文件、行为变化，以及执行过的验证命令和结果。
- 运行适用的测试或静态检查；无法运行时说明具体原因和替代验证。
- 列出未完成项、未验证项和风险。未获用户明确要求时，不推送、不创建或修改 Issue/PR、不打 Tag、不发布；是否在本地提交按用户当次指示执行。
- 需要跨工具或跨环境接手时，按 `docs/AI_HANDOFF_TEMPLATE.md` 生成 handoff，并按 `docs/AI_WORKFLOW.md` 交接。

## 工程与数据约定

- 按 `docs/development_roadmap.md` 的阶段推进；每阶段先运行现有测试，再验证新增行为并更新完成状态。
- 内部使用质量基准 SI，压力为绝对压力，时间戳使用带时区的 UTC。数据来源、有效性和无效原因分别记录。
- GUI 通过服务与统一数据模型访问状态和数据；主线程只处理交互与渲染。后台服务应能正常关闭，缓存、日志和队列必须有上限。
- 配置或数据结构变更必须配套版本或迁移，保留既有数据目录、归档格式和历史记录；迁移前验证备份与恢复。
- 启动和故障复位不得自动运行。优先使用 MockClient、模拟 Logger 和小型数据夹具验证，避免依赖现场设备。

## 安全与数据边界

- 不提交 `runtime/`、实验数据、日志、内部协议、密钥、证书或安装产物。
- Hardware 模式仅用于监测和记录。禁止向真实 P 板或执行器发送未确认协议的指令，禁止猜测协议，禁止把模拟限值用于真实设备。
- 真实设备、串口、现场网络、企业 OneDrive 和 REFPROP 授权安装只在具备条件和授权时验证，不能在云环境或普通开发机上假定可用。
- 物性计算通过 ctREFPROP 后端；不得引入 CoolProp，不得分发 REFPROP 专有文件。
- 保护阈值以运行时会话的安全配置为准，不在 GUI 中重复硬编码。
- 版本号、Tag、Release 和签名必须由项目负责人确认。

## AI 协作分工

- ChatGPT：需求分析、任务拆分、验收条件、开发结果审核和下一步安排。
- DSH：优先承担普通功能、局部修改、常规 Bug 和文档任务。
- Codex：优先承担复杂 Bug、跨模块修改、架构调整，以及 DSH 多次尝试仍未解决的任务。
- 切换工具或环境前必须留下 handoff。Issue 和 PR 不会自动启动本地桌面应用，需要用户在对应应用中发起任务。

详细流程见 `docs/AI_WORKFLOW.md`；项目级技能位于 `.agents/skills/`。
