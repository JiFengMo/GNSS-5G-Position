#!/usr/bin/env python3
"""Summarize one bds-b1c-replay directory without reading IQ or opening UHD."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import csv
import json
import math
from pathlib import Path


def _channel():
    return dict(searches=0, acquisitions=0, max_peak_metric=None, valid_epochs=0,
                longest_lock_s=0.0, lost=0, valid_frames=0,
                cn0_sum=0.0, cn0_count=0)


def _diagnosis(r):
    if not r["continuous"]:
        return "回放不完整或丢样。仅供诊断，请检查队列、输入长度和断点。"
    if not r["searched_prns"]:
        return "未执行捕获。请检查是否有完整的 20 ms 搜索窗口。"
    if not r["acquired_prns"]:
        return "未捕获。请核对天线与供电、B1C 频点、增益和多普勒搜索范围。"
    if r["signal_s"] < 18:
        return "短窗试收仅检查捕获和跟踪。完整电文约需 18 秒连续锁定，建议用 60 秒录波检查定位。"
    if not r["locked_prns"]:
        return "已捕获，尚无有效锁定。请检查信号质量、频偏和跟踪环路。"
    if len(r["frame_prns"]) < 4:
        return "有效电文不足四星。请检查连续锁定时长、帧同步和 CRC。"
    if not r["position_observed"]:
        if r["valid_fixes"]:
            return "有效解与前序观测不符。请检查事件文件是否完整。"
        return "未得到有效单点解。请检查各星电文与跟踪的共同可用时段及排除原因。"
    return f"回放得到单点解，首解 {r['first_fix_s']:.3f} s，末解 {r['last_fix_s']:.3f} s（相对 IQ 起点）。"


def report(replay_dir: Path, first_tick=None) -> dict:
    """Return event counts and diagnostics. Only position_observed checks run integrity."""
    replay_dir = Path(replay_dir)
    for name in ("b1c_report.json", "positions.csv", "observations.csv"):
        if (replay_dir / name).exists():
            raise FileExistsError(replay_dir / name)
    summary = json.loads((replay_dir / "summary.json").read_text(encoding="utf-8"))
    fs = summary["sample_rate_hz"]
    duration = summary["signal_s"]
    if not (math.isfinite(fs) and fs > 0 and math.isfinite(duration) and duration > 0):
        raise ValueError("回放采样率或时长无效")
    channels = defaultdict(_channel)
    runs = {}
    frame_failures, fix_failures, exclusions = Counter(), Counter(), Counter()
    gaps = fixes = 0
    first = last = None
    writers = {}
    with ExitStack() as stack:
        def append(name, row, fields):
            if name not in writers:
                file = stack.enter_context((replay_dir / name).open("x", encoding="utf-8", newline=""))
                writers[name] = csv.DictWriter(file, fieldnames=fields.split(), extrasaction="ignore")
                writers[name].writeheader()
            writers[name].writerow(row)

        stream = stack.enter_context((replay_dir / "events.jsonl").open(encoding="utf-8"))
        for line in stream:
            event = json.loads(line)
            kind, d = event["kind"], event["data"]
            if kind == "gap":
                gaps += 1
                runs.clear()
            elif kind == "position":
                s = d["solution"]
                tick = None if first_tick is None else first_tick + int(s["absolute_sample"])
                append("positions.csv", dict(s, hardware_tick=tick),
                       "index absolute_sample hardware_tick time_s valid status satellites x_m y_m z_m "
                       "latitude_deg longitude_deg height_m clock_correction_m residual_rms_m gdop pdop hdop vdop tdop")
                for obs in d.get("observations", []):
                    append("observations.csv", dict(obs, hardware_tick=tick, time_s=s["time_s"], index=s["index"]),
                           "index absolute_sample hardware_tick time_s prn generation anchor_end_sample used raw_pseudorange_m "
                           "satellite_clock_s clock_corrected_pseudorange_m receiver_corrected_pseudorange_m "
                           "transmit_week transmit_time_s satellite_x_m satellite_y_m satellite_z_m "
                           "troposphere_m elevation_deg azimuth_deg residual_m")
                if s["valid"]:
                    if s["satellites"] < 4 or not 0 <= s["time_s"] <= duration:
                        raise ValueError("有效解的卫星数或时间无效")
                    if first is None:
                        first = s["time_s"]
                    last = s["time_s"]
                    fixes += 1
                else:
                    fix_failures[s["status"]] += 1
                exclusions.update(e["reason"] for e in d["exclusions"])
            elif kind == "acquisition":
                c = channels[d["prn"]]
                c["searches"] += 1
                c["acquisitions"] += d["acquired"]
                if d["peak_metric"] is not None:
                    c["max_peak_metric"] = max(c["max_peak_metric"] or 0, d["peak_metric"])
            elif kind == "event":
                if d["event"] == "lost":
                    channels[d["prn"]]["lost"] += 1
                if d["event"] in ("lost", "sample_gap", "reacquire_ok"):
                    runs.pop(d["prn"], None)
            elif kind == "tracking":
                prn = d["prn"]
                if not d["valid"] or d["state"] != "locked":
                    runs.pop(prn, None)
                    continue
                c = channels[prn]
                c["valid_epochs"] += 1
                if d["cn0_db_hz"] is not None:
                    c["cn0_sum"] += d["cn0_db_hz"]
                    c["cn0_count"] += 1
                # A lock cannot cross a generation, segment, epoch or sample gap.
                start, epoch = int(d["absolute_sample"]), int(d["epoch"])
                end = start + d["sample_count"]
                key = d["generation"], d["segment"]
                previous, origin = runs.get(prn, (None, start))
                if previous != (key, epoch, start):
                    origin = start
                runs[prn] = ((key, epoch + 1, end), origin)
                c["longest_lock_s"] = max(c["longest_lock_s"], (end - origin) / fs)
            elif kind == "frame":
                if d["valid"]:
                    channels[d["prn"]]["valid_frames"] += 1
                else:
                    frame_failures[d["status"]] += 1

    rows = []
    for prn, c in sorted(channels.items()):
        total, count = c.pop("cn0_sum"), c.pop("cn0_count")
        rows.append(dict(prn=prn, mean_cn0_db_hz=total / count if count else None, **c))
    frames = sum(c["valid_frames"] for c in rows)
    if frames != int(summary["valid_frames"]) or fixes != int(summary["valid_fixes"]):
        raise ValueError("电文或定位计数与 summary.json 不一致，请检查回放目录及事件文件")
    frame_prns = [c["prn"] for c in rows if c["valid_frames"]]
    ready = sum(1 for c in rows if c["acquisitions"] and c["valid_epochs"] and c["valid_frames"])
    dropped, overruns = int(summary["queue_dropped_samples"]), int(summary["queue_overruns"])
    continuous = (summary["complete"] is True and not (gaps or dropped or overruns)
                  and int(summary["processed_sample"]) == int(summary["received_samples"]) == round(fs * duration))
    result = dict(signal_s=duration, sample_rate_hz=fs, continuous=continuous,
                  gaps=gaps, queue_dropped_samples=dropped, queue_overruns=overruns,
                  searched_prns=[c["prn"] for c in rows if c["searches"]],
                  acquired_prns=[c["prn"] for c in rows if c["acquisitions"]],
                  locked_prns=[c["prn"] for c in rows if c["valid_epochs"]],
                  valid_frames=frames, frame_prns=frame_prns, valid_fixes=fixes,
                  first_fix_s=first, last_fix_s=last, channels=rows,
                  frame_failures=dict(frame_failures), position_failures=dict(fix_failures),
                  exclusions=dict(exclusions),
                  position_observed=continuous and ready >= 4 and first is not None and first >= 18)
    result["diagnosis"] = _diagnosis(result)
    with (replay_dir / "b1c_report.json").open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")
    print(f"北斗 B1C 回放 {duration:.3f} s，丢样 {dropped}，队列溢出 {overruns}，断点 {gaps}")
    print(f"搜索 {len(result['searched_prns'])} 星，捕获 {len(result['acquired_prns'])} 星，"
          f"有效锁定 {len(result['locked_prns'])} 星，有效电文 {len(frame_prns)} 星 {frames} 帧，"
          f"有效解事件 {fixes} 次")
    for c in rows:
        if c["acquisitions"]:
            cn0 = c["mean_cn0_db_hz"]
            quality = f"{cn0:.1f} dB-Hz" if cn0 is not None else "无估计"
            print(f"  C{c['prn']:02d}  捕获 {c['acquisitions']} 次  最长连续有效锁定 {c['longest_lock_s']:.3f} s"
                  f"  平均 C/N0 {quality}  失锁 {c['lost']} 次  有效帧 {c['valid_frames']}")
    print(result["diagnosis"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay_dir", type=Path)
    args = parser.parse_args()
    try:
        report(args.replay_dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
