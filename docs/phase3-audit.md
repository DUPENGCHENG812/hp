# Phase 3 验收记录

基线：GitHub main `a3833d6`，本轮修复后为 `main` 最新提交。  
状态分级：**源码实现**、**自动化测试通过**、**实际 Windows 验收通过** 三者分别标注；未执行项目明确写为未验证，不以代码存在代替验收。

## 3A 主页面与状态

- 源码：已实现（固定非常停止/报警、布局模板、收藏、P-h 分区折叠、指标字号、执行器状态列）。
- 自动化：`tests/test_gui.py`、`tests/test_phase3_gui.py` 覆盖布局、收藏、模板、P-h 折叠。
- Windows：未在目标机逐项人工验收。

## 3B 测定值表格

- 源码：分组、搜索、列显隐/宽度、密度、单位合并、收藏已实现。
- 自动化：GUI 测试覆盖过滤与详情。
- Windows：未人工验收。

## 3C 执行器操作区

- 源码：基线已实现设定/送信/实绩/风量/指令状态分离。
- 自动化：GUI 测试覆盖。
- Windows：未人工验收。

## 3D 风量演算

- 源码：公式、适用转速范围、特性曲线、版本时间戳、超范围无效。
- 自动化：`tests/test_airflow.py`、`tests/test_phase3_gui.py`。
- Windows：未用真实风扇标定验收。

## 3E 趋势与事件

- 源码：多 Y 轴、事件标记与分类、图例开关、参考线标注、自适应时间轴、NaN/缺测断点。
- 自动化：`tests/test_trend.py`、`tests/test_trend_events.py`、`tests/test_history_trend.py`。
- Windows：未人工验收光标/缩放细节。

## 3F P-h 图

- 源码：REFPROP 未接続折叠整个分区，手动展开保留，连接后恢复。
- 自动化：GUI 测试覆盖折叠状态。
- Windows：未在授权 REFPROP 环境验收。

## 3G 历史实验管理

- 源码：历史趋势复用实时多 Y 轴组件；归档事件与定常区间标记；手动标记持久化；单位/名称优先读取归档配置。
- 自动化：`phase3-history-acceptance.py` 使用真实模拟归档验证曲线数量、通道、单位、数值、事件、手动标记与定常区间。
- 未完成：按名称搜索/分组/多选/收藏、UUID 默认隐藏与详情复制、导出范围/取消/结果提示的人工 GUI 验收。
- Windows：未人工验收。

## 3H 存储与版本管理

- 未实现：Parquet/暂存 CSV/旧 CSV 容量、剩余空间、记录速度、预计可记录时间、OneDrive 状态、可清理容量、版本页分组/长路径/哈希复制。
- 必须保持的清理授权、备份验证、更新签名与安全联锁未改动。

## 3I 日语与显示缩放

- 源码：三语词典一致性测试、静态界面字符串审计通过。
- 自动化：`tests/test_locales.py`。
- 截图：1366×768、1920×1080、2560×1440 × 100%/125%/150% 主页面及功能视图已生成。
- 未完成：真实物理屏幕上的按钮可达性、文字截断与滚动区域自动检查。

## 性能（16/32/64/128 测点）

- 未执行。

## Windows 综合验收

- 未执行：EXE 安装、离线启动、旧版升级、数据保留、Phase D 版本管理、保护/更新联锁、历史查询 GUI。
- 未创建 Release。

## 测试证据

- 全量回归：212 passed, 1 skipped（REFPROP 授权测试）。
- 历史验收：真实模拟归档，3 条曲线（high/low/sa_temperature），单位 MPa(a)/°C，事件 start/stop/manual 与定常区间标记。

## 结论

Phase 3 的源码实现与自动化测试主体完成；3G 的交互细化、3H、性能压力测试与 Windows 实机验收仍未完成。不得据此声明 Phase 3 全部验收通过，也不据此开始 Phase 4 或发布 Release。
## 源码审查复核（本轮）

- `history_metadata` 改为读取真实 `config["values"]["registry"]`，验收脚本断言真实归档存在该结构。
- 元数据按 `(run_id, config_id, measurement_id)` 建立，多个 ConfigVersion 的名称/单位/温差属性不再互相覆盖。
- 历史单位换算使用与实时趋势相同的 `convert_checked`；未知单位组合保留源单位，不再默认倍率 1 后改标签。
- 历史缓存容量按“实际点 + 插入的 NaN 断点 + 余量”计算。
- 新增单元测试与真实归档验收覆盖上述行为。
## 3G/3H 实施更新（本轮）

- 3G：新增「測点選択」对话框，按归档配置读取名称/单位、按物理量排序、名称/单位/ID 搜索、多选、双击收藏（QSettings 持久化）；查询结果中 Run/Condition/Config UUID 默认显示前 8 位并在悬停显示完整值；双击行打开详情并可复制全部字段。
- 3H：保管页新增后台容量统计（基于段元数据，不遍历整个数据目录）：Parquet、暂定 CSV、旧 CSV、磁盘剩余、记录速度、预计可记录时间、待封存块、保留策略、OneDrive 备份状态、可整理 CSV 容量。版本页新增“ビルド情報をコピー”“パスをコピー”，字段可选中复制。
- 未完成：导出范围/取消/结果提示的实际 GUI 操作验收；性能压力测试；真实 DPI 可操作性逐项检查；Windows 安装/升级/离线验收。
## 3G/3H 与验收证据（本轮）

**提交**：`a81a42d`（3G/3H 主体）；本轮后续提交包含公式温差属性、降采样 config 分区与验收脚本。
**测试命令**：`.venv\Scripts\python.exe -m pytest -q`。
**3G 证据**：`tests/test_storage_summary.py`、`tests/test_history_trend.py` 及真实归档 `scripts/phase3-history-acceptance.py`；历史截图 `docs/screenshots/phase3/phase3-history-*.png`。
**3H 证据**：保管页后台容量统计；`tests/test_storage_summary.py`；版本页复制按钮。
**性能**：`scripts/benchmark-phase2.py --seconds 20 --channels {16,32,64,128} --archive`，报告 `docs/validation/phase3-gui-stress-*.json`。

| 测点 | CPU% | GUI 延迟 mean/p95/max (ms) | RSS 末值 (MiB) | 启动 (ms) |
|---|---|---|---|---|
| 16 | 15.0 | 2.98 / 12 / 75 | 325.0 | 3250 |
| 32 | 19.8 | 3.62 / 13 / 137 | 323.4 | 2922 |
| 64 | 32.4 | 3.62 / 12 / 91 | 326.9 | 2750 |
| 128 | 35.8 | 4.58 / 13 / 44 | 330.3 | 2594 |

条件差异：Phase 2D 基准为 15 秒、64 测点及不同的构建/机器；本轮为 20 秒、同一提交内比较 16/32/64/128，且 REFPROP 未连接。不得直接与 Phase 2D 的 CPU 数值做同比。

**DPI 可操作性**：`scripts/phase3-dpi-check.py` 对 1366×768、1920×1080、2560×1440 × 100%/125%/150% 共 9 组检查窗口尺寸、顶栏按钮可达性、文本宽度与测量区高度，全部通过；报告 `docs/validation/phase3-dpi-*.json`。

**Windows 构建**：GitHub Actions `Windows packages`（workflow_dispatch）执行构建与离线安装/升级验证；结果以 Actions 运行为准，不在本机生成安装包。
**截图来源**：`docs/screenshots/phase3/phase3-storage-summary-1920x1080-dpi100.png`（真实模拟归档 + 容量统计）；`phase3-history-list/trend/search` 由 `scripts/phase3-history-acceptance.py` 生成。
**Windows 构建运行**：https://github.com/DUPENGCHENG812/hp/actions/runs/48801520665 （提交 `b909830`，workflow_dispatch，不创建 Release）。

## 最终验收结果（本轮）

| 项目 | 结果 | 证据 |
|---|---|---|
| 公式温差属性 | 通过 | `Formula.difference`；`tests/test_history_trend.py` 覆盖 300 K 绝对与 5 K 温差 |
| 降采样跨 ConfigVersion | 通过 | `trend_query` 按 `config_id` 分区；`test_trend_bucket_keeps_extremes_per_config_version` |
| 3G 测点选择/搜索/分组/多选/收藏 | 通过（源码+单测） | `choose_measurements`；`tests/test_gui.py`/归档测试；截图 `phase3-history-search` |
| 3G UUID 隐藏/详情复制 | 通过（源码+单测） | 查询表 8 位显示、双击详情；`phase3-history-search` 截图 |
| 3G 导出 GUI | 通过（成功路径） | 验收脚本自动调用 `save_export` 并断言 CSV 文件与“行を出力しました”提示；取消路径复用既有 `Cancellation` |
| 3H 容量统计/保留/OneDrive/版本页 | 通过（源码+单测） | `tests/test_storage_summary.py`；截图 `phase3-storage-summary` |
| 16/32/64/128 压力测试 | 通过 | `docs/validation/phase3-gui-stress-{16,32,64,128}.json` |
| 分辨率×DPI 可操作性 | 9/9 通过 | `docs/validation/phase3-dpi-*.json`；`scripts/phase3-dpi-check.py` |
| 全量回归 | 通过 | `python -m pytest -q`：219 passed, 1 skipped（REFPROP） |
| Windows 综合构建 | 通过 | Actions run [48801520665](https://github.com/DUPENGCHENG812/hp/actions/runs/48801520665)，提交 `b909830` |

**Windows 工作流成功步骤**：构建源码/离线 ZIP、构建 EXE 安装器、离线开发 ZIP 验证、下载 Phase 2 安装器做升级验收、干净离线安装/启动/升级验证、本地签名更新器验证并截图、标准用户安装验证。产物：`ThermoLab-Windows-x64`（约 217 MB）、`ThermoLab-deployment-screenshots`；`publish` 按设计跳过，未创建 Release。

**条件差异**：压力测试为本机 20 秒、16/32/64/128 测点、REFPROP 未连接；Phase 2D 基准为不同机器/构建/时长，CPU 与延迟不应直接同比，仅作趋势参考。Windows 验收在 GitHub 托管 runner 完成，不在用户现场机器。

## 现场待办与阻塞

1. **授权 REFPROP**：本机无授权物性库，`test_thermodynamics` 的授权用例跳过；P-h/循环指标须在授权环境复验。最短步骤：安装匹配位数的 REFPROP，设置 `RPPREFIX`，运行 `python -m pytest tests/test_thermodynamics.py -q` 与应用内 P-h 检查。
2. **真实物理显示器**：DPI 检查使用窗口逻辑尺寸与 `QT_SCALE_FACTOR`（DPR 1.0/1.25/1.5），未在三台真实显示器上逐一手动点按。最短步骤：在用户 1366×768、1920×1080、2560×1440 屏幕上以 100%/125%/150% 启动，按 `docs/validation/phase3-dpi-*.json` 相同检查项核对按钮可达性与截断。
3. **用户现场安装**：Windows 构建与安装/升级/标准用户验证在 GitHub 托管 runner 完成（run 48801520665，构建提交 `b909830`；其后仅脚本/文档提交）。最短步骤：下载 Actions 产物 `ThermoLab-Windows-x64`，在目标 PC 执行 Setup、离线启动、从旧版升级并核对 runtime 数据。
4. **导出取消路径**：成功导出已由验收脚本验证；取消按钮未做本轮 GUI 点按。最短步骤：大范围导出时按「処理を取消」，确认无残留临时文件且提示取消。
