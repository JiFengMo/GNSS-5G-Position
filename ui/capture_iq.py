#!/usr/bin/env python3
"""Raw B210 capture on Windows and Linux. Use --check-runtime for a device-free test.

Normal captures write IQ, metadata, block and timing logs. --timing-only
receives into memory and writes diagnostics without any IQ. No demodulation or UI.
"""
from __future__ import annotations

import argparse
from collections import deque
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import faulthandler
import gc
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import sys
import threading
import time
import uuid

if __package__:
    from . import pps_pair, rx_gain_control
    from .uhd_iq import MAX_BUFFERED_BYTES, UHDReceiver, resolve_platform, validate_clock
else:
    import pps_pair
    import rx_gain_control
    from uhd_iq import MAX_BUFFERED_BYTES, UHDReceiver, resolve_platform, validate_clock

ROOT = Path(__file__).resolve().parents[1]
KEYS = {"device_args", "serial", "clock_source", "time_source", "rx_antenna", "center_freq_hz",
        "sample_rate_hz", "master_clock_rate_hz", "bandwidth_hz", "rx_gain_db", "duration_s",
        "block_samples", "queue_blocks", "record_dir", "ssb_scs_khz", "ssb_period_ms",
        "ssb_freq_offset_hz", "target_pci", "nr_band"}
NUMBERS = KEYS - {"device_args", "serial", "clock_source", "time_source", "rx_antenna", "record_dir"}


def settings_from_file(path, root=ROOT):
    path = Path(path).resolve()
    text = path.read_text(encoding="utf-8-sig")
    job = {}
    for no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"{path}:{no}: 需要 key = value")
        key, value = (part.strip() for part in line.split("=", 1))
        if key in job or (not value and key != "serial"):
            raise ValueError(f"{path}:{no}: 重复配置项或值为空")
        job[key] = value
    paired = job.get("pps_epoch") == "paired_pps"
    supplied = set(job) - {"pps_epoch", "pps_tai_shift_ms"}
    if paired:
        if "prs20_rb" in job:
            if job["prs20_rb"] not in ("24", "48"):
                raise ValueError("prs20_rb 仅支持 24 或 48")
            supplied.remove("prs20_rb")
            job["prs20_rb"] = int(job["prs20_rb"])
        for key in ("pps_local_ip", "pps_peer_ip"):
            if key not in job:
                raise ValueError(f"paired_pps 需要 {key}")
            job[key] = pps_pair.lab_ip(job[key])
            supplied.remove(key)
        if job["pps_local_ip"] == job["pps_peer_ip"]:
            raise ValueError("PPS 本机和对端地址不能相同")
    if supplied != KEYS:
        raise ValueError(f"采集配置存在未知/缺失项：{sorted(supplied ^ KEYS)}")
    job.setdefault("pps_epoch", "device")
    tai_shift = job.get("pps_tai_shift_ms", "0")
    if tai_shift not in ("0", "500") or (tai_shift != "0" and job["pps_epoch"] != "oai_tai"):
        raise ValueError("pps_tai_shift_ms 可选 0 或 500，非零值要求 pps_epoch=oai_tai")
    job["pps_tai_shift_ms"] = int(tai_shift)
    for key in NUMBERS:
        job[key] = float(job[key])
        if not math.isfinite(job[key]):
            raise ValueError(f"{key} 必须为有限数值")
    for key in ("block_samples", "queue_blocks", "ssb_scs_khz", "ssb_period_ms", "target_pci", "nr_band"):
        if job[key] != int(job[key]):
            raise ValueError(f"{key} 必须为整数")
        job[key] = int(job[key])
    if not 1e6 <= job["sample_rate_hz"] <= 61.44e6 or not 0 < job["duration_s"] <= 60:
        raise ValueError("采样率需在 1～61.44 Msps，采集时长需在 (0,60] 秒")
    if not 70e6 <= job["center_freq_hz"] <= 6e9 or not 0 <= job["rx_gain_db"] <= 76:
        raise ValueError("B210 中心频率或接收增益超出允许范围")
    if not 0 < job["bandwidth_hz"] <= 56e6 or not 0 <= job["master_clock_rate_hz"] <= 61.44e6:
        raise ValueError("接收带宽/主时钟无效；主时钟 0 表示由 UHD 选择")
    if not 4096 <= job["block_samples"] <= 1048576 or not 2 <= job["queue_blocks"] <= 128:
        raise ValueError("block_samples 需在 4096～1048576，queue_blocks 需在 2～128")
    if job["block_samples"] * job["queue_blocks"] * 4 > 512 * 1024**2:
        raise ValueError("采集队列不得超过 512 MiB")
    if job["ssb_scs_khz"] not in (15, 30) or job["ssb_period_ms"] not in (5, 10, 20, 40, 80, 160):
        raise ValueError("SSB SCS/周期提示值无效")
    if not -1 <= job["target_pci"] <= 1007 or job["nr_band"] < -1:
        raise ValueError("target_pci/nr_band 提示值无效")
    if any(job[k] not in ("internal", "external") for k in ("clock_source", "time_source")):
        raise ValueError("clock_source/time_source 可选 internal 或 external")
    if job["pps_epoch"] not in ("device", "oai_tai", "paired_pps"):
        raise ValueError("pps_epoch 可选 device、oai_tai 或 paired_pps")
    if job["pps_epoch"] != "device" and (job["clock_source"], job["time_source"]) != ("external", "external"):
        raise ValueError(f"pps_epoch={job['pps_epoch']} 要求外部 10 MHz 和 PPS")
    if paired:
        expected_fs = pps_pair.HZ if "prs20_rb" in job else pps_pair.HZ/2
        if not job["serial"] or job["master_clock_rate_hz"] != pps_pair.HZ or job["sample_rate_hz"] != expected_fs:
            raise ValueError(f"paired_pps 需要指定接收设备序列号、30.72 MHz 主时钟和 {expected_fs/1e6:g} MS/s 采样率")
        if "prs20_rb" in job and (job["bandwidth_hz"], job["center_freq_hz"], job["rx_antenna"]) != (
                20_000_000, 3_604_800_000, "TX/RX"):
            raise ValueError("PRS20 要求 20 MHz 通带、3604.8 MHz 调谐和 TX/RX 端口")
    if job["rx_antenna"] not in ("RX2", "TX/RX") or not re.fullmatch(r"[A-Za-z0-9_-]*", job["serial"]):
        raise ValueError("rx_antenna 或 serial 无效")
    if any(p.strip().split("=", 1)[0] == "serial" for p in job["device_args"].split(",")):
        raise ValueError("序列号请填写独立的 serial 项，不要放入 device_args")
    relative = Path(job["record_dir"])
    log_root = (Path(root) / "log").resolve()
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("record_dir 必须为 log/ 下的相对目录，不能含 ..")
    directory = (log_root / relative).resolve()
    if log_root not in directory.parents:
        raise ValueError("采集目录必须位于工程 log/ 内")
    return job, directory, text


def usb_release_warning(host, device_args):
    """Warn on the observed Windows combination without altering experiment inputs."""
    if host == "windows":
        options = {}
        for item in device_args.split(","):
            key, _, value = item.partition("=")
            options[key.strip()] = value.strip()
        frames = options.get("num_recv_frames")
        if options.get("recv_frame_size") == "16360" and frames in ("128", "256"):
            return (f"警告：Windows B210 在 recv_frame_size=16360、num_recv_frames={frames} 下"
                    "曾在释放设备时崩溃。建议优先使用 64 并核对溢出和退出码。当前配置未自动更改。")
    return None


def ensure_space(directory, samples):
    existing = Path(directory)
    while not existing.exists():
        existing = existing.parent
    # Include room for metadata, packet index and final status on disk-full.
    required = samples * 4 + 64 * 1024**2
    if shutil.disk_usage(existing).free < required:
        raise OSError(f"磁盘空间不足；至少需要约 {required / 1024**2:.1f} MiB")


def check_memory_limit(samples):
    if samples * 4 > MAX_BUFFERED_BYTES:
        raise ValueError("内存暂存模式最多保存 256 MiB 原始 IQ，请缩短录制时间")


def sample_tick(full, fraction, rate):
    if (not isinstance(full, int) or full < 0 or not 0 <= fraction < 1
            or not math.isfinite(rate) or rate <= 0):
        raise RuntimeError("无效的硬件时间戳")
    # Use the exact binary ratios of both UHD doubles. Avoid a float addition
    # (large epochs lose fractional ticks) and a Decimal context per block.
    f, d = fraction.as_integer_ratio()
    r, s = rate.as_integer_ratio()
    denom = d * s
    value = ((full * d + f) * r + denom // 2) // denom
    if not 0 <= value <= 2**64 - 1:
        raise RuntimeError("硬件采样计数超出 uint64 范围")
    return value


def timestamp_grid(actual, paired):
    """Use the B210 master clock when a sample spans an integer number of ticks."""
    fs = actual["sample_rate_hz"]
    master = actual.get("master_clock_rate_hz", 0)
    step = round(master / fs)
    if step > 0 and math.isclose(master, step * fs, rel_tol=1e-12) and (
            not paired or (step in (1, 2) and abs(master - pps_pair.HZ) < .5)):
        return master, step
    if paired:
        raise RuntimeError("双机 PPS 模式要求 30.72 MHz 主时钟和每样点 1 或 2 个时钟周期")
    return fs, 1


def atomic_json(path, value):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)


class DeferredBlocks:
    """One producer and no consumer until STOP, also used by timing-only."""
    def __init__(self):
        self.blocks = []

    def write(self, data, full, fraction, tick):
        if len(self.blocks) >= 65536:
            raise RuntimeError("内存暂存描述符已满；停止采集，未静默丢弃 IQ")
        self.blocks.append((data, full, fraction, tick))


class DiskWriter:
    """One bounded queue; disk stalls never block RX without detection."""
    def __init__(self, directory, blocks, *, deferred=False, progress=None):
        # The acquisition target bounds deferred IQ bytes. Bound descriptors too
        # in case the radio repeatedly returns unusually small fragments.
        self.pending = DeferredBlocks() if deferred else None
        self.queue = None if deferred else queue.Queue(blocks)
        self.done = threading.Event()
        self.error = None
        self.samples = 0
        self.blocks = 0
        self.directory = directory
        self.progress = progress
        self.thread = None
        if not deferred:
            self.thread = threading.Thread(target=self.work, name="iq-writer")
            self.thread.start()

    def write(self, data, full, fraction, tick):
        if self.error:
            raise OSError("写入线程失败：" + str(self.error))
        if self.pending is not None:
            self.pending.write(data, full, fraction, tick)
            return
        try:
            self.queue.put_nowait((data, full, fraction, tick))
        except queue.Full:
            raise RuntimeError("磁盘写入队列已满；停止采集，未静默丢弃 IQ") from None

    def _items(self):
        if self.pending is not None:
            yield from self.pending.blocks
            return
        while not self.done.is_set() or not self.queue.empty():
            try:
                yield self.queue.get(timeout=.1)
            except queue.Empty:
                continue

    def work(self):
        try:
            with (self.directory / "capture.c16").open("xb") as raw, (self.directory / "blocks.csv").open("x", newline="", encoding="utf-8") as index:
                rows = csv.writer(index)
                rows.writerow(("block", "file_offset_bytes", "samples", "hardware_sample", "time_full_s", "time_frac_s"))
                next_report = time.monotonic() + 1
                for data, full, fraction, tick in self._items():
                    if raw.write(data) != len(data):
                        raise OSError("IQ 文件短写")
                    rows.writerow((self.blocks, self.samples * 4, len(data) // 4, str(tick), str(full), repr(fraction)))
                    self.samples += len(data) // 4
                    self.blocks += 1
                    if self.progress and not self.done.is_set() and time.monotonic() >= next_report:
                        self.progress(self)
                        next_report = time.monotonic() + 1
                raw.flush(); os.fsync(raw.fileno())
                index.flush(); os.fsync(index.fileno())
        except Exception as exc:
            self.error = exc

    def finish(self):
        self.done.set()
        if self.thread is None:
            self.work()
        else:
            self.thread.join()
        if self.error:
            raise OSError("IQ/索引写入失败：" + str(self.error))


@contextmanager
def fault_log(stream):
    """Keep the file descriptor open for native faults without replacing an existing handler."""
    if faulthandler.is_enabled() or threading.current_thread() is not threading.main_thread():
        yield
        return
    faulthandler.enable(file=stream)
    try:
        yield
    finally:
        faulthandler.disable()


def save_timings(directory, trace):
    """Last calls, including a failed receive. No IQ is written here."""
    with (directory / "rx_timing.csv").open("x", newline="", encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow(("offset_samples", "requested", "returned", "between_uhd_ns",
                       "uhd_ns", "after_uhd_ns", "receive_ok", "timestamp_tick", "accepted"))
        rows.writerows(trace)


class PrsPeakGuard:
    """Inspect both sc16 components, including intervals outside the PRS windows."""
    limit = 29491  # about 90% FS, not an RF input-power measurement

    def __init__(self, q):
        import numpy as np
        if type(q) is not int or q not in pps_pair.PRS_POWER_Q:
            raise ValueError("unknown PRS power guard profile")
        self.frombuffer = np.frombuffer
        self.state = dict(q=q, limit=self.limit, samples_checked=0, peak=0, tripped=False)

    def inspect(self, data):
        a = self.frombuffer(data, dtype="<i2")
        peak = max(-int(a.min()), int(a.max()))
        self.state["samples_checked"] += len(a)//2
        self.state["peak"] = max(peak, self.state["peak"])
        if peak >= self.limit:
            self.state["tripped"] = True
        return self.state["tripped"]


def capture(settings, directory, config_text, stop, radio_factory=UHDReceiver):
    """radio_factory is injectable by unit tests only; CLI always uses real UHD."""
    rx_gain_control.validate(settings)
    if "prs_gain_rx_db" in settings or "prs_gain_tx_qdb" in settings:
        pps_pair.check_prs_gain(settings)
    timing_only = settings.get("timing_only", False)
    buffered = settings.get("buffer_in_memory", False) or timing_only
    if timing_only and settings.get("pps_epoch", "device") != "device":
        raise ValueError("只记性能仅支持单机设备时间，不配对或设置 PPS 秒号")
    if buffered:
        check_memory_limit(math.ceil(settings["sample_rate_hz"] * settings["duration_s"]))
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "config.f").write_text(config_text, encoding="utf-8")
    result = {"schema": 1, "kind": "raw_iq_capture", "status": "initializing", "complete": False,
              "continuous_prefix": False, "format": "sc16_le", "layout": "I0,Q0,I1,Q1,...",
              "bytes_per_complex_sample": 4, "channels": 1, "cpu_format": "sc16", "wire_format": "sc16",
              "started_utc": datetime.now(timezone.utc).isoformat(), "requested": settings,
              "actual": None, "target_samples": 0, "samples_received": 0, "samples_written": 0,
              "blocks_written": 0, "first_hardware_sample": None, "first_time_full_s": None,
              "first_time_frac_s": None, "absolute_utc_known": False, "error": None}
    if timing_only:
        result.update(kind="rx_timing_only", benchmark_passed=False)
    guard = PrsPeakGuard(settings["prs_power_q"]) if "prs_power_q" in settings else None
    if guard:
        result["prs_guard"] = guard.state
    manifest = directory / ("timing.json" if timing_only else "capture.json")
    atomic_json(manifest, result)
    radio = writer = control = None
    resume_gc = False
    trace = deque(maxlen=2048)
    last_end = None
    expected = None
    code = 1
    with (directory / "capture.log").open("x", encoding="utf-8") as log, fault_log(log):
        def report(message):
            print(message, flush=True)
            log.write(message + "\n"); log.flush()

        def progress(active_writer):
            # No console or manifest I/O on the receiving thread during streaming.
            snapshot = dict(result, samples_written=active_writer.samples, blocks_written=active_writer.blocks)
            atomic_json(manifest, snapshot)
            report(f"已接收 {snapshot['samples_received'] / fs:.2f}/{target / fs:.2f} 秒；"
                   f"写入 {active_writer.samples*4/1e6:.1f} MB；队列 {active_writer.queue.qsize()} 块")

        def fail(exc):
            nonlocal code
            result["error"] = "; ".join(filter(None, (result["error"], str(exc))))
            code = 1

        try:
            report(("单机接收性能日志目录：" if timing_only else "原始 IQ 采集目录：") + str(directory))
            radio = radio_factory()
            if hasattr(radio, "release_log"):
                radio.release_log = log
            warning = usb_release_warning(getattr(radio, "host", None), settings["device_args"])
            if warning:
                report(warning)
            actual = radio.open(settings, stop)
            result["actual"] = actual
            if settings.get("pps_epoch") == "paired_pps":
                state = actual["pps_epoch"]
                if "prs_gain_rx_db" in settings and not (
                        state.get("prs_power_q") == 184
                        and state.get("prs_gain_rx_db") == actual.get("rx_gain_db") == settings["prs_gain_rx_db"]):
                    raise RuntimeError("PRS 接收增益回读或配对档位不匹配")
                if "prs_gain_tx_qdb" in settings or "prs_gain_tx_qdb" in state:
                    txq = state.get("prs_gain_tx_qdb")
                    if type(txq) is not int or txq != settings.get("prs_gain_tx_qdb"):
                        raise RuntimeError("PRS 发射增益配对档位不匹配")
                    report(f"PRS 配对 TX 请求 {txq / 4:.2f} dB，RX 回读 {actual['rx_gain_db']:.2f} dB")
                report(f"双机 PPS 通过，session_id={state['session_id']}，0 至 11 秒最大差值 "
                       f"{state['max_pair_difference_ticks']} tick，首个发送块计数 {state['first_tx_tick']}")
                atomic_json(manifest, result)
            fs = actual["sample_rate_hz"]
            if not math.isfinite(fs) or not 1e6 <= fs <= 61.44e6 + 1:
                raise RuntimeError("实际采样率超出当前原始采集范围")
            grid_hz, step = timestamp_grid(actual, settings.get("pps_epoch") == "paired_pps")
            result.update(timestamp_rate_hz=grid_hz, ticks_per_sample=step)
            target = int(math.floor(fs * settings["duration_s"] + .5))
            if target < 1:
                raise RuntimeError("采集时长不足一个复数样本")
            result["target_samples"] = target
            ensure_space(directory, 0 if timing_only else target)
            report(f"实际采样率 {fs:.17g} S/s，中心频率 {actual['center_freq_hz']:.17g} Hz；目标 {target} 个复数样本（约 {target*4/1e6:.1f} MB）")
            if buffered:
                check_memory_limit(target)
                if hasattr(radio, "prepare_buffered"):
                    radio.prepare_buffered(target)
                    result["reserved_iq_bytes"] = target * 4
            result["finite_samples"] = getattr(radio, "finite_samples", 0)
            short_pilot = settings.get("pps_epoch") == "paired_pps" and settings["duration_s"] <= 2
            if not timing_only:
                writer = DiskWriter(directory, settings["queue_blocks"], deferred=buffered,
                                    progress=None if buffered or short_pilot else progress)
            # Timing runs retain the same read-only views but never create a writer.
            sink = DeferredBlocks() if timing_only else writer
            write_block = sink.write
            if "rx_gain_control" in settings:
                control = rx_gain_control.Controller(settings, actual, directory, radio, stop,
                                                     target, grid_hz, step, sample_tick)
                control.start()
                report(f"RX 增益控制 {control.cfg['mode']}，初始回读 {control.initial:g} dB，"
                       f"额外保护时间 {control.cfg['settle_ms']} ms")
            # Cyclic GC is process-wide. Defer it only for a short, bounded
            # Windows burst in an otherwise single-threaded Python process.
            result["defer_cyclic_gc"] = bool(result["finite_samples"] and buffered
                                             and settings["duration_s"] <= 2
                                             and threading.active_count() == 1 and gc.isenabled())
            result["status"] = "capturing"
            atomic_json(manifest, result)
            if stop.is_set():
                raise InterruptedError("采集启动已中断")
            if result["defer_cyclic_gc"]:
                resume_gc = True
                gc.disable()
            radio.start()
            previous_return = None
            result["max_between_recv_ms"] = result["max_recv_ms_after_first"] = 0.0
            while result["samples_received"] < target:
                if stop.is_set():
                    raise InterruptedError("用户中断；已保存的连续前缀保留")
                want = min(settings["block_samples"], target - result["samples_received"])
                before = time.perf_counter_ns()
                if previous_return is not None:
                    result["max_between_recv_ms"] = max(result["max_between_recv_ms"],
                                                        (before - previous_return) / 1e6)
                receive_ok = False
                row = None
                try:
                    data, full, fraction = radio.receive(want)
                    receive_ok = True
                finally:
                    after = time.perf_counter_ns()
                    timing = getattr(radio, "last_recv", None)
                    if timing is not None and timing[0] >= before:
                        begin, end, returned = timing
                        gap = None if last_end is None else begin - last_end
                        row = [result["samples_received"], want, returned, gap,
                               end - begin, after - end, int(receive_ok), None, 0]
                        trace.append(row)
                        last_end = end
                    if previous_return is not None:
                        result["max_recv_ms_after_first"] = max(result["max_recv_ms_after_first"],
                                                                (after - before) / 1e6)
                    previous_return = after
                count = len(data) // 4
                if len(data) % 4 or not 0 < count <= want:
                    raise RuntimeError("原始 IQ 块长度错误")
                # An odd master tick at decimation 2 lies exactly between sample
                # indices. Rounding each block in sample units can alternate by 1.
                stamp = sample_tick(full, fraction, grid_hz)
                if row is not None:
                    row[-2] = stamp
                if expected is not None and stamp != expected:
                    if control:
                        control.cancel()
                    result["rejected_block"] = dict(time_full_s=str(full), time_frac_s=fraction,
                                                    expected_tick=str(expected), actual_tick=str(stamp),
                                                    samples=count, offset_samples=result["samples_received"])
                    if guard:
                        # A rejected block must still trigger the stop relay. Keep the
                        # peak and sample count separate from the contiguous recording.
                        rejected = PrsPeakGuard(guard.state["q"])
                        if rejected.inspect(data):
                            report(f"PRS_POWER_STOP q={rejected.state['q']} session={state['session_id']} peak={rejected.state['peak']}")
                        result["rejected_block"]["prs_guard"] = rejected.state
                    raise RuntimeError(f"采样时间间断/倒退：expected={expected}, actual={stamp} "
                                       f"({grid_hz:.17g} ticks/s)；已保存前缀保留")
                tick, remainder = divmod(stamp, step)
                write_block(data, full, fraction, tick)
                if row is not None:
                    row[-1] = 1
                if expected is None:
                    first_tick = stamp
                    result.update(first_hardware_sample=str(tick), first_hardware_sample_frac=remainder / step,
                                  first_timestamp_tick=str(stamp), first_time_full_s=str(full), first_time_frac_s=fraction)
                expected = stamp + count * step
                result["samples_received"] += count
                if guard and guard.inspect(data):
                    if control:
                        control.cancel()
                    report(f"PRS_POWER_STOP q={guard.state['q']} session={state['session_id']} peak={guard.state['peak']}")
                    raise RuntimeError("PRS digital peak guard tripped")
                if control:
                    control.advance(first_tick, result["samples_received"])
            code = 0
        except InterruptedError as exc:
            result["error"] = str(exc); code = 130
        except Exception as exc:
            result["error"] = str(exc)
        finally:
            if resume_gc:
                gc.enable()
            if control:
                result["rx_gain_control"] = control.finish(code == 0)
                if control.error and code == 0:
                    fail(control.error)
            if getattr(radio, "rx_error", None):
                result["rx_error"] = dict(radio.rx_error, expected_tick=expected)
            # A native teardown fault must not erase a completed in-memory run.
            # Never wait on the disk with a potentially active streamer.
            stopped = False
            if result["status"] == "capturing" and hasattr(radio, "stop_stream"):
                if result["finite_samples"]:
                    result["end_of_burst"] = radio.end_of_burst
                    if code == 0 and not radio.end_of_burst:
                        fail(RuntimeError("定长接收缺少 UHD 结束标记，按未完成处理"))
                # If the retry stops RX, preserve the prefix and checkpoint
                # before freeing handles. The first failure still fails the run.
                for _ in range(2):
                    try:
                        radio.stop_stream()
                        stopped = True
                        break
                    except Exception as exc:
                        fail(exc)
            if code == 0 and settings.get("pps_epoch") == "paired_pps":
                try:
                    radio.check_paired_lock()
                except Exception as exc:
                    fail(exc)
            if radio is not None and not stopped:
                try:
                    radio.close()
                except Exception as exc:
                    fail(exc)
            if control and control.inbox:
                try:
                    control.inbox.publish("closing", control.current)
                except Exception as exc:
                    fail(exc)
            try:
                if writer is not None:
                    try:
                        writer.finish()
                    except Exception as exc:
                        fail(exc)
                    result.update(samples_written=writer.samples, blocks_written=writer.blocks)
                if trace:
                    try:
                        save_timings(directory, trace)
                        result["timing_rows"] = len(trace)
                    except Exception as exc:
                        fail(exc)
                if stopped:
                    # Crash checkpoint, deliberately incomplete until close succeeds.
                    atomic_json(manifest, dict(result, phase="releasing_uhd"))
            except Exception as exc:
                fail(exc)
            finally:
                if stopped:
                    try:
                        radio.close()
                    except Exception as exc:
                        fail(exc)
            count_key = "samples_received" if timing_only else "samples_written"
            if code == 0 and result[count_key] != result["target_samples"]:
                result["error"] = "实际样本数未达到目标"
                code = 1
            if control:
                try:
                    control.publish_final(code == 0, result["error"])
                except Exception as exc:
                    fail(exc)
            result["benchmark_passed" if timing_only else "complete"] = code == 0
            if control and code:
                result["rx_gain_control"]["ok"] = False
            success_status = "measured" if timing_only else "complete"
            result["status"] = success_status if code == 0 else "interrupted" if code == 130 else "failed"
            result["finished_utc"] = datetime.now(timezone.utc).isoformat()
            actual = result["actual"]
            if actual and not timing_only:
                result["saved_duration_s"] = result["samples_written"] / actual["sample_rate_hz"]
                metadata = {"tag": "raw_iq_capture", "format": "sc16_le", "fs_hz": repr(actual["sample_rate_hz"]),
                            "center_freq_hz": repr(actual["center_freq_hz"]), "nsamps": result["samples_written"],
                            "ts_first": result["first_hardware_sample"] or "unknown", "complete": int(result["complete"])}
                if "first_hardware_sample_frac" in result:
                    metadata["ts_first_frac"] = repr(result["first_hardware_sample_frac"])
                metadata.update({k: settings[k] for k in ("ssb_scs_khz", "ssb_period_ms", "ssb_freq_offset_hz", "target_pci", "nr_band")})
                (directory / "capture.meta.txt").write_text("".join(f"{k}={v}\n" for k, v in metadata.items()), encoding="utf-8")
            result["file_bytes"] = (directory / "capture.c16").stat().st_size if (directory / "capture.c16").exists() else 0
            result["continuous_prefix"] = (result["samples_written"] > 0 and
                                            result["file_bytes"] == result["samples_written"] * 4 and
                                            writer is not None and writer.error is None)
            atomic_json(manifest, result)
            if timing_only:
                report(f"测速结果：{result['status']}，接收 {result['samples_received']} 个复数样本，未保存 IQ。")
            else:
                report(f"采集结果：{result['status']}；已保存 {result['samples_written']} 个复数样本。")
            if result["error"]:
                report("原因：" + result["error"])
    return code, result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", type=Path, default=ROOT / "config/5G/iq_capture.f", help="独立原始 IQ 配置")
    parser.add_argument("--platform", choices=("auto", "windows", "linux"), default="auto",
                        help="默认自动识别当前 Python 系统，显式选择时核对运行平台")
    parser.add_argument("--oai-tai-offset-s", type=int, help="仅 Windows oai_tai：Linux 基站 CLOCK_TAI 相对 UTC 的整秒偏移")
    parser.add_argument("--prs-power-q", type=int, choices=pps_pair.PRS_POWER_Q,
                        help="48 RB PRS 功率实验专用。按指定映射幅度与 Linux 配对")
    parser.add_argument("--prs-gain-rx-db", type=pps_pair.parse_rx, metavar="DB", action="append",
                        help="48 RB PRS 增益实验要求 q=184。联合配对接收增益 0 至 76 dB，步长 1 dB，须与配置一致。"
                             "原版单端档位仍为 20 至 50 dB，步长 5 dB")
    parser.add_argument("--prs-gain-tx-db", type=pps_pair.parse_tx, metavar="DB", action="append",
                        help="收发增益联合配对。发射增益 0 至 89.75 dB，步长 0.25 dB，须同时指定接收增益")
    parser.add_argument("--buffer-in-memory", action="store_true",
                        help="短时诊断，最多 256 MiB IQ 先暂存在内存，关停接收后再写入磁盘")
    parser.add_argument("--timing-only", action="store_true",
                        help="单机实机接收测速，仅记录计数和耗时，内存暂存上限 256 MiB，不保存 IQ")
    rx_gain_control.add_arguments(parser)
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check", action="store_true", help="只检查配置与磁盘空间；不加载 UHD，不打开设备")
    checks.add_argument("--check-runtime", action="store_true", help="同时验证 UHD 运行库和授时参数，不搜索或打开设备")
    args = parser.parse_args(argv)
    try:
        host = resolve_platform(args.platform)
        print(f"采集平台：{host}（{args.platform}）", flush=True)
        job, parent, config_text = settings_from_file(args.config)
        if args.prs_power_q is not None:
            if job.get("prs20_rb") != 48 or not args.buffer_in_memory or host != "windows":
                raise ValueError("PRS 功率实验需要 Windows 48 RB 配对配置和内存采集")
            job["prs_power_q"] = args.prs_power_q
            print(f"PRS 功率档位 q={args.prs_power_q}，仅接受同档发射程序。", flush=True)
        if args.check or args.check_runtime:
            warning = usb_release_warning(host, job["device_args"])
            if warning:
                print(warning, flush=True)
        if args.timing_only:
            if job["pps_epoch"] != "device":
                raise ValueError("--timing-only 仅支持 pps_epoch=device 的单机接收")
            job["timing_only"] = True
            parent = ROOT / "log" / "usrp-health" / "rx-timing"
        if args.buffer_in_memory or args.timing_only:
            check_memory_limit(math.ceil(job["sample_rate_hz"] * job["duration_s"]))
            job["buffer_in_memory"] = True
            print("单机测速模式，不保存 IQ。" if args.timing_only else
                  "短时内存暂存，结束接收后写入磁盘。进程被强制终止时可能丢失未写入数据。")
        if args.prs_gain_tx_db is not None:
            if len(args.prs_gain_tx_db) != 1 or args.prs_gain_rx_db is None:
                raise ValueError("PRS 联合配对需要一个发射增益和匹配的接收增益")
            job["prs_gain_tx_qdb"] = args.prs_gain_tx_db[0]
        if args.prs_gain_rx_db is not None:
            if len(args.prs_gain_rx_db) != 1:
                raise ValueError("PRS 只接受一个接收增益")
            gain = job["prs_gain_rx_db"] = args.prs_gain_rx_db[0]
            pps_pair.check_prs_gain(job)
            if "prs_gain_tx_qdb" in job:
                txq = job["prs_gain_tx_qdb"]
                code = pps_pair.gain_code(txq, gain)
                print(f"PRS 联合配对 {code}，要求发射增益 {txq / 4:.2f} dB，接收增益 {gain} dB。", flush=True)
            else:
                print(f"PRS 增益实验，要求发射增益 60 dB，接收增益 {gain} dB。", flush=True)
        rx_gain_control.configure(job, args)
        if "rx_gain_control" in job:
            print("本次 RX 增益控制 " + json.dumps(job["rx_gain_control"], ensure_ascii=False), flush=True)
            if (job["pps_epoch"] == "paired_pps" and not (args.check or args.check_runtime)
                    and os.environ.get("TOA_PRS_RX_SUPERVISOR") != "gain-02"):
                raise ValueError("双机变增益请通过 gain2_receive.py 启动，保留峰值停机中继")
        if args.oai_tai_offset_s is not None:
            job["oai_tai_offset_s"] = args.oai_tai_offset_s
        if job["pps_epoch"] == "paired_pps":
            print(f"双机 PPS 连接 {job['pps_local_ip']} → {job['pps_peer_ip']}:{pps_pair.PORT}，采集时在同一会话置零。")
        ensure_space(parent, 0 if args.timing_only else int(math.ceil(job["sample_rate_hz"] * job["duration_s"])))
        print("原始 IQ 配置：" + str(args.config.resolve()), flush=True)
        print(f"请求值：{job['center_freq_hz'] / 1e6:g} MHz，{job['sample_rate_hz'] / 1e6:g} MS/s，{job['duration_s']:g} 秒，serial={job['serial'] or '自动（要求唯一设备）'}", flush=True)
        if not args.check or args.oai_tai_offset_s is not None:
            validate_clock(host, job["pps_epoch"], args.oai_tai_offset_s)
        if args.check:
            if host == "windows" and job["pps_epoch"] == "oai_tai" and args.oai_tai_offset_s is None:
                print("实际采集与 --check-runtime 还需指定 --oai-tai-offset-s。")
            print("配置与空间检查通过；未打开设备。输出根目录：" + str(parent))
            return 0
        if args.check_runtime:
            radio = UHDReceiver()
            try:
                version = radio.check_runtime(job)
                print(f"UHD {version}（{radio.library}），授时模式 {job['pps_epoch']}。")
            finally:
                radio.close()
            print("运行库检查通过；未搜索或打开设备，未验证 USB、时钟同步或收样。")
            return 0
        stop = threading.Event()
        previous = {}
        def interrupt(signum, frame):
            stop.set()
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, interrupt)
        try:
            run = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            code, _ = capture(job, parent / run, config_text, stop)
            return code
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    except (OSError, ValueError, RuntimeError) as exc:
        print("原始 IQ 采集失败：" + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
