#!/usr/bin/env python3
"""One B210, finite RX, then file-only analysis. Only 'capture' starts the radio."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "ui"))
from bds_settings import validate_radio
from b1c_report import report

CONFIG = ROOT / "config/GNSS/bds_b1c_single.f"
LOGS = ROOT / "log/b1c-single"
FILES = ("config.f", "rx/capture.json", "rx/blocks.csv", "rx/iq.cf32")
DSP = {"prn_list": "prns", "doppler_min_hz": "doppler-min", "doppler_max_hz": "doppler-max",
       "doppler_step_hz": "doppler-step", "fine_step_hz": "fine-step", "acquisition_threshold": "threshold",
       "acquisition_threads": "acquisition-threads", "tracking_threads": "tracking-threads",
       "dll_bandwidth_hz": "dll-bandwidth", "pll_bandwidth_hz": "pll-bandwidth",
       "early_late_chips": "early-late", "position_period_ms": "period-ms", "elevation_mask_deg": "elevation-mask"}
RF = {"sample_rate_hz": "sample-rate", "master_clock_rate_hz": "master-clock-rate",
      "bandwidth_hz": "bandwidth", "gain_db": "gain", "rx_antenna": "antenna"}


def settings(path):
    raw = {}
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = (s.strip() for s in line.partition("="))
        if not sep or not key or key in raw or (not value and key != "serial"):
            raise ValueError(f"{path} 第 {n} 行有重复、空白或格式错误的配置项")
        raw[key] = value
    job = validate_radio(raw)
    if (job["clock_source"] != "internal" or job["time_source"] != "internal" or
            job["device_args"] != "type=b200" or job["center_frequency_hz"] != 1575420000 or
            job["if_hz"] != 0 or job["rx_antenna"] not in ("RX2", "TX/RX") or
            job["master_clock_rate_hz"] < job["sample_rate_hz"]):
        raise ValueError("单机模式要求 B210、内部时钟与时间源、1575.42 MHz、零中频，检查天线口和主时钟")
    return job


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, obj):
    with path.open("x", encoding="utf-8") as out:
        json.dump(obj, out, indent=2, ensure_ascii=False, allow_nan=False)
        out.write("\n")


def verify(run, hashes):
    """Recheck the recorder's block ledger independently, including the last short block."""
    if set(hashes) != set(FILES) or any(sha256(run / name) != hashes[name] for name in FILES):
        raise ValueError("配置、IQ、索引或元数据 SHA-256 不匹配，拒绝回放")
    meta = json.loads((run / "rx/capture.json").read_text(encoding="utf-8"))
    job = settings(run / "config.f")
    fs = meta["sample_rate_hz"]
    origin, count = int(meta["first_tick"]), int(meta["sample_count"])
    if (meta["schema"] != "b1c-capture-v1" or meta["complete"] is not True or meta["format"] != "cf32_le"
            or meta["channel"] != 0 or meta["antenna"] != job["rx_antenna"]
            or meta["clock_source"] != "internal" or meta["time_source"] != "internal"
            or meta["rf_hz"] != job["center_frequency_hz"] or not math.isfinite(meta["if_hz"])
            or meta["if_hz"] != meta["rf_hz"] - meta["tuned_hz"] or not math.isfinite(fs)
            or abs(fs - job["sample_rate_hz"]) > 1 or origin < 0 or count <= 0
            or count != math.floor(fs * meta["requested_seconds"] + .5)
            or origin + count != int(meta["end_tick_exclusive"]) or (run / "rx/iq.cf32").stat().st_size != count * 8):
        raise ValueError("录波参数、长度、天线或硬件时标不一致")
    offset = 0
    with (run / "rx/blocks.csv").open(encoding="ascii", newline="") as source:
        rows = csv.reader(source)
        if next(rows, []) != ["sample_offset", "hardware_tick", "count"]:
            raise ValueError("块索引表头不正确")
        for row in rows:
            start, tick, size = map(int, row)
            if start != offset or tick != origin + offset or not 0 < size <= 65536:
                raise ValueError(f"样本 {offset} 处块索引或硬件时标不连续")
            offset += size
    if offset != count:
        raise ValueError("块索引覆盖不完整")
    stats = meta["iq"]
    clipped = int(stats["near_full_scale_samples"])
    print(f"连续样本 {count}，回读 {fs:.12g} S/s，调谐 {meta['tuned_hz']:.12g} Hz，"
          f"带宽 {meta['bandwidth_hz']:g} Hz，增益 {meta['gain_db']:g} dB，端口 {meta['antenna']}")
    print(f"复数 RMS {stats['rms']:.6g}，分量峰值 {stats['peak_component']:.6g}，"
          f"近满量程 {clipped}/{count}，全零样本 {stats['zero_samples']}，SHA-256 与逐块时标通过")
    if int(stats["zero_samples"]) == count or stats["rms"] == 0:
        raise ValueError("IQ 全零，保留原始数据，请检查接收通道和设备")
    if clipped:
        print("存在接近数字满量程的样本，检查削顶、强干扰和前端增益。")
    return meta, job


def run_logged(command, log):
    command = list(map(str, command))
    with log.open("x", encoding="utf-8") as out:
        print(json.dumps(command, ensure_ascii=False), file=out, flush=True)
        child = subprocess.Popen(command, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        try:
            status = child.wait()
        except BaseException:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            raise
    if status:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-10:]
        raise RuntimeError(f"{Path(command[0]).name} 退出码 {status}，日志 {log}\n" + "\n".join(tail))


def build(directory, radio, test=False):
    tree = ROOT / "build" / ("b1c-single" if radio else "b1c-single-offline")
    run_logged(["cmake", "-S", ROOT, "-B", tree, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                "-DPython3_EXECUTABLE=" + sys.executable,
                "-DBDS5G_BUILD_GNSS=ON", "-DBDS5G_BUILD_GNSS_RADIO=" + ("ON" if radio else "OFF"),
                "-DBDS5G_BUILD_TESTS=ON", "-DBDS5G_BUILD_RADIO=OFF",
                "-DBDS5G_BUILD_5G=OFF", "-DBDS5G_BUILD_FUSION=OFF"], directory / "configure.log")
    targets = ["bds-b1c-replay"]
    if radio:
        targets.append("bds-b1c-capture")
    if test:
        targets.extend(["test_b1c_capture_transport", "test_b1c_ticks"])
    run_logged(["cmake", "--build", tree, "--parallel", "4", "--target", *targets], directory / "build.log")
    if test:
        run_logged(["ctest", "--test-dir", tree, "-R", "^b1c_(capture|report|lossless|ticks)$",
                    "--no-tests=error", "--output-on-failure"], directory / "tests.log")
    return tree / "src/GNSS"


def options(job, names):
    return [part for key, name in names.items() for part in ("--" + name, str(job[key]))]


def capture(binary, run, seconds):
    job = settings(run / "config.f")
    command = [binary, "--output-dir", run / "rx", "--seconds", seconds, *options(job, RF)]
    if job["serial"]:
        command.extend(["--serial", job["serial"]])
    print(f"即将单次接收 {seconds:g} s，{job['rx_antenna']}，{job['gain_db']:g} dB，Ctrl+C 中断，失败不重试。")
    start = datetime.now(timezone.utc).isoformat()
    run_logged(command, run / "capture.log")
    print("接收已结束，正在核对采样文件。")
    hashes = {name: sha256(run / name) for name in FILES}
    write_json(run / "manifest.json", {"schema": "b1c-run-v1", "host_start_utc": start,
               "recorder_sha256": sha256(binary), "sha256": hashes})
    return inspect(run)


def inspect(run):
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema"] != "b1c-run-v1":
        raise ValueError("未知录波版本")
    meta, job = verify(run, manifest["sha256"])
    return meta, job, manifest["sha256"]["rx/iq.cf32"]


def analyze(binary, source, directory, inspected):
    meta, job, iq_hash = inspected
    target = directory / "analysis"
    print("开始无损文件回放，按录波实际采样率和中频处理。全 PRN 搜索可能需要数十秒。")
    command = [binary, "--input", source / "rx/iq.cf32", "--input-format", "cf32",
               "--sample-rate", meta["sample_rate_hz"], "--if", meta["if_hz"], "--lossless", 1,
               "--output-dir", target, *options(job, DSP)]
    run_logged(command, directory / "analysis.log")
    write_json(target / "source.json", {"source": str(source), "iq_sha256": iq_hash,
               "replay_sha256": sha256(binary), "command": list(map(str, command))})
    result = report(target, first_tick=int(meta["first_tick"]))
    if not result["continuous"] or round(result["sample_rate_hz"] * result["signal_s"]) != int(meta["sample_count"]):
        raise ValueError("回放样本计数或连续性检查未通过")
    print("逐星报告", target / "b1c_report.json")
    return result


def main():
    parser = argparse.ArgumentParser(description="单台 B210 北斗 B1C。仅 capture 打开设备，其他子命令均离线。")
    modes = parser.add_subparsers(dest="mode")
    for name, desc in [("check", "检查配置和磁盘"), ("prepare", "离线编译 UHD 程序并测试替身"),
                       ("capture", "实采指定秒数，结束后自动回放一次")]:
        mode = modes.add_parser(name, help=desc)
        mode.add_argument("--config", type=Path, default=CONFIG)
        if name == "capture":
            mode.add_argument("seconds", type=float)
            mode.add_argument("--record-only", action="store_true", help="录制和核验后停止")
    replay = modes.add_parser("replay", help="只读已有试次目录，校验后离线重算")
    replay.add_argument("source", type=Path)
    args = parser.parse_args()
    if args.mode is None:
        parser.print_help()
        return
    if args.mode == "replay":
        source = args.source.resolve()
        inspected = inspect(source)
    else:
        job = settings(args.config)
        seconds = getattr(args, "seconds", 60)
        if not .02 <= seconds <= 300:
            raise ValueError("录制时长应在 0.02 至 300 秒之间")
        required = math.ceil(8 * seconds * (job["sample_rate_hz"] + 1)) + (64 << 20)
        free = shutil.disk_usage(LOGS if LOGS.exists() else ROOT).free
        print(f"{args.config.resolve()}\nB210 {job['serial'] or '仅允许唯一匹配'}，通道 0 {job['rx_antenna']}，"
              f"内部参考与时间源，1575.42 MHz，{job['sample_rate_hz']/1e6:g} Msps，{job['gain_db']:g} dB")
        print(f"{seconds:g} s 录波含 64 MiB 余量需 {required/1e9:.3f} GB，可用 {free/1e9:.3f} GB")
        if free < required:
            raise ValueError("磁盘空间不足")
        if args.mode == "check":
            print("静态检查通过，未打开设备。")
            return
    LOGS.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=LOGS, prefix=datetime.now().strftime(args.mode + "-%Y%m%d-%H%M%S-")))
    print("本次目录", directory)
    if args.mode == "capture":
        (directory / "config.f").write_bytes(args.config.read_bytes())
        if settings(directory / "config.f") != job:
            raise ValueError("配置在启动期间变化，已停止")
    binaries = build(directory, args.mode != "replay", args.mode == "prepare")
    if args.mode == "prepare":
        print("编译和离线模拟测试通过，未打开设备。")
        return
    if args.mode == "capture":
        source = directory
        inspected = capture(binaries / "bds-b1c-capture", directory, seconds)
        if args.record_only:
            return
    analyze(binaries / "bds-b1c-replay", source, directory, inspected)


if __name__ == "__main__":
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("任务已中断，已写入的文件保留。")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, csv.Error) as exc:
        sys.exit(f"北斗单机任务失败，保留本次文件。\n{exc}")
