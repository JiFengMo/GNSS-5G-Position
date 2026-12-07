"""Check Msg1 against a direct-sum reference and detect it in C16 IQ."""

from math import sqrt
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from msg1_iq import detect_file, from_ro, generate_file, generate_waveform, np, write_burst
from prach_occasion import plan_prach
from test_prach_occasion import n78_profile


def ro_document():
    fields = n78_profile()
    rach = fields["rach-ConfigCommon"]
    rach["restrictedSetConfig"] = "unrestrictedSet"
    rach["rach-ConfigGeneric"]["zeroCorrelationZoneConfig"] = 13
    fields["prach_ro"] = plan_prach(fields, 0, 0)
    return fields


class Msg1Test(unittest.TestCase):
    def test_a2_independent_waveform(self):
        doc = ro_document()
        parameters = from_ro(doc, -256)
        waveform, root, shift = generate_waveform(parameters, 7)
        # Root logical index 1, four shifts per root for N_CS=34.
        # Preamble 7 advances to logical index 2 (u=2) and shift 102.
        self.assertEqual((root, shift), (2, 102))
        self.assertEqual((parameters.nominal_sample, parameters.cp_samples, len(waveform)),
                         (599040, 304, 4400))
        self.assertEqual((parameters.first_bin, parameters.first_bin + 138), (-254, -116))
        # Direct sums for both transforms, with explicit signed FFT bins
        # and a continuous time coordinate through the CP and repetitions.
        zc_index = (np.arange(139) + 102) % 139
        zc = np.exp(-2j * np.pi * zc_index * (zc_index + 1) / 139)
        prach_dft = np.exp(-2j * np.pi * np.outer(np.arange(139), np.arange(139)) / 139)
        tones = prach_dft @ zc / sqrt(139)
        t = np.arange(-304, 4096) % 1024
        samples = np.exp(2j * np.pi * np.outer(t, np.arange(-254, -115)) / 1024) @ tones / sqrt(139)
        np.testing.assert_allclose(waveform, samples, atol=3e-12, rtol=0)
        self.assertAlmostEqual(float(np.mean(np.abs(waveform[304:1328]) ** 2)), 1.0, 12)
        self.assertEqual(from_ro(doc, -256, 1).nominal_sample, 603440)
        self.assertEqual(from_ro(doc, -256, 1).cp_samples, 288)
        self.assertEqual(from_ro(doc, -256, 2).nominal_sample, 607824)

    def test_c16_placement_and_blind_preamble_detection(self):
        doc = ro_document()
        with tempfile.TemporaryDirectory(prefix="msg1 iq ") as tmp:
            for ro_index, preamble, delay, cfo in ((0, 7, 37, 2350.0), (1, 59, 64, -5600.0)):
                with self.subTest(preamble=preamble):
                    output = Path(tmp) / f"msg1-{preamble}.c16"
                    params = from_ro(doc, -256, ro_index)
                    result = generate_file(params, preamble, output, delay, cfo)
                    found = detect_file(params, output, 64, 0.5)
                    expected = (599040 if ro_index == 0 else 603440) + delay
                    self.assertEqual(result["waveform_start_sample"], expected)
                    self.assertEqual(found["status"], "detected")
                    self.assertEqual((found["preamble_index"], found["first_sample"], found["delay_samples"]),
                                     (preamble, expected, delay))
                    self.assertAlmostEqual(found["estimated_cfo_hz"], cfo, delta=0.5)
                    self.assertGreater(found["score"], 0.9999)
                    self.assertGreater(found["in_tone_energy_fraction"], 0.9999)
                    with output.open("rb") as file:
                        file.seek((expected - 8) * 4)
                        self.assertEqual(file.read(32), bytes(32))
                    self.assertEqual(output.stat().st_size, 4 * (expected + params.waveform_samples))
                    # Wrong RO frequency can only explain a small part of the tones.
                    self.assertEqual(detect_file(from_ro(doc, -112, ro_index), output, 64, 0.5)["status"],
                                     "not_detected")

    def test_noisy_signal_and_noise_only(self):
        params = from_ro(ro_document(), -256, 2)
        rng = np.random.default_rng(48230)
        waveform, _, _ = generate_waveform(params, 21)
        delay, cfo, snr = 23, -3100.0, 18.0
        power = 10 ** (-snr / 10)
        noise = sqrt(power / 2) * (rng.standard_normal(len(waveform)) +
                                   1j * rng.standard_normal(len(waveform)))
        waveform *= np.exp(2j * np.pi * cfo * np.arange(len(waveform)) / 30_720_000)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "signal.c16"
            write_burst(path, waveform + noise, params.nominal_sample + delay)
            found = detect_file(params, path, 64, 0.5)
            self.assertEqual(found["status"], "detected")
            self.assertEqual((found["preamble_index"], found["delay_samples"]), (21, delay))
            self.assertAlmostEqual(found["estimated_cfo_hz"], cfo, delta=15.0)
            noise_path = Path(tmp) / "noise.c16"
            write_burst(noise_path, noise, params.nominal_sample + delay)
            self.assertEqual(detect_file(params, noise_path, 64, 0.5)["status"], "not_detected")

    def test_replay_sfn_wrap_and_configuration_validation(self):
        doc = ro_document()
        doc["frame_timing"] = {"sfn": 1023, "file_sample": -68896, "sample_rate_hz": 15_360_000}
        params = from_ro(doc, -128)
        self.assertEqual((params.sfn, params.nominal_sample, params.cp_samples), (1, 384224, 152))
        with self.assertRaisesRegex(ValueError, "must match the replay"):
            from_ro(doc, -128, sample_rate=30_720_000)
        with self.assertRaisesRegex(ValueError, "outside the sampled band"):
            from_ro(doc, -636)
        with self.assertRaisesRegex(ValueError, "outside the selected SSB"):
            generate_waveform(params, 60)
        with self.assertRaisesRegex(ValueError, "RO index"):
            from_ro(doc, -128, 3)

    def test_zero_cyclic_shift_advances_and_wraps_root_index(self):
        doc = ro_document()
        doc["rach-ConfigCommon"]["prach-RootSequenceIndex"] = ("l139", 137)
        doc["rach-ConfigCommon"]["rach-ConfigGeneric"]["zeroCorrelationZoneConfig"] = 0
        params = from_ro(doc, -256)
        self.assertEqual(generate_waveform(params, 0)[1:], (70, 0))
        self.assertEqual(generate_waveform(params, 1)[1:], (1, 0))


if __name__ == "__main__":
    if np is None:
        print("Msg1 IQ test requires NumPy")
        sys.exit(77)
    unittest.main()
