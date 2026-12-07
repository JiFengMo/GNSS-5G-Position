# 接入离线基线、首轮实机验收与 SRS 测时

## 接入离线基线

基线复用带独立编码向量的 n78 合成用例。下行回放从 SFN 1023 搜 SSB，在 SFN 0 验证 SI-RNTI DCI 与 SIB1 RV2 的完整传输块。UPER 解码后应得到 SFN 1、slot 19、symbol 0/4/8 的三个 RO，每个从 CRB 0 开始、占 12 RB。首个 RO 的独立上行 IQ 用前导码 7，名义起点为样本 384224，注入 37 样本延迟。RAR 在 SFN 2 的 slot 2 验证 RA-RNTI `0x010b`、RAPID 7、TA 593、UL grant `0x04123699` 和 TC-RNTI `0x4601`。

```sh
cmake --preset all-offline
cmake --build --preset all-offline
ctest --preset all-offline --output-on-failure
python3 src/5G/tests/run_access_baseline.py \
  --replay build/all-offline/src/5G/replay_toa_iq \
  --rar-phy build/all-offline/src/5G/replay_rar_iq \
  --out log/access-baseline --trials 8 --seed 20261204 --read-samples 4096
```

运行基线需要 Python 3.10+、NumPy 和 `pycrate==0.7.11`。采样率固定 15.36 MS/s。SNR 以加扰动前的非零 IQ 样本平均功率和整段复白噪声功率定义，DL 和 UL 分别加噪。两径的回波相位为 0.8 rad。样本缺口用例从 IQ 删除 3 个样本，并在块索引保留实际跃变的样本计数。

| 用例 | AWGN | 下行总频偏 | 回波延迟 / 相对幅度 |
| --- | ---: | ---: | --- |
| nominal | — | +2.4 kHz | — |
| awgn | 20 dB | +2.4 kHz | — |
| cfo | — | +6.2 kHz | — |
| two_path | — | +2.4 kHz | 8 样本 / 0.32 |
| combined | 14 dB | −5.8 kHz | 10 样本 / 0.32 |
| low_snr | 4 dB | +2.4 kHz | — |
| sample_gap | — | +2.4 kHz | — |

Msg1 的名义注入频偏为 +2.35 kHz，频偏用例对 DL 和 UL 叠加相同的增量。回放的 Msg1 验证容差为 1 样本和 300 Hz。合成下行的 RAR 编码和调度预先设定。基线在 Msg1 检测通过后，根据当轮 RO 和 Msg1 元数据计算监听窗，再从下行 IQ 解码 RAR。

运行目录保存 `summary.json`、各轮标准输出与错误日志、RO/Msg1/RAR 的 JSON，以及每类第 0 轮的 IQ 和索引。JSON 记录二进制与原始合成向量的 SHA-256、软件版本、种子、子命令、每级通过数/到达数和总试验数。未到达的级记为 `skipped`。PSS/SSS 通过表示搜索产出候选，正确小区、SFN 及 MIB 在 PBCH 级单独核对。计时按每轮累计后汇总中位数与 P95。Linux 的 C stage 时间是该段进程 CPU 时间，子命令的墙钟时间含进程启动和读写。GF(2) 的调用次数与通过完整奇偶校验和 CRC16 的次数独立记录。名义链路必须通过，缺口必须在 PSS 前拒绝。噪声、频偏和双径用例用于观察余量。

要对保留的单轮输入复跑，可使用同轮保存的 `rar.plan.txt` 直接启动 C RAR 接收机。

```sh
trial=log/access-baseline/nominal/00
NR_REPLAY_PROFILE=1 build/all-offline/src/5G/replay_toa_iq \
  "$trial/capture.c16" --sib1 --read-samples 4096
NR_REPLAY_PROFILE=1 build/all-offline/src/5G/replay_rar_iq \
  "$trial/capture.c16" < "$trial/rar.plan.txt"
```

### 2026-12-04 离线结果

WSL Ubuntu、GCC 13.3.0、Release、Python 3.12.3、NumPy 1.26.4 和 pycrate 0.7.11。固定种子执行 7 组，每组 8 轮。

| 用例 | PBCH/MIB 正确 | SIB1 正确 | RAR 匹配 | SIB1 GF(2) 恢复/尝试 |
| --- | ---: | ---: | ---: | ---: |
| nominal | 8/8 | 8/8 | 8/8 | 8/8 |
| awgn | 8/8 | 8/8 | 8/8 | 8/8 |
| cfo | 8/8 | 8/8 | 8/8 | 8/8 |
| two_path | 8/8 | 8/8 | 8/8 | 8/8 |
| combined | 8/8 | 8/8 | 8/8 | 8/8 |
| low_snr | 5/8 | 4/8 | 4/8 | 4/5 |
| sample_gap | 未到达 | 未到达 | 未到达 | 0/0 |

三样本缺口 8/8 在 PSS 前拒绝。这里的 SIB1 和 RAR 栏用全部 8 轮作分母，4 dB 下 SIB1 的条件通过率为 4/5。44 个匹配的 RAR 传输块均由 min-sum 通过。名义用例的阶段 CPU 中位数约为 PSS 106 ms、SSS 74 ms、PBCH 14 ms、SIB1 PDSCH 40 ms。4 dB 的失败轮次中，PBCH 多假设重试累计最高接近一分钟，日志记录每批 16 个候选的 CRC 失败。当前最值得优先检查的是弱候选如何进入 PBCH 重试，并用这组用例同时比较耗时与正确 PBCH 的通过数。

### 2026-12-05 PBCH 长尾复测

使用上表相同的 56 轮和种子，在 WSL Ubuntu、GCC 13.3.0 Release 下对照。通过 `NR_PBCH_PROFILE=1` 记录候选网格、DMRS 打分与排序、int16 Polar 快速译码和 CA-SCL 回退的 CPU 时间、调用次数。整体 PBCH 阶段时间来自回放记录。最慢用例是 4 dB 第 04 轮的盲搜。原实现在累计 3696 次候选网格尝试中对每个子载波直接做 DFT，重复计算同一时域样本的频偏补偿。

| 4 dB 第 04 轮 | 修改前 CPU 时间 | 修改后 CPU 时间 | 前后调用次数 |
| --- | ---: | ---: | ---: |
| 候选网格 | 56.005 s | 195.3 ms | 3696 |
| DMRS 打分与排序 | 78.2 ms | 37.9 ms | 29568 |
| Polar int16 | 7.7 ms | 4.4 ms | 187 |
| Polar CA-SCL | 2.722 s | 180.8 ms | 187 |
| PBCH 阶段合计 | 61.665 s | 437.1 ms | 11 |

候选网格占该轮原 PBCH 时间约 91%。现在对 2 的幂点数使用 FFT。先按原时窗的相位约定做时域频偏和分数子载波平移，再取 240 个 bin。其他点数沿用直接 DFT。CA-SCL 改用按路径连续存储和两组缓冲区，每次分叉只复制保留路径。候选搜索仍按原范围和顺序执行，列表大小仍为 8，CRC 检查和 LLR 运算沿用原逻辑。路径度量和父路径相同时，以 bit 0、1 的生成顺序打破平局。

4 dB 的 8 轮中，PBCH 最长 CPU 时间从 61.7 秒降到 0.453 秒，回放最长墙钟时间从 63.0 秒降到 0.923 秒。通过的 PBCH/MIB 仍为同样的 5 轮，4 轮解到 SIB1 并匹配 RAR。全部 56 轮的各阶段通过结果和通过记录中的 MIB、时序、DCI、SIB1 载荷和 RAR 载荷一致。另以 1024 组固定软比特输入对照 Polar 译码，前后均有 366 组进入 CA-SCL，其中 246 组恢复出预期 MIB，120 组失败，另有 658 组通过 int16。FFT 增加了独立直接 DFT 对照，包含正负分数频移、不同符号 CP 和非 2 次幂点数。结果来自合成 IQ 与软比特。

在上面的基线命令前加 `NR_PBCH_PROFILE=1`，用新的 `--out` 目录保存 `pbch_perf` 日志。本次原始日志和二进制 SHA-256 在 `log/pbch-profile-before-2026-12-05` 和 `log/pbch-profile-final-2026-12-05`，软比特对照输出在 `log/pbch-llr-weak-before-2026-12-05.log` 和 `log/pbch-llr-weak-final-2026-12-05.log`。

最慢轮次的 IQ 及索引另存在 `log/pbch-tail-fixture-2026-12-05`。固定种子 `[20261204, 5, 4]` 生成的 `capture.c16` 的 SHA-256 为 `1358a214de83e5d9c19e45995942f9a81d7de8d0e3a550c4baa973ea9a85e34f`。单轮复放的预期结果为 PBCH 失败、退出码 4。

```sh
NR_PBCH_PROFILE=1 NR_REPLAY_PROFILE=1 build/all-offline/src/5G/replay_toa_iq \
  log/pbch-tail-fixture-2026-12-05/capture.c16 --sib1 --read-samples 4096
```

## 首轮实机验收

只有用户明确确认设备已到手并授权本次实验，才开始实采或射频收发。首轮可使用受控测试 gNB。每次保留原始 IQ、伴随文件、配置、控制台日志、gNB 日志、设备/软件版本、设备时钟与触发设置。现有采集默认配置为 n1，n78 的中心频率、实际采样带宽、SCS、SSB 周期、频偏配置和采样率从实际 gNB 参数复核。确认 SSB、CORESET0 与待测 PDSCH 资源均落入采样带，且 SIB1 显式 RA SearchSpace、TDD 与 PRACH 在回放支持范围内。

| 顺序 | 核对内容 | 保存的证据和通过条件 |
| --- | --- | --- |
| 1. 样本连续性 | 核对实际采样率、采样时长、首样本硬件计数、各块长度与文件偏移 | 保留 `capture.json`、`capture.c16`、`capture.meta.txt`、`blocks.csv`、配置与采集日志。采集状态 complete，目标样本数及字节数一致，回放输出 `continuity=verified complete=yes`。有缺口时保留失败输入，修正采集再进下一步。 |
| 2. SIB1 | 核对 PCI、SSB index、SFN、MIB、CORESET0/SearchSpace0 和 SI-RNTI 调度 | 保存 `replay_toa_iq --sib1` 输出与 UPER JSON。DCI 和 TB CRC 通过，SIB1 内配置与 gNB 当次快照一致。记录 RV、译码迭代和 GF(2) 计数。 |
| 3. RO 对齐 | 从实际 SIB1 选对应 SSB 的 RO，以 PBCH 帧起点把 SFN/slot/symbol 映射到样本 | 保存 `decode_sib1_rach.py --ro` JSON、样本锚点及 gNB 调度记录。匹配 SFN、slot、symbol、频域机会、Point A、CRB、前导码范围和 TDD 上行时段。合成用例的固定 SFN 和频域 bin 只用于离线。 |
| 4. Msg1 / RAR | 由实际发端在选定 RO 发 Msg1，核对 gNB 检出的前导码和下发的 RAR | 保存发端实际时间/RO、前导码、UL 观测或 gNB PRACH 日志，以及覆盖整个 RAR 窗的连续 DL IQ。核对 RA-RNTI DCI、RAR TB CRC、RAPID、TA、UL grant 和 TC-RNTI。项目内 Msg1 当前提供离线波形生成与检测。现场该步需要可控的实际发端与 gNB，并先对齐可回放的时间坐标和 JSON 字段。 |

第 4 步若 UL 和 DL 在不同设备上记录，需要共同硬件时间映射或有证据的样本坐标转换。当前 RAR 回放要求 SIB1 和下行 IQ 使用同一文件坐标，并检查 Msg1 的名义 RO 样本。单设备的索引连续性只佐证本机采样流。硬件配置和输出字段见 [原始 IQ 采集](raw_iq_capture.md)。

## 三接收点 SRS 测时

固定资源用 30 kHz SCS、30.72 MS/s、1024 点 FFT、正常 CP、单端口 1000、单符号 13、`C_SRS=14`、`B_SRS=0`、52 RB、comb-2、偏移和循环移位均为 0、sequence ID 84、无跳频。312 个导频的 RB 频宽为 18.72 MHz。复数路径增益与分数时延在已知 OFDM 窗内生成，接收端解扩后在已知的 0–64 样本窗口做 32 倍 CIR 插值，对比最强峰和达到最强峰幅度 30% 且超过噪声门限的最早局部峰。Comb-2 的时延模糊周期为 512 样本，搜索窗由已知符号时间给定。 [TS 38.211 V17.10.0 §5.2.2、§6.4.1.4.2–3](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf#page=87)

```sh
mkdir -p log
python3 src/5G/tools/srs_toa_sim.py --trials 128 --seed 20261204 --out log/srs-toa.json
ctest --preset all-offline -R '^nr_srs_toa_sim$' --output-on-failure
```

定义 TDoA 为 TRP1 或 TRP2 减 TRP0 的到达时间。真实传播时延取 14.25、22.7、19.2 样本。带时钟偏差的场景加入 +0.5、+2.75、−1.5 样本。校准用独立的 30 dB、等传播时延单径观测来估计本轮接收机间差值。带噪测试信号的 SNR 为每个已占 RE 相对于单位增益的 18 dB。每组 128 轮、每轮两对接收点均给出有效估计。

| 场景 | 未校准最早峰 RMSE | 校准后最早峰 RMSE / P95 绝对误差 | 校准后最强峰 RMSE |
| --- | ---: | ---: | ---: |
| 理想单径 | <0.001 ns | <0.001 ns / <0.001 ns | <0.001 ns |
| AWGN + 时钟偏差 | 69.29 ns | 0.22 ns / 0.43 ns | 0.22 ns |
| 可分辨强回波 + AWGN + 时钟偏差 | 70.57 ns | 1.33 ns / 1.80 ns | 83.64 ns |
| 近邻强回波 + AWGN + 时钟偏差 | 67.83 ns | 17.81 ns / 22.24 ns | 17.81 ns |

1 m 路径差约对应 3.34 ns 的端到端差分测时误差。若以此作为目标，共用频率参考和时间触发用于约束设备时钟。再用分路送入同一参考信号，测量各接收链与电缆的差分固定延迟、测量不确定度和重复性。对齐后分时复测校准残差，把时钟漂移、接收链校准误差和信道估计误差分配进同一预算。近邻强回波组在校准后仍约有 5.34 m 的路径差 RMSE，后续应把近邻多径单独列入验收。仿真目前只建模单符号静态时偏、AWGN 和固定复增益路径，下一次实机验收还需观察时漂和射频链群时延。UL-TDOA 的规范流程由多个 TRP 测量 SRS RTOA，本文测的是其中的相对测时环节。 [TS 38.305 V17.8.0 §8.13](https://www.etsi.org/deliver/etsi_ts/138300_138399/138305/17.08.00_60/ts_138305v170800p.pdf#page=116)
