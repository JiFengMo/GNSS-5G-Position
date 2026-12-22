# ToA Lab 采集套件

用于 B210 采集、发射记录、试次校验及离线数据转换。软件启动默认为模拟设备。实测前由操作者核对设备、连接、授时条件与本次射频授权。不要将模拟或回放记录当成实测。

以下说明适用于已构建的采集套件。从仓库获取源码时，先按[操作手册](../docs/operations.md)构建采集程序。打包脚本 `distribution/release.py` 仅收集清单内的采集源码、数据工具和说明文件，离线分析工作台及 RTT40 原型均不随包分发。实测数据由实验人员另行核验和交接。

1. 解压到本机可写目录。保留 `bin`、`lib`（Linux）、`plugins`、`licenses`、`source` 的相对位置。核对压缩包外的 SHA-256 和包内 `SHA256SUMS`。
2. Windows x64 打开 `bin\toa-lab.exe`。Ubuntu 24.04 x86_64 桌面运行 `./bin/toa-lab`，需可用的 X11 或 XWayland、基础桌面库和中文字体。模拟无需设备或 UHD。真实设备需要匹配 `kit.json` 的本机 UHD、映像、USB 权限。基站另需准备好的 OAI 模板。
3. 到「实验采集」选择本机目录。每块数据盘至少保留 50 GB，另需容纳本次数据和预留空间。先运行模拟双端。完成后在「试次台账」扫描保存位置，按测点和模板筛选，选择本机的一端校验。也可在「数据校验」直接选择单端试次目录。需要提供原始记录时，在「数据交接」中预览并生成本地副本。双端实验可先在此页取回基站记录。按[现场手册](../docs/field_protocol.md)核对测点、时间和交接范围。
4. 有 Python 3.11 或更新版本时，可在套件根目录运行 `python -B source/distribution/verify_kit.py --simulate --work .` 校验包并进行无射频界面自检。单独校验不加 `--simulate`。先核对来自可信来源的外部摘要，再执行程序。室内外实测、命令行、数据转换、构建及故障处理详见[操作手册](../docs/operations.md)和[数据说明](../docs/architecture.md)。

套件只供指定实验人员使用。无需共享 SSH 密钥。运行产生的设备号、主机、目录、配置与日志须按项目要求保管。完整版的 `bin/data/toa-data` 随附运行环境，采集、格式转换和交接无需另装 Python。可查 `kit.json` 中的 `data_cli` 与 `bin/data/notices`。只构建主程序时，仍可在 Python 3.11+ 环境下从源码运行数据工具。模拟验证与 OAI 波形准备脚本需另备 Python。

## 随包组件

Qt Core、Gui、Widgets 及相应平台插件为动态库。Windows 包含 Qt 6.8.3 对应源码归档、许可证、构建清单及 MinGW 运行库说明。Linux 用 Ubuntu 24.04 的 Qt 6.4.2 等二进制组件，组件信息在 `kit.json` 和 `licenses/ubuntu`，匹配源包可从 [Ubuntu 的 qt6-base 源包页](https://packages.ubuntu.com/source/noble/qt6-base)及对应归档取得。替换兼容运行库时请在新副本中操作，保留原始包。Windows 的可选 libusb 扩展附带[变更与重建说明](../docs/windows-transport.md)。可查阅 [Qt 部署说明](https://doc.qt.io/qt-6/deployment.html)、[Qt 开源组件说明](https://www.qt.io/development/open-source-lgpl-obligations)和 `licenses` 中的许可文本。UHD、OAI、私钥及实验数据均需另行准备。

## 数据工具与便携包重建

以下命令从采集源码根目录执行，目录应包含 `CMakeLists.txt`、`data` 和 `distribution`。完整仓库中是 `platform`，套件中是 `source`。请在与目标系统同架构的独立环境中执行。将所有构建产物放在源码目录以外。输出使用新名称，路径中有空格时加引号。

1. 在准备好的 Python 3.11+ 环境按 `data/requirements.txt` 安装格式转换、校验与测试依赖。构建便携工具还需要 PyInstaller 和 packaging。本次验证使用 PyInstaller 6.22.3 和 packaging 26.4。完整版本见各包 `bin/data/versions.json`。Linux 冻结脚本还读取本机 Python 标准库的版权文件。
2. 在 Windows 或 Ubuntu 上分别运行下列命令。Ubuntu 的解释器可换为 `python3`。如需离线安装，可从本地已批准的依赖目录安装。此步骤无需设备。

```text
python -m pip install -r data/requirements.txt pyinstaller==6.22.3 packaging==26.4
python -B distribution/freeze.py ../build-data
../build-data/dist/toa-data/toa-data --help
```

3. 按[操作手册](../docs/operations.md)先构建采集程序并通过 CTest。制作完整实机套件时需 `Release`、`TOA_UHD=ON`、`TOA_GUI=ON`、`TOA_ANALYSIS=OFF`。Ubuntu 还需 `TOA_PORTABLE=ON`，Windows 还需按[传输说明](../docs/windows-transport.md)准备 `TOA_WINUSB_DIR`。请使用下方对应系统的命令，替换尖括号内的目录或文件。使用只含采集端的独立构建目录，示例为 `../build-lab`。

```text
python -B distribution/release.py --build ../build-lab --out ../kits/ToA-Lab-win64 --qt "<Qt 6.8.3 mingw_64 目录>" --mingw "<MinGW 13.1 x64 目录>" --qt-source "<qtbase-everywhere-src-6.8.3.tar.xz>" --data ../build-data/dist/toa-data
python3 -B distribution/release.py --build ../build-lab --out ../kits/ToA-Lab-ubuntu24 --qt /usr --data ../build-data/dist/toa-data
```

4. 在全新位置解压产物。先复核压缩包 SHA-256 和清单，再进入套件根目录执行 `python -I -B source/distribution/verify_kit.py --simulate --work .`。若包含数据工具，还会尝试带采样缺口的多卷转码、逐卷回读和中文路径。确认输出列出 MATLAB、HDF5 和 SigMF 三种格式。如果只需要 Python 源码转换，使用 `python -B data/toa_data.py --help`，无需冻结。
5. 打包只收录 `release.py` 的 `SOURCE` 清单。源码说明中的本地链接以源码位置为准，根目录说明按解压路径生成。两者应能分别跳转。替换任何程序、库或模板后重新构建和校验，保留原始封存件。
