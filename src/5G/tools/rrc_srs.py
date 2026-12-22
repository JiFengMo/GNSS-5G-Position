#!/usr/bin/env python3
"""Extract SRB1 from Msg4 and apply one RRC-configured periodic SRS resource offline."""

import argparse
from dataclasses import asdict, replace
import json
from math import gcd
from pathlib import Path
import sys

from pycrate_asn1dir.RRCNR import NR_RRC_Definitions as RRC
from pycrate_asn1rt.err import ASN1Err
from pycrate_core.charpy import CharpyErr

from prach_occasion import SYMBOLS_PER_SLOT, TDD_SLOTS, initial_bwp
from srs_positioning import ALLOWED_PERIODS, load_json
from srs_toa_sim import PROFILE, validate_profile


def decode_uper(schema, payload):
    if not 0 < len(payload) <= 16384:
        raise ValueError("invalid RRC SDU length")
    schema.from_uper(payload)
    if schema.to_uper() != payload:
        raise ValueError(f"trailing data or unsupported encoding in {schema._name}")
    return schema.get_val()


def rrc_message(schema, payload, expected):
    container, (kind, message) = decode_uper(schema, payload)["message"]
    if container != "c1" or kind != expected:
        raise ValueError(f"expected {expected} on {schema._name}")
    choice, ies = message["criticalExtensions"]
    if choice != expected:
        raise ValueError(f"unsupported critical extensions in {expected}")
    return message["rrc-TransactionIdentifier"], ies


def cell_group(field):
    if isinstance(field, bytes):
        return decode_uper(RRC.CellGroupConfig, field)
    kind, value = field
    if kind != "CellGroupConfig":
        raise ValueError("invalid masterCellGroup contents")
    return value


def decode_setup(msg4):
    if msg4["status"] != "resolved" or not msg4.get("dl_ccch_hex"):
        raise ValueError("RRCSetup requires resolved Msg4 with a DL-CCCH SDU")
    transaction, ies = rrc_message(RRC.DL_CCCH_Message, bytes.fromhex(msg4["dl_ccch_hex"]), "rrcSetup")
    mcg = cell_group(ies["masterCellGroup"])
    radio_bearers = [row for row in ies["radioBearerConfig"].get("srb-ToAddModList", []) if row["srb-Identity"] == 1]
    rlc_bearers = [row for row in mcg.get("rlc-BearerToAddModList", [])
                   if row.get("servedRadioBearer") == ("srb-Identity", 1)]
    if mcg["cellGroupId"] != 0 or len(radio_bearers) != 1 or len(rlc_bearers) != 1:
        raise ValueError("RRCSetup requires one SRB1 and its RLC bearer in the MCG")
    bearer = rlc_bearers[0]
    if bearer.get("rlc-Config", (None,))[0] != "am" or not 1 <= bearer["logicalChannelIdentity"] <= 32:
        raise ValueError("RRCSetup requires an explicit SRB1 RLC AM configuration")
    return {"transaction_id": transaction, "c_rnti": msg4["c_rnti"], "master_cell_group": mcg,
            "srb1": {"radio_bearer": radio_bearers[0], "rlc_bearer": bearer}}


def make_setup_complete(setup, plmn, nas):
    if not 1 <= plmn <= 12 or not 0 < len(nas) <= 8192:
        raise ValueError("invalid selected PLMN index or dedicated NAS SDU length")
    message = RRC.UL_DCCH_Message
    message.set_val({"message": ("c1", ("rrcSetupComplete", {
        "rrc-TransactionIdentifier": setup["transaction_id"],
        "criticalExtensions": ("rrcSetupComplete", {"selectedPLMN-Identity": plmn, "dedicatedNAS-Message": nas}),
    }))})
    return message.to_uper()


def verify_setup_complete(setup, data):
    transaction, ies = rrc_message(RRC.UL_DCCH_Message, data, "rrcSetupComplete")
    if transaction != setup["transaction_id"] or not ies["dedicatedNAS-Message"]:
        raise ValueError("RRCSetupComplete transaction mismatch or empty dedicated NAS SDU")
    return {"transaction_id": transaction, "selected_plmn_index": ies["selectedPLMN-Identity"],
            "dedicated_nas_hex": ies["dedicatedNAS-Message"].hex()}


def srs_slot_pattern(sib, period, offset, symbol):
    tdd = sib["tdd-UL-DL-ConfigurationCommon"]
    pattern = tdd["pattern1"]
    tdd_slots = TDD_SLOTS.get(pattern["dl-UL-TransmissionPeriodicity"])
    if (not tdd_slots or tdd["referenceSubcarrierSpacing"] != "kHz30" or "pattern2" in tdd
            or "dl-UL-TransmissionPeriodicity-v1530" in pattern):
        raise ValueError("RRC SRS requires a single 30 kHz TDD pattern")
    ul_start = SYMBOLS_PER_SLOT * (tdd_slots - pattern["nrofUplinkSlots"]) - pattern["nrofUplinkSymbols"]
    for index in range(tdd_slots // gcd(period, tdd_slots)):
        slot = (offset + index * period) % tdd_slots
        if SYMBOLS_PER_SLOT * slot + symbol < ul_start:
            raise ValueError("RRC SRS occasions include non-uplink symbols")


def initial_dedicated_ul(mcg):
    spcell = mcg.get("spCellConfig", {})
    config = spcell.get("spCellConfigDedicated", {}).get("uplinkConfig", {})
    if "reconfigurationWithSync" in spcell or config.get("firstActiveUplinkBWP-Id", 0) != 0:
        raise ValueError("RRC SRS requires the existing initial UL BWP")
    return config.get("initialUplinkBWP", {})


def decode_srs(setup, data, sib, point_a_bin):
    transaction, ies = rrc_message(RRC.DL_DCCH_Message, data, "rrcReconfiguration")
    ext = ies.get("nonCriticalExtension", {})
    if "masterCellGroup" not in ext:
        raise ValueError("RRCReconfiguration has no masterCellGroup")
    mcg = cell_group(ext["masterCellGroup"])
    if mcg["cellGroupId"] != 0 or "fullConfig" in ext or "secondaryCellGroup" in ies:
        raise ValueError("SRS requires an incremental MCG reconfiguration")
    initial_dedicated_ul(setup["master_cell_group"])
    choice, srs = initial_dedicated_ul(mcg).get("srs-Config", (None, None))
    if choice != "setup":
        raise ValueError("initial UL BWP has no dedicated SRS-Config setup")
    sets, resources = srs.get("srs-ResourceSetToAddModList", []), srs.get("srs-ResourceToAddModList", [])
    if len(sets) != 1 or len(resources) != 1 or set(srs) - {
            "srs-ResourceSetToAddModList", "srs-ResourceToAddModList"}:
        raise ValueError("expected one SRS resource set and one resource without release lists")
    requested, resource = sets[0], resources[0]
    if requested.get("srs-ResourceIdList") != [resource["srs-ResourceId"]] or requested["resourceType"][0] != "periodic":
        raise ValueError("SRS resource set must reference the configured periodic resource")
    kind, periodic = resource["resourceType"]
    if kind != "periodic":
        raise ValueError("SRS resource must be periodic")
    period_choice, offset = periodic["periodicityAndOffset-p"]
    period = int(period_choice.removeprefix("sl"))
    if period_choice == "sl1":
        offset = 0
    if period not in ALLOWED_PERIODS or not 0 <= offset < period:
        raise ValueError("unsupported SRS periodicity or slot offset")
    comb, taps = resource["transmissionComb"]
    mapping, hopping = resource["resourceMapping"], resource["freqHopping"]
    if (resource["nrofSRS-Ports"] != "port1" or comb != "n2" or mapping["nrofSymbols"] != "n1"
            or mapping["repetitionFactor"] != "n1" or resource["groupOrSequenceHopping"] != "neither"
            or hopping != {"c-SRS": PROFILE.c_srs, "b-SRS": 0, "b-hop": 0}
            or any("-r1" in field or "-v1" in field or field.startswith("_ext") for field in resource)):
        raise ValueError("unsupported SRS waveform configuration")
    if sib.get("frequencyShift7p5khz") is not None or sib.get("useInterlacePUCCH-PUSCH-r16") is not None:
        raise ValueError("unsupported initial UL BWP frequency configuration for SRS")
    start_crb, bwp_size = initial_bwp(sib["initialUplinkBWP"], sib["frequencyInfoUL"])
    shift = resource["freqDomainShift"]
    if shift + PROFILE.rb_count > bwp_size:
        raise ValueError("SRS allocation exceeds the initial UL BWP")
    # TS 38.211 §6.4.1.4.2–3. With B_SRS=0, N_0=1, so n_0 is always zero.
    profile = replace(PROFILE, symbol=SYMBOLS_PER_SLOT - 1 - mapping["startPosition"],
                      first_bin=point_a_bin + 12 * (start_crb + shift),
                      comb_offset=taps["combOffset-n2"], cyclic_shift=taps["cyclicShift-n2"],
                      sequence_id=resource["sequenceId"])
    validate_profile(profile)
    srs_slot_pattern(sib, period, offset, profile.symbol)
    return {"transaction_id": transaction, "resource_set_id": requested["srs-ResourceSetId"],
            "resource_id": resource["srs-ResourceId"], "bwp_id": 0, "bwp_start_crb": start_crb,
            "bwp_size_rb": bwp_size, "freq_domain_position": resource["freqDomainPosition"],
            "freq_domain_shift_rb": shift, "point_a_bin": point_a_bin,
            "period_slots": period, "offset_slots": offset, "profile": asdict(profile)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    tx = commands.add_parser("setup-complete", help="write the UL-DCCH RRC SDU for SRB1")
    tx.add_argument("msg4", type=Path)
    tx.add_argument("nas", type=Path)
    tx.add_argument("--plmn", type=int, required=True)
    tx.add_argument("--out", type=Path, required=True)
    rx = commands.add_parser("decode-srs", help="verify SetupComplete and decode a DL-DCCH RRC SDU")
    for name in ("msg4", "setup_complete", "reconfiguration", "sib1"):
        rx.add_argument(name, type=Path)
    rx.add_argument("--point-a-bin", type=int, required=True, help="UL Point A at 30.72 MS/s in signed FFT bins")
    args = parser.parse_args()
    try:
        setup = decode_setup(load_json(args.msg4))
        if args.command == "setup-complete":
            data = make_setup_complete(setup, args.plmn, args.nas.read_bytes())
            with args.out.open("xb") as out:
                out.write(data)
        else:
            complete = verify_setup_complete(setup, args.setup_complete.read_bytes())
            config = decode_srs(setup, args.reconfiguration.read_bytes(), load_json(args.sib1), args.point_a_bin)
            print(json.dumps({"rrc_setup": setup, "rrc_setup_complete": complete, "srs": config},
                             indent=2, allow_nan=False))
    except (ASN1Err, CharpyErr, AssertionError, KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        print(f"RRC SRS: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
