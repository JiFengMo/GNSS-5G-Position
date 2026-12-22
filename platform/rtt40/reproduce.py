"""Reproduce the example recordings and independent checks in a fresh local folder."""
import argparse
from pathlib import Path
import subprocess
import sys

import numpy as np

from common import check, new_folder, save, sha
from rtt40 import local_path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def inputs():
    tools = ROOT/"src"/"5G"/"tools"
    sources = list(HERE.glob("*.py")) + list((HERE/"scenes").glob("*.json"))
    sources += [tools/f for f in ("nr_bandwidth.py", "prs_one_way.py", "prs20/estimate.py",
                                   "prs20/prs_waveform.py", "srs_ul20/estimate_ul.py", "srs_ul20/ul_profile.py")]
    return {p.relative_to(ROOT).as_posix(): sha(p) for p in sorted(sources)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=local_path)
    p.add_argument("--oai", type=local_path,
                   help="optional archived OAI prs40 waveform.json for reference scenario only")
    args = p.parse_args()
    oai = args.oai.resolve(strict=True) if args.oai else None
    src = inputs()
    root = new_folder(args.out)

    def run(module, *argv):
        subprocess.run([sys.executable, "-B", "-X", "utf8", HERE/module, *argv], cwd=root, check=True)

    for name in ("clean", "yard", "reference"):
        config = HERE/"scenes"/(name+".json")
        for role in ("base", "terminal"):
            opts = ["--oai", oai] if name == "reference" and oai else []
            run("rtt40.py", "simulate", "--role", role, "--scenario", config,
                "--out", root/name/role, *opts)
        ref = ["--reference-start", "50", "--reference-count", "100", "--reference-m", "1"]
        run("rtt40.py", "solve", "--base", root/name/"base", "--terminal", root/name/"terminal",
            "--out", root/name/"solution", *(ref if name == "reference" else []))

    run("verify_examples.py", root, "--out", root/"verified.json")
    check(src == inputs(), "source changed during reproduction")
    save(root/"reproduction.json", dict(schema="toa-rtt40/offline-check-v1", physical=False,
         python=sys.version, numpy=np.__version__, sources=src,
         oai_manifest_sha256=sha(oai) if oai else None,
         reports={name: sha(root/name/"solution"/"rtt-result.json")
                  for name in ("clean", "yard", "reference")}, checks=sha(root/"verified.json")))


if __name__ == "__main__":
    main()
