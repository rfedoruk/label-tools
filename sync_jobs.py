#!/usr/bin/env python3
"""Keep the formatted job PDFs in sync with the raw exports.

For every `*.pdf` in   <base>/job_print/   make sure a same-named formatted PDF
exists in the parent folder   <base>/ .  Any input that has no matching output
(or whose output is older than the input) is reformatted with reformat_job.

  <base>/job_print/job_366.pdf   ->   <base>/job_366.pdf

Run once (default) to reconcile, or pass --watch to keep polling so new exports
dropped into job_print are picked up automatically.

Usage:
    python3 sync_jobs.py                 # one reconcile pass
    python3 sync_jobs.py --watch         # keep running, poll every 5s
    python3 sync_jobs.py --force         # rebuild everything
    python3 sync_jobs.py --base "/path/to/Mozaik PDF"
"""

import argparse
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reformat_job  # noqa: E402


def default_base():
    """The 'Mozaik PDF' folder = parent of the folder holding this script."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def needs_build(src, dst, force):
    if force:
        return True
    if not os.path.exists(dst):
        return True
    # Rebuild if the raw export is newer than the formatted output.
    return os.path.getmtime(src) > os.path.getmtime(dst)


def pdf_complete(src):
    """True if `src` ends with an %%EOF marker, i.e. the PDF write has finished.
    A file Mozaik is still writing won't have its trailer yet, so this keeps the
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
    modified within the last `settle` seconds. Mozaik (or a copy/download) writes
    a multi-MB PDF over a short window; without this guard the watcher can grab
    the file at 0 bytes or half-written and fail. A skipped file is retried on
    the next pass."""
    try:
        st = os.stat(src)
    except OSError:
        return False
    if st.st_size == 0:
        return False
    if (time.time() - st.st_mtime) < settle:
        return False
    return pdf_complete(src)


def reconcile(base, force=False, verbose=False, settle=8.0, failures=None):
    job_dir = os.path.join(base, "job_print")
    if not os.path.isdir(job_dir):
        sys.exit(f"ERROR: no job_print folder at {job_dir}")

    inputs = sorted(
        f for f in os.listdir(job_dir)
        if f.lower().endswith(".pdf") and not f.startswith(".")
    )
    built = skipped = failed = waiting = 0
    for name in inputs:
        src = os.path.join(job_dir, name)
        dst = os.path.join(base, name)
        if not needs_build(src, dst, force):
            skipped += 1
            continue
        if not is_ready(src, settle):
            waiting += 1
            if verbose:
                print(f"[wait] {name}: still being written, will retry")
            continue
        try:
            mtime = os.path.getmtime(src)
        except OSError:
            continue
        # Don't re-attempt a file that already failed at this exact mtime; only
        # retry once the export changes. Prevents endless failure spam on a
        # genuinely corrupt PDF (cleared automatically when the file changes).
        if failures is not None and failures.get(src) == mtime:
            continue
        print(f"[build] {name} -> {os.path.relpath(dst, base)}")
        try:
            # Write to a temp name first so a crash never leaves a half PDF.
            tmp = dst + ".part"
            res = reformat_job.process(src, tmp, verbose=verbose)
            os.replace(tmp, dst)
            if failures is not None:
                failures.pop(src, None)
            warn = res.get("warnings") or []
            flag = f"  ({len(warn)} warning(s))" if warn else ""
            print(
                f"        ok: {res['pages']} pages, color={res['color']}, "
                f"rods={res['rods']}, empty walls dropped={res['empty_dropped']}{flag}"
            )
            for w in warn:
                print(f"        ! {w}")
            built += 1
        except Exception as e:
            failed += 1
            if failures is not None:
                failures[src] = mtime
            if os.path.exists(dst + ".part"):
                try:
                    os.remove(dst + ".part")
                except OSError:
                    pass
            print(f"        FAILED: {e}")
            if verbose:
                traceback.print_exc()
    return built, skipped, failed


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=default_base(),
                    help="the 'Mozaik PDF' folder (default: parent of this script)")
    ap.add_argument("--watch", action="store_true",
                    help="keep running and poll for new/changed exports")
    ap.add_argument("--interval", type=float, default=5.0,
                    help="seconds between polls in --watch mode (default 5)")
    ap.add_argument("--force", action="store_true",
                    help="rebuild every job even if an output already exists")
    ap.add_argument("--settle", type=float, default=8.0,
                    help="seconds a PDF must sit unchanged before formatting "
                         "(guards against grabbing an in-progress export; default 8)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="print per-page classification and full tracebacks")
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
    job_dir = os.path.join(base, "job_print")
    print(f"Base folder : {base}")
    print(f"Watching    : {job_dir}")
    print(f"Output to   : {base}\n")

    if not args.watch:
        b, s, f = reconcile(base, force=args.force, verbose=args.verbose,
                            settle=args.settle, failures={})
        print(f"\nDone. built={b}, up-to-date={s}, failed={f}")
        return

    print("Watching for new/changed PDFs. Press Ctrl+C to stop.\n")
    force_once = args.force
    failures = {}  # (src path -> mtime that failed) persists across passes
    try:
        while True:
            b, s, f = reconcile(base, force=force_once, verbose=args.verbose,
                                settle=args.settle, failures=failures)
            force_once = False  # only force on the first pass
            if b or f:
                print(f"  (built={b}, failed={f}, up-to-date={s})\n")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
