#!/usr/bin/env python3
"""Auto-run make_labels on every print PDF dropped anywhere under Prints/.

Walks Prints/ recursively. For each raw label PDF in any subfolder, e.g.

    Prints/job_371/job_371_prints.pdf

it makes sure the layout companions exist (and are newer than the input),
running make_labels.py when any are missing/stale. make_labels writes one
PDF per format defined in FORMAT_SUFFIXES:

    job_371_prints_avery5444.pdf   (Avery 5444)
    job_371_prints_4020.pdf        (LaserInkjetLabels 4020)
    job_371_prints_ol250.pdf       (OnlineLabels OL250)

Those companion outputs are ignored as inputs, so the folder never loops on its
own output.

Run once (default) to reconcile, or pass --watch to keep polling so new prints
dropped into any job folder are laid out automatically.

Usage:
    python3 watch_prints.py                 # one reconcile pass
    python3 watch_prints.py --watch         # keep running, poll every 5s
    python3 watch_prints.py --force         # rebuild every companion
    python3 watch_prints.py --base "/path/to/Prints"
"""

import argparse
import os
import subprocess
import sys
import time
import traceback

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "make_labels.py")
# One companion per output format make_labels writes. Keep in sync with the
# active suffixes in make_labels.FORMATS. Only 4020 is generated now.
FORMAT_SUFFIXES = ["_4020"]  # was: ["_avery5444", "_4020", "_ol250"]
# Retired formats we no longer generate. Still recognized as outputs so any old
# _avery5444/_ol250 files left behind aren't mistakenly re-processed as inputs.
RETIRED_SUFFIXES = ["_avery5444", "_ol250"]
# Folders we never descend into.
SKIP_DIRS = {".claude"}


def default_base():
    """The Prints folder = the folder holding this script."""
    return os.path.dirname(os.path.abspath(__file__))


def is_output(name):
    """True if `name` is one of make_labels's output PDFs (active or retired)."""
    low = name.lower()
    return any(low.endswith(suf + ".pdf") for suf in FORMAT_SUFFIXES + RETIRED_SUFFIXES)


def find_inputs(base):
    """Every raw label PDF under base (recursive), excluding format outputs,
    hidden files, and SKIP_DIRS. Returns absolute paths."""
    inputs = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for f in files:
            if not f.lower().endswith(".pdf") or f.startswith("."):
                continue
            if is_output(f):
                continue
            inputs.append(os.path.join(root, f))
    return sorted(inputs)


def outputs_for(src):
    """All companion paths for a source: same folder, basename + each suffix."""
    d, name = os.path.split(src)
    stem = name.rsplit(".", 1)[0]
    return [os.path.join(d, stem + suf + ".pdf") for suf in FORMAT_SUFFIXES]


def needs_build(src, force):
    """Rebuild if forced, or any companion is missing, or the source is newer
    than any companion."""
    if force:
        return True
    try:
        src_m = os.path.getmtime(src)
    except OSError:
        return False
    for dst in outputs_for(src):
        if not os.path.exists(dst) or src_m > os.path.getmtime(dst):
            return True
    return False


def pdf_complete(src):
    """True if `src` ends with an %%EOF marker, i.e. the PDF write has finished.
    A file still being written won't have its trailer yet, so this keeps the
    watcher waiting until the export is genuinely done (not just briefly idle)."""
    try:
        with open(src, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 2048))
            tail = fh.read()
    except OSError:
        return False
    return b"%%EOF" in tail


def is_ready(src, settle):
    """True if `src` looks fully written: non-empty, ends with %%EOF, and not
    modified within the last `settle` seconds, so an in-progress export/copy is
    never grabbed early. A skipped file is retried on the next pass."""
    try:
        st = os.stat(src)
    except OSError:
        return False
    if st.st_size == 0:
        return False
    if (time.time() - st.st_mtime) < settle:
        return False
    return pdf_complete(src)


def build(src):
    """Run make_labels on src; it writes all format companions itself.
    Returns the script's stdout. Raises on non-zero exit."""
    r = subprocess.run(
        [sys.executable, SCRIPT, src],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "make_labels failed")
    return (r.stdout or "").strip()


def reconcile(base, force=False, verbose=False, settle=8.0, failures=None):
    if not os.path.isdir(base):
        sys.exit(f"ERROR: no Prints folder at {base}")

    built = skipped = failed = waiting = 0
    for src in find_inputs(base):
        rel = os.path.relpath(src, base)
        if not needs_build(src, force):
            skipped += 1
            continue
        if not is_ready(src, settle):
            waiting += 1
            if verbose:
                print(f"[wait] {rel}: still being written, will retry")
            continue
        try:
            mtime = os.path.getmtime(src)
        except OSError:
            continue
        # Don't re-attempt a file that already failed at this exact mtime; retry
        # only once the file changes. Prevents endless failure spam.
        if failures is not None and failures.get(src) == mtime:
            continue
        print(f"[build] {rel}")
        try:
            msg = build(src)
            if failures is not None:
                failures.pop(src, None)
            if msg:
                for line in msg.splitlines():
                    print(f"        {line}")
            else:
                print("        ok")
            built += 1
        except Exception as e:
            failed += 1
            if failures is not None:
                failures[src] = mtime
            print(f"        FAILED: {e}")
            if verbose:
                traceback.print_exc()
    return built, skipped, failed


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--base", default=default_base(),
                    help="the Prints folder (default: folder holding this script)")
    ap.add_argument("--watch", action="store_true",
                    help="keep running and poll for new/changed prints")
    ap.add_argument("--interval", type=float, default=5.0,
                    help="seconds between polls in --watch mode (default 5)")
    ap.add_argument("--force", action="store_true",
                    help="rebuild every companion even if it already exists")
    ap.add_argument("--settle", type=float, default=8.0,
                    help="seconds a PDF must sit unchanged before laying it out "
                         "(guards against grabbing an in-progress export; default 8)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="print waits and full tracebacks")
    ap.add_argument("--log",
                    help="append all output to this file (needed for headless / "
                         "pythonw runs that have no console)")
    args = ap.parse_args()

    if args.log:
        # Line-buffered append so a headless run (e.g. pythonw on Windows) still
        # records progress even though it has no console attached.
        _fh = open(args.log, "a", buffering=1, encoding="utf-8")
        sys.stdout = _fh
        sys.stderr = _fh

    base = os.path.abspath(args.base)
    print(f"Prints folder : {base}")
    print(f"Layout script : {SCRIPT}")
    print(f"Outputs       : <same folder>/<name>{{{','.join(FORMAT_SUFFIXES)}}}.pdf\n")

    if not args.watch:
        b, s, f = reconcile(base, force=args.force, verbose=args.verbose,
                            settle=args.settle, failures={})
        print(f"\nDone. built={b}, up-to-date={s}, failed={f}")
        return

    print("Watching for new/changed prints. Press Ctrl+C to stop.\n")
    force_once = args.force
    failures = {}  # src path -> mtime that failed; persists across passes
    try:
        while True:
            b, s, f = reconcile(base, force=force_once, verbose=args.verbose,
                                settle=args.settle, failures=failures)
            force_once = False
            if b or f:
                print(f"  (built={b}, failed={f}, up-to-date={s})\n")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
