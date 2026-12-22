# ToA Lab 0.4.1 分析工作台源码归档

从 Git 仓库直接构建请看[分析工作台手册](README.md)的“维护和复现”。本页用于 `platform/analysis/source_release.py` 另行制作的离线源码归档。GitHub 的源码下载包没有该归档生成的 `SHA256SUMS` 和 `vendor` 目录。

归档按[源码清单](source-release-files.txt)收集采集端、分析端和所需的上游原型文件，另附固定版本的 PocketSDR 源码子集和 FFTW 3.3.10 源压缩包。RTT40 原型单独从完整仓库运行。实测数据、设备及网络配置、标定模型、解算结果和软件工具链均需另行保管。

解压前核对外部 SHA-256。解压后切到含本说明和 `SHA256SUMS` 的目录，用 `sha256sum -c SHA256SUMS` 或下列 Python 3.11+ 命令重新计算所有文件的摘要。Python 命令适用于 PowerShell 和 Bash。

```sh
python -I -B -c "from hashlib import sha256;from pathlib import Path;f=Path('SHA256SUMS').read_text().splitlines();bad=[r for r in f if sha256(Path(r[66:]).read_bytes()).hexdigest()!=r[:64]];print(len(f),'files, mismatches',len(bad));raise SystemExit(int(bool(bad)))"
```

## 准备

- 需要 CMake 3.21+、Ninja、C11、C++17 和 Qt 6.4+。源码版 Qt 和 PySide6 的运行库应各自使用匹配的目录。Ubuntu 使用系统开发包提供的 FFTW3、pkg-config 和线程支持。Windows 示例从归档构建同版静态库。
- 在隔离 Python 环境中使用 `python -m pip install -r platform/analysis/requirements-win64.txt` 或 `python3 -m pip install -r platform/analysis/requirements-ubuntu24.txt`。这些文件仅固定本次直接使用的包。另需对应平台的二级依赖。可从已批准的本地依赖目录离线安装。不要依赖全局 Qt 插件路径。
- 本次 Windows 测试使用 Python 3.11.9、MinGW-w64 GCC 13.1 和 Qt 6.8.3。Ubuntu 24.04 x86_64 使用 Python 3.12.3 与 Qt 6.4.2。若使用虚拟环境，将 `-DPython3_EXECUTABLE` 指向对应的解释器。选择短的英文构建路径，源码和历史记录只读保存。
- `vendor/pocketsdr` 只包含 `platform/analysis/pocket.lock.json` 列出的文件。配置阶段验证原文件并在构建位置生成离线接收机所需的副本。许可和来源保留在相应目录。源码归档及分析软件均勿放入采集交付目录。

## Windows 离线版

在 PowerShell 中指向 Qt 的 MinGW x64 安装前缀并将相应编译器、CMake、Ninja、Python 加入当前进程的 PATH。

```powershell
$qt = 'C:/Qt/6.8.3/mingw_64'
$root = (Get-Location).Path
tar -xzf vendor/fftw-3.3.10.tar.gz -C vendor
cmake -S vendor/fftw-3.3.10 -B build/fft -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTS=OFF -DENABLE_SSE2=ON "-DCMAKE_C_FLAGS=-no-canonical-prefixes -DWITH_OUR_MALLOC=1" "-DCMAKE_CXX_FLAGS=-no-canonical-prefixes" "-DCMAKE_INSTALL_PREFIX=$root/build/fftw"
cmake --build build/fft --parallel 4
cmake --install build/fft
cmake -S platform -B build/research -G Ninja -DCMAKE_BUILD_TYPE=Release -DTOA_GUI=OFF -DTOA_UHD=OFF -DTOA_ANALYSIS=ON -DTOA_B1C=ON "-DTOA_FFTW_ROOT=$root/build/fftw" "-DTOA_POCKET_ROOT=$root/vendor/pocketsdr" "-DCMAKE_PREFIX_PATH=$qt" "-DCMAKE_C_FLAGS=-no-canonical-prefixes" "-DCMAKE_CXX_FLAGS=-no-canonical-prefixes"
cmake --build build/research --parallel 4
ctest --test-dir build/research --output-on-failure
python -B platform/analysis/workbench.py --bin build/research/bin --out results
```

## Ubuntu 离线版

```sh
cmake -S platform -B build/research -G Ninja -DCMAKE_BUILD_TYPE=Release -DTOA_GUI=OFF -DTOA_UHD=OFF -DTOA_ANALYSIS=ON -DTOA_B1C=ON -DTOA_POCKET_ROOT="$PWD/vendor/pocketsdr"
cmake --build build/research --parallel 4
ctest --test-dir build/research --output-on-failure
python3 -B platform/analysis/workbench.py --bin build/research/bin --out results
```

在这两种配置下应有 11 项采集与数据测试、10 项内部测试。只有编译采集 GUI 才有第 12 项采集测试 `desktop_contract`。测试数据为模拟输入和本地向量。完整的实测复核需另备授权数据。

## 维护

- [分析工作台手册](README.md)说明桌面程序、命令行任务、重放、标定及定位。若制作 Ubuntu 便携程序，请另按手册设置本地运行库搜索路径。生成归档时未包含 UHD、OAI 完整源码和波形库。源工程的采集说明见[程序与部署](../docs/operations.md)。
- [源码清单](source-release-files.txt)只列工程依赖，第三方文件另按锁文件和摘要收集。维护时逐个审查新增的源文件，重新构建解压后的副本。压缩包有固定文件顺序和时间字段，重建时不同压缩库可能产生不同的外部摘要。
- 从归档根目录使用 `python -B platform/analysis/source_release.py --pocket vendor/pocketsdr --fftw vendor/fftw-3.3.10.tar.gz --out ../private/ToA-Research-src-0.4.1.zip` 重新归档，输出必须是新路径。维护原件时请保持源目录只读。
