# Phase 3 验收记录

状态基准：源码实现、自动化测试通过、Windows CI 验收通过、现场待验证四类分开记录。
本轮基线：`b38c955`；后续提交见文末“提交与证据”。

## 3A 主页面与状态

- 源码：固定非常停止/报警、布局模板、收藏、P-h 分区折叠、指标字号、执行器状态列已实现。
- 自动化：`tests/test_gui.py`、`tests/test_phase3_gui.py` 覆盖布局、收藏、模板、P-h 折叠。
- Windows：CI 启动冒烟通过；目标机人工验收待做。

## 3B 测定值表格

- 源码：分组、搜索、列显隐/宽度、密度、单位合并、收藏。
- 自动化：GUI 测试覆盖过滤与详情。
- Windows：CI 冒烟通过；目标机人工验收待做。

## 3C 执行器操作区

- 源码：设定/送信/实绩/风量/指令状态分离（基线已实现）。
- 自动化：GUI 测试覆盖。
- Windows：CI 冒烟通过。

## 3D 风量演算

- 源码：公式、适用转速范围、特性曲线、版本时间戳、超范围无效。
- 自动化：`tests/test_airflow.py`、`tests/test_phase3_gui.py`。
- Windows：未用真实风扇标定。

## 3E 趋势与事件

- 源码：多 Y 轴、事件标记与分类、图例开关、参考线标注、自适应时间轴、NaN/缺测断点。
- 自动化：`tests/test_trend.py`、`tests/test_trend_events.py`、`tests/test_history_trend.py`。
- Windows：CI 冒烟通过；光标/缩放细节未人工验收。

## 3F P-h 图

- 源码：REFPROP 未接続时折叠整个分区，手动展开保留。
- 自动化：GUI 测试覆盖折叠状态。
- Windows：授权 REFPROP 环境未验收。

## 3G 历史实验管理

- 源码：
  - 「測点選択」：名称/单位/ID 搜索、按物理量排序、多选、双击收藏、清空选择；收藏持久化。
  - UUID 默认前 8 位，悬停显示完整值；双击行查看详情并复制全部字段。
  - 导出：复用既有后台进度与 `Cancellation`；成功提示行数。
- 自动化：
  - `tests/test_measurement_picker.py`：搜索高压/低压并勾选、收藏后仍保留、清空选择。
  - `scripts/phase3-history-acceptance.py`：真实模拟归档导出并断言 CSV 与提示。
  - `tests/test_archive_history.py`：取消导出与写入失败后不残留 `.partial` 临时文件。
- 未验证：取消按钮的人工点按；目标机人工验收。

## 3H 存储与版本管理

- 源码：保管页后台容量统计（Parquet、暂定 CSV、旧 CSV、磁盘剩余、记录速度、预计可记录时间、待封存、保留策略、OneDrive 备份状态、可整理 CSV）；统计基于段元数据，后台执行，不频繁扫描目录。
- 语义：待封存按段状态统计（`status != verified`）；已验证段即使保留 CSV 也不计为待封存；记录速度按最近 10 段加权字节/秒，剩余时间明确标注“暫定CSV速度基準”。
- 版本页：字段可选中复制；“ビルド情報をコピー”“パスをコピー”。
- 自动化：`tests/test_storage_summary.py` 使用真实结构的段元数据（含可清理候选段）验证字节数、待封存与清理容量。
- 截图：`docs/screenshots/phase3/phase3-storage-summary-1920x1080-dpi100.png`。
- 未验证：OneDrive 云端待确认/已验证的真实同步；保留策略变更后的现场清理。

## 3I 日语与显示缩放

- 源码：三语词典一致性、静态字符串审计。
- 自动化：`tests/test_locales.py`。
- 截图：`docs/screenshots/phase3/` 主页与功能视图。

## 性能

| 测点 | CPU% | GUI mean/p95/max (ms) | RSS 末值 (MiB) | 启动 (ms) |
|---|---|---|---|---|
| 16 | 15.0 | 2.98 / 12 / 75 | 325.0 | 3250 |
| 32 | 19.8 | 3.62 / 13 / 137 | 323.4 | 2922 |
| 64 | 32.4 | 3.62 / 12 / 91 | 326.9 | 2750 |
| 128 | 35.8 | 4.58 / 13 / 44 | 330.3 | 2594 |

- 报告：`docs/validation/phase3-gui-stress-{16,32,64,128}.json`。
- 长历史查询与多曲线：64 测点 × 300 样本，查询 19,200 行耗时 152.9 ms，64 曲线首帧渲染 299.3 ms；报告 `docs/validation/phase3-history-stress.json`。
- 条件差异：20 秒、本机、REFPROP 未连接；Phase 2D 基准为不同机器/构建/时长，CPU 与延迟不作直接同比。

## 分辨率与 DPI 可操作性

- 检查脚本：`scripts/phase3-dpi-check.py`；覆盖 1366×768、1920×1080、2560×1440 × 100%/125%/150%，共 9 份报告。
- 物理 1366×768 @150%：实际逻辑空间 911×512，额外检查历史页与存储页的搜索/趋势/测点选择/导出/容量统计/备份按钮及 runs 区高度；报告 `docs/validation/phase3-dpi-1366x768-physical-150.json`，失败项为空。
- 机制说明：使用 `QT_SCALE_FACTOR` 设置 DPR（1.0/1.25/1.5）并检查窗口内几何、文本宽度与可见性；不等同于在真实显示器上人工点按。

## Windows 综合验收

- 运行：[48937209585](https://github.com/DUPENGCHENG812/hp/actions/runs/48937209585)，结论 success，构建提交 `5318262`。
- 成功步骤：源码/离线 ZIP、EXE 安装器、离线开发 ZIP 验证、Phase 2 安装器下载与升级验收、干净离线安装/启动/升级、签名更新与截图、标准用户安装、校验和/发布说明、产物上传。
- 产物：`ThermoLab-Windows-x64`（约 217 MB）、`ThermoLab-deployment-screenshots`。
- `publish` 跳过：未创建 Release、未推送 Tag。

## 提交与证据

- `b38c955`：Phase 3 现场待办登记；此前 3G/3H、性能、DPI、Windows 证据已入库。
- 本轮修复与测试提交：公式温差属性（`Formula.difference`）、降采样按 `config_id` 分区、测点选择器重构、存储统计语义、导出取消/失败清理、长历史压力与物理 DPI 检查。
- 测试命令：`.venv\Scripts\python.exe -m pytest -q`；结果：224 passed, 1 skipped（REFPROP 授权）。

## 现场待办

1. **授权 REFPROP**：安装匹配位数物性库并设置 `RPPREFIX`，运行授权物性测试与应用内 P-h 检查。
2. **真实显示器**：在 1366×768、1920×1080、2560×1440 的 100%/125%/150% 实际缩放下手动核对按钮与截断，重点补充 911×512 逻辑窗口。
3. **目标 PC 安装**：使用 CI 产物执行 Setup、离线启动、从旧版升级并核对 runtime 数据保留。
4. **导出取消**：大范围导出时点「処理を取消」，确认提示与无临时文件残留。

以上现场项未完成前，Phase 3 仅完成源码、自动化测试与 CI 验收，不发布 Release，不进入 Phase 3J/Phase 4。

## 最终针对性修复（本轮）

- **存储清理容量 Bug**：`cleanup_candidates()` 返回 `tuple[dict, ...]`；`storage_statistics()` 曾把字典当 key 传入 `by_id.get()`，在非空候选段时抛 `TypeError: unhashable type: dict`。现按候选段记录的 `csv_bytes` 直接求和；`tests/test_storage_summary.py` 使用 `({"id": "seg-1", "csv_bytes": 100},)` 真实返回结构，修复前该断言得到 0（异常被捕获），修复后为 100。
- **待封存语义**：按段 `status` 统计；已验证段保留 CSV 时不再计入待封存；测试覆盖 verified + writing 两段。
- **DPI 判定加强**：控件右侧/下侧边界、文字截断进入失败判定；超出窗口时要求可由 `QAbstractScrollArea` 滚动到达；911×512（1366×768 @150%）额外检查历史页/存储页按钮，10 份报告失败项均为空。
- **导出执行中取消**：新增 `CancelAfterFirstCheck` 测试，在写入循环内触发取消，验证目标文件不存在且无 `.partial` 残留；此前另有两个取消/失败清理测试。
- **24 小时历史查询**：批量生成 Parquet（64 通道 × 86,400 秒 = 5,529,600 行）：生成 5.0 s、Parquet 103.9 MB；降采样到 185,472 行（29.8:1），查询 32.27 s，64 曲线渲染 0.25 s，tracemalloc 峰值 80.6 MiB，RSS 109.5→214.8 MiB，保留无效行 1,152 条，ch0 峰值 386.399 与期望一致。报告 `docs/validation/phase3-history-24h.json`。
  条件：单文件 Parquet、DuckDB 单进程、REFPROP 未连接；查询在后台线程执行，未在本轮测量查询期间的 GUI 心跳。

## Windows 构建状态说明

最终 Windows 综合构建 run [48937209585](https://github.com/DUPENGCHENG812/hp/actions/runs/48937209585) 在源码提交 `5318262` 上 success，已包含缺测断点单位修复、DPI 滚动检查与归档页最小高度修复。构建步骤覆盖 EXE 安装器、离线 ZIP、干净安装/启动、从 Phase 2 升级、标准用户安装与签名更新验证；`publish` 跳过，未创建 Release。本审计文档的更新提交位于该构建之后，仅文档变更。

## 最终针对性修复（单位与滚动）

- **缺测断点单位**：`history_plot()` 现以毫秒计算 `bucket_ms`（24 小时约 1200 像素 → 72,000 ms），`gap = max(2.0, bucket_ms / 1000 * 3)`（24 小时为 216 s）。`history_capacity()` 与 `history_append()` 使用同一 gap，不再出现 1000 倍偏差。
- **针对性回归**：`tests/test_history_trend.py` 覆盖 24 小时范围、连续 1 分钟数据无断点、中间 30 分钟缺测只插入 1 个 NaN、容量不覆盖早期数据；无效行仍由 `history_series` 转 NaN，与完全缺行分开验证。
- **DPI 实际滚动**：检查现在通过 `ensureWidgetVisible` 与滚动条移动后重新判定控件是否进入窗口，而不是“有滚动条即通过”；文字截断计入失败。
- **911×512 历史页**：发现 runs 表可视高度仅 11 px，已为归档分割区设置 90 px 最小高度并调整默认比例；复测 runs 底部行可滚动到达，10 份 DPI 报告失败项为空。

## Phase 5 性能优化登记（不在本轮实施）

- 24 小时 × 64 通道 × 1 秒（5,529,600 行）历史降采样查询耗时 32.27 s（单文件 Parquet、DuckDB 单进程）。已登记为 **Phase 5 性能优化项目**：减少全量扫描、按时间分片或增量缓存；本轮不优化、不重复测试。
