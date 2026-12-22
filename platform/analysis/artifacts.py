"""Private offline tools. Validate each input and write to a fresh, sealed directory."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NR = ROOT/"src/5G/tools"
DATA = HERE.parent/"data"
for path in (DATA, NR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from recording import ensure, read_json, save_new, sha256, no_duplicates


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def safe_out(destination, inputs):
    dest = Path(destination).resolve()
    for item in inputs:
        source = Path(item).resolve(strict=True)
        ensure(source != dest and source not in dest.parents, "keep output separate from inputs")
    # Batch lists may refer to jobs which themselves point to raw inputs.
    # Protect the entire tree before the outer job creates any files.
    for parent in dest.parents:
        if parent.is_dir():
            ensure(not any((parent/name).exists() for name in
                           ("capture.json","pair.json","plan.json","handoff.json","receipt.json")),
                   "keep output outside recordings and sealed results: "+str(parent))
    ensure(not dest.exists(), "output already exists: " + str(dest))
    return dest


def environment():
    return dict(python=sys.version.split()[0], numpy=np.__version__, system=sys.platform,
                byte_order=sys.byteorder)


def code_versions(paths):
    return {x.relative_to(ROOT).as_posix(): sha256(x) for x in paths}


def atomic_line(handle, obj):
    def convert(x):
        if isinstance(x, np.generic):
            return x.item()
        raise TypeError(type(x).__name__)
    handle.write(json.dumps(obj, allow_nan=False, ensure_ascii=False, default=convert,
                            separators=(",", ":"))+"\n")


def lines(path):
    with Path(path).open("rb") as f:
        for line in f:
            yield json.loads(line, object_pairs_hook=no_duplicates)


def bind(path, extra=None):
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    return dict(file=str(path), sha256=sha256(path), size=stat.st_size, **(extra or {}))


def index_files(folder):
    result = {}
    for f in sorted(folder.rglob("*")):
        ensure(not f.is_symlink() and f.resolve().is_relative_to(folder), "unexpected result link")
        if f.is_file() and f != folder/"receipt.json":
            result[f.relative_to(folder).as_posix()] = sha256(f)
    return result


def finish(folder, schema, provenance):
    folder = Path(folder).resolve(strict=True)
    receipt = dict(schema=schema, provenance=provenance, created_utc=utc(), files=index_files(folder))
    save_new(folder/"receipt.json", receipt)
    return sha256(folder/"receipt.json")


def verify(folder, schema, provenance=None, checksum=None):
    folder = Path(folder).resolve(strict=True)
    manifest = folder/"receipt.json"
    ensure(manifest.is_file() and not manifest.is_symlink(), "missing result receipt")
    before = sha256(manifest)
    ensure(checksum is None or before == checksum, "changed receipt hash")
    receipt = read_json(manifest)
    ensure(receipt["schema"] == schema, "different analysis stage")
    if provenance is not None:
        ensure(receipt["provenance"] == provenance, "recording, decoder, settings or code changed")
    ensure(receipt["files"] and index_files(folder) == receipt["files"], "modified analysis files")
    ensure(sha256(manifest) == before, "result changed during verification")
    return before


@contextmanager
def job(folder, request, sources=()):
    dest = safe_out(folder, sources)
    dest.mkdir(parents=True)
    save_new(dest/"request.json", dict(request=request, started_utc=utc(), environment=environment()))
    try:
        yield dest
    except BaseException as exc:
        save_new(dest/"failure.json", dict(failed_utc=utc(), type=type(exc).__name__, reason=str(exc)))
        raise


def add_programs(parser, *names):
    for name in names:
        parser.add_argument("--"+name, type=Path, required=True, help="trusted executable supplied by the operator")


def batch(source, dest, execute, defaults):
    """Resolve data paths relative to the list. A batch cannot select any executable."""
    src = Path(source).resolve(strict=True)
    items = read_json(src)
    ensure(type(items) is list and items, "expected a nonempty array of jobs")
    prepared = []
    for i, item in enumerate(items):
        ensure(isinstance(item, dict) and item.keys() == defaults.keys(),
               f"batch row {i+1} must have exactly: {', '.join(defaults)}")
        ensure(all(isinstance(v, str) and v for v in item.values()), "empty input path")
        prepared.append({k:(src.parent/v).resolve() for k,v in item.items()})
    inputs = [v for d in prepared for v in d.values() if v.exists()]
    failures = unresolved = 0
    with job(dest, dict(batch=bind(src), count=len(prepared)), inputs) as out:
        with (out/"index.jsonl").open("x", encoding="utf-8", newline="\n") as f:
            for i, paths in enumerate(prepared):
                name = f"item-{i+1:05d}"
                try:
                    result = execute(paths, out/name)
                    if "mapping" in result and result["mapping"]["status"]!="resolved":
                        unresolved += 1
                    row = dict(folder=name, ok=True, result=result)
                except InterruptedError as exc:
                    atomic_line(f,dict(folder=name,ok=False,cancelled=True,error=str(exc)))
                    raise
                except Exception as exc:
                    failures += 1
                    row = dict(folder=name, ok=False, error=str(exc), type=type(exc).__name__)
                row["inputs"] = {k:str(v) for k,v in paths.items()}
                atomic_line(f, row)
                f.flush()
                print(json.dumps(row, ensure_ascii=False), flush=True)
        save_new(out/"summary.json", dict(jobs=len(prepared), failures=failures, unresolved=unresolved, ended_utc=utc(),
                                          index_sha256=sha256(out/"index.jsonl")))
    return 2 if failures else 0
