# ToA Lab 操作手册

面向静态、动态与联合实验的操作次序和记录表见[现场手册](field_protocol.md)。

## 首次使用

1. 将对应操作系统的套件解压到本机。用 `Get-FileHash -Algorithm SHA256` 或 `sha256sum` 对照可信的压缩包外部摘要。`bin` 与插件、运行库应在同一解压目录下，不要只复制一个可执行文件。
2. Windows 打开 `bin\toa-lab.exe`，Ubuntu 桌面运行 `./bin/toa-lab`。初始数据源为「模拟设备」。程序启动不会打开 B210。无界面主机可直接用 `toa-capture`、`toa-pair`。
3. 「实验采集」填写项目、测点、可选实测距离（米）、环境说明、保存目录。选择 5G 模板、角色、带宽和时长。使用不带网络的「联机双端」模拟演练。检查结束状态、日志和数据量。到「数据校验」选择含 `capture.json` 的单端试次目录，逐卷校验。
4. 「设备与时钟」可保存、加载配置。配置记录数据路径、设备号和身份文件路径，请妥善保管。加载后自动回到模拟模式，并重置发射时长上限。选择实机前先使用「检查计划」。这一步只检查本机参数，无法确认对端接线、可用空间或无线电许可。
5. 实机需要预先安装本机 UHD、相应 B210 映像与 USB 权限。手动执行 `bin/toa-capture driver` 仅加载驱动模块并读取版本。Windows 默认使用 UHD 安装目录，也可设置 `UHD_PKG_PATH` 指向包含 `bin/uhd.dll` 的根目录。Linux 动态库版本须与 `kit.json` 中的 SONAME 一致。更换 UHD 版本时在同一套源码内重建驱动模块。没有设备时保留模拟模式。

可用 `bin/toa-lab --settings "工位设置.json"` 打开常用配置。加载后仍为模拟模式，不会连接设备、启动 SSH 或执行采集。导入时恢复默认发射时长上限。只加载可信的设置文件。重新核对项目和测点，清除上轮特有的距离和备注。含设备号、远端地址和密钥文件路径的配置只留在授权工位。

## 查找试次

1. 打开「试次台账」，点「用采集路径」或「浏览」，选择录制根目录、项目子目录或本机保存的副本，点「扫描目录」。也可执行 `bin/toa-lab --catalog "<本机数据根目录>"`。扫描与采集、转换、交接互斥。仅读取元数据，不读取 IQ，不连接网络。需要同时看到多路关联时选择包含 `.control` 和各试次的共同目录。
2. 可按信号、实机或模拟、未完成、缺本机记录、含联合记录筛选。搜索框可输入项目、测点、日期或部分编号。空格分开的词须同时匹配。时间按本机时区显示。双端用控制器结束时间，单端用建档时间。
3. 选择试次，查看各端增益起止值、丢样和发送确认。点「校验基站」「校验终端」或「校验 GNSS」重新读取文件。「填入交接」只填写路径，不自动取回、复制或发送。缺基站时先选择正确的本机副本，或在双方确认释放后按取回流程操作。
4. 若识别到同场卫星候选，GNSS 和时间记录路径一并填入，默认不勾选联合交接。需要时勾选后预览，复核实际重叠。上行联合交接必须提供基站接收和终端发射两端记录。
5. 同一记录有多份副本或标识冲突时改选更具体的目录。原文件保持不变。文件随后变动须重新扫描。台账不能证明完整性或当前设备状态。

使用 `bin/toa-capture catalog "<本机数据根目录>"` 将结果以 UTF-8 JSON Lines 输出。每行 `type=trial` 表示一个双端、单端或信息不全的候选目录。最后一行应为 `type=catalog`。`runs` 为发现的单端目录数，`paired_runs` 为已归入双端行的单端数，`rows` 为最终行数。`flags` 记录待复核项，`joint_candidates` 只统计关联候选。汇总不包含未产生试次文件的预检。保存本机清单时使用新路径，不写入试次内。清单含本机路径和试次标识。

## 模板与数据量

| 模板 | 方向 | 信号 | 采样率 MS/s | 原始 MB/s |
|---|---|---|---:|---:|
| ssb20 / ssb40 | 基站到终端 | SSB，20 RB | 30.72 / 46.08 | 122.88 / 184.32 |
| prs20 / prs40 | 基站到终端 | SSB + PRS，PRS 48 / 104 RB | 30.72 / 46.08 | 122.88 / 184.32 |
| srs20 / srs40 | 终端到基站 | SRS，48 / 104 RB | 30.72 / 46.08 | 122.88 / 184.32 |
| gnss-l1 | 终端接收 | BDS B1C / GPS L1 C/A / Galileo E1 同频录制 | 16.368 | 65.472 |
| gnss-b1c | 终端接收 | B1C 窄带兼容录制 | 4.092 | 16.368 |

40 MHz 配合 GNSS-L1 每分钟约 14.99 GB 原始数据。按 sc16 和十进制 MB 估计，另留日志、文件系统、数据转换空间。选本机磁盘，至少预留 50 GB。程序在开录前检查整次预算，持续接收中按写入进度复查余量。多路并行请先合计需求，正在运行的其他任务仍会消耗空间。单端 RX 时长设为 0 可持续至手动停止。固定时长设为秒。发射和双端任务均需指定 20 ms 整数倍时长，受本次授权、界面上限和构建上限共同约束。双端接收计划额外提前 0.4 秒并在尾部增加 0.15 秒。

## 实验操作

- 操作者先确认本次使用频段、端口连接、衰减、发射条件、外部 10 MHz 与 1 PPS 以及授权。5G 用 RF A 的 TX/RX 接口，GNSS 用另一台接收机 RF A 的 RX2。要做联合实验，终端两台设备共用同一外部参考，各自配置唯一序列号。可在设备空闲时点「识别本机设备」确认。远端基站设备号单独填写。
- 实验室选共源模式。外场选两端独立授时，先分别确认外部授时设备已锁星且参考输出有效。软件记录 B210 的锁定状态和 PPS 边沿，不能直接证明外部授时器的绝对准确度。无需强制将两台电脑的系统时间对齐。
- 5G 单端选择本机角色。两个地点可独立启动，接收端须覆盖需要分析的发射区间。联机实测在终端配置 Linux 基站 SSH 主机、必要时配置私钥路径、采集程序绝对路径、远端输出和波形根目录。要求预先核验 SSH 主机密钥、可用的公钥认证和远端 `/usr/bin/timeout`。控制端先检查两端时标及接收启动证据，再允许发射。两端进程各自保留记录。联机采集期间不占用链路回传 IQ。两端停止并释放后可在「数据交接」单独取回基站记录。
- 接收增益有手动、自动寻优后固定、持续自适应。5G 以约 100 ms 窗的分量峰值为依据，目标约 −9 dBFS。GNSS 以约 200 ms 窗的复 RMS 为依据，目标约 −18 dBFS。连续两个低电平窗才增益上调，过载优先降增益，连续三个稳定窗后寻优模式切换为手动。首次寻找合适增益时留足收敛时间。自动增益只作用于数字电平，不保证卫星可见、同步成功或时延不变。
- 增益请求应按现场授权设置，RX 0–76 dB，步进 1 dB。基站 TX 0–70 dB，终端 TX 0–50 dB，步进 0.25 dB。TX 只支持手动。采集中可调整，单独记录请求和回读。改变 RX 增益会转为手动，需持续跟踪时重新选择自适应模式。设备读回若与请求不符必须核查记录。
- 录制默认持续写盘。短录制可在有限计数和连续流间选择。内存暂存仅适用于不超过 512 MiB 的短录制。Windows 本机 5G RX 可选择[WinUSB 接收加速](windows-transport.md)，硬件条件不符会失败。GNSS 与上行发射不使用此扩展。
- 静态实验在每个测点填写独立实测距离并保留每次重复。动态轨迹可不填单一距离，记录起止事件和外部轨迹时标。联合实验先开 GNSS，依次启动多轮 5G，最后结束 GNSS。在两路都运行时核查本机关联记录。上行实验须另取基站 RX 文件。
- 单独停止一条链路或点「全部停止」。等待两端确认已释放再开始下一次。控制断开、心跳丢失、参考异常或发射调度超时会触发停止。若无释放证据，先核查两端进程、设备和发射状态。禁止凭界面消失判断已停机。溢出时保留全部文件，按[数据说明](architecture.md)分段使用。

### 沿途测点和联合时段

在「实验采集」页选择「到达」「离开」「途经」或「测点」，填写当前测点、可选距离及备注，按 F8。正在运行的各端分别记录设备时刻并回报。编辑不会改写开录时的配置。离开静态测点时可清空距离，避免把上一个测点的数值带入动态段。移动平台连续录制时，在进入和离开观测段各打一次标记，另存轨迹或外部测量记录。各端收到指令的时刻可能不同，按键不提供同步脉冲。缺失的回执不能用电脑时间补齐。

联合实验请保留控制目录的 `time-link.json` 和同目录的关联记录、两端原始试次、双端调度记录及整段 GNSS。一次长 GNSS 录制可以对应多组 5G 试次。每组分别核对关联文件。上行的时间映射还要经过两端调度证据。单独拷贝终端发射日志和 GNSS 文件不足以恢复基站收到的 SRS。

## 命令行演练

命令行 JSON 与错误信息使用 UTF-8。脚本按命令的输出格式解析。普通 JSON 对象可能分成多行，采集事件和试次台账按 JSON Lines 逐行读取。

以下命令从套件根目录执行，使用模拟源。`python` 指 Python 3.11+，Linux 可用 `python3`。Windows 的可执行程序扩展名为 `.exe`。

```text
bin/toa-capture profiles
bin/toa-capture check --source sim --profile prs40 --role terminal --duration 4 --out ./data
bin/toa-capture run --source sim --profile prs40 --role terminal --duration 4 --mode tune --gain 20 --out ./data --project bench --point P01 --volume-mib 256
bin/toa-capture run --source sim --profile gnss-l1 --duration 1 --out ./data
bin/toa-capture verify "<上一步 result.folder 指向的单端目录>"
```

`--source file --input <单个小端交错 sc16 文件> --duration 0` 按所选模板回放到文件尾，不包含原录制时间证据。`--fast` 只适用于离线。`--control` 从标准输入逐行读取 JSON。`{"op":"gain","db":20}` 调整增益，`{"op":"mode","mode":"track"}` 切换接收策略，`{"op":"stamp","id":"mark1"}` 采集设备时间，`{"op":"stop"}` 停止。启用 `--heartbeat-ms` 后必须按时发送 `{"op":"ping"}`。使用 `--hold` 时准备就绪后另发 `{"op":"start"}`。正常结束检查最后一行 `result`，不能用是否存在 IQ 文件代替。

双端演练保存如下内容至新的 `pair-demo.json` 后，先运行 `bin/toa-pair --job pair-demo.json --plan`，再运行 `bin/toa-pair --job pair-demo.json`。

```json
{
  "schema": "toa-lab-pair/v1",
  "physical": false, "clock_mode": "common",
  "profile": "prs20", "duration_s": 2,
  "project": "bench", "point": "P01", "volume_mib": 256,
  "base": {"out": "./data", "gain_db": 20},
  "terminal": {"out": "./data", "gain_db": 20, "mode": "manual"}
}
```

实机必须逐次明确授权并指定 `--arm`、`--serial` 和 `--source uhd`（下行 TX 用 `--source oai --oai-config <waveform.json>`）。单次发射上限 `--max-tx-s` 默认 30 秒。双端任务在顶层设 `max_tx_s`，实机还需要 `physical=true`、两端 `serial`、基站 `out` 绝对路径、下行基站 `oai_config`，以及 `remote` 对象中的 `host`、`executable` 与可选 `identity_file`。实机计划须同时使用 `--arm --plan`，计划检查不打开设备。实际发射前以两端书面约定和现场条件为准。程序不会自动授予射频权限或调整发射增益。

### 下行数字回放

默认模拟源用于练习采集、增益、标记和写盘，只包含简化同步序列。需要完整 OAI 下行时，先按下一节生成文件。将 `waveform.json`、`wave.c16` 和 `slots.csv` 一起放入本机波形根目录下对应模板的子目录。打开“设备与时钟”，选择“模拟设备”，选择本机波形根目录，勾选“双端模拟使用本机 OAI 下行波形”，设定延迟样本数。回到“实验采集”选择双端、SSB 或 PRS 和相同带宽。

命令行可在上例顶层增加 `"digital_delay_samples": 9`，并在 `base` 内增加 `"oai_config": "/data/waves/prs20/waveform.json"`。用本机实际路径。只适用于本机双端下行模拟，不能与 SSH 或实机混用。20 MHz 模板的混频为 +60 kHz，40 MHz 为 0 Hz。延迟单位为所选模板的 ADC 样本。终端叠加固定数字噪声、模拟接收增益与削顶。发射增益只记录，不影响文件幅度。数字模型没有射频链、平台运动、真实多径和时钟漂移。

完整 512 周期文件可循环。短文件仅供离线测试，双端模拟时长不可超过源文件，例如 4 个 20 ms 周期最多 0.08 s。两端分别校验文件，完成时比较波形摘要。终端 `capture.json` 的 `readback.digital_waveform_sha256`、`delay_samples`、`digital_shift_hz` 保留回放条件。

### 性能自检与长录制

命令行 `--duration 0` 可用于接收至手动停止。发射须设置有限时长。手动停止后的 `state` 为 `stopped`，原定目标的 `full_coverage` 可为假。检查 `released`、`continuous`、丢样统计和起止时刻，保留全部分卷和日志。若有缺口，每段独立处理。静态移动测点时建议开录前将整轮距离留空，到达和离开同一点时用相同名称及实测距离分别按 F8。同名测点可以多次访问。仅按“途经”不会界定停留时段。

可在本地空目录进行双路模拟压力测试，需 Python 3.11+ 和 NumPy。下面的 180 秒试验需约 45 GB 录包空间，外加日志、余量及至少 50 GB 保留空间。每次指定新目录。它会保留模拟 IQ 和报告，并对每个分卷重算摘要。执行期间不要同时访问真机或执行其他高负荷试验。

```text
python -B source/tests/continuous.py bin/toa-capture ./local-bench-01 --seconds 180 --volume 256
```

Windows 上把可执行程序路径写成 `bin\toa-capture.exe`。两路分别进行不限时接收，并按进度触发增益命令、标记和停止。测试只验证软件、CPU 与本机存储能力。USB 吞吐、真实设备同步和信号质量均需现场核验。

## Linux 下行波形准备

保留现有 OAI 环境。使用普通 Linux 账户，从含提交 `3440c9a1c19ddf50df57e1eb3e6d418a20f1bef8` 的本地仓库生成独立的文件射频构建。需要已准备好的 OAI 编译依赖、Ninja、CMake 和 ASN.1 编译器。目标目录必须是新路径。波形生成与 B210 分离。

```bash
cd source
python3 -B oai/prepare.py --donor /srv/openairinterface5g --dest /data/oai-file
python3 -B oai/generate.py --source /data/oai-file/source --build /data/oai-file/build \
  --out /data/waves/prs20 --profile prs20
```

对 `ssb20`、`ssb40`、`prs40` 分别选择相应的新目录和模板。界面波形根目录填写 `/data/waves`。完整周期含 512 个 20 ms 时段。程序核对模板、提交、波形与时隙表摘要。短周期限离线。真实下行通过 UHD 按时标发出已生成的 OAI PHY-test 周期，记录 SSB 与可选 PRS 的调度和硬件回执。该工作方式不建立完整小区接入，不能据此宣称存在可用的 SIB1 或业务连接。

## 取回一轮基站记录

适用于终端发起的联机双端试次。采集期间不搬运 IQ。下行取回基站发送记录，上行还要取回基站接收的 IQ。基站文件保持原样。

1. 在「设备与时钟」核实受信主机、身份文件以及本轮使用的远端数据根目录。多网卡时可填“本地绑定地址”。若现场使用独立密钥、直连地址与固定主机密钥，可勾选“忽略本机 SSH 配置”和“仅接受 Ed25519 主机密钥”。忽略配置时不要依赖配置文件里的别名、跳板或身份文件。主机密钥必须已核对并保存在操作系统的信任库。
2. 待采集结束、控制记录齐全后，在「数据交接」选择“双端试次”。点击“填入最近试次”或分别填入本机双端记录和终端目录。保存位置选择已有的本机目录。按“取回基站记录”，核对显示的主机、试次与目录后启动。取回操作不启动采集。若已有两端副本，可直接手工填基站目录。
3. 传输使用系统 OpenSSH 和 Linux 端已有的 `/usr/bin/python3`。读取程序固定，查询路径来自操作者核对的数据根目录和原试次，拒绝指向其他试次的路径、符号链接和清单以外的文件。目标为 `collected-<link_id>/base`。遇到中断，选原保存位置再取回。先检查现有前缀再追加。摘要不符时须保留现场，查明原因并换新保存位置。每次尝试有独立日志。
4. 完成需同时查看状态和 `verified-*.json` 回执。出现提前停止、采样缺口或释放记录缺失时，按原始试次状态处理。缺少可信结束证据的试次由现场人员手工保留全部原件。成功时软件填入基站目录。核对后仍需执行“预览清单”和“生成本地副本”才能交接。为本机取回和交接各留一份数据空间。

以下命令只检查本机记录与路径，不连接主机。实际取回需要用 `--receive` 换掉 `--plan`，并单独确认对应的主机、根目录和权限。指定密钥、绑定接口和主机算法可使用 `--identity-file`、`--bind-address`、`--no-config`、`--ed25519-only`。

```text
bin/data/toa-data receive --pair "<双端控制目录>" --terminal "<本机终端目录>" --into "<已有保存位置>" --host "<受信主机>" --remote-root "<Linux 数据根目录>" --plan
```

要在无网络环境验证恢复流程，把主机和远端根目录这两个参数换成 `--local "<本机基站目录>"`。本地模式也支持模拟双端记录。只有不会覆盖原数据的新目录或属于同一轮的先前接收目录才可使用。复制成功时保留校验记录，重复执行仍会检查先前文件。

## 数据校验、转换与交接

停止采集，收齐两端数据后再操作。带有 `bin/data/toa-data` 的套件直接使用随包工具。Windows 文件名追加 `.exe`。仅有源码时使用独立 Python 环境，执行 `python -m pip install -r source/data/requirements.txt`，用 `python -B source/data/toa_data.py` 替换下列命令的程序名。指定其他采集程序路径时使用 `--capture` 参数，选择可信版本。

1. 到「数据校验」选择单个 RX 试次，校验通过后选择 MATLAB、HDF5 或 SigMF 和新目录。分卷、缺口和时标的对应关系见生成的 `index.json`。保持原始 sc16 幅度，转换结果单独存放。需要每种格式时分三次导出。
2. 到「数据交接」选择单端或双端，按需添加 GNSS 和时间关联文件。选择本地目录，先预览校验，再生成副本。复制时会重新核对清单。复制中断时保留现场，换用新目录重试。生成成功后把 `handoff.json` 的 SHA-256 单独保存。接收方用同一份独立摘要复查副本。
3. 交接包含原始数据、设备号、路径、测点、备注和运行日志。交接前检查其中的个人信息及实验室标识，按接收人的权限决定是否交付。只在本地生成副本，不自动上传。其他分析目录、SSH 身份文件、工具和波形库无需放入交接目录。

```text
bin/data/toa-data convert "<RX目录>" hdf5 "<全新导出目录>"
bin/data/toa-data audit "<双端控制目录>" "<基站目录>" "<终端目录>"
bin/data/toa-data timeline --pair "<双端控制目录>" "<基站目录>" "<终端目录>" --joint "<GNSS目录>" "<time-link.json路径>" --output "<新文件.json>"
bin/data/toa-data deliver --rx "<RX目录>" --brief
bin/data/toa-data deliver --rx "<RX目录>" --expect "<预览的inventory>" --out "<全新交接目录>"
bin/data/toa-data deliver --review "<交接目录>" --sha256 "<单独保存的摘要>"
```

转换格式可替换为 `matlab`、`sigmf`。交接单端发射记录用 `--tx`。交接联机记录时把预览及生成两条命令的 `--rx` 和目录一同换为上例的 `--pair` 及三个目录，联合实验同时传入同一组 `--joint` 参数。预览值只对本次输入有效。时间线记录标记回执、完整连续段及可对应的共同采样区间。只有 `overlap` 表示实采有已核实的重叠区间。`unresolved` 表示缺少有效证据，`no_overlap` 表示没有共同采样区间，`simulation` 只用于软件测试。

## 从源码构建

源码目录中要求 CMake 3.21+、C11/C++17、Qt 6.4+ Core 和 Widgets、与本机匹配的 UHD 开发头文件和库。Windows 使用匹配 Qt 的 MinGW 13.1 x64。建议构建目录和工具链路径用纯英文。命令行模拟版可加 `-DTOA_UHD=OFF -DTOA_GUI=OFF`。

```text
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 4
ctest --test-dir build --output-on-failure
cmake --install build --prefix ../local-install
```

Linux 便携构建配置 `-DTOA_PORTABLE=ON`，Windows 便携构建还需指定已核验的 `TOA_WINUSB_DIR`。现场可用 `-DTOA_TX_HARD_LIMIT=<整数秒>` 附加编译期上限。常规实验只需调整配置。指定 Python 环境可用 `-DPython3_EXECUTABLE=<解释器>`。自动测试使用软件数据源，格式转换测试要求安装上面的依赖。若要重建便携包，参见 `python distribution/release.py --help`。Windows 指定 `--qt`、`--mingw` 和 [Qt 6.8.3 对应 qtbase 源码归档](https://download.qt.io/archive/qt/6.8/6.8.3/submodules/qtbase-everywhere-src-6.8.3.tar.xz)。Linux 指定带开发库的 Ubuntu 24.04 `/usr` 或同等 sysroot，必要时用 `--native-driver` 及 `--driver-sha256` 选用本机重建的驱动。两端都指定 `--build` 和 `--out`。套件使用 [qt.conf](https://doc.qt.io/qt-6/qt-conf.html) 配置相对插件路径。

要把转换、跨端核验、时间线和交接命令一并放入便携包，先按 [打包说明](../distribution/README.md) 在目标系统构建独立数据工具。运行 `distribution/release.py` 时通过 `--data` 指定冻结产物的 `dist/toa-data` 目录。重新打包前先核对源码和产物。
