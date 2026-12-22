# ToA Lab · 采集与离线分析平台

本工程用于 B210 单向测距、移动轨迹记录及与卫星同场采集。公开仓库提供采集端、离线分析端和 40 MHz 双向 RTT 原型的源码。采集套件和分析工作台分别构建、独立打包。实测 IQ、收发日志、设备及网络配置、标定模型和解算结果均由实验团队在本地保管。

## 使用入口

| 想做的事 | 入口 |
|---|---|
| 两端独立录制、40 MHz PRS/SRS 双向 RTT 仿真和离线解算 | 完整仓库中的 `platform/rtt40/README.md` 和 Windows 入口 `platform/rtt40/RTT40-offline.cmd`。该原型处于离线验证阶段，单独运行 |
| 运行已解压的采集套件 | Windows 打开 `bin/toa-lab.exe`，Ubuntu 运行 `./bin/toa-lab`。启动默认模拟，不连接设备 |
| 第一次操作、构建与故障排查 | [操作手册](docs/operations.md) · [Windows 数据传输](docs/windows-transport.md) |
| 静态测点、移动绕站或与 GNSS 同时录制 | [现场手册和记录表](docs/field_protocol.md) |
| 查看原始 IQ 分卷、时标和丢样的含义 | [数据与接口](docs/architecture.md) |
| 向指定实验人员交付程序和原始数据 | [采集套件说明](distribution/README.md) · [交付边界](docs/requirements.md) |
| 复算 5G、卫星、标定和融合定位 | [分析工作台与源码构建](analysis/README.md) · [从独立源码归档重建](analysis/BUILD.md) |
| 核对已实测和仅做过离线验证的项目 | [验收记录](docs/acceptance.md) |

采集端采用 C++、Qt 和 UHD，提供 Windows 和 Linux 桌面及命令行入口。分析端采用 C/C++ 和 Python / PySide6。用户通过模板选择信号和带宽。原始 IQ、时标、配对日志和异常记录是测量的依据。算法输出不替代这些记录。

## 在完整仓库中离线构建

在仓库根目录运行下列命令。使用 CMake 3.21+、C/C++ 编译器、Ninja、Qt 6.4+ 与 Python 3.11+。若 Qt 不在搜索路径，在配置时指定 `-DCMAKE_PREFIX_PATH=<Qt 安装前缀>`。格式测试使用 `platform/data/requirements.txt` 中的依赖。

采集端的模拟测试也会检查磁盘空间。测试临时目录所在卷需要在写入模拟记录后仍有 50 GB 可用空间。若提示 `insufficient space with 50 GB reserve`，可以将当前终端的临时目录指向有充足空间的本地目录，再运行 CTest。Windows 设置 `TEMP` 和 `TMP`，Linux 设置 `TMPDIR`。

```sh
cmake -S platform -B build/lab-sim -G Ninja -DCMAKE_BUILD_TYPE=Release -DTOA_UHD=OFF
cmake --build build/lab-sim --parallel 4
ctest --test-dir build/lab-sim --output-on-failure
build/lab-sim/bin/toa-capture profiles
build/lab-sim/bin/toa-lab
```

在解压的采集套件中构建时，将源码目录换成 `source`。分析工作台另建目录。采集套件由 `distribution/release.py` 按清单收集文件，不含分析工作台和 RTT40。交接实测数据时，另行向指定实验人员提供经核验的 A 层原始记录与摘要。工位配置、实验台账、B 层中间量和 C 层解算结果均不随采集套件分发。

现场操作需要明确本次设备、端口、参考、射频条件和授权。没有授权时只运行模拟、文件回放和已有数据分析。上一次实机授权不自动沿用。
