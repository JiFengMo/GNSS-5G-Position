"""Check the terminal ranging CLI against independent timestamp and IQ fixtures."""

import cmath
import csv
from fractions import Fraction
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

from test_replay_sib1 import (
    BCH_N78, FS, FRAME_1023, HARDWARE_START, SLOT_SAMPLES, SSB_OFFSET, FFT, put_symbol, save_capture, ssb_symbols, waveform,
)


RATE = 2 * FS
TX_RATE = 2 * RATE
TICK_NS = Fraction(10**9, RATE)
BASE = HARDWARE_START
TOOL = Path(__file__).resolve().parents[1] / "tools" / "ssb_one_way.py"

# Independent py3gpp 0.6.0 nrBCH(mib_bits_msb_first, sfn, 1, 8, 0, 84).
# The MIB changes k_SSB from 6 to 7 at the SFN wrap and back after the gap.
PERIODIC_BCH = {
    1023: BCH_N78,
    1: ("6a4bc981e79321ffbba6823553d80fed5688c01ef54263d4db504dc6876511f31d3c8baa"
        "bef628606f1bf98d332ea5b8fcdd5f177105b7692d3014a3c54e997b6a4bc981e79321ff"
        "bba6823553d80fed5688c01ef54263d4db504dc6876511f31d3c8baabef628606f1bf98d"),
    511: ("e1a9c5e472096a2256444e6f067d22302d65e156f6d7c51bbec572f6657756bba6ee6add"
          "7d5c4e90cab10682110322cf2d9af628be3aa61165887da3ca4e11fce1a9c5e472096a22"
          "56444e6f067d22302d65e156f6d7c51bbec572f6657756bba6ee6add7d5c4e90cab10682"),
    513: ("5429a8bce6311f9de55be308527a511068eafe7c947f02e9daf24c64d9984f0e235eb5c8"
          "dfcb495d6eb9f82f6dd3fb45c2bf3e2a70a7890b73cd759ec4ecc7865429a8bce6311f9d"
          "e55be308527a511068eafe7c947f02e9daf24c64d9984f0e235eb5c8dfcb495d6eb9f82f"),
}


def run(arguments, code=0):
    result = subprocess.run(arguments, text=True, capture_output=True, check=False)
    assert result.returncode == code, (result.stdout, result.stderr)
    return result.stdout + result.stderr


def tx_csv(path, rows):
    with path.open("w", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("epoch", "pci", "sfn", "half_frame", "ssb_index", "tx_tick", "tx_rate_hz", "status"))
        for epoch, sfn, same_rate_tick, status in rows:
            writer.writerow((epoch, 84, sfn, 1, 0, same_rate_tick * 2, TX_RATE, status))


def rx_line(epoch, sfn, tick, fractional_tick):
    return (f"toa_rx: epoch={epoch} pci=84 sfn={sfn} half_frame=1 ssb_index=0 "
            f"rx_tick={tick} rx_frac={fractional_tick} rx_rate_hz={RATE}\n")


def verify_matching(directory):
    rx_log = directory / "rx.log"
    tx_log = directory / "tx.csv"
    cmd = [sys.executable, str(TOOL), "--rx", str(rx_log), "--tx", str(tx_log)]
    frame_ticks = RATE // 100
    wrap_ticks = 1024 * frame_ticks
    rx_log.write_text(rx_line("cal", 1023, BASE + 2, "0.5"), encoding="ascii")
    tx_csv(tx_log, [("old", 1023, BASE, "ok"), ("cal", 1023, BASE, "ok")])
    baseline = run([*cmd, "--setup-id", "bench", "--reference-delay-ns", str(TICK_NS / 2)])
    assert Fraction(json.loads(baseline)["calibration"]["fixed_delay_ns"]) == 2 * TICK_NS
    calibration = directory / "calibration.json"
    calibration.write_text(baseline, encoding="ascii")

    # Independent run with different true delay, out-of-order events, an SFN
    # wrap, a repeated SFN and an event logged under a different clock epoch.
    rx_log.write_text(rx_line("measure", 1023, BASE + 3, "0.25") +
                      rx_line("measure", 0, BASE + frame_ticks + 3, "0.25") +
                      rx_line("measure", 1023, BASE + wrap_ticks + 3, "0.25") +
                      rx_line("other", 7, BASE + 2, "0.25"), encoding="ascii")
    tx_csv(tx_log, [("measure", 1023, BASE + wrap_ticks, "ok"),
                    ("measure", 1023, BASE, "ok"),
                    ("measure", 0, BASE + frame_ticks, "ok"), ("measure", 7, BASE, "ok")])
    applied = [*cmd, "--setup-id", "bench", "--calibration", str(calibration)]
    report = json.loads(run(applied))
    assert report["results"] == 3, report
    for row in report["observations"][:3]:
        assert row["propagation_delay_ns"] == float(TICK_NS * Fraction(5, 4)), row
        assert abs(row["distance_m"] - 24.397172688802083) < 1e-10, row
    assert report["observations"][3]["status"] == "no_tx_in_window", report
    assert "setup ID does not match" in run([*applied, "--setup-id", "different"], 1)

    rx_log.write_text(rx_line("measure", 1023, BASE + 3, "0.25"), encoding="ascii")
    tx_csv(tx_log, [("measure", 1023, BASE, "ok"), ("measure", 1023, BASE + 1, "ok")])
    assert json.loads(run(applied, 2))["observations"][0]["status"] == "ambiguous"
    tx_csv(tx_log, [("measure", 1023, BASE, "late")])
    row = json.loads(run(applied, 2))["observations"][0]
    assert row["status"] == "tx_error" and "distance_m" not in row, row
    tx_csv(tx_log, [("measure", 1023, BASE + 2, "ok")])
    row = json.loads(run(applied, 2))["observations"][0]
    assert row["status"] == "negative_delay" and "distance_m" not in row, row
    tx_csv(tx_log, [("measure", 1023, BASE, "ok")])
    line = rx_line("measure", 1023, BASE + 3, "0.25")
    rx_log.write_text(line * 2, encoding="ascii")
    assert all(row["status"] == "ambiguous" for row in json.loads(run(applied, 2))["observations"])


def verify_periodic_iq(executable, directory):
    period = RATE // 50  # 20 ms
    first = RATE // 100 - 1  # Both initial bursts straddle a scan boundary.
    restart = first + 7 * period + SLOT_SAMPLES
    # Shift the tracked arrivals by -1 and +2 actual samples. Reusing the
    # predicted timestamp would pass the SFN test but fail the delay check.
    expected = [(first, 1023), (first + period - 1, 1), (restart, 511), (restart + period + 2, 513)]
    iq = bytearray(4 * (restart + 2 * period))

    def place(position, bch):
        for symbol in ssb_symbols(n78=True, bch=bch):
            position = put_symbol(iq, symbol, position, 36, RATE)

    for sample, sfn in expected:
        place(sample, PERIODIC_BCH[sfn])
    # Valid PSS/SSS and DM-RS, invalid PBCH, then four silent periods. A
    # prediction cannot supply a measurement. The returning cell has a new
    # timing phase and SFN unrelated to a continuation of the old sequence.
    place(first + 2 * period, "a5" * 108)
    path = save_capture(directory, iq, n78=True)
    metadata = path.with_suffix(".meta.txt")
    metadata.write_text(metadata.read_text(encoding="ascii").replace("target_pci=-1", "target_pci=84"),
                        encoding="ascii")
    received = run([executable, str(path), "--toa-rx", "periodic"])
    rows = [dict(field.split("=", 1) for field in line.split()[1:])
            for line in received.splitlines() if line.startswith("toa_rx: ")]
    assert len(rows) == len(expected), received
    for (sample, sfn), row in zip(expected, rows):
        assert row["epoch"] == "periodic" and int(row["pci"]) == 84, received
        assert int(row["sfn"]) == sfn and row["half_frame"] == "1" and row["ssb_index"] == "0", received
        delay = int(row["rx_tick"]) - HARDWARE_START - sample + float(row["rx_frac"])
        assert abs(delay) < 0.25, received
    assert [row["source"] for row in rows] == ["search", "track", "search", "track"], received
    assert [int(row["mib_payload"], 16) for row in rows] == [
        0x7f608c, 0x01708c, 0x3f608c, 0x41608c], received
    assert "replay_tracking: attempts=6 accepted=2 lost=1" in received, received
    optional = run([executable, str(path), "--toa-rx", "periodic", "--first-path"])
    assert optional.count("toa_path: ") == len(rows)
    assert optional.count("used=0 reason=") == len(rows)
    filtered = [s for s in optional.splitlines() if not s.startswith("toa_path: ")]
    assert filtered == received.splitlines()


def verify_first_path(executable, directory):
    # The dominant echo is after a scan boundary, the first arrival before it.
    # The two modes must emit the same event once, even across that boundary.
    boundary = RATE // 100
    first, gap = boundary - 2, 5
    iq = bytearray(4 * (boundary + RATE // 100))
    pos = first
    for grid in ssb_symbols(n78=True):
        pos = put_symbol(iq, grid, pos, 36, RATE)
    original = bytes(iq)
    for i in range(first, pos + gap):
        a, b = struct.unpack_from("<hh", original, 4*i)
        c, d = struct.unpack_from("<hh", original, 4*(i-gap))
        struct.pack_into("<hh", iq, 4*i, round(a + 1.4*c), round(b + 1.4*d))
    path = save_capture(directory, iq, n78=True)
    meta = path.with_suffix(".meta.txt")
    meta.write_text(meta.read_text().replace("target_pci=-1", "target_pci=84") +
                    "\nts_first_frac=0.5\n", encoding="ascii")
    cmd = [executable, str(path), "--toa-rx", "echo"]
    main = run(cmd)
    trial = run(cmd + ["--first-path"])
    assert "toa_path:" not in main
    assert trial.count("toa_path:") == 1 and "used=1 reason=two_path re_count=830" in trial, trial
    for log, expected in [(main, first+gap), (trial, first)]:
        row, = [dict(field.split("=", 1) for field in line.split()[1:])
                for line in log.splitlines() if line.startswith("toa_rx: ")]
        delta = int(row["rx_tick"]) - HARDWARE_START + float(row["rx_frac"]) - .5
        assert abs(delta-expected) < .3 and int(row["file_sample"]) == int(delta), row
        assert row["sfn"] == "1023" and row["source"] == "search"
    assert trial == run(cmd + ["--first-path", "--read-samples", "4093"])
    run([executable, str(path), "--first-path"], 1)
    run([executable, str(path), "--toa-rx", "--first-path"], 1)
    run(cmd + ["--first-path", "--first-path"], 1)
    run(cmd + ["--first-path", "--sib1"], 1)


def verify_ssb_lpf(executable, directory):
    from unittest.mock import patch
    import test_replay_sib1 as gen
    first = RATE // 100 - 2
    iq = bytearray(4 * (first + 6000))
    pos = first
    with patch.object(gen, "SSB_OFFSET", 0):
        for grid in ssb_symbols(n78=True):
            pos = put_symbol(iq, grid, pos, 36, RATE)
        path = save_capture(directory, iq, n78=True)
    meta = path.with_suffix(".meta.txt")
    content = meta.read_text() + "ts_first_frac=0.5\n"
    meta.write_text(content)
    cmd = [executable, str(path), "--toa-rx", "lpf", "--ssb-lpf"]
    log = run(cmd)
    assert "replay_ssb_lpf: taps=129 cutoff_hz=4500000 centered=yes" in log
    assert log == run(cmd + ["--read-samples", "4093"])
    assert "toa_path:" in run(cmd + ["--first-path"])
    (tick, frac), = re.findall(r"toa_rx: .*?rx_tick=(\d+) rx_frac=(\S+)", log)
    assert abs(int(tick) - HARDWARE_START + float(frac) - .5 - first) < .25
    assert path.read_bytes() == iq
    run(cmd + ["--ssb-lpf"], 1)
    run([executable, str(path), "--ssb-lpf"], 1)
    for k, val in (("ssb_freq_offset_hz=0", "ssb_freq_offset_hz=480000"),
                   ("ssb_scs_khz=30", "ssb_scs_khz=15"), ("fs_hz=15360000", "fs_hz=30720000")):
        meta.write_text(content.replace(k, val))
        assert "--ssb-lpf requires" in run(cmd, 1)


def verify_symbol_phase(executable, directory):
    # Exercise all four offsets within the PSS scan stride, both rotation
    # directions and a non-quadrature rotation. No TX table or timing hint.
    for d, phase in enumerate((0.0, 0.5, -0.5, 0.37)):
        first = 4000 + d
        iq = bytearray(4 * (first + 5 * FFT))
        position = first
        for s, grid in enumerate(ssb_symbols(n78=True)):
            # Remove the known per-symbol offset of this waveform generator.
            step = cmath.pi * (phase - 2 * SSB_OFFSET * (FFT + 36) / RATE)
            rotated = {k: v * cmath.exp(1j * step * s) for k, v in grid.items()}
            position = put_symbol(iq, rotated, position, 36, RATE)
        path = save_capture(directory, iq, n78=True)
        received = run([executable, str(path), "--toa-rx", "phase"])
        tick, frac = re.findall(r"toa_rx: .*?rx_tick=(\d+) rx_frac=(\S+)", received)[0]
        assert "observations=1" in received and "mib_payload=0x7f608c" in received, received
        assert abs(int(tick) - HARDWARE_START - first + float(frac)) < 0.25, received


def verify_iq(executable, directory):
    iq = waveform(n78=True)
    path = save_capture(directory, iq, n78=True)
    cmd = [executable, str(path), "--toa-rx", "iq-run"]
    received = run(cmd)
    expected = FRAME_1023 + 5 * SLOT_SAMPLES + 2 * FFT + 44 + 36
    match, = re.findall(r"toa_rx: epoch=iq-run pci=84 sfn=1023 half_frame=1 ssb_index=0 "
                        r"rx_tick=(\d+) rx_frac=(\S+) rx_rate_hz=(\d+)", received)
    tick, fraction, rate = match
    error_samples = int(tick) - HARDWARE_START - expected + float(fraction)
    assert int(rate) == RATE and abs(error_samples) < 0.25, received
    assert "observations=1" in received, received

    # Pair the real estimator output against an independently chosen TX tick.
    rx_log = directory / "iq.log"
    rx_log.write_text(received, encoding="ascii")
    tx_log = directory / "iq_tx.csv"
    tx_csv(tx_log, [("iq-run", 1023, HARDWARE_START + expected - 20, "ok")])
    report = json.loads(run([sys.executable, str(TOOL), "--rx", str(rx_log), "--tx", str(tx_log)]))
    assert abs(report["observations"][0]["raw_delay_ns"] - float(20 * TICK_NS)) < float(TICK_NS / 4), report

    # Place a second copy of the independent SSB vector across the 10 ms scan boundary.
    boundary = 2 * (RATE // 100) - 1
    two_ssbs = iq + bytes(4 * (boundary + 5 * FFT) - len(iq))
    position = boundary
    for symbol in ssb_symbols(n78=True):
        position = put_symbol(two_ssbs, symbol, position, 36, RATE)
    save_capture(directory, two_ssbs, n78=True)
    twice = run(cmd)
    samples = [int(tick) - HARDWARE_START + float(frac) for tick, frac in
               re.findall(r"toa_rx: .*?rx_tick=(\d+) rx_frac=(\S+)", twice)]
    assert len(samples) == 2 and all(abs(a - b) < 0.25 for a, b in zip(samples, (expected, boundary))), twice

    assert "verified hardware sample index" in run([*cmd, str(RATE // 2)], 1)
    metadata = path.with_suffix(".meta.txt")
    original = metadata.read_text(encoding="ascii")
    metadata.write_text(original + "\nts_first_frac=0.5\n", encoding="ascii")
    shifted_log = run(cmd)
    shifted = [int(tick) - HARDWARE_START + float(frac) for tick, frac in
               re.findall(r"toa_rx: .*?rx_tick=(\d+) rx_frac=(\S+)", shifted_log)]
    assert len(shifted) == 2 and all(abs(a - b - .5) < 1e-8 for a, b in zip(shifted, samples))
    assert re.findall(r"file_sample=(\d+)", shifted_log) == re.findall(r"file_sample=(\d+)", twice)
    for bad in ("1", "-0.5", "nan", "0.5\nts_first_frac=0.0"):
        metadata.write_text(original + f"\nts_first_frac={bad}\n", encoding="ascii")
        assert "invalid_metadata_or_index" in run(cmd, 1)
    metadata.write_text(original, encoding="ascii")
    precise_rate = "15360000.000000001"
    metadata.write_text(metadata.read_text(encoding="ascii").replace(f"fs_hz={RATE}\n", f"fs_hz={precise_rate}\n"),
                        encoding="ascii")
    assert f"rx_rate_hz={precise_rate} " in run(cmd)
    save_capture(directory, iq, gap=1, n78=True)
    assert "status=sample_gap" in run(cmd, 1)
    metadata.unlink()
    assert "verified hardware sample index" in run([*cmd, str(RATE)], 1)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ssb range ") as tmp:
        directory = Path(tmp)
        verify_matching(directory)
        verify_iq(sys.argv[1], directory)
        verify_periodic_iq(sys.argv[1], directory)
        verify_first_path(sys.argv[1], directory)
        verify_ssb_lpf(sys.argv[1], directory)
        verify_symbol_phase(sys.argv[1], directory)
