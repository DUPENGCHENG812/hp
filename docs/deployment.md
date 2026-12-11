# Windows x64 安装、更新与维护

## 实验电脑

从获批的发布位置取得 `ThermoLab_Setup_vX.Y.Z_x64.exe`，与发布附件中的 `SHA256SUMS.txt` 比较摘要，然后启动安装程序。安装器运行于当前用户权限下，创建开始菜单图标，并提供桌面图标选项。双击快捷方式运行 Launcher。PyInstaller 应用带所需 Python、Qt 和运行依赖。许可版 REFPROP 由实验室单独配置，可在软件的物性与启动检查页面确认状态。

关闭 ThermoLab 后可从 Windows「已安装的应用」卸载。程序目录默认在 `%LOCALAPPDATA%\Programs\ThermLab`，设置、日志和默认实验数据沿用 `%LOCALAPPDATA%\ThermLab\runtime`。自定义实验数据及 OneDrive 仍使用原路径。安装时请为程序选择专用目录，配置、日志、备份及实验数据应放在安装目录外。卸载会移除安装器登记的程序文件、快捷方式和版本指针，离线更新动态生成的程序缓存可能保留。

首次安装、修复、Python 版本或锁文件变化、协议或数据结构变化时，使用完整安装器。升级前结束实验和控制，等待写入、归档及备份结束，确认设备已安全停机，退出程序并备份配置及实验存储。Launcher 正在运行时 Inno Setup 的应用互斥锁会阻止安装和卸载。

## 更新和回退

在「設定 → バージョン管理」选择可信的 `ThermoLab_Update_vX.Y.Z_x64.zip`，依次点击「互換性チェック」「更新を実行」。可从 USB 或获批共享目录导入，文件须保持可读直至应用重新打开。更新前的软件窗口会显示校验状态。确认后 Launcher 等待应用正常退出，在独立目录中解包并运行健康检查，随后启动所选版本。在「更新履歴」查看结果。

「以前のバージョンに戻す」使用可用的上一程序目录。配置、SQLite、Parquet 和其他实验数据继续使用当前文件。兼容性或健康检查失败时保留当前版本。实机安全状态无法从本软件验证时，界面会禁止应用内维护。安装版一旦进入过 Hardware 模式，会保存这个状态并跨重启保留。实验室确认设备安全后，可按现场流程执行完整安装。

## 迁移源码运行环境

1. 结束源码版记录，确保归档完成并退出。备份原 `runtime` 和独立数据目录。
2. 在首次启动 EXE 主界面前安装程序。在 PowerShell 运行下方命令。

   ```powershell
   & "$env:LOCALAPPDATA\Programs\ThermLab\Launcher.exe" --import-runtime 'D:\旧版本\runtime'
   ```

   自定义安装位置时使用对应 Launcher 的完整路径。导入仅允许目标 runtime 尚未存在的安装。原目录保留，用于独立恢复。旧版设置如果需要迁移，导入先备份旧结构，再原子发布新 runtime。
3. 检查设备连接、传感器、风量公式、回路图、控制与保护设置，并确认目录与历史记录。历史设置指向外部绝对路径时沿用原路径。相对路径从安装版的用户目录解析，旧项目中位于 `runtime` 外的相对数据路径需先调整为绝对路径。迁移后避免让两个程序同时写入同一存储。

## 开发和部署验证

开发机用 Windows x64 Python 3.12。在可访问批准镜像的机器上运行 `scripts\prepare-offline.bat`。将生成的 `ThermoLab_Offline_vX.Y.Z.zip` 完整解压到目标开发机，使用 `scripts\setup-offline.bat` 验证 wheel 清单后本地安装，再用 `scripts\run.bat` 启动。GitHub 的 Source code ZIP 需要从联网环境准备 wheel。实验用户应使用 EXE。

Windows packages 支持手动构建和 Tag 发布。正式发布由项目负责人确认版本后启动。构建验证 Git SHA、版本和 Tag，复用依赖缓存，执行完整回归及断网安装测试。普通提交运行独立的轻量检查。现场验收包含公司 Windows 镜像上的标准用户、无 Python 安装、许可版 REFPROP、真实 Logger、企业 OneDrive 同步和 90 天容量验证。
