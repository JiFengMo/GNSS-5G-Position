# 一台 B210，通道 0，北斗 B1C。sh run_BDS_only.sh --single check 仅读配置。
# 不连接外部 10 MHz 或 PPS。若发现多个设备，必须填写本台序列号。
device = usrp_b210
device_args = type=b200
serial =
rx_antenna = RX2
clock_source = internal
time_source = internal
signal = BDS_B1C
center_frequency_hz = 1575420000
if_hz = 0
sample_rate_hz = 4092000
master_clock_rate_hz = 32736000
bandwidth_hz = 4000000
# 单次固定，按天线和前端调整。记录请求值和硬件回读值。
gain_db = 42

# 离线分析可用较密的多普勒网格。所有频率单位为 Hz。
prn_list = 1-63
doppler_min_hz = -8000
doppler_max_hz = 8000
doppler_step_hz = 50
fine_step_hz = 25
acquisition_threshold = 10
coherent_integration_ms = 10
dll_bandwidth_hz = 1
pll_bandwidth_hz = 18
early_late_chips = 0.06
acquisition_threads = 8
tracking_threads = 8
position_period_ms = 200
elevation_mask_deg = 5

# 保持与原实时入口配置格式兼容。单机录波和无损回放不使用此队列或网页。
queue_seconds = 16
ui_port = 8766
