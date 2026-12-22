# 20 / 40 MHz 下行 PRS 和上行 SRS 离线测时

[统一入口](../tools/nr_toa.py)在本地生成或读取 IQ，使用同一批窗口比较主峰、相位斜率和首个可分辨分量。默认 20 MHz，默认三法同时输出。命令无需重编译，不会发现设备、连接对端、配对或开流。旧 20 MHz 实机入口、历史 24 RB API 和既有回放报告仍保留。40 MHz 目前覆盖离线波形、栅格、时标、解调和测时。

## 直接运行

在工程根目录执行，需要 Python 3.10+ 与 NumPy。示例目录须未被占用。Linux 下可以用 `python3` 替换 `py -3`。

```powershell
py -3 -B src/5G/tools/nr_toa.py --signal prs --bandwidth-mhz 40 --out log/prs40-demo
py -3 -B src/5G/tools/nr_toa.py --signal srs --bandwidth-mhz 20 --out log/srs20-demo
py -3 -B src/5G/tools/nr_toa.py --signal srs --bandwidth-mhz 40 --echo-ns 40 --echo-gain 0.4 --save-iq --out log/srs40-two
py -3 -B src/5G/tools/nr_toa.py --signal srs --bandwidth-mhz 40 --input log/srs40-two --group 5 --method first --out log/srs40-grouped
```

| 参数 | 含义 |
|---|---|
| `--signal prs` 或 `srs` | 下行四符号或上行单符号 |
| `--bandwidth-mhz 20` 或 `40` | 自动切换 48 或 104 RB、采样率、CP、FFT、频率栅格与时标 |
| `--method all`、`peak`、`phase`、`first` | 指定汇总与逐窗导出的方法。默认 all。phase 和 first 共用解扩与诊断，原检测器仍做准入 |
| `--group 1` 或 `5` | SRS 单窗或每五个周期合并，后者输出间隔 100 ms，时间取中间时机 |
| `--backfill` | PRS 使用首个实测 SSB 向前和向后推算。首窗之前的补检依赖后续锚点 |
| `--delay-ns`、`--noise`、`--seed` | 仅用于仿真，默认单径 5683 ns、每个 I/Q 分量噪声标准差 128、种子 20261219 |
| `--echo-ns`、`--echo-gain`、`--echo-phase` | 仅用于仿真，反射径额外时延、相对电压幅度、相位角（度）。默认无反射，提供时延后默认幅度 0.4、同相 |
| `--save-iq` | 将合成的两秒 sc16 写入新目录，20 / 40 MHz 分别为 245,760,000 / 368,640,000 字节 |
| `--input` | 本地 IQ 文件包，不能与仿真参数混用 |

默认仿真有 100 个时机，间隔 20 ms。两档单径有用符号的目标复 RMS 均为 3072 个 sc16 计数。噪声只加入测量窗口和错时刻对照周围，其他位置为零。PRS 提供合成 SSB 位置，不生成完整基站帧。每个采样点的噪声标准差固定，因此跨采样率时噪声谱密度并不完全相同。此配置用于回归，无法直接预测设备精度。

## 频率和时标

[共用参数](../tools/nr_bandwidth.py)采用 30 kHz 子载波间隔，所有位置均从零计数，一点对应一个主时钟 tick。报告按两端各自的实际速率做有理数换算。

| 项目 | 20 MHz | 40 MHz |
|---|---:|---:|
| 载波 / 测距资源 / 起始 RB | 51 / 48 / 1 | 106 / 104 / 1 |
| 资源跨度 | 17.28 MHz | 37.44 MHz |
| 采样率 | 30.72 MS/s | 46.08 MS/s |
| FFT / 常规 CP / 时隙点数 | 1024 / 72 / 15360 | 1536 / 108 / 23040 |
| Point A | 3595.68 MHz | 3585.72 MHz |
| PRS 发送和 SRS 两端中心 | 3604.86 MHz | 3604.80 MHz |
| PRS 接收与 SSB 中心 | 3604.80 MHz | 3604.80 MHz |
| PRS 发送 / 接收 Point A 的 FFT 索引 | −306 / −304 | −636 / −636 |
| SSB 抽取到 15.36 MS/s | 2 倍，97 抽头 | 3 倍，145 抽头 |
| SSB 符号 2 CP 起点 | 2208 | 3312 |
| PRS 时隙 3 内符号 4 CP 起点 | 4400 | 6600 |
| SSB 至 PRS CP 起点差 / PRS 总长度 | 48272 / 4384 | 72408 / 6576 |
| SRS 时隙 8 内符号 13 CP 起点 | 14264 | 21396 |
| 20 ms 周期 | 614400 | 921600 |

[PRS 参考与检测](../tools/prs20/estimate.py)在 4 个符号分别解扩 ID 37、comb 4。见[下行 C 栅格及逐元素核验](../tools/oai_prs_wide/README.md)。[SRS 离线接收](../tools/srs_ul20/estimate_ul.py)采用 ID 84、comb 2，单端口无跳频，C_SRS 分别取 12、25。依据 3GPP Release 17，TS 38.211 V17.10.0 §5.2.1、§5.2.2.1、§6.4.1.4 及表 6.4.1.4.3-1、§7.4.1.7，TS 38.214 V17.10.0 §5.1.6.5，TS 38.104 V17.10.0 表 5.3.2-1。

## 结果判读

- `input.json` 记录来源、配置、时标、文件哈希与计划。仅仿真附带注入真值。带有本地试次信息的结果留在本机。
- `summary.json` 区分计划、搜索和主检测通过数，另列错序列、错时刻和各方法状态。通过门限且所选方法各有至少一个有效值时 `complete` 为真。全窗可用另看 `all_windows_valid`。任一所选方法完全无结果或负对照异常时程序返回 2，保留诊断。
- `estimates.csv` 每行对应同一计划窗或 SRS 窗组。各方法的原始时延单位为 ns，相对量分别以该法首个有效值为零。跨方法、跨次对照使用同一组窗口的原始值。旧阶梯录波附带增益段和过渡标记。`detection/report.json` 保存原检测器门限、完整逐窗数据和负对照。
- 主峰法保留原判据。[相位斜率法](../tools/toa_estimators.py)用主峰选择梳状频谱的时延分支，再分别拟合每符号的子载波相位，允许不同的相位截距。多径使相位关系偏离直线，估计可能跟随合成信道。
- 首径法先拟合单径，消去主径后搜索残差，再联合求解两径的公共时延和各符号复增益。可见混合信号的分量间隔小于理想主瓣第一零点尺度、模型过于复杂、拟合失败或信号不足时拒报。空值不会用主峰补齐。未检出第二径时，只能称为首个可分辨分量，仍可能遗漏更弱的直达径。`confidence` 是相干度相对门限的启发式分数。
- 收发链延迟和跨启动时标偏移仍未标定。报告不提供绝对距离。五窗合并假设组内路径变化较小，移动实验需先评估该假设。

## 历史数据与外部文件

旧格式的增益归档仅在安装本地归档适配器后支持。跨机器回放请使用下述独立 IQ 文件包。

`--input` 可直接回放 `--save-iq` 的输出。外部已检查的配对录波也可提供 `capture.c16` 和 `input.json`，参照 [test_local_recording_checks](../tests/test_nr_toa.py)。此接口检查记录的内部一致性，外部采集程序负责确认硬件锁定、射频配置、时标来源和真实会话身份。

1. IQ 按小端有符号 int16 交错排列 I、Q。元数据填 `schema="nr-toa-offline-v1"`、`source="recorded"`、`format="sc16_le"`、`signal`、`profile=asdict(get_profile(mhz))`、文件 `sha256`、复采样数 `samples`、接收首点 `first_tick`、实际 `rx_hz` 和 `tx_hz`。会话 `session`、`tx_session`、`rx_session` 须相同。
2. `blocks` 逐块提供 `start`、`count` 和 `tick`，分别指文件中的首个复样点索引、复样点数、硬件首 tick。检查连续性和总长度，满量程录波需先调查削顶。
3. PRS 的 `anchors` 每窗提供 `sfn`、实测全速 `ssb_sample`（漏检填 null）、`tx_prs_cp_tick`。SRS 的 `tx_ticks` 为 100 个实发时隙起点，须与两秒的既定时隙计划一致。

## 离线回归

```powershell
py -3 -B -m unittest discover -s src/5G/tools/prs20 -p 'test_*.py'
py -3 -B -m unittest discover -s src/5G/tools/srs_ul20 -p 'test_*.py'
py -3 -I -B src/5G/tests/test_nr_toa.py
py -3 -I -B src/5G/tests/test_toa_estimators.py
wsl.exe -d Ubuntu --exec /usr/bin/python3 -B src/5G/tools/oai_prs_wide/test_grid.py
```

离线回归使用合成数据。公开版本无需现场脚本、私有录波、设备配置或共享目录。

旧实机控制端仍使用原 20 MHz 配置。接入 40 MHz 还要将独立 C 映射接入 OAI、适配 PPS 配对协议及实际收发回读、验证 46.08 MS/s 吞吐和发送提前量。两秒 sc16 约 351.56 MiB，现有 256 MiB 整包缓冲不足。
