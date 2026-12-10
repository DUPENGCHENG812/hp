# 自動制御与 Windows 发布

## 自动控制操作

1. 打开「制御 → 自動制御設定」。界面提供 JSON 模板，待定数值显示为 `null`。填写已批准的模拟参数，点击「検証して保存・適用」。设置保存至运行目录的 `automatic-control.json`，可从文件导入或导出。
2. `startup` 配置初始目标、启动时长及两个输出变化速率。`switch` 可用 `elapsed` 或 `targets_reached`，后者同时等待两个 FF 输出抵达目标。程序提供可注入的 FF 函数接口与系数数组。
3. `loops.compressor` 的 `target` 为 SA 温度 K，`loops.eev` 的 `target` 为 SH 温差 K。分别填写 PI 或 PID、增益、周期秒、输出上下限、单位每秒的变化率以及控制方向。方向 `1` 表示测量低于目标时增加输出，`-1` 表示相反。制冷与制热条件下的方向应根据实际响应分别确认并保存为相应配置。
4. `warning` 与 `limit` 分别配置预警和运行限制。高压使用 Pa，排气温度使用 K。配置必须满足预警 < 限制 < 固定停止上限。固定上限是 10.5 MPa 和 130 °C，原项目中更严格的模拟保护设置继续生效。
5. 启动模拟会话并选择自动控制，点击「模擬起動」。控制经过 Standby、Pre-check、Startup FF、Running FB 和 Shutdown。故障进入 Fault，复位需要有效测量、保护解除和人工确认。SH 缺失时无法完成 FF→FB 切换。常规模拟的 SH 取自演算结果，依赖可用的物性计算。
6. 在「テストモード」中用回路测点覆盖 SA、高压、低压和排气温度。SH 可使用演算结果或直接输入测试值。点击「自動制御テスト開始」查看理论指令、当前状态及保护结果。真实仪表采集和生产设备输出走独立路径。自动控制的执行输出目前接到模拟设备。

在线修改参数时，若新边界排除当前输出，程序会拒绝应用。FB 修改后重新根据当前输出初始化积分。保护限制期间，自动输出不向上增加。禁止超出现场批准的设备范围。主板保护和独立硬件保护仍由原系统承担。

## 记录与趋势

实验目录中的 `control_data.csv` 保存模式、状态、保护等级和原因，以及目标、实际值、偏差、P/I/D、计算输出和最终指令。理论测试数据不写入正常实验。原测点 Excel 横表仍从原记录数据生成；控制数据在 CSV 归档导出中同时提供。

实时趋势可选择 `auto_*` 数值和控制状态码。模式码按 manual、automatic 从 0 排列。状态码按 Standby、Pre-check、Startup FF、Running FB、Shutdown、Fault 从 0 排列。保护码按 clear、warning、limit、stop 从 0 排列，文本原因见控制 CSV 和应用日志。控制 CSV 的历史趋势回放尚未接入。

## 构建 Windows 安装包

在 64 位 Windows 安装 Python 3.12 和 Inno Setup 6，在项目根目录运行：

```powershell
.\scripts\build-windows.ps1
```

脚本创建独立构建环境，运行测试，生成 `dist/ThermLab/ThermLab.exe`（PyInstaller onedir），再生成 `dist/installer/ThermLab_Setup.exe`。构建使用 `pyproject.toml` 中的软件版本。公司使用代理或镜像时，构建电脑需要能安装依赖。开发用 BAT 入口仍可用。

安装目录为当前用户的 `%LOCALAPPDATA%\Programs\ThermLab`。配置、日志和默认记录位于 `%LOCALAPPDATA%\ThermLab\runtime`。从开发版迁移时，先退出应用，再把原 `runtime` 复制到该位置。若原配置使用绝对实验数据路径，按现场配置保留其原目录。后续安装更新使用同一安装标识和相同的数据路径。

LR8450 LAN 通过网络通信。REFPROP DLL 和授权安装需在目标电脑单独配置。现场 P 板串口和功率计所需驱动待确认，GP-IB 驱动未纳入本安装脚本。在无 Python 的 Windows 上验收安装、启动、快捷方式、Excel 导出、升级保留数据和卸载，并用现场设备核对网络配置。当前 Linux 工作区没有生成或运行 Windows 安装包。
