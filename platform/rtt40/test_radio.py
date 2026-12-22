"""Driver-free protocol tests. The fake never imports or probes UHD."""
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

import radio
from common import CP, LENGTH, PERIOD, PRE, PREFIX, PROFILE, RATE, RX, TX, WINDOW


class Stamp:
    def __init__(self, seconds):
        self.tick = round(seconds * RATE)

    @staticmethod
    def from_ticks(tick, rate):
        return Stamp(tick / rate)

    def to_ticks(self, rate):
        return self.tick


class Fake:
    def __init__(self, fault=None):
        self.fault = fault
        self.uhd = NS(usrp=NS(MultiUSRP=Mock(return_value=self), StreamArgs=lambda *a: NS()),
                      types=NS(TuneRequest=int, TimeSpec=Stamp, RXMetadata=NS, TXMetadata=NS,
                               TXAsyncMetadata=NS, RXMetadataErrorCode=NS(none=0),
                               StreamMode=NS(num_done=1, stop_cont=2), StreamCMD=lambda m: NS(mode=m)))
        self.edges = iter((0, 1, 2, 10, 11, 12, 12, 13))
        self.set_time_next_pps = Mock()
        self.get_mboard_name = lambda ch: "B210"
        self.get_usrp_rx_info = lambda ch: {"mboard_serial": "FAKE"}
        self.get_rx_stream = self.get_tx_stream = lambda args: self
        self.get_mboard_sensor = self.get_tx_sensor = self.get_rx_sensor = (
            lambda key, ch: NS(to_bool=lambda: True))
        self.cfg = {}
        self.commands, self.sent, self.pending = [], [], False

    def __getattr__(self, name):
        if name.startswith("set_"):
            return lambda val, ch: self.cfg.update({name[4:]: val})
        if name.startswith("get_"):
            return lambda ch: self.cfg[name[4:]]
        raise AttributeError(name)

    def get_time_last_pps(self, ch):
        self.now = Stamp(next(self.edges))
        if self.fault == "pps" and self.now.tick == 11 * RATE:
            self.now.tick += 2
        return self.now

    def get_time_now(self, ch):
        return self.now

    def issue_stream_cmd(self, cmd):
        self.commands.append(cmd)

    def send(self, data, md, timeout):
        self.sent.append((data, md))
        self.pending = True
        return data.shape[1] - int(self.fault == "short")

    def recv(self, data, md, timeout):
        offset = WINDOW - data.shape[1]
        md.has_time_spec, md.out_of_sequence, md.error_code = True, False, 0
        md.end_of_burst = offset > 0
        md.time_spec = Stamp(0)
        md.time_spec.tick = self.commands[-1].time_spec.tick + offset + 1
        if offset and self.fault == "gap":
            md.time_spec.tick += 1
        data[:] = .25 - .125j
        return WINDOW // 2

    def recv_async_msg(self, event, timeout):
        if not self.pending:
            return False
        self.pending = False
        event.channel, event.has_time_spec = 0, True
        event.event_code = 2 if self.fault == "underflow" else 1
        event.time_spec = Stamp(0) if self.fault == "stale" else self.sent[-1][1].time_spec
        return self.fault != "missing"


class RadioTest(unittest.TestCase):
    def simulate(self, dev, **overrides):
        self.meta, self.rows = [], []
        role = overrides.get("role", "base")
        kwargs = dict(role=role, serial="FAKE", tx_db=40, rx_db=20, armed=True,
                      cycles=2, ready=self.meta.append, emit=lambda *row: self.rows.append(row),
                      burst=lambda i: np.full((PREFIX + LENGTH[TX[role]], 2), 1024, "<i2"))
        with patch.dict(sys.modules, {"uhd": dev.uhd}), patch.object(radio.time, "sleep"):
            radio.capture(**(kwargs | overrides))

    def test_refuse_before_open(self):
        dev = Fake()
        for case in (dict(armed=False), dict(cycles=1501), dict(cycles=0), dict(tx_db=71),
                     dict(role="terminal", tx_db=51), dict(serial="FAKE,addr=other"),
                     dict(rx_db=float("nan"))):
            with self.assertRaises(ValueError):
                self.simulate(dev, **case)
        dev.uhd.usrp.MultiUSRP.assert_not_called()

    def test_both_roles(self):
        for role in TX:
            dev = Fake()
            self.simulate(dev, role=role, cycles=51)
            dev.uhd.usrp.MultiUSRP.assert_called_once_with("type=b200,serial=FAKE")
            dev.set_time_next_pps.assert_called_once()
            self.assertEqual(self.meta[0]["pps_ticks"], [k * RATE for k in (10, 11, 12)])
            self.assertEqual(dev.cfg["tx_freq"], PROFILE["center_hz"])
            self.assertEqual(dev.cfg["rx_antenna"], "TX/RX")
            self.assertEqual(len(self.rows), 51)
            for i, cp, tick, iq, ack in self.rows:
                t = 13 * RATE + i * PERIOD
                self.assertEqual(cp, t + CP[TX[role]])
                self.assertEqual(tick, t + CP[RX[role]] - PRE + 1)
                self.assertTrue(ack)
                self.assertEqual(iq.shape, (WINDOW, 2))
                self.assertEqual(iq.dtype, np.dtype("<i2"))
                self.assertTrue((iq == (8192, -4096)).all())
                cmd = dev.commands[i]
                self.assertEqual((cmd.mode, cmd.num_samps, cmd.stream_now), (1, WINDOW, False))
                data, md = dev.sent[i]
                self.assertEqual(md.time_spec.tick, cp - PREFIX)
                self.assertTrue(md.start_of_burst and md.end_of_burst and md.has_time_spec)
                self.assertTrue((data == (1 + 1j) / 32).all())

    def test_abort_without_retries(self):
        for fault, message in (("pps", "PPS"), ("short", "short TX"), ("gap", "discontinuity"),
                               ("missing", "ACK"), ("underflow", "ACK"), ("stale", "ACK")):
            with self.subTest(fault=fault):
                dev = Fake(fault)
                with self.assertRaisesRegex(ValueError, message):
                    self.simulate(dev)
                self.assertEqual(len(dev.sent), int(fault != "pps"))
                self.assertEqual(dev.commands[-1].mode, 2)
                self.assertEqual(self.rows, [])


if __name__ == "__main__":
    unittest.main()
