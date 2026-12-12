# Phase 3J 审计记录 — 设备单体调试与通信验证

状态基准：`main` = `78e0f39`（Phase 3J 源码提交）。本阶段只做软件开发、模拟验证与既有只读诊断整合；**不操作真实实验设备**。

## 验收状态定义

- **源码已实现**：功能存在于 main。
- **模拟测试通过**：自动化测试覆盖模拟适配器与 GUI 入口。
- **自动化测试通过**：`tests/test_bench.py` 等通过。
- **Windows 构建通过**：GitHub Actions Windows packages success。
- **真实设备已验证 / 未验证**：真实设备联调状态。
- **等待协议或现场条件**：缺少企业协议/硬件/安全条件。

## 功能状态矩阵

| 功能 | 源码 | 模拟测试 | 自动化测试 | Windows | 真实设备 |
|---|---|---|---|---|---|
| 機器単体テスト入口（接続設定内） | 完成 | 通过 | 通过 | 通过（CI） | 未验证 |
| 设备列表/能力/状态显示 | 完成 | 通过 | 通过 | 通过（CI） | 未验证 |
| SA 风扇单体测试 | 完成（模拟） | 通过 | 通过 | 通过（CI） | 未验证（协议未确认） |
| EA 风扇单体测试 | 完成（模拟） | 通过 | 通过 | 通过（CI） | 未验证（协议未确认） |
| 目标/发送/ACK/反馈独立显示 | 完成 | 通过 | 通过 | 通过（CI） | 未验证 |
| 无反馈禁止冒充实际值 | 完成 | 通过 | 通过 | 通过（CI） | — |
| 风量演算（复用标定公式/范围） | 完成 | 通过 | 通过 | 通过（CI） | 未验证 |
| 模拟启动/停止/阶跃/延迟 | 完成 | 通过 | 通过 | 通过（CI） | — |
| 断线/超时/冻结/偏差/故障恢复 | 完成 | 通过 | 通过 | 通过（CI） | — |
| 趋势（目标/反馈/风量/事件） | 完成 | 通过 | 通过（截图） | 通过（CI） | — |
| P板协议框架（编码/校验/解析/模拟） | 完成（模拟） | 通过 | 通过 | 通过（CI） | 未验证（协议未确认） |
| 串口列表/参数显示 | 完成（复用 profiles） | — | 通过 | 通过（CI） | 未验证 |
| 真实 P板指令发送 | **禁止** | — | 通过（无入口） | — | 等待协议 |
| Logger 既有诊断整合 | 完成（入口复用） | — | 通过 | 通过（CI） | 未验证 |
| WT1806R 只读 Modbus 诊断 | 现有 FC04 只读 | — | 通过（静态页） | 通过（CI） | 未验证 |
| Micro Motion（Logger 模拟通道） | 完成（复用通道配置） | — | 通过 | 通过（CI） | 未验证 |
| 单体测试记录（CSV/JSON/日志） | 完成 | 通过 | 通过 | 通过（CI） | — |
| 记录导出 | 完成（CSV/日志） | 通过 | 通过（GUI） | 通过（CI） | — |
| 整机控制互斥 | 完成（打开拦截 + 启动守卫） | — | 通过 | 通过（CI） | — |
| 关闭释放/线程退出 | 完成 | — | 通过 | 通过（CI） | — |
| 真实控制写入（压缩机/EEV/阀/继电器） | **未实现且禁止** | — | — | — | 等待授权 |

## 真实只读能力（复用现有实现）

- **HIOKI LR8450**：通过既有 `gui/logger_debug.py` 与 `communication/logger_acquisition.py` 的调试/采集入口；单体测试页只提供入口与状态，不重复建立第二套连接。
- **YOKOGAWA WT1806R**：现有 `communication/link_checks.py` 的 Modbus FC04 更新计数器只读诊断；未实现未知的功率连续读取。
- **Micro Motion 1700**：1–5 V 模拟量经 Logger 通道读取；单体测试页显示通道、电压范围、单位与标定配置，不实现独立串口。

## 安全边界

- `BenchService` 只包含 `FanSimulator` 与 `SimulatedPBoard`；没有任何 `serial.Serial`/`socket` 写真实设备的代码路径。
- P板使用独立 `bench-sim-pboard` 命名空间；未确认协议前不发送推测指令。
- 真实控制写入能力声明为 `write=False`；GUI 无真实写入按钮。
- 单体测试与整机运行/记录互斥：`MainWindow.open_device_bench()` 拦截；`start_automatic()`、`start_home_recording()` 在单体测试窗口打开时直接返回。
- 保护、非常停止与 Hardware 只读约束未修改。

## 自动化测试

- `tests/test_bench.py`：SA/EA 独立性、无反馈不冒充、阶跃延迟、冻结、超时/断线/恢复、故障注入、服务阻塞原因、P板帧/校验/超时、记录隔离与 CSV、GUI 入口/按钮、静态 Logger/流量页、MainWindow 互斥守卫。
- 命令：`.venv\Scripts\python.exe -m pytest -q tests/test_bench.py`
- 阶段末：`.venv\Scripts\python.exe -m pytest -q`

## GUI 截图

目录：`docs/screenshots/phase3j/`

1. `phase3j-bench-main-1920x1080-dpi100.png`
2. `phase3j-sa-fan-running-1920x1080-dpi100.png`
3. `phase3j-ea-fan-running-1920x1080-dpi100.png`
4. `phase3j-target-feedback-trend-1920x1080-dpi100.png`
5. `phase3j-pboard-diagnostics-1920x1080-dpi100.png`
6. `phase3j-logger-debug-1920x1080-dpi100.png`（既有 Logger 调试窗口）
7. `phase3j-simulated-fault-1920x1080-dpi100.png`
8. `phase3j-mutex-disabled-1920x1080-dpi100.png`
9. `phase3j-record-and-export-1920x1080-dpi100.png`
10. `phase3j-logger-integration-1920x1080-dpi100.png`

小屏：`docs/validation/phase3j-dpi.json`（1366×768 与 911×512 逻辑窗口，按钮边界/文字截断/面板高度，失败项为空）。

## 未接入的真实协议

- P板完整指令集、STX/ETX/Checksum 定义、WF/T1 语义、发送间隔 5 秒约束。
- SA/EA 风扇真实转速写入与反馈寄存器/报文。
- WT1806R 功率/电能量连续读取映射。
- Micro Motion 标定参数与单位由用户提供。

## 真实控制仍禁止

真实压缩机、电子膨胀阀、四通阀、电源继电器、真实风扇写入；任何绕过现有保护/联锁的入口均未实现。

## 已知问题与剩余风险

- 模拟器仅验证交互与状态机，不代表真实设备时序/电气特性。
- P板串口参数来自现有 `ConnectionProfiles`，真实端口占用诊断仅做列表级检查。
- GUI 为目标 1920×1080 设计；911×512 下按钮可操作，但趋势/日志面板较小。
- 记录导出为手动复制，未实现后台大文件流式导出。
- 真实设备协议、硬件反馈与安全条件未验证前，不得将本页用于实机控制。

## 待现场确认

见 `docs/phase3j-device-checklist.md`。

## Windows 构建

- 运行：[48941275090](https://github.com/DUPENGCHENG812/hp/actions/runs/48941275090)，结论 **success**，源码提交 `78e0f39`。
- 工作流覆盖：PyInstaller 构建、EXE 安装器、离线开发 ZIP、干净离线安装/启动、从 Phase 2 安装器升级、标准用户安装、签名更新与截图。`publish` 跳过，未创建 Release/Tag。
- 产物：`ThermoLab-Windows-x64`（约 218.6 MB）、`ThermoLab-deployment-screenshots`。
- 说明：Windows 构建验证的是安装/启动/升级与既有只读功能；**不代表真实风扇/P板通信已验证**。

## 测试结果

- 全量回归：`.venv\Scripts\python.exe -m pytest -q` → **236 passed, 1 skipped**（REFPROP 授权）。
- Phase 3J 针对性：`tests/test_bench.py` → 12 passed。
- 截图：`docs/screenshots/phase3j/` 共 20 张（1920×1080 与 1366×768 各 10 张）。
- 小屏检查：`docs/validation/phase3j-dpi.json`（1366×768、911×512，失败项为空）。

## 明确未实现或受限项

- P板真实串口协议、真实帧收发与真实写入：未实现（等待协议与授权）；当前只有独立模拟协议。
- SA/EA 真实转速写入与反馈：未实现；模拟器可验证完整交互，但真实时序/电气特性未验证。
- Logger/WT1806R/Micro Motion：仅复用现有调试/只读诊断入口，未在单体测试页新建第二套真实连接；WT 未知功率读取未实现。
- 串口占用诊断仅为端口列表级，未做独占打开探测。
- 连续读取为后台 20 Hz 模拟流，没有单独的“连续读取开始/停止”协议状态；取消过时请求、重复发送防护仅在服务层做基本队列/阻塞判断。
- 记录备注固定为“device bench”，GUI 未提供备注输入框。
- GUI 目标尺寸 1920×1080；911×512 下按钮可用但趋势/日志区域较小。
- 真实设备控制全部保持禁用；模拟保护验证不能视为实机保护验收。

## 第二轮验收补充

- **已修复**：目标未启动不加速；超时/断线/故障复位后不自动运行；旧 ACK 不复用；冻结反馈不算有效风量；最后成功通信时间与刷新时间分离；阻塞分类/停止优先/旧请求丢弃/重复启动拒绝/目标合并；单次读取不推进物理时间；连续读取周期与计数；按设备记录历史与导出；同秒 Session 不冲突；备注/参数/事件写入 session；窗口关闭与 reject 释放线程和文件。
- **已实现模拟**：SA/EA 状态机与故障；P板独立模拟协议；Micro Motion 经用户标定的模拟电压/流量；WT1806R 页面模拟测量值；Logger 状态入口。
- **已通过自动化**：`tests/test_bench.py` 覆盖上述行为；全量回归结果见文末。
- **受限/等待协议**：真实 SA/EA 写入与反馈、P板真实帧、WT1806R 功率连续读取、真实 Logger 数据；真实控制仍禁用。
- **本轮未重复 Windows 打包**（按指示待最终审查后统一构建）；上一轮 Windows 构建对应 `78e0f39`。
- **截图**：`docs/screenshots/phase3j/`（1920×1080 与 1366×768）。

## 第二轮最终测试与构建状态

- 全量回归：`.venv\Scripts\python.exe -m pytest -q` → **259 passed, 1 skipped**（REFPROP 授权）。
- Phase 3J 针对性：`tests/test_bench.py` → **35 passed**。
- 本轮未重复 Windows 打包（按指示等待最终审查后统一构建）。现有 Windows 成功记录仍为 run 48941275090 / 源码 `78e0f39`，未覆盖本轮修复。
- 截图：`docs/screenshots/phase3j/`（本轮新增通信故障锁存、恢复后等待启动、历史记录选择、Micro Motion 模拟页；1920×1080 与 1366×768）。
- 本轮提交 SHA 与最终 main 以 GitHub 为准；现场待办见 `docs/phase3j-device-checklist.md`。

## 第二轮截图清单（新增）

- `phase3j-comm-fault-latched-*`：超时锁存、无反馈。
- `phase3j-recovered-waiting-restart-*`：复位后连接恢复但仍等待显式启动。
- `phase3j-history-export-*`：按设备的历史 Session 选择与导出入口。
- `phase3j-flow-analog-*`：Micro Motion 经用户标定的模拟电压/流量。
- 其余：主界面、SA/EA 运行、冻结、趋势、P板、Logger、互斥禁用、Logger 调试；共 28 张（1920×1080 与 1366×768）。
- 小屏报告：`docs/validation/phase3j-dpi.json`（1366×768、911×512，失败项为空）。

## 第三轮：跨设备仲裁、记录隔离与 GUI 反馈

### 设备级版本与停止优先

- 全局阻塞版本（`_block_epoch`）与每设备版本（`_device_epoch`）分离；SA 的 stop 只推进 SA 版本，EA 的 connect/target/start 不会被误判为 stale。
- 命令携带提交时的设备版本与阻塞版本；停止/断开/故障只推进对应设备版本，解除阻塞推进全局版本。
- 批次调度先执行停止/断开/记录停止/故障复位等安全命令；同批次中某设备存在 stop 时，普通命令标记 `superseded by stop`，保证停止优先。
- 目标请求合并：同一设备只保留最新目标并仅入队一次；队列上限 2048，超限计入 `dropped`。
- 共享 P板/串口由单工作线程串行处理；SA/EA 的模拟命令不会并发写同一模拟板。

### 记录故障隔离

- 记录状态机：`idle → starting → recording → stopping → stopped/failed`，GUI 从后台 `record_status()` 读取。
- 创建目录、打开 CSV/JSON/通信日志、写入、flush、关闭任一失败都进入 `failed`：保存错误原因、保留已写入的部分文件、关闭已打开句柄；后台线程与设备服务继续运行。
- 失败后可由用户重新开始记录；`session.json` 保留开始/结束/停止原因/参数/事件。
- 后台 worker 对单次异常做隔离并继续循环；不会因一次记录异常退出。

### 事件隔离

- `comm.log` 只写当前 Session 设备事件；其他设备事件不进入该 Session。
- `session.json` 的 `events` 仅保存 Session 设备的 `scope=device` 事件；全局记录失败等以 `scope=global` 标识；事件字段含时间、设备、作用域、方向、文本、详情、错误。
- 事件缓存上限 5000 条并写入日志；兼容旧 Session（无 events 字段）。

### GUI 状态与本地化

- 记录状态、失败原因由后台真实状态驱动；失败信息保留在独立消息标签，不被下一次刷新覆盖；记录成功后自动刷新历史列表。
- 1366×768 与 911×512 下设备详情改为可滚动区域；DPI 检查增加文字高度/行高判定与滚动后可达性。
- 新增页面通过三语词典本地化：日语原文作为键，`zh`/`en` 词典提供翻译；截图使用正式 `locales/ja.json` 与主题。
- Micro Motion 增加手动模拟电压输入，按用户标定的电压范围/流量范围计算；下限/中点/上限/超范围/无效输入/未绑定通道均已验证，来源标记 `SIMULATED`。
- Logger 显示连接状态、频道数、最近有效数据/错误；无法取得时显示“未取得”，不使用固定值填充。

### 第三轮测试

- `tests/test_bench.py`：41 passed（新增跨设备停止不误伤、记录写入/创建失败后线程存活、SA 记录隔离 EA 事件、手动电压边界、GUI 词典）。
- 全量回归：**265 passed, 1 skipped**（REFPROP 授权）。
- 小屏报告：`docs/validation/phase3j-dpi.json`，失败项为空。

## 第三轮 Windows 综合构建

- 运行：[48981022093](https://github.com/DUPENGCHENG812/hp/actions/runs/48981022093)，结论 **success**，源码提交 `7221d39`（包含本轮全部源码修复；其后仅文档/审计提交）。
- 首次触发 run 48980432547 在测试阶段失败：CI 时序下记录状态仍为 `starting` 时断言 `recording`；已改为轮询后台状态（提交 `7221d39`），产品代码未回退。第二次构建通过。
- 产物：`ThermoLab-Windows-x64`（约 220.0 MB）、`ThermoLab-deployment-screenshots`。
- 工作流覆盖：源码/离线 ZIP、EXE 安装器、离线安装/启动、Phase 2 升级、标准用户安装、签名更新与截图；`publish` 跳过，未创建 Release/Tag。
- 构建验证范围仍是安装/启动/升级与模拟/只读功能；**不代表真实风扇/P板/Logger 已联调**。

## 第三轮最终状态

| 项目 | 状态 |
|---|---|
| 跨设备指令仲裁/停止优先 | 源码实现、模拟通过、自动化通过 |
| 记录异常隔离/服务存活 | 源码实现、故障注入通过、自动化通过 |
| 事件按设备隔离 | 源码实现、自动化通过 |
| GUI 记录状态/错误保持/历史刷新 | 源码实现、GUI 测试通过 |
| 1366×768 垂直滚动与文字高度 | 源码实现、DPI 检查通过 |
| 三语词典（新增页面） | 源码实现、词典测试通过 |
| Micro Motion 手动电压/标定边界 | 源码实现、自动化通过 |
| Windows 构建 | 通过（run 48981022093 / `7221d39`） |
| 真实设备验证 | **未验证**（等待协议、硬件与现场条件） |
| 真实硬件控制 | **保持禁用** |

- 全量回归：**265 passed, 1 skipped**（REFPROP 授权）；`tests/test_bench.py` 41 passed。
