# 北斗 B1C 单机首测

一台 USRP B210 接一副天线，Linux 主机本地录波。首次先录 **2 秒** 看卫星捕获和跟踪，再视结果单独录 **60 秒** 检查导航电文和单点定位。每次采集结束先关闭接收流、释放设备，再分析文件。全程只接收。

## 接线先看这三点

1. 天线规格应覆盖 **B1C 1575.42 MHz**。只有“北斗”字样或只标 B1I 的天线都需要先核对频带。把天线移到视野开阔、上方遮挡少的位置，保持静止，记录天线型号、朝向和现场遮挡。
2. 接 **RF A 的 RX2**，程序用通道 0。请区分射频输入和 GPSDO 天线接口，参考 [Ettus B2x0 手册的 Front Panel 部分](https://files.ettus.com/manual/page_usrp_b200.html)和 [GPSDO 天线说明](https://www.ettus.com/all-products/GPS-ANT-5V/)。建议 B210 直连主机 USB 3，关闭占用同一台设备的其他接收进程。
3. 先查是否为有源天线。需要同轴馈电时，确认额定电压、电流、极性和前端已有供电情况。若需外部馈电，天线接匹配偏置器的 RF+DC 端，B210 接隔直 RF 端，电源按器件说明连接。避免重复馈电或把直流送进 USRP。可对照 [GNSS 偏置器接法示例](https://www.gpsnetworking.com/products/vbt1x1)。本程序没有给天线供电的功能。

## 离线准备

在 Linux 的新目录解压独立包，进入 `b1c-single/` 后可先用 `sha256sum -c SHA256SUMS` 校验源文件。使用完整工程时从工程根目录执行下列命令。无需合并旧工程或修改原设备配置。需要 Python 3.9+、CMake 3.21+、Ninja、C/C++17 工具链、pkg-config、FFTW3、UHD 开发库和与目标机 UHD 对应的 B210 镜像。Ubuntu 可按需安装 `build-essential cmake ninja-build pkg-config libfftw3-dev libuhd-dev uhd-host python3`。

```bash
sh run_BDS_only.sh --single check
sh run_BDS_only.sh --single prepare
```

- `check` 检查参数和空间。`prepare` 编译真实 UHD 接收程序，运行时间戳、模拟接收、无损回放和报告测试。两条命令都不探测设备或开流。
- `config/GNSS/bds_b1c_single.f` 默认内置时钟和内部时间源，无需 10 MHz 或 PPS。参数为 32.736 MHz 主时钟、4.092 Msps、零中频、4 MHz 带宽、42 dB 起始增益。若多台设备同时可见，填写本台 `serial`，匹配不唯一即停止。更换增益请复制配置并在对应子命令后追加 `--config 路径`，单次录波增益固定。
- 主机按每秒 32.736 MB 存储小端 float32 交织 I、Q。2 秒约 65.47 MB，60 秒约 1.96 GB。建议本地磁盘至少预留 3 GB 给一轮长录波和报告。
- 完整工程中的 `sh run_BDS_only.sh` **无参数会直接启动原实时接收**，默认要求外部参考。独立压缩包仅提供 `--single` 入口。

## 现场试收

仅在设备、接线和本次实采许可均已确认后执行。两轮分别启动，脚本不会自动重试、加增益或延长录制。

**第一轮，2 秒**

```bash
sh run_BDS_only.sh --single capture 2
```

先核对输出中的实际采样率、调谐频率、端口、带宽、增益、IQ 峰值、近满量程计数、连续样本数和哈希。接着看捕获和有效锁定的 PRN。第一轮有稳定锁定后再做长录波。2 秒没有电文和位置是正常现象。搜索全部 PRN 可能比录制耗时长，尤其在没有检出时。

**第二轮，60 秒**

```bash
sh run_BDS_only.sh --single capture 60
```

看各星最长连续有效锁定时长、有效电文、首个有效解和后续解。完整 B1C 导航帧占 18 秒，开始采样时可能处于帧中间。单点解需要至少四颗同时可用且通过质量检查的卫星。当前解码沿用系统位直取与 CRC 校验，尚无 LDPC 纠错。收到 IQ、捕获、锁定、电文和定位分别记录，命令退出码 0 只表示程序完成。

**重复分析同一份文件**

```bash
sh run_BDS_only.sh --single replay log/b1c-single/capture-实际试次目录名
```

替换为终端打印的整次目录，内含 `manifest.json`。回放只读该目录，校验配置、逐块时标、字节数和 SHA-256，按原配置及硬件回读值处理，在新的 `replay-*` 目录下写结果，无需 UHD。实采加 `--record-only` 可跳过自动分析。中途按 Ctrl+C 终止，保留已写文件；缺少完整清单的试次仅供诊断。

## 结果与排障

输出在 `log/b1c-single/` 的独立试次目录。采集机本地保留原始 IQ、设备标识、配置、日志和坐标。

| 要看什么 | 对应文件与检查 |
|---|---|
| 硬件与输入 | `config.f`、`capture.log`、`rx/capture.json` 记录请求、UHD 回读、首样本 tick 和 IQ 统计。`rx/blocks.csv` 每行对应一块接收数据。`rx/iq.cf32` 是原始采样。 |
| 检出和跟踪 | `analysis/b1c_report.json` 提供各 PRN 搜索数、成功数、有效锁定、平均 C/N0、失锁和有效帧。`analysis/events.jsonl` 保留逐历元数值。 |
| 电文与单点解 | 有定位事件时生成 `analysis/positions.csv`，看 `valid`、`satellites`、经纬高、残差和 DOP。有卫星观测时生成 `analysis/observations.csv`，按 `index` 关联，区分原始伪距、卫星钟改正、接收机钟改正和 `used`。所用电文的 `anchor_end_sample` 应不大于定位历元的 `absolute_sample`。缺失字段为空。 |
| 复现 | `manifest.json`、`analysis/source.json`、`analysis.log`、`analysis/summary.json` 记录输入和程序哈希、命令、样本计数与耗时。`absolute_sample` 相对 IQ 起点，`hardware_tick` 属于本次内部时钟。主机启动时间仅用于归档，不能当作卫星或 UTC 接收时刻。 |

- **配置或构建失败**。按提示查看 `configure.log`、`build.log` 和 `tests.log`。用 `pkg-config --modversion fftw3 uhd` 核对开发库。
- **超时、溢出或硬件时标不连续**。本轮停止并保留证据。检查 USB、供电、本地磁盘吞吐和是否有其他程序占用设备。不要拼接不同录波。
- **全零、近满量程或未捕获**。先核对端口、供电、天线频带及视野。近满量程按任一分量绝对值至少 0.999 统计，不能单靠该数值推断模拟前端功率。需要调整时另开一轮，只改一个参数，保存前后结果。
- **锁定但无定位**。先看是否有四颗星在同一时段连续锁定，有无完整帧和 CRC 失败，再检查 `frame_failures`、`position_failures`、`exclusions`。首解时间相对文件起点，不能用作实时墙钟性能或绝对定位精度证明。
