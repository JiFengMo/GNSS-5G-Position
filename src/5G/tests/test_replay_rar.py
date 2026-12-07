"""Drive the public Msg2 replay path from external DCI and LDPC fixtures."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from test_replay_sib1 import (CORESET_FIRST_SC, FRAME_0, FS, SLOT_SAMPLES, TB_N78,
                             pdcch_symbols, pdsch_symbols, put_symbol, run, save_capture, waveform)


# OAI polar_encoder_fast (9b8843b4f711), A=37, E=432, RA-RNTI=0x010b,
# FDA=123, default TDA row 0, MCS=5, TB scaling 1/2. The second
# codeword has the same payload and RA-RNTI 0x010e.
RAR_DCI = ("4d3c60bbe73c6011c5b4e796423335ee904bb26917cc0677a3d281f02455ac7709d22bf08e"
           "5509788eff5c876f1edb00e899c51e4299")
WRONG_RNTI = ("7e0f5388d40f5322f687d4a5710006dda378815a24ff354490e1b2c317669f443ae118c3b"
              "d663a4bbdcc6fb45c2de833dbaaf62d71aa")
# py3gpp 0.6.0 --rar generator. 240-bit TBS, BG2, Z=32, RV0.
RAR_PDSCH = ("0e64252f120880b447191b6cd38621784507510151101100140505554551550510004500000"
             "5504044405055efe8f24fac74662242e47d6012936a6201706164a4076a4b328c6db268441"
             "13103090742cba854294c24227067aa00082ac21d7303a684423f925247a822220a420860"
             "6256a4b329dade20288bac802d84d204ac9d387c0001645282206894f20e04137051b2cb"
             "4811fa74fa63d1542651099271f5fb")

RAR_FRAME = FRAME_0 + 5 * SLOT_SAMPLES + 2 * 20 * SLOT_SAMPLES
WINDOW_END = RAR_FRAME + 10 * SLOT_SAMPLES


def rar_capture(initial_iq, slot, dci=RAR_DCI, pdsch_slot=None, *, pdsch=RAR_PDSCH):
    if pdsch_slot is None:
        pdsch_slot = slot
    start = RAR_FRAME + slot * SLOT_SAMPLES
    samples = max(WINDOW_END, RAR_FRAME + (max(slot, pdsch_slot) + 1) * SLOT_SAMPLES)
    capture = bytearray(initial_iq)
    capture.extend(bytes(4 * samples - len(capture)))
    first_sc = CORESET_FIRST_SC + 12
    for grid, cp in zip(pdcch_symbols(first_sc, slot, dci), (44, 36)):
        start = put_symbol(capture, grid, start, cp, FS * 2)
    # SIB1 offsetToPointA=10 (15 kHz RB units), CORESET offset=1
    # gives CORESET start CRB 4. The allocation begins another three RBs in.
    start = RAR_FRAME + pdsch_slot * SLOT_SAMPLES + 2 * 512 + 44 + 36
    for grid in pdsch_symbols(0, True, first_sc, slot=pdsch_slot, codeword=pdsch, rnti=267, dmrs_rb=7):
        start = put_symbol(capture, grid, start, 36, FS * 2)
    return capture


def main(replay, phy):
    tools = Path(__file__).resolve().parents[1] / "tools"
    sys.path.insert(0, str(tools))
    from replay_rar import parse_rar

    try:
        parse_rar(bytes.fromhex("c700000000000001"))
    except ValueError:
        pass  # An asserted E bit requires a following subPDU.
    else:
        raise AssertionError("accepted a truncated RAR extension")
    if not all(importlib.util.find_spec(dep) for dep in ("pycrate_asn1dir", "numpy")):
        print("RAR end-to-end test requires pycrate and NumPy")
        return 77

    with tempfile.TemporaryDirectory(prefix="rar iq ") as tmp:
        directory = Path(tmp)
        sb = waveform(n78=True)
        positive = rar_capture(sb, 2)
        path = save_capture(directory, positive, n78=True)
        log = directory / "replay.log"
        log.write_text(run(replay, path, 257, 0, f"bytes=60 hex={TB_N78}"), encoding="utf-8")
        config, msg1 = directory / "sib1.json", directory / "msg1.json"
        config.write_bytes(subprocess.check_output(
            [sys.executable, str(tools / "decode_sib1_rach.py"), "--log", str(log), "--ro"]))
        result = subprocess.check_output(
            [sys.executable, str(tools / "msg1_iq.py"), "generate", str(config), str(directory / "msg1.c16"),
             "--point-a-bin=-128", "--preamble", "7"])
        msg1.write_bytes(result)

        def receive(data, code):
            save_capture(directory, data, n78=True)
            completed = subprocess.run(
                [sys.executable, str(tools / "replay_rar.py"), str(config), str(msg1), str(path), "--phy", phy],
                capture_output=True, check=False, text=True)
            assert completed.returncode == code, completed.stdout + completed.stderr
            return json.loads(completed.stdout)

        found = receive(positive, 0)
        assert (found["status"], found["ra_rnti"], found["rar_sfn"], found["rar_slot"]) == ("matched", 267, 2, 2), found
        assert (found["window_start_sample"], found["window_end_sample"]) == (RAR_FRAME, WINDOW_END), found
        rar = found["rar"]
        assert found["backoff_indicator"] == 0, found
        assert (rar["rapid"], rar["timing_advance"], rar["ul_grant"], rar["temporary_c_rnti"]) == (
            7, 593, 0x04123699, 0x4601), found
        assert (rar["frequency_assignment"], rar["time_assignment"], rar["mcs"], rar["tpc_command"]) == (
            0x123, 6, 9, 4), found
        receive(positive[:4 * (RAR_FRAME + 2 * SLOT_SAMPLES + 1300)], 3)
        timed_out = receive(rar_capture(sb, 10), 2)  # First excluded slot, with a valid PDCCH/PDSCH.
        assert timed_out["reason"] == "no_ra_rnti_dci", timed_out
        wrong_type1_slot = receive(rar_capture(sb, 3), 2)  # DL, inside window, outside the Type1 CSS.
        assert wrong_type1_slot["reason"] == "no_ra_rnti_dci", wrong_type1_slot
        wrong_rnti = receive(rar_capture(sb, 2, WRONG_RNTI), 2)
        assert wrong_rnti["reason"] == "no_ra_rnti_dci", wrong_rnti

        original = config.read_bytes()
        alternate = json.loads(original)
        tda = {"k0": 1, "mappingType": "typeA", "startSymbolAndLength": 53}  # SLIV(2,12)
        alternate["pdsch-ConfigCommon"] = ["setup", {"pdsch-TimeDomainAllocationList": [tda]}]
        config.write_text(json.dumps(alternate), encoding="utf-8")
        cross_slot = receive(rar_capture(sb, 2, pdsch_slot=3), 0)
        assert cross_slot["rar_slot"] == 3 and cross_slot["rar"] == rar, cross_slot
        tda["k0"] = 4
        config.write_text(json.dumps(alternate), encoding="utf-8")
        late_pdsch = receive(rar_capture(sb, 6, pdsch_slot=10), 2)
        assert late_pdsch["crc_passing_dci"] == 1 and not late_pdsch["crc_passing_transport_blocks"], late_pdsch
        config.write_bytes(original)

        attempt = json.loads(result)
        attempt["preamble_index"] = 8
        msg1.write_text(json.dumps(attempt), encoding="utf-8")
        wrong_rapid = receive(positive, 2)
        assert wrong_rapid["reason"] == "rapid_mismatch" and wrong_rapid["received_rapids"] == [11, 7], wrong_rapid
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
