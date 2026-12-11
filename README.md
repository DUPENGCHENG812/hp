# ThermoLab · HP-ATP v0.1

THERMAL ENGINEERING PLATFORM

热泵自动化实验与控制平台  
ヒートポンプ自動試験・制御プラットフォーム  
Heat Pump Automated Test Platform

桌面应用启动后直接进入主页。统一测定项目独立于回路图，未获得有效数据时显示「—」。Simulation 可验证模拟控制和实验记录。Hardware 支持实机监测与记录。Test 用于注入测试值和确认公式、控制及保护行为。

可在回路图档管理创建可视化回路并引用测定项目。设备及频道绑定从设置页面管理，原回路图保存在 `runtime/circuits.json`。正式实验的长期数据可在「実験」→「長期データ」查看及导出。旧 CSV 同时保留。安装、数据迁移及容量规划见 [操作手册](docs/operation-manual.md) 和 [长期存储](docs/storage.md)。

设置页按应用、实验室及诊断分组。主页和设置均可打开设备连接设置。应用启动时检查 REFPROP 状态、系统 COM 口和已配置的仪表 TCP 端口，结果可从底栏「启动检查」查看。设置中的数据目录和日志选项在下次启动时生效。

## Windows 安装

从 [GitHub Releases](https://github.com/DUPENGCHENG812/hp/releases) 下载发布附件。

| 安装方式 | 适用环境 | 步骤 |
| --- | --- | --- |
| `ThermoLab_Setup_vX.Y.Z_x64.exe` | Windows x64，离线使用，程序自带 Python 运行环境 | 运行 EXE 安装，从开始菜单启动 |
| `ThermoLab_Offline_vX.Y.Z.zip` | 已安装 64 位 Python 3.12 和 Python Launcher，需要源码或 BAT 启动 | 完整解压，运行 `scripts\setup-offline.bat`，再运行 `scripts\run.bat` |
| GitHub 源码 | 可联网的开发电脑 | 运行 `scripts\setup.bat`，再运行 `scripts\run.bat` |

离线 ZIP 的 `wheels` 目录含 Windows x64 Python 3.12 所需的运行、测试和构建依赖。GitHub 自动生成的 `Source code (zip)` 是源码快照。自行制作离线包时，在能访问 PyPI 或公司镜像的 Windows x64 电脑上运行 `scripts\prepare-offline.bat`，然后把 `dist\ThermoLab_Offline_vX.Y.Z.zip` 复制到目标电脑。

```powershell
.\scripts\prepare-offline.bat
Get-FileHash .\dist\ThermoLab_Offline_vX.Y.Z.zip -Algorithm SHA256
```

发布附件的哈希见同一 Release 中的 `SHA256SUMS.txt`。安装包带有 Python 软件依赖，现场仪表驱动和授权 REFPROP 仍需单独安装。

### 升级

关闭软件并备份 `runtime` 及单独指定的实验数据目录后再升级。EXE 版运行新版安装器，继续使用 `%LOCALAPPDATA%\ThermLab\runtime`。源码／离线 ZIP 版可解压到新目录，复制原 `runtime` 后重新运行对应安装脚本。保留实验数据的自定义绝对路径，并在首次启动后核对配置与历史记录。现有日常启动命令仍是 `scripts\run.bat`。

### 发布新版本

更新 `pyproject.toml` 中的版本并合并代码后，在该提交创建和推送同版本的 `vX.Y.Z` 标签。`Windows packages` 工作流使用 Python 3.12 x64、PyInstaller 和 Inno Setup 构建。它在 Windows runner 封锁网络的情况下验证两个包可以安装、启动及保留升级前的配置和实验数据。验证通过后，工作流创建对应的 GitHub Release 并上传两种安装包及校验文件。手动运行工作流可先验证普通分支，并从该次运行下载制品。

## Linux

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python main.py
.venv/bin/python -m pytest
```

运行 `python main.py --check` 可执行无界面的启动检查，预期输出为 `HP-ATP v0.1 | SIMULATION | DISCONNECTED`。默认设置位于 [default.json](src/hp_atp/defaults/default.json)。可将其复制到 `runtime/settings.json` 后编辑，或通过 `--config` 指定其他文件。删除用户副本后使用内置默认值。设置文件无效时可用 `python main.py --reset-config` 恢复默认值，原文件会备份为 `settings.json.invalid-<时间>`。日志位于 `runtime/logs/hp-atp.log`。

[需求](docs/requirements.md) · [架构](docs/architecture.md) · [开发任务清单](docs/development_roadmap.md) · [Phase 3 GUI](docs/phase3-gui.md) · [长时存储](docs/storage.md)

## 模拟参数

[simulation.json](src/hp_atp/defaults/simulation.json) 定义模拟范围、反馈变化率、发送间隔、应答延迟和超时。高压、低压或排气温度缺失，以及必需数据超过 `stale_after_s` 未更新时，模拟运行会停机并锁定故障。可复制到 `runtime/simulation.json` 后编辑，或用 `--simulation-config` 指定配置。模拟范围和报警阈值只用于软件测试。桌面界面统一使用浅色主题，默认语言为日语。可在「设置」中选择简体中文、日语或英语，保存后下次启动生效。

## 设备连接设置

点击主页面状态卡上的「连接」打开设备配置。每块 DAIKIN P 板可单独保存名称、COM 口、波特率、数据位、校验位、停止位、流控、超时和内部协议版本。串口检查使用操作系统的设备列表。

LR8450 可保存 LAN 或 USB 连接参数。出厂端口组 880X 对应 Logger Utility 的 8800 和通信命令的 8802，现场设置优先。WT1806R 可保存 Modbus/TCP、VXI-11、USB 或 GP-IB 参数。其 Modbus 只读测试使用功能码 04 读取数据更新计数。TCP 测试结束后关闭连接。[HIOKI 技术支持](https://hiokisupport.zendesk.com/hc/ja/articles/9370555557391) · [YOKOGAWA 通信手册](https://cdn.tmi.yokogawa.com/1/10199/files/IMWT1801R-17EN.pdf)

Micro Motion 1700 使用现场提供的 1–5 V 采集范围。填写 LR8450 输入通道、两端流量和单位后，可输入测试电压检查换算。设置保存在 `runtime/connections.json`。诊断结果留在连接窗口，实时运行会话继续使用模拟数据。

## 回路测点、指标和 P-h 图

在回路编辑器中放置冷媒侧压力、温度、串联流量计，以及空气侧温度、湿度、风量和风速传感器。双击测点可填写设备及输入通道，也可从「设备连接设置」反向选择图中的测点。两处更新同一份 `runtime/circuits.json`。主页和实时监控共用当前回路的测定值列表。计算值的显示选项在「回路演算与监控」中按回路保存。比较时间步在「回路演算与监控」中设置。界面使用比较时刻或之前近期的最后一笔读数，缺历史或分母为零时显示「—」。

可为每张回路图定义公式和 P-h 状态点。公式按 SI 值计算，支持四则运算、幂和括号。例如用配置页列出的质量流量变量与 `(h_A - h_B)` 相乘得到 W，`h_A` 和 `h_B` 分别是已定义状态点的比焓，单位为 J/kg。状态点分别选择压力和温度测点，由 REFPROP 计算，主页面的「P-h 图」标签和莫里尔图页共用这些定义。缺少有效读数或 REFPROP 时留空。

## 独立 Logger 调试

在「设备连接设置」的 LR8450 标签打开「Logger 调试」，或运行 `scripts/logger-debug.bat` 单独启动。调试窗口使用 HIOKI LAN 命令接口，按设备配置使用 LF 或 CR+LF。支持 TCP 诊断、手动指令、原始响应、耗时、超时记录和单次或连续读取。通信日志轮转保存在 `runtime/logger-communications.log`。[HIOKI 通信设置](https://manual.hioki.com/en/LR8450/manual/supplement/controlling_communication_commands.html)

填写设备 IP、命令端口及终止符后，点击「识别 LR8450」发送 `*IDN?`，确认设备型号、序列号和固件版本。默认的 `:MEMORY:TARCH? UNIT1` 列出第一个模块启用的频道，可修改模块参数或手动填写频道，例如 `CH1_1`。默认读取模板 `:MEMORY:VREAL? {channel}` 读取最新测量值。请先在设备上启用监视或测量，并填写该频道的实际单位，例如热电偶的 `degC`。Logger 返回无数据标记时，应用不会将它当作测量值。[HIOKI 通信命令手册下载页](https://www.hioki.com/jp-ja/support/download/software/versionup/detail/id_n11170?check_logged_in=1)

在设备设置中保存 Logger LAN 端点，并在回路测点填写 LOGGER、频道、原始输入单位、倍率和偏移。主程序会轮询这些绑定的频道；如打开 Logger 调试窗口，后台轮询暂让位给调试会话。手册的无数据标记、读数超时、单位不匹配或设备未连接时，测定值显示「—」，单行「詳細」显示原始值、设备、频道、换算、通信状态和时间。只有 LR8450 LAN 已接入连续实测采集。P 板和功率计目前仍只有现有连接诊断，其他采集协议需要设备资料。

## リアルタイムモニタ

「表示項目」在当前回路内勾选实测传感器、内置指标（SC、SH、Te、Tc 等）、自定义计算及状态点焓。点击某一行的「詳細」可编辑或派生计算式，也可配置上下限。计算式编辑器可插入测点、已有公式、内置指标和焓值的变量；循环引用会被拒绝。公式输入和阈值使用演算单位，例如压力 Pa、温度 K。上下限留空即取消对应条件，超过上限或低于下限才触发。

阈值动作可选报警或停止。测试模式中停止走模拟接口；现有模拟运行会话中触发紧急停机。真实设备的远程停止接口尚未接入，实测模式会显示超限报警及停机不可用状态。

「記録項目を選択」可在记录开始前选择实测和演算值，选定列在该次记录中固定。导出的 `monitor_data.csv` 用同一采样时间记录选定项目，同时包含稳定的项目 ID、名称、数值、单位、来源和原数据时间。记录结束后可用「Excel に出力」导出横表，第一列为 UTC 时间，后续各列为记录项目，同一采样时刻的数据合在同一行。缺失值留空并标记无效。测试输入和基于测试输入计算的结果不会混入实验记录。原有模拟实验记录可使用「従来のシミュレーション記録」。

## テストモード

先选定含传感器的回路，并结束运行及记录，再点击窗口顶部的「テストモード」。表格列出每个测点的实测值和当前应用的测试输入。按表格单位输入多个数值后点「入力を反映」。空白恢复实测，`ERR` 模拟传感器异常，也可用复选框模拟通信异常。计算和保护判定读取同一个有效输入帧，实测缓存另行保留。

高压、低压及排气温度阈值来自当前软件保护配置。请在回路编辑器的「显示通道」为三个保护测点分别选择对应角色。结果表显示触发条件、判定、时间、预期停止指令和模拟执行结果；触发及解除记录追加到运行目录的 `protection-test.jsonl`。测试期间只允许 Logger 只读采集，保护停机由模拟接口处理，输入和结果不会写入正常实验记录。退出会清除测试输入并恢复实测来源，控制会话保持断开。应用不向真实 P 板下发保护指令，P 板自身保护由其固件负责。

## 趋势、记录与 REFPROP

「实验计划管理」显示本机当前日期，并依照计划日期区分当前、后续及已结束的计划。计划可新建、修改并导出为 Excel（.xlsx）。计划保存在 `runtime/experiment-plans.sqlite3`。「实验记录」标签提供采集记录和历史实验浏览。

「测定值」列出当前回路的全部传感器，以及在回路演算中勾选的计算值。内置指标从测点的「显示通道」取得输入角色，例如高压、低压、排气温度和流量。每种角色仅绑定一个测点；重复绑定时对应计算输入不可用。P-h 状态点可单独显示焓，空气侧能力可在公式页引用实际空气侧测点创建并勾选显示。依赖 REFPROP 的结果需要获授权的物性库。

趋势支持按单位分图、实时滚动、暂停、十字光标、预设及自定义时长、历史 CSV 浏览和 PNG 导出。最近一小时缓存在内存中，实验目录保留完整样本。切换实验时立即清除旧曲线，当前数据加载后可导出。实验页支持记录开始、暂停、恢复和停止。结束记录后可浏览历史实验，也可在后台导出 CSV 和 `metadata.json`。新实验的元数据包含模拟参数以及物性冷媒、REFPROP 版本和 Approach 测点。日志支持过滤并导出最多最近 1000 条符合筛选的记录。

在设置页填写 REFPROP 安装位置（或设置 RPPREFIX），按需指定 DLL，然后测试连接或保存配置。记录及暂停期间使用实验开始时的计算配置。获授权的安装完成后，热力学页显示状态点和 P-h 图，并可保存、载入循环用于对比。无法初始化时应用继续模拟运行，依赖物性的字段显示 N/A。详见 [热力学计算](docs/thermodynamics.md)。

Phase 5 尚待完善通用设置、完整语言交互、故障与 LabVIEW NDJSON 对接文档。

旧 `v0.1.0` Release 仍提供原文件名的安装器与开发离线 ZIP。Windows 安装、离线更新与源码迁移请参阅 [部署说明](docs/deployment.md)。
