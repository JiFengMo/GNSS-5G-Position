#!/usr/bin/env python3
"""在本机第二个终端查看本次录波状态，或提交一次 RX 增益请求。"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import time


STATUS = "rx_gain_status.json"
STATES = ("ready", "active", "closing", "stopped", "failed")
MAX_WAIT = 60


def _local(directory):
    if str(directory).startswith(("//", "\\\\")):
        raise ValueError("请指定本机录波目录")
    return Path(directory)


def _token(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _gain(text):
    if not isinstance(text, str) or not re.fullmatch(r"0|[1-9][0-9]?", text) or int(text) > 76:
        raise ValueError("RX 增益应为 0 至 76 的十进制整数，单位 dB")
    return int(text)


def _readback(value):
    if value is None:
        return "暂无回读"
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("增益回读无效")
    return f"回读 {value:g} dB"


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("控制文件含重复字段")
    return data


def _read(path):
    with path.open("rb") as f:
        data = f.read(4097)
    if len(data) > 4096:
        raise ValueError("控制文件过大")
    value = json.loads(data, object_pairs_hook=_object)
    if not isinstance(value, dict):
        raise ValueError("控制文件格式无效")
    return value


def _write(path, value, *, exclusive=False):
    # Close the writer before publishing. A hard link creates the pending slot
    # atomically without overwriting a concurrent command (NTFS and Linux).
    tmp = path.parent / (secrets.token_hex(16) + ".tmp")
    try:
        with tmp.open("x", encoding="utf8") as f:
            json.dump(value, f, ensure_ascii=False, allow_nan=False)
        if exclusive:
            os.link(tmp, path)
        else:
            # A Windows reader may briefly deny replacement of the status file.
            for attempt in range(12):
                try:
                    tmp.replace(path)
                    break
                except PermissionError:
                    if attempt == 11:
                        raise
                    # Avoid repeatedly waking on the same polling tick as a reader.
                    time.sleep(.001 + .0007 * attempt)
    finally:
        tmp.unlink(missing_ok=True)


def _status(directory):
    value = _read(directory / STATUS)
    if value.get("state") not in STATES or not _token(value.get("nonce")):
        raise ValueError("本次录波的增益控制状态无效")
    return value


class Inbox:
    """One controller thread. Call reply once for every non-None take, even errors."""

    def __init__(self, directory):
        self.directory = _local(directory)
        self.nonce = secrets.token_hex(16)
        self.folder = self.directory / ("rx_gain_" + self.nonce)
        self.folder.mkdir()
        self.pending = self.folder / "pending.json"
        self.state = self.taken = self.deadline_ns = None
        self.requested_db = self.submitted_ns = None

    def publish(self, state, current_db, detail=""):
        if state not in STATES:
            raise ValueError("增益控制状态无效")
        if state == "active" and self.state != state:
            self.active_ns = time.monotonic_ns()
        if state == "closing":
            # Called after the controller joins. take() leaves an already claimed
            # request alone. Publish the rejection before clients see closing.
            pending = self.take()
            if pending is not None:
                self.reply(pending[0], False, current_db, "录波正在结束，本次请求未执行")
        _write(self.directory / STATUS, dict(state=state, nonce=self.nonce,
                                            current_db=current_db, detail=detail))
        self.state = state

    def take(self):
        if self.state != "active" or self.taken is not None:
            return None
        request_id = None
        try:
            try:
                req = _read(self.pending)
            except FileNotFoundError:
                return None
            if not _token(req.get("id")):
                raise ValueError("请求编号无效")
            request_id = req["id"]
            if (self.folder / (request_id + ".json")).exists():
                self.pending.unlink()  # Already answered. Never execute twice.
                return None
            if (set(req) != {"id", "nonce", "db", "start_ns", "deadline_ns"}
                    or req["nonce"] != self.nonce):
                raise ValueError("请求字段或录波实例不匹配")
            status = _status(self.directory)
            if status["nonce"] != self.nonce or status["state"] != "active":
                raise ValueError("录波实例已变更或已停止")
            db = _gain(req["db"])
            start, end = req["start_ns"], req["deadline_ns"]
            if not (type(start) is type(end) is int and self.active_ns <= start <= time.monotonic_ns()
                    < end <= start + MAX_WAIT * 10**9):
                raise ValueError("请求已过期或时间无效")
            self.deadline_ns = end  # Recheck immediately before applying a deferred gain.
            self.requested_db, self.submitted_ns = db, start
            error = ""
        except (ValueError, RecursionError, FileNotFoundError) as exc:
            db, error = None, str(exc)
        self.taken = request_id or secrets.token_hex(16)
        return self.taken, db, error

    def reply(self, request_id, ok, actual_db, detail=""):
        if self.taken is None or request_id != self.taken or type(ok) is not bool:
            raise ValueError("应答与已取出的请求不匹配")
        _write(self.folder / (request_id + ".json"),
               dict(id=request_id, nonce=self.nonce, ok=ok, actual_db=actual_db, detail=detail,
                    requested_db=self.requested_db, submitted_monotonic_ns=self.submitted_ns,
                    replied_monotonic_ns=time.monotonic_ns()),
               exclusive=True)
        self.pending.unlink()
        self.taken = self.deadline_ns = None
        self.requested_db = self.submitted_ns = None


def _set(directory, status, db, timeout):
    _gain(db)
    if not 0 < timeout <= MAX_WAIT:
        raise ValueError(f"等待时间应大于 0 且不超过 {MAX_WAIT} 秒")
    if status["state"] != "active":
        raise ValueError(f"当前状态为 {status['state']}，只有 active 才能调节增益")
    nonce, request_id = status["nonce"], secrets.token_hex(16)
    folder = directory / ("rx_gain_" + nonce)
    start = time.monotonic_ns()
    end = start + int(timeout * 10**9)
    try:
        _write(folder / "pending.json", dict(id=request_id, nonce=nonce, db=db,
                                            start_ns=start, deadline_ns=end), exclusive=True)
    except FileExistsError:
        raise ValueError("已有请求待处理，本次未提交") from None
    response = folder / (request_id + ".json")
    while True:
        try:
            answer = _read(response)
            break
        except FileNotFoundError:
            pass
        current = _status(directory)
        left = end - time.monotonic_ns()
        if current["nonce"] == nonce and current["state"] == "active" and left > 0:
            time.sleep(min(.01, left / 10**9))
            continue
        # The controller can reply between our first read and the state change.
        # Only the controller may release the pending slot, even on timeout.
        try:
            answer = _read(response)
            break
        except FileNotFoundError:
            if current["nonce"] != nonce:
                reason = "录波实例已更换"
            elif current["state"] != "active":
                reason = f"录波状态已变为 {current['state']}"
            else:
                reason = "等待超时"
            raise InterruptedError(f"{reason}，请求 {request_id} 尚未收到应答，未重试。请核对回读和记录") from None
    if answer.get("id") != request_id or answer.get("nonce") != nonce:
        raise ValueError("应答与本次请求不匹配")
    actual = answer.get("actual_db")
    reading = _readback(actual)
    if answer.get("ok") is not True:
        raise ValueError(f"调节失败，{reading}。{answer.get('detail', '')}")
    if actual != int(db) or answer.get("requested_db") != int(db):
        raise ValueError("增益应答与请求不匹配")
    print(f"RX 请求 {db} dB，{reading}。{answer.get('detail', '')}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="查看本次录波状态").add_argument("directory")
    set_cmd = commands.add_parser("set", help="提交一次接收增益请求", allow_abbrev=False)
    set_cmd.add_argument("directory")
    set_cmd.add_argument("db", help="0 至 76 的整数")
    set_cmd.add_argument("--timeout", type=float, default=2, help="最长等待秒数，默认 2 秒")
    args = parser.parse_args(argv)
    try:
        directory = _local(args.directory)
        status = _status(directory)
        if args.command == "status":
            print(f"控制状态 {status['state']}，RX {_readback(status.get('current_db'))}。{status.get('detail', '')}")
            return int(status["state"] == "failed")
        _set(directory, status, args.db, args.timeout)
        return 0
    except InterruptedError as exc:
        print(f"RX 增益请求结果未确认。{exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RecursionError, OverflowError) as exc:
        print(f"RX 增益控制失败。{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
