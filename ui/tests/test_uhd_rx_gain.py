"""UHD gain control with an injected C API. No native library or devices."""
import ctypes as C
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uhd_iq


class TestUHDGain(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        with patch.object(uhd_iq, "resolve_platform", return_value="linux"), \
             patch.object(uhd_iq, "uhd_library", return_value="MOCK_ONLY"), \
             patch.object(C, "CDLL", return_value=self.api):
            self.radio = r = uhd_iq.UHDReceiver()
        for fn in r.functions.values():
            fn.return_value = 0
        self.api.uhd_usrp_set_rx_agc.return_value = 0
        self.value = 20.0

        def read(handle, channel, name, output):
            if self.value is not None:
                C.cast(output, C.POINTER(C.c_double))[0] = self.value
            return 0

        self.api.uhd_usrp_get_rx_gain.side_effect = read
        self.settings = dict(device_args="mock", serial="", clock_source="internal",
                             time_source="internal", master_clock_rate_hz=0,
                             sample_rate_hz=1e6, center_freq_hz=1e9, rx_gain_db=20,
                             bandwidth_hz=1e6, rx_antenna="RX2", block_samples=32)
        self.controlled = dict(self.settings, rx_gain_control={})
        r.vector = Mock(return_value=["type=mock"])
        r.text = Mock(return_value="B210")
        r.sensor = Mock(return_value=True)
        r.number = Mock(return_value=20.0)
        r.usrp.value = 42

    def test_runtime_resolves_only(self):
        self.radio.check_runtime(self.controlled)
        agc = self.api.uhd_usrp_set_rx_agc
        self.assertEqual(agc.argtypes, (C.c_void_p, C.c_bool, C.c_size_t))
        self.assertIs(agc.restype, C.c_int)
        agc.assert_not_called()
        self.radio.vector.assert_not_called()
        self.api.uhd_usrp_make.assert_not_called()
        self.api.uhd_usrp_set_rx_gain.assert_not_called()

    def test_missing_agc_is_fatal_only_for_controlled_gain(self):
        self.api.uhd_usrp_set_rx_agc = None
        with self.assertRaisesRegex(RuntimeError, "uhd_usrp_set_rx_agc"):
            self.radio.check_runtime(self.controlled)
        with self.assertRaisesRegex(RuntimeError, "uhd_usrp_set_rx_agc"):
            self.radio.open(self.controlled, threading.Event())
        with self.assertRaisesRegex(ValueError, "rx_gain_control"):
            self.radio.open(dict(self.settings, rx_gain_control=True), threading.Event())
        self.radio.vector.assert_not_called()
        self.radio.check_runtime(self.settings)
        actual = self.radio.open(self.settings, threading.Event())
        self.assertEqual(actual["rx_gain_db"], 20)
        self.assertNotIn("usrp_set_rx_agc", self.radio.functions)

    def test_agc_disabled_before_initial_gain(self):
        r = self.radio
        self.value = 19.5
        self.assertEqual(r.open(self.controlled, threading.Event())["rx_gain_db"], self.value)
        self.api.assert_has_calls([call.uhd_usrp_set_rx_agc(r.usrp, False, 0),
                                   call.uhd_usrp_set_rx_gain(r.usrp, 20, 0, b"")])
        self.api.uhd_usrp_set_rx_agc.assert_called_once()
        self.api.uhd_usrp_get_rx_gain.assert_called_once()

    def test_agc_failure_prevents_gain_write_and_stream_setup(self):
        self.api.uhd_usrp_set_rx_agc.return_value = 9
        with self.assertRaisesRegex(RuntimeError, "usrp_set_rx_agc"):
            self.radio.open(self.controlled, threading.Event())
        self.api.uhd_usrp_set_rx_gain.assert_not_called()
        self.api.uhd_rx_streamer_make.assert_not_called()

    def test_writes_are_independent_of_readback(self):
        r = self.radio
        r.started = True
        for value in (0, 20, 76):
            r.set_rx_gain_db(value)
            self.api.uhd_usrp_set_rx_gain.assert_called_with(r.usrp, value, 0, b"")
        self.assertEqual(self.api.uhd_usrp_set_rx_gain.call_count, 3)
        self.api.uhd_usrp_get_rx_gain.assert_not_called()
        self.api.uhd_usrp_set_rx_gain.return_value = 8
        with self.assertRaisesRegex(RuntimeError, "usrp_set_rx_gain"):
            r.set_rx_gain_db(31)

    def test_reject_bad_settings_and_stopped_or_released_handle(self):
        r = self.radio
        r.started = True
        for value in (True, False, None, "20", 20.0, 2.5, -1, 77):
            with self.subTest(value=value), self.assertRaises(ValueError):
                r.set_rx_gain_db(value)
        r._stop_attempted = True
        with self.assertRaises(RuntimeError):
            r.set_rx_gain_db(25)
        r._stop_attempted = r.started = False
        with self.assertRaises(RuntimeError):
            r.set_rx_gain_db(25)
        self.assertEqual(r.read_rx_gain_db(), 20)
        r.close()
        with self.assertRaises(RuntimeError):
            r.read_rx_gain_db()
        r.started = True
        with self.assertRaises(RuntimeError):
            r.set_rx_gain_db(25)
        self.api.uhd_usrp_set_rx_gain.assert_not_called()
        self.api.uhd_usrp_get_rx_gain.assert_called_once()

    def test_readback_preserves_fraction_and_rejects_invalid_output(self):
        r = self.radio
        r.started = True
        for value in (0, 23.25, 76):
            self.value = value
            self.assertEqual(r.read_rx_gain_db(), value)
            self.assertEqual(self.api.uhd_usrp_get_rx_gain.call_args.args[:3], (r.usrp, 0, b""))
        for value in (None, -0.01, 76.01, float("nan"), float("inf"), -float("inf")):
            self.value = value
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                r.read_rx_gain_db()
        self.api.uhd_usrp_get_rx_gain.side_effect = None
        self.api.uhd_usrp_get_rx_gain.return_value = 7
        with self.assertRaisesRegex(RuntimeError, "usrp_get_rx_gain"):
            r.read_rx_gain_db()


if __name__ == "__main__":
    unittest.main()
