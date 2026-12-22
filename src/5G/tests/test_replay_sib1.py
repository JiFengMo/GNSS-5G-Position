"""Exercise the public replay CLI with an independently assembled FR1 IQ file."""

import cmath
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


PCI, FFT, FS = 84, 512, 7_680_000
SLOT_SAMPLES, SSB_OFFSET, CFO = 7680, 22_500, 2400
FRAME_1023 = -4 * SLOT_SAMPLES + 224
FRAME_0 = FRAME_1023 + 10 * SLOT_SAMPLES
PDCCH_START = FRAME_0 + SLOT_SAMPLES
HARDWARE_START = 2**53 + 5
CORESET_FIRST_SC = -120 - 2 * 12 - 3

# pycrate 0.7.11 BCCH-BCH MIB 0x7e308c: k_SSB 3, CORESET0/SearchSpace0 1/1.
# py3gpp 0.6.0 nrBCH for SFN 1023, HRF 1, Lmax 4 and PCI 84.
BCH = ("8f62ea917657ae43ec5bcbb0a8893285b35e8f9d2952ea6e4a6b76a82f98eca4927faebc0873"
       "cb4f94b5a876f146327ab3a129ad4a9492802f67088c944af1b98f62ea917657ae43ec5bcbb0"
       "a8893285b35e8f9d2952ea6e4a6b76a82f98eca4927faebc0873cb4f94b5a876")
# OAI polar_encoder_fast at 9b8843b4f711e4c2c1e3e6b9ad19a0b3a757593c.
# AL4, A=37, SI-RNTI, payload 0x7b0160000: RIV 123, TDA 0, MCS 5, RV 2.
DCI = ("effe833889324f5e150445541f0e299273c8239879c2d6c78c9ddccd8697b00bea51ba01e05b"
       "26372c3d40fbbfae4af1b5a4d962d368")
# py3gpp RV2 and pycrate 0.7.11 SIB1 from generate_sib1_pdsch_vectors.py.
PDSCH = ("a86a04a02a26a2a18000a20a389821ca11451c40060000100020200214a80e99e27a1002"
         "7885d58c049383a4e7082aaa2aaad20f4c0274d2be90730ca000c682b28ade596b500d4a"
         "20894ed10270e703505715999500d041516c4c5128a2870d2ad50b7aaa803694ee310910"
         "67554149c055840000551d3c5438a7965c5254888a2102000400556565b14a0993ab0501"
         "4dce35ab8608a1a28a8a8812388fd2a85511")
TB = ("440008200201000001000000042a0200000000000cc0db240210000000cd06d922402b00"
      "50c48c7fc321d00940000000000000000000000000000000")
# The n78 profile uses the same DCI allocation with a 30 kHz MIB, k_SSB=6
# (three 30 kHz subcarriers), and the SIB1 from the generator's --n78 option.
BCH_N78 = ("c87a7fa431b043f1866ef42f45c4f21a04b6c8854c977f5bfd7c314fb55d86918f3d430ec71"
           "cf4d08908453bc129f2e504494c68fd838fc2b5a2c7e389f7c1d6c87a7fa431b043f1866ef"
           "42f45c4f21a04b6c8854c977f5bfd7c314fb55d86918f3d430ec71cf4d08908453b")
PDSCH_N78 = ("e860be0934862d6c983551541216fa725fb9a6455438aaa8447930d85f0eae80e08aab6f12f"
             "ea1e2a8280b982e2288ed696b728dfd40eda01653f1360c0b8ec94939597fb114d4a09b1"
             "e390344226e9a0c5246ac9245d475d0a769d4e803937ce46d9c5f7b2872884127047616"
             "235464f7009131b074830dd1ac07c73d0e518ab87003150e66cde2b2f05f0d31b9c19158"
             "2014e70f2289eca092e0dc94167ac021e9")
TB_N78 = ("440008200201000001000000042a4213402800009a51c32cc226e080a0000080801042000"
          "00134a1c32cc88c40035a998fbc049d0082c07601228000")


def gold(seed, count):
    x1 = [1] + [0] * 30
    x2 = [(seed >> i) & 1 for i in range(31)]
    for i in range(1600 + count):
        x1.append(x1[i] ^ x1[i + 3])
        x2.append(x2[i] ^ x2[i + 1] ^ x2[i + 2] ^ x2[i + 3])
    return [a ^ b for a, b in zip(x1[1600:1600 + count], x2[1600:1600 + count])]


def qpsk(bits):
    return iter(complex(1 - 2 * i, 1 - 2 * q) for i, q in zip(bits[::2], bits[1::2]))


def scramble(word, seed):
    bits = [byte >> i & 1 for byte in bytes.fromhex(word) for i in range(7, -1, -1)]
    return [a ^ b for a, b in zip(bits, gold(seed, len(bits)))]


def mseq(seed, tap):
    seq = list(seed)
    for i in range(120):
        seq.append(seq[i] ^ seq[i + tap])
    return seq


def ssb_symbols(n78, *, pci=PCI, bch=None):
    pss = mseq([0, 1, 1, 0, 1, 1, 1], 4)
    sss_a = mseq([1, 0, 0, 0, 0, 0, 0], 4)
    sss_b = mseq([1, 0, 0, 0, 0, 0, 0], 1)
    data = qpsk(scramble(bch if bch is not None else (BCH_N78 if n78 else BCH), pci))  # SSB index 0
    issb = 0 if n78 else 4  # With Lmax=4, HRF=1 adds 4 to the DM-RS index.
    pilots = qpsk(gold((2048 * (pci // 4 + 1) + 64) * (issb + 1) + pci % 4, 288))
    nid1, nid2 = divmod(pci, 3)
    m0, m1 = 15 * (nid1 // 112) + 5 * nid2, nid1 % 112
    yield {k - 64: 1 - 2 * pss[(k + 43 * nid2) % 127] for k in range(127)}
    for symbol in range(1, 4):
        grid = {}
        for k in range(240):
            if symbol != 2 or k < 48 or k >= 192:
                grid[k - 120] = next(pilots if k % 4 == pci % 4 else data)
            elif 56 <= k <= 182:
                m = k - 56
                grid[k - 120] = (1 - 2 * sss_a[(m + m0) % 127]) * (1 - 2 * sss_b[(m + m1) % 127])
        yield grid


def dl_rs_seed(slot, symbol):
    return (1 << 17) * (14 * slot + symbol + 1) * (2 * PCI + 1) + 2 * PCI


def pdcch_symbols(coreset_first_sc, slot=1, codeword=DCI):
    data = qpsk(scramble(codeword, PCI))
    for symbol in (0, 1):
        pilots = qpsk(gold(dl_rs_seed(slot, symbol), 144))
        grid = {}
        for k in range(288):
            selected = k // 12 in range(6) or k // 12 in range(12, 18)
            if k % 4 == 1:
                pilot = next(pilots)
                if selected:
                    grid[coreset_first_sc + k] = pilot
            elif selected:
                grid[coreset_first_sc + k] = next(data)
        yield grid


def pdsch_symbols(invert, n78, coreset_first_sc, *, slot=1, codeword=None, rnti=0xffff, dmrs_rb=3):
    if codeword is None:
        codeword = PDSCH_N78 if n78 else PDSCH
    data = qpsk([bit ^ invert for bit in scramble(codeword, (rnti << 15) + PCI)])
    first_sc = coreset_first_sc + 3 * 12
    for symbol in range(2, 14):
        if symbol in (2, 7, 11):
            pilots = list(qpsk(gold(dl_rs_seed(slot, symbol), dmrs_rb * 12 + 72)))[dmrs_rb * 6:]
            yield {first_sc + 2 * k: value for k, value in enumerate(pilots)}
        else:
            yield {first_sc + k: next(data) for k in range(72)}


def put_symbol(capture, grid, start, cp, fs):
    roots = [cmath.exp(2j * cmath.pi * n / FFT) for n in range(FFT)]
    td = [sum(value * roots[k * n % FFT] for k, value in grid.items()) for n in range(FFT)]
    for i, value in enumerate(td[-cp:] + td):
        value *= 90 * cmath.exp(2j * cmath.pi * (SSB_OFFSET + CFO) * (start + i) / fs)
        struct.pack_into("<hh", capture, 4 * (start + i), round(value.real), round(value.imag))
    return start + cp + FFT


def waveform(invert=0, n78=False, *, pdsch_codeword=None):
    fs, cp0 = (2 * FS, 44) if n78 else (FS, 40)
    half_frame_slots = 10 if n78 else 5
    pdcch_start = PDCCH_START + (half_frame_slots - 5) * SLOT_SAMPLES
    capture = bytearray(4 * (pdcch_start + SLOT_SAMPLES))
    ssb_slot_start = FRAME_1023 + 5 * SLOT_SAMPLES
    start = ssb_slot_start + 2 * FFT + cp0 + 36
    for grid in ssb_symbols(n78):
        start = put_symbol(capture, grid, start, 36, fs)
    start = pdcch_start
    coreset_first_sc = CORESET_FIRST_SC + (12 if n78 else 0)
    for grid, cp in zip(pdcch_symbols(coreset_first_sc), (cp0, 36)):
        start = put_symbol(capture, grid, start, cp, fs)
    for symbol, grid in enumerate(pdsch_symbols(invert, n78, coreset_first_sc, codeword=pdsch_codeword), 2):
        start = put_symbol(capture, grid, start, 40 if symbol == 7 and not n78 else 36, fs)
    return capture


def save_capture(directory, capture, gap=0, n78=False):
    path = directory / "capture.c16"
    path.write_bytes(capture)
    count = len(capture) // 4
    scs, fs, center, band = (30, FS * 2, 3_619_200_000, 78) if n78 else (15, FS, 2_114_550_000, 1)
    path.with_suffix(".meta.txt").write_text(
        f"tag=raw_iq_capture\nformat=sc16_le\nfs_hz={fs}\ncenter_freq_hz={center}\n"
        f"ssb_scs_khz={scs}\nssb_period_ms=20\nssb_freq_offset_hz={SSB_OFFSET}\n"
        f"nr_band={band}\ntarget_pci=-1\nnsamps={count}\nts_first={HARDWARE_START}\ncomplete=1\n",
        encoding="ascii",
    )
    cut = count // 2
    (directory / "blocks.csv").write_text(
        "block,file_offset_bytes,samples,hardware_sample,time_full_s,time_frac_s\n"
        f"0,0,{cut},{HARDWARE_START},0,0\n"
        f"1,{cut * 4},{count - cut},{HARDWARE_START + cut + gap},0,0\n",
        encoding="ascii",
    )
    return path


def run(executable, path, chunk, code, *records):
    completed = subprocess.run([executable, str(path), "--sib1", "--read-samples", str(chunk)],
                               text=True, capture_output=True, check=False)
    output = completed.stdout + completed.stderr
    assert completed.returncode == code, output
    for record in records:
        assert record in output, output
    if code:
        assert "sib1_tb: crc=ok" not in output, output
    return completed.stdout


def main(executable):
    with tempfile.TemporaryDirectory(prefix="nr replay ") as tmp:
        directory = Path(tmp)
        capture = waveform()
        path = save_capture(directory, capture)
        for chunk in (65536, 1024, 257):
            log = run(executable, path, chunk, 0,
                      "PBCH OK pci=84 ssb=0", "sfn=1023 mib_payload=0x7e308c",
                      "replay_type0: status=ok coreset0=1 search_space0=1 n0=0 scs_khz=15 k_ssb=3",
                      "half_frame=1", f"frame_start_file_sample={FRAME_1023}",
                      "replay_pdcch: status=crc_fail frame=0 slot=0",
                      "replay_pdcch: status=crc_ok frame=0 slot=1",
                      "mcs=5 rv=2", "sib1_tb: crc=ok pci=84 frame=0 slot=1",
                      f"bytes=60 hex={TB}")
        log_path = directory / "replay.log"
        log_path.write_text(log, encoding="utf-8")
        if importlib.util.find_spec("pycrate_asn1dir"):
            decoder = Path(__file__).resolve().parents[1] / "tools" / "decode_sib1_rach.py"
            fields = json.loads(subprocess.check_output(
                [sys.executable, str(decoder), "--log", str(log_path)]))
            assert fields["rrc_message"] == "systemInformationBlockType1", fields
            assert fields["rach-ConfigCommon"]["rach-ConfigGeneric"]["prach-ConfigurationIndex"] == 43, fields
        save_capture(directory, capture[:4 * (PDCCH_START + 3500)])
        run(executable, path, 257, 4, "replay_pdcch: status=crc_ok frame=0 slot=1",
            "sib1_tb: status=need_iq")
        save_capture(directory, capture[:4 * (PDCCH_START + 180)])
        run(executable, path, 257, 4, "replay_pdcch: status=need_iq frame=0 slot=1")
        save_capture(directory, waveform(invert=1))
        run(executable, path, 1024, 4, "sib1_tb: status=crc_fail")
        save_capture(directory, capture, gap=1)
        run(executable, path, 257, 1, "replay_iq: status=sample_gap")
        save_capture(directory, bytes(len(capture)))
        run(executable, path, 1024, 2, "replay_ssb: status=no_pss")

        save_capture(directory, waveform(n78=True), n78=True)
        n78_log = run(executable, path, 257, 0, "sfn=1023 mib_payload=0x7f608c",
                      "sib1_tb: crc=ok pci=84 frame=0 slot=1", f"bytes=60 hex={TB_N78}")
        if importlib.util.find_spec("pycrate_asn1dir"):
            log_path.write_text(n78_log, encoding="utf-8")
            fields = json.loads(subprocess.check_output(
                [sys.executable, str(decoder), "--log", str(log_path), "--ro"]))
            assert fields["ssb_index"] == 0 and fields["ssb_sfn"] == 1023, fields
            rows = fields["prach_ro"]["occasions"]
            assert [(row["sfn"], row["slot"], row["start_symbol"]) for row in rows] == [
                (1, 19, symbol) for symbol in (0, 4, 8)], rows
            assert all((row["start_crb"], row["rb_count"], row["cb_preamble_last"]) == (0, 12, 59)
                       for row in rows), rows
            if importlib.util.find_spec("numpy"):
                ro_path = directory / "ro.json"
                ro_path.write_text(json.dumps(fields), encoding="utf-8")
                msg1_tool = decoder.with_name("msg1_iq.py")
                iq_path = directory / "msg1.c16"
                cmd = [str(ro_path), str(iq_path), "--point-a-bin=-128"]
                generated = json.loads(subprocess.check_output(
                    [sys.executable, str(msg1_tool), "generate", *cmd, "--preamble", "7",
                     "--delay-samples", "37", "--cfo-hz", "2350"]))
                detected = json.loads(subprocess.check_output([sys.executable, str(msg1_tool), "detect", *cmd]))
                assert generated["nominal_start_sample"] == 384224, generated
                assert generated["first_tone_bin"] == -126 and generated["cp_samples"] == 152, generated
                assert detected["preamble_index"] == 7 and detected["first_sample"] == 384261, detected
                assert abs(detected["estimated_cfo_hz"] - 2350) < 0.5, detected


if __name__ == "__main__":
    main(sys.argv[1])
