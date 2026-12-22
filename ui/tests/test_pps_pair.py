"""Offline cable and peer simulation. Never construct a UHD device."""
import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pps_pair as p


RATE = 30_720_000.023935355


def edge(ticks):
    seconds, residual = divmod(ticks, RATE)
    return [int(seconds), residual / RATE]


def snap(ticks, phase=.21):
    return dict(edge=edge(ticks), age=phase, rate=RATE)


class StepClock:
    def __init__(self, origin, remote):
        self.origin = origin
        self.remote = remote
        self.index = -1
        self.zero = None
        self.calls = 0
        self.writes = 0

    def health(self):
        pass

    def step(self):
        self.index += 1
        self.calls = 0
        if self.zero is not None:
            self.current = (self.index - self.zero) * p.HZ
        else:
            self.current = self.index * p.HZ + self.origin + int(self.remote and self.index > 0)
        return edge(self.current)

    def next_edge(self, previous=None):
        return self.step()

    def snap(self):
        if self.remote:
            self.step()
        self.calls += 1
        return snap(self.current, .205 if self.remote else .19 + self.calls * .01)

    def arm(self, expected):
        assert expected == edge(self.current)
        self.writes += 1
        self.zero = self.index + 1
        return snap(self.current, .215)


class TestPps(unittest.TestCase):
    def test_cable_session(self):
        for zero in (False, True):
            w = StepClock(67_733_935, False)
            l = StepClock(45_146_258, True)
            out = io.StringIO()
            errors = []
            @contextlib.contextmanager
            def simulated(serial, mode):
                self.assertEqual(mode, zero)
                yield w if serial == "w" else l

            with socket.socket() as listener, contextlib.redirect_stdout(out), \
                 patch.object(p, "device", simulated), patch.object(p.time, "sleep", return_value=None):
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                listener.settimeout(3)
                def server():
                    try:
                        conn, _ = listener.accept()
                        with conn:
                            p.session(conn, False, "l", zero)
                    except Exception as exc:
                        errors.append(exc)
                t = threading.Thread(target=server)
                t.start()
                with socket.create_connection(listener.getsockname(), timeout=3) as conn:
                    p.session(conn, True, "w", zero)
                t.join(4)
                self.assertFalse(t.is_alive())
            self.assertFalse(errors, errors)
            self.assertEqual((w.writes, l.writes), (int(zero), int(zero)))
            summary = [json.loads(s) for s in out.getvalue().splitlines() if 'summary' in s][0]
            self.assertEqual(summary["paired"], 15)
            self.assertEqual(summary["labels_checked"], 12 if zero else 0)
            self.assertEqual(summary["max_pair_difference_ticks"], 0 if zero else None)

    def test_linux_report_and_windows_record(self):
        for values, expected in (
            ([1.469604751459, 2.469604783232, 3.469604782453, 4.469604781674, 5.469604780895, 6.469604780115],
             [1, 0, 0, 0, 0]),
            ([2.204701821199, 3.204701820420, 4.204701819641, 5.204701818861, 6.204701818082, 7.204701817303],
             [0] * 5)):
            points = [dict(edge=[int(t), t%1], rate=RATE) for t in values]
            self.assertEqual([p.interval(a,b) for a,b in zip(points, points[1:])], expected)

    def test_lost_pulse(self):
        with self.assertRaisesRegex(RuntimeError, "irregular"):
            p.interval(snap(1), snap(1+2*p.HZ))

    def test_wrong_label_and_large_skew(self):
        for i in range(12):
            self.assertEqual(p.check_label(snap(i*p.HZ+1), i), 1)
            for n in [2, p.HZ, 3*p.HZ]:
                with self.assertRaisesRegex(RuntimeError, "wrong PPS"):
                    p.check_label(snap(i*p.HZ+n), i)

    def test_wrong_interval_or_phase_or_slow_connection(self):
        a = snap(0, .2)
        b = snap(0, .22)
        for remote, after, elapsed in [(snap(50, .5), b, .02), (snap(50), b, .30),
                                       (snap(50), snap(p.HZ, .22), .02), (snap(0, float("nan")), b, .02)]:
            with self.assertRaises(RuntimeError):
                p.bracket(a, remote, after, elapsed)

    def test_too_late_and_wrong_edge_never_write(self):
        clock = p.Clock.__new__(p.Clock)
        clock.can_zero = True
        clock.r = Mock()
        for reading in [snap(0, .60), snap(p.HZ)]:
            clock.snap = lambda: reading
            with self.assertRaisesRegex(RuntimeError, "late or wrong"):
                clock.arm([0, 0])
        clock.r.call.assert_not_called()

    def test_one_explicit_write_only(self):
        clock = p.Clock.__new__(p.Clock)
        clock.can_zero = True
        clock.r = Mock()
        clock.snap = lambda: snap(0)
        with contextlib.redirect_stdout(io.StringIO()):
            clock.arm([0, 0])
            with self.assertRaisesRegex(RuntimeError, "already requested"):
                clock.arm([0, 0])
        clock.r.call.assert_called_once_with("usrp_set_time_next_pps", clock.r.usrp, 0, 0., 0)

    def test_lost_reference(self):
        clock = p.Clock.__new__(p.Clock)
        clock.stop = threading.Event()
        clock.r = Mock()
        clock.r.text.return_value = "external"
        clock.r.sensor.return_value = False
        with self.assertRaisesRegex(RuntimeError, "lost 10 MHz"):
            clock.snap()
        clock.r.call.assert_not_called()

    def test_opt_in_mismatch(self):
        options = dict(kind="hello", version=p.VERSION, leader=False, zero=False, pre=p.PRE, post=p.POST)
        with patch.object(p, "send"), patch.object(p, "receive", return_value=options):
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                p.handshake(None, True, True)


if __name__ == "__main__":
    unittest.main()
