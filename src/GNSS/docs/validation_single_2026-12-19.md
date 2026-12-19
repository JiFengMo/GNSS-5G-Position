# 单台 B210 北斗 B1C 离线验证记录

2026-12-19。操作入口见[单机首测](single_b210.md)。本轮仅做历史录波、数值测试、接收替身及真实 UHD 编译。未探测设备、未接入天线、未开接收流。尚不能据此判断天线适配、目标机丢样、绝对定位精度或持续实时性能。

## 本轮配置

单机入口使用内部参考与内部时间源，保留硬件回读的采样率。捕获、跟踪分别使用 8 个工作线程，原连续接收配置未改。独立包可在新目录编译，不覆盖实验机已有配置。

原[定位验收](validation_position_2026-10-21.md)的 278 个有效历元使用回溯处理。本次按每个目标采样点已经收齐的电文解算，首次定位需要等待完整帧。两项计数不能直接作为同一指标进行比较。

## 数据及结果

**两行来自同一份历史 IQ**。第二行验证数字下变频和重采样后的处理链，不能代替 B210 模拟前端。测试均取前 60 秒，10 ms 码历元，50/25 Hz 粗细搜索，门限 10，DLL/PLL 为 1/18 Hz，E/L 偏移 0.06 chip，仰角门限 5°，定位间隔 200 ms。首、末解约在 22.540 和 59.940 秒。

| 输入 | 搜索 | 有效锁定 | 有效帧 | 单点解 | 已用逐星观测 | 样本数 |
|---|---|---:|---:|---:|---:|---:|
| 原始 ci8，18 Msps，IF +20 kHz | 历史检出的 7 个 PRN，±5 kHz | 7 | 21 | 188 | 1129 | 1,080,000,000 |
| 派生 cf32，4.092 Msps，IF 0 | 全部 63 个 PRN，±8 kHz | 6 | 18 | 188 | 1128 | 245,520,000 |

原始数据中 C25 经一次重捕获，首解使用 7 星，后续 6 星。派生数据锁定 C23、C27、C28、C37、C43、C46，各约 59 秒，各 3 帧。在派生文件相同起点的 2 秒对照中，250 Hz 粗步长找到 5 星，50 Hz 找到 6 星，增加 C43。单次运行耗时分别约 4.23 和 16.73 秒。两个网格的搜索成本和检出差异仅适用于该次记录、环境和频偏。最终 60 秒派生回放耗时约 63 秒，期间主机还有其他工作，不能推断稳定实时吞吐。

原始与派生回放均无采样断点、队列丢弃或超限。修复前接收机在新导航帧替换旧帧时，把约 40.340、58.340 秒的两个定位历元推迟到了下个周期。修复后每星在同一连续跟踪段保留上一帧，按目标采样点选已收齐的最新有效帧。两组均由 186 恢复到 188 个解，保留原有全部采样点，187 个间隔都等于 200 ms。逐星独立核对了 2,257 条已用观测的帧结束点、PRN 和跟踪代次。公共历元 ECEF 最大数值变化小于 1e-8 m，只反映同源数据的算法一致性。

## 可复现环境

北斗开发基线为 `42aa855`，使用 WSL Ubuntu、GCC/G++ 13.3、CMake 3.28.3、Ninja、FFTW 3.3.10、UHD 4.6、Python 3.12.3。转换在 Windows Python 3.11.9、NumPy 2.4.6 完成。测试结果为北斗 CTest 17/17、启动器 12/12，独立压缩包新目录内 4/4 测试通过。接收替身测试涵盖非整数速率、超过 2^53 的计数、溢出、超时、前跳、倒退、全零、哈希和索引损坏。时间戳数值测试覆盖三个速率、八种起始相位及 300 秒计数，检查真实 ±1 样本偏差。模拟接收文件的 `--single replay` 已在解压目录执行，回放程序不依赖 UHD。

- 原始文件 SHA-256 为 `6e16f2e6f37d72d22da1700f0e2139f54ce0f4a946238054ed984da806defe9b`。
- 61.44 秒派生文件 SHA-256 为 `4fe3ad15a7f4294eaa204f4b4b38cad9ca36b1ed46e88ffae13a66eca7d497d0`。转换以 48 ms 为一段，前后各保留 1 ms，数字移频 −20 kHz，低通通带至 1.8 MHz，2.04 MHz 起阻带，采样率比 341/1500。保留原 ADC 幅值，不能用该文件评估 UHD 归一化满量程。
- 如需重建单机源码包，运行 `python3 src/GNSS/tools/package_b1c_single.py output/b1c-new.zip`。在新目录解压后，进入 `b1c-single`，使用 `sha256sum -c SHA256SUMS` 校验包内文件。源码包不包含 IQ 和实采日志。

## 复现命令和证据

在工程根目录执行。下例用新的输出目录，回放仅处理文件。第一条在装有 NumPy 的环境运行。历史录波的本地位置与 `config/GNSS/offline.f` 一致。

```bash
python3 src/GNSS/tools/prepare_b1c_reference.py --out output/b1c-again
cmake --preset gnss-radio -B build/gnss-verify-1219
cmake --build build/gnss-verify-1219 --parallel 4
ctest --test-dir build/gnss-verify-1219 -R '^b1c_' --output-on-failure
python3 -B -m unittest discover -s ui/tests -p test_bds_launcher.py -v
exe=build/gnss-verify-1219/src/GNSS/bds-b1c-replay
"$exe" --input output/b1c-again/reference-4092000.cf32 --input-format cf32 --sample-rate 4092000 --if 0 --prns 1-63 --doppler-min -8000 --doppler-max 8000 --doppler-step 50 --fine-step 25 --threshold 10 --acquisition-threads 8 --tracking-threads 8 --seconds 60 --lossless 1 --output-dir output/b1c-again/derived
"$exe" --input "../通导一体化/CU-SDR-Collection-main/L1_IF20KHz_FS18MHz.bin" --input-format ci8 --sample-rate 18000000 --if 20000 --prns 23,25,27,28,37,43,46 --doppler-min -5000 --doppler-max 5000 --doppler-step 50 --fine-step 25 --threshold 10 --acquisition-threads 8 --tracking-threads 8 --seconds 60 --lossless 1 --output-dir output/b1c-again/original
python3 -B src/GNSS/tools/b1c_report.py output/b1c-again/derived
python3 -B src/GNSS/tools/b1c_report.py output/b1c-again/original
```

检查每个有效解的 `index`、`absolute_sample` 和 `satellites`，对应观测行的 `anchor_end_sample` 不得晚于目标采样点。相邻有效解应分别间隔 818400 和 3600000 个复数样本。输入文件、试次和报告请保留在本机。

`src/GNSS/tests/check_b1c_cadence.py OLD_REPLAY NEW_REPLAY` 专门对照同一输入在修复前后生成的两份回放，要求旧回放确有定位缺口。只有当前版本时，请使用上面的回归测试和单次回放核验，不要用两次相同版本的输出模拟旧版本。
