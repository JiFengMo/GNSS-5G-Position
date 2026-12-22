"""Cross-check identity and clock evidence. No SSH, devices or armed commands."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"data"))
from audit import Pair, integer_offset
from recording import read_json
from deliver import plan, create, review


def rejects(action):
    try:
        action()
    except ValueError:
        return
    raise AssertionError("accepted inconsistent measurement files")


def check(pair, capture, out):
    for a, b, c, rate_a, rate_b, expected in (
            (32736000*23-100, 46080000*17, 32736000*23+50, 32736000, 46080000, 6),
            (16000000, 40000000, 17000000, 1000000, 1000000, None),
            (16000000, 40100000, 16000002, 1000000, 1000000, None),
            (16000000, 40000000, 16000002, 1000000, 1000000, -24)):
        assert integer_offset(a,b,c,rate_a,rate_b) == expected
    sessions = []
    for i, profile in enumerate(("prs20","srs40","prs20")):
        job = dict(schema="toa-lab-pair/v1", profile=profile, project="paired evidence", point="A",
                   base=dict(out=str(out),gain_db=10),terminal=dict(out=str(out),gain_db=12),
                   physical=False, duration_s=.22, volume_mib=8, clock_mode="separate")
        path = out/f"job-{i}.json"
        path.write_text(json.dumps(job), encoding="utf-8")
        lines = subprocess.check_output([pair,"--job",path],timeout=20).splitlines()
        res = json.loads(lines[-1])
        args = [Path(res["folder"]),Path(res["base"]["folder"]),Path(res["terminal"]["folder"])]
        doc = Pair(*args,capture).summary()
        assert not doc["whole_seconds_verified"] and not doc["physical"] and doc["full_coverage"]
        assert doc["events"] == (11 if profile == "srs40" else 22) and doc["clock_mode"] == "separate"
        sessions.append(args)
    p, b, t = sessions[0]
    # Export the original, indexed evidence only. Never follow an unrelated
    # analysis tree, saved SSH configuration or extra file inside a trial.
    (p/"job.json").write_text('{"identity_file":"private"}')
    (b/"C").mkdir()
    (b/"C/report.json").write_text("private")
    (t/"placeholder.pem").write_text("private")
    contents,timing = plan(pair=(p,b,t),capture=capture)
    rejects(lambda: create(b/"nested",contents,timing))
    sample = out/"交接"
    digest = create(sample,contents,timing)
    assert review(sample,capture,digest)["sha256"] == digest
    assert not any(f.name in {"job.json","report.json","placeholder.pem"} for f in sample.rglob("*"))
    rejects(lambda: create(sample,contents,timing))
    rejects(lambda: review(sample,capture,"0"*64))
    (sample/"other.txt").write_text("not indexed")
    rejects(lambda: review(sample,capture))
    tx,_ = plan(tx=b,capture=capture)
    single,_ = plan(rx=t,capture=capture)
    assert "tx/tx.csv" in tx.files and "rx/iq-000000.c16" in single.files
    (p/"base.stderr.log").write_text("-----BEGIN PRIVATE KEY-----")
    rejects(lambda: plan(pair=(p,b,t),capture=capture))
    for i in (1,2):
        rejects(lambda: Pair(p,b,sessions[i][2],capture))
        rejects(lambda: Pair(p,sessions[i][1],t,capture))
    # Mutate a temporary synthetic fixture only, never source recordings.
    bad = out/"other"
    bad.mkdir()
    shutil.copyfile(p/"pair-events.jsonl",bad/"pair-events.jsonl")
    for field, val in (("rx_minus_tx_s","1"),("first_rx_tick","42"),("released",False),
                       ("physical",True),("events_sha256","0"*64),("witnesses",[{}])):
        doc = read_json(p/"pair.json")
        doc[field] = val
        (bad/"pair.json").write_text(json.dumps(doc),encoding="utf-8")
        rejects(lambda: Pair(bad,b,t,capture))
    print("Identity, metadata, bracket and clock checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),Path(tmp))
