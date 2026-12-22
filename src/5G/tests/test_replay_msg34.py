"""Offline IQ regression through Msg4, PUCCH HARQ-ACK and RRC-configured SRS."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from test_replay_rar import RAR_FRAME, rar_capture
from test_replay_sib1 import CORESET_FIRST_SC, FS, SLOT_SAMPLES, TB_N78
from test_replay_sib1 import dl_rs_seed, gold, pdcch_symbols, pdsch_symbols, put_symbol, save_capture, waveform

if any(importlib.util.find_spec(dep) is None for dep in ("pycrate_asn1dir", "numpy", "py3gpp")):
    print("Msg3/Msg4 replay requires NumPy, pycrate and py3gpp")
    sys.exit(77)

import numpy as np
from pycrate_asn1dir.RRCNR import NR_RRC_Definitions

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from msg3_iq import build_grant, dmrs_reference, frequency_allocation
from msg1_iq import write_burst
from nr_small_tb import encode_tb
from pucch_ack import plan_pucch
from replay_msg4 import build_plan, contention_identity, interpret_scan

# A=37, AL=4, TC-RNTI 0x4601, payload 0x13d80b1497 (HARQ process 5, PRI=2, K1=8).
# Independent TS 38.212 encoder cross-checked against the retained OAI vectors.
TC_DCI = ("f59ca9c0d7be665af0cc4d71dbe7eed2784490ac063a8be21d74a0c9365ffc956a0382eb147da5998eb22d114"
          "821536f630a3f564128")
# OAI polar_encoder_fast reference vectors for wrong-RNTI, DCI 0_0, and RV2 cases.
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


def encode_rrc(channel, kind, transaction, ies):
    channel.set_val({"message": ("c1", (kind, {
        "rrc-TransactionIdentifier": transaction,
        "criticalExtensions": (kind, ies),
    }))})
    return channel.to_uper()


def rrc_setup():
    # A standalone MCG with an explicit RLC AM entity and UL logical channel for SRB1.
    am = {"ul-AM-RLC": {"sn-FieldLength": "size12", "t-PollRetransmit": "ms45",
                        "pollPDU": "infinity", "pollByte": "infinity", "maxRetxThreshold": "t8"},
          "dl-AM-RLC": {"sn-FieldLength": "size12", "t-Reassembly": "ms35", "t-StatusProhibit": "ms0"}}
    mcg = {"cellGroupId": 0, "mac-CellGroupConfig": {"skipUplinkTxDynamic": False, "tag-Config": {
        "tag-ToAddModList": [{"tag-Id": 0, "timeAlignmentTimer": "infinity"}],
    }}, "rlc-BearerToAddModList": [{
        "logicalChannelIdentity": 1, "servedRadioBearer": ("srb-Identity", 1), "rlc-Config": ("am", am),
        "mac-LogicalChannelConfig": {"ul-SpecificParameters": {
            "priority": 1, "prioritisedBitRate": "infinity", "bucketSizeDuration": "ms5",
            "logicalChannelGroup": 0, "logicalChannelSR-Mask": False, "logicalChannelSR-DelayTimerApplied": False}},
    }]}
    return encode_rrc(NR_RRC_Definitions.DL_CCCH_Message, "rrcSetup", 1, {
        "radioBearerConfig": {"srb-ToAddModList": [{"srb-Identity": 1}]},
        "masterCellGroup": ("CellGroupConfig", mcg),
    })


def rrc_reconfiguration(offset=7, shift=26):
    srs = {"srs-ResourceSetToAddModList": [{
        "srs-ResourceSetId": 3, "srs-ResourceIdList": [5], "resourceType": ("periodic", {}),
        "usage": "codebook", "alpha": "alpha1", "p0": -80,
    }], "srs-ResourceToAddModList": [{
        "srs-ResourceId": 5, "nrofSRS-Ports": "port1",
        "transmissionComb": ("n2", {"combOffset-n2": 1, "cyclicShift-n2": 3}),
        "resourceMapping": {"startPosition": 1, "nrofSymbols": "n1", "repetitionFactor": "n1"},
        "freqDomainPosition": 0, "freqDomainShift": shift, "freqHopping": {"c-SRS": 14, "b-SRS": 0, "b-hop": 0},
        "groupOrSequenceHopping": "neither", "resourceType": ("periodic", {"periodicityAndOffset-p": ("sl10", offset)}),
        "sequenceId": 137,
    }]}
    mcg = {"cellGroupId": 0, "spCellConfig": {"spCellConfigDedicated": {
        "tag-Id": 0, "uplinkConfig": {"initialUplinkBWP": {"srs-Config": ("setup", srs)}},
    }}}
    return encode_rrc(NR_RRC_Definitions.DL_DCCH_Message, "rrcReconfiguration", 2, {
        "nonCriticalExtension": {"masterCellGroup": ("CellGroupConfig", mcg)},
    })


def check_rrc_srs(directory, json_tool, tool):
    msg4 = directory / "msg4.json"
    nas = directory / "fixture_nas.bin"
    nas.write_bytes(bytes.fromhex("7e004179000d0100f110000000000000000012"))
    complete = directory / "rrc_setup_complete.uper"
    tool("rrc_srs.py", "setup-complete", msg4, nas, "--plmn", 1, "--out", complete)
    reconfig = directory / "rrc_reconfiguration.uper"
    reconfig.write_bytes(rrc_reconfiguration())
    sib = directory / "sib1.json"
    args = (msg4, complete, reconfig, sib, "--point-a-bin=-636")
    decoded = json_tool("rrc", "rrc_srs.py", "decode-srs", *args)
    setup = decoded["rrc_setup"]
    assert (setup["transaction_id"], setup["c_rnti"], setup["master_cell_group"]["cellGroupId"]) == (1, C_RNTI, 0)
    assert setup["srb1"]["radio_bearer"]["srb-Identity"] == 1
    bearer = setup["srb1"]["rlc_bearer"]
    assert (bearer["logicalChannelIdentity"], bearer["rlc-Config"][0]) == (1, "am")
    assert decoded["rrc_setup_complete"] == {"transaction_id": 1, "selected_plmn_index": 1,
                                              "dedicated_nas_hex": nas.read_bytes().hex()}
    srs = decoded["srs"]
    profile = srs["profile"]
    assert (srs["transaction_id"], srs["resource_set_id"], srs["resource_id"], srs["period_slots"], srs["offset_slots"],
            profile["symbol"], profile["first_bin"], profile["comb_offset"], profile["cyclic_shift"],
            profile["sequence_id"], profile["rb_count"]) == (2, 3, 5, 10, 7, 12, -324, 1, 3, 137, 52), srs
    recording, outcome = directory / "rrc_srs_iq", directory / "rrc_srs_rx.json"
    rrc_options = ("--rrc-config", directory / "rrc.json")
    tool("srs_positioning.py", "generate", recording, *rrc_options, "--epochs", 3, "--mode", "ideal")
    tool("srs_positioning.py", "replay", recording, *rrc_options, "--out", outcome)
    report = json.loads(outcome.read_text(encoding="utf-8"))
    assert report["rrc_srs"] == srs
    assert [epoch["slot"] for epoch in report["epochs"]] == [7, 17, 27]
    assert report["epochs"][0]["fft_start_sample"] == 120760
    for epoch in report["epochs"]:
        result = epoch["methods"]["earliest"]
        assert result["status"] == "positioned", result
        np.testing.assert_allclose(result["position"]["xy_m"], [47, 31], atol=0.01)
    useful = np.fromfile(recording / "trp0.c16", dtype="<i2", offset=4 * 120760, count=2048).reshape(-1, 2)
    spectrum = np.fft.fft(useful[:, 0] + 1j * useful[:, 1])
    power = abs(spectrum) ** 2
    bins = np.arange(-323, 300, 2)
    occupied = bins % 1024
    assert power[occupied].sum() / power.sum() > 0.9999
    # Independent oracle for sequence ID 137, comb offset 1 and cyclic shift 3.
    tone = np.arange(312)
    zc = tone % 311
    tau = 8 + np.hypot(47, 31) * 30_720_000 / 299_792_458
    expected = np.exp(1j * np.pi * (3 * tone / 4 - 181 * zc * (zc + 1) / 311 - 2 * bins * tau / 1024))
    np.testing.assert_allclose(spectrum[occupied] / np.mean(abs(spectrum[occupied])), expected, atol=5e-4)

    wrong = directory / "rrc_wrong_transaction.uper"
    wrong.write_bytes(encode_rrc(NR_RRC_Definitions.UL_DCCH_Message, "rrcSetupComplete", 0, {
        "selectedPLMN-Identity": 1, "dedicatedNAS-Message": nas.read_bytes()}))
    tool("rrc_srs.py", "decode-srs", msg4, wrong, reconfig, sib, "--point-a-bin=-636", code=1)
    for name, data in (("not_uplink", rrc_reconfiguration(offset=0)),
                       ("outside_bwp", rrc_reconfiguration(shift=80)),
                       ("truncated", reconfig.read_bytes()[:-1])):
        bad = directory / f"rrc_srs_{name}.uper"
        bad.write_bytes(data)
        tool("rrc_srs.py", "decode-srs", msg4, complete, bad, sib, "--point-a-bin=-636", code=1)
    decoded["srs"]["offset_slots"] = 8
    mismatch = directory / "rrc_wrong_schedule.json"
    mismatch.write_text(json.dumps(decoded), encoding="utf-8")
    tool("srs_positioning.py", "replay", recording, "--rrc-config", mismatch,
         "--out", directory / "rrc_wrong_schedule_rx.json", code=1)


def check_pucch(directory, json_tool, tool, sib, rar, msg4):
    path = directory / "pucch_ack.c16"
    reports = (directory / "sib1.json", directory / "rar.json", directory / "msg4.json")
    rate = 61_440_000
    point_a = -636
    options = (f"--point-a-bin={point_a}", f"--sample-rate-hz={rate}")
    tx = json_tool("pucch_tx", "pucch_ack.py", "generate", *reports, path, *options)
    rx = json_tool("pucch_rx", "pucch_ack.py", "receive", *reports, path, *options)
    assert (tx["status"], rx["status"], rx["harq_bit"]) == ("generated", "ack", 1), rx
    resource = rx["resource"]
    assert tx["resource"] == resource
    assert (resource["sfn"], resource["slot"], resource["start_symbol"], resource["k1"],
            resource["harq_process_number"], resource["resource_index"], resource["bwp_size_rb"],
            resource["hop_prbs"], resource["first_bins"], resource["initial_cyclic_shift"]) == (
        2, 18, 12, 8, 5, 4, 106, [1, 104], [-624, 612], 4), resource
    start, end = 2_145_968, 2_150_352
    assert (resource["nominal_start_sample"], resource["advance_samples"], resource["tx_start_sample"],
            resource["tx_end_sample"], resource["processing_gap_samples"], resource["minimum_gap_samples"]) == (
        2_146_912, 944, start, end, 240432, 59216), resource
    assert path.stat().st_size == 4 * end
    assert min(rx["hop_ack_scores"]) > 0.9999 and max(rx["hop_nack_scores"]) < 1e-6, rx

    # Check the on-air bins and ACK phase against TS table row 24 and a separate Gold generator.
    nfft, cp = 2048, 144
    phi = np.array([-3, -1, 1, -3, 1, 3, 3, 3, -1, -3, 3, 3])
    first_bit = 8 * (14 * 18 + 12)
    bits = gold(84, first_bit + 16)[first_bit:]
    waves = np.fromfile(path, dtype="<i2", offset=start * 4).reshape(2, nfft + cp, 2)
    waves = waves[..., 0] + 1j * waves[..., 1]
    nack_symbols = []
    for hop, first_bin in enumerate((-624, 612)):
        np.testing.assert_array_equal(waves[hop, :cp], waves[hop, -cp:])
        bins = (first_bin + np.arange(12)) % nfft
        td = waves[hop, cp:]
        grid = np.fft.fft(td)
        assert np.argmax(np.abs(grid)) in bins
        assert np.sum(np.abs(grid[bins]) ** 2) / np.sum(np.abs(grid) ** 2) > 0.9999
        ncs = sum(bits[8 * hop + bit] << bit for bit in range(8))
        base = np.exp(1j * np.pi * (phi / 4 + (4 + ncs) * np.arange(12) / 6))
        ack_ref = base * (-1) ** np.arange(12)
        np.testing.assert_allclose(grid[bins] / np.mean(np.abs(grid[bins])), ack_ref, atol=2e-4)
        # Generate the NACK control directly in time using the independent reference.
        nack_td = np.exp(2j * np.pi * np.outer(np.arange(nfft), bins) / nfft) @ base
        nack_symbols.append(np.r_[nack_td[-cp:], nack_td])

    def receive_case(name, values, code=0, delay=0, cfo=0):
        iq_path = directory / f"{name}.c16"
        write_burst(iq_path, values * np.exp(2j * np.pi * cfo * np.arange(len(values)) / rate), start + delay)
        return json_tool(name, "pucch_ack.py", "receive", *reports, iq_path, *options,
                         f"--iq-delay-samples={delay}", f"--cfo-hz={cfo}", code=code)

    nacked = receive_case("pucch_nack", np.concatenate(nack_symbols))
    assert (nacked["status"], nacked["harq_bit"]) == ("nack", 0), nacked
    rng = np.random.default_rng(259)
    noise = rng.normal(size=end-start) + 1j * rng.normal(size=end-start)
    assert receive_case("pucch_noise", noise, 2)["status"] == "not_detected"
    waveform = waves.ravel()
    noisy = waveform + 500 * noise
    assert receive_case("pucch_shifted", noisy, delay=144, cfo=1800)["status"] == "ack"
    missing_hop = np.r_[waves[0], np.zeros(nfft + cp)]
    assert receive_case("pucch_one_hop", missing_hop, 2)["status"] == "not_detected"
    assert json_tool("pucch_wrong_frequency", "pucch_ack.py", "receive", *reports, path,
                     "--point-a-bin=-600", f"--sample-rate-hz={rate}", code=2)["status"] == "not_detected"
    assert receive_case("pucch_short", waveform[:-1], 3)["status"] == "need_iq"

    narrow = directory / "pucch_narrow.c16"
    tool("pucch_ack.py", "generate", *reports, narrow, "--point-a-bin=-128", "--sample-rate-hz=15360000", code=1)
    assert not narrow.exists()

    def rejects(sib1, msg, reason):
        try:
            plan_pucch(sib1, rar, msg, point_a, rate)
        except ValueError as exc:
            assert reason in str(exc), exc
        else:
            raise AssertionError(f"accepted invalid PUCCH plan ({reason})")

    modified = deepcopy(msg4)
    modified["harq_feedback"]["harq_feedback_timing_indicator"] = 0
    rejects(sib, modified, "configured UL symbols")
    tdd = deepcopy(sib)
    pattern = tdd["tdd-UL-DL-ConfigurationCommon"]["pattern1"]
    pattern.update({"dl-UL-TransmissionPeriodicity": "ms2", "nrofDownlinkSlots": 3, "nrofDownlinkSymbols": 0,
                    "nrofUplinkSlots": 1, "nrofUplinkSymbols": 0})
    rejects(tdd, modified, "minimum processing gap")
    rejects({**sib, "pucch-ConfigCommon": None}, msg4, "lacks PUCCH-ConfigCommon")
    rejects(sib, {**msg4, "status": "identity_mismatch"}, "requires resolved contention")
    rejects(sib, {**msg4, "harq_feedback": None}, "lacks DCI feedback fields")

    # Use the upper CCE half and r_PUCCH >= 8, with a slot- and SFN-wrapping K1.
    tdd["frame_timing"]["sfn"] = (sib["frame_timing"]["sfn"] - 3) % 1024
    tdd["pucch-ConfigCommon"][1].update({"pucch-ResourceCommon": 2, "hoppingId": 731})
    pattern.update({"dl-UL-TransmissionPeriodicity": "ms2p5", "nrofUplinkSlots": 2})
    wrap = deepcopy(msg4)
    wrap.update(msg4_sfn=1023, msg4_slot=16, msg4_end_sample=RAR_FRAME + 17 * SLOT_SAMPLES)
    wrap["harq_feedback"].update(pdcch_sfn=1023, pdcch_slot=16, first_cce=4, pucch_resource_indicator=5)
    wrapped = plan_pucch(tdd, rar, wrap, point_a, rate)
    assert (wrapped.sfn, wrapped.slot, wrapped.hopping_id, wrapped.resource_index,
            wrapped.hop_prbs, wrapped.initial_cyclic_shift) == (0, 4, 731, 11, (101, 4), 0)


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
    message = NR_RRC_Definitions.BCCH_DL_SCH_Message
    message.from_uper(bytes.fromhex(TB_N78))
    fields = message.get_val()
    bwp = fields["message"][1][1]["servingCellConfigCommon"]["uplinkConfigCommon"]["initialUplinkBWP"]
    pucch_config = {"pucch-ResourceCommon": 1, "pucch-GroupHopping": "neither"}
    bwp["pucch-ConfigCommon"] = ("setup", pucch_config)
    message.set_val(fields)
    initial_iq = waveform(n78=True, pdsch_codeword=codeword(message.to_uper(), 60, 2))
    base = rar_capture(initial_iq, 4, pdsch=codeword(rar_mac, 30))
    downlink = save_capture(directory, base, n78=True)
    replay_log = directory / "sib1.log"
    replay_log.write_text(command([replay, downlink, "--sib1", "--read-samples", 4096]), encoding="utf-8")
    sib = json_tool("sib1", "decode_sib1_rach.py", "--log", replay_log, "--ro")
    assert sib["pucch-ConfigCommon"] == ["setup", pucch_config]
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
    setup_sdu = rrc_setup()
    identity_mac = bytes([62]) + observed + bytes([0, len(setup_sdu)]) + setup_sdu + bytes([63])
    assert len(identity_mac) <= 60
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
    msg4 = msg4_case("msg4", positive, 0, "resolved", c_rnti=C_RNTI, msg4_sfn=2,
                     msg4_slot=10, received_identity_hex=ccch.hex(), dl_ccch_hex=setup_sdu.hex(), harq_feedback={
                         "pdcch_sfn": 2, "pdcch_slot": 10, "first_cce": 0, "n_cce_total": 8,
                         "harq_process_number": 5, "pucch_resource_indicator": 2, "harq_feedback_timing_indicator": 7})
    check_pucch(directory, json_tool, tool, sib, rar, msg4)
    check_rrc_srs(directory, json_tool, tool)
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
