"""Portable data tools. No device enumeration or radio operations."""
from pathlib import Path
import sys

import audit
import convert
import deliver
import timeline
import receive


def run():
    # Qt and external scripts consume redirected diagnostics and JSON as
    # UTF-8, regardless of the Windows console or ANSI code page.
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(encoding="utf-8",errors="backslashreplace")
    actions = {"convert": convert.main, "audit": audit.main, "timeline": timeline.main,
               "deliver": deliver.main, "receive":receive.main}
    if len(sys.argv) == 1 or sys.argv[1] in ("-h", "--help"):
        print("toa-data {convert,audit,timeline,deliver,receive} --help")
        return 0
    action = sys.argv.pop(1)
    if action not in actions:
        raise SystemExit("expected convert, audit, timeline, deliver or receive")
    sys.argv[0] = "toa-data " + action
    if action != "convert" and getattr(sys, "frozen", False) and "--capture" not in sys.argv:
        cli = "toa-capture.exe" if sys.platform == "win32" else "toa-capture"
        sys.argv.extend(["--capture", str(Path(sys.executable).resolve().parent.parent/cli)])
    return actions[action]()


if __name__ == "__main__":
    sys.exit(run())
