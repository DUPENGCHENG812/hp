# Phase D 现状审查及实施计划

基线为 GitHub main `e8a6ded29217c0bc8d22c6e6fdc0f31e20aa2395`。该提交的 Windows packages 运行在审查时仍在执行，随后取消。Phase 2D 记录了此前断网验证通过的 Windows x64 构建，包括 Qt 启动、SQLite、Parquet、DuckDB 写读和升级文件校验。[历史构建](https://github.com/DUPENGCHENG812/hp/actions/runs/48702104333) · [基线构建](https://github.com/DUPENGCHENG812/hp/actions/runs/48727710203)

| 功能 | 基线状态 |
| --- | --- |
| PyInstaller 与 Inno Setup | 已实现 onedir、自带 Python、用户级安装、开始菜单、可选桌面图标和卸载程序。此前测试清理了 PATH 中的 Python，普通用户及多语言路径仍需独立验证。 |
| 离线 ZIP 与安装脚本 | 已实现 Windows x64 Python 3.12 wheel 下载和本地安装。ZIP 仍要求预装 Python 和 Launcher。安装前缺少逐文件摘要核查。 |
| 依赖与完整性 | Windows 锁文件约束离线下载，产物有 SHA256SUMS。未对更新发布者验签。 |
| 程序与数据 | EXE 使用 LocalAppData 下既有 runtime，源码使用工作目录。Inno Setup 文件清单与用户数据分离。已有手动迁移说明，缺少自动验证和版本化程序切换。 |
| 版本 | pyproject 提供版本，打包时可嵌入 Git SHA。应用有硬编码版本，缺少完整构建身份和兼容性清单。 |
| CI 和发布 | Windows Actions 支持手动和 Tag 构建及断网验证，常规 main 更新也会触发高成本打包。 |
| 更新和回退 | 缺少应用目录版本管理、本地更新导入、兼容性与签名检查、部署历史和后台维护联锁。 |

先复用原安装器及 runtime 目录，然后建立版本清单和程序目录切换，接入后台维护检查，再实现本地更新、CI、设置页和 BAT 检查。以小型模拟数据做针对性验收。90 天容量、现场 Logger、企业 OneDrive 同步沿用现场验收记录。

## 实施范围

- 保留原 PyInstaller、Inno Setup、Windows 依赖锁、断网测试及默认 LocalAppData runtime。启动器新增程序目录选择，版本身份取自 pyproject、实际构建 Commit、Python 和锁文件。
- 离线更新采用完整应用目录。当前协议要求精确指定基础构建，且架构、Python、依赖锁和配置与归档结构版本均匹配。更新目录经签名、逐文件核验和隔离健康检查，再原子选择当前版本。
- 维护检查由运行线程串行执行。运行中的实验、控制、在途指令、执行器反馈异常、正在写入或封存的记录、未结束的后台归档及未知实机状态均阻止应用内更新与回退。
- SQLite、Parquet、CSV、OneDrive 与用户配置继续使用原路径。测试夹具校验现有 SQLite 与 Parquet 文件字节完整性，覆盖配置迁移失败恢复和程序更新中断后重试。
- 旧 `v0.1.0` 的未版本化 EXE 可用作完整安装器的升级基础。该版本缺少 Phase D 启动器、发布者公钥和兼容性清单。正式离线更新需等待兼容基础版本、项目确认的版本号和发布签名配置。
- 公司 Windows 镜像、系统从未安装 Python 的现场镜像、许可版 REFPROP、现场 Logger、企业 OneDrive 同步和 90 天容量仍按现场计划验收。托管 runner 的综合断网步骤清除了 Python 环境并缩减 PATH，另用临时非管理员账户验证安装、启动及卸载。

## Windows 验收记录

最终 Windows x64 验证运行 [48735989153](https://github.com/DUPENGCHENG812/hp/actions/runs/48735989153) 以 `f2096a2` 构建。在外部连接探针确认断网后完成开发 ZIP 安装、EXE 干净安装、从已发布的 Phase 2 安装器升级、多语言路径启动、数据保留与卸载。回归 201 项通过，许可版 REFPROP 跳过 1 项。Linux 回归 201 项通过，跳过同一许可版测试。

| 验证产物 | 字节数 |
| --- | ---: |
| 完整安装器 `ThermoLab_Setup_v0.1.0_x64.exe` | 75,914,196 |
| 开发者离线 ZIP `ThermoLab_Offline_v0.1.0.zip` | 139,659,304 |
| 短期密钥签名的完整应用目录测试 ZIP | 89,961,264 |

更新阶段使用本地文件与合成基础版本身份，运行真实打包 Windows 程序。此前的 [全机断网更新验证](https://github.com/DUPENGCHENG812/hp/actions/runs/48733045537) 也覆盖了完整签名更新和回退。最终运行依次核查签名、模拟健康检查失败、保留原版本、重试、成功启动和手动回退。保留同一 SQLite 与 Parquet 测试结构和用户目录。测试 ZIP 本身为一次性夹具。未创建 Tag 或正式 Release。

最终构建的非管理员验证通过。独立的 [标准用户验收](https://github.com/DUPENGCHENG812/hp/actions/runs/48734840459) 复用已验证的 EXE，在非管理员账户下确认 PATH 中找不到 Python，同时验证用户级安装、启动、卸载和数据保留。

受控运行、控制指令待处理、反馈非零或缺失、实机状态未知和 CSV/归档正在结束的联锁由模拟运行引擎测试覆盖。程序健康测试仅启动 Qt 和临时模拟数据归档。

[安装向导](screenshots/phase-d-windows-installer.png) · [版本管理](screenshots/phase-d-windows-version-management.png) · [兼容性检查](screenshots/phase-d-windows-compatibility.png) · [更新成功](screenshots/phase-d-windows-update-success.png) · [失败处理](screenshots/phase-d-windows-update-failure.png) · [回退](screenshots/phase-d-windows-rollback.png) · [记录联锁](screenshots/phase-d-windows-recording-block.png)
