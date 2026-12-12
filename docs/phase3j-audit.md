# Phase 3J 审计记录 — 设备单体调试与通信验证

状态基准：`main` = Phase 3J 提交（见文末）。本阶段只做软件开发、模拟验证与既有只读诊断整合；**不操作真实实验设备**。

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
| 機器単体テスト入口（接続設定内） | 完成 | 通过 | 通过 | 见构建 | 未验证 |
| 设备列表/能力/状态显示 | 完成 | 通过 | 通过 | 见构建 | 未验证 |
| SA 风扇单体测试 | 完成（模拟） | 通过 | 通过 | 见构建 | 未验证（协议未确认） |
| EA 风扇单体测试 | 完成（模拟） | 通过 | 通过 | 见构建 | 未验证（协议未确认） |
| 目标/发送/ACK/反馈独立显示 | 完成 | 通过 | 通过 | 见构建 | 未验证 |
| 无反馈禁止冒充实际值 | 完成 | 通过 | 通过 | 见构建 | — |
| 风量演算（复用标定公式/范围） | 完成 | 通过 | 通过 | 见构建 | 未验证 |
| 模拟启动/停止/阶跃/延迟 | 完成 | 通过 | 通过 | 见构建 | — |
| 断线/超时/冻结/偏差/故障恢复 | 完成 | 通过 | 通过 | 见构建 | — |
| 趋势（目标/反馈/风量/事件） | 完成 | 通过 | 通过（截图） | 见构建 | — |
| P板协议框架（编码/校验/解析/模拟） | 完成（模拟） | 通过 | 通过 | 见构建 | 未验证（协议未确认） |
| 串口列表/参数显示 | 完成（复用 profiles） | — | 通过 | 见构建 | 未验证 |
| 真实 P板指令发送 | **禁止** | — | 通过（无入口） | — | 等待协议 |
| Logger 既有诊断整合 | 完成（入口复用） | — | 通过 | 见构建 | 未验证 |
| WT1806R 只读 Modbus 诊断 | 现有 FC04 只读 | — | 通过（静态页） | 见构建 | 未验证 |
| Micro Motion（Logger 模拟通道） | 完成（复用通道配置） | — | 通过 | 见构建 | 未验证 |
| 单体测试记录（CSV/JSON/日志） | 完成 | 通过 | 通过 | 见构建 | — |
| 记录导出 | 完成（CSV/日志） | 通过 | 通过（GUI） | 见构建 | — |
| 整机控制互斥 | 完成（打开拦截 + 启动守卫） | — | 通过 | 见构建 | — |
| 关闭释放/线程退出 | 完成 | — | 通过 | 见构建 | — |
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
