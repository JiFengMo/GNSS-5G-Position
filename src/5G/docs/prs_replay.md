# 20 MHz 下行 PRS 离线回放与同帧时延差

## 用合成 IQ 复现

需要 Python 3.10 及以上版本和 NumPy。本轮在 Windows 使用 Python 3.11.9、NumPy 2.4.6 验证。在工程根目录执行以下命令。Windows 可将 `python` 换成 `py -3`，Linux 可使用 `python3`。

```sh
python -B src/5G/tools/prs20/replay_demo.py --out log/prs-demo
```

在浏览器打开 `log/prs-demo/index.html`。再次运行请换用新目录。示例只在内存中生成合成 IQ 和模拟 SSB 时标，没有射频操作、设备连接或历史录波依赖。页面显示预计算结果，切换方法时保留当前窗口。

六个计划窗从 SFN 1022 跨到 0。第一窗 SSB 在录波前，第三窗缺 SSB，第五窗没有 PRS 能量。逐帧、首锚向前、首锚加回溯分别检出 3、4、5 个 PRS，三种方法均有 3 个同帧有效配对。点击第一窗对照未搜索和回溯检出，再检查第五窗的拒绝原因。

## 接入已核验的离线数据

- [检测器](../tools/prs20/estimate.py)接收 30.72 MS/s 的小端 sc16 数组，形状为 `[复样点数, 2]`，支持 24 和 48 RB。传入每个计划窗的 `sfn`、`ssb_sample`（缺失用 `None`）和 `tx_prs_cp_tick`。调用方负责核验时钟、连续性、调度及同轮数据来源。
- [48 RB 对比](../tools/prs20/power_metrics.py)的 `analyze_methods` 以相同 IQ 和实测计划运行两种基线，传入 `backfill=True` 增加第三种方法。默认按诊断处理。[配对与导出](../tools/prs20/paired_delay.py)只使用同一会话的 SSB 观测。参照[完整示例](../tools/prs20/replay_demo.py)生成 `summary.json`、逐窗 CSV、负对照和 `paired-delay.json`。
- [逐窗查看器](../tools/prs20/replay_view.py)可用 `python -B src/5G/tools/prs20/replay_view.py log/prs-demo --out log/prs-view.html` 单独生成页面。支持按顺序传多个结果目录。实录页面含会话号和逐窗数据，仅供本地使用。

## 三种窗口生成方法

| 方法 | 如何使用 SSB | 等待与限制 |
|---|---|---|
| `per-frame` | 由同帧实际 SSB 定位 PRS | 无对应 SSB 时跳过 |
| `first-anchor` | 从首个实际 SSB 按 20 ms 周期向前预测 | 此前的窗口保持未搜索 |
| `first-anchor-backfill` | 从首个实际 SSB 向两侧推算，逐个检查完整 PRS 窗 | 早期窗口须等到之后的 SSB，依赖已保存的 IQ |

回溯先校验发送 tick 连续性和偶数 SFN 的 1024 回绕。以首个 SSB 的实测文件位置为基准，加 48,272 点和目标 PRS 相对锚点 PRS 的有符号发送 tick 差。每周期 614,400 点。虚拟 SSB 可在文件起点之前，实际 SSB 样点必须在文件内。只有 4,384 点 PRS 完整落入文件时才搜索。没有任何锚点时保持 `no_ssb`，不从 PRS 峰自行建锚。

新报告分别记录实测的 `ssb_sample`、推算的 `predicted_ssb_sample` 和搜索起点 `predicted_file_sample`。共用原检测器，搜索 ±16 点，相干度至少 0.10，主峰比大于 2，保护区 4 点。时延按两端实际速率换算，保留短路径门限、错 ID 和错时刻对照。各方法按首个有效窗单独置零，回溯可能改变零点。跨方法比较同窗时使用 `raw_ns`。

## 2026-12-18 录波的离线结果

每档一份 2 秒的录波，48 RB、q=184。每份 938 块、251 个 PRS 发送标记，录波内计划 100 窗。表内按检出 / 搜索 / 计划展示，标准差仅计通过窗。

| TX / RX 增益 | 逐帧 SSB | 首锚向前 | 首锚加回溯 | 回溯模式时延标准差 | 同帧配对数 | 同帧差值中位数 |
|---|---|---|---|---:|---:|---:|
| 60 / 20 dB | 22 / 97 / 100 | 23 / 100 / 100 | 23 / 100 / 100 | 3.114 ns | 22 | 0.690 ns |
| 70 / 20 dB | 99 / 99 / 100 | 99 / 99 / 100 | 100 / 100 / 100 | 1.094 ns | 99 | 1.274 ns |

70/20 的 SFN 304 对应 SSB 推算位置为 −44,812，PRS 从 +3,460 开始。收到 SFN 306 的 SSB 后回溯，相干度 0.5531。原正式结果仍为 99/100、1.100 ns。60/20 的首锚向前法已经覆盖全部 100 窗，另外 77 窗因相干度低被拒绝。两份录波在回溯模式下各搜索 100 个错 ID 窗和 100 个错时刻窗，均无检出。

同帧诊断按会话、SFN 和发送 tick 关联实测 SSB，仅在 PRS 也通过时计算 `PRS raw_ns − SSB raw_delay_ns`，对逐对差值求中位数。70/20 补出的首窗缺少同帧 SSB，因此只有 99 对。两档有效样本数不同，增益和启动会话同时变化。此结果可用于定位共同偏移的线索，不能把变化归因于重启或增益，也不用于自动校正。后续应固定增益独立重启多轮，分别比较两种时延的中位数及同帧差值。

## 验证范围

上述录波结果来自本地归档。回放核对原始 IQ 与配置哈希、PPS 会话、采样连续性、发送标记和设备退出记录。SSB 使用已保存的解码日志重新配对，PRS 由 IQ 重算。原两种方法的四份报告与历史文件逐字节一致。公开仓库保留算法与合成测试，现场控制、专用归档核验程序和原始资料留在本机。完整实验环境可查 `log/lab-control-prs/replay-20261218/README.md` 中的回放命令。

在工程根目录运行以下两组离线检查。第一组覆盖复用的序列生成器和 15.36 MS/s 估计器，第二组覆盖 20 MHz 检测、回溯边界、负对照、配对和报告。

```sh
python -B src/5G/tests/test_prs_offline.py
cd src/5G/tools/prs20
python -B -m unittest -v test_estimate test_power_metrics test_paired_delay test_replay_demo
```
