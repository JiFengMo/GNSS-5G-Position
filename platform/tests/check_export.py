"""Round-trip a deliberately segmented multivolume recording. Simulation only."""
import csv
import os
import json
from pathlib import Path
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"data"))
from recording import Recording, read_json
import numpy as np
import convert
import timeline
import sigmf


def denied(fn, *args):
    try:
        fn(*args)
    except (ValueError, FileExistsError):
        return
    raise AssertionError(f"unexpectedly accepted {fn}")


def test(binary, root):
    tool = Path(__file__).resolve().parents[1]/"data/toa_data.py"
    bad = subprocess.run([sys.executable,"-B",str(tool),"convert","input","未定义格式","output"],
                         capture_output=True,env=dict(os.environ,PYTHONIOENCODING="ascii"),timeout=20)
    assert bad.returncode==2 and "未定义格式" in bad.stderr.decode("utf8")
    cmd = [binary, "run", "--profile", "gnss-l1", "--role", "terminal", "--duration", ".13",
           "--volume-mib", "1", "--drop-at", "650000", "--drop-samples", "321",
           "--out", root, "--fast"]
    result = json.loads(subprocess.check_output(cmd, timeout=20).splitlines()[-1])
    r = Recording(result["folder"])
    assert not r.plan["physical"] and r.count == 2127519
    assert len(r.parts) == 9 and r.tps == 2 and len(r.segments) == 2
    x, y = r.segments
    assert y.lost_before == 321 and y.first_tick - x.end_tick == 642
    assert r.locate(y.first_tick - 4) is None and r.locate(y.first_tick + 1) is None
    assert r.locate(x.end_tick - 2, 2) is None and r.locate(y.first_tick) == (y, y.sample)
    denied(r.read, 649999, 2)
    def marker(tick):
        event = dict(type="marker", id="f"*32, kind="arrive", point="P3", note="", distance_m=None,
                     run_id=r.plan["run_id"], link_id=r.plan["link_id"], tick=str(tick),
                     master_clock_hz=r.rate*r.tps, before_ns="21", after_ns="23",
                     time_basis="simulation_or_replay", requested_utc="", utc="")
        return timeline.marker_rows(r.plan,{"marker_count":1},[event], r)[0]
    assert marker(y.first_tick-1)["position"] == "gap_or_outside"
    assert marker(x.end_tick)["position"] == "gap_or_outside"
    assert marker(y.first_tick+1)["ticks_after_sample"] == 1
    assert marker(y.first_tick)["sample"] == 650000
    assert marker(y.end_tick)["position"] == "gap_or_outside"
    assert marker(x.first_tick)["sample"] == 0
    assert timeline.timeline(rx=r)["mapping_status"] == "not_requested"
    joined = np.concatenate([np.fromfile(f, "<i2").reshape(-1, 2) for f in r.parts])
    assert np.array_equal(r.read(250000, 300000), joined[250000:550000])
    # Force multiple .mat files per segment, as in a long field experiment.
    convert.MAT_BLOCK = 370000
    for fmt in convert.FORMATS:
        dest = root/fmt
        out = convert.convert(r, dest, fmt)
        assert out == read_json(dest/"index.json")
        assert out["known_lost_samples"] == 321 and out["samples"] == len(joined)
        assert out["checked_against_all_volume_hashes"] and not out["full_coverage"]
        denied(convert.convert, r, dest, fmt)
        if fmt == "sigmf":
            assert len(out["entries"]) == 2
            for item in out["entries"]:
                obj = sigmf.sigmffile.fromfile(str(dest/item["metadata"]))
                obj.validate()
                assert obj.sample_count == item["count"] and obj.get_global_field("core:datatype") == "ci16_le"
        if fmt == "matlab":
            assert len(out["entries"]) == 6
    denied(convert.convert, r, r.path/"inside", "hdf5")
    with r.parts[1].open("r+b") as f:
        first = f.read(1)
        f.seek(0)
        f.write(bytes([first[0] ^ 1]))
    denied(Recording, r.path)
    print("9 volumes, 2 segments, non-unit tick, three round trips, hash checks and SigMF validation passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="toa-export-") as tmp:
        test(Path(sys.argv[1]).resolve(), Path(tmp))
