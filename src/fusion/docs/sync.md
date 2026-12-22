# 北斗 B1C 与同步单站 NR 的离线解算

[架构](architecture.md) · [单历元 CSV 与模型选项](data_formats.md) · [关联程序](../tools/fuse_epochs.py) · [可执行样例](../tests/test_epoch_pipeline.py)

适用于已知单个基站参考点、已独立标定、已有同一秒沿记录的连续片段。程序只读文件。每个北斗历元单独调用 C 求解器，无射频控制、在线调度或跨历元滤波。

## 从现有测试数据复现

在 WSL Ubuntu 的工程根目录执行。需要 CMake、Ninja、GCC、Python 3 和 NumPy，沿用工程离线构建依赖。末尾的示例目录必须尚不存在，重复运行请把 `example` 换成新名称。

~~~bash
cmake --preset all-offline -B build/stage2-offline -DBDS5G_BUILD_GNSS_RADIO=OFF -DBDS5G_BUILD_RADIO=OFF
cmake --build build/stage2-offline -j 4
out=build/stage2-offline
python3 -B src/fusion/tests/test_epoch_pipeline.py "$out/src/fusion/bds5g-positioning" "$out/src/GNSS/bds-b1c-position" "$out/src/5G/replay_toa_iq" --export-example "$out/example"
~~~

示例从北斗测试向量恢复跟踪、导航及定位文件，使用合成时钟、SSB 时间戳和两段独立合成 PRS IQ。预期 `positions.json` 中有 1 个 M1、89 个 M0，首历元 7 颗星加 1 条 PRS。同站 SSB 被记录为 `same_anchor_alternative`。示例权值和几何均由测试指定。只有首历元提供了地面数据。

示例目录下可以单独复跑标定、测距和融合。以下命令只把结果输出到终端。第三条使用原示例中保存的两个报告，省略任一 `--nr` 可检查单一信号，全部省略可检查北斗单独定位。

~~~bash
out=build/stage2-offline
d="$out/example"
python3 -B src/5G/tools/prs_one_way.py --iq "$d/reference.cf32" --schedule "$d/reference-schedule.json"
python3 -B src/5G/tools/prs_one_way.py --iq "$d/prs.cf32" --schedule "$d/prs-schedule.json"
python3 -B src/fusion/tools/fuse_epochs.py --bds "$d/out" --config "$d/config.json" --nr "$d/ssb.json" --nr "$d/prs.json" --solver "$out/src/fusion/bds5g-positioning"
~~~

## 输入约定

**北斗**　`bds-b1c-position --fusion-observations` 导出含三星历元的目录。读取 `run.json`、`observations.csv` 和 `solutions.csv`，保留无解的计划历元。也可用 `bds-b1c-replay` 导出的单段 `events.jsonl` 或已有的实时日志，回放及实时前端的开关形式均为 `--fusion-observations 1`。未启用时保留原调度。三星可用暂定接收时刻构造各星伪距，`used=0` 只说明没有参加一次成功的北斗单点定位。星历、连续跟踪、健康检查仍由北斗前端负责。带 `run_id` 的日志需配置 `bds_run_id`，序号必须连续。不拼接跨重启、失锁或断采片段。

北斗每星用 `raw_pseudorange_m + c × satellite_clock_s` 核对已改星钟列，接收机钟差由解算器估计。坐标从发射时 ECEF 按给定初始位置近似计算信号飞行时间，作一次地球自转改正。`troposphere=saved` 再减上游保存的对流层延迟，缺值拒绝该历元。没有单点解的三星用例显式设为 `off`。同一批比较应使用一致的改正策略。未改电离层。`bds_sigma_m` 为各星共用的正标准差。

**SSB**　[配对工具](../../5G/tools/ssb_one_way.py)按段号、小区、帧、半帧、SSB 索引及时间窗匹配。对独立参考段使用 `--reference-delay-ns`，测量段用 `--calibration` 加载结果，两次给出一致的 `--setup-id`。接收侧日志和实际发射事件的格式见 [事件提取工具](../../5G/tools/oai_toa_events.py)和[离线配对示例](../../5G/tests/test_oai_toa_bench.py)。样例中 `independent.csv/log` 是参考段，`run1.csv/log` 是测量段。

**PRS**　[离线处理器](../../5G/tools/prs_one_way.py)只处理已调度且粗同步的连续小端 complex64，频偏应预先校正。30 kHz、常规 CP、15.36 MS/s、512 点 FFT、梳状因子 4、连续 4 符号，带内 24 至 40 RB 且步长 4。按 3GPP TS 38.211 V17.10.0 第 5.2.1、7.4.1.7.2 至 7.4.1.7.4 节和表 7.4.1.7.3-1 生成序列、从 Point A 定位资源。逐符号估计信道，16 倍时延网格、非相干功率累加和峰顶抛物线插值为本程序选择。边界峰、歧义峰、空数据、静默、短发等使这批 PRS 报告失败，需剔除失效片段后单独处理。

- `profile` 中 `point_a_bin` 是相对直流的有符号子载波序号，`start_rb` 从 Point A 计。`rx_first_tick` 是文件第一点的硬件计数。`events` 中 `tx_tick` 为已确认的该资源首符号 CP 起点，`rx_cp_index` 为文件内预测的同一边界，窗口移动已包含在内。发射记录、资源身份及连续性均须上游提供。工具不会生成实际基站发射日志。
- 参考文件只填 `reference_delay_ns`，对有效时差取中位数再减参考时延。将输出的 `calibration` 对象放进另一测量段的调度文件，两个字段互斥。只接收匹配的设备配置和资源参数。固定时延可用精确分数字符串表示。
- 两路输出均保存 `signal`、`applied_calibration` 和 `observations`。配置 `signals.SSB` 或 `signals.PRS` 给出 `setup_id`、`valid`、独立留存的 `expected_bias_ns`、`profile` 和 `sigma_m`。融合入口从原始收发计数重新核对测距，校正后只入解一次。不要再送入会扣标定值的旧 NR 适配器。`sigma_m` 包括未建模的同步、标定及测时不确定度，不能凭单次峰值确定。

## 时钟、几何与拒绝条件

- 参照生成的 `config.json`。`clock.epoch` 标识连续段，`verified` 和 `continuous` 都需有独立依据。`bds_sample`、`rx_tick` 对应同一物理 PPS，`end_bds_sample`、`end_rx_tick` 对应末端另一共同 PPS，区间左闭右开。两侧持续时间应落在同一整数秒的一个计数内。北斗用 `absolute_sample` 的原点，实时记录要从北斗硬件计数减去 `hardware_origin.hardware_sample`。NR 用硬件计数，TX 与 RX 需已赋同一秒号。大整数应以整数或十进制字符串精确保留，避免中途转成浮点数。
- 两路按 `bds_rate_hz` 和 `clock.rx_rate_hz` 换算相对时间。从 NR 相对接收时间扣除 `rx_minus_bds_path_ns` 仅用于配对。对最近北斗历元，要求时间差绝对值不超过 `max_epoch_gap_ns`，且 `speed_bound_mps × (|gap_ns| + alignment_uncertainty_ns) × 10⁻⁹ ≤ motion_budget_m`。单边错秒、越界、重复收发记录、时段错误、超 `max_range_m` 被拒绝。共同偏移但内部自洽的错误秒号必须用独立时标核实。
- `initial_ecef_m` 为每历元共同初值。`anchor_ecef_m` 为站点坐标，`lever_ecef_m` 为北斗天线指向 NR 接收天线的固定 ECEF 向量。解算时使用站点减杆臂。姿态变化时应另行处理杆臂。`anchor_id` 为本站编号，PRS 的 TRP 编号需一致，SSB 的站点对应关系由配置指定。
- 每条事件只分配一次。同信号先取时间最近者，同站两种信号先取较小 `sigma_m`，再比较时间差，仍相同时取 SSB。初值和解处均检查按名义标准差加权的设计矩阵是否满秩及是否超过 `max_condition`。`huber_sigma` 缺省为 3，0 选普通加权最小二乘。外部提供的标准差、阈值及参考记录应随每次测试保存。

## 输出解释

`epochs` 按北斗样本排序，`local_timestamp_ns` 仅为本地历元键。`inputs` 各行对应 [CSV](data_formats.md) 去掉首列。`station` 保留选中的候选，只有 `mode=M1` 才表示使用了地面测距。M1 失败后尝试北斗四状态 M0，两者均不可用时标记 `unavailable`。`reason`、`bds_failure`、`rejected_nr` 分别追踪降级、北斗失败与地面拒绝。`redundancy=0` 不支持靠单历元残差识别粗差。日志连续性、北斗文件一致性错误会中止处理。退出码 0 表示至少一个历元有解，4 表示所有历元无解，2 表示输入或调用错误。
