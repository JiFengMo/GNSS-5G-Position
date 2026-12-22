# 采集数据与时标

## 数据来源

- `source=sim` 为软件合成。默认生成简化序列。可选 OAI 数字回放带有 `digital_downlink`、`digital_delay_samples` 和终端的波形摘要。模拟有完整事件记录也不构成硬件测量。
- `source=file` 为离线导入，原文件时标和设备记录需另行保管。
- `source=uhd` 为硬件接收或 SRS 发射。`source=oai` 为发射 OAI 文件波形，原始 IQ、参考时钟、增益与实际发射记录需按各端角色核对。

## 最小保管单元

每个单端试次一个新目录，层次为 `根目录/项目/本地日期/测点/模板/角色-试次号`。角色为 `base` 或 `terminal`，试次号为 32 位小写十六进制。`run_id` 标识单端，`link_id` 关联双端。操作者独立启动时可传入预先约定的 `--link-id`，但相同编号不能证明时间重叠。重试要新建试次，保留原来的失败和不完整文件。跨午夜按创建目录时的日期归档。

双端时还需保管控制端同级的 `pair-关联号` 目录、两端各自的完整目录和模板来源。SSH 控制不自动搬运大文件。可在结束后单独取回基站记录。新版在控制端的完成事件和双端记录中同时保存各端 `capture_sha256`，绑定整个 `capture.json` 和它列出的 IQ 卷摘要。旧版缺少此字段时仍检查文件与收发日志，回收报告的 `pinned_by_controller` 为假。摘要需要独立保管，不能替代身份认证。SRS 的 IQ 在基站，SSB、PRS 的 IQ 在终端。GUI 的控制记录另存于本机。移动数据后按 ID 校验，日志中的原始路径只作参考。

| 文件 | 核对内容 |
|---|---|
| `plan.json` | 模板及摘要、软件版本、来源、方向、采样率、中心频率、时钟模式、分卷及增益策略、可选距离与备注 |
| `capture.json` | 状态、释放回执、硬件回读、数据统计、分卷与日志 SHA-256。缺失时保留现场，不能判作完整 |
| `events.jsonl` | 每行一个 JSON，含准备、时标、接收开始、增益变化、健康检查、异常和释放事件 |
| `gain.csv` | 初始值及请求值、实际回读、调用前后主机单调时间和设备 tick。文件回放不施加模拟增益 |
| `iq-000000.c16` 等 | RX 原始样本，无文件头。每个复样本为两个有符号小端 int16，顺序为 I、Q，共 4 字节 |
| `blocks.csv` | 零起点行号、卷号、卷内偏移字节、累计已存样本下标、样本数、首 tick、连续段号 |
| `levels.csv` | RX 数字电平监测窗的起止 tick、样本数、峰值、RMS、数字功率和削顶。单位与列名见表头 |
| `transport.csv` | 实机接收逐次调用，含请求和实收样本、设备时间、溢出、乱序、结束标志。诊断 USB 和调度时保留 |
| `tx.csv` | 每个 SSB、PRS 或 SRS 事件的序号、帧、时隙、起点与 CP tick、计划/提交长度、入队时刻、ACK 及入队增益提示 |
| `rf-bursts.csv`、`oai.json` | OAI 数字波形的实际定时突发与模板摘要。一个突发可包含多个信号事件。SRS 的参考波形另存为 `srs.c16` |
| `pair.json`、`pair-events.jsonl` | 控制端双端状态、角色、两端试次 ID、计划与实际时标、读钟证据及结束确认。保留两端 stderr |
| `association.json`、`time-link.json` | 终端两条本机链路并行时，后启动的任务在 `.control/<link_id>/` 写入的关联记录。须核对有效时段，模拟记录没有真实授时证据 |
| `handoff.json` | 副本清单。指向副本内的相对路径、字节数、SHA-256、各侧试次状态与可核实时间区间。另存清单本身的摘要 |

## 本机试次索引

`toa-capture catalog` 按目录现状构造 `toa-trial-catalog/v1`。只读取 `plan.json`、`capture.json`、`pair.json`、`time-link.json`，按文件名识别只有 `pair-events.jsonl` 的中断记录。每份元数据读取上限 64 MiB。跳过目录链接，不跟随日志中的原始设备路径。扫描结果不写回源文件。界面显示的时间用于检索，计算仍依设备时标。

一条双端记录按控制器给出的 `run_id` 唯一匹配本机两侧，检查 `link_id`、模板摘要、时钟模式、角色、方向、数据源和实机标记。有控制器摘要时再核对 `capture.json`。不唯一、不兼容或缺少收尾证据时保留待查原因。仅凭相同的 `link_id` 不能配对两个独立启动的单端试次。若两个副本同时被扫描，其重复编号不适合直接统计独立轮数。

同场候选另对照时间关联中的两个标识、设备端和主时钟频率。`association_status` 只是保存文件内的原值。即便是 `consistent`，仍需用 `timeline` 或联合交接预览验证实际见证记录和覆盖。单端核验、双端核验、逐卷摘要、收尾状态和授时证据各有独立含义。

## 时间与信号解释

- 使用设备主时钟 tick 计算时间。`ticks_per_sample = master_clock_hz / sample_rate_hz`。同一段中块内第 k 个样本的 tick 为 `first_tick + k × ticks_per_sample`。数值较大的计数以十进制字符串保存，解析成 64 位整数。先求差再转浮点。
- 接收端的 `sample` 是已写样本的连续下标，未把丢失样本塞回文件。分卷边界可以保持同一连续段。若段号变化，只分别处理。未知缺口不能假设为零。定位时还需检查 `full_coverage`、`known_lost_samples`、`unknown_gap_count` 和 `trailing_discontinuity`。记录通过摘要校验只说明与清单一致。
- 主机 UTC 用于检索，主机单调时间用于调用耗时。两端的设备 PPS 秒号可不同。联网时按 RX、TX、RX 顺序读钟，7 次检查须指向同一个整数秒差。`rx_minus_tx_s` 的正号表示 RX 标签超前。5G 等采样率时，发送事件在接收时标上的名义 tick 为 `cp_tick + rx_minus_tx_s × master_clock_hz`。此映射不消除授时偏差、硬件群延迟或传播时延。若授时源独立，要另外核对各自的卫星锁定与 PPS 输出。
- 终端联合采集另取 3 组 GNSS、终端 5G、GNSS 的夹读证据。下行的 5G 接收端在终端，取 `gnss_minus_terminal_s`。上行的接收端在基站，再减去该试次的 `rx_minus_tx_s`。数据工具在两台接收设备主时钟的最小公倍数网格上求连续段交集，起点包含、终点不含。没有充分证据时保留未确认状态，不填重叠区间。
- 按 F8 会给当前运行的每路发送相同的标记 ID。`marker` 记录包括点名、可选实测距离、备注、标记类型、各端查询时刻和实际设备 tick。查询独立发生，不能将 ID 相同解释为同一采样时刻。`marker_receipts` 列出实际收到标记的各端，缺失回执不得补记为成功。RX 的 `position` 为 `mapped` 时才有唯一可用样本位置。
- 独立启动允许任意顺序。保留完整 TX 日志、启动边界和尽可能独特的事件标记。SSB 帧号 10.24 秒回绕，SRS 调度每 20 毫秒重复。若缺少可区分的边界或其它证据，可能有多组整数秒对齐。此时必须标记歧义，不能把最小非负差填成飞行时间。
- 调增益时，硬件实际生效时刻位于调用附近，`gain_transition` 标出调用区间与额外 20 ms 保护段。入队增益可能早于真实发射，正式分析应同时查两端增益事件。峰值取 I/Q 各分量绝对值最大值，复 RMS 取 I²+Q² 均值开方，数字功率以 32768 为满幅参考。削顶按触及 int16 上下限的分量计。以上都不能当作天线口 dBm。
- `completed`、`stopped`、`failed` 分别表示执行到计划结束、受控提前停止和异常。完整时长、连续性、设备释放是独立字段。缺失最终文件、异常退出或无释放回执需要人工核查，即使能读到有效样本也不能更改原始状态。

## 数据示例

MATLAB 读取一个卷的开头 4096 个样本，跨卷或跨段需先查 `blocks.csv`。

```matlab
f = fopen('iq-000000.c16','rb','ieee-le');
assert(f >= 0)
x = fread(f,[2,4096],'int16=>double');
fclose(f);
iq = complex(x(1,:),x(2,:));
```

Python 只读映射单卷，避免把整场实验装入内存。

```python
import numpy as np
iq = np.memmap('iq-000000.c16', dtype='<i2', mode='r').reshape(-1, 2)
z = iq[:4096,0].astype(float) + 1j * iq[:4096,1]
```

格式转换始终另建目录，`index.json` 保存原试次 ID、连续段和对应文件。HDF5 的 `iq` 为 N × 2，`segments` 记录不连续处。MATLAB Level 5 每文件最多 16,777,216 个复样本，不跨段。SigMF 每连续段一对 `.sigmf-data` 和 `.sigmf-meta`，数据类型 `ci16_le`，设备时间另存于索引，不伪造 UTC。转换后重读并按原卷摘要核验。参见 [SigMF 规范](https://sigmf.org/) 和 [MAT 文件版本](https://www.mathworks.com/help/matlab/import_export/mat-file-versions.html)。
