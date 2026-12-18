"""Exercise the public replay from generated IQ through the self-contained HTML."""
import json
from pathlib import Path
import tempfile
import unittest

if __package__:
    from . import replay_demo, replay_view
else:
    import replay_demo
    import replay_view


class DemoChecks(unittest.TestCase):
    def test_synthetic_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"offline"
            replay_demo.demo(out)
            view = replay_view.dataset(out)
            self.assertTrue(view["synthetic"])
            self.assertIsNone(view["pps_ticks"])
            methods = view["methods"]
            self.assertEqual([(m["valid"],m["searched"],len(m["rows"])) for m in methods.values()],
                             [(3,4,6),(4,5,6),(5,6,6)])
            backfill = methods["first-anchor-backfill"]
            self.assertEqual(backfill["delta"]["n"], 3)
            self.assertEqual(backfill["rows"][0]["prediction"], "backfill")
            self.assertIsNone(backfill["rows"][0]["delta_ns"])
            self.assertEqual(backfill["rows"][4]["reason"], "zero_comb_energy")
            html = (out/"index.html").read_text(encoding="utf8")
            self.assertNotIn("/*REPLAYS*/", html)
            self.assertNotIn(str(out), html)
            with self.assertRaises(FileExistsError):
                replay_demo.demo(out)
            path = out/"metrics/first-anchor-backfill/paired-delay.json"
            paired = json.loads(path.read_text(encoding="utf8"))
            paired["windows"][0]["delta_ns"] += 1
            path.write_text(json.dumps(paired), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "paired delay values changed"):
                replay_view.dataset(out)


if __name__ == "__main__":
    unittest.main()
