"""Enumerate contention-based Msg1 occasions for the supported n78 profile."""

from dataclasses import dataclass


SLOTS_PER_FRAME = 20
SYMBOLS_PER_SLOT = 14
RB_WIDTH_HZ = 12 * 30_000
PRACH_RBS = 12  # TS 38.211 Table 6.3.3.2-1, L_RA=139, 30/30 kHz.
CONFIG_PERIOD_FRAMES = 2
FDM = {"one": 1, "two": 2, "four": 4, "eight": 8}
SSB_PER_RO = {
    "oneEighth": (1, 8), "oneFourth": (1, 4), "oneHalf": (1, 2),
    "one": (1, 1), "two": (2, 1), "four": (4, 1), "eight": (8, 1), "sixteen": (16, 1),
}
TDD_SLOTS = {"ms0p5": 1, "ms1": 2, "ms2": 4, "ms2p5": 5, "ms5": 10, "ms10": 20}


@dataclass(frozen=True)
class Occasion:
    slot: int
    start_symbol: int
    duration_symbols: int
    frequency_index: int


def initial_bwp(parameters, frequency_info):
    """Decode the 275-RB RIV and check the result against the UL carrier."""
    if parameters["subcarrierSpacing"] != "kHz30" or parameters.get("cyclicPrefix") is not None:
        raise ValueError("RO requires a normal-CP 30 kHz initial UL BWP")
    riv = parameters["locationAndBandwidth"]
    if not 0 <= riv < 275 * 276 // 2:
        raise ValueError("initial UL BWP RIV is outside the 275-RB range")
    quotient, remainder = divmod(riv, 275)
    if quotient + remainder < 275:
        start, length = remainder, quotient + 1
    else:
        start, length = 274 - remainder, 276 - quotient
    carrier = next((entry for entry in frequency_info["scs-SpecificCarrierList"]
                    if entry["subcarrierSpacing"] == "kHz30"), None)
    if carrier is None or start + length > carrier["carrierBandwidth"]:
        raise ValueError("initial UL BWP falls outside the 30 kHz UL carrier")
    return carrier["offsetToCarrier"] + start, length


def valid_occasions(tdd, fdm):
    if tdd["referenceSubcarrierSpacing"] != "kHz30" or "pattern2" in tdd:
        raise ValueError("RO requires a single TDD pattern with 30 kHz reference SCS")
    pattern = tdd["pattern1"]
    period_slots = TDD_SLOTS.get(pattern["dl-UL-TransmissionPeriodicity"])
    if not period_slots or "dl-UL-TransmissionPeriodicity-v1530" in pattern:
        raise ValueError("unsupported TDD period for a 30 kHz single-pattern profile")
    dl_slots, ul_slots = pattern["nrofDownlinkSlots"], pattern["nrofUplinkSlots"]
    dl_symbols, ul_symbols = pattern["nrofDownlinkSymbols"], pattern["nrofUplinkSymbols"]
    if (min(dl_slots, ul_slots, dl_symbols, ul_symbols) < 0
            or max(dl_symbols, ul_symbols) >= SYMBOLS_PER_SLOT):
        raise ValueError("invalid TDD slot or symbol count")
    end_dl = SYMBOLS_PER_SLOT * dl_slots + dl_symbols
    first_ul = SYMBOLS_PER_SLOT * (period_slots - ul_slots) - ul_symbols
    if end_dl > first_ul:
        raise ValueError("TDD DL and UL allocations overlap or exceed the period")

    # TS 38.211 Table 6.3.3.2-3, index 98: A2, X=2, Y=1, subframe 9.
    # One PRACH slot at 30 kHz means the second slot of that subframe.
    # The n78 Case C SSB candidates are outside slot 19, including for a 5 ms burst.
    slot = 19
    slot_start = (slot % period_slots) * SYMBOLS_PER_SLOT
    result = []
    for start in range(0, 12, 4):
        symbol = slot_start + start
        if symbol >= first_ul or symbol >= end_dl + (2 if end_dl else 0):
            result.extend(Occasion(slot, start, 4, frequency) for frequency in range(fdm))
    if not result:
        raise ValueError("no valid PRACH occasion in the broadcast TDD pattern")
    return result


def preamble_layout(rach, ssbs):
    choice, value = rach["ssb-perRACH-OccasionAndCB-PreamblesPerSSB"]
    ssbs_per_ro, ros_per_ssb = SSB_PER_RO[choice]
    # The ASN.1 alternatives below four use ENUMERATED values n4, n8, etc.
    cb = int(value.removeprefix("n")) if isinstance(value, str) else value
    total = rach.get("totalNumberOfRA-Preambles", 64)
    if not 1 <= total <= 64 or total % ssbs_per_ro or not 1 <= cb <= total // ssbs_per_ro:
        raise ValueError("invalid partition of contention-based preambles")
    if len(ssbs) % ssbs_per_ro:
        raise ValueError("RO does not support partial groups of SSBs sharing an occasion")
    return ssbs_per_ro, ros_per_ssb, cb, total // ssbs_per_ro


def plan_prach(fields, ssb_index, start_sfn, start_slot=0, frames=None):
    """Return ROs at or after (start_sfn, start_slot), with SFNs modulo 1024."""
    try:
        return _plan_prach(fields, ssb_index, start_sfn, start_slot, frames)
    except (KeyError, TypeError) as exc:
        raise ValueError(f"missing or invalid SIB1 configuration for RO ({exc})") from exc


def _plan_prach(fields, ssb_index, start_sfn, start_slot, frames):
    if not 0 <= start_sfn < 1024 or not 0 <= start_slot < SLOTS_PER_FRAME:
        raise ValueError("start SFN or 30 kHz slot out of range")
    if frames is not None and not 1 <= frames <= 1024:
        raise ValueError("RO search window is 1 to 1024 frames")
    if 78 not in (fields.get("downlinkFrequencyBands") or []):
        raise ValueError("RO currently supports FR1 TDD band n78")

    positions = fields["ssb-PositionsInBurst"]
    bitmap, bits = positions["inOneGroup"]
    if bits != 8 or "groupPresence" in positions:
        raise ValueError("RO requires an eight-bit n78 SSB bitmap")
    ssbs = [i for i in range(bits) if bitmap & (1 << (bits - 1 - i))]
    if ssb_index not in ssbs:
        raise ValueError(f"selected SSB index {ssb_index} is absent from the SIB1 bitmap")

    rach = fields["rach-ConfigCommon"]
    generic = rach["rach-ConfigGeneric"]
    config_index = generic.get("prach-ConfigurationIndex-v1610", generic["prach-ConfigurationIndex"])
    if config_index != 98:
        raise ValueError(f"unsupported n78 PRACH configuration index {config_index}; supported index is 98")
    if rach.get("msg1-SubcarrierSpacing") != "kHz30" or rach["prach-RootSequenceIndex"][0] != "l139":
        raise ValueError("RO requires a short 139-point preamble and 30 kHz Msg1 SCS")
    fdm = FDM[generic["msg1-FDM"]]
    first_rb = generic["msg1-FrequencyStart"]
    bwp_start, bwp_size = initial_bwp(fields["initialUplinkBWP"], fields["frequencyInfoUL"])
    if first_rb < 0 or first_rb + fdm * PRACH_RBS > bwp_size:
        raise ValueError("frequency-multiplexed PRACH allocation exceeds the initial UL BWP")
    occasions = valid_occasions(fields["tdd-UL-DL-ConfigurationCommon"], fdm)
    ssbs_per_ro, ros_per_ssb, cb, preamble_stride = preamble_layout(rach, ssbs)

    # TS 38.213 §8.1. Anchor the association period at SFN zero. Consume
    # complete SSB-to-RO mapping cycles and leave any trailing ROs unused.
    cycle_size = len(ssbs) // ssbs_per_ro * ros_per_ssb
    periods = next((p for p in (1, 2, 4, 8) if p * len(occasions) >= cycle_size), None)
    if periods is None:
        raise ValueError("no association period up to 160 ms maps all active SSBs")
    association_frames = periods * CONFIG_PERIOD_FRAMES
    occasion_count = periods * len(occasions)
    used_count = occasion_count // cycle_size * cycle_size
    ssb_group, preamble_group = divmod(ssbs.index(ssb_index), ssbs_per_ro)
    preamble_first = preamble_group * preamble_stride

    rows = []
    # With no explicit horizon, cover an entire association period after
    # the start slot, including the initial part of the final frame if needed.
    frame_count = frames if frames is not None else association_frames + (start_slot != 0)
    for frame_offset in range(frame_count):
        sfn = (start_sfn + frame_offset) % 1024
        if sfn % CONFIG_PERIOD_FRAMES != 1:
            continue
        frame_base = (sfn % association_frames // CONFIG_PERIOD_FRAMES) * len(occasions)
        for index, occasion in enumerate(occasions, frame_base):
            if ((frame_offset == 0 and occasion.slot < start_slot)
                    or (frames is None and frame_offset == association_frames and occasion.slot >= start_slot)
                    or index >= used_count or index % cycle_size // ros_per_ssb != ssb_group):
                continue
            rb_in_bwp = first_rb + occasion.frequency_index * PRACH_RBS
            start_crb = bwp_start + rb_in_bwp
            rows.append({
                "sfn": sfn, "frame_offset": frame_offset, "slot": occasion.slot,
                "start_symbol": occasion.start_symbol, "duration_symbols": occasion.duration_symbols,
                "frequency_index": occasion.frequency_index, "start_rb_in_bwp": rb_in_bwp,
                "start_crb": start_crb, "rb_count": PRACH_RBS,
                "allocation_offset_from_point_a_hz": start_crb * RB_WIDTH_HZ,
                "ssb_index": ssb_index, "cb_preamble_first": preamble_first,
                "cb_preamble_last": preamble_first + cb - 1,
            })
    return {
        "band": "n78", "preamble_format": "A2", "prach_configuration_index": config_index,
        "prach_scs_khz": 30, "initial_ul_bwp_start_crb": bwp_start, "initial_ul_bwp_size_rb": bwp_size,
        "active_ssb_indices": ssbs, "configuration_period_frames": CONFIG_PERIOD_FRAMES,
        "association_period_frames": association_frames,
        "unmapped_occasions_per_association": occasion_count - used_count,
        "start_sfn": start_sfn, "start_slot": start_slot, "occasions": rows,
    }
