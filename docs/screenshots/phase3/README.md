# Phase 3 截图

由 `scripts/phase3-screenshots.py` 生成。每张图底部附加一行标注：软件版本、Commit、逻辑分辨率、DPI 与运行模式。标注条使图片高度比窗口多约 25 px。

| 文件 | 视图 | 说明 |
| --- | --- | --- |
| `phase3-home-<分辨率>-dpi<DPI>.png` | 主页面 | 顶栏常驻非常停止、状态条、核心指标、测定值、趋势事件标记、执行器、P-h 与自动控制摘要 |
| `phase3-trend-1920x1080-dpi100.png` | 趋势最大化 | 多 Y 轴、保护阈值参考线、事件竖线（运行/执行器/定常/手动）与光标读数 |
| `phase3-airflow-1920x1080-dpi100.png` | 风量公式 | SA 公式、适用转速范围、公式版本、预览与特性曲线入口 |
| `phase3-control-1920x1080-dpi100.png` | 控制面板 | 控制模式/阶段、SA/SH 目标/实绩/偏差、输出与有效性 |
| `phase3-auto-1920x1080-dpi100.png` | 自动控制运行 | 自動制御模式、起動FF 阶段、目标/实绩/偏差与执行器指令状态 |
| `phase3-manual-1920x1080-dpi100.png` | 手动控制 | 执行器设定值/送信值/实绩值与手动操作入口 |
| `phase3-stability-1920x1080-dpi100.png` | 定常判定 | 稳定判定摘要与稳定区间 |
| `phase3-protection-1920x1080-dpi100.png` | 保护触发 | 高压注入后的报警横幅、保护状态与锁定停止 |
| `phase3-history-1920x1080-dpi100.png` | 历史实验 | Phase 2D 归档列表与区间 |
| `phase3-history-list-1920x1080-dpi100.png` | 真实归档列表 | 由脚本录制的模拟实验、工况与完整性 |
| `phase3-history-trend-1920x1080-dpi100.png` | 历史趋势 | 复用实时多 Y 轴组件，显示真实归档测定值 |
| `phase3-history-search-1920x1080-dpi100.png` | 历史检索 | 按测定 ID 与时间范围查询真实归档数据 |
| `phase3-diagnostics-1920x1080-dpi100.png` | 系统诊断 | 采样、界面、控制、物性与写入用时 |

分辨率覆盖 1366×768、1920×1080、2560×1440，缩放覆盖 100%、125%、150%；主页面 9 种组合均生成，其余视图以 1920×1080 @100% 生成。截图使用 QWidget.render 写入 DPR pixmap，避免隐藏窗口 grab 不缩放的问题。

生成命令示例：

```powershell
$env:QT_SCALE_FACTOR = "0.625"   # 125%
python scripts/phase3-screenshots.py --width 1920 --height 1080 --dpi 125 --output docs/screenshots/phase3
```
