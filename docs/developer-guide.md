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
