# ToA Research · 离线分析工作台

本目录公开离线分析工作台的源码。从仓库构建请直接看文末“维护和复现”。以下桌面操作以另行构建的分析运行包为例，其中的 `toa-capture` 仅用于离线核对，构建时已关闭 UHD。

现场采集套件与分析运行包分开交付。实验人员按需接收采集套件和另行核验的 A 层原始记录。实测输入、B 层中间量、C 层解算结果、标定模型和报告均留在本地，公开源码不附带这些文件。

## 第一次运行

1. 用单独保存的 SHA-256 核对压缩包。Windows 完整解压到本地较短的路径，Ubuntu 24.04 x86_64 用 `tar -xzf` 保留执行位。勿把两个系统的文件混在一起。可用 Python 3.11 以上做整包核验。运行程序无需另装 Python。
2. 双击 `ToA-Research.exe`，或在 Ubuntu 桌面运行 `./ToA-Research`。默认在软件目录旁的 `Results` 下创建结果。可另选可写磁盘。每次使用新目录，避开采集目录、交接包、已封存分析结果和程序目录。
3. 第一次建议打开“融合定位”，选“批量定位”，选 `examples/batch.json`。前四个任务使用同一段合成绕圈数据，对照三维、固定高度、删星和改变地面测距权重。第五个是独立静态场景。查看 `comparison.csv`，在“轨迹”页打开单个 `item-00001` 目录。
4. 实测数据从“交接包”页进入。先核验，再按需选 5G 与卫星处理。带有测距结果的任务可在“时延”页逐窗查看。卫星的逐星观测、弧段和定位可在“卫星观测”页复查。“广播”页可查看下行解码及失败原因。“标定”页可进入多轮对照和分测点处理。

脚本调用时读取 UTF-8 标准输出和标准错误。普通 JSON 要读取整个对象，部分命令会分多行输出。`5g verify` 和 `handoff verify` 的成功输出是十六进制摘要。逐行读取的事件文件使用 `.jsonl` 扩展名。

以下命令从解压目录运行，用 PowerShell 展示。Ubuntu 将 `.\ToA-Research.exe` 改为 `./ToA-Research`，路径分隔符使用 `/`。示例中的 `../data` 和 `../private` 是操作者在本机选择的目录。所有路径均可换成带引号的绝对路径。

```powershell
python -I -B verify_research_kit.py
.\ToA-Research.exe --self-test
.\ToA-Research.exe --tool position batch --list examples/batch.json --out ../private/demo-01
.\ToA-Research.exe --tool position verify ../private/demo-01
.\ToA-Research.exe --position-result ../private/demo-01/item-00001
```

`SHA256SUMS` 列出自身以外的文件。`verify_research_kit.py --sha256` 接受独立保存的清单摘要。启动时另查 `kernels.json`。同目录摘要可检查拷贝损坏。来源可信性还要靠独立保存的摘要与保管流程。每个工具的 `--help` 和子命令的 `--help` 列出参数。打包版自动选择本机程序，运行时无需指定引擎。不要从数据提供者的配置中执行命令。

## 从 A 包到内部结果

- A 保留原始 IQ、发送计划、回执、设备时标、配置和异常。单包选择含 `handoff.json` 的目录。`--sha256` 是交接时单独记下的该文件摘要。批量模式中这个参数指整个清单文件的摘要，含原始换行和可能的 BOM。
- B 保存解码、跟踪和同步过程。C 保存时延、观测量和定位。每次分析生成自己的 `request.json` 和 `receipt.json`。交接处理还生成 `inventory.json`、`summary.json` 和按信号分开的子目录。错误时保留已创建的文件和错误证据。不要重用失败目标目录。
- 批量清单可以是带 `handoff,handoff_sha256` 表头的 UTF-8 CSV，可加 `index,link_id,bytes,files`。也可用 JSON 数组 `[{"handoff":"run-01","sha256":"…"}]`。相对路径从清单所在目录算起。逐项检查 `index.jsonl` 中的 `ok`、`status` 和每份报告。缺一端、提前停止、无唯一对应关系均有独立状态。批量有失败时保留其余结果并返回非零状态。
- `--audit-only` 只核验。`--receivers both` 允许两种卫星接收机同时用于同一份录包，默认仅 B1C。包含 5G 与卫星的 A 包会分别处理二者。物理融合还需要通过验证的标定、天线坐标及同一时段的证据，需单独建定位任务。

```powershell
.\ToA-Research.exe --handoff ../data/run-01
.\ToA-Research.exe --tool handoff run --handoff ../data/run-01 --audit-only --out ../private/audit-01
.\ToA-Research.exe --tool handoff run --handoff ../data/run-01 --recover --ssb-path --from-first --sib1 --receivers both --out ../private/run-01
.\ToA-Research.exe --tool handoff batch --list ../data/index.csv --out ../private/group-01
.\ToA-Research.exe --tool handoff verify ../private/run-01
```

## 5G 分步处理

`pair` 为控制器记录，`base` 和 `terminal` 为两端的原始试次。下行在终端收，上行在基站收。先单独解下行存 B，再按完全相同的解码参数复用。原始数据、解码程序、版本或选项变化时需新解 B。SRS 直接从基站 IQ 和终端发送记录计算。`--stage audit` 可单独审计有控制器的试次。

```powershell
.\ToA-Research.exe --tool 5g run --stage decode --rx ../data/run-01/terminal --recover --ssb-path --sib1 --out ../private/decode-01
.\ToA-Research.exe --tool 5g run --stage measure --pair ../data/run-01/pair --base ../data/run-01/base --terminal ../data/run-01/terminal --decoded ../private/decode-01/B --recover --ssb-path --sib1 --from-first --out ../private/delay-01
.\ToA-Research.exe --tool 5g verify ../private/delay-01
.\ToA-Research.exe --result ../private/delay-01 --series prs.guided
.\ToA-Research.exe --broadcast ../private/decode-01
.\ToA-Research.exe --tool 5g run --independent --base ../data/base --terminal ../data/terminal --out ../private/unlinked-01
```

两端独立启动时，将人为选定的同场试次交给 `--independent`。程序用发送记录、物理层标记与有效交叠检查整数秒对应。可另给 `--reference` 提供经测量的参考边沿，格式 `toa-reference-edges/v1`，按设备 `run_id` 和 `capture_sha256` 绑定。检查 `mapping.json`。无法唯一匹配时保留候选、状态和原始解码，不给出正式时延。接收机文件单独可做下行解码，缺发射日志不能做正式测距。

| 输出序列 | 解读 |
|---|---|
| `ssb.peak` | 首遍同步和 PBCH 验证，查看 PSS、SSS、频偏、MIB 和时刻 |
| `ssb.with_prior` | `--recover` 单独追检首窗，仍需通过 PBCH 校验 |
| `prs.guided` | 由相应的有效 SSB 引导 PRS，逐窗保留锚点来源 |
| `prs.from_first` | `--from-first` 在同一连续段从首个锚点外推，回溯行有 `uses_future_anchor` 标识 |
| `srs.single` | 每周期独立观测，适合检查瞬态、丢样和变化 |
| `srs.five` | 五周期一组，以中央发射事件为时标。尾组不足五个保留失败原因 |

查看 `C/measurements.csv`、`C/diagnostics.jsonl` 和 `C/report.json`。`raw_ns` 为原始峰值时延，`phase_ns` 为可用的相位斜率结果，`first_ns` 为通过条件的首径估计。`--ssb-path` 打开 SSB 的额外路径拟合。空值、低相干、增益过渡、对照命中和未确认发射都有各自含义。分辨不出首径时保留空值。`--sib1` 尝试解 Type0、DCI 和 SIB1，需相应校验通过。当前实验波形可能没有 CORESET0 或 SIB1。

“交接包”和“5G 离线任务”页均可调整 SSB 扫描线程数。`--scan-workers 0` 自动取系统报告的逻辑处理器数的一半，最少 1，最多 8。也可明确给出 1 到 16。采集和回放共用电脑时，建议采集结束后再回放。内存或磁盘有压力时选较小值。并行只处理同一连续段内的滤波和盲搜，按时间顺序跟踪、恢复、输出。跨缺口重新搜索。

开启 `--ssb-path` 时默认在一次扫描中输出主峰与路径诊断，目录名为 `combined`。需要串行对照或查看两次独立扫描的日志时，可追加 `--scan-workers 1 --separate-paths`，分别写在 `peak` 和 `paths`。参数对 `--tool handoff` 的单份、批量处理和 `--tool 5g` 的下行任务均有效。对照实验须另选输出目录。跨版本、跨系统对照按试次、序列和周期比较状态、空值与数值，保留各自的回执和日志。

## 多轮、分测点与标定

```powershell
.\ToA-Research.exe --tool review run --results ../private/delay-01 ../private/delay-02 --out ../private/review-01
.\ToA-Research.exe --tool review verify ../private/review-01
.\ToA-Research.exe --tool review export ../private/review-01 --out ../private/review-01.html
.\ToA-Research.exe --tool stations review --result ../private/delay-01 --terminal ../data/run-01/terminal --series prs.guided --guard-ms 100 --out ../private/stops-01
.\ToA-Research.exe --tool calibrate train --manifest ../data/survey.json --series prs.guided --metric raw_ns --kind table --out ../private/models/model-01
.\ToA-Research.exe --tool calibrate list ../private/models
.\ToA-Research.exe --tool calibrate apply --model ../private/models/model-01 --installation rig-A --result ../private/delay-02 --out ../private/ranges-02
```

`review` 汇总各轮分布、相邻信号差和增益区间。复核窗口可导出离线 HTML，也可使用 `review export`。如有独立保存的回执摘要，用 `--sha256` 核对源报告。`--ledger` 可选，只接受与该批实测试次对应的内部台账 CSV。没有台账时按输入顺序编号。页面按完整实采、模拟分别统计，保留未完成试次和缺测原因。点选轮次、增益区间或拖动游标可定位到窗口。明细表每页 100 窗，曲线仍覆盖整轮。单个 HTML 内含整批逐窗数据，仅供内部使用。超长录制可分批做报告，或直接读取 `windows.csv`。

`stations` 依据终端的测点标记，将同一连续试次分成停留和移动区间。`--guard-ms` 是人为配置的停稳保护时间，上例 100 ms 仅演示用。每个窗口仍有记录。`stations train` 需独立测距依据、有效测点和安装标识。

`survey.json` 形如 `{"schema":"toa-surveys/v1","installation":"rig-A","trials":[{"result":"../private/delay-01"}]}`。实际列表要包含全部预先选定的标定试次。若原始记录无真值，每项还要填 `link_id`、独立实测的 `distance_m` 和可追溯的 `evidence`。安装名应区分天线、线缆、参考源和布设。不同设备链、方向、带宽、序列及估计方法不得混用。

`table` 仅覆盖已测增益组合，`affine` 在有足够独立变化和剩余自由度时拟合增益项，限制在训练域内。模型目录就是只增不改的本地标定库。训练、验证必须分开。状态为未标定的试次、增益不确定、设备变化、时间配对存疑、重启后未验证的偏移都要单独报告。保存原始和补偿后结果。切勿把估计时延乘光速直接当作天线间距离，也不要逐测点调偏置。

## 卫星解码、观测和定位

```powershell
.\ToA-Research.exe --tool b1c run --rx ../data/sat/rx --stage decode --out ../private/bds-b
.\ToA-Research.exe --tool b1c run --rx ../data/sat/rx --stage derive --events ../private/bds-b/B --out ../private/bds-c
.\ToA-Research.exe --tool l1 run --rx ../data/sat/rx --channels GE --systems GE --out ../private/gps-galileo
.\ToA-Research.exe --gnss-result ../private/gps-galileo
.\ToA-Research.exe --tool position run --job ../jobs/track.json --out ../private/track-01
.\ToA-Research.exe --tool position verify ../private/track-01
```

`rx` 表示有 `capture.json` 的 GNSS 原始目录，联合包下通常名为 `gnss`。卫星 B 层保留捕获、跟踪、同步、星历和电文证据。C 层在 `observations.csv`、`positions.csv` 和 `epochs.jsonl` 中保存伪距、载波相位、多普勒、弧段、逐星状态、定位和残差。载波相位有整周未知数，断弧前后不可直接相减。B1C 和 L1/E1 都由 IQ 解导航电文。代码依赖见 `versions.json` 和 `notices`，GPS/Galileo 使用固定版本的 [PocketSDR 与其随附 RTKLIB](https://github.com/tomojitakasu/PocketSDR/tree/23c91c732365a3668d303656de95a36e7604b58a)。

以下示例假设两个处理结果来自**同一份**原始录包，且两者的历元采样相位已匹配。建议用 `handoff run --receivers both` 生成。手工独立解码要核对 `period_ms` 与 L1 的 `phase_ms`。单系统去掉 `gnss_secondary` 和 `max_gnss_dt_ms`。

```json
{
  "gnss": "../private/run-02/l1",
  "gnss_secondary": "../private/run-02/b1c",
  "max_gnss_dt_ms": 2.0,
  "origin": "first_fix",
  "dimensions": 3,
  "sat_sigma_m": 5.0,
  "sigma_by_id": {"E13": 10.0},
  "masks": [{"from_s": 20, "to_s": 40, "azimuth_deg": [325, 40]}]
}
```

- 以主输入 `gnss` 的历元为统计分母。不同接收机要同录包、连续段一致、双向最近且不复用。`gnss-association.jsonl` 记录未匹配和歧义。主输入无历元的时段不会补造。单星座和多星座解算使用各星座独立钟差。WLS 为逐历元加权最小二乘。EKF 使用动态状态，检查重置、重新初始化、缺测和预测状态。
- `masks` 在接收机输出后生效。`drop` 可列 `C01`、`G01`、`E01` 等，`below_deg` 为高度角阈值，方位角可跨北向。单项条件同时生效，多项取并集。按各连续段的秒计，时间区间左闭右开。`segment` 可指定段。所有排除理由在 `association.jsonl` 中保留。
- `origin` 可填纬度、经度、椭球高组成的数组，角度单位为度。也可选 `first_fix`、`static_mean` 或已提供 `base_llh` 时的 `base`。静态均值仅适用于整段静止。`dimensions: 2` 时另填 `up_m`，仍按三维几何算距离。坐标输出以 GNSS 天线为参考。
- 可选 `reference_file` 为逐行 JSON，每行是 `{"segment":0,"device_tick":1234,"enu":[1,2,3]}` 这样的精确键值。替换为真实时标和独立测量，单位米。无真值时只看覆盖、残差、相对变化和与初始单点解的差值。真值不进入求解器。
- 批量清单是 `[{"job":"task-01.json"},{"job":"task-02.json"}]`。每个任务内的路径相对于该任务文件。`comparison.csv` 按原始观测、时标、参考和几何摘要分组。先看各方案的 `total`、`valid` 和 `excluded_by_mask`，再按同组同方法比较 `common_valid` 与可用真值的误差。`error_epochs` 是实际参与误差计算的历元数。失败任务单列，单独一组和缺参考时相应误差留空。
- `position demo --arm --blockage --out …` 的 `--arm` 只表示合成天线杆臂。合成轨迹含人工参考，不能归作实测。

### 有同时采集和独立标定后再加入地面测距

在卫星任务对象中加入下面这些键。示例值只说明格式，必须换成实测的坐标、接线对应的安装标识、协方差依据和同场文件。`base_enu` 和 `base_llh` 二选一。`gnss_rx` 指向原始 GNSS 试次，`gnss` 仍指向解算结果。多个 `ground` 项可对应一段连续卫星记录。

```json
{
  "gnss_rx": "../data/run-02/gnss",
  "base_enu": [0, 0, 3.5],
  "installation": "rig-A",
  "series": "prs.guided",
  "metric": "raw_ns",
  "ground_sigma_m": 2.0,
  "max_dt_ms": 10,
  "ground": [{
    "base": "../data/run-02/base",
    "terminal": "../data/run-02/terminal",
    "pair": "../data/run-02/pair",
    "link": "../data/run-02/joint/time-link.json",
    "model": "../private/models/model-01",
    "result": "../private/delay-02",
    "ranges": "../private/ranges-02"
  }]
}
```

`link` 指经过核验的 5G 与 GNSS 时标关联文件，填写其实际位置。独立启动时可省 `pair`，必须已有唯一有效的 `mapping.json`。基站和终端使用原始日志复核。下行取终端接收事件，上行取终端发射 CP，五周期 SRS 取中央发送事件。超出容差、跨越缺口、同距无法唯一选择等情况写入 `ground/events-*.jsonl`。同一 GNSS 历元只允许一个有效地面观测。没有共同覆盖、缺原始证据或拿训练试次当验证数据时不能出具物理融合结果。

默认关闭杆臂。开启时 `lever_flu_m` 为从 GNSS 天线到 5G 天线的前、左、上向量。固定姿态使用 `attitude_deg`，运动时用 `attitude_file`，每行 `{"segment":0,"device_tick":1234,"attitude_deg":[90,0,0]}`。航向从正北顺时针，俯仰为抬头正，横滚为右侧向下正。按设备时标给定姿态，不从轨迹猜测。保留 `without_arm_wls` 与 `without_arm_ekf` 作为无杆臂对照。

## 维护和复现

本节从完整仓库根目录运行。单独的采集套件不含离线分析端。需要 CMake 3.21 以上、Ninja、C/C++ 编译器、Qt 6.4 以上、FFTW3 和 Python 3.11 以上。按系统选择 `platform/analysis/requirements-win64.txt` 或 `platform/analysis/requirements-ubuntu24.txt` 准备 Python 依赖。已打包版本的依赖清单见包内 `versions.json`。

`TOA_POCKET_ROOT` 指向另行准备的 PocketSDR 源码目录，配置时逐文件按 `platform/analysis/pocket.lock.json` 校验，不在线拉取。Windows 可用 `-DTOA_FFTW_ROOT=…` 指向带头文件和静态库的前缀。Ubuntu 打包构建还需要 `-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON`、`-DCMAKE_INSTALL_RPATH='$ORIGIN'` 和 `-DCMAKE_EXE_LINKER_FLAGS=-Wl,--disable-new-dtags`。以下为本地离线构建示例。

```sh
cmake -S platform -B build/private -G Ninja -DCMAKE_BUILD_TYPE=Release -DTOA_GUI=OFF -DTOA_UHD=OFF -DTOA_ANALYSIS=ON -DTOA_B1C=ON -DTOA_POCKET_ROOT=/path/to/PocketSDR
cmake --build build/private
ctest --test-dir build/private -R '^private_' --output-on-failure
python -B platform/analysis/workbench.py --bin build/private/bin --out output/private
```

构建时核对 CTest 列出的 10 项 `private_` 分析测试。缺少 NumPy、pycrate 或接收机依赖会减少注册项。可用 `platform/analysis/test_desk.py` 测试隐藏桌面。需要制作运行包时，在目标系统运行 `python -B platform/analysis/internal_build.py --help`，按其要求准备关闭 UHD 的原生构建、对应 Qt 库目录、固定版本 PocketSDR 和 FFTW 源码目录。之后用 `python -B platform/analysis/internal_release.py build/private-app/dist/ToA-Research output/Internal --target win64` 或改用 `--target ubuntu24` 封装。运行包仅带分析所需的脚本、可执行程序、依赖、说明和演示配置。
