# ThermoLab Phase 2D 验收报告

基线为 GitHub `bad130a`。以下容量和故障测试使用合成数据。现场运行参数、实际实验文件和设备地址均未随提交上传。

## 交付范围

| 模块 | 改动 |
| --- | --- |
| 实验数据存储 | SQLite 索引、可移动元数据、分类 CSV 暂存、DuckDB 编码并验证的 Parquet。分块包含行数、UTC 时段、逻辑校验和 SHA-256 |
| 现场数据入口 | 由已运行的 LR8450 采集线程旁路接收新读数，保留原读数和单位、换算值、设备时间及 PC 时间。现有控制读取最新缓存的路径保留 |
| 运行信息 | 项目、实验、工况和配置版本各有 UUID。可记录中切换工况，保存适用配置、软件提交、事件、控制、演算和定常区间 |
| 历史分析 | Indexed DuckDB 查询、带极值与缺测断点的历史趋势、定宽横表、Excel 分页、CSV 及 Parquet 导出。可按归档配置重算直接引用测点的公式，输出独立的 Result |
| 恢复与备份 | 重启检查、保留中断原文件、恢复持久化记录并处理缺失归档、重建损坏 SQLite、恢复已封存块和经校验的旧 CSV 导入 |
| GUI 与发布 | 「長期データ」可管理项目、运行条件、定常区间、历史、导出及备份。Windows 锁定 DuckDB，两个离线安装路径均增加归档启动检验 |

## 自动化和故障检验

检测原始电压和换算压力、相同读数的新接收事件、重复监控快照、TEST 模式隔离、跨日与大小分割、配置和工况切换、运行标识、定常区间修订、列筛选、导出取消及 Excel 工作表上限。故障用例覆盖有界队列积压、模拟 ENOSPC、实际子进程未正常退出、残缺 CSV 尾部及校验失败、SQLite 重建、移动目录和备份中断。旧版 Recorder、保护调度和设备通信的回归测试随全套运行。Linux 最终全量测试为 172 项通过，1 项因未配置许可版 REFPROP 跳过。

在 100 ms 模拟保护调度中，分别阻塞 GUI 1、3、5 秒并注入高压、吐出温度及传感器异常。测得触发至停机为 26.87、23.58 和 38.01 ms。人工暂停 Parquet 封存工作者时，高压触发至停机为 57.76 ms，普通指令队列清空，归档后续正常完成。这些数字为当前 Linux 测试样本，不代表实机可接受延迟。

## 容量实测

60 天及 90 天数据集使用 16 测点、1 s 基准周期，设备实际合成采样间隔按通道分别为 1–4 s。128 测点用例使用 500 ms 基准周期，设备采样间隔分别为 0.5–2 s。完整数据集逐小时实际写入 Parquet 并登记入 SQLite。合成信号变化、无效样本、未产生的数据、日期变动、工况与配置版本均参与测试。容量测试保留所有合成 Parquet，单小时 CSV 物化仅用于估算长期暂存空间。

| 场景 | 原始行数 | Parquet 大小 | 文件数 | 校验及整段统计 | 进程 RSS 峰值 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 24 小时 · 正式写入器 · 16 测点 / 1 s | 718,333 | 14.1 MB | 27，含事件 | 写入总计 19.8 s，停止归档阶段 1.13 s | 153 MiB，采样值 |
| 7 天 · 128 测点 / 500 ms | 80,419,872 | 1.35 GB | 168 | 0.79 s | 430 MiB |
| 60 天 · 16 测点 / 1 s | 43,082,072 | 843 MB | 1,440 | 0.85 s | 184 MiB |
| 90 天 · 16 测点 / 1 s | 64,623,111 | 1.26 GB | 2,160 | 1.55 s | 202 MiB |

容量生成总耗时分别为 210 s、103 s 和 160 s，累计 CPU 时间为 198 s、95 s 和 145 s。统计包含实际行数、无效数据、工况、配置版本和实验数量。60 天穿越两个实验、20 个工况和 20 个配置版本，验证 251,303 条无效样本。90 天验证三个实验，基于定常区间索引查前 1,000 行耗时 0.34 s。60 天导出 3,590 条选定记录，CSV、Excel、Parquet 分别耗时 0.034 s、0.148 s、0.017 s。

生产写入器另外完整跑过 16、32、64、128 测点与 500 ms、1 s 的八种组合。每组覆盖跨日、变更配置、工况和缺测。测试采用加速投递，队列峰值 97–99 批，程序限制为 128 批。24 小时等效写入的 CSV 占 274.7 MB，Parquet 占 14.1 MB，压缩后比暂存 CSV 小约 94.9%。由于源 CSV 默认保留，两者均计入容量。

原始数字可复核。[24 小时写入](validation/phase2d-writer-24h.json) · [测点矩阵](validation/phase2d-writer-matrix.json) · [128 测点 7 天](validation/phase2d-capacity-7d-128ch.json) · [60 天](validation/phase2d-capacity-60d.json) · [90 天](validation/phase2d-capacity-90d.json)

## 实际经过时间的 Simulation 长跑

实际 Qt 应用、虚拟热泵和后台实验引擎连续运行 **3,610.002 s**。采样配置为 500 ms，完成 7,220 次后台循环。试验中切换一次工况，正常停止并验证了 194,940 条独立原始样本。暂存 CSV 65.5 MB，Parquet 5.19 MB，归档队列峰值 1 批。

| 指标 | 测量值 |
| --- | ---: |
| CPU，占单逻辑核心 | 9.60% |
| 进程 RSS，开始 / 峰值 / 末尾 | 245.08 / 351.89 / 231.50 MiB |
| 后台采样间隔，平均 / P95 / 最大 | 500.00 / 500.11 / 508.87 ms |
| 保护循环间隔，平均 / P95 / 最大 | 500.00 / 500.59 / 519.73 ms |
| 控制循环间隔，平均 / P95 / 最大 | 500.00 / 500.59 / 519.92 ms |
| GUI 心跳额外延迟，平均 / P95 / 最大 | 1.08 / 6.52 / 179.67 ms |
| 兼容 CSV 批次写入，平均 / P95 / 最大 | 0.47 / 0.98 / 11.54 ms |

CPU 和 GUI 心跳统计覆盖全程。采样、控制、保护和 CSV 指标采用诊断模块最近 600 个有效观测。与容量测试和模拟 TCP 试验共享计算机，RSS 曾短时上升，试验末尾回落。这组数据为 Simulation 模式下的软件长跑证据。[完整诊断数据](validation/phase2d-simulation-endurance.json)

## 模拟 LR8450 连续采集

64 频道的第二轮 Qt + 模拟 TCP 试验按 3,610 s 定时运行，记录 7,220 个完整的 64 项兼容 CSV 帧。封存的 8 个分块包含 919,211 条独立的有效原始接收记录，每条都有 PC 接收时间。另外归档了 64 个 `device_timeout` 无效状态，兼容 CSV 中对应 64 个无效观测。基准的零无效读数判定未通过。长跑留存数据的分块和样本 ID 核对通过。首轮也到达结束点，但原基准在断言失败前没有写出诊断报告。

第二轮 CPU 时间为约 644 s，RSS 采样峰值约 269 MiB。423.6 MB 暂存 CSV 压缩为 27.2 MB Parquet。并行容量测试及同进程 TCP 模拟服务器都可能影响该次 CPU 和通信时间。32 频道的独立短测验证 1,024 条原始接收记录全部有效。[64 频道长跑留存数据核对](validation/phase2d-tcp-64ch-endurance.json) · [32 频道短测](validation/phase2d-tcp-32ch-smoke.json)

## 容量边界

128 测点、500 ms 基准混合采样在 7 天完成全量验证。按该数据的 1.35 GB / 7 天推算，60 天 Parquet 约 11.6 GB，另有约 250 GB 源 CSV。当前 Cloud 数据卷总容量 7.9 GiB，无法执行这一密度的 60 天全量测试。16 测点完成 60 天和 90 天全量压缩数据验收。60 / 90 天仍需在实际记录主机上根据测点数量、间接采样率、CSV 和备份保留方案规划磁盘。

## 可复现命令

```bash
export PYTHONPATH=src
python scripts/benchmark-phase2d.py /path/to/synthetic-archive /tmp/phase2d-60.json
python scripts/benchmark-phase2d.py /path/to/synthetic-128 /tmp/phase2d-128.json --days 7 --channels 128 --period 500
python scripts/benchmark-phase2d.py /path/to/synthetic-90 /tmp/phase2d-90.json --days 90
python scripts/benchmark-phase2d-write.py /tmp/phase2d-24h.json --seconds 86400 --channels 16 --period 1000 --rotation-seconds 3600 --rotation-mib 128
QT_QPA_PLATFORM=offscreen python scripts/phase2d-gui-acceptance.py --seconds 3610 --report /tmp/phase2d-simulation.json
QT_QPA_PLATFORM=offscreen python scripts/benchmark-phase2.py --archive --seconds 3610 --channels 64 --output /tmp/phase2d-logger.json
```

## Windows 离线发布与桌面验收

Windows x64 CI 已构建离线 ZIP 与 Inno Setup EXE。禁用外部网络后，使用外部 TCP 探针确认隔离，分别重新验证安装、Qt 启动、SQLite / DuckDB / Parquet 写读和升级文件校验。EXE 启动时环境 PATH 不含已安装的 Python。Windows 回归测试中修复了模拟 Logger 断言读取了尚未应用的接收快照的竞态。测试等待运行缓存应用该样本后再核对，采集与保护参数无需调整。[Windows 构建与安装包](https://github.com/DUPENGCHENG812/hp/actions/runs/48702104333)

在 1366×768 和 1920×1080、96 逻辑 DPI、100% 显示缩放下启动实际 Qt 应用。截图覆盖项目历史、定常区间、查询、历史趋势和备份，数据均来自 Simulation。[GUI 截图](screenshots/README.md)

## 尚待实际环境确认

实际 Logger 和其他现场设备、公司 NAS、许可版 REFPROP、Windows 公司电脑及物理断电下的设备和文件系统行为需要现场验证。Logger 未提供设备测量时间时仅保留 PC 接收时间。已归档公式重算使用直接测点的精确时标匹配；嵌套公式及异步 REFPROP 自定义状态点的完整离线重放尚未实现。实验软件仍保留 Hardware 仅监测及记录的控制限制。
