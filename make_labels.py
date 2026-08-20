#!/usr/bin/env python3
"""Lay out single-label PDF pages onto label sheets.

Each page of the input PDF holds one 4"x2" label in the top-left corner of a
letter page. This script crops that label and tiles it onto the label
template(s) enabled in FORMATS, writing one output PDF per active format,
skipping any label whose text matches SKIP_WORDS. Labels are fit into each cell
preserving aspect ratio and centered.

Only the 4020 format is active. The avery5444 and ol250 formats are kept below
(commented out) in case they're needed again.

Usage:
    python3 make_labels.py input.pdf
"""
import argparse
import re
import fitz  # PyMuPDF

IN = 72.0  # PDF points per inch

# Skip any label whose text contains one of these as a whole word (case-insensitive).
# "Drw" is shorthand for drawer.
SKIP_WORDS = ["Drawer", "Drw", "Tray"]

# Region of each source page that contains the label, in inches (top-left origin).
SRC_LABEL_BOX_IN = (0.0, 0.0, 4.0, 2.0)

# --- Output formats. Each has a filename suffix, page size, and label cells   ---
# --- in inches (x0, y0, x1, y1), filled left-to-right, top-to-bottom.         ---
# Geometry measured from each vendor's official template.
FORMATS = [
    {
        "suffix": "4020",                # LaserInkjetLabels 4020: letter, 10 labels
        "page": (8.5, 11.0),
        "cells": [
            (0.185, 0.502, 4.185, 2.500), (4.308, 0.502, 8.308, 2.500),
            (0.185, 2.500, 4.185, 4.500), (4.308, 2.500, 8.308, 4.500),
            (0.185, 4.500, 4.185, 6.500), (4.308, 4.500, 8.308, 6.500),
            (0.185, 6.500, 4.185, 8.500), (4.308, 6.500, 8.308, 8.500),
            (0.185, 8.500, 4.185, 10.498), (4.308, 8.500, 8.308, 10.498),
        ],
    },
    # --- Retired formats (no longer used; uncomment to re-enable) --------------
    # {
    #     "suffix": "avery5444",           # Avery 5444: 4x6 sheet, 2 labels
    #     "page": (4.0, 6.0),
    #     "cells": [
    #         (0.25, 0.625, 3.75, 2.625),
    #         (0.25, 3.375, 3.75, 5.375),
    #     ],
    # },
    # {
    #     "suffix": "ol250",              # OnlineLabels OL250: letter, 12 labels (4x1.5)
    #     "page": (8.5, 11.0),
    #     "cells": [
    #         (0.185, 1.007, 4.185, 2.507), (4.359, 1.007, 8.359, 2.507),
    #         (0.185, 2.507, 4.185, 4.007), (4.359, 2.507, 8.359, 4.007),
    #         (0.185, 4.007, 4.185, 5.507), (4.359, 4.007, 8.359, 5.507),
    #         (0.185, 5.507, 4.185, 7.007), (4.359, 5.507, 8.359, 7.007),
    #         (0.185, 7.007, 4.185, 8.507), (4.359, 7.007, 8.359, 8.507),
    #         (0.185, 8.507, 4.185, 10.007), (4.359, 8.507, 8.359, 10.007),
    #     ],
    # },
]


def fit_rect(cell, aspect):
    """Largest rect of given w/h aspect that fits inside cell, centered."""
    x0, y0, x1, y1 = cell
    cw, ch = x1 - x0, y1 - y0
    if cw / ch > aspect:          # cell is wider -> height-limited
        h, w = ch, ch * aspect
    else:                         # cell is taller -> width-limited
        w, h = cw, cw / aspect
    ox, oy = x0 + (cw - w) / 2, y0 + (ch - h) / 2
    return fitz.Rect(ox, oy, ox + w, oy + h)


def render(src, kept, clip, fmt, base):
    """Write one output PDF for a single format; return (out_path, sheet_count)."""
    aspect = clip.width / clip.height
    pw, ph = fmt["page"][0] * IN, fmt["page"][1] * IN
    cells = [fit_rect(tuple(v * IN for v in c), aspect) for c in fmt["cells"]]
    per_sheet = len(cells)

    out = fitz.open()
    page = None
    for slot, i in enumerate(kept):
        if slot % per_sheet == 0:
            page = out.new_page(width=pw, height=ph)
        page.show_pdf_page(cells[slot % per_sheet], src, i, clip=clip)

    out_path = f"{base}_{fmt['suffix']}.pdf"
    out.save(out_path)
    sheets = (len(kept) + per_sheet - 1) // per_sheet if kept else 0
    return out_path, sheets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    args = ap.parse_args()
    base = args.input.rsplit(".", 1)[0]

    src = fitz.open(args.input)
    clip = fitz.Rect(*[v * IN for v in SRC_LABEL_BOX_IN])

    skip_re = re.compile(r"\b(" + "|".join(SKIP_WORDS) + r")\b", re.IGNORECASE)
    kept, skipped = [], []
    for i in range(src.page_count):
        (skipped if skip_re.search(src[i].get_text()) else kept).append(i)

    print(f"{src.page_count} labels: kept {len(kept)}, skipped {len(skipped)} "
          f"({', '.join(SKIP_WORDS)})")
    for fmt in FORMATS:
        out_path, sheets = render(src, kept, clip, fmt, base)
        print(f"  {fmt['suffix']:>10}: {sheets} sheets -> {out_path}")


if __name__ == "__main__":
    main()
