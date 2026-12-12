# 开发者维护手册

面向维护 ThermoLab 源码的开发者。生产构建与发布流程见 [部署说明](deployment.md) 与 [更新协议](update-protocol.md)。

## 环境

- Windows 10/11 x64，Python 3.12（含 py launcher）。
- `scripts\setup.bat` 创建 `.venv` 并安装 `.[test]`；`scripts\run.bat` 启动。
- 测试：`.venv\Scripts\python.exe -m pytest`；无桌面会话时设 `QT_QPA_PLATFORM=offscreen`。
- 静态检查：`.venv\Scripts\python.exe -m ruff check src tests scripts`。

## 分层边界

- `core/experiment_runtime.py` 拥有会话、模式、控制器、保护与记录状态；GUI 只读快照并提交请求，不直接调用设备适配器。
- `storage/` 管理 CSV、Parquet、SQLite 台账与归档；GUI 不重复实现存储。
- `gui/` 只做装配与展示；`presenters.py` 负责纯数据组装。
- 保护阈值必须读取 `session.safety.thresholds`，不得在界面重复硬编码。
- 真实设备控制保持禁用，除非完成安全验收。

## 常见维护任务

### 新增测定项目/公式

1. 在注册表或回路分析配置中定义稳定 ID、名称、单位与来源。
2. 演算与展示使用同一 `Measurement` 帧；无效数据保留 `invalid_reason`。
3. 温差量（SH/SC/Approach/ΔT）必须标记为温差，禁止与绝对温度做 K↔°C 平移换算。
4. 更新 `tests/test_*` 并运行全量回归。

### 归档与历史趋势

- 归档事件复用现有 rows 队列的 `events` 行；手动标记通过 `Recorder.add_mark`。
- 历史趋势复用 `TrendPage`；通过 `difference_keys` 传递温差属性，通过 `history_metadata` 读取归档配置中的名称/单位。
- 查询无数据必须清空旧图；无效行与缺测间隔保留 NaN 断点。

### 截图与验收

- `scripts/phase3-screenshots.py` 生成主页面与功能视图；`scripts/phase3-history-acceptance.py` 生成真实归档的历史验收图。
- 截图通过 DPR pixmap 渲染，125%/150% 组合不再依赖物理屏幕尺寸。

## 发布

- 版本以 `pyproject.toml` 为准；Tag、Release 与签名需项目负责人确认。
- 不得提交安装产物、runtime 数据、实验数据或私钥。

## Phase 3J 设备单体调试与通信适配

### 1. 通信架构与数据流

```
DeviceBenchDialog (GUI)
  → BenchService public methods (commands queue)
  → 后台线程 BenchService._run (20 Hz)
  → FanSimulator / SimulatedPBoard / 既有诊断入口
  → lock 保护的 DeviceSnapshot + LogEntry
  → GUI QTimer(120 ms) refresh() 读取快照
```

- GUI 只读快照，不直接做设备 I/O：`src/hp_atp/gui/device_bench.py`。
- 后台会话、模拟器、记录与日志：`src/hp_atp/bench/service.py`。
- 设备能力声明：`src/hp_atp/bench/models.py` 的 `BenchDevice`、`DeviceCapability`。
- 记录目录：runtime 下的 `bench/<session>/samples.csv`、`session.json`、`comm.log`。

### 2. GUI 到后台引擎的调用关系

- 入口：`ConnectionDialog.bench_button` → `bench_requested` → `MainWindow.open_device_bench()`。
- 互斥：`MainWindow.open_device_bench()` 在 `recorder.state != "idle"` 或系统处于 RUNNING/STOPPING 时拒绝打开；`start_automatic()`、`start_home_recording()` 在单体测试窗口打开时直接返回。
- 关闭：`DeviceBenchDialog.closeEvent()` → `BenchService.close()`，停止线程并关闭记录文件。

### 3. 如何添加新设备

1. 在 `models.py` 的 `DeviceKind` 增加枚举。
2. 在 `service.py` 的 `STATIC_DEVICES` 或 `FAN_SPECS` 增加 `BenchDevice`（名称、型号、通信方式、能力）。
3. 若为可操作设备，增加适配器类并在 `BenchService._run` 中 tick；静态只读设备只需在 GUI 静态页显示能力。
4. GUI 设备列表由 `ALL_DEVICES` 自动生成，无需逐个添加条目。
5. 增加 `tests/test_bench.py` 用例：状态、能力、禁用原因、无数据时的显示。

### 4. 如何添加新的只读测量项目

- 优先注册到既有采集/Logger 体系（`communication/logger_acquisition.py`、`measurement_registry`），单体测试页通过“既存診断”入口复用，不要在 GUI 线程新开阻塞读取。
- 若为单体测试专用只读项，在 `BenchService._cmd_read_once()` 中增加分支，发布到 `DeviceSnapshot.serial` 或 `FanReading` 扩展字段，并在 `device_bench.py` 的 `refresh_fan()`/静态页显示。
- 单位换算与有效性必须与正式采集共用函数（如 `acquisition/airflow.py`）。

### 5. 如何添加通信协议适配器

- 接口定义：`src/hp_atp/bench/protocol.py` 的 `FrameCodec`、`Checksum`、`FeedbackParser`。
- 编码：实现 `encode(command) -> bytes`；校验：实现 `compute(body) -> int`；解析：实现 `decode(frame)` 或 `FeedbackParser.parse()`。
- 真实协议确认后新增独立模块（例如 `protocols/pboard_real.py`），不要修改 `SimulatedCodec`；GUI 通过能力声明决定是否显示写入。
- 接入测试：先用 `SimulatedPBoard`/自定义假串口验证帧、校验、超时、重复响应；再在实验室只读联调。

### 6. 编码、解析、校验、反馈位置

| 职责 | 文件 | 类/函数 |
|---|---|---|
| 帧编码 | `bench/protocol.py` | `FrameCodec.encode` / `SimulatedCodec.encode` |
| 校验和 | `bench/protocol.py` | `Checksum.compute` / `XorChecksum` |
| 帧解析 | `bench/protocol.py` | `FrameCodec.decode` |
| 反馈解析 | `bench/protocol.py` | `FeedbackParser.parse` / `SimulatedParser` |
| 设备状态映射 | `bench/service.py` | `FanSimulator.reading`、`BenchService._run` |

### 7. 如何修改设备参数和通信周期

- 串口/LAN 参数：`communication/profiles.py` 的 `BoardProfile`、`InstrumentProfile`、`ConnectionProfiles`，持久化由 `ConnectionProfileStore` 管理；GUI 在 `gui/connections.py`。
- 模拟风扇响应延迟/时间常数：`FanSimulator.delay_s`、`FanSimulator.tau_s`（可后续暴露到配置）。
- 采样频率：`BenchService._run` 的 50 ms 命令轮询与 GUI `QTimer(120 ms)`；正式采集周期在 acquisition/logger 配置中，勿混用。
- 风量公式与范围：主页面 `gui/home.py` 的 `home/airflow/<fan>` 与 `home/airflow/calibration`；`MainWindow.open_device_bench()` 将其注入 `BenchService.airflow_provider`。

### 8. 如何接入风扇实际反馈转速

- 在 `FanSimulator.tick()` 用真实反馈替换模拟值，保持 `feedback_rpm` 独立字段；禁止用 `target_rpm`/`sent_rpm` 填充。
- 无反馈时必须让 `feedback_rpm=None`、`valid=False`，GUI 显示“未取得”；只有 `valid=True` 才计算风量。
- 协议确认前保持 `DeviceCapability.write=False`，GUI 的启动/目标按钮仍走模拟。

### 9. 如何验证通信是否成功

- 模拟层：服务日志 `TX/RX`、`DeviceSnapshot.state`；`tests/test_bench.py`。
- 真实层：先使用“設定 → 機器接続設定”的连接测试/Logger 调试，再回到单体测试页查看状态；串口打开成功不等于设备识别成功，只有 `identified=True` 才显示识别。
- P板：`scan_serial_ports()` 只诊断端口存在；未确认协议前不发送真实字节。

### 10. 如何使用模拟设备调试

- 打开“機器単体テスト”，选择 SA/EA，点击“接続”，输入目标 rpm → “目標値を適用” → “模擬起動”。
- 故障注入：遅延/タイムアウト/断線/フィードバック凍結/回転数偏差/故障。恢复用“復旧”。
- P板页使用独立 `bench-sim-pboard` 帧（STX/ASCII/XOR/ETX），默认 `SIM:READ`；它永远不写入真实串口。

### 11. 如何编写协议单元测试

- 参考 `tests/test_bench.py::test_pboard_simulated_protocol_is_isolated`：正常帧、校验错误、未连接、超时。
- 新协议测试应验证：边界长度、校验、非法 ASCII、超时、重复响应、延迟响应、断开后不自动恢复执行器。
- 不要在测试中打开真实 COM 端口。

### 12. 如何定位通信故障

1. 看单体测试页“状態/最終通信/応答時間/タイムアウト/最近のエラー”。
2. 看日志表 TX/RX、ASCII/HEX（P板）与错误详情。
3. 对照 `DeviceSnapshot` 与记录 `comm.log`；`bench/` 记录与正式实验数据分离。
4. 真实设备问题用既有 Logger 调试/连接测试复现；串口被占用时先在连接设置中刷新端口并关闭其它占用程序。

### 13. 修改源码后如何重新运行

```powershell
cd hp
.venv\Scripts\python.exe -m pytest -q tests/test_bench.py
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m hp_atp
```

截图与 DPI 检查：
```powershell
$env:QT_SCALE_FACTOR="0.5"
.venv\Scripts\python.exe scripts\phase3j-screenshots.py --output docs\screenshots\phase3j
$env:QT_QPA_PLATFORM="offscreen"
.venv\Scripts\python.exe scripts\phase3j-dpi-check.py
```

### 14. 如何重新生成 Windows 安装包

- 修改源码后提交并推送 main。
- GitHub Actions `Windows packages` → `Run workflow`（workflow_dispatch），或推送后手动触发；产物为 `ThermoLab-Windows-x64`。
- 本地构建需要 PyInstaller 与 Inno Setup 6；脚本 `scripts/build-windows.ps1`、`packaging/ThermoLab.iss`。
- 正式 Tag/Release 需项目负责人确认；Phase 3J 不自动发布。

## Phase 3J 第二轮：状态机、仲裁、读取与记录

### 风扇状态机（bench/service.py `FanSimulator`）

- `target` 是用户目标；`run_requested` 是显式运行请求；`sent` 是已发送值；`acknowledged` 只对当前 `generation` 有效；`feedback` 是物理量反馈。
- 未 `start()` 不会产生发送、ACK 或反馈；`set_target()` 只更新目标。
- `start()` 使 `generation` 增加，延迟后发送并 ACK；旧 ACK 不会确认新目标。
- `stop()` 取消发送与 ACK，反馈按 `tau_s` 自然减速。
- `inject(TIMEOUT/DISCONNECT/FAULT)` 取消运行请求并清空反馈；`inject(NONE)` 仅复位连接，不自动启动，必须再次 `start()`。
- `FREEZE` 保留最后反馈值但标记无效；无效/冻结反馈不参与风量计算。
- `last_success` 是最近成功通信时间，`refreshed_at` 是模拟刷新时间，GUI 分别显示。

### 指令仲裁与互斥（`BenchService._handle`）

- 阻塞（整机运行）时只允许 `stop`、`disconnect`、`record_stop` 及故障复位 `inject(NONE)`；其余请求记录为 blocked。
- 命令携带 epoch；`stop`/`disconnect`/故障/解除阻塞会推进 epoch，旧 epoch 的普通请求被丢弃（`stale request dropped`）。
- 同一风扇的目标请求合并为最新值；重复 `start` 被拒绝。
- GUI 按钮启用状态直接来自同一 `blocked` 状态与设备连接状态。
- `close()`/`reject()`/窗口关闭均停止线程并结束记录；服务关闭幂等。

### 读取模式

- 物理模拟固定 20 Hz；连续读取周期由 `start_continuous(kind, period_s)` 控制（0.1–60 s），单次读取不推进物理时间。
- `DeviceSnapshot` 提供 `reads`、`last_valid_at`、`read_period_s`、`read_interval_s`、`continuous`。
- GUI 记录周期（0.2 s）、GUI 刷新（120 ms）与读取周期彼此独立。

### 记录

- 每次记录以 `bench/<UTC 微秒>-<device>/` 建目录，含 `samples.csv`、`session.json`、`comm.log`；同秒创建不会冲突。
- `session.json` 含设备、型号、配置版本、参数（风量公式/范围、读取周期）、开始/结束、停止原因、事件列表。
- GUI 只列出当前设备的历史记录；导出前显示设备、Session、开始时间并确认；支持 CSV 与日志分别导出。

### 测量设备页面

- LR8450：显示既有启动检查/Logger 调试可提供的连接状态、频道数、最新错误；不新建第二套连接。
- WT1806R：保留既有 FC04 只读诊断说明；页面模拟值明确标记 SIMULATED，真实连续功率未接入。
- Micro Motion 1700：使用 `ConnectionProfiles.flow` 的通道、电压范围、流量范围与单位；未配置或无效时不显示换算流量；趋势显示电压与流量（模拟）。

### 截图与语言

- `scripts/phase3j-screenshots.py` 从 `hp_atp/locales/<lang>.json` 加载正式翻译，使用 Fusion + `gui/theme`，默认日语，支持 `--language zh/en`。
- 截图场景：主界面、SA/EA 运行、通信故障锁存、恢复后等待启动、冻结、趋势、P板、流量计、Logger、历史导出、互斥禁用、Logger 调试。

## 第三轮维护补充

- 调度：`BenchService._process_batch` 先执行安全命令，再执行普通命令；`_device_epoch` 按设备推进。
- 记录失败：`BenchService.record_status()` 返回 `state/error/last_session`；GUI `refresh_fan` 直接展示。
- 记录文件句柄由 `_close_record_streams()` 统一关闭；`_fail_record()` 保留部分数据并记录错误。
- 手动流量电压：`BenchService.set_flow_voltage(voltage)`；`None` 清除手动值并回到标定中点。
- 本地化：`DeviceBenchDialog._localize()` 遍历 QLabel/QPushButton/QComboBox，用 `tr_key` 翻译；新增键值在 `src/hp_atp/locales/{ja,zh,en}.json`。
- 小屏：风扇页使用 `QScrollArea`，DPI 脚本对按钮/标签做滚动后可达和文字高度检查。
