"""End-to-end Qt exercise. No QProcess receives --arm, no SSH is needed."""
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def load(file):
    return json.loads(file.read_bytes())


def main(exe):
    base = exe.resolve().parent
    cli = base / ("toa-capture.exe" if os.name == "nt" else "toa-capture")
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "windows" if os.name == "nt" else "offscreen"
    with tempfile.TemporaryDirectory(prefix="toa-gui-") as tmp:
        out = Path(tmp)
        result = subprocess.run([str(exe), "--smoke-test", str(out)], timeout=135, env=env)
        rec = load(out / "gui-result.json")
        assert result.returncode == 0 and rec["steps"] == 5 and not rec["failure"], rec
        assert rec["warning"] == "完成 · 有削顶"
        assert rec["catalog"] is True
        ids = set()
        markers = set()
        for task, profile, expected_gain in [("terminal", "srs40", 7.50), ("base", "srs40", 22.0),
                                             ("companion", "gnss-b1c", None), ("standalone", "prs20", 20.0),
                                             ("standalone_tx", "srs20", 8.75)]:
            path = Path(rec[task])
            assert path.resolve().is_relative_to(out.resolve())
            p = load(path / "plan.json")
            m = load(path / "capture.json")
            assert p["template"]["id"] == profile and p["source"] == "sim" and not p["physical"]
            assert p["project"] == "GUI 中文项目" and p["distance_m"] == 3.25
            assert p["run_id"] not in ids and m["run_id"] == p["run_id"]
            ids.add(p["run_id"])
            assert m["released"]
            events = [json.loads(r) for r in (path / "events.jsonl").read_bytes().splitlines()]
            marks = [e for e in events if e["type"] == "marker"]
            assert len(marks) == m["marker_count"] == int(task in ("base", "terminal", "companion"))
            if marks:
                mark = marks[0]
                markers.add(mark["id"])
                assert mark["point"] == "沿途测点" and mark["kind"] == "pass" and mark["distance_m"] == 6.75
                assert p["point"] == "首个测点" and mark["link_id"] == p["link_id"] and mark["run_id"] == p["run_id"]
                assert mark["time_basis"] == "simulation_or_replay" and int(mark["after_ns"]) >= int(mark["before_ns"])
                assert int(mark["tick"]) >= 0 and mark["master_clock_hz"] == p["template"]["master_clock_hz"]
            if task != "companion":
                assert m["state"] == "completed" and m["final_gain_db"] == expected_gain
                if m["direction"] == "rx":
                    assert m["full_coverage"] and m["known_lost_samples"] == "0"
            else:
                assert m["state"] == "stopped" and m["continuous"] and int(m["samples"]) > 0
                assert any(e["type"] == "mode" and e.get("mode") == "track" for e in events)
            if task in ("base", "terminal", "standalone_tx"):
                gains = list(csv.DictReader((path / "gain.csv").open(encoding="utf-8")))
                assert any(float(r["actual_db"]) == expected_gain and r["origin"] == "user"
                           and r["status"] == "applied" for r in gains)
            if task == "base":
                assert m["levels"]["clipped_components"] > 0
            subprocess.run([str(cli), "verify", str(path)], check=True, timeout=20)
        assert len(markers) == 1
        converter = base/"data"/("toa-data.exe" if os.name == "nt" else "toa-data")
        if converter.is_file():
            received = Path(rec["received"])
            original = Path(rec["base"])
            saved = load(received/"capture.json")
            assert saved==load(original/"capture.json")
            assert saved["direction"]=="rx" and saved["released"]
            verified, = list(received.parent.glob("verified-*.json"))
            assert load(verified)["pinned_by_controller"] and load(verified)["coverage"]
            for part in saved["parts"]:
                with (received/part["file"]).open("rb") as f:
                    assert hashlib.file_digest(f,"sha256").hexdigest()==part["sha256"]
            index = load(Path(rec["converted"])/"index.json")
            assert index["format"] == "hdf5" and index["checked_against_all_volume_hashes"]
            assert index["run_id"] == load(Path(rec["standalone"])/"plan.json")["run_id"]
            handoff = Path(rec["handoff"])
            source = Path(rec["short_rx"])
            manifest = load(handoff/"handoff.json")
            assert set(manifest["runs"]) == {"rx"}
            assert manifest["runs"]["rx"]["run_id"] == load(source/"plan.json")["run_id"]
            for path,entry in manifest["files"].items():
                assert path.startswith("rx/")
                target = handoff/path
                assert hashlib.sha256(target.read_bytes()).hexdigest() == entry["sha256"]
                assert target.read_bytes() == (source/target.name).read_bytes()
        pair = load(Path(rec["pair"]) / "pair.json")
        assert pair["state"] == "completed" and not pair["physical"] and pair["released"]
        for role in ("base","terminal"):
            assert hashlib.sha256((Path(rec[role])/"capture.json").read_bytes()).hexdigest()==pair[role]["capture_sha256"]
        assert hashlib.sha256((Path(rec["pair"]) / "pair-events.jsonl").read_bytes()).hexdigest() == pair["events_sha256"]
        relations = [load(path) for path in (out / ".control").glob("*/association.json")]
        assert len(relations) == 4 and len({r["link_gnss"] for r in relations}) == 1
        assert len({r["link_5g"] for r in relations}) == 4
        short = load(Path(rec["short_rx"])/"plan.json")
        assert short["duration_s"] == .02 and not short["physical"]
        subprocess.run([str(cli), "verify", rec["short_rx"]], check=True, timeout=20)
        assert not any(r["time_mapping_verified"] for r in relations)
        companions = [load(path) for path in (out / ".control").glob("*/time-link.json")]
        assert {r["link_5g"] for r in companions} == {r["link_5g"] for r in relations}
        for w in companions:
            assert w["basis"] == "simulation" and not w["time_mapping_verified"]
            if w["link_5g"] == short["link_id"]:
                assert len(w["rounds"]) < 3 and w["reason"] and w["gnss_minus_terminal_s"] is None
                continue
            assert w["gnss_minus_terminal_s"] is None and len(w["rounds"]) == 3, w
            for attempt in w["rounds"]:
                assert [r["device"] for r in attempt["samples"]] == ["gnss", "terminal", "gnss"]
            assert len({r["id"] for a in w["rounds"] for r in a["samples"]}) == 9
        for request in (out / ".control").glob("*/request.json"):
            info = load(request)
            assert not info["physical"] and "--arm" not in info["arguments"]
        for extra,name in [(["--settings",str(out/"settings.json")],"loaded"),
                           (["--catalog",str(Path(rec["pair"]).parent)],"inventory")]:
            preview=out/(name+".png")
            subprocess.run([str(exe),"--snapshot",str(preview),*extra],env=env,check=True,timeout=30)
            assert preview.read_bytes()[:8]==b"\x89PNG\r\n\x1a\n"
        print("GUI setup, joint capture, second point, gain and mode, stop and local verification passed")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
