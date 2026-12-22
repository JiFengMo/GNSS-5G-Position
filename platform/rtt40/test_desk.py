"""Exercise the offline GUI and child-process contract without a radio or display."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
spec = importlib.util.spec_from_file_location("rtt40_desk", Path(__file__).with_name("desk.py"))
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)

# Stand-in for the CLI solely for testing the GUI's input, display and error handling.
CHILD = r'''
from pathlib import Path
import json, sys
action, *args = sys.argv[1:]
opts = dict(zip(args[::2], args[1::2]))
out = Path(opts["--out"])
out.mkdir(exist_ok=False)
if action == "simulate":
    assert not any(k.startswith("--reference") for k in opts)
    scenario = Path(opts["--scenario"])
    assert scenario.is_absolute() and scenario.is_file()
    print("生成", opts["--role"])
    (out / "role").write_text(opts["--role"])
    sys.exit(0)
assert action == "solve"
for role in ("base", "terminal"):
    path = Path(opts["--" + role])
    if (path / "role").read_text() != role:
        print("目录角色错误")
        sys.exit(1)
empty = (Path(opts["--base"]) / "empty").exists()
calibration = None
cal1 = cal3 = ""
middle = None
if any(k.startswith("--reference") for k in opts):
    first, count = int(opts["--reference-start"]), int(opts["--reference-count"])
    metres = float(opts["--reference-m"])
    if (first, count) != (1, 1):
        print("reference must have complete valid coverage")
        sys.exit(2)
    calibration = dict(first=first, count=count, metres=metres, median_rtt_ns=10)
    cal1, cal3 = metres, metres + 3
    middle = metres + 1.5
summary = dict(physical=False, planned=4, overlap=0 if empty else 3,
               searched=0 if empty else 3, valid=0 if empty else 2,
               status="no_match" if empty else "ok",
               calibration=calibration, median_calibrated_m=middle,
               median_rtt_ns=None if empty else 20, median_raw_m=None if empty else 3)
(out / "report.json").write_text(json.dumps(summary))
rows = "" if empty else f"1,ok,10,1.5,{cal1}\n2,missing,,,\n3,ok,30,4.5,{cal3}\n"
(out / "windows.csv").write_text("base_index,status,rtt_ns,raw_m,calibrated_m\n" + rows)
sys.exit(2 if empty else 0)
'''


class DeskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = desk.W.QApplication.instance() or desk.W.QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "试次 1"
        self.root.mkdir()
        stub = self.root / "child.py"
        stub.write_text(CHILD, encoding="utf8")
        self.enterContext(patch.object(desk, "CLI", stub))
        self.ui = desk.Desk()
        self.ui.root.edit.setText(str(self.root))
        scene = self.root / "scene.json"
        scene.write_text("{}")
        self.ui.scene.edit.setText(str(scene))
        self.ui.show()
        self.app.processEvents()
        self.addCleanup(self.ui.close)

    def click(self, caption):
        next(b for b in self.ui.findChildren(desk.W.QPushButton) if b.text() == caption).click()
        deadline = time.monotonic() + 10
        while self.ui.current is not None:
            self.app.processEvents()
            time.sleep(.01)
            if time.monotonic() > deadline:
                self.ui.process.kill()
                self.ui.process.waitForFinished()
                self.fail(self.ui.log.toPlainText())
        self.app.processEvents()
        self.assertTrue(self.ui.setup.isEnabled())

    def test_both_and_reprocess(self):
        self.assertFalse(self.ui.calibrate.isChecked())
        self.assertFalse(self.ui.reference_m.isEnabled())
        self.click("模拟两端并解算")
        first = self.ui.folder
        self.assertEqual(self.ui.base.path(), first / "base")
        self.assertEqual(self.ui.terminal.path(), first / "terminal")
        self.assertIn("模拟记录", self.ui.counts.text())
        self.assertIn("有效 2", self.ui.counts.text())
        self.assertEqual(self.ui.plot.points, [(1, 10, 1.5), (3, 30, 4.5)])
        self.ui.selector.setCurrentIndex(1)
        self.assertEqual(self.ui.plot.series_index, 1)
        self.assertFalse(self.ui.grab().isNull())
        self.ui.scene.edit.clear()
        (first / "base" / "empty").touch()
        self.click("离线解算")
        self.assertNotEqual(first, self.ui.folder)
        self.assertIn("no_match", self.ui.state.text())
        self.assertEqual(self.ui.plot.points, [])
        self.assertEqual(len(desk.results(first / "solution")[1]), 2)

    def test_same_session_reference(self):
        self.ui.calibrate.click()
        self.assertTrue(self.ui.reference_start.isEnabled())
        self.ui.reference_start.setValue(1)
        self.ui.reference_count.setValue(1)
        self.ui.reference_m.setValue(1.25)
        self.click("模拟两端并解算")
        self.assertEqual(self.ui.selector.count(), 3, self.ui.log.toPlainText())
        self.assertEqual(self.ui.plot.series_index, 2)
        self.assertEqual(self.ui.plot.points, [(1, 10, 1.5, 1.25), (3, 30, 4.5, 4.25)])
        self.assertIn("标定后距离中位数 2.750 m", self.ui.summary.text())
        for i in (1, 0, 2):
            self.ui.selector.setCurrentIndex(i)
            self.assertEqual(self.ui.plot.series_index, i)
            self.assertFalse(self.ui.grab().isNull())
        solution = self.ui.folder / "solution"
        path = solution / "report.json"
        report, _ = desk.results(solution)
        report["calibration"]["count"] = 2
        path.write_text(desk.json.dumps(report))
        with self.assertRaisesRegex(ValueError, "参考段"):
            desk.results(solution)
        self.ui.reference_count.setValue(2)
        self.click("离线解算")
        self.assertIn("缺窗", self.ui.log.toPlainText())
        self.assertEqual(self.ui.selector.count(), 2)
        self.assertFalse(self.ui.plot.points)
        self.ui.calibrate.click()
        self.click("离线解算")
        self.assertEqual(self.ui.selector.count(), 2)
        self.assertIn("3.000 m", self.ui.summary.text())
        self.assertNotIn("标定后", self.ui.summary.text())

    def test_separate_runs_and_reversed_roles(self):
        self.click("仅基站")
        base = self.ui.base.path()
        self.click("仅终端")
        terminal = self.ui.terminal.path()
        self.assertNotEqual(base.parent, terminal.parent)
        self.click("离线解算")
        self.assertIn("20.000 ns", self.ui.summary.text())
        self.assertIn("3.000 m", self.ui.summary.text())
        out = self.ui.folder / "solution"
        with (out / "windows.csv").open("a") as stream:
            stream.write("1,ok,10,1.5\n")
        with self.assertRaises(ValueError):
            desk.results(out)
        self.ui.base.edit.setText(str(terminal))
        self.ui.terminal.edit.setText(str(base))
        self.click("离线解算")
        self.assertIn("目录角色错误", self.ui.log.toPlainText())
        self.assertFalse(self.ui.plot.points)

    def test_input_validation(self):
        protected = self.root / "history"
        protected.mkdir()
        (protected / "rtt-plan.json").touch()
        self.ui.root.edit.setText(str(protected / "result"))
        self.click("仅基站")
        self.assertFalse((protected / "result").exists())
        self.ui.root.edit.setText(str(self.root))
        self.ui.scene.edit.clear()
        self.click("仅终端")
        self.assertIn("场景", self.ui.log.toPlainText())
        self.ui.base.edit.setText(str(self.root))
        self.ui.terminal.edit.setText(str(self.root))
        self.click("离线解算")
        self.assertIn("不同", self.ui.log.toPlainText())
        self.assertIsNone(self.ui.folder)


if __name__ == "__main__":
    unittest.main()
