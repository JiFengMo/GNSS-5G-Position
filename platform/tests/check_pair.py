"""Paired simulations only. No SSH and no armed invocation."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import uuid


def check(pair, capture, temp):
    def run(job, success=True, dry=False):
        path = temp / (uuid.uuid4().hex + ".json")
        path.write_text(json.dumps(job),encoding="utf-8")
        args = [str(pair), "--job", str(path)]
        if dry:
            args.append("--plan")
        proc = subprocess.run(args,capture_output=True,timeout=22,encoding="utf-8")
        lines = [json.loads(line) for line in proc.stdout.splitlines()]
        assert bool(lines) and (proc.returncode == 0) == success, (lines[-3:], proc.stderr)
        return lines
    for template in ["prs20","ssb40","srs40"]:
        job = dict(schema="toa-lab-pair/v1",link_id=uuid.uuid4().hex,profile=template,
                   duration_s=.26,physical=False,project="联合演练",point="point 1",volume_mib=12,
                   terminal=dict(gain_db=20, out=str(temp)),
                   base=dict(gain_db=43,out=str(temp)))
        plan = run(job,dry=True)[-1]
        assert plan["device_opened"] is False and "--arm" not in plan["base"]["args"]
        assert not Path(plan["folder"]).exists()
        longer = run(dict(job, duration_s=180, max_tx_s=180), dry=True)[-1]
        tx_side = "terminal" if template.startswith("srs") else "base"
        assert "--max-tx-s" in longer[tx_side]["args"] and not longer["device_opened"]
        for invalid in (0, 179, 180.1, 86401, False):
            assert run(dict(job, duration_s=180, max_tx_s=invalid),False,dry=True)[-1]["type"]=="error"
        # Exercise the *plan parser only* on a Windows terminal controlling
        # remote Linux OAI. No network call, no running hardware command.
        if template=="prs20":
            example=dict(job, physical=True,
                         remote=dict(host="example.invalid",executable="/opt/bench/toa-capture"),
                         terminal=dict(job["terminal"],serial="fixture1"),
                         base=dict(job["base"],serial="fixture2",out="/tmp/bench",
                                   oai_config="/opt/waves/prs20/waveform.json"))
            p=temp/"dry-plan.json"
            p.write_text(json.dumps(example),encoding="utf-8")
            v = json.loads(subprocess.check_output([str(pair),"--plan","--arm","--job",str(p)],timeout=6))
            assert not v["device_opened"] and "--source oai" in v["base"]["args"][-1]
        rows = run(job)
        result = rows[-1]
        assert result["type"]=="pair_result" and result["state"]=="completed" and result["released"]
        folder = Path(result["folder"])
        assert hashlib.sha256((folder/"pair-events.jsonl").read_bytes()).hexdigest()==result["events_sha256"]
        assert result["link_id"]==job["link_id"] and not result["physical"]
        assert result["terminal"]["run_id"]!=result["base"]["run_id"]
        rx = result["rx_role"]
        tx = result["tx_role"]
        assert result[rx]["full_coverage"] and (rx=="base")==template.startswith("srs")
        order = [(r["type"],r.get("side")) for r in rows]
        assert order.index(("receiving",rx)) < order.index(("armed",tx))
        assert order.index(("primed",rx)) < order.index(("armed",tx))
        assert order.index(("tx_drained",tx)) < order.index(("released",tx))
        for peer in (tx, rx):
            assert order.index(("before_release",peer)) < order.index(("released",peer))
            assert order.index(("released",peer)) < order.index(("peer_exit",peer))
            info=next(r for r in rows if r["type"]=="peer_exit" and r["side"]==peer)
            assert info["normal"] and info["exit_code"]==0 and info["released"] and info["got_result"]
        event = next(r for r in rows if r["type"]=="tx_drained")
        assert event["acknowledged"] == event["accepted"] > 0
        gate = next(r for r in rows if r["type"]=="gain_interval")
        assert int(gate["first_tick"]) == int(result["tx_tick"])
        assert int(gate["end_tick_exclusive"]) - int(gate["first_tick"]) == round(.26*result["sample_rate_hz"])
        assert int(result["tx_tick"])-int(result["rx_tick"])==result["sample_rate_hz"]*2//5
        recorded = Path(result[rx]["folder"])
        rows_rx = [json.loads(line) for line in (recorded/"events.jsonl").read_bytes().splitlines()]
        envelope = next(r for r in rows_rx if r["type"]=="simulation_window")
        period = result["sample_rate_hz"]//50
        assert int(envelope["first_sample"]) == period*20
        assert int(envelope["end_sample_exclusive"]) == period*33
        def block(i):
            begin = i*period*4
            end = begin+period*4
            offset = 0
            digest = hashlib.sha256()
            for path in sorted(recorded.glob("iq-*.c16")):
                stop = offset+path.stat().st_size
                lo,hi = max(offset,begin), min(stop,end)
                if lo<hi:
                    with path.open("rb") as f:
                        f.seek(lo-offset)
                        digest.update(f.read(hi-lo))
                offset = stop
            return digest.digest()
        assert block(0)==block(19)==block(33)==block(39)
        assert block(20)==block(32)!=block(0)
        for role in ("base","terminal"):
            p = Path(result[role]["folder"])
            data = json.loads((p/"plan.json").read_text(encoding="utf-8"))
            assert data["link_id"] == job["link_id"]
            subprocess.run([str(capture),"verify",str(p)],capture_output=True,check=True,timeout=12)
        print("paired", template, result["tx_role"], result["state"], flush=True)
        assert run(job,False)[-1]["type"]=="error"
        assert run(dict(job,physical=True),False)[-1]["type"]=="error"
        assert run(dict(job,duration_s=30.02),False)[-1]["type"]=="error"
        assert run(dict(job,profile="gnss-l1"),False)[-1]["type"]=="error"
    # A bad peer must not authorize the valid transmitter.
    root = temp / "blocked"
    root.write_text("not a directory")
    bad = dict(job,link_id=uuid.uuid4().hex,base=dict(out=str(root),gain_db=20))
    rows = run(bad,False)
    assert not any(r["type"]=="armed" for r in rows) and rows[-1]["state"]=="failed"
    assert not (temp/"blocked"/"plan.json").is_file()
    print("interlock passed")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("pair",type=Path)
    p.add_argument("capture",type=Path)
    args=p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(args.pair.resolve(),args.capture.resolve(),Path(tmp))
