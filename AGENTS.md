# ThermoLab 工作约定

- 变更以 GitHub main 为基线。不要提交安装产物、用户 runtime、内部协议、实验数据或发布私钥。
- Windows 用户版沿用 PyInstaller 和 Inno Setup。开发环境依赖由 pyproject.toml 和 packaging/windows-py312.lock 管理。
- 版本以 pyproject.toml 为准。正式 Tag、版本号及 Release 需经项目负责人确认。
- 保留 Phase 2D 数据目录、归档格式和历史记录。对配置或数据库进行迁移前验证备份与恢复。
- Hardware 模式限监测和记录。使用 MockClient、模拟 Logger 和小型数据夹具验证控制及部署改动。
- 常规开发先跑相关测试，阶段验收使用 Windows Actions 和完整回归。容量长跑、现场设备与企业 OneDrive 按现场计划安排。
