"""Independent gain-history fixtures. No UHD calls, hardware, or archived data."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rx_gain_audit as audit


def fixture():
    cfg = dict(mode="steps", settle_ms=5,
               steps=[dict(at_ms=30, rx_gain_db=25), dict(at_ms=120, rx_gain_db=20)])
    # Odd master tick above 2**53, two ticks per sample, fractional actual rate.
    fs = 1_000_000.25
    first = 20_000_005_000_000_001
    events = []
    for i, (offset, previous, db) in enumerate(((30001, 20, 25), (120001, 25, 20))):
        start = offset + 7
        before = first + 2 * start + 1
        events.append(dict(status="applied", planned_sample=offset, requested_db=db, actual_db=float(db),
                           previous_db=previous, received_at_request=offset+2, start_sample=start,
                           end_sample=start+5005, before_tick=str(before), after_tick=str(before+5),
                           request_ns=100+i*20, set_ns=104+i*20, readback_ns=105+i*20))
    meta = dict(kind="raw_iq_capture", complete=True, continuous_prefix=True, status="complete", error=None,
                target_samples=200000, samples_received=200000, samples_written=200000, file_bytes=800000,
                finite_samples=0, timestamp_rate_hz=2*fs, ticks_per_sample=2, first_timestamp_tick=str(first),
                first_hardware_sample=str(first//2), first_hardware_sample_frac=.5,
                first_time_full_s="10000000000", first_time_frac_s=1/(2*fs),
                requested=dict(duration_s=.2, sample_rate_hz=1_000_000, rx_gain_db=20, rx_gain_control=deepcopy(cfg)),
                actual=dict(sample_rate_hz=fs, master_clock_rate_hz=2*fs, rx_gain_db=20.),
                rx_gain_control=dict(mode="steps", initial_db=20., final_db=20., settle_ms=5, settle_samples=5001,
                                     bounds="device_time_bracket_plus_guard", host_clock="perf_counter_ns",
                                     events=events, ok=True, error=None))
    return cfg, meta


class TestGainAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"rx_gain_events.jsonl"
        self.cfg, self.meta = fixture()
        self.history = self.meta["rx_gain_control"]
        self.events = self.history["events"]

    def write(self):
        self.path.write_text("".join(json.dumps(e)+"\n" for e in self.events), encoding="utf8")

    def check(self):
        self.write()
        self.assertIsNone(audit.verify(self.meta, self.cfg, self.path))

    def reject(self, target, **changes):
        # Mutate both copies of an event so JSONL comparison alone cannot catch it.
        for key, value in changes.items():
            old = target[key]
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                target[key] = value
                self.write()
                audit.verify(self.meta, self.cfg, self.path)
            target[key] = old

    def test_master_ticks_and_rounded_settling(self):
        self.check()
        self.reject(self.meta, first_hardware_sample_frac=0., first_time_frac_s=0.,
                    timestamp_rate_hz=2e6, ticks_per_sample=1, samples_received=199999,
                    complete=False, continuous_prefix=False, finite_samples=200000)
        self.reject(self.meta["actual"], rx_gain_db=21, sample_rate_hz=1e6, master_clock_rate_hz=2e6)
        self.reject(self.history, initial_db=19, final_db=21, settle_ms=6, settle_samples=5000,
                    mode="manual", ok=False, error="readback failed", host_clock="wall")
        self.reject(self.cfg, settle_ms=0, steps=[])
        self.meta["requested"]["rx_gain_control"] = self.cfg
        self.cfg["steps"][1]["at_ms"] = 25
        with self.assertRaises(ValueError):
            audit.verify(self.meta, self.cfg, self.path)

    def test_bad_order_and_readbacks(self):
        a, b = self.events
        self.reject(b, previous_db=20, actual_db=19., requested_db=True, status="failed",
                    before_tick=int(b["before_tick"]), after_tick=str(int(b["before_tick"])-1),
                    planned_sample=120000, received_at_request=120000, start_sample=b["start_sample"]-1,
                    end_sample=b["end_sample"]+1, request_ns=104, set_ns=126, readback_ns=123)
        self.reject(a, received_at_request=a["start_sample"]+2)
        a.update(end_sample=b["planned_sample"],
                 after_tick=str(int(self.meta["first_timestamp_tick"])+2*(b["planned_sample"]-5002)))
        with self.assertRaisesRegex(ValueError, "interval"):
            self.check()
        self.events.pop()
        with self.assertRaisesRegex(ValueError, "steps"):
            self.check()

    def test_jsonl_required_and_exact(self):
        with self.assertRaises(ValueError):
            audit.verify(self.meta, self.cfg, self.path)
        self.write()
        a, b = self.path.read_text(encoding="utf8").splitlines()
        for text in ("", a, b+"\n"+a, a+"\n"+b+"\n{}", a+"\n"+b[:-1],
                     a+"\n"+b.replace("{", '{"status":"failed",', 1)):
            self.path.write_text(text, encoding="utf8")
            with self.assertRaises(ValueError):
                audit.verify(self.meta, self.cfg, self.path)

    def test_manual_or_unchanged_stream(self):
        self.cfg.update(mode="manual", steps=[])
        self.meta["requested"]["rx_gain_control"] = deepcopy(self.cfg)
        self.history["mode"] = "manual"
        for i, event in enumerate(self.events):
            del event["planned_sample"]
            event["request_id"] = str(i)*32
        self.check()
        self.reject(self.events[1], request_id="0"*32)
        self.events.clear()
        self.check()
        self.reject(self.history, final_db=25)

    def test_paired_phase_and_slow_response(self):
        fs = 30_720_000
        first = 4*fs
        n = fs//5
        job = self.meta["requested"]
        job.update(pps_epoch="paired_pps", prs20_rb=48, prs_power_q=184, prs_gain_rx_db=20,
                   prs_gain_tx_qdb=240, buffer_in_memory=True, rx_antenna="TX/RX", clock_source="external",
                   time_source="external", master_clock_rate_hz=fs, sample_rate_hz=fs,
                   bandwidth_hz=20_000_000, center_freq_hz=3_604_800_000)
        self.meta.update(target_samples=n, samples_received=n, samples_written=n, file_bytes=4*n,
                         finite_samples=n, end_of_burst=True, timestamp_rate_hz=fs, ticks_per_sample=1,
                         first_hardware_sample=str(first), first_hardware_sample_frac=0,
                         first_timestamp_tick=str(first), first_time_full_s="4", first_time_frac_s=0.)
        epoch = dict(mode="paired_pps", first_tx_tick=str(first+1), tx_rate_hz=fs+.25)
        self.meta["actual"].update(sample_rate_hz=fs, master_clock_rate_hz=fs, pps_epoch=epoch)
        self.history["settle_samples"] = 153600
        for event, ms, phase in zip(self.events, (30, 120), (10, 4)):
            offset = ms*30720
            start = (ms//20*20 + phase)*30720
            event.update(planned_sample=offset, received_at_request=offset, start_sample=start,
                         end_sample=start+153602, before_tick=str(first+start), after_tick=str(first+start+1),
                         tx_phase_tick=phase*30720, tx_phase_after_tick=phase*30720+1, ended_in_gap=True)
        self.check()
        a, b = self.events
        self.reject(epoch, mode="device", first_tx_tick=str(first), tx_rate_hz=fs)
        self.reject(b, tx_phase_tick=0, tx_phase_after_tick=0, ended_in_gap=False)
        # Same phase in the next period is outside the original gap.
        a.update(after_tick=str(int(a["after_tick"])+614400), end_sample=a["end_sample"]+614400,
                 ended_in_gap=False)
        self.check()
        self.reject(a, ended_in_gap=True)
        # A correct phase field is insufficient if the write starts at 14 ms.
        start = 134*30720
        b.update(start_sample=start, end_sample=start+153602, before_tick=str(first+start),
                 after_tick=str(first+start+1), tx_phase_tick=14*30720, tx_phase_after_tick=14*30720+1,
                 ended_in_gap=False)
        with self.assertRaisesRegex(ValueError, "paired TX gap"):
            self.check()


if __name__ == "__main__":
    unittest.main()
