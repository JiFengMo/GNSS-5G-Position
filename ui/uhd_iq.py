"""RX-only UHD C API boundary for raw B210 recording (standard library only).

Uses the public UHD C ABI on Linux and Windows, without the UHD Python module.
No TX streamer, synthetic fallback, filtering or demodulation is provided.
"""
from __future__ import annotations

import ctypes as C
from ctypes.util import find_library
import math
import os
from pathlib import Path
import sys
import time

MAX_BUFFERED_BYTES = 256 * 1024**2
# uhd_stream_mode_t in uhd/usrp/usrp.h
START_CONTINUOUS, STOP_CONTINUOUS, NUM_SAMPS_AND_DONE = 97, 111, 100


def resolve_platform(requested="auto"):
    host = {"win32": "windows", "linux": "linux"}.get(sys.platform)
    if not host:
        raise RuntimeError(f"不支持的采集系统：{sys.platform}")
    if requested not in ("auto", host):
        raise ValueError(f"当前 Python 运行在 {host}，不能选择 {requested}；请切换解释器或使用 auto")
    return host


def uhd_library(host):
    if host == "linux":
        library = find_library("uhd")
        if not library:
            raise RuntimeError("未找到 libuhd，请安装 UHD 运行库并检查动态库搜索路径")
        return library
    if C.sizeof(C.c_void_p) != 8:
        raise RuntimeError("Windows UHD 需要 64 位 Python")
    # Load by absolute path. ctypes also searches the DLL's directory for libusb.
    root = os.environ.get("UHD_PKG_PATH") or Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "UHD"
    dll = Path(root) / "bin" / "uhd.dll"
    if not dll.is_absolute() or not dll.is_file():
        raise RuntimeError(f"未找到 {dll}，请安装 Win64 UHD 或设置 UHD_PKG_PATH 为安装根目录")
    return str(dll)


def validate_clock(host, epoch, offset):
    if host == "windows" and epoch == "oai_tai":
        if offset is None or not 0 <= offset <= 100:
            raise ValueError("Windows oai_tai 需要 --oai-tai-offset-s，填写基站实测的 CLOCK_TAI 与 UTC 秒差（0～100）")
    elif offset is not None:
        raise ValueError("--oai-tai-offset-s 仅用于 Windows 的 oai_tai 模式")
    elif epoch == "oai_tai" and not hasattr(time, "CLOCK_TAI"):
        raise RuntimeError("Linux oai_tai 需要 CLOCK_TAI")


class TuneRequest(C.Structure):
    _fields_ = [("target", C.c_double), ("rf_policy", C.c_int), ("rf", C.c_double),
                ("dsp_policy", C.c_int), ("dsp", C.c_double), ("args", C.c_char_p)]


class TuneResult(C.Structure):
    _fields_ = [(name, C.c_double) for name in ("clipped", "target_rf", "actual_rf", "target_dsp", "actual_dsp")]


class StreamArgs(C.Structure):
    _fields_ = [("cpu", C.c_char_p), ("wire", C.c_char_p), ("args", C.c_char_p),
                ("channels", C.POINTER(C.c_size_t)), ("count", C.c_int)]


class StreamCommand(C.Structure):
    _fields_ = [("mode", C.c_int), ("samples", C.c_size_t), ("now", C.c_bool),
                ("seconds", C.c_int64), ("fraction", C.c_double)]


class _ReceiveArgs:
    """Reusable output cells for the single caller of an RX streamer."""
    def __init__(self, md):
        self.address, self.received = C.c_void_p(), C.c_size_t()
        self.code, self.sequence, self.timed = C.c_int(), C.c_bool(), C.c_bool()
        self.full, self.frac = C.c_int64(), C.c_double()
        self.p_address, self.p_received, self.p_md = map(C.byref, (self.address, self.received, md))
        self.p_code, self.p_sequence, self.p_timed = map(C.byref, (self.code, self.sequence, self.timed))
        self.p_full, self.p_frac = C.byref(self.full), C.byref(self.frac)


class UHDReceiver:
    _recv_args = None
    finite_samples = 0
    end_of_burst = None
    release_log = None
    _stop_attempted = False

    def __init__(self):
        if sys.byteorder != "little":
            raise RuntimeError("原始 IQ 采集目前要求 little-endian 主机")
        self.host = resolve_platform()
        self.library = uhd_library(self.host)
        self.tai_offset = None
        self.lib = C.CDLL(self.library)
        self.usrp, self.rx, self.md = C.c_void_p(), C.c_void_p(), C.c_void_p()
        self.started = False
        p, size, text = C.c_void_p, C.c_size_t, C.c_char_p
        self.functions = {}
        signatures = {
            "get_last_error": [text, size], "get_version_string": [text, size],
            "string_vector_make": [C.POINTER(p)], "string_vector_free": [C.POINTER(p)],
            "string_vector_size": [p, C.POINTER(size)], "string_vector_at": [p, size, text, size],
            "usrp_find": [text, C.POINTER(p)], "usrp_make": [C.POINTER(p), text], "usrp_free": [C.POINTER(p)],
            "usrp_get_mboard_name": [p, size, text, size],
            "usrp_set_clock_source": [p, text, size], "usrp_set_time_source": [p, text, size],
            "usrp_get_clock_source": [p, size, text, size], "usrp_get_time_source": [p, size, text, size],
            "usrp_set_master_clock_rate": [p, C.c_double, size],
            "usrp_get_master_clock_rate": [p, size, C.POINTER(C.c_double)],
            "usrp_set_rx_rate": [p, C.c_double, size], "usrp_get_rx_rate": [p, size, C.POINTER(C.c_double)],
            "usrp_set_rx_freq": [p, C.POINTER(TuneRequest), size, C.POINTER(TuneResult)],
            "usrp_get_rx_freq": [p, size, C.POINTER(C.c_double)],
            "usrp_set_rx_gain": [p, C.c_double, size, text],
            "usrp_get_rx_gain": [p, size, text, C.POINTER(C.c_double)],
            "usrp_set_rx_bandwidth": [p, C.c_double, size],
            "usrp_get_rx_bandwidth": [p, size, C.POINTER(C.c_double)],
            "usrp_set_rx_antenna": [p, text, size], "usrp_get_rx_antenna": [p, size, text, size],
            "usrp_get_time_now": [p, size, C.POINTER(C.c_int64), C.POINTER(C.c_double)],
            "usrp_get_time_last_pps": [p, size, C.POINTER(C.c_int64), C.POINTER(C.c_double)],
            "usrp_get_mboard_sensor_names": [p, size, C.POINTER(p)],
            "usrp_get_rx_sensor_names": [p, size, C.POINTER(p)],
            "usrp_get_mboard_sensor": [p, text, size, C.POINTER(p)],
            "usrp_get_rx_sensor": [p, text, size, C.POINTER(p)],
            "sensor_value_make": [C.POINTER(p)], "sensor_value_free": [C.POINTER(p)],
            "sensor_value_to_bool": [p, C.POINTER(C.c_bool)],
            "rx_streamer_make": [C.POINTER(p)], "rx_streamer_free": [C.POINTER(p)],
            "rx_metadata_make": [C.POINTER(p)], "rx_metadata_free": [C.POINTER(p)],
            "usrp_get_rx_stream": [p, C.POINTER(StreamArgs), p],
            "rx_streamer_max_num_samps": [p, C.POINTER(size)],
            "rx_streamer_issue_stream_cmd": [p, C.POINTER(StreamCommand)],
            "rx_streamer_recv": [p, C.POINTER(p), size, C.POINTER(p), C.c_double, C.c_bool, C.POINTER(size)],
            "rx_metadata_error_code": [p, C.POINTER(C.c_int)],
            "rx_metadata_has_time_spec": [p, C.POINTER(C.c_bool)],
            "rx_metadata_time_spec": [p, C.POINTER(C.c_int64), C.POINTER(C.c_double)],
            "rx_metadata_out_of_sequence": [p, C.POINTER(C.c_bool)],
        }
        if self.host == "windows":
            signatures["rx_metadata_end_of_burst"] = [p, C.POINTER(C.c_bool)]
        for name, args in signatures.items():
            fn = getattr(self.lib, "uhd_" + name, None)
            if fn is None:
                raise RuntimeError(f"{self.library} 缺少 UHD C 接口 uhd_{name}")
            fn.argtypes, fn.restype = args, C.c_int
            self.functions[name] = fn

    def check_runtime(self, settings):
        """Check symbols and metadata allocation without discovering a radio."""
        self.prepare_clock(settings)
        self._prepare_gain_control(settings)
        version = self.text("get_version_string")
        self.call("rx_metadata_make", C.byref(self.md))
        if self.host == "windows":
            default = Path(self.library).parents[1] / "share" / "uhd" / "images"
            folders = [Path(p) for p in os.environ.get("UHD_IMAGES_DIR", "").split(os.pathsep) if p] or [default]
            for name in ("usrp_b200_fw.hex", "usrp_b210_fpga.bin"):
                if not any((d / name).is_file() and (d / name).stat().st_size for d in folders):
                    raise RuntimeError(f"缺少 B210 镜像 {name}，请检查 UHD_IMAGES_DIR")
        return version

    def prepare_clock(self, settings):
        epoch = settings.get("pps_epoch", "device")
        self.tai_offset = settings.get("oai_tai_offset_s")
        validate_clock(self.host, epoch, self.tai_offset)
        if epoch in ("oai_tai", "paired_pps"):
            self.bind_pps_setter()

    def bind_pps_setter(self):
        """Resolve the optional UHD setter without modifying the timekeeper."""
        setter = getattr(self.lib, "uhd_usrp_set_time_next_pps", None)
        if setter is None:
            raise RuntimeError("当前 UHD 缺少 uhd_usrp_set_time_next_pps")
        setter.argtypes = (C.c_void_p, C.c_int64, C.c_double, C.c_size_t)
        setter.restype = C.c_int
        self.functions["usrp_set_time_next_pps"] = setter

    def _prepare_gain_control(self, settings):
        """Resolve the optional AGC setter before discovery, without calling it."""
        if "rx_gain_control" not in settings:
            return False
        if not isinstance(settings["rx_gain_control"], dict):
            raise ValueError("rx_gain_control 必须是字典")
        setter = getattr(self.lib, "uhd_usrp_set_rx_agc", None)
        if setter is None:
            raise RuntimeError("当前 UHD 缺少 uhd_usrp_set_rx_agc")
        setter.argtypes = (C.c_void_p, C.c_bool, C.c_size_t)
        setter.restype = C.c_int
        self.functions["usrp_set_rx_agc"] = setter
        return True

    def call(self, name, *args):
        code = self.functions[name](*args)
        if code:
            error = C.create_string_buffer(2048)
            self.functions["get_last_error"](error, len(error))
            raise RuntimeError(f"UHD {name} ({code}): {error.value.decode(errors='replace')}")

    def text(self, name, *args):
        value = C.create_string_buffer(4096)
        self.call(name, *args, value, len(value))
        return value.value.decode(errors="replace")

    def number(self, name, *args):
        value = C.c_double()
        self.call(name, *args, C.byref(value))
        return value.value

    def set_rx_gain_db(self, gain_db):
        """Write channel 0 once. The controller times and verifies readback separately."""
        if type(gain_db) is not int or not 0 <= gain_db <= 76:
            raise ValueError("RX 增益须为 0 到 76 dB 的整数")
        if not self.usrp or not self.started or self._stop_attempted:
            raise RuntimeError("仅在接收流运行时可调节 RX 增益")
        self.call("usrp_set_rx_gain", self.usrp, gain_db, 0, b"")

    def read_rx_gain_db(self):
        """Allow the final readback after end of burst, before releasing the USRP."""
        if not self.usrp:
            raise RuntimeError("回读 RX 增益需要有效的 USRP 句柄")
        # Leave a missing output distinguishable from a valid 0 dB readback.
        gain = C.c_double(math.nan)
        self.call("usrp_get_rx_gain", self.usrp, 0, b"", C.byref(gain))
        if not math.isfinite(gain.value) or not 0 <= gain.value <= 76:
            raise RuntimeError(f"UHD 回读的 RX 增益无效（{gain.value} dB）")
        return gain.value

    def vector(self, name, *args):
        handle = C.c_void_p()
        self.call("string_vector_make", C.byref(handle))
        try:
            self.call(name, *args, C.byref(handle))
            count = C.c_size_t()
            self.call("string_vector_size", handle, C.byref(count))
            return [self.text("string_vector_at", handle, i) for i in range(count.value)]
        finally:
            self.call("string_vector_free", C.byref(handle))

    def sensor(self, name, board=True):
        prefix = "usrp_get_mboard_sensor" if board else "usrp_get_rx_sensor"
        if name not in self.vector(prefix + "_names", self.usrp, 0):
            return None
        value, handle = C.c_bool(), C.c_void_p()
        self.call("sensor_value_make", C.byref(handle))
        try:
            self.call(prefix, self.usrp, name.encode(), 0, C.byref(handle))
            self.call("sensor_value_to_bool", handle, C.byref(value))
            return value.value
        finally:
            self.call("sensor_value_free", C.byref(handle))

    def hardware_time(self, pps=False):
        full, frac = C.c_int64(), C.c_double()
        self.call("usrp_get_time_last_pps" if pps else "usrp_get_time_now",
                  self.usrp, 0, C.byref(full), C.byref(frac))
        return full.value, frac.value

    def wait_for_pps(self, previous, stop):
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if stop.wait(.01):
                raise InterruptedError("PPS 等待已中断")
            current = self.hardware_time(pps=True)
            if current != previous:
                return current
        raise RuntimeError("未检测到外部 PPS 跳变，请检查 time_source 与 PPS 接线")

    def host_tai_after_pps(self, shift_ms):
        # Windows uses UTC plus the gNB's measured kernel offset, never a guessed leap count.
        if self.host == "windows":
            now = time.time_ns() + self.tai_offset * 10**9
        else:
            now = time.clock_gettime_ns(time.CLOCK_TAI)
        seconds, phase_ns = divmod(now + shift_ms * 10**6, 10**9)
        if phase_ns >= 980_000_000:
            raise RuntimeError("PPS 临近 TAI 秒编号边界，请在收发两端选用相同的 500 ms 或 0 ms 偏移")
        return seconds

    def sync_oai_tai(self, previous, stop, shift_ms=0, *, master_clock_hz):
        # Match OAI 9b8843b usrp_sync_pps: sample host TAI just after PPS and
        # load that integer second on the following PPS edge.
        if not math.isfinite(master_clock_hz) or master_clock_hz < 1e6:
            raise RuntimeError("无法用无效的 B210 主时钟频率校验 PPS")

        def error_ticks(readback, label):
            # Subtract the integer epoch BEFORE adding the fraction. UHD can
            # return (label - 1, 0.99999999...) after rounding to device ticks.
            full, frac = readback
            return ((full - label) + frac) * master_clock_hz

        seconds = self.host_tai_after_pps(shift_ms)
        if stop.is_set():
            raise InterruptedError("PPS 纪元设置已中断")
        if self.hardware_time(pps=True) != previous:
            raise RuntimeError("无法在当前 PPS 周期内设置 OAI 纪元")
        self.call("usrp_set_time_next_pps", self.usrp, seconds, 0.0, 0)
        first = self.wait_for_pps(previous, stop)
        first_label = self.host_tai_after_pps(shift_ms) - 1
        first_error = error_ticks(first, first_label)
        if first_label not in (seconds, seconds + 1) or not abs(first_error) <= 1:
            raise RuntimeError("PPS 回读与 OAI 纪元不匹配")
        second = self.wait_for_pps(first, stop)
        verified_host_tai = self.host_tai_after_pps(shift_ms)
        second_label = verified_host_tai - 1
        second_error = error_ticks(second, second_label)
        if second_label != first_label + 1 or not abs(second_error) <= 1:
            raise RuntimeError("OAI 纪元下相邻 PPS 时间不连续")
        return {"mode": "oai_tai", "armed_seconds": seconds, "verified_pps_seconds": second_label,
                "pps_readback": [first, second], "pps_error_ticks": [first_error, second_error],
                "verified_host_tai_seconds": verified_host_tai, "tai_shift_ms": shift_ms}

    def open(self, settings, stop):
        self.rx_error = None
        self.prepare_clock(settings)
        gain_control = self._prepare_gain_control(settings)
        paired = settings.get("pps_epoch") == "paired_pps"
        if paired and (settings["clock_source"], settings["time_source"]) != ("external", "external"):
            raise ValueError("双机 PPS 需要外部 10 MHz 和 PPS")
        args = settings["device_args"]
        if settings["serial"]:
            args += ",serial=" + settings["serial"]
        devices = self.vector("usrp_find", args.encode())
        if len(devices) != 1:
            raise RuntimeError(f"需要唯一 B210；找到 {len(devices)} 台匹配设备，请检查 serial、USB 和设备占用")
        if paired and (not settings["serial"] or "serial=" + settings["serial"] not in devices[0].split(",")):
            raise RuntimeError("双机 PPS 接收设备序列号不符")
        address = args if paired else args + "," + devices[0]
        self.call("usrp_make", C.byref(self.usrp), address.encode())
        board = self.text("usrp_get_mboard_name", self.usrp, 0)
        if "B210" not in board:
            raise RuntimeError(f"所选设备不是 B210：{board}")
        self.call("usrp_set_clock_source", self.usrp, settings["clock_source"].encode(), 0)
        self.call("usrp_set_time_source", self.usrp, settings["time_source"].encode(), 0)
        if settings["master_clock_rate_hz"]:
            self.call("usrp_set_master_clock_rate", self.usrp, settings["master_clock_rate_hz"], 0)
        self.call("usrp_set_rx_rate", self.usrp, settings["sample_rate_hz"], 0)
        tune = TuneRequest(settings["center_freq_hz"], 65, 0, 65, 0, b"")
        self.call("usrp_set_rx_freq", self.usrp, C.byref(tune), 0, C.byref(TuneResult()))
        if gain_control:
            self.call("usrp_set_rx_agc", self.usrp, False, 0)
        self.call("usrp_set_rx_gain", self.usrp, settings["rx_gain_db"], 0, b"")
        self.call("usrp_set_rx_bandwidth", self.usrp, settings["bandwidth_hz"], 0)
        self.call("usrp_set_rx_antenna", self.usrp, settings["rx_antenna"].encode(), 0)
        # Bounded wait; unknown lock state must not be treated as confirmed.
        for _ in range(30):
            if stop.is_set():
                raise InterruptedError("采集启动已中断")
            reference = self.sensor("ref_locked")
            lo = self.sensor("lo_locked", board=False)
            if (settings["clock_source"] != "external" or reference is True) and lo is not False:
                break
            stop.wait(.1)
        else:
            raise RuntimeError("参考或接收 LO 未锁定；请检查 clock_source 和外部 10 MHz")
        pps = None
        epoch = None
        master_clock_hz = self.number("usrp_get_master_clock_rate", self.usrp, 0)
        if settings["time_source"] == "external" and not paired:
            edge = self.wait_for_pps(self.hardware_time(pps=True), stop)
            pps = True
            if settings.get("pps_epoch") == "oai_tai":
                epoch = self.sync_oai_tai(edge, stop, settings.get("pps_tai_shift_ms", 0),
                                          master_clock_hz=master_clock_hz)
                epoch["clock_basis"] = "CLOCK_TAI" if self.host == "linux" else "UTC+offset"
                epoch["oai_tai_offset_s"] = self.tai_offset
        actual = {"device_address": devices[0], "board": board,
                  "platform": self.host,
                  "uhd_version": self.text("get_version_string"),
                  "sample_rate_hz": self.number("usrp_get_rx_rate", self.usrp, 0),
                  "center_freq_hz": self.number("usrp_get_rx_freq", self.usrp, 0),
                  "rx_gain_db": self.read_rx_gain_db() if gain_control else
                                self.number("usrp_get_rx_gain", self.usrp, 0, b""),
                  "bandwidth_hz": self.number("usrp_get_rx_bandwidth", self.usrp, 0),
                  "master_clock_rate_hz": master_clock_hz,
                  "rx_antenna": self.text("usrp_get_rx_antenna", self.usrp, 0),
                  "clock_source": self.text("usrp_get_clock_source", self.usrp, 0),
                  "time_source": self.text("usrp_get_time_source", self.usrp, 0),
                  "ref_locked": reference, "lo_locked": lo, "pps_detected": pps, "pps_epoch": epoch}
        if epoch and (actual["clock_source"], actual["time_source"]) != ("external", "external"):
            raise RuntimeError("OAI 纪元模式未能回读外部时钟和时间源")
        if not all(math.isfinite(actual[k]) for k in ("sample_rate_hz", "center_freq_hz", "rx_gain_db", "bandwidth_hz", "master_clock_rate_hz")):
            raise RuntimeError("UHD 回读了非有限射频参数")
        if actual["sample_rate_hz"] <= 0:
            raise RuntimeError("UHD 回读的采样率无效")
        self.call("rx_streamer_make", C.byref(self.rx))
        self.call("rx_metadata_make", C.byref(self.md))
        self._recv_args = _ReceiveArgs(self.md)
        channel = C.c_size_t(0)
        stream = StreamArgs(b"sc16", b"sc16", b"", C.pointer(channel), 1)
        self.call("usrp_get_rx_stream", self.usrp, C.byref(stream), self.rx)
        packet = C.c_size_t()
        self.call("rx_streamer_max_num_samps", self.rx, C.byref(packet))
        actual["max_packet_samples"] = packet.value
        self.buffer = C.create_string_buffer(settings["block_samples"] * 4)
        self._recording = None
        self.finite_samples = 0
        self.end_of_burst = None
        if paired:
            if __package__:
                from . import pps_pair
            else:
                import pps_pair
            prs20 = "prs20_rb" in settings
            expected = pps_pair.HZ if prs20 else pps_pair.HZ/2
            if abs(actual["sample_rate_hz"] - expected) >= 0.5:
                raise RuntimeError("双机 PPS 采样率回读错误")
            if prs20 and (not math.isclose(master_clock_hz, actual["sample_rate_hz"], rel_tol=1e-12)
                          or actual["lo_locked"] is not True or actual["rx_antenna"] != "TX/RX"
                          or any(abs(actual[k] - settings[k]) >= .5 for k in
                                 ("center_freq_hz", "bandwidth_hz", "rx_gain_db"))):
                raise RuntimeError("PRS20 配对前接收参数核对失败")
            self.check_paired_lock()
            actual["pps_epoch"] = pps_pair.sync_capture(self, settings, stop)
            actual["pps_detected"] = True
            self.paired = True
        return actual

    def check_paired_lock(self):
        if (self.text("usrp_get_clock_source", self.usrp, 0) != "external"
                or self.text("usrp_get_time_source", self.usrp, 0) != "external"
                or self.sensor("ref_locked") is not True
                or self.sensor("lo_locked", board=False) is False
                or not abs(self.number("usrp_get_master_clock_rate", self.usrp, 0) - 30_720_000) < .5):
            raise RuntimeError("双机 PPS 时钟配置改变或失锁")

    def start(self):
        if getattr(self, "paired", False):
            self.check_paired_lock()
        full, frac = self.hardware_time()
        frac += .2
        full += int(frac)
        mode = NUM_SAMPS_AND_DONE if self.finite_samples else START_CONTINUOUS
        command = StreamCommand(mode, self.finite_samples, False, full, frac % 1)
        self.call("rx_streamer_issue_stream_cmd", self.rx, C.byref(command))
        self._stop_attempted = False
        self.started = True

    def prepare_buffered(self, samples):
        """Reserve independent destinations before starting a short recording."""
        if self.started or not 0 < samples <= MAX_BUFFERED_BYTES // 4:
            raise ValueError("内存暂存容量无效或接收已经开始")
        # The byte views in the deferred writer keep this allocation alive.
        self.buffer = C.create_string_buffer(samples * 4)
        self._recording = memoryview(self.buffer).cast("B").toreadonly()
        self._offset = 0
        # B210's 28-bit finite count covers the whole 256 MiB sc16 budget.
        # Keep the existing continuous mode for Linux and asynchronous recordings.
        self.finite_samples = samples if getattr(self, "host", None) == "windows" else 0

    def receive(self, count):
        view = self._recording
        offset = 0 if view is None else self._offset
        if not isinstance(count, int) or count < 1 or count * 4 > C.sizeof(self.buffer) - offset:
            raise ValueError("接收请求超出可写 IQ 缓冲区")
        a = self._recv_args
        if a is None:  # Also support callers providing pre-initialized handles.
            a = self._recv_args = _ReceiveArgs(self.md)
        a.address.value = C.addressof(self.buffer) + offset
        # Never accept stale output values on a short or failed native call.
        a.received.value = 0
        a.code.value, a.sequence.value, a.timed.value = -1, True, False
        a.full.value, a.frac.value = -1, -1.
        call = self.call
        begin = time.perf_counter_ns()
        try:
            call("rx_streamer_recv", self.rx, a.p_address, count, a.p_md, 1.0, False, a.p_received)
        finally:
            self.last_recv = (begin, time.perf_counter_ns(), a.received.value)
        call("rx_metadata_error_code", self.md, a.p_code)
        call("rx_metadata_out_of_sequence", self.md, a.p_sequence)
        if a.code.value or a.sequence.value:
            self.rx_error = dict(code=a.code.value, out_of_sequence=a.sequence.value,
                                 returned=a.received.value)
            if a.code.value == 8:
                # Read the error metadata in place. Never issue another recv
                # or infer a lost-sample count from this timestamp alone.
                try:
                    call("rx_metadata_has_time_spec", self.md, a.p_timed)
                    self.rx_error["has_time_spec"] = a.timed.value
                    if a.timed.value:
                        call("rx_metadata_time_spec", self.md, a.p_full, a.p_frac)
                        if a.full.value < 0 or not 0 <= a.frac.value < 1:
                            raise ValueError("invalid overflow timestamp")
                        self.rx_error.update(time_full_s=a.full.value, time_frac_s=a.frac.value)
                except Exception as exc:
                    self.rx_error["diagnostic_error"] = str(exc)
            raise RuntimeError(f"RX_METADATA code={a.code.value} out_of_sequence={a.sequence.value}；停止保存，未将间断拼接为连续 IQ")
        call("rx_metadata_has_time_spec", self.md, a.p_timed)
        if not a.timed.value or not 0 < a.received.value <= count:
            raise RuntimeError("接收块缺少硬件时间戳或样本数无效")
        call("rx_metadata_time_spec", self.md, a.p_full, a.p_frac)
        size = a.received.value * 4
        if view is None:
            # Asynchronous disk writes can outlive the next read of this buffer.
            data = C.string_at(a.address, size)
        else:
            # Short reads advance by what UHD actually returned, never by count.
            self._offset += size
            data = view[offset:self._offset]
            if self.finite_samples and self._offset == self.finite_samples * 4:
                # Check the terminal read only. One packet can span several recv calls.
                eob = C.c_bool()
                self.call("rx_metadata_end_of_burst", self.md, C.byref(eob))
                self.end_of_burst = eob.value
                if self.end_of_burst:
                    self.started = False
        return data, a.full.value, a.frac.value

    def stop_stream(self):
        """Stop production before file I/O. Keep native handles until cleanup."""
        if self.started:
            self._stop_attempted = True
            self.call("rx_streamer_issue_stream_cmd", self.rx, C.byref(StreamCommand(STOP_CONTINUOUS, 0, True, 0, 0)))
            self.started = False

    def _release_event(self, function, stage, errors):
        if self.release_log is None:
            return
        try:
            self.release_log.write(f"UHD_RELEASE {function} {stage} t_ns={time.perf_counter_ns()}\n")
            self.release_log.flush()
        except Exception as exc:
            # A broken log must never skip native cleanup.
            errors.append(f"release log: {exc}")
            self.release_log = None

    def close(self):
        errors = []
        # Explicit STOP retries belong before file I/O, not inside native teardown.
        if self.started and not self._stop_attempted:
            try:
                self.stop_stream()
            except Exception as exc:
                errors.append(str(exc))
        self.started = False
        for field, function in (("md", "rx_metadata_free"), ("rx", "rx_streamer_free"), ("usrp", "usrp_free")):
            handle = getattr(self, field)
            if handle.value:
                # Transfer ownership once, even if a native free returns an error
                # without clearing its input pointer. Never retry a stale handle.
                setattr(self, field, C.c_void_p())
                self._release_event(function, "begin", errors)
                try:
                    self.call(function, C.byref(handle))
                except Exception as exc:
                    self._release_event(function, "error", errors)
                    errors.append(f"{function}: {exc}")
                else:
                    self._release_event(function, "ok", errors)
        if errors:
            raise RuntimeError("UHD 清理失败：" + "; ".join(errors))
