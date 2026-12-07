"""Check Msg1 RO geometry and SSB association without pycrate or UHD."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from prach_occasion import plan_prach


def n78_profile():
    return {
        "downlinkFrequencyBands": [78],
        "ssb-PositionsInBurst": {"inOneGroup": (0x80, 8)},
        "initialUplinkBWP": {"locationAndBandwidth": 28875, "subcarrierSpacing": "kHz30"},
        "frequencyInfoUL": {"scs-SpecificCarrierList": [
            {"offsetToCarrier": 0, "subcarrierSpacing": "kHz30", "carrierBandwidth": 106},
        ]},
        "tdd-UL-DL-ConfigurationCommon": {
            "referenceSubcarrierSpacing": "kHz30",
            "pattern1": {"dl-UL-TransmissionPeriodicity": "ms5", "nrofDownlinkSlots": 7,
                         "nrofDownlinkSymbols": 6, "nrofUplinkSlots": 2, "nrofUplinkSymbols": 4},
        },
        "rach-ConfigCommon": {
            "rach-ConfigGeneric": {"prach-ConfigurationIndex": 98, "msg1-FDM": "one", "msg1-FrequencyStart": 0},
            "ssb-perRACH-OccasionAndCB-PreamblesPerSSB": ("one", "n60"),
            "prach-RootSequenceIndex": ("l139", 1),
            "msg1-SubcarrierSpacing": "kHz30",
        },
    }


class PrachOccasionTest(unittest.TestCase):
    def setUp(self):
        self.profile = n78_profile()
        self.rach = self.profile["rach-ConfigCommon"]
        self.generic = self.rach["rach-ConfigGeneric"]
        self.pattern = self.profile["tdd-UL-DL-ConfigurationCommon"]["pattern1"]

    def test_oai_n78_b210_schedule(self):
        # OAI 9d9305916fee74 FR1 TDD table, TDD slot map, UE occasion enumeration,
        # and contention-based preamble enumeration. Values are for SFN 1.
        result = plan_prach(self.profile, 0, 0)
        self.assertEqual(result["association_period_frames"], 2)
        self.assertEqual(result["preamble_format"], "A2")
        keys = ("sfn", "slot", "start_symbol", "duration_symbols", "frequency_index",
                "start_crb", "rb_count", "ssb_index", "cb_preamble_first", "cb_preamble_last")
        self.assertEqual([tuple(row[key] for key in keys) for row in result["occasions"]], [
            (1, 19, 0, 4, 0, 0, 12, 0, 0, 59),
            (1, 19, 4, 4, 0, 0, 12, 0, 0, 59),
            (1, 19, 8, 4, 0, 0, 12, 0, 0, 59),
        ])
        self.assertEqual(plan_prach(self.profile, 0, 0, frames=1)["occasions"], [])

    def test_sfn_wrap_and_association_anchored_at_zero(self):
        self.profile["ssb-PositionsInBurst"]["inOneGroup"] = (0x91, 8)  # SSB 0, 3, 7
        self.rach["ssb-perRACH-OccasionAndCB-PreamblesPerSSB"] = ("oneFourth", "n60")
        result = plan_prach(self.profile, 3, 1023)
        self.assertEqual(result["association_period_frames"], 8)
        self.assertEqual([(row["sfn"], row["start_symbol"]) for row in result["occasions"]],
                         [(3, 4), (3, 8), (5, 0), (5, 4)])

    def test_fdm_order_and_preamble_groups(self):
        self.profile["ssb-PositionsInBurst"]["inOneGroup"] = (0x88, 8)
        self.rach["ssb-perRACH-OccasionAndCB-PreamblesPerSSB"] = ("two", "n20")
        self.generic.update({"msg1-FDM": "two", "msg1-FrequencyStart": 2})
        self.profile["initialUplinkBWP"]["locationAndBandwidth"] = 275 * 39 + 3
        self.profile["frequencyInfoUL"]["scs-SpecificCarrierList"][0]["offsetToCarrier"] = 7
        rows = plan_prach(self.profile, 4, 1)["occasions"]
        self.assertEqual([(row["start_symbol"], row["frequency_index"], row["start_crb"]) for row in rows],
                         [(0, 0, 12), (0, 1, 24), (4, 0, 12), (4, 1, 24), (8, 0, 12), (8, 1, 24)])
        self.assertTrue(all((row["cb_preamble_first"], row["cb_preamble_last"]) == (32, 51) for row in rows))

    def test_incomplete_mapping_cycle_is_unused(self):
        self.profile["ssb-PositionsInBurst"]["inOneGroup"] = (0x81, 8)
        result = plan_prach(self.profile, 0, 1)
        self.assertEqual(result["unmapped_occasions_per_association"], 1)
        self.assertEqual([row["start_symbol"] for row in result["occasions"]], [0])

    def test_tdd_rejects_dl_and_respects_gap_in_mixed_slot(self):
        self.pattern.update(nrofDownlinkSlots=9, nrofDownlinkSymbols=6, nrofUplinkSlots=0)
        rows = plan_prach(self.profile, 0, 1)["occasions"]
        self.assertEqual([row["start_symbol"] for row in rows], [8])
        self.pattern.update(nrofDownlinkSlots=10, nrofDownlinkSymbols=0, nrofUplinkSymbols=0)
        with self.assertRaisesRegex(ValueError, "no valid PRACH occasion"):
            plan_prach(self.profile, 0, 1)

    def test_reject_unknown_ssb_index_or_unsupported_configuration(self):
        with self.assertRaisesRegex(ValueError, "absent from the SIB1 bitmap"):
            plan_prach(self.profile, 1, 0)
        self.generic["prach-ConfigurationIndex-v1610"] = 256
        with self.assertRaisesRegex(ValueError, "configuration index 256"):
            plan_prach(self.profile, 0, 0)
        del self.generic["prach-ConfigurationIndex-v1610"]
        self.generic.update({"msg1-FDM": "two", "msg1-FrequencyStart": 90})
        with self.assertRaisesRegex(ValueError, "exceeds the initial UL BWP"):
            plan_prach(self.profile, 0, 0)


if __name__ == "__main__":
    unittest.main()
