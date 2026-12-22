# Windows 5G 端的可选 WinUSB 接收方式

程序默认走系统 UHD。与 5G 增益控制、存盘方式和录制时长分别设置。只有本机 Windows 5G 接收进程支持 `--winusb-raw`。GUI 位于“设备与时钟 → 本机 5G 接收加速”。联机任务在接收端节点设置 `"winusb_raw": true`。发射、GNSS、Linux、模拟和文件回放均不允许开启。无需更改系统驱动、固件、注册表或电源计划。

## 运行检查

勾选加速后可选择 64、128、256、512 帧。新建配置默认 256 帧。旧配置中只有加速开关时沿用 64 帧。命令行使用 `--winusb-raw --usb-frames 256`，双端任务在本机接收节点填写 `"winusb_raw":true,"usb_frames":256`。仅调整主机提交给 UHD 的接收请求数量，普通 UHD 仍使用 64 帧。传输请求独立于 `--queue` 对应的应用写盘队列。

`plan.json` 的 `requested_recv_frames` 和 `capture.json` 内的 `num_recv_frames` 记录请求值。UHD C 接口没有提供队列实际占用回读。按 `packet_samples` 为 4086 估计，256 帧最多容纳约 34 毫秒的 30.72 MS/s 数据，或 23 毫秒的 46.08 MS/s 数据。主机调度延迟、USB 传输中断和不同型号主机的实际结果需另测。可在 [UHD 的 USB 传输源码](https://github.com/EttusResearch/uhd/blob/v4.11.0.0/host/lib/transport/libusb1_zero_copy.cpp)核对请求参数与缓冲分配。

在本机执行 `bin\toa-capture.exe driver` 与 `bin\toa-capture.exe driver --winusb-raw` 可在不开设备的情况下比较库的 SHA-256。后者仅加载程序目录下的 `transport\libusb-1.0.dll`，然后加载本机安装的 UHD。此时 `requested` 为真，`confirmed` 和 `received` 均应为假。应用程序不从网络取库。请在使用前核对包内文件清单。

实际采集时检查 `capture.json` 的 `readback.usb` 及 `events.jsonl` 的 `transport_closed`。前者记录设备是否接受策略，后者记录成功读到数据的证据。要求 SuperSpeed、WinUSB、指定 B210 接口及接收端点，配置不匹配时该试次失败并关闭。可以取消加速后另建试次，原试次不覆盖。

USB 配置仅对匹配的 IN 端点生效。每次读取为原传输单独准备最多 16,384 字节的中转区，按 1,024 字节对齐申请长度。按驱动报告的实际长度复制，超过 UHD 容量则报溢出。不会将中转区末尾作为 IQ。设计参照 [Microsoft WinUSB 管道策略](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/winusb-functions-for-pipe-policy-modification)、[UHD 4.11 USB 传输实现](https://github.com/EttusResearch/uhd/blob/v4.11.0.0/host/lib/transport/libusb1_zero_copy.cpp) 和 [libusb 异步传输接口](https://libusb.sourceforge.io/api-1.0/group__libusb__asyncio.html)。

短试次默认使用设备有限计数命令。长录制、手动停止或显式 `--continuous` 使用连续流，指定时长时仍按设备时间结束。连续模式允许溢出后恢复，无法避免主机过载或链路异常。必须检查 `full_coverage`、`known_lost_samples`、`unknown_gap_count`、`trailing_discontinuity` 和 `segments`，仅在连续段内做相关处理。

## 复现与替换

修改基于 [libusb 1.0.30](https://github.com/libusb/libusb/releases/tag/v1.0.30) 的提交 `87a55632db62c9bdc58cd31d3ccfa673f1bb017f`。应用扩展仅导出一个版本化控制入口。使用 Windows x64 的 Python 3.11、Git、tar 和 MinGW-w64 GCC 13.1。

```powershell
python transport/build_windows.py <上游检出目录> <新构建目录>
cmake -S . -B build -G Ninja -DTOA_WINUSB_DIR=<构建目录的绝对路径>
cmake --build build
ctest --test-dir build --output-on-failure
```

编译脚本读出固定提交的归档，在新目录生成改动后的完整源码、配置、导出表、构建命令、编译日志和 DLL。原始检出不修改。追加 `--stock` 可在另一空目录构建对照库，该版本无应用扩展，不能作为加速插件。随加速版分发的 `licenses/libusb` 含上游归档、修改后完整源码及许可证、转换脚本与本地头文件。也可在全新 Git 仓库用相应的上游提交运行脚本，或用 `bin/transport/build.json` 内的编译命令在 `licenses/libusb/src` 副本内重建。关闭程序后可替换相同接口版本的应用本地 DLL，或取消此选项。请勿替换 UHD 安装目录中的 DLL。
