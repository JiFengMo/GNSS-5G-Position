# 北斗 B1C—5G NR 融合定位架构

> 下图为目标架构。已可从连续北斗观测和已标定的单站测距逐历元离线解算，见[复现说明](sync.md)。当前没有统一的双源在线调度。PRS 需要外部调度及发射记录。

## 数据流

```mermaid
flowchart LR
    A["USRP B210 · B1C"] --> B["B1C 捕获"]
    B --> C["DLL / PLL 跟踪"]
    C --> D["导航电文与星历"]
    D --> E["卫星伪距观测"]

    F["USRP B210 · n78"] --> G["PSS / SSS / PBCH"]
    G --> H["SSB 信道估计与 CIR"]
    H --> I["SSB 到达位置"]
    P["已调度 PRS 与粗同步 IQ"] --> Q["PRS 到达位置"]
    Q --> J["匹配发射事件并独立标定"]
    I --> J

    E --> K["时间戳与 ECEF 坐标统一"]
    J --> K
    K --> L["同步单站四状态 WLS"]
    L --> M["融合位置与质量指标"]
```

## 模块边界

- `src/GNSS/bds_b1c`：B1C 码、捕获、跟踪和导航消息处理。
- `src/5G/positioning` 提供 SSB 信号处理，在线 PRS 缺少调度时拒绝输出。离线 PRS 见 `src/5G/tools/prs_one_way.py`。
- `src/fusion/tools/fuse_epochs.py` 只接收已校准的 NR 测距报告，并检查同段计数、配置和标定。原 `adapters/nr5g_adapter.c` 对未校准的输入另扣一次偏差，两条路径分开使用。
- `src/fusion/solver` 提供同步单站模型、单系统模型、自由双钟差模型与独立先验模型。
- `src/fusion/app`：不依赖 UHD 的离线融合演示入口。

## 公共观测模型

对第 `i` 个信号源，观测方程为：

```text
rho_i = ||receiver_ecef - source_ecef_i|| + clock_bias(system_i) + error_i
```

显式选择 `--synchronized-nr` 时，北斗行估计接收机钟差，已同步且完成改正的地面行只含几何距离及剩余误差。默认双源解算保留两个独立钟差状态。权重由各观测的 `sigma_m` 给出，可使用 Huber 权抑制离群测量。

## 硬件接口

在线实验计划使用两台 USRP B210。两台设备必须共享 10 MHz 与 PPS；主机 USB 接收时间不参与精密 TOA 计算，统一使用 UHD 硬件时间戳。
