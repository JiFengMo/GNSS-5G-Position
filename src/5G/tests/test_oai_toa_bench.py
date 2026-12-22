"""Exercise the two-computer runbook's data path with synthetic OAI logs and IQ."""

from fractions import Fraction
import json
from pathlib import Path
import sys
import tempfile

from test_replay_sib1 import FS, HARDWARE_START, put_symbol, save_capture, ssb_symbols
from test_ssb_one_way import run


TOOLS = Path(__file__).resolve().parents[1] / "tools"
RATE = 2 * FS
TX_RATE = 2 * RATE
TICK_NS = Fraction(10**9, RATE)
PPS_HOST = 1_800_000_001
PPS_DEVICE = PPS_HOST - 1
CP_OFFSET = 2208

# Independent py3gpp 0.6.0 nrBCH, PCI0, MIB 0x01608c, Lmax8, half-frame 0.
BCH = {
    0: "ecd3c7f8c2a8023d167c29162c46f8927a45ecd3516ec7f8543ec2a880ea167c94ab023d"
       "bf802916bad02c466e04f8927a45516e543e94ab80eabf80bad06e04ecd3c7f8c2a8023d1"
       "67c29162c46f8927a45ecd3516ec7f8543ec2a880ea167c94ab023dbf802916bad02c46",
    2: "46493d32bf4f4aba3bcb31c14c43c8c7b6468a8532c2f1fe4f407383343bf707bab58676"
       "3e31fd0dbc4c808fc737040b7a8afe0e838c7679f8f7f2fd70800bfb46493d32bf4f4aba3"
       "bcb31c14c43c8c7b6468a8532c2f1fe4f407383343bf707bab586763e31fd0dbc4c808f",
}


def replay_fixture(executable, folder, sfn, propagation_samples, fixed_samples, paired=False):
    folder.mkdir()
    start_tick = (14 if paired else PPS_DEVICE) * RATE + sfn * (RATE // 100)
    sample = 8192
    waveform = bytearray(4 * 16384)
    position = sample
    for symbol in ssb_symbols(True, pci=0, bch=BCH[sfn]):
        position = put_symbol(waveform, symbol, position, 36, RATE)
    capture = save_capture(folder, waveform, n78=True)
    metadata = capture.with_suffix(".meta.txt")
    metadata.write_text(metadata.read_text().replace(f"ts_first={HARDWARE_START}", f"ts_first={start_tick}"))
    blocks = folder / "blocks.csv"
    cut = len(waveform) // 8
    blocks.write_text("block,file_offset_bytes,samples,hardware_sample,time_full_s,time_frac_s\n"
                      f"0,0,{cut},{start_tick},0,0\n"
                      f"1,{cut * 4},{cut},{start_tick + cut},0,0\n")
    rx = folder / "rx.log"
    epoch = f"{sfn+20:032x}" if paired else "bench-run"
    rx.write_text(run([executable, str(capture), "--toa-rx", epoch]))

    oai_log = folder / "gnb.log"
    tx_buffer_tick = 2 * (start_tick + sample - propagation_samples - fixed_samples) - CP_OFFSET
    trace = (f"[HW] TOA_PPS host_tai={PPS_HOST} device_second={PPS_DEVICE} shift_ms=0\n"
             f"[PHY] TOA_SSB sfn={sfn} pci=0 cp_offset={CP_OFFSET}\n"
             f"[HW] TOA_TX sfn={sfn} tick={tx_buffer_tick} rate_hz={TX_RATE} sent=15360 requested=15360\n")
    oai_log.write_text(trace)
    manifest = folder / "capture.json"
    state = {"mode": "oai_tai", "verified_host_tai_seconds": PPS_HOST,
             "verified_pps_seconds": PPS_DEVICE, "tai_shift_ms": 0}
    if paired:
        first = 13*RATE
        tx_buffer_tick = start_tick + sample - propagation_samples - fixed_samples - 1104
        trace = (f"[HW] TOA_PPS_PAIR session={epoch} zero=0 verified=11 count=12 master_hz=30720000\n"
                 f"[HW] TOA_TX sfn=100 tick={first} rate_hz={RATE} sent=7680 requested=7680\n"
                 f"[PHY] TOA_SSB sfn={sfn} pci=0 cp_offset=1104\n"
                 f"[HW] TOA_TX sfn={sfn} tick={tx_buffer_tick} rate_hz={RATE} sent=7680 requested=7680\n")
        rows = []
        for i in range(15):
            t = i-3 if i >= 3 else i+7
            rows.append(dict(i=i, label=i-3, exchange_ms=4.2,
                             windows=dict(edge=[t, 0 if i >= 3 else .2], rate=30720000),
                             linux=dict(edge=[t, 0 if i >= 3 else .7], rate=30720000)))
        state = dict(mode="paired_pps", clock_basis="shared_external_pps", session_id=epoch,
                     armed_seconds=0, verified_pps_seconds=11, paired=15, labels_checked=12,
                     max_pair_difference_ticks=0, observations=rows, first_tx_tick=str(first), tx_rate_hz=RATE)
        oai_log.write_text(trace)
    manifest.write_text(json.dumps({"complete": True, "actual": {"pps_epoch": state}}))
    cmd = [sys.executable, str(TOOLS / "oai_toa_events.py"), "--log", str(oai_log), "--capture", str(manifest)]
    if not paired:
        cmd += ["--epoch", epoch]
    tx = folder / "tx.csv"
    tx.write_text(run(cmd))
    offset, rate = (1104, RATE) if paired else (CP_OFFSET, TX_RATE)
    assert f"{epoch},0,{sfn},0,0,{tx_buffer_tick + offset},{rate},ok" in tx.read_text()
    oai_log.write_text(trace + "[HW] TOA_TX_ERROR code=8 tick=-1\n")
    assert "UHD reported a transmit error" in run(cmd, code=1)
    if paired:
        oai_log.write_text(trace.replace(epoch, "a"*32))
        assert "session mismatch" in run(cmd, code=1)
    else:
        oai_log.write_text(trace.replace("shift_ms=0", "shift_ms=500"))
        assert "different PPS labeling shifts" in run(cmd, code=1)
    oai_log.write_text(trace)
    return [sys.executable, str(TOOLS / "ssb_one_way.py"), "--rx", str(rx), "--tx", str(tx),
            "--setup-id", "cable-bench"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="oai-toa-bench-") as tmp:
        root = Path(tmp)
        calibration = replay_fixture(sys.argv[1], root / "cal", 0, propagation_samples=2, fixed_samples=4)
        path = root / "calibration.json"
        path.write_text(run([*calibration, "--reference-delay-ns", str(2 * TICK_NS)]))
        measured = replay_fixture(sys.argv[1], root / "check", 2, propagation_samples=5, fixed_samples=4)
        result = json.loads(run([*measured, "--calibration", str(path)]))
        observation, = result["observations"]
        assert observation["status"] == "ok", result
        assert abs(observation["propagation_delay_ns"] - float(5 * TICK_NS)) < .2, result
        print(f"expected {float(5 * TICK_NS):.6f} ns, recovered {observation['propagation_delay_ns']:.6f} ns")
        calibration = replay_fixture(sys.argv[1], root / "paired-cal", 0, 2, 4, paired=True)
        path.write_text(run([*calibration, "--reference-delay-ns", str(2*TICK_NS)]))
        measured = replay_fixture(sys.argv[1], root / "paired-check", 2, 5, 4, paired=True)
        result = json.loads(run([*measured, "--calibration", str(path)]))
        observation, = result["observations"]
        assert observation["status"] == "ok", result
        assert abs(observation["propagation_delay_ns"] - float(5*TICK_NS)) < .2, result
        print(f"paired_pps: recovered {observation['propagation_delay_ns']:.6f} ns in independent session")
