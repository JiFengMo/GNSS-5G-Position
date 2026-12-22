"""Convert a verified receive trial to HDF5, MATLAB or SigMF. No USRP required."""
from __future__ import annotations
import argparse
from dataclasses import asdict
import hashlib
import json
import sys
from pathlib import Path
import shutil

import numpy as np
from recording import Recording, ensure, read_json, save_new, sha256

RESERVE = 50_000_000_000
MAT_BLOCK = 16 * 1024 * 1024  # at most 64 MiB of IQ in each MATLAB Level 5 file
COLUMNS = ["index", "sample", "count", "first_tick", "ticks_per_sample", "lost_before"]


def check_space(path, required):
    ensure(shutil.disk_usage(path).free >= RESERVE + 134217728 + required, "insufficient space above disk reserve")


def out_name(index, suffix):
    return f"iq-{index:06d}.{suffix}"


def vector(segment):
    return [getattr(segment, k) if getattr(segment, k) is not None else -1 for k in COLUMNS]


def hdf5(r, out):
    import h5py
    path = out/"recording.h5"
    with h5py.File(path, "x") as f:
        f.attrs.update(format="sc16_le", layout="sample,iq", rate_hz=r.hz, center_hz=r.center,
                       run_id=r.plan["run_id"], source=r.plan["source"], state=r.manifest["state"],
                       ticks_per_sample=r.tps, full_coverage=r.manifest["full_coverage"])
        segments = f.create_dataset("segments", data=np.asarray([vector(s) for s in r.segments], dtype="<i8"))
        segments.attrs["columns"] = ",".join(COLUMNS)
        segments.attrs["unknown_lost_before"] = -1
        data = f.create_dataset("iq", (r.count, 2), dtype="<i2", chunks=(min(r.count, 262144), 2),
                                fletcher32=True)
        data.attrs["columns"] = "I,Q"
        for s in r.segments:
            for offset, samples in r.chunks(s):
                check_space(out, samples.nbytes)
                data[offset:offset+len(samples)] = samples
        f.flush()
    yield dict(file=path.name, sample=0, count=r.count, layout="sample,iq")


def matlab(r, out):
    from scipy.io import savemat
    index = 0
    for s in r.segments:
        for offset, data in r.chunks(s, MAT_BLOCK):
            check_space(out, data.nbytes)
            path = out/out_name(index, "mat")
            values = dict(iq=data, first_tick=np.int64(s.tick_at(offset)), first_sample=np.int64(offset),
                          ticks_per_sample=np.int64(r.tps), segment=np.int64(s.index),
                          sample_rate_hz=r.hz, center_hz=r.center, source=r.plan["source"],
                          run_id=r.plan["run_id"], state=r.manifest["state"],
                          full_coverage=np.uint8(r.manifest["full_coverage"]))
            with path.open("xb") as f:
                savemat(f, values, format="5", do_compression=False, oned_as="column")
            index += 1
            yield dict(file=path.name, sample=offset, count=len(data), segment=s.index,
                       first_tick=s.tick_at(offset), layout="sample,iq")


def sigmf(r, out):
    for s in r.segments:
        path = out/out_name(s.index, "sigmf-data")
        sha = hashlib.sha512()
        with path.open("xb") as f:
            for _, data in r.chunks(s):
                check_space(out, data.nbytes)
                sha.update(data)
                ensure(f.write(memoryview(data).cast("B")) == data.nbytes, "short SigMF write")
        # Device time starts with a local PPS label. It is not UTC.
        meta = {"global": {"core:datatype": "ci16_le", "core:sample_rate": r.hz, "core:version": "1.2.6",
                           "core:sha512": sha.hexdigest(),
                           "core:description": f"ToA Lab {r.plan['source']}, run {r.plan['run_id']}, "
                                               f"continuous segment {s.index}. Device ticks in index.json."},
                "captures": [{"core:sample_start": 0, "core:frequency": r.center}],
                "annotations": []}
        side = path.with_suffix(".sigmf-meta")
        save_new(side, meta)
        yield dict(file=path.name, sample=s.sample, count=s.count, segment=s.index,
                   metadata=side.name, first_tick=s.first_tick)


def readback(r, out, fmt, entries):
    """Read converted samples from disk, compare to the original volume SHA-256s."""
    part = pos = 0
    current = hashlib.sha256()

    def feed(data):
        nonlocal part, pos, current
        ensure(data.shape[1:] == (2,) and data.dtype == np.dtype("<i2"), "incorrect IQ array")
        data = np.ascontiguousarray(data)
        start = 0
        while start < len(data):
            ensure(part < len(r.parts), "extra samples")
            n = min(r.starts[part+1] - pos, len(data)-start)
            current.update(data[start:start+n])
            start += n
            pos += n
            if pos == r.starts[part+1]:
                ensure(current.hexdigest() == r.manifest["parts"][part]["sha256"], "IQ round trip failed")
                current = hashlib.sha256()
                part += 1

    for entry in entries:
        path = out/entry["file"]
        ensure(pos == entry["sample"], "nonconsecutive export")
        if fmt == "hdf5":
            import h5py
            with h5py.File(path, "r") as f:
                ensure(f["iq"].shape == (r.count, 2) and f.attrs["rate_hz"] == r.hz and
                       f.attrs["center_hz"] == r.center and
                       f["segments"][:].tolist() == [vector(s) for s in r.segments], "HDF5 timeline mismatch")
                for j in range(0, r.count, 1048576):
                    feed(f["iq"][j:j+1048576])
        elif fmt == "matlab":
            from scipy.io import loadmat
            m = loadmat(path)
            for k, v in (("first_tick", entry["first_tick"]), ("first_sample", pos), ("segment", entry["segment"]),
                         ("ticks_per_sample", r.tps), ("sample_rate_hz", r.hz), ("center_hz", r.center)):
                ensure(m[k].item() == v, f"MATLAB {k} mismatch")
            feed(m["iq"])
        elif fmt == "sigmf":
            meta = read_json(out/entry["metadata"])
            ensure(meta["global"]["core:datatype"] == "ci16_le" and
                   meta["global"]["core:sample_rate"] == r.hz and meta["captures"] ==
                   [{"core:sample_start": 0, "core:frequency": r.center}], "SigMF metadata mismatch")
            sha = hashlib.sha512()
            with path.open("rb") as f:
                while buf := f.read(4194304):
                    sha.update(buf)
                    feed(np.frombuffer(buf, dtype="<i2").reshape(-1, 2))
            ensure(meta["global"]["core:sha512"] == sha.hexdigest(), "SigMF digest mismatch")
        ensure(pos == entry["sample"] + entry["count"], "export size mismatch")
        entry["sha256"] = sha256(path)
        if "metadata" in entry:
            entry["metadata_sha256"] = sha256(out/entry["metadata"])
    ensure(part == len(r.parts) and pos == r.count, "missing converted samples")


FORMATS = {"hdf5": hdf5, "matlab": matlab, "sigmf": sigmf}


def convert(r, output, fmt, progress=None):
    ensure(fmt in FORMATS, "unknown format")
    out = Path(output).resolve()
    ensure(not out.is_relative_to(r.path), "choose an output outside the original recording")
    out.parent.mkdir(parents=True, exist_ok=True)
    check_space(out.parent, 4*r.count + 16384*len(r.segments))
    out.mkdir()
    try:
        if progress:
            progress("writing")
        entries = list(FORMATS[fmt](r, out))
        if progress:
            progress("checking_export")
        readback(r, out, fmt, entries)
        r.assert_unchanged()
        index = dict(schema="toa-lab-export/v1", format=fmt, run_id=r.plan["run_id"],
                     link_id=r.plan["link_id"], source=r.plan["source"], profile=r.template["id"],
                     capture_sha256=r.manifest_digest, state=r.manifest["state"],
                     full_coverage=r.manifest["full_coverage"], samples=r.count, index_origin=0,
                     first_tick_units="device_master_ticks", sample_rate_hz=r.hz, center_hz=r.center,
                     master_clock_hz=r.manifest["readback"]["master_clock_hz"],
                     known_lost_samples=int(r.manifest["known_lost_samples"]),
                     unknown_gap_count=r.manifest["unknown_gap_count"],
                     trailing_discontinuity=r.manifest["trailing_discontinuity"],
                     segments=[asdict(s) for s in r.segments], entries=entries,
                     checked_against_all_volume_hashes=True)
        save_new(out/"index.json", index)
        return index
    except Exception as e:
        save_new(out/"failed.json", {"type": type(e).__name__, "error": str(e)})
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trial", type=Path, help="Directory with capture.json and all IQ volumes")
    p.add_argument("format", choices=FORMATS)
    p.add_argument("output", type=Path, help="New output directory, outside the original trial")
    p.add_argument("--events", action="store_true", help="Emit newline-delimited JSON progress and result")
    args = p.parse_args()
    def report(stage):
        if args.events:
            print(json.dumps(dict(type="progress",stage=stage)), flush=True)
    report("checking_input")
    try:
        result = convert(Recording(args.trial), args.output, args.format, report)
    except Exception as exc:
        if not args.events:
            raise
        print(json.dumps(dict(type="error",error=str(exc))), flush=True)
        return 2
    info = {key:result[key] for key in ("run_id", "format", "samples", "state",
            "full_coverage", "checked_against_all_volume_hashes")}
    if args.events:
        info["type"] = "converted"
    print(json.dumps(info), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
