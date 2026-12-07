"""Offline IQ regression from SSB through four-step contention resolution."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from test_replay_rar import RAR_FRAME, rar_capture
from test_replay_sib1 import CORESET_FIRST_SC, FS, SLOT_SAMPLES
from test_replay_sib1 import dl_rs_seed, gold, pdcch_symbols, pdsch_symbols, put_symbol, save_capture, waveform

if any(importlib.util.find_spec(dep) is None for dep in ("pycrate_asn1dir", "numpy", "py3gpp")):
    print("Msg3/Msg4 replay requires NumPy, pycrate and py3gpp")
    sys.exit(77)

import numpy as np
from pycrate_asn1dir.RRCNR import NR_RRC_Definitions

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from msg3_iq import build_grant, dmrs_reference, frequency_allocation
from nr_small_tb import encode_tb
from replay_msg4 import build_plan, contention_identity, interpret_scan

# OAI polar_encoder_fast with A=37, AL=4, DCI payload 0x13d80b0000,
# TC-RNTI 0x4601/0x4602 and a TC-RNTI 0_0 lookalike with identifier 0.
TC_DCI = ("54a17386fe0b15e08376cd385bae15e08376986d0efbd92c4fba01f4976226d3b045ab5e3dc8d6230efbd623"
          "1aef5baec237e510689d")
WRONG_TC = ("01f426d3ab5e40b5d623986d0efb40b5d623cd385bae8c791aef54a1c2377386e510fe0b689d83765bae837"
            "64fba0efb9762b0453dc8")
TC_UPLINK_DCI = ("6746b56b674679a7ef31fedf6849d30d459b012097b6b56b23fd3213a485e03e76a83213a485ba643d1c10"
                 "ce76a8c2e3f1d023fdf1d0")
TC_DCI_RV2 = ("b747303f2e216595f3032edeb8485659c0cf4847ded1a9593fcfe2127484656af3fc7b74ede2a656ed1d959"
              "a6a9a8b8421d1a6a9b8b7")
GRANT = ((3 * 106 + 2) << 12) | (1 << 8) | (3 << 4) | (4 << 1)
C_RNTI = 0x4601
MSG4_SLOT = 10


def codeword(payload, size, rv=0):
    tb = payload.ljust(size, b"\0")
    return np.packbits(encode_tb(tb, 379 / 1024, 1296, rv).astype(np.uint8)).tobytes().hex()


def add_msg4(iq, slot_from_rar_frame, payload, dci=TC_DCI, rv=0):
    offset = RAR_FRAME + slot_from_rar_frame * SLOT_SAMPLES
    slot = slot_from_rar_frame % 20
    if 4 * (offset + SLOT_SAMPLES) > len(iq):
        iq.extend(bytes(4 * (offset + SLOT_SAMPLES) - len(iq)))
    first_sc = CORESET_FIRST_SC + 12
    for grid, cp in zip(pdcch_symbols(first_sc, slot, dci), (44, 36)):
        offset = put_symbol(iq, grid, offset, cp, FS * 2)
    if payload is not None:
        encoded = codeword(payload, 60, rv)
        for grid in pdsch_symbols(0, True, first_sc, slot=slot, codeword=encoded, rnti=C_RNTI, dmrs_rb=7):
            offset = put_symbol(iq, grid, offset, 36, FS * 2)


def run(directory, replay, phy, decoder):
    def command(argv, code=0):
        result = subprocess.run(list(map(str, argv)), text=True, capture_output=True, timeout=60)
        assert result.returncode == code, (argv, result.returncode, result.stdout, result.stderr)
        return result.stdout

    def tool(script, *args, code=0):
        return command([sys.executable, TOOLS / script, *args], code)

    def json_tool(name, script, *args, code=0):
        output = tool(script, *args, code=code)
        (directory / f"{name}.json").write_text(output, encoding="utf-8")
        return json.loads(output)

    rrc = NR_RRC_Definitions.UL_CCCH_Message
    rrc.set_val({"message": ("c1", ("rrcSetupRequest", {"rrcSetupRequest": {
        "ue-Identity": ("randomValue", (0x123456789, 39)),
        "establishmentCause": "mo-Signalling", "spare": (0, 1)}}))})
    ccch = rrc.to_uper()
    assert len(ccch) == 6, ccch.hex()

    rar_mac = bytes([0x47]) + ((9 << 43) | (GRANT << 16) | C_RNTI).to_bytes(7, "big") + bytes(22)
    base = rar_capture(waveform(n78=True), 4, pdsch=codeword(rar_mac, 30))
    downlink = save_capture(directory, base, n78=True)
    replay_log = directory / "sib1.log"
    replay_log.write_text(command([replay, downlink, "--sib1", "--read-samples", 4096]), encoding="utf-8")
    sib = json_tool("sib1", "decode_sib1_rach.py", "--log", replay_log, "--ro")
    sib_path = directory / "sib1.json"
    msg1_path = directory / "msg1.c16"
    json_tool("msg1", "msg1_iq.py", "generate", sib_path, msg1_path, "--point-a-bin=-128",
              "--preamble", 7, "--delay-samples", 36)
    msg1 = json_tool("msg1_rx", "msg1_iq.py", "detect", sib_path, msg1_path, "--point-a-bin=-128")
    assert (msg1["preamble_index"], msg1["delay_samples"]) == (7, 36), msg1
    rar = json_tool("rar", "replay_rar.py", sib_path, directory / "msg1.json", downlink, "--phy", phy)
    assert (rar["rar_sfn"], rar["rar_slot"], rar["rar"]["ul_grant"], rar["rar"]["timing_advance"]) == (
        2, 4, GRANT, 9), rar

    rar_path = directory / "rar.json"
    msg3_path = directory / "msg3.c16"
    common = (sib_path, rar_path, msg3_path, "--point-a-bin=-128")
    tx = json_tool("msg3", "msg3_iq.py", "generate", *common, "--ccch-hex", ccch.hex())
    rx = json_tool("msg3_rx", "msg3_iq.py", "receive", *common, "--decoder", decoder)
    grant = rx["grant"]
    assert (grant["sfn"], grant["slot"], grant["start_symbol"], grant["symbols"], grant["dmrs_symbols"],
            grant["rb_start"], grant["rb_count"], grant["first_bin"], grant["tbs_bits"], grant["coded_bits"]) == (
        2, 8, 0, 12, [2, 6, 9], 2, 4, -104, 208, 864), grant
    assert (grant["advance_samples"], grant["nominal_start_sample"], grant["tx_start_sample"],
            grant["tx_end_sample"]) == (236, 453344, 453108, 459692), grant
    assert tx["ccch_hex"] == rx["ccch_hex"] == ccch.hex() and tx["tb_hex"] == rx["tb_hex"], rx
    iq = np.fromfile(msg3_path, dtype="<i2").reshape(-1, 2)
    assert len(iq) == 459692 and not np.any(iq[:453108]) and np.any(iq[453108])
    independently_seeded = 1 - 2 * np.array(gold(dl_rs_seed(8, 2), 72)[24:])
    np.testing.assert_allclose(dmrs_reference(build_grant(sib, rar, -128), 2),
                               independently_seeded[::2] + 1j * independently_seeded[1::2])

    # The first 36 samples of relative round-trip delay agree with the fixture's TA command.
    shifted = directory / "msg3_shifted.c16"
    iq_complex = (iq[453108:, 0] + 1j * iq[453108:, 1]) * np.exp(
        2j * np.pi * 1800 * np.arange(len(iq) - 453108) / (2 * FS))
    from msg1_iq import write_burst
    write_burst(shifted, iq_complex, 453108 + 36)
    shifted_rx = json_tool("msg3_shifted_rx", "msg3_iq.py", "receive", sib_path, rar_path, shifted,
                           "--point-a-bin=-128", "--iq-delay-samples=36", "--cfo-hz=1800", "--decoder", decoder)
    assert shifted_rx["tb_hex"] == rx["tb_hex"], shifted_rx
    aligned = msg3_path.read_bytes()
    msg3_path.write_bytes(aligned[:-4])
    assert json_tool("msg3_short", "msg3_iq.py", "receive", *common, "--decoder", decoder,
                     code=3)["status"] == "need_iq"
    msg3_path.write_bytes(aligned + bytes(4 * SLOT_SAMPLES))
    timing_error = json_tool("msg3_bad_timing", "msg3_iq.py", "receive", *common, "--decoder", decoder,
                             "--iq-delay-samples=512", code=2)
    assert timing_error["status"] in ("no_dmrs", "crc_fail"), timing_error
    bad_frequency = (sib_path, rar_path, msg3_path, "--point-a-bin=16")
    assert json_tool("msg3_bad_frequency", "msg3_iq.py", "receive", *bad_frequency, "--decoder", decoder,
                     code=2)["status"] in ("no_dmrs", "crc_fail")
    msg3_path.write_bytes(aligned)

    for name, field, value, statuses in (
            ("wrong_ta", "timing_advance", 137, ("no_dmrs", "crc_fail")),
            ("wrong_rnti", "temporary_c_rnti", C_RNTI + 1, ("crc_fail",))):
        modified = deepcopy(rar)
        modified["rar"][field] = value
        path = directory / f"rar_{name}.json"
        path.write_text(json.dumps(modified), encoding="utf-8")
        result = json_tool(f"msg3_{name}", "msg3_iq.py", "receive", sib_path, path, msg3_path,
                           "--point-a-bin=-128", "--decoder", decoder, code=2)
        assert result["status"] in statuses, result

    pusch = deepcopy(sib)
    pusch["pusch-ConfigCommon"] = ["setup", {"pusch-TimeDomainAllocationList": [
        {"k2": 1, "mappingType": "typeA", "startSymbolAndLength": 27},
        {"k2": 1, "mappingType": "typeA", "startSymbolAndLength": 55}]}]
    assert build_grant(pusch, rar, -128) == build_grant(sib, rar, -128)
    pusch["pusch-ConfigCommon"][1]["pusch-TimeDomainAllocationList"][1]["k2"] = 6
    try:
        build_grant(pusch, rar, -128)
    except ValueError as exc:
        assert "configured UL symbols" in str(exc)
    else:
        raise AssertionError("accepted a Msg3 in a DL slot")
    assert frequency_allocation((1 << 13) | 320, 106) == (2, 4)

    # gNB builds the identity from the MAC SDU recovered from UL IQ.
    observed = bytes.fromhex(rx["ccch_hex"])
    identity_mac = bytes([62]) + observed + bytes([63])
    plan, report = build_plan(sib, rar, tx, -128)
    assert report["window_start_sample"] == 459692 and report["window_end_sample"] == 1442732, report
    (directory / "msg4.plan.txt").write_text(plan, encoding="ascii")
    full = base + bytes(4 * report["window_end_sample"] - len(base))

    def msg4_case(label, iq, code, expected_status, **expected):
        save_capture(directory, iq, n78=True)
        result = json_tool(label, "replay_msg4.py", sib_path, rar_path, directory / "msg3.json",
                           downlink, "--point-a-bin=-128", "--phy", phy, code=code)
        assert result["status"] == expected_status and all(result[k] == v for k, v in expected.items()), result
        if code:
            assert "c_rnti" not in result, result
        return result

    positive = bytearray(full)
    add_msg4(positive, MSG4_SLOT, identity_mac)
    msg4_case("msg4", positive, 0, "resolved", c_rnti=C_RNTI, msg4_sfn=2,
              msg4_slot=10, received_identity_hex=ccch.hex())
    alternate = bytearray(full)
    add_msg4(alternate, MSG4_SLOT, identity_mac, TC_DCI_RV2, 2)
    msg4_case("msg4_rv2", alternate, 0, "resolved", c_rnti=C_RNTI)
    bad_identity = bytearray(full)
    add_msg4(bad_identity, MSG4_SLOT, bytes([62]) + bytes([(observed[0] ^ 1)]) + observed[1:] + bytes([63]))
    add_msg4(bad_identity, MSG4_SLOT + 2, identity_mac)
    msg4_case("msg4_wrong_identity", bad_identity, 2, "identity_mismatch")
    missing_identity = bytearray(full)
    add_msg4(missing_identity, MSG4_SLOT, bytes([63]))
    msg4_case("msg4_missing_identity", missing_identity, 2, "identity_missing")
    for label, dci in (("wrong_rnti", WRONG_TC), ("ul_dci", TC_UPLINK_DCI)):
        no_dci = bytearray(full)
        add_msg4(no_dci, MSG4_SLOT, identity_mac, dci)
        msg4_case(f"msg4_{label}", no_dci, 2, "timeout", reason="no_tc_rnti_dci")
    no_pdsch = bytearray(full)
    add_msg4(no_pdsch, MSG4_SLOT, None)
    msg4_case("msg4_no_pdsch", no_pdsch, 2, "timeout", reason="no_crc_passing_msg4")
    early = bytearray(full)
    add_msg4(early, 6, identity_mac)
    msg4_case("msg4_early", early, 2, "timeout", reason="no_tc_rnti_dci")
    late = bytearray(full)
    add_msg4(late, 140, identity_mac)  # First Type1 DL slot after expiry.
    msg4_case("msg4_late", late, 2, "timeout", reason="no_tc_rnti_dci")
    msg4_case("msg4_short", full[:4 * (RAR_FRAME + 12 * SLOT_SAMPLES)], 3, "need_iq")
    assert contention_identity(bytes([62]) + observed + bytes([0, 1, 23, 63])) == observed
    malformed = interpret_scan("msg4_tb: frame=2 slot=10 end_sample=476384 hex=3e0102\n", report)
    assert malformed["status"] == "invalid_mac", malformed
    save_capture(directory, positive, n78=True)


if __name__ == "__main__":
    if len(sys.argv) == 5:
        root = Path(sys.argv[4])
        root.mkdir(parents=True, exist_ok=False)
        run(root, *sys.argv[1:4])
    else:
        with tempfile.TemporaryDirectory(prefix="msg3-msg4-") as tmp:
            run(Path(tmp), *sys.argv[1:])
