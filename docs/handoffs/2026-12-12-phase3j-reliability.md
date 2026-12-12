# Phase 3J 指令仲裁及记录可靠性交接

## 任务与进度

用户委托 Codex 在 main 的 8a20ef1 基线上修复独立审查问题。本次提交待独立复核。仅覆盖模拟服务、对话框和回归测试。无协议、真实控制、数据格式或发布流程变更。

## 验收与证据

在 Linux、Python 3.12、隔离环境项目测试依赖、QT_QPA_PLATFORM=offscreen 下，先跑原有停止与隔离用例，两项通过。随后在未改源码时运行新增的 python -m pytest -q tests/test_bench.py -k priority，六项均失败。

| 场景 | 基线 | 修复后 |
|---|---|---|
| 第 129 条停止 | 首批已启动 | 首批及排空后均停止 |
| 2048 条满载 | 拒收停止，排空后继续运行 | 接收停止，首批已停止 |
| TIMEOUT 与停止 | 故障为 NONE | 保留 TIMEOUT 与计数 |
| 同轮开始并结束记录 | recording | 无活动记录 |
| session.json 关闭异常 | stopped 且无错误 | failed，报告文件及操作 |
| flush 异常 | 错误更新最近成功会话 | failed，不更新成功会话，允许下一次记录 |

## 修改与复核重点

- src/hp_atp/bench/service.py 将停止按设备、操作合并，逐条调度前检查。停止使尚未执行的同设备控制失效。故障和明确复位保持提交顺序。stop_all 停止两台模拟风扇和连续读取，记录独立。正在执行的同步文件操作无法被抢占。
- 记录开始按独立版本校验。创建期间取消会完成文件清理，可能保留已创建的目录。逐文件尝试 flush 和 close，失败信息保留至下一次开始。worker 负责退出清理。
- src/hp_atp/gui/device_bench.py 使用已有控件显示提交失败和异步拒绝。退出超时提示用户，避免调用线程与 worker 同时关闭文件。
- tests/test_bench.py 新增 12 项，含屏障同步的双设备请求、批内插入停止、故障复位、快速启停、创建中取消、文件失败恢复及窗口退出。沿用 models.py 的状态模型。
- python -m pytest -q 全量回归 277 通过，1 项因缺少授权 REFPROP 跳过。全仓 Ruff 仍有 93 项既有问题，基线 95 项。四个重点文件检查通过。
- 全量后收紧记录状态同步并修正模拟 P 板拒绝信息归属，执行 python -m pytest -q tests/test_bench.py -k 'record or priority or pboard or submission_rejection or simultaneous or stop_reset or preempts or close'，22 通过。

## 下一步

独立审查时优先重跑上述用例，检查停机边界及关闭异常报告。Windows 打包等待审查决定。未执行实机验证、历史压力测试、90 天容量测试或发布。参见 docs/phase3j-audit.md。
