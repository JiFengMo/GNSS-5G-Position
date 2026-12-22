"""Test timing arithmetic with invented device labels. No hardware or radio process."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"data"))
from recording import Segment
from timeline import verify_link, time_spans


def rejects(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("invalid timing evidence accepted")


def check():
    for hz in (30720000,46080000):
        for ratio in (2,8):
            m = 32736000
            n = m//ratio
            # A one-second interruption in only one stream must stay a hole.
            c = SimpleNamespace(rate=hz, tps=1, chronological=True,
                                segments=[Segment(0,0,3*hz,17*hz,1,0)])
            g = SimpleNamespace(rate=n, tps=ratio, chronological=True,
                                segments=[Segment(0,0,n,21*m,ratio,0),Segment(1,n,n,23*m,ratio,n)])
            spans = list(time_spans(c,g,4))
            assert len(spans) == 2
            for j,s in enumerate(spans):
                assert s["five_g_rx"]["sample"] == 2*j*hz and s["gnss"]["sample"] == j*n
                assert s["seconds"] == 1 and s["gnss"]["count"] == n
            assert not list(time_spans(c,g,-2))
            c.segments[0] = Segment(0,0,3*hz-1,17*hz+1,1,0)
            spans = list(time_spans(c,g,4))
            assert spans[0]["gnss"]["sample"] == 1 and spans[0]["five_g_rx"]["count"] == hz-1
            assert spans[1]["five_g_rx"]["sample"] == 2*hz-1
            c.chronological = False
            rejects(lambda: list(time_spans(c,g,4)))

        # Exercise physical proof validation on in-memory fixtures only.
        terminal = dict(physical=True, serial="test-a", role="terminal", link_id="a"*32,
                        template=dict(id="prs40" if hz==46080000 else "prs20",master_clock_hz=hz))
        satellite = dict(physical=True, serial="test-b", role="terminal", link_id="b"*32,
                         template=dict(id="gnss-l1",master_clock_hz=m))
        a,b = [],[]
        doc = dict(schema="toa-lab-association/v1", link_5g="a"*32, link_gnss="b"*32,
                   physical=True, gnss_master_hz=m, terminal_master_hz=hz,
                   time_mapping_verified=True, status="consistent", basis="dual_terminal_pps_and_brackets",
                   reason="",rounds=[],unfinished=[],gnss_minus_terminal_s="4")
        for j in range(3):
            samples = []
            for k, (name,tick,log) in enumerate((("gnss",(21+j)*m-50,b),
                                                ("terminal",(17+j)*hz,a),
                                                ("gnss",(21+j)*m+70,b))):
                row = dict(id=f"{3*j+k:032x}",tick=str(tick),before_ns="1",after_ns="2")
                samples.append(dict(row,device=name))
                log.append(dict(row,type="stamp"))
            doc["rounds"].append(dict(samples=samples,offset_s="4",inside=True))
        assert verify_link(doc,terminal,satellite,a,b) == 4
        bad = deepcopy(doc)
        bad["rounds"][1]["samples"][1]["tick"] = "0"
        rejects(lambda: verify_link(bad,terminal,satellite,a,b))
        rejects(lambda: verify_link(doc,terminal,satellite,a,b[:-1]))
        short = dict(doc,time_mapping_verified=False,gnss_minus_terminal_s=None,status="unresolved",
                     reason="stream_ended",rounds=doc["rounds"][:1])
        assert verify_link(short,terminal,satellite,a,b) is None
        rejects(lambda: verify_link(dict(short,time_mapping_verified=True),terminal,satellite,a,b))
        bad = dict(doc,physical=False)
        rejects(lambda: verify_link(bad,dict(terminal,physical=False),dict(satellite,physical=False),a,b))
        bad.update(time_mapping_verified=False,gnss_minus_terminal_s=None)
        assert verify_link(bad,dict(terminal,physical=False),dict(satellite,physical=False),a,b) is None
    print("GNSS clock labels, unequal rates, missing observations and gapped spans passed")


if __name__ == "__main__":
    check()
