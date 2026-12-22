# 北斗—5G 融合定位工程

## 实验平台与数据处理

| 任务 | 入口 |
|---|---|
| 独立启动基站和终端，记录两端 IQ 后离线解算 40 MHz 双向 RTT | [RTT40 教程](platform/rtt40/README.md) · [Windows 离线工作台](platform/rtt40/RTT40-offline.cmd) |
| 配置采集软件，运行模拟采集和双机配对 | [ToA Lab 平台](platform/README.md) · [采集操作手册](platform/docs/operations.md) |
| 复算 5G、北斗、GPS 和 Galileo，进行标定和定位评估 | [分析工作台](platform/analysis/README.md) · [构建说明](platform/analysis/BUILD.md) |
| 从北斗 B1C 历元和已标定的同步单站 NR 观测复现融合解算 | [融合示例](src/fusion/docs/sync.md) · [数据格式](src/fusion/docs/data_formats.md) |

首次使用可以在工程根目录运行以下全合成示例。需要 Python 3.11 或更高版本和 NumPy，输出目录必须是新目录。程序分别生成两端的记录，再从文件解算，不打开 USRP。界面另需 PySide6。

```sh
python -B -X utf8 platform/rtt40/reproduce.py --out demo40-suite
```

RTT40 的双向数据和单向 NR 融合示例使用不同的输入格式。双向链路目前只通过离线验证。两次独立的单向录制不能拼成一轮 RTT。仓库提供源码、测试与合成场景，采集套件和分析端仍可分别打包。原始录波、设备标识、站点配置和实验结果请在本地保管。

## 5G 离线实验入口

| 任务 | 入口 |
|---|---|
| 在 20 / 40 MHz 下生成和回放 PRS、SRS，对比主峰、相位斜率与首径估计 | [单向测时说明](src/5G/docs/nr_toa_offline.md) · [统一命令行](src/5G/tools/nr_toa.py) |
| 用合成 IQ 复核首窗回溯和同帧 PRS−SSB 时延差 | [20 MHz 下行 PRS 回放](src/5G/docs/prs_replay.md) |
| 检查两档带宽的 PRS 资源映射 | [C 和 Python 栅格核对](src/5G/tools/oai_prs_wide/README.md) |
| 在模拟接收流中验证增益变化、控制日志和过渡窗口 | [合成接收流](src/5G/tools/prs20/check_rx_gain_stream.py) · [增益审计](ui/rx_gain_audit.py) |

先在工程根目录运行下面的纯离线示例。需要 Python 3.10 或更高版本和 NumPy。每次使用新的输出目录。仿真与实测分开保存，请将设备序列号、现场网络配置和原始录波保留在本机。

```sh
python -B src/5G/tools/nr_toa.py --signal prs --bandwidth-mhz 40 --out log/prs40-demo
python -B src/5G/tools/nr_toa.py --signal srs --bandwidth-mhz 40 --out log/srs40-demo
```

## 工程概览

5G 提供接收、SSB 同步、TOA 测量与本机浏览器监看。GNSS 已支持北斗 B1C 捕获、连续跟踪、电文与星历、卫星位置和钟差、统一采样历元伪距及单点定位，核心算法经过 MATLAB 基线对照。独立北斗脚本默认启动 B210 实采和实时 UI，也保留显式离线验证与结果回看。实采链路已在 UHD 4.6 环境编译并通过模拟流程测试，目标 B210 射频和持续运行性能尚待验收。GNSS 默认不参与 5G 构建，LDPC 纠错尚未实现。

## 目录

```text
platform/
  acquisition/             双机采集、调度与桌面入口
  analysis/                离线分析、标定与联合定位
  data/                    原始记录审计、转换与导出
  rtt40/                   PRS/SRS 双向测距与独立仿真
config/
  config.f                 主配置：选择各模块的子配置
  5G/                      接收、锚点、PRS 等子配置及 anchors.csv
  GNSS/                    北斗 B210 设备配置与独立离线任务配置
  fusion/                  融合子配置预留
  UI/                      浏览器监看、记录频率与场景声明
src/
  5G/
    app/                   接收机与锚点程序入口
    include/               配置、测量与处理接口
    radio/                 USRP/UHD 后端，Lime 历史接口
    positioning/common/    IQ 环形缓冲、时间、配置、观测管理与解算
    positioning/ssb/       PSS/SSS/PBCH、信道估计、SSB TOA
    positioning/prs/       PRS 提取、信道估计与 TOA
    tools/                 离线回放、配置检查、日志处理和实验脚本
    tests/                 离线测试
    third_party/           最小 OAI 依赖、许可及历史兼容文件
    docs/                  5G 使用与整理说明
  GNSS/                    B1C 实现、命令行入口及 MATLAB 参考
  fusion/                  统一观测接口、CSV、适配器与 WLS
ui/                        三页浏览器 UI、Python 本机服务与回看工具
log/                       运行日志、诊断 CSV、IQ 和本机验证日志（不入 Git）
CMakeLists.txt             统一编译入口
CMakePresets.json          编译预设
run_5G_only.sh              Linux 5G 一键增量编译与启动
run_BDS_only.sh             Linux 北斗 B210 实采与 UI；--offline 验证文件算法
```

## 处理框架

```mermaid
flowchart TD
    M[config/config.f 主配置] --> R[5G 接收子配置]
    M --> T[5G 锚点子配置]
    M --> G[GNSS 子配置 / 独立北斗入口]
    G --> BDS[B210 采样 / B1C 捕获跟踪 / 电文与定位]
    BDS --> BUI[北斗实时 UI / 离线结果回看]
    M -.预留.-> F[融合子配置]
    R --> RX[接收程序 / USRP UHD]
    RX --> IQ[IQ 缓冲与时间戳]
    IQ --> SYNC[PSS / SSS / PBCH 同步]
    SYNC --> EST[信道估计 / CIR / TOA]
    IQ --> PRS[PRS 处理]
    PRS --> EST
    EST --> OBS[观测关联 / 历元 / 定位与日志]
    T --> TX[SSB 生成与定时发射]
    SYNC --> MON[限频阶段快照 / 独立记录线程]
    EST --> MON
    MON --> UI[浏览器监看 / 记录回看]
```

## 编译与检查

主要运行平台为 Linux，在线 USRP 链路需要 UHD、pthread、pkg-config、C/C++ 编译器和 CMake。预设使用 Ninja，要求 CMake 3.21 以上；不使用预设时要求 CMake 3.16 以上。

```bash
# 离线算法、回放与测试，不需要 UHD
cmake --preset offline
cmake --build --preset offline --parallel
ctest --preset offline

# 在线接收机、锚点及离线工具，需要安装 UHD 开发包
cmake --preset radio
cmake --build --preset radio --parallel
ctest --preset radio
```

也可直接运行 `cmake -S . -B build/offline -DBDS5G_BUILD_RADIO=OFF`。默认只构建 5G；`BDS5G_BUILD_GNSS` 和 `BDS5G_BUILD_FUSION` 默认均为 OFF。

输出位于 `build/<预设名>/src/5G/`：`nr-config-check`、`replay_toa_iq`、9 个测试程序；radio 预设额外生成 `nr-toa-uesoftmodem` 和 `nr-ssb-anchor`。找到 Python 3.9+ 时还会注册 UI 服务测试。Windows/MinGW 用于 C/C++ 离线验证，完整在线接收机以 Linux 为准。独立的 Python 原始 IQ 采集支持 Windows 和 Linux。

## 配置与运行

统一通过 [config/config.f](config/config.f) 选择子配置。每个有效配置项上方都有中文说明和填写示例。子配置路径相对于主配置所在目录，子配置中的 `anchor_db_path` 相对于该子配置所在目录。

```bash
# 不启动设备，检查主配置、所选子配置和锚点表
./build/offline/src/5G/nr-config-check config/config.f receiver
./build/offline/src/5G/nr-config-check config/config.f anchor

# 在线运行，两个程序均接收主配置文件
./build/radio/src/5G/nr-toa-uesoftmodem -O config/config.f
./build/radio/src/5G/nr-ssb-anchor -O config/config.f
```

例如，要使用已有 PCI84 实验参数，只需在主配置设置：

```ini
nr_config = 5G/ue.toa.ssb.usrpb210.n1_422910_pci84.precise.f
```

默认仍选用原始 `ue.toa.ssb.usrpb210` 配置，频率为 3600 MHz。实际实验请选择已经验证的对应配置。北斗独立脚本读取 `gnss_config`；5G 程序不会启动北斗或融合模块，统一调度启用项仍预留。

OAI 等依赖说明、实验工具用法见 [5G 说明](src/5G/docs/README.md)，本次调整与验证范围见 [整理记录](src/5G/docs/reorganization.md)。含硬件加速内容的原版本保存在 `codex/fpga-preserved` 分支。

共时钟双机 SSB 记录可通过 [OAI 事件提取](src/5G/tools/oai_toa_events.py) 和 [单程时延解算](src/5G/tools/ssb_one_way.py) 复核。计算前请核实发送时标与接收日志对应同一轮。

## 北斗 B1C 离线捕获

北斗离线开发使用独立的 `gnss-offline` 编译预设，依赖 FFTW3；支持 int8/float32 IQ、完整码周期捕获和精细频率搜索。完整编译、运行、MATLAB 基线和验收命令见 [北斗 B1C 离线捕获](src/GNSS/docs/offline_acquisition.md)。GNSS 工具由独立 `run_BDS_only.sh` 调度，不由 5G 启动脚本调度。

捕获后可用 `bds-b1c-track` 进行多通道连续跟踪、质量判定和有界重捕获，输出逐历元 CSV、事件和摘要。运行与基线对照命令见 [连续跟踪说明](src/GNSS/docs/tracking.md)。

跟踪后可用 `bds-b1c-nav` 读取逐历元 CSV，进行导频子码同步、BCH 检查、解交织、双 CRC24Q 校验，输出逐帧 BDT 时间和星历；沿用 MATLAB 的系统信息位直取路径，暂不进行 LDPC 纠错。现有 60 秒记录的 7 颗卫星共 21 帧通过验证，运行与限制见 [导航电文说明](src/GNSS/docs/navigation.md)。

随后可用 `bds-b1c-position` 计算 MEO/IGSO 卫星位置与钟差，在同一采样点构造各星伪距，并联合估计接收机 ECEF 坐标与钟差。现有记录已获得 278 个有效定位历元，与原 MATLAB 解算一致；运行命令和模型范围见 [北斗单点定位](src/GNSS/docs/positioning.md)。这些结果验证了移植的一致性，尚无天线真值用于确认绝对定位精度。

北斗接入同一个网页 UI：支持实时概览、单星跟踪、导航与定位，也能回看已导入的离线结果。显示 ENU 散布、逐星伪距与排除原因、电文与星历，区分在线因果解和离线回溯解。导入与使用见 [北斗 UI](ui/gnss.md)。

Linux 在根目录运行 `sh run_BDS_only.sh`，按 `config/GNSS/bds_b1c.f` 增量构建 `gnss-radio`，打开 B210 并直接开始采集、捕获、连续跟踪、电文与在线定位，在 <http://127.0.0.1:8766/> 实时监看。`serial` 留空选择默认发现设备；填写后严格匹配，找不到报错。默认使用已接入的外部 10 MHz/PPS；实际接口与增益需核对。构建和实机验收见 [B210 接收链路](src/GNSS/docs/live_receiver.md)。

`sh run_BDS_only.sh --offline` 才按 `config/GNSS/offline.f` 处理 IQ 文件，先把文件路径与采样参数改为真实值。只查看已有离线结果用 `sh run_BDS_only.sh --ui-only`。`--check` 只验证所选模式配置，不打开设备。北斗与 5G 分别启动，默认端口分别为 8766 和 8765。

## 浏览器监看

UI 与接收程序运行在同一台 Linux 电脑，共用一个主配置。UI 运行只需要 Python 3.9+ 与现代浏览器，不需要 pip、npm、CDN 或 GPU 算法加速。**本版增加了 C 端监看接口，从旧版升级时需要重新编译接收程序；继续运行旧二进制，无法得到新增的阶段波形。**

已有 Linux/UHD 开发环境后，可在工程根目录执行：

```bash
sh run_5G_only.sh
```

独立原始 IQ 采集支持 Windows 和 Linux。Windows 用 `py -3 ui/capture_iq.py --check-runtime`，Linux 用 `sh run_5G_only.sh --capture-iq --check-runtime`，两者都只检查运行环境。去掉检查选项会实际接收。请将 [n1 配置](config/5G/iq_capture.f) 复制到本地目录，按设备修改后用 `--config` 指定该副本。数据格式见 [原始 IQ 采集](src/5G/docs/raw_iq_capture.md)。

脚本自动读取主配置、按 `radio` 预设增量编译（最多两个并行编译任务）、检查接收配置并启动接收机和 UI。请在本机浏览器打开脚本打印的地址，默认 <http://127.0.0.1:8765>。按 Ctrl+C 停止本次启动的两个进程；任一进程退出时脚本也会停止另一个。终端日志保存在 `log/launcher/<时间>-<进程号>/`，其中 `receiver.log` 为接收输出，`ui.log` 为服务输出；监看记录仍在配置指定的目录。锚点发射程序仍需单独启动。

仅查看历史记录时用 `sh run_5G_only.sh --ui-only`，不编译也不打开设备。脚本不会安装依赖或修改系统；首次缺少开发库时，按下文的 Linux 依赖说明准备环境。

修改已有 `.f` 配置项的值或 `anchors.csv` **无需重新编译**，但配置不支持运行中自动生效：停止并重新启动受影响的接收机或 UI。C/C++ 源码、头文件、CMake 编译选项或链接库发生变化时需要重新构建；增加全新的配置项并让程序识别它，也通常需要修改和重编译对应 C 代码。只修改 Python 服务时重启服务；只修改网页 HTML/CSS/JS 时刷新浏览器（必要时强制刷新）。`run_5G_only.sh` 每次执行增量构建，未变化的 C/C++ 文件会跳过。

先在主配置中选择本次已经验证的 5G 子配置，并保留监看子配置入口：

```ini
nr_config = 5G/ue.toa.ssb.usrpb210.f
ui_config = UI/monitor.f
```

上面的接收配置仅为默认示例，实际测试应改成已经验证的频点与设备配置。完成 `radio` 构建后，在工程根目录分别使用两个终端：

```bash
# 终端一：启动接收与计算，原实验参数仍来自主配置选择的 5G 子配置
./build/radio/src/5G/nr-toa-uesoftmodem -O config/config.f

# 终端二：启动本机只读 UI 服务
python3 ui/server.py --config config/config.f
```

在同一台电脑打开 <http://127.0.0.1:8765>，选择“实时监看”。接收机自动生成 `log/monitor/` 下的 JSONL 文件，本机服务读取新事件并提供给浏览器。两个终端可以按任意顺序启动；自建实验中的锚点发射程序仍按原流程单独运行。

| 页面 | 第一版内容 |
|---|---|
| Summary | 已加载配置、当前磁盘配置、时钟最近报告状态、全部信号锁定状态和采样间断/丢弃计数 |
| SSB Trace | 选中一个频点/PCI/SSB，查看同一事件的 IQ、PSS 相关、信道幅相、CIR 与峰值插值；支持缩放、平移和冻结 |
| Results | 频偏、窗口相对时延、均值与标准差；满足条件的绝对 TOA 与距离；位置坐标仅保留接口 |

第一版只监看，不修改配置、不启停接收程序。冻结画面或关闭网页不会停止接收与记录；按 Ctrl+C 分别停止两个终端。历史记录支持分页、逐条查看和播放，不重新计算 IQ。捕获和测量发生在不同事件时，未执行阶段保持空白，不拼接为一次完整解算。

主配置的 `ui_config` 选择 [监看子配置](config/UI/monitor.f)。默认开启记录，状态间隔 200 ms、阶段快照间隔 1000 ms；每段默认 128 MiB，单次实验保留 8 段轮换。不同实验互不覆盖，旧实验总占用需自行管理；整个 `log/` 不入 Git。

信号来源支持自建 `controlled`（默认）和现网 `commercial`；时间模型支持收发共同时间基准 `shared`（默认）和仅基站同步 `receiver_bias`。这些选项仅声明场景，不自动配置设备时钟。绝对时延标定默认未确认（`absolute_toa_calibrated = 0`）；底层有效测量、事件时钟状态、时间模型与标定等条件未满足时，TOA/距离显示不可用及原因。窗口相对时延不能直接作为传播距离。

无硬件时可生成明确标注的演示记录：

```bash
python3 ui/make_demo.py --config config/config.f
python3 ui/server.py --config config/config.f
```

浏览器选择“记录回看”并载入 `[演示] demo-...jsonl`。演示不会进入实时源，也不代表射频或定位实测通过。完整启动、文件管理和检查方法见 [UI 使用说明](ui/README.md)，数据格式与扩展边界见 [监看协议](ui/protocol.md)。

## 早期接收机与浏览器验证记录

以下记录对应原接收机和浏览器版本。新平台的验证范围见 [平台验收记录](platform/docs/acceptance.md)。

- 本机 Windows/MinGW/Ninja 完成包含 GNSS、融合和监看模块的离线构建，10 项 CTest 通过；其中 UI 服务测试包含 7 个 Python 用例。
- 4 项原算法测试（SSB 同步、SSB TOA、PRS TOA、解算）的输出与修改前基线逐字节一致。
- 本机 Chromium 检查覆盖页面切换、单信号 Trace、缩放、回看分页与播放、失锁、冻结/恢复，以及含钟差或未标定时不显示绝对距离。
- GitHub Actions 配置了 Linux `offline`、`radio`、`all-offline`、`gnss-radio` 构建/测试与独立浏览器检查。
- 北斗 B210 实采与独立启动入口已实现；本次 WSL `all-offline` 的 21 项 CTest 与 30 个 Python 用例通过，真实 UHD 接收程序编译通过。新增在线因果解算、接收替身生命周期和实时 UI 检查见 [B210 链路与验收](src/GNSS/docs/live_receiver.md)；此前离线 UI 验证见 [验收记录](ui/validation_gnss_2026-10-22.md)。
- 5G/融合三维定位界面、参数编辑/设备控制、逐次搜索调试和 IQ 重算暂未实现。北斗 B210 实物接收、外部时钟状态与算力开销，以及连续 SSB 接收与 UI 开销，仍需在目标 Linux/USRP 环境实测。

## 日志与 WSL

所有运行日志集中在根目录 `log/`，程序会自动创建所需子目录。接收机延迟 CSV、锚点 `tx_event.csv`、IQ 诊断和启动脚本的标准输出/错误均使用这里；历史采样、日志移至本机 `log/archive/`。整个 `log/` 被 Git 忽略，复制给 Linux 测试电脑时可以按需携带，提交 GitHub 时不包含这些数据。

WSL 用于 Linux 编译、离线算法回归和配置检查。Windows 原生采集与 Linux 采集需在各自连接的 USRP 上分别验证同步、USB 流量与射频性能。本机 Ubuntu 24.04 WSL 已有 GCC/G++、CMake、Ninja、FFTW3 和 UHD 4.6 开发库，并已用于本次构建。Windows 和 Linux 的构建产物应使用不同目录。

此前日志整理阶段已直接使用本机 WSL GCC 13.3 编译并运行 8 项离线测试（含日志路径测试及融合 WLS），全部通过；两个在线 C 入口的语法检查、主配置加载、启动脚本的标准输出/错误日志归档检查也通过。这是 UI 增加之前的验证记录，不能替代本版 UI 的 Linux 实机检查。对应编译产物位于本机 `build/wsl-gcc/`，验证日志位于 `log/build/wsl-gcc-<时间>/`。

补齐 WSL 的开发依赖可在 Ubuntu 内执行 `sudo apt update && sudo apt install cmake ninja-build pkg-config libuhd-dev`。随后使用 `cmake -S . -B build/wsl-offline -G Ninja -DBDS5G_BUILD_RADIO=OFF`、`cmake --build build/wsl-offline --parallel` 和 `ctest --test-dir build/wsl-offline --output-on-failure`；这些命令分别生成构建目录、离线程序和测试结果。下一步再用独立目录 `build/wsl-radio` 开启 `BDS5G_BUILD_RADIO=ON` 验证完整 UHD 编译。
