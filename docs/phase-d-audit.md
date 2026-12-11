# Phase D 现状审查及实施计划

基线为 GitHub main `e8a6ded29217c0bc8d22c6e6fdc0f31e20aa2395`。该提交的 Windows packages 运行在审查时仍在执行。Phase 2D 记录了此前断网验证通过的 Windows x64 构建，包括 Qt 启动、SQLite、Parquet、DuckDB 写读和升级文件校验。[历史构建](https://github.com/DUPENGCHENG812/hp/actions/runs/48702104333) · [基线构建](https://github.com/DUPENGCHENG812/hp/actions/runs/48727710203)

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
