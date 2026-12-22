"""Temporary local inboxes and a second Python process, no UHD or network."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rx_gain_cmd as cmd


class TestGainInbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rx gain ")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.box = cmd.Inbox(self.directory)
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()

    def cli(self, action, *args):
        with redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            return cmd.main([action, str(self.directory), *args])

    def request(self, **changes):
        start = time.monotonic_ns()
        data = dict(id="a"*32, nonce=self.box.nonce, db="20",
                    start_ns=start, deadline_ns=start+2_000_000_000)
        data.update(changes)
        self.box.pending.write_text(json.dumps(data), encoding="utf8")

    def test_second_terminal(self):
        self.box.publish("active", 20)
        for target, ok in (("0", True), ("76", True), ("20", False)):
            with subprocess.Popen([sys.executable, "-B", "-X", "utf8", cmd.__file__, "set",
                                   str(self.directory), target, "--timeout", "2"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding="utf8") as proc:
                end = time.monotonic() + 4
                while time.monotonic() < end and proc.poll() is None:
                    item = self.box.take()
                    if item is not None:
                        break
                    time.sleep(.005)
                else:
                    self.fail("no request from second terminal")
                request, db, error = item
                self.assertEqual((db, error), (int(target), ""))
                self.assertGreater(self.box.deadline_ns, time.monotonic_ns())
                self.assertIsNone(self.box.take())
                self.assertEqual(self.cli("set", "21"), 1)  # never replace an occupied slot
                with self.assertRaises(ValueError):
                    self.box.reply("wrong", True, 21)
                self.box.reply(request, ok, float(db) if ok else None, "模拟回读")
                self.assertIsNone(self.box.deadline_ns)
                out, err = proc.communicate(timeout=4)
                self.assertEqual(proc.returncode, 0 if ok else 1, (out, err))
                self.assertIn("模拟回读", out if ok else err)
                self.assertIsNone(self.box.take())

    def test_status_and_states(self):
        self.assertEqual(self.cli("status"), 1)
        for state in ("ready", "closing", "stopped", "failed"):
            self.box.publish(state, 20, "模拟状态")
            self.assertEqual(self.cli("status"), int(state == "failed"))
            self.assertEqual(self.cli("set", "20"), 1)
            self.assertFalse(self.box.pending.exists())
        self.assertIn("模拟状态", self.stdout.getvalue())
        with self.assertRaises(ValueError):
            self.box.publish("running", 20)

    def test_cli_rejects_invalid_values_before_submission(self):
        self.box.publish("active", 20)
        for text in ("+5", "-1", "02", "0.5", "20.0", "2e1", "１２", "1_0", "20\n", " 20", "77"):
            with self.subTest(text=text):
                self.assertEqual(self.cli("set", text), 1)
                self.assertFalse(self.box.pending.exists())
        for value in ("0", "-1", "nan", "inf", "61"):
            self.assertEqual(self.cli("set", "20", "--timeout", value), 1)
            self.assertFalse(self.box.pending.exists())

    def test_timeout_no_retry_or_late_execution(self):
        self.box.publish("active", 20)
        self.assertEqual(self.cli("set", "25", "--timeout", ".01"), 1)
        self.assertIn("超时", self.stderr.getvalue())
        request, db, error = self.box.take()
        self.assertIsNone(db)
        self.assertIsNone(self.box.deadline_ns)
        self.assertIn("过期", error)
        self.box.reply(request, False, 20, error)
        self.assertIsNone(self.box.take())

    def set_during(self, transition):
        """Force the state change after the client's first unsuccessful reply read."""
        original = cmd._status
        changed = False

        def status(directory):
            nonlocal changed
            if self.box.pending.exists() and not changed:
                changed = True
                transition()
            return original(directory)

        self.box.publish("active", 20)
        with patch.object(cmd, "_status", status), patch.object(cmd.time, "sleep", side_effect=AssertionError):
            rc = self.cli("set", "25")
        self.assertTrue(changed)
        return rc

    def test_closing_rejects_unclaimed_request(self):
        self.assertEqual(self.set_during(lambda: self.box.publish("closing", 20)), 1)
        self.assertIn("本次请求未执行", self.stderr.getvalue())
        self.assertFalse(self.box.pending.exists())
        self.assertIsNone(self.box.taken)

    def test_closing_after_claim_requires_checking_the_record(self):
        def closing():
            self.assertEqual(self.box.take()[1], 25)
            self.box.publish("closing", 20)
        self.assertEqual(self.set_during(closing), 1)
        self.assertIn("尚未收到应答", self.stderr.getvalue())
        self.assertIn("请核对", self.stderr.getvalue())
        self.assertTrue(self.box.pending.exists())
        self.box.reply(self.box.taken, True, 25)

    def test_final_recheck_honors_successful_reply(self):
        def finish():
            request, db, _ = self.box.take()
            self.box.reply(request, True, db)
            self.box.publish("stopped", db)
        self.assertEqual(self.set_during(finish), 0)
        self.assertIn("回读 25 dB", self.stdout.getvalue())

    def test_stopped_or_failed_before_take(self):
        for state in ("stopped", "failed"):
            self.box = cmd.Inbox(self.directory)
            self.assertEqual(self.set_during(lambda: self.box.publish(state, 20)), 1)
            self.assertIn(state, self.stderr.getvalue())
            self.assertTrue(self.box.pending.exists())

    def test_session_change_does_not_remove_either_request(self):
        other = cmd.Inbox(self.directory)
        def switch():
            other.publish("active", 20)
            other.pending.write_text("new request", encoding="utf8")
        self.assertEqual(self.set_during(switch), 1)
        self.assertIn("录波实例已更换", self.stderr.getvalue())
        self.assertTrue(self.box.pending.exists())
        self.assertEqual(other.pending.read_text(encoding="utf8"), "new request")

    def test_pending_request_cannot_cross_an_inactive_interval(self):
        self.box.publish("active", 20)
        self.request()
        self.box.publish("ready", 20)
        self.assertIsNone(self.box.take())
        time.sleep(.02)
        self.box.publish("active", 20)
        request, db, error = self.box.take()
        self.assertIsNone(db)
        self.assertIsNone(self.box.deadline_ns)
        self.box.reply(request, False, 20, error)

    def test_replay_and_new_instance(self):
        self.box.publish("active", 20)
        self.request()
        request, db, _ = self.box.take()
        self.assertEqual(db, 20)
        self.box.reply(request, True, db)
        self.request()
        self.assertIsNone(self.box.take())
        self.assertFalse(self.box.pending.exists())
        self.request(id="b"*32)
        other = cmd.Inbox(self.directory)
        other.publish("active", 20)
        self.assertNotEqual(other.nonce, self.box.nonce)
        self.assertIsNone(other.take())
        self.assertIsNone(self.box.take()[1])

    def test_reject_malformed_or_stale_commands(self):
        self.box.publish("active", 20)
        for i, change in enumerate((dict(nonce="f"*32), dict(db=True), dict(db="77"),
                                    dict(id="../"), dict(unexpected=2), dict(start_ns=-1),
                                    dict(deadline_ns=2**63))):
            self.request(**dict({"id": f"{i:032x}"}, **change))
            request, db, error = self.box.take()
            self.assertIsNone(db)
            self.assertTrue(error)
            self.box.reply(request, False, 20, error)
        for text in ('{"db":"20","db":"21"}', '[0]', '{', ' ' * 4097):
            self.box.pending.write_text(text, encoding="utf8")
            request, db, error = self.box.take()
            self.assertIsNone(db)
            self.box.reply(request, False, 20, error)


if __name__ == "__main__":
    unittest.main()
