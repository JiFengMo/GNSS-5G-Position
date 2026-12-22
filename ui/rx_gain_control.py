"""Opt-in RX changes on a running capture. Only the RX thread calls recv()."""
from __future__ import annotations

from fractions import Fraction
import json
import math
import re
import threading
import time

if __package__:
    from . import pps_pair, rx_gain_cmd
else:
    import pps_pair
    import rx_gain_cmd


def _step(text):
    match = re.fullmatch(r"([1-9][0-9]{0,4}):([0-9]{1,2})", text)
    if not match:
        raise ValueError("use MS:DB")
    return dict(at_ms=int(match[1]), rx_gain_db=pps_pair.parse_rx(match[2]))


def add_arguments(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rx-gain-live", action="store_true",
                      help="允许本机 rx_gain_cmd.py 在本次采集中调节 RX")
    mode.add_argument("--rx-gain-step", action="append", type=_step, metavar="MS:DB",
                      help="从首个 IQ 样本起，满指定整数毫秒后请求 RX 增益，可重复，例 600:25")
    parser.add_argument("--rx-gain-settle-ms", type=int, metavar="MS",
                        help="回读后额外排除的毫秒数，默认 20，需实测确认")


def configure(job, args):
    if args.rx_gain_live or args.rx_gain_step:
        job["rx_gain_control"] = dict(mode="manual" if args.rx_gain_live else "steps",
                                      steps=args.rx_gain_step or [],
                                      settle_ms=20 if args.rx_gain_settle_ms is None else args.rx_gain_settle_ms)
    elif args.rx_gain_settle_ms is not None:
        raise ValueError("--rx-gain-settle-ms 需要启用 RX 增益控制")
    validate(job)


def arguments(cfg):
    """Forward the validated mode through the existing guarded PRS supervisor."""
    if cfg is None:
        return []
    argv = ["--rx-gain-settle-ms", str(cfg["settle_ms"])]
    if cfg["mode"] == "manual":
        return argv + ["--rx-gain-live"]
    for item in cfg["steps"]:
        argv.extend(["--rx-gain-step", f"{item['at_ms']}:{item['rx_gain_db']}"])
    return argv


def validate(job):
    if "rx_gain_control" not in job:
        return
    cfg = job["rx_gain_control"]
    if not isinstance(cfg, dict) or set(cfg) != {"mode", "steps", "settle_ms"}:
        raise ValueError("RX 增益控制配置无效")
    if job.get("timing_only"):
        raise ValueError("仅测速模式不支持 RX 增益控制")
    if job.get("pps_epoch") == "paired_pps" or "prs_power_q" in job:
        if "prs_gain_tx_qdb" not in job:
            raise ValueError("双机变增益仅支持 48 RB、q=184 联合增益配对，不能混用固定档位实验")
        pps_pair.check_prs_gain(job)
    mode, steps, guard = cfg["mode"], cfg["steps"], cfg["settle_ms"]
    if (mode not in ("manual", "steps") or type(steps) is not list
            or bool(steps) != (mode == "steps")):
        raise ValueError("手动与预设阶梯模式互斥，阶梯不能为空")
    duration = job["duration_s"] * 1000
    if type(guard) is not int or not 0 <= guard < duration:
        raise ValueError("RX 稳定时间需为非负整数毫秒且小于录波时长")
    gain = job["rx_gain_db"]
    if type(gain) not in (float, int) or not 0 <= gain <= 76 or int(gain) != gain:
        raise ValueError("可调模式初始 RX 增益需为 0 至 76 的整数 dB")
    last = None
    for item in steps:
        if not isinstance(item, dict) or set(item) != {"at_ms", "rx_gain_db"}:
            raise ValueError("RX 阶梯配置无效")
        at, db = item["at_ms"], item["rx_gain_db"]
        if (type(at) is not int or not 0 < at < duration - guard
                or (last is not None and at <= last + guard)):
            raise ValueError("RX 阶梯时刻须递增，与下一档及结束之间须留出稳定时间")
        if type(db) is not int or not 0 <= db <= 76 or db == gain:
            raise ValueError("RX 阶梯需改变增益，目标为 0 至 76 的整数 dB")
        last, gain = at, db


def _readback(value):
    if type(value) not in (int, float) or not 0 <= value <= 76:
        raise RuntimeError("RX 增益回读无效")
    return value


class Controller:
    """One slow-path thread owns gain changes, status files and event logging."""

    def __init__(self, job, actual, directory, radio, stop, target, grid, stride, sample_tick):
        self.cfg = job["rx_gain_control"]
        self.initial = self.current = _readback(actual["rx_gain_db"])
        if self.initial != job["rx_gain_db"]:
            raise RuntimeError("初始 RX 增益回读不匹配")
        self.radio, self.stop = radio, stop
        self.target, self.grid, self.stride = target, grid, stride
        self.tick = lambda: sample_tick(*radio.hardware_time(), grid)
        fs = actual["sample_rate_hz"]
        self.guard = math.ceil(fs * self.cfg["settle_ms"] / 1000)
        self.plan = [(math.ceil(fs * s["at_ms"] / 1000), s["rx_gain_db"]) for s in self.cfg["steps"]]
        self.tx_origin = None
        if job.get("pps_epoch") == "paired_pps":
            epoch = actual["pps_epoch"]
            self.tx_origin = round(int(epoch["first_tx_tick"]) * Fraction(grid) / Fraction(epoch["tx_rate_hz"]))
        self.received = self.first = 0
        self.threshold = 1
        self.events = []
        self.error = None
        self.done, self.wake = threading.Event(), threading.Event()
        self.inbox = None
        if self.cfg["mode"] == "manual":
            self.inbox = rx_gain_cmd.Inbox(directory)
            self.inbox.publish("ready", self.current)
        self.path = directory / "rx_gain_events.jsonl"
        self.worker = threading.Thread(target=self._run, name="rx-gain")

    def start(self):
        self.worker.start()

    def advance(self, first, count):
        """Called after continuity and peak checks. No I/O or command wait here."""
        self.first, self.received = first, count
        if count >= self.target:
            self.done.set()
        if count >= self.threshold and not self.wake.is_set():
            self.wake.set()
        if self.error:
            raise RuntimeError(self.error)

    def _ended(self):
        return self.done.is_set() or self.stop.is_set()

    def _wait_for(self, offset):
        self.threshold = offset
        while self.received < offset and not self._ended():
            self.wake.clear()
            if self.received >= offset or self._ended():
                break
            self.wake.wait()
        return not self._ended()

    def _run(self):
        try:
            with self.path.open("x", encoding="utf-8") as self.log:
                if self.inbox:
                    if self._wait_for(1):
                        self.inbox.publish("active", self.current)
                        while not self._ended():
                            request = self.inbox.take()
                            if request:
                                self._manual(*request)
                            else:
                                time.sleep(.003)
                else:
                    for i, (offset, db) in enumerate(self.plan):
                        if not self._wait_for(offset):
                            break
                        limit = self.plan[i+1][0] if i+1 < len(self.plan) else self.target
                        reason = self._change(db, limit, planned_sample=offset)
                        if reason and not self.stop.is_set():
                            raise RuntimeError(reason)
        except Exception as exc:
            self.error = f"RX 增益控制失败，{exc}"

    def _manual(self, request_id, db, error):
        try:
            if error:
                detail = error
            elif self._ended():
                detail = "采集已停止"
            elif db == self.current:
                self.inbox.reply(request_id, True, self.current, "当前已是该增益，未重复写入")
                return
            else:
                detail = self._change(db, self.target, request_id=request_id)
                if not detail:
                    self.inbox.publish("active", self.current)
        except Exception as exc:
            self.inbox.reply(request_id, False, self.current, str(exc))
            raise
        self.inbox.reply(request_id, not detail, self.current, detail)

    def _change(self, db, limit, **source):
        # Gate paired writes to a nominal quiet part of the 20 ms schedule.
        # Device reads bracket the control transaction, not analog settling.
        event = dict(**source, requested_db=db, previous_db=self.current, status="failed",
                     received_at_request=self.received, request_ns=time.perf_counter_ns())
        try:
            while True:
                if self._ended():
                    return "采集已结束"
                if self.inbox and time.monotonic_ns() >= self.inbox.deadline_ns:
                    return "请求已过期"
                received = self.received
                before = self.tick()
                start = (before - self.first) // self.stride
                if start < received - 1:
                    raise RuntimeError("RX 设备时间早于已收样本")
                if start + self.guard + 1 >= limit:
                    return "剩余时间不足，跳过本次增益请求"
                if self.events and start < self.events[-1]["end_sample"]:
                    return "上一次增益切换尚在稳定期"
                if self.tx_origin is None:
                    break
                phase = (before - self.tx_origin) % 614400
                if 4 * 30720 <= phase < 14 * 30720:
                    event["tx_phase_tick"] = phase
                    break
                # On this Windows host Event.wait(0.002) can take a full
                # ~16 ms scheduler tick. Recheck device time after each nap.
                remaining = ((4 * 30720 - phase) % 614400) / self.grid
                time.sleep(min(.003, remaining))
            if self._ended() or (self.inbox and time.monotonic_ns() >= self.inbox.deadline_ns):
                return "采集已结束或请求已过期"
            event.update(before_tick=str(before), start_sample=start, set_ns=time.perf_counter_ns())
            self.current = None
            self.radio.set_rx_gain_db(db)
            self.current = _readback(self.radio.read_rx_gain_db())
            event.update(actual_db=self.current, readback_ns=time.perf_counter_ns())
            after = self.tick()
            event.update(after_tick=str(after), end_sample=(after - self.first) // self.stride + 1 + self.guard)
            if self.tx_origin is not None:
                event.update(tx_phase_after_tick=(after - self.tx_origin) % 614400,
                             ended_in_gap=after < before - phase + 14 * 30720)
            if self.current != db:
                raise RuntimeError(f"请求 {db} dB，RX 回读 {self.current} dB 不匹配")
            if after < before or event["end_sample"] >= limit:
                raise RuntimeError("设备时标倒退或增益切换跨过下一档/采集结束")
            event["status"] = "applied"
        except Exception as exc:
            event["error"] = str(exc)
            self._record(event)
            raise
        self._record(event)
        return ""

    def _record(self, event):
        self.events.append(event)
        self.log.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
        self.log.flush()

    def cancel(self):
        self.done.set()
        self.wake.set()

    def finish(self, success):
        self.cancel()
        if self.worker.ident is not None:
            self.worker.join()
        if success and not self.error and self.plan and len(self.events) != len(self.plan):
            self.error = "采集结束，未执行全部 RX 增益阶梯"
        return dict(mode=self.cfg["mode"], initial_db=self.initial, final_db=self.current,
                    settle_ms=self.cfg["settle_ms"], settle_samples=self.guard,
                    bounds="device_time_bracket_plus_guard", host_clock="perf_counter_ns", events=self.events,
                    ok=success and not self.error, error=self.error)

    def publish_final(self, success, error):
        if self.inbox:
            self.inbox.publish("stopped" if success else "failed", self.current, error or "")
