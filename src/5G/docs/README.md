# 5G 模块使用说明

[PRS 离线回放与同帧时延差](prs_replay.md) 提供合成示例、逐帧与首锚预测对照、可选回溯和逐窗查看器。

[双机平台集成与打包验收目标](integration_acceptance.md) 记录终端跨平台、基站和终端实时调增益、交付阶段优先采用 C 以及免重新编译的实验配置要求。

## 功能与文件

| 位置 | 责任 |
|---|---|
| `app/nr-toa-uesoftmodem.c` | 接收主循环、候选处理、同步状态与测量输出 |
| `app/nr-ssb-anchor.c` | 锚点信标发射入口 |
| `include/nr_config_router.h`、`positioning/common/nr_config_router.c` | 主配置解析与子配置路径选择 |
| `positioning/common/nr_toa_cfg_loader.c` | 原有 5G 参数解析和默认值 |
| `positioning/common/nr_monitor.c`、`include/nr_monitor.h` | 限频只读快照、固定容量队列和独立 JSONL 记录线程 |
| `radio/USRP/usrp_lib.cpp` | UHD 设备接入、采样与硬件时间 |
| `positioning/common/nr_iq_ring.c` | IQ 环形缓冲 |
| `positioning/ssb/nr_ssb_sync.c`、`nr_pbch.c` | PSS/SSS、频偏估计、PBCH/DMRS 与 MIB |
| `positioning/ssb/nr_ssb_chest.c`、`nr_ssb_toa_est.c` | 信道、CIR 与 SSB TOA |
| `positioning/prs/` | PRS 提取、信道与 TOA |
| `positioning/common/nr_epoch_mgr.c`、`nr_meas_assoc.c`、`nr_pos_solver.c` | 历元、关联及定位解算 |

在线 USRP 接收链路是当前重点。Lime 保留历史接口，尚不能据此认定完整设备收发可用；PRS、商用基站定位和 GNSS 融合仍需分别验证。SSB 同步成功不等同于定位链路已完成验证。

2026-10-24 修正了 SSB CIR 时间单位、负残余时延和跟踪三点插值，新增独立物理时延模型与跟踪回归。修正范围、复现命令和实机验证边界见 [TOA 修正验证记录](validation_toa_2026-10-24.md)。当前 PRS 提取、信道估计、TOA 和 5G 内部 WLS 仍有占位实现，不以测试名称或接口存在作为算法完成依据。

## SIB1 调度验证

从项目根目录运行 `cmake --preset all-offline`、`cmake --build --preset all-offline` 和 `ctest --preset all-offline -R '^nr_sib1_dci$'`。测试使用 OAI 快照 `9b8843b4f711e4c2c1e3e6b9ad19a0b3a757593c` 的 `polar_encoder_fast` 生成 DCI 编码向量。PCI 取 84，CORESET0 和 SearchSpace0 索引均为 0。15/15 kHz 和 30/30 kHz 的合成 IQ 均进入实际接收链，验证 CORESET0 提取、DMRS 均衡、DCI CRC 和 PDSCH 资源分配。测试另覆盖错误的 CRC 掩码、其他 SI 和越界的 RIV。测试用例及预期值见 [test_sib1_dci.c](../tests/test_sib1_dci.c)。

在 WSL Ubuntu 的 GCC 13.3.0 / CMake 3.28.3 环境中，修改前有效向量得到 `crc_xor=0x792e9b`。修正解扰后，15 kHz 合成 IQ 在 +9 kHz 频偏下仍得到 `0x7e2cb5`。接入频偏补偿后，四组 IQ 均通过 CRC，得到 SFN 100、slot 0、起始符号 4、长度 4 和 CORESET0 内起始 RB 3、长度 6。全量 `all-offline` 回归为 24/24 通过。

Type0 PDCCH 数据解扰依据 [TS 38.211 V17.10.0 §7.3.2.3](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf#page=101)，SI 指示依据 [TS 38.212 V17.10.0 §7.3.1.2.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138212/17.10.00_60/ts_138212v171000p.pdf#page=162)。

## SIB1 传输块与 RACH 配置

在线接收机在现有 Type0 PDCCH 诊断路径获得有效调度后，用当前 IQ 块提取 PDSCH，完成 DM-RS 信道估计、QPSK 解调与解扰、速率恢复、BG2 LDPC 译码和 CRC16 校验。只有校验成功才输出 `sib1_tb: crc=ok ... hex=...`。缺失完整 IQ、超出实现范围和 CRC 失败分别输出 `need_iq`、`unsupported`、`crc_fail`。

当前支持 FR1 的 15/15 kHz 和 30/30 kHz 等 SSB/PDCCH/PDSCH SCS，映射 A 和与 CORESET0 不重叠的映射 B（3–13 个符号），以及非交织 VRB/PRB、QPSK MCS 0–9、BG2 单码块和最大 3824 bit 的传输块。离线回放可跨文件读取块拼接完整分配。在线接收每次译码仍使用一个 IQ 块。重复传输软合并和实采验收待完成。规范依据为 [TS 38.211 V17.10.0 §7.3.1、§7.4.1.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf)、[TS 38.212 V17.10.0 §5.3.2、§5.4.2、§7.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138212/17.10.00_60/ts_138212v171000p.pdf) 和 [TS 38.214 V17.16.0 §5.1.3.2、§5.1.6.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138214/17.16.00_60/ts_138214v171600p.pdf)。

从项目根目录运行以下命令可复现 IQ 译码与 ASN.1 解析。Python 解析工具依赖 `pycrate==0.7.11`，C 接收机和 CTest 无需此包。在线日志也可作为 `--log` 输入，此外支持 `--hex` 和 `--tb`。

```sh
cmake --preset all-offline
cmake --build --preset all-offline
ctest --preset all-offline -R '^nr_sib1_(dci|pdsch)$'
build/all-offline/src/5G/test_sib1_pdsch > /tmp/toa5g-sib1.log
python3 src/5G/tools/decode_sib1_rach.py --log /tmp/toa5g-sib1.log
```

合成 IQ 验证了 15 kHz RV0/RV1、30 kHz RV2/RV3 和 15 kHz 映射 B。基准 SIB1 的 TBS 为 480 bit，实际 UPER 消息为 45 字节。输出包含 `prach-ConfigurationIndex=43`、`msg1-FrequencyStart=2`、`prach-RootSequenceIndex=["l839",100]`，另可读取初始上行 BWP、SSB 位图和 SIB1 中提供的 TDD 公共配置。测试也覆盖了 IQ 截断、码字损坏和不支持的交织分配。生成器见 [generate_sib1_pdsch_vectors.py](../tests/generate_sib1_pdsch_vectors.py)。ASN.1 字段定义见 [TS 38.331 V17.0.0 §6.2.2、§6.3.2](https://www.etsi.org/deliver/etsi_ts/138300_138399/138331/17.00.00_60/ts_138331v170000p.pdf)。

同一向量的四种 RV 也以理想 LLR ±8 直接进入 DL-SCH 译码。该向量的 BG2 提升大小为 64，速率匹配输出为 1296 bit。RV1 和 RV2 单次只携带校验位，速率恢复的位置和符号均与 py3gpp 参考一致。修正前这两种 RV 在 24 次及 128 次 min-sum 迭代后均未通过校验，但关于 1888 个未知位的方程组满秩。现在迭代失败后，译码器可在最多 4096 个擦除位的配置下，用 GF(2) 消元补齐未知位。只有唯一解通过完整奇偶校验和 CRC16 才输出传输块。固定的接收硬判决若与方程矛盾，回退会拒绝输出，测试包含 RV2 单个位翻转。此回退的实采性能待验证。RV 起点定义见 [TS 38.212 V17.10.0 §5.4.2.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138212/17.10.00_60/ts_138212v171000p.pdf#page=34)。

浏览器监看与历史阶段回看见 [UI 使用说明](../../../ui/README.md)。需重新编译带监看接口的接收程序；完整曲线无法从旧文本日志补出。三维定位只留接口。

## 第三方依赖是什么

- **OAI（OpenAirInterface）**：开源蜂窝通信实现。当前工程使用 OAI 风格接口和部分派生代码，并非编译完整 OAI 基站或终端。直接外部包含依赖只保留 `third_party/oai/openair1/PHY/NR_UE_ESTIMATION/filt16a_32.h` 插值系数表，不再要求根目录存在整套 OAI 源码。随附上游 LICENSE 和 NOTICE.md；历史 tracer 文本位于 `third_party/oai_compat`，未参与链接。
- **UHD**：USRP 主机驱动及 C++ 开发库，用于在线硬件收发；离线算法和回放不需要它。
- **pthread、C/C++ 数学和运行库**：线程、同步、数学运算的基础依赖。
- **CMake、Ninja、pkg-config**：构建和依赖查找工具；它们不承担同步算法计算。
- **Python**：日志统计工具需要，核心 C/C++ 接收程序不依赖 Python。CSV 导出与绘图脚本当前仍有占位实现，不能视为已完成工具；后续绘图实现可选用 NumPy、Matplotlib。

OAI 派生代码及 MATLAB 参考的原有声明均予保留。许可证文件说明见 `../../fusion/docs/licenses/README.md`；本次整理没有重新许可源码。

## 实验与回放

[接入离线基线、首轮实机验收与 SRS 测时](access_srs_validation.md)包含从采样连续性到 RAR 的可回放用例、验收表，以及三接收点的 SRS 相对测时结果。

专用原始 IQ 采集使用 `sh run_5G_only.sh --capture-iq`，由 `config/5G/iq_capture.f` 独立配置。采集不依赖同步或 PBCH 成功，完整性检查、文件格式与验收步骤见 [原始 IQ 采集](raw_iq_capture.md)。

在仓库根目录执行：

```bash
# 输出：终端与指定日志、IQ 和 CSV；下一步检查 SSB_LOCK_EVENT / sync_result
bash src/5G/tools/run_ssb_outdoor.sh config/config.f outdoor/receiver.log

# 输出：log/precise_trials_<时间>/ 下的主子配置、日志和 IQ
# 下一步对照各增益的锁定次数、PBCH 结果和延迟稳定性
bash src/5G/tools/run_n1_pci84_precise_trials.sh 58 61 64

```

### 原始 IQ 离线回放到 SIB1

```bash
cmake --preset all-offline
cmake --build --preset all-offline
build/all-offline/src/5G/replay_toa_iq /path/to/capture.c16 --sib1 > /tmp/toa5g-replay.log
python3 src/5G/tools/decode_sib1_rach.py --log /tmp/toa5g-replay.log
ctest --preset all-offline -R '^nr_replay_sib1$' --output-on-failure
```

回放读取单通道 little-endian `.c16` 及同名 `.meta.txt` 中的采样率和 SSB 场景提示。专用采集的伴随文件带有 `tag=raw_iq_capture`，回放从同目录的 `blocks.csv` 校验文件偏移、样本数和硬件样本计数。缺口或索引不一致会中止回放。裸 IQ 可用第二个位置参数指定采样率，沿用 30 kHz SSB 默认值。用伴随文件指定 15 kHz 或提供 30 kHz 场景的 `nr_band`，以建立 SIB1 帧定时。没有采集索引的 IQ 按文件内样本连续处理。

`--read-samples N` 设置文件读取块的样本数，默认 65536。解码窗可跨读取块，工具按 Type0 监测机会尝试 SI-RNTI DCI，直到得到首个 CRC 通过的 SIB1 传输块或读完文件。日志记录相对于文件开头的样本位置、PCI、SSB、SFN、CORESET0、SearchSpace0、DCI、PDSCH 分配和 RV。附加 `--sib1` 后，退出码 0 表示传输块 CRC 通过，1 表示输入或 I/O 错误，2 表示未检出 PSS，3 表示 SSS 同步失败，4 表示未得到 SIB1 传输块。UPER 解析由后续 Python 命令完成，依赖 `pycrate==0.7.11`。

端到端用例从合成 IQ 开始搜 SSB，跨 SFN 1023→0 在第二个 Type0 机会得到 RV2，三种读取块大小均输出相同的 60 字节传输块。用例还检查 PDCCH 或 PDSCH 截断、码字损坏、采样缺口和无信号输入。环境已安装 pycrate 时，测试也验证解出的 PRACH 配置。MIB 字段顺序依据 [TS 38.331 V17.0.0 §6.2.1、§6.2.2](https://www.etsi.org/deliver/etsi_ts/138300_138399/138331/17.00.00_60/ts_138331v170000p.pdf#page=350)。

### SIB1 到四步随机接入的 PRACH 机会

```bash
python3 src/5G/tools/decode_sib1_rach.py --log /tmp/toa5g-replay.log --ro
ctest --preset all-offline -R 'nr_(replay_sib1|prach_occasion)$' --output-on-failure
python3 src/5G/tests/generate_sib1_pdsch_vectors.py --n78
```

`--ro` 从回放日志取得 PBCH 的 SSB 索引和 SFN，从同 PCI 的 CRC 通过记录取得 SIB1 和接收时隙。默认从 SIB1 所在时隙的下一时隙起，向前查一个完整关联周期。可用 `--start-sfn`、`--start-slot` 和 `--frames` 指定窗口。使用 `--tb` 或 `--hex` 时，同时指定 `--ssb-index` 和 `--start-sfn`。JSON 中每个 RO 给出 SFN、时隙、起始符号、持续符号数、频域索引、BWP 内 RB、相对于 UL Point A 的起始 CRB、RB 数及闭区间前导码索引。列表为空表示指定窗口内没有匹配的 RO。

首版处理 FR1 n78、配置索引 98、30 kHz 正常 CP、单一 30 kHz TDD pattern1 和分组完整的 SSB 到 RO 映射。时间几何取自 [TS 38.211 V17.10.0 §5.3.2、表 6.3.3.2-3 第 98 行](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf#page=65)，每个 RO 占 12 RB，取自同版表 6.3.3.2-1。TDD 有效性、SSB 到 RO 的顺序、周期及前导码范围按 [TS 38.213 V17.10.0 §8.1、§11.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138213/17.10.00_60/ts_138213v171000p.pdf#page=54) 计算。BWP 的 RIV、载波偏移和 `msg1-FrequencyStart` 依据 [TS 38.331 V17.0.0 §6.3.2](https://www.etsi.org/deliver/etsi_ts/138300_138399/138331/17.00.00_60/ts_138331v170000p.pdf)。

对照场景的相关参数来自 OAI 提交 `9d9305916fee742c1a9487a15680462fe111cb7f` 的 [n78 106 PRB B210 配置](https://github.com/duranta-project/openairinterface5g/blob/9d9305916fee742c1a9487a15680462fe111cb7f/targets/PROJECTS/GENERIC-NR-5GC/CONF/gnb.sa.band78.fr1.106PRB.usrpb210.conf)。5 ms TDD 码型为 7 个完整 DL 时隙、6 个 DL 符号、2 个完整 UL 时隙和 4 个 UL 符号。初始 UL BWP 的 RIV 为 28875，SSB 0 每个 RO 对应 60 个竞争前导码，频域只有一个机会且从 BWP 的 RB 0 开始。将 OAI 的 `configure_prach_occasions`、TDD 时隙过滤、`get_nr_prach_sched_from_info`、`get_N_RA_RB` 和 `get_ssb_ro_preambles_4step` 用 GCC 13.3.0 单独编译执行，枚举得到奇数 SFN 的 slot 19、起始符号 0/4/8、持续 4 符号、CRB 0 起的 12 RB 及前导码 0–59。合成 n78 IQ 从 SFN 1023 的 PBCH 解到 SFN 0 的 SIB1 后，输出了 SFN 1 的同一组 RO。 [OAI 公共调度函数](https://github.com/duranta-project/openairinterface5g/blob/9d9305916fee742c1a9487a15680462fe111cb7f/openair2/LAYER2/NR_MAC_COMMON/nr_mac_common.c#L1618) · [OAI UE 机会枚举](https://github.com/duranta-project/openairinterface5g/blob/9d9305916fee742c1a9487a15680462fe111cb7f/openair2/LAYER2/NR_MAC_UE/nr_ra_procedures.c#L369)

RO 计算已完成离线验证。Msg1 的离线波形生成与检测见下一节。

### Msg1 离线 IQ 验证

```bash
python3 src/5G/tools/decode_sib1_rach.py --log /tmp/toa5g-replay.log --ro > /tmp/toa5g-ro.json
python3 src/5G/tools/msg1_iq.py generate /tmp/toa5g-ro.json /tmp/toa5g-msg1.c16 \
  --point-a-bin=-128 --preamble 7 --delay-samples 37 --cfo-hz 2350
python3 src/5G/tools/msg1_iq.py detect /tmp/toa5g-ro.json /tmp/toa5g-msg1.c16 --point-a-bin=-128
ctest --preset all-offline -R 'nr_(replay_sib1|msg1_iq)$' --output-on-failure
```

工具依赖 NumPy，读取 `--ro` 生成的完整 JSON。默认用列表里的第一个 RO，可用 `--ro-index` 切换。文件为交错 little-endian int16 IQ，RO 之前填零。回放 JSON 中的 `frame_timing` 包含 PBCH SFN 对应的帧起点和采样率，波形沿用文件的样本坐标，可跨 SFN 1023→0。用 `--hex` 或 `--tb` 单独规划 RO 时，默认以规划起始 SFN 的帧首为文件样本零。旧回放日志如果只有帧起点，可传入其实际 `--sample-rate`。

`--point-a-bin` 定义合成上行基带中 UL Point A 相对 IQ DC 的有符号 30 kHz bin。例子的 `-128` 用于 15.36 MS/s 的端到端测试。工具用 RO 的 CRB 位置和表中的 `k̄=2` 放置 139 个 PRACH 子载波，检查完整的 12 RB 分配是否落在采样带内。A2 使用 4 个有用周期和一个 CP，slot 19 的符号 0 包含 0.5 ms 边界的 CP 扩展。当前实现覆盖 n78、索引 98、30 kHz 和 `unrestrictedSet`，采用未施加定时提前的离线帧坐标。 [TS 38.211 V17.10.0 §5.3.2、§6.3.3](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf#page=30)

独立检测用闭式 Zadoff–Chu DFT 建参考，遍历所选 SSB 的竞争前导码，在预计起点附近相关搜索。检测入口只读取 RO JSON 和 IQ 文件，输出前导码索引、实际起始样本、相对时延、粗细两级频偏估计的最终值及带内能量占比。默认搜索 ±64 样本，频偏估计的无模糊区间为 ±15 kHz。测试以直接求和的双变换核对浮点波形。固定 OAI 提交的 `compute_nr_prach_seq` 加循环移位交叉检查前导码 0、7、59，消除整体相位和归一化差异后，139 个频域样本的相对 RMS 误差均小于 `2.5e-5`。 [OAI PRACH 根序列](https://github.com/duranta-project/openairinterface5g/blob/9d9305916fee742c1a9487a15680462fe111cb7f/openair1/PHY/NR_TRANSPORT/nr_prach_common.c#L53) · [OAI UE PRACH 生成](https://github.com/duranta-project/openairinterface5g/blob/9d9305916fee742c1a9487a15680462fe111cb7f/openair1/PHY/NR_UE_TRANSPORT/nr_prach.c)

已知时延和频偏用例从 n78 合成下行 IQ 取得 SIB1 和 RO，生成前导码 7，按 15.36 MS/s 算出名义样本 384224。注入 37 样本和 +2350 Hz 后，检测得到样本 384261 和前导码 7，频偏误差小于 0.5 Hz。专项测试另覆盖 -5600 Hz、固定种子的 18 dB AWGN、纯噪声、错误频域位置和不合法的配置。Msg2 的离线接收见下一节。

### Msg2/RAR 离线接收

```bash
python3 src/5G/tools/msg1_iq.py generate /tmp/toa5g-ro.json /tmp/toa5g-msg1.c16 \
  --point-a-bin=-128 --preamble 7 > /tmp/toa5g-msg1.json
python3 src/5G/tools/replay_rar.py /tmp/toa5g-ro.json /tmp/toa5g-msg1.json /path/to/downlink.c16 \
  --phy build/all-offline/src/5G/replay_rar_iq
ctest --preset all-offline -R '^nr_replay_rar$' --output-on-failure
```

RAR 回放读取生成 Msg1 时的 RO 和前导码索引，以及初次下行回放输出的帧锚点、采样率、SSB 偏移和 CFO。下行 IQ 与 SIB1 回放必须使用同一份文件样本坐标和基带频率参考。此前的 SIB1 日志可用新版 `replay_toa_iq` 重新生成。程序从 RO 的 slot、symbol 和频域索引算 RA-RNTI，在 PRACH 结束后的首个符合 TDD 和 Type1 CSS 条件的监测机会开启 SIB1 配置的响应窗口。响应窗口按样本位置限定，解出 DCI 后也检查 PDSCH 完整落在窗口和可用下行符号内。 [TS 38.321 V17.10.0 §5.1.3、§5.1.4](https://www.etsi.org/deliver/etsi_ts/138300_138399/138321/17.10.00_60/ts_138321v171000p.pdf#page=34) · [TS 38.213 V17.10.0 §8.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138213/17.10.00_60/ts_138213v171000p.pdf#page=59)

首版支持 n78 30 kHz、SIB1 显式配置的单起始符号 Type1 CSS、CORESET0、聚合等级 4/8/16、非交织 QPSK 和 BG2 单码块。RAR PDSCH 使用 RV0，支持 DCI 的 TB scaling，并以 CRB 0 为 DM-RS 序列参考点。时间分配可使用默认 A 或 SIB1 的公共列表。支持的是避开 SSB 和控制资源冲突的 PDSCH 分配。 [TS 38.212 V17.10.0 §7.3.1.2.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138212/17.10.00_60/ts_138212v171000p.pdf#page=163) · [TS 38.211 V17.10.0 §7.4.1.1.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf#page=103) · [TS 38.214 V17.16.0 §5.1.2.1、§5.1.3.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138214/17.16.00_60/ts_138214v171600p.pdf)

只有 DCI CRC、传输块 CRC 和 RAPID 均匹配才输出 `matched`，返回 0，并给出 TA、27 bit UL grant 及临时 C-RNTI。已覆盖完整响应窗口时，未匹配返回 `timeout` 和退出码 2，结果中的 `reason` 区分错误 RAPID、MAC 格式异常和未解出 DCI 或 RAR。录波未覆盖完整窗口且未匹配时返回 `need_iq` 和退出码 3。输入和配置错误返回 1。MAC 解析可遍历 BI 和多个带 RAPID 的 RAR 子 PDU。 [TS 38.321 V17.10.0 §6.1.5、§6.2.2、§6.2.3](https://www.etsi.org/deliver/etsi_ts/138300_138399/138321/17.10.00_60/ts_138321v171000p.pdf#page=241)

端到端测试以 OAI 快照 `9b8843b4f711e4c2c1e3e6b9ad19a0b3a757593c` 的 Polar 编码和 py3gpp 0.6.0 的 `--rar` 传输块向量构造下行 IQ。测试 SIB1 配置 Type1 搜索空间 1，每两时隙监测一次。Msg1 在 SFN 1、slot 19、symbol 0 使用前导码 7，得到 RA-RNTI `0x010b`。从 SFN 2、slot 0 开窗，在 slot 2 解出匹配 RAPID 7 的 RAR，TA 593、UL grant `0x04123699`、临时 C-RNTI `0x4601`。另测了错误 RA-RNTI、错误 RAPID、非监测时隙、窗口结束边界和截断。运行完整端到端测试需要 NumPy 和 pycrate。

### Msg3 PUSCH 与 Msg4 竞争解决

Msg3 从 CRC 通过且 RAPID 匹配的 RAR JSON 读取 UL grant，在 SIB1 的初始 UL BWP 内解 RIV，并从公共 PUSCH 时域列表或默认 A 表取 K2、映射类型和符号。30 kHz 用 RAR **PDSCH** 所在时隙加 K2+3，再检查 TDD 可用上行符号。样本起点按 RAR TA 和 SIB1 的 `n-TimingAdvanceOffset` 提前。默认 n78 offset 为 25600 × Tc。Point A 以相对 UL IQ DC 的有符号 30 kHz bin 传入。 [TS 38.213 V17.10.0 §4.2、§8.3](https://www.etsi.org/deliver/etsi_ts/138200_138299/138213/17.10.00_60/ts_138213v171000p.pdf#page=63) · [TS 38.214 V17.16.0 §6.1.2、§6.1.4](https://www.etsi.org/deliver/etsi_ts/138200_138299/138214/17.16.00_60/ts_138214v171600p.pdf#page=156) · [TS 38.133 V16.6.0 §7.1.2](https://www.etsi.org/deliver/etsi_ts/138100_138199/138133/16.06.00_60/ts_138133v160600p.pdf#page=108)

`msg3_iq.py generate` 把 48 bit UL-CCCH 放入 MAC PDU，生成带 DMRS 的 PUSCH C16。独立的 `receive` 入口只用 SIB1、RAR、UL IQ 和采样坐标，从 FFT、DMRS 信道估计、TC-RNTI 解扰得到 LLR，交给 C BG2 译码器校验 CRC16，再解析 UL-CCCH。收端默认按发端样本坐标切窗，`--iq-delay-samples` 用于已知的收端坐标偏移，`--cfo-hz` 用于已知的剩余频偏。输出 `decoded`、`no_dmrs`、`crc_fail`、`invalid_mac` 或 `need_iq`。当前覆盖单次 Msg3、单层 CP-OFDM、无跳频或 CSI、QPSK RV0、正常 CP、BG2 单码块。 [TS 38.211 V17.10.0 §6.3.1、§6.4.1.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf) · [TS 38.212 V17.10.0 §6.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138212/17.10.00_60/ts_138212v171000p.pdf) · [TS 38.331 V17.0.0 §6.3.2](https://www.etsi.org/deliver/etsi_ts/138300_138399/138331/17.00.00_60/ts_138331v170000p.pdf#page=725)

`replay_msg4.py` 从 Msg3 结束开始计算 SIB1 的竞争解决窗口，在已有 Type1 CSS/CORESET0 上用 TC-RNTI 验证 DCI 1_0，并独立解 PDSCH TB。只有首个有效 TB 的 48 bit 竞争解决标识与 UE 发出的 UL-CCCH 一致才返回 `resolved` 和有效 C-RNTI。收到错误或缺失标识会失败。无有效 TB 时，用文件是否覆盖完整窗口区分 `timeout` 和 `need_iq`。工具覆盖离线四步随机接入到 MAC 竞争解决。PUCCH HARQ-ACK、Msg3 重传和后续 RRC/NAS 流程属于后续实现。 [TS 38.213 V17.10.0 §8.3、§10](https://www.etsi.org/deliver/etsi_ts/138200_138299/138213/17.10.00_60/ts_138213v171000p.pdf#page=64) · [TS 38.212 V17.10.0 §7.3.1.2.1](https://www.etsi.org/deliver/etsi_ts/138200_138299/138212/17.10.00_60/ts_138212v171000p.pdf#page=163) · [TS 38.321 V17.11.0 §5.1.5、§6.1.3.3、§6.2.1](https://www.etsi.org/deliver/etsi_ts/138300_138399/138321/17.11.00_60/ts_138321v171100p.pdf#page=42)

依赖 Python 3、NumPy、`pycrate==0.7.11` 和 `py3gpp==0.6.0`。以下用例从 SSB 波形开始，经 Msg1 检测与 RAR IQ 译码取得真实 grant，再根据 Msg3 上行 IQ 译出的 UL-CCCH 构造测试 gNB 的 Msg4。本次使用的 RAR grant 为 `0x00140138`。旧 RAR 专项向量仍用于验证跳频与 CSI 位的解析。

```sh
cmake --preset all-offline
cmake --build --preset all-offline
ctest --preset all-offline -R '^nr_replay_msg34$' --output-on-failure
phy=build/all-offline/src/5G
out=log/msg34-replay
python3 src/5G/tests/test_replay_msg34.py "$phy/replay_toa_iq" "$phy/replay_rar_iq" "$phy/decode_ulsch_llr" "$out"
python3 src/5G/tools/msg3_iq.py receive "$out/sib1.json" "$out/rar.json" "$out/msg3.c16" \
  --point-a-bin=-128 --decoder "$phy/decode_ulsch_llr"
python3 src/5G/tools/replay_msg4.py "$out/sib1.json" "$out/rar.json" "$out/msg3.json" "$out/capture.c16" \
  --point-a-bin=-128 --phy "$phy/replay_rar_iq"
```

15.36 MS/s 的合成链路中，RAR 位于 SFN 2 slot 4。Msg3 位于 SFN 2 slot 8，12 个符号、BWP 内 RB 2 起 4 RB、MCS 3、TBS 208 bit。TA=9 时含固定 offset 共提前 236 个样本，IQ 从样本 453108 起。UL CRC 通过并恢复 RRCSetupRequest 的 48 bit SDU `102468acf126`。Msg4 在 SFN 2 slot 10 通过 TC-RNTI DCI 与 TB CRC，匹配该 SDU，输出 C-RNTI `0x4601`。回归包含 RV2、错误 TC-RNTI、CRC 正确但方向为 UL 的 DCI、标识缺失或不匹配、窗口前后、采集截断和错误 Msg3 TA/频率/解扰。Msg4 DCI 采用 OAI 快照 `9b8843b4f711e4c2c1e3e6b9ad19a0b3a757593c` 的 Polar 编码。全程使用合成 IQ。

在线脚本默认二进制路径为 `build/radio/src/5G/nr-toa-uesoftmodem`，可用 `NR_TOA_BIN` 指定其他编译目录。批量实验脚本生成临时主配置引用对应试验子配置，不绕过主配置入口。

工具中的 `NR_TOA_IQ_DUMP_DIR`、`NR_TOA_DELAY_CSV` 继续用于选择诊断输出路径，但现在必须位于仓库根目录 `log/` 内：相对值一律相对于 `log/`，绝对值也只能指向其内部，禁止 `..` 路径。例如 `NR_TOA_DELAY_CSV=outdoor/delay.csv` 会写入 `log/outdoor/delay.csv`；原来的 `/tmp/...` 值需要改写。批量脚本的 `OUT_DIR` 和户外脚本的第二个参数遵循同一规则。

直接启动接收机时，延迟 CSV 默认写入 `log/nr_ssb_relative_delay_<时间>.csv`，IQ 默认写入 `log/iq/`；锚点发射记录写入 `log/tx_event.csv`。两个启动脚本会同时记录标准输出和标准错误；直接运行二进制时终端输出仍显示在终端，可用 `tee log/receiver.log` 保存。历史采样和诊断数据已移至本机 `log/archive/5G-testdata/`，不会随 Git 克隆下载。

`config/5G/nr_n78_reference.f` 是旧离线适配器的参考参数，不能作为在线接收子配置直接使用。

## 配置规则

主配置接受 `enable_5g`、`nr_config`、`nr_anchor_config`、`enable_gnss`、`gnss_config`、`enable_fusion`、`fusion_config`。启用项只能填 0 或 1；未知项、重复项、缺失的运行子配置会报错。使用整行 `#` 注释，不在赋值行末添加注释。5G 子配置保持原解析器和参数默认值；后续新增参数应同时补中文解释、单位和例子。
