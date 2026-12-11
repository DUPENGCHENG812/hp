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
