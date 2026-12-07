"""Regenerate SIB1 LDPC vectors, optionally using the n78 PRACH test profile."""

import argparse

import numpy as np
from py3gpp import nrTBS, nrDLSCHInfo, nrCRCEncode, nrCodeBlockSegmentLDPC, nrRateMatchLDPC
from py3gpp.nrDLSCHInfo import getZarray
from py3gpp.nrLDPCEncode import _load_basegraph, _encode_thangaraj, _check_cw
from pycrate_asn1dir.RRCNR import NR_RRC_Definitions as rrc

carrier = {"offsetToCarrier": 0, "subcarrierSpacing": "kHz15", "carrierBandwidth": 52}
rach = {
    "rach-ConfigGeneric": {
        "prach-ConfigurationIndex": 43, "msg1-FDM": "one", "msg1-FrequencyStart": 2,
        "zeroCorrelationZoneConfig": 8, "preambleReceivedTargetPower": -104,
        "preambleTransMax": "n7", "powerRampingStep": "dB2", "ra-ResponseWindow": "sl10",
    },
    "ssb-perRACH-OccasionAndCB-PreamblesPerSSB": ("one", "n64"),
    "ra-ContentionResolutionTimer": "sf64",
    "prach-RootSequenceIndex": ("l839", 100),
    "restrictedSetConfig": "unrestrictedSet",
}
bwp = {"locationAndBandwidth": 275 * 51, "subcarrierSpacing": "kHz15"}
sib1 = {
    "cellAccessRelatedInfo": {"plmn-IdentityInfoList": [{
        "plmn-IdentityList": [{"mcc": [0, 0, 1], "mnc": [0, 1]}],
        "cellIdentity": (0x42, 36), "cellReservedForOperatorUse": "notReserved",
        "trackingAreaCode": (1, 24),
    }]},
    "servingCellConfigCommon": {
        "downlinkConfigCommon": {
            "frequencyInfoDL": {
                "frequencyBandList": [{"freqBandIndicatorNR": 1}],
                "offsetToPointA": 0, "scs-SpecificCarrierList": [carrier],
            },
            "initialDownlinkBWP": {"genericParameters": bwp},
            "bcch-Config": {"modificationPeriodCoeff": "n2"},
            "pcch-Config": {"defaultPagingCycle": "rf128", "nAndPagingFrameOffset": ("oneT", 0), "ns": "one"},
        },
        "uplinkConfigCommon": {
            "frequencyInfoUL": {"scs-SpecificCarrierList": [carrier]},
            "initialUplinkBWP": {"genericParameters": bwp, "rach-ConfigCommon": ("setup", rach)},
            "timeAlignmentTimerCommon": "infinity",
        },
        "ssb-PositionsInBurst": {"inOneGroup": (128, 8)},
        "ssb-PeriodicityServingCell": "ms20",
        "ss-PBCH-BlockPower": -20,
    },
}
parser = argparse.ArgumentParser(description=__doc__)
profiles = parser.add_mutually_exclusive_group()
profiles.add_argument("--n78", action="store_true", help="use the n78 PRACH and Type1 CSS profile")
profiles.add_argument("--rar", action="store_true", help="encode the MAC RAR fixture with TB scaling 1/2")
args = parser.parse_args()
if args.n78:
    carrier.update(subcarrierSpacing="kHz30", carrierBandwidth=106)
    bwp.update(locationAndBandwidth=275 * 105, subcarrierSpacing="kHz30")
    common = sib1["servingCellConfigCommon"]
    dl = common["downlinkConfigCommon"]
    dl["frequencyInfoDL"].update(frequencyBandList=[{"freqBandIndicatorNR": 78}], offsetToPointA=10)
    dl["initialDownlinkBWP"]["pdcch-ConfigCommon"] = ("setup", {
        "ra-SearchSpace": 1,
        "commonSearchSpaceList": [{
            "searchSpaceId": 1, "controlResourceSetId": 0,
            "monitoringSlotPeriodicityAndOffset": ("sl2", 0), "monitoringSymbolsWithinSlot": (8192, 14),
            "nrofCandidates": {"aggregationLevel1": "n0", "aggregationLevel2": "n0",
                               "aggregationLevel4": "n1", "aggregationLevel8": "n0", "aggregationLevel16": "n0"},
            "searchSpaceType": ("common", {"dci-Format0-0-AndFormat1-0": {}}),
        }],
    })
    common["tdd-UL-DL-ConfigurationCommon"] = {
        "referenceSubcarrierSpacing": "kHz30",
        "pattern1": {"dl-UL-TransmissionPeriodicity": "ms5", "nrofDownlinkSlots": 7,
                     "nrofDownlinkSymbols": 6, "nrofUplinkSlots": 2, "nrofUplinkSymbols": 4},
    }
    rach["rach-ConfigGeneric"].update({
        "prach-ConfigurationIndex": 98, "msg1-FrequencyStart": 0, "zeroCorrelationZoneConfig": 13,
        "preambleReceivedTargetPower": -96, "preambleTransMax": "n10",
    })
    rach.update({"ssb-perRACH-OccasionAndCB-PreamblesPerSSB": ("one", "n60"),
                 "prach-RootSequenceIndex": ("l139", 1), "msg1-SubcarrierSpacing": "kHz30"})
if args.rar:
    grant = (1 << 26) | (0x123 << 12) | (6 << 8) | (9 << 4) | (4 << 1) | 1
    rar = ((0x251 << 43) | (grant << 16) | 0x4601).to_bytes(7, "big")
    encoded = bytes.fromhex("80cb0000000000123447") + rar  # BI 0, RAPID 11, RAPID 7
else:
    message = {"message": ("c1", ("systemInformationBlockType1", sib1))}
    rrc.BCCH_DL_SCH_Message.set_val(message)
    encoded = rrc.BCCH_DL_SCH_Message.to_uper()
    print("UPER", len(encoded), encoded.hex())

# Independent PDSCH codeword generation using py3gpp 0.6.0.
rb_count, re_per_rb, rate = 6, 108, 379 / 1024
tbs = int(nrTBS("QPSK", 1, rb_count, re_per_rb, rate, tbScaling=0.5 if args.rar else 1))
G = 2 * rb_count * re_per_rb
assert tbs == (240 if args.rar else 480)
transport = encoded.ljust(tbs // 8, b"\0")
info = nrDLSCHInfo(tbs, rate)
assert info["BGN"] == 2 and info["C"] == 1
bits = np.unpackbits(np.frombuffer(transport, dtype=np.uint8))
cb = nrCodeBlockSegmentLDPC(nrCRCEncode(bits, info["CRC"]), info["BGN"])
# In py3gpp 0.6.0 the wrapper can select the wrong i_LS for BG2 K=640.
# Select the set from the actual Zc and check the full codeword parity.
z = info["Zc"]
lifting_set = next(i for i, group in enumerate(getZarray()) if z in group)
base_graph = _load_basegraph(lifting_set, 2)
filler = cb[:, 0] < 0
codeword = _encode_thangaraj(base_graph, z, np.where(filler, 0, cb[:, 0]))
assert _check_cw(base_graph, z, codeword)
codeword[: cb.shape[0]][filler] = -1
codeword = codeword[2 * z :, None]
print("tb", transport.hex(), info)
for rv in range(4):
    rate_matched = nrRateMatchLDPC(codeword, G, rv, "QPSK", 1)
    print(rv, np.packbits(rate_matched.astype(np.uint8)).tobytes().hex())
