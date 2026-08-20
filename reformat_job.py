#!/usr/bin/env python3
"""Reformat a Mozaik job print PDF into the shop's preferred layout.

Produces one combined PDF:
  1. Slim summary page (job #, customer, hardware color, pull types, room legend)
  2. The plan/elevation drawing pages, with empty wall elevations removed
  3. A trimmed hardware list
  4. A parts/cut list reorganized by part type

Pages are selected by content signature, never by hardcoded index, so jobs with
different numbers of walls/rooms/parts pages work without changes.

Requires: pymupdf (fitz), Pillow (PIL), and the `tesseract` CLI on PATH.
"""

import argparse
import os
import re
import subprocess
import math
import sys
import tempfile
from collections import defaultdict

import fitz  # pymupdf
from PIL import Image

# ---------------------------------------------------------------------------
# Constants / signatures
# ---------------------------------------------------------------------------
HARDWARE_REMOVE = {"Confirmat", "CT Nailer Pilot Hole", "CT System Six"}
ROD_NAME = "CT Oval Rod V2"

# Drawer/tray slides are sold and counted in pairs (2 per box), but Mozaik lists
# the individual count. Hardware whose name starts with one of these is shown in
# pairs (qty and per-location counts halved, label suffixed "(pairs)").
SLIDE_PAIR_PREFIXES = ("Fulterer",)

PART_SECTIONS = [
    ("Ends", ("uend", "fend")),
    ("Adjustable Shelf", ("adjustable",)),
    ("Nailer / Front Toe", ("nailer", "front toe")),
    ("Panels (Bottom / Top / Fixed Shelf)", ("bottom", "top", "fixed")),
    ("Door", ("door",)),
]


def section_for(part_name):
    """Map a raw part name to one of the target sections, or None if unknown."""
    p = part_name.lower()
    # Order matters: adjustable before 'fixed'/'top', nailer/front toe before panels.
    if "uend" in p or "fend" in p:
        return "Ends"
    if "adjustable" in p:
        return "Adjustable Shelf"
    if "nailer" in p or "front toe" in p:
        return "Nailer / Front Toe"
    if "door" in p:
        return "Door"
    if "bottom" in p or "fixed" in p or "top" in p:
        return "Panels (Bottom / Top / Fixed Shelf)"
    return None


# ---------------------------------------------------------------------------
# Fraction helpers
# ---------------------------------------------------------------------------
def normalize_dim(s):
    """Normalize an OCR'd dimension string to 'W N/D' form.

    Handles a missing space between whole and fraction (e.g. '41/16' -> '4 1/16',
    '1315/16' -> '13 15/16').
    """
    s = re.sub(r"\s+", " ", s.strip())
    s = s.replace('"', "").strip()
    if re.match(r"^\d+ \d+/\d+$", s):
        return s
    if re.match(r"^\d+$", s):
        return s
    # A bare "\d+/\d+": either a genuine proper fraction ('15/16') or a merged
    # whole+fraction the OCR ran together ('41/16' -> '4 1/16'). Mozaik fractions
    # are always proper (numerator < denominator), so if left >= denominator it
    # must be a merged whole+fraction; split off the trailing fraction digits.
    m = re.match(r"^(\d+)/(\d+)$", s)
    if m:
        left, den = m.group(1), int(m.group(2))
        if int(left) < den:
            return s  # genuine proper fraction
        for k in (2, 1):
            if len(left) > k and int(left[-k:]) < den:
                return f"{left[:-k]} {int(left[-k:])}/{den}"
        return s
    return s


def dim_value(s):
    """Parse a dimension string like '13 15/16' to a float for sorting."""
    s = s.strip()
    total = 0.0
    m = re.match(r"^(\d+)\s+(\d+)/(\d+)$", s)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3))
    m = re.match(r"^(\d+)/(\d+)$", s)
    if m:
        return int(m.group(1)) / int(m.group(2))
    m = re.match(r"^(\d+)$", s)
    if m:
        return float(m.group(1))
    return total


# ---------------------------------------------------------------------------
# Page classification
# ---------------------------------------------------------------------------
CAB_MARK_RE = re.compile(r"^#\d{1,2}$")
CAB_ROW_RE = re.compile(r"^R\d+C\d+$")
WALL_RE = re.compile(r"Wall\s*#\s*\d")


def is_elevation(page):
    """True if the page is a wall elevation (either export style)."""
    return bool(WALL_RE.search(page.get_text()))


def cabinet_count(page):
    """Count cabinet-number callouts drawn on an elevation (marker style).

    On a populated elevation every cabinet carries a small standalone number
    label drawn with a leading '#' ('#1', '#2', ...). Requiring the '#' avoids
    counting bare dimension numbers (e.g. the '96' wall-height labels) as
    cabinets. Used for exports that have no cabinet table.
    """
    return sum(1 for l in page.get_text().splitlines() if CAB_MARK_RE.match(l.strip()))


def cabinet_table_rows(page):
    """Count rows in the 'Cab# / Name / Width ...' table below an elevation."""
    return sum(1 for l in page.get_text().splitlines() if CAB_ROW_RE.match(l.strip()))


def has_cabinet_table(page):
    return bool(page.search_for("Cab#"))


def table_cut_y(page):
    """Y above which to keep an elevation, dropping the cabinet table below.

    Returns the top of the 'Cab#' header (minus a small margin), or None if the
    page has no such table.
    """
    rects = page.search_for("Cab#")
    if not rects:
        return None
    return min(r.y0 for r in rects) - 6


def has_diagonal_x(page):
    """True if the page contains the big crossed diagonals Mozaik draws on empty walls."""
    diag = 0
    for d in page.get_drawings():
        for it in d["items"]:
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.x - b.x) > 60 and abs(a.y - b.y) > 150:
                    diag += 1
    return diag >= 2


def elevation_is_empty(page, doc_has_tables):
    """True if an elevation has no cabinets on it.

    Decisive signal (per shop rule) when the export is "table style" -- i.e.
    *any* elevation in the document carries a `Cab#` table: every populated wall
    lists its cabinets as `R#C#` rows, so an elevation with **zero** such rows is
    empty. This correctly catches empty walls whose only signal is a rasterized
    "X" (not detectable as vectors).

    For "marker style" exports (no tables anywhere, e.g. job 358), fall back to
    counting `#n` cabinet callouts, with the crossed-diagonal "X" (vector) as a
    final corroborating signal.
    """
    if doc_has_tables:
        return cabinet_table_rows(page) == 0
    return cabinet_count(page) == 0 or has_diagonal_x(page)


def classify_pages(doc):
    """page index -> 'spec'|'hardware'|'parts'|'drawing'|'elevation'|'empty_wall'.

    'elevation' and 'drawing' are both kept in the output; 'elevation' pages
    additionally get their cabinet table cropped off. 'empty_wall' is dropped.
    """
    # Whole-document signal: is this a "table style" export (populated walls show
    # a Cab# table)? Decided once so an empty wall with no table of its own is
    # still judged empty by its zero R#C# rows.
    doc_has_tables = any(
        is_elevation(doc[i]) and has_cabinet_table(doc[i])
        for i in range(doc.page_count)
    )
    kinds = {}
    for i in range(doc.page_count):
        page = doc[i]
        text = page.get_text()
        stripped = text.strip()
        has_img = bool(page.get_images())
        # Spec page: the settings table. Some exports label it "Customer:"; others
        # put the customer in the title and only show "Customer:" on a drawing's
        # title block, so key on "Room Name" plus a settings-table label (which
        # only ever appears on the spec page, never on a drawing or parts page).
        spec_labels = ("Cabinet MatTemp", "Base Door", "Closet Rod", "Drawer Type")
        if "Room Name" in text and (
            "Customer:" in text or any(s in text for s in spec_labels)
        ):
            kinds[i] = "spec"
        elif "Hardware List" in text:
            kinds[i] = "hardware"
        elif has_img and len(stripped) < 40:
            kinds[i] = "parts"
        elif is_elevation(page):
            kinds[i] = "empty_wall" if elevation_is_empty(page, doc_has_tables) else "elevation"
        else:
            kinds[i] = "drawing"
    return kinds


# ---------------------------------------------------------------------------
# Spec table (summary) parsing
# ---------------------------------------------------------------------------
def _spec_rooms(lines):
    """Pull the room rows out of one spec page's text. Each Mozaik spec page
    holds at most ~4 rooms; a long job spreads them over several spec pages."""
    rooms = []
    try:
        start = lines.index("Room Name") + 1
    except ValueError:
        return rooms
    cur = []
    for l in lines[start:]:
        if l == "Base Door":
            break
        if re.match(r"^Room \d+\b", l):
            if cur:
                rooms.append(" ".join(cur))
            cur = [l]
        else:
            # Continuation of a wrapped room name (e.g. "Room 3 Linen" / "Closet").
            cur.append(l)
    if cur:
        rooms.append(" ".join(cur))
    return rooms


def parse_spec(doc, spec_idxs):
    """Parse the spec/summary page(s). `spec_idxs` may be a single index or a
    list; the room legend is merged across every spec page (big jobs split the
    room table over 2+ pages), preserving each room's own number."""
    if isinstance(spec_idxs, int):
        spec_idxs = [spec_idxs]

    job = "JOB"
    customer = ""
    legend = []
    pulls = []
    for spec_idx in spec_idxs:
        lines = [l.strip() for l in doc[spec_idx].get_text().splitlines() if l.strip()]
        if not lines:
            continue
        if job == "JOB":
            job = lines[0]
        if not customer:
            for l in lines:
                if l.startswith("Customer:"):
                    customer = l.split(":", 1)[1].strip()
                    break
        rooms = _spec_rooms(lines)
        for r in rooms:
            m = re.match(r"^Room (\d+)", r)
            code = f"R{m.group(1)}" if m else f"R{len(legend) + 1}"
            name = re.sub(r"^Room \d+\s*", "", r).strip()
            legend.append((code, name))
        # Pull types from the first spec page that lists them.
        if not pulls:
            n = max(len(rooms), 1)
            for label in ("Base Pull", "Wall Pull", "Drawer Pull"):
                if label in lines:
                    i = lines.index(label)
                    for v in lines[i + 1 : i + 1 + n]:
                        if v and v not in pulls:
                            pulls.append(v)
    return {"job": job, "customer": customer, "legend": legend, "pulls": pulls}


# ---------------------------------------------------------------------------
# OCR of parts pages
# ---------------------------------------------------------------------------
def page_image(doc, idx):
    """Return a grayscale PIL image of the largest embedded image on the page."""
    page = doc[idx]
    imgs = page.get_images(full=True)
    if not imgs:
        return None
    # pick the biggest by pixel area
    best = None
    best_area = -1
    for im in imgs:
        xref = im[0]
        pix = fitz.Pixmap(doc, xref)
        area = pix.width * pix.height
        if area > best_area:
            best_area = area
            best = pix
    mode = "RGB" if best.n >= 3 else "L"
    img = Image.frombytes(mode, (best.width, best.height), best.samples)
    return img.convert("L")


def detect_lines(img, axis, frac=0.5, step=4, lo=None, hi=None):
    """Detect grid line positions along an axis ('v' vertical, 'h' horizontal).

    `lo`/`hi` restrict the *perpendicular* span scanned (and the threshold), so a
    short table that fills only part of the page is still detected. For vertical
    lines pass the table's y-range; for horizontal lines pass its x-range.
    """
    w, h = img.size
    px = img.load()
    lines = []
    prev = False
    if axis == "v":
        y0, y1 = (lo if lo is not None else 0), (hi if hi is not None else h)
        span = max(1, (y1 - y0) / step)
        for x in range(w):
            dark = sum(1 for y in range(y0, y1, step) if px[x, y] < 128)
            is_line = dark > frac * span
            if is_line and not prev:
                lines.append(x)
            prev = is_line
    else:
        x0, x1 = (lo if lo is not None else 0), (hi if hi is not None else w)
        span = max(1, (x1 - x0) / step)
        for y in range(h):
            dark = sum(1 for x in range(x0, x1, step) if px[x, y] < 128)
            is_line = dark > frac * span
            if is_line and not prev:
                lines.append(y)
            prev = is_line
    return lines


def ocr_crop(img, box, tmpdir, psm=7):
    crop = img.crop(box)
    # quick emptiness check
    cp = crop.load()
    cw, ch = crop.size
    dark = sum(
        1 for yy in range(0, ch, 2) for xx in range(0, cw, 2) if cp[xx, yy] < 110
    )
    if dark < 5:
        return ""
    path = os.path.join(tmpdir, "_cell.png")
    crop.save(path)
    p = subprocess.run(
        ["tesseract", path, "stdout", "--psm", str(psm)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return p.stdout.decode("utf-8", "ignore").replace("\n", " ").strip()


def parse_parts_pages(doc, parts_idxs, tmpdir):
    """OCR the parts pages; return (data_rows, warnings).

    data_rows: list of dicts {qty, width, length, part}. Checksums validate each
    group's per-type sum against the '(Total)' row.
    """
    data_rows = []
    warnings = []
    hardware_color = None
    qty_re = re.compile(r"\((\d+)\)")

    for pidx in parts_idxs:
        img = page_image(doc, pidx)
        if img is None:
            warnings.append(f"page {pidx+1}: no embedded image")
            continue
        # Horizontal lines span the full width and are robust; detect them first
        # to learn the table's vertical extent, then look for vertical lines only
        # within that band (a short table fills just part of the page, so a
        # full-height vertical scan would miss its column rules).
        hlines = detect_lines(img, "h")
        if hlines:
            vlines = detect_lines(img, "v", lo=hlines[0], hi=hlines[-1])
        else:
            vlines = detect_lines(img, "v")
        if len(vlines) < 5 or len(hlines) < 3:
            warnings.append(
                f"page {pidx+1}: grid detection weak (v={len(vlines)} h={len(hlines)})"
            )
        cols = vlines[:5]
        # Hardware color from the header strip (above the first grid line).
        if hardware_color is None and hlines:
            top = img.crop((0, 0, img.size[0], hlines[0]))
            tpath = os.path.join(tmpdir, "_hdr.png")
            top.save(tpath)
            p = subprocess.run(
                ["tesseract", tpath, "stdout", "--psm", "6"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            htext = p.stdout.decode("utf-8", "ignore")
            m = re.search(r"Hardware Color:\s*([A-Za-z]+)", htext)
            if m:
                hardware_color = m.group(1)

        pad = 6
        running = []  # data rows since last total
        for i in range(len(hlines) - 1):
            y0, y1 = hlines[i] + pad, hlines[i + 1] - pad
            if y1 - y0 < 15 or len(cols) < 5:
                continue
            cells = []
            for j in range(4):
                x0, x1 = cols[j] + pad, cols[j + 1] - pad
                # The Part Name column (j==3) can wrap to two lines
                # ("Adjustable\nShelf"), which --psm 7 (single line) turns to
                # garbage; read it as a block instead.
                psm = 6 if j == 3 else 7
                cells.append(ocr_crop(img, (x0, y0, x1, y1), tmpdir, psm=psm))
            qcell, wcell, lcell, ncell = cells
            ncell = " ".join(ncell.split())
            qm = qty_re.search(qcell) or re.search(r"(\d+)", qcell)
            # Total row: middle columns say Parts / Total
            if "parts" in wcell.lower() and "total" in lcell.lower():
                if qm and running:
                    s = sum(r["qty"] for r in running)
                    tot = int(qm.group(1))
                    if s != tot:
                        gw = running[0]["width"]
                        gl = running[0]["length"]
                        warnings.append(
                            f"page {pidx+1}: group {gl} x {gw} OCR sum {s} != total {tot}"
                        )
                running = []
                continue
            sec = section_for(ncell)
            if sec and qm and (wcell or lcell):
                row = {
                    "qty": int(qm.group(1)),
                    "width": normalize_dim(wcell),
                    "length": normalize_dim(lcell),
                    "part": ncell.strip(),
                }
                data_rows.append(row)
                running.append(row)
    return data_rows, hardware_color, warnings


def _ocr_strip(img, box, tmpdir, psm=6):
    """OCR a full-width band as a block of text (used to locate table titles)."""
    crop = img.crop(box)
    path = os.path.join(tmpdir, "_strip.png")
    crop.save(path)
    p = subprocess.run(
        ["tesseract", path, "stdout", "--psm", str(psm)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return p.stdout.decode("utf-8", "ignore")


def _ocr_header_centers(img, box, tmpdir):
    """OCR a header band with TSV; return {label: absolute_center_x} for the
    drawer columns (qty/height/width/depth) found in it."""
    crop = img.crop(box)
    path = os.path.join(tmpdir, "_dhdr.png")
    crop.save(path)
    p = subprocess.run(
        ["tesseract", path, "stdout", "--psm", "6", "tsv"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    centers = {}
    for line in p.stdout.decode("utf-8", "ignore").splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 12:
            continue
        text = f[11].strip().lower()
        try:
            left, width = int(f[6]), int(f[8])
        except ValueError:
            continue
        cx = box[0] + left + width / 2.0
        for key in ("qty", "height", "width", "depth"):
            if key in text:
                centers[key] = cx
    return centers


def _ocr_height_cell(img, box, tmpdir):
    """OCR the fragile drawer Height cell.

    The cell is mostly whitespace with a small digit ('6' or '10') sitting just
    right of the column's left gridline. That full-height gridline makes a lone
    '6' OCR as noise, so: blank any near-full-height vertical rule, tight-crop to
    the remaining ink, ~6x LANCZOS upscale, white-pad, then OCR single-word with
    a numeric whitelist."""
    x0, y0, x1, y1 = (int(v) for v in box)
    crop = img.crop((x0, y0, x1, y1)).convert("L")
    cw, ch = crop.size
    if cw < 2 or ch < 2:
        return ""
    px = crop.load()
    # Per-column dark-pixel count; a vertical gridline spans most of the height.
    dark_rows = [sum(1 for y in range(ch) if px[x, y] < 128) for x in range(cw)]
    for x in range(cw):
        if dark_rows[x] > 0.85 * ch:  # full-height rule -> erase it
            for y in range(ch):
                px[x, y] = 255
    # Tight bbox around the surviving ink (the digit). getbbox() finds the
    # non-zero region, so map ink -> 255 and background -> 0.
    bbox = crop.point(lambda v: 255 if v < 128 else 0).getbbox()
    if bbox is None:
        return ""
    bx0, by0, bx1, by1 = bbox
    digit = crop.crop((max(0, bx0 - 4), max(0, by0 - 4),
                       min(cw, bx1 + 4), min(ch, by1 + 4)))
    dw, dh = digit.size
    big = digit.resize((dw * 6, dh * 6), Image.LANCZOS)
    pad = 30
    canvas = Image.new("L", (big.size[0] + 2 * pad, big.size[1] + 2 * pad), 255)
    canvas.paste(big, (pad, pad))
    path = os.path.join(tmpdir, "_dh.png")
    canvas.save(path)
    p = subprocess.run(
        ["tesseract", path, "stdout", "--psm", "8",
         "-c", "tessedit_char_whitelist=0123456789 /"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return p.stdout.decode("utf-8", "ignore").replace("\n", " ").strip()


DRAWER_ORDER = ["qty", "height", "width", "depth"]


def _drawer_header_band(img, hlines, tmpdir):
    """Index of the band that is the drawer table header, or None.

    Keyed on Height + Width + Depth appearing together: the main parts table has
    no Height/Depth columns, so this uniquely identifies the drawer header even
    when its 'Drawer List' title sits on the previous page."""
    W = img.size[0]
    for i in range(len(hlines) - 1):
        if hlines[i + 1] - hlines[i] < 20:
            continue
        txt = _ocr_strip(img, (0, hlines[i], W, hlines[i + 1]), tmpdir).lower()
        if "height" in txt and "width" in txt and "depth" in txt:
            return i
    return None


def _drawer_columns(img, band, tmpdir, warnings, pidx):
    """4 column x-bands from the header word centers (midpoint splits)."""
    W = img.size[0]
    centers = _ocr_header_centers(img, (0, band[0], W, band[1]), tmpdir)
    if all(k in centers for k in DRAWER_ORDER):
        cs = [centers[k] for k in DRAWER_ORDER]
        bounds = [max(0, cs[0] - (cs[1] - cs[0]) / 2.0)]
        for a, b in zip(cs, cs[1:]):
            bounds.append((a + b) / 2.0)
        bounds.append(min(W, cs[-1] + (cs[-1] - cs[-2]) / 2.0))
    else:
        warnings.append(
            f"page {pidx+1}: drawer header columns unclear; using fallback bands"
        )
        bounds = [300, 512, 983, 1548, min(W, 2394)]
    return {k: (bounds[j], bounds[j + 1]) for j, k in enumerate(DRAWER_ORDER)}


def _drawer_rows(img, hlines, start_i, col, tmpdir):
    """OCR drawer data rows from band `start_i` to the bottom of the table."""
    qty_re = re.compile(r"\((\d+)\)")
    clean = lambda s: re.sub(r"^[^\d]+", "", s.strip())
    out = []
    pad = 4
    for i in range(start_i, len(hlines) - 1):
        y0, y1 = hlines[i] + pad, hlines[i + 1] - pad
        if y1 - y0 < 16:
            continue
        qx, hx, wx, dx = (col[k] for k in DRAWER_ORDER)
        qcell = ocr_crop(img, (qx[0], y0, qx[1], y1), tmpdir, psm=7)
        qm = qty_re.search(qcell) or re.search(r"(\d+)", qcell)
        if not qm:
            continue
        wcell = _ocr_dim_cell(img, (wx[0], y0, wx[1], y1), tmpdir)
        dcell = _ocr_dim_cell(img, (dx[0], y0, dx[1], y1), tmpdir)
        hcell = _ocr_height_cell(img, (hx[0], y0, hx[1], y1), tmpdir)
        # Wide cells can pick up the left column gridline as a leading '|';
        # drop any non-digit prefix before normalizing.
        out.append(
            {
                "qty": int(qm.group(1)),
                "height": normalize_dim(clean(hcell)),
                "width": normalize_dim(clean(wcell)),
                "depth": normalize_dim(clean(dcell)),
            }
        )
    return out


def _ocr_dim_cell(img, box, tmpdir):
    """OCR a drawer Width/Depth cell. Like the Height cell, the column's left
    gridline sits inside the wide crop; tesseract reads that full-height rule as
    a stray '1' ('18' -> '118', '19 3/4' -> '1 19 3/4'). Erase any near-full-
    height vertical rule first, then OCR the dimension with a numeric whitelist."""
    x0, y0, x1, y1 = (int(v) for v in box)
    crop = img.crop((x0, y0, x1, y1)).convert("L")
    cw, ch = crop.size
    if cw < 2 or ch < 2:
        return ""
    px = crop.load()
    dark_rows = [sum(1 for y in range(ch) if px[x, y] < 128) for x in range(cw)]
    for x in range(cw):
        if dark_rows[x] > 0.85 * ch:
            for y in range(ch):
                px[x, y] = 255
    path = os.path.join(tmpdir, "_dim.png")
    crop.save(path)
    p = subprocess.run(
        ["tesseract", path, "stdout", "--psm", "7",
         "-c", "tessedit_char_whitelist=0123456789 /"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return p.stdout.decode("utf-8", "ignore").replace("\n", " ").strip()


def parse_drawer_list(doc, parts_idxs, tmpdir):
    """Find and OCR the assembled-drawer-box 'Drawer List' table.

    Returns (rows, warnings) with rows = [{qty, height, width, depth}]. The table
    is found by its 'QTY Height Width Depth' header (not its title, which on a
    long job sits at the bottom of the previous page), and is followed across
    page breaks when the rows spill onto the next parts page. Absent in older
    exports (returns []).
    """
    rows = []
    warnings = []
    col = None  # remembered column geometry for a table that spans pages
    for pidx in parts_idxs:
        img = page_image(doc, pidx)
        if img is None:
            continue
        hlines = detect_lines(img, "h")
        if len(hlines) < 2:
            if col is not None:
                break  # table can't continue onto a page with no grid
            continue
        hdr_i = _drawer_header_band(img, hlines, tmpdir)
        if hdr_i is not None:
            col = _drawer_columns(img, (hlines[hdr_i], hlines[hdr_i + 1]),
                                  tmpdir, warnings, pidx)
            rows.extend(_drawer_rows(img, hlines, hdr_i + 1, col, tmpdir))
        elif col is not None:
            # Header was on an earlier page; this page continues the data rows
            # from the top. Stop once a page yields no drawer rows.
            more = _drawer_rows(img, hlines, 0, col, tmpdir)
            if not more:
                break
            rows.extend(more)
    return rows, warnings


def cutlist_totals(path):
    """Parse <job>_cutlist.pdf text into {(length,width): total} for cross-check."""
    totals = {}
    try:
        doc = fitz.open(path)
    except Exception:
        return totals
    for i in range(doc.page_count):
        lines = [l.strip() for l in doc[i].get_text().splitlines() if l.strip()]
        j = 0
        while j < len(lines):
            l = lines[j]
            # group header like "94 7/16 - 13 15/16"
            if " - " in l and re.search(r"\d", l):
                parts = l.split(" - ")
                if len(parts) == 2:
                    length = normalize_dim(parts[0])
                    width = normalize_dim(parts[1])
                    # find the "(N)\nParts\n(Total)" that follows
                    for k in range(j + 1, min(j + 30, len(lines) - 2)):
                        if lines[k + 1] == "Parts" and lines[k + 2] == "(Total)":
                            m = re.search(r"\((\d+)\)", lines[k])
                            if m:
                                totals[(length, width)] = int(m.group(1))
                            break
            j += 1
    return totals


# ---------------------------------------------------------------------------
# Hardware list parsing / rebuild
# ---------------------------------------------------------------------------
def parse_hardware(doc, hw_idx):
    lines = [l.strip() for l in doc[hw_idx].get_text().splitlines() if l.strip()]

    def is_loc(l):
        # Location/quantity line, e.g. "R2C1(28)" or "2(16), 9(32), 10(32)".
        return bool(re.search(r"\d+\s*\(\d+\)", l))

    header = {"Hardware", "Quan", "Part", "Room# Cab# (Quan)", "Other"}

    def is_name(l):
        return (
            bool(re.search(r"[A-Za-z]", l))
            and not is_loc(l)
            and l not in header
            and not l.startswith("Job:")
            and not l.startswith("Page ")
            and not l.startswith("Closetologi")
            and "Products" not in l
        )

    try:
        i = lines.index("Other") + 1
    except ValueError:
        i = 0
    records = []
    while i < len(lines):
        l = lines[i]
        if l.isdigit() and i + 1 < len(lines) and is_name(lines[i + 1]):
            quan = int(l)
            name = lines[i + 1]
            j = i + 2
            locs = []
            length = None
            while j < len(lines):
                lj = lines[j]
                if lj.isdigit() and j + 1 < len(lines) and is_name(lines[j + 1]):
                    break
                if "Products" in lj or lj.startswith("Page "):
                    break
                if is_loc(lj):
                    locs.append(lj)
                elif re.match(r"^[\d/ ]+$", lj):
                    length = lj.strip()
                j += 1
            records.append(
                {"quan": quan, "name": name, "locs": locs, "length": length}
            )
            i = j
        else:
            i += 1
    return records


def _halve_loc_counts(locs):
    """Halve the (n) counts in location strings so they read as pairs, e.g.
    'R1C2(8), R2C3(6)' -> 'R1C2(4), R2C3(3)'."""
    def half(m):
        return f"({(int(m.group(1)) + 1) // 2})"
    return [re.sub(r"\((\d+)\)", half, l) for l in locs]


# ---------------------------------------------------------------------------
# Stock to cut (closet rods + wall cleats)
# ---------------------------------------------------------------------------
def pack_no_splice(lengths, stock):
    """Number of `stock`-length pieces needed to cut every length, where a single
    piece may NOT be spliced from two stock pieces (so each length must fit in one
    stock piece) but several lengths may be cut from one piece. First-Fit
    Decreasing bin packing -- a safe near-optimal count (never under-orders)."""
    bins = []  # remaining-used per bin
    for x in sorted((v for v in lengths if v > 0), reverse=True):
        for b in range(len(bins)):
            if bins[b] + x <= stock + 1e-9:
                bins[b] += x
                break
        else:
            bins.append(x)
    return len(bins)


def wall_mount_cleat_span(doc):
    """Total wall-cleat span (inches) = sum of the exterior widths of wall-mount
    sections. A section is wall-mount when its Name in the elevation's cabinet
    table starts with 'W' (W1, W4, WM Bridge Top, ...); 'F...' names are floor
    units. The table's Width column is the finished exterior width (it already
    includes the two end panels, i.e. nailer + 1.5"), so it is the cleat span
    directly. Returns 0 for floor-based jobs (no 'W' sections)."""
    is_dim = lambda s: bool(re.match(r"^\d+(\s+\d+/\d+)?$", s))
    cab_re = re.compile(r"^R\d+C\d+$")
    seen = set()
    span = 0.0
    for i in range(doc.page_count):
        lines = [l.strip() for l in doc[i].get_text().splitlines() if l.strip()]
        if "Cab#" not in lines or "Name" not in lines:
            continue
        for j, l in enumerate(lines):
            if not cab_re.match(l) or l in seen:
                continue
            # Columns are Cab# | Name | Width | ... : the name is the line(s)
            # after the Cab#, the width is the first dimension line after it.
            k = j + 1
            name_parts = []
            while k < len(lines) and not is_dim(lines[k]) and not cab_re.match(lines[k]):
                name_parts.append(lines[k])
                k += 1
            if k >= len(lines) or not is_dim(lines[k]):
                continue
            name = " ".join(name_parts)
            if name[:1].upper() == "W":
                span += dim_value(lines[k])
                seen.add(l)
    return span


def rebuild_hardware(records, color):
    out = []
    rod_total = 0
    for r in records:
        if r["name"] in HARDWARE_REMOVE:
            continue
        if r["name"] == ROD_NAME:
            rod_total += r["quan"]
            out.append(
                {
                    "quan": r["quan"],
                    "name": f"Closet Rod ({color})",
                    "locs": r["locs"],
                    "length": r["length"],
                }
            )
        elif r["name"].startswith(SLIDE_PAIR_PREFIXES):
            # Slides come 2 per box; show pairs (round up so an odd count still
            # orders a whole pair).
            out.append(
                {
                    "quan": (r["quan"] + 1) // 2,
                    "name": f'{r["name"]} (pairs)',
                    "locs": _halve_loc_counts(r["locs"]),
                    "length": r["length"],
                }
            )
        else:
            out.append(r)
    if rod_total:
        out.append(
            {
                "quan": rod_total * 2,
                "name": f"Closet Rod Holder ({color})",
                "locs": [],
                "length": None,
            }
        )
    return out, rod_total


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
PAGE_W, PAGE_H = 612, 792
MARGIN = 48
CONTENT_W = PAGE_W - 2 * MARGIN

# Palette (print-friendly: dark ink, light fills that photocopy cleanly)
INK = (0.10, 0.12, 0.15)
ACCENT = (0.16, 0.24, 0.38)
HEADER_FILL = (0.85, 0.88, 0.93)
STRIPE_FILL = (0.95, 0.96, 0.98)
GRID = (0.55, 0.58, 0.62)
ROW_H = 24


class Renderer:
    def __init__(self, doc):
        self.doc = doc
        self.page = None
        self.y = 0

    def new_page(self):
        self.page = self.doc.new_page(width=PAGE_W, height=PAGE_H)
        self.y = MARGIN
        return self.page

    def ensure(self, needed):
        """Make sure `needed` px fit; start a new page if not. Returns True if it broke."""
        if self.page is None or self.y + needed > PAGE_H - MARGIN:
            self.new_page()
            return True
        return False

    # -- text blocks -------------------------------------------------------
    def title(self, s, size=22):
        self.ensure(size + 16)
        self.page.insert_text(
            (MARGIN, self.y + size), s, fontsize=size, fontname="hebo", color=INK
        )
        self.y += size + 12

    def line_text(self, s, size=12, bold=False, gap=None, color=INK):
        self.ensure(size + 8)
        font = "hebo" if bold else "helv"
        self.page.insert_text(
            (MARGIN, self.y + size), s, fontsize=size, fontname=font, color=color
        )
        self.y += gap if gap is not None else size + 8

    def section_bar(self, s, right=None, size=12):
        self.ensure(ROW_H + 6)
        top = self.y
        self.page.draw_rect(
            fitz.Rect(MARGIN, top, MARGIN + CONTENT_W, top + ROW_H),
            fill=ACCENT,
            color=ACCENT,
        )
        baseline = top + size + 4
        # Baseline insert_text always renders (textbox would silently drop a
        # label that is 1px too tall for the bar).
        self.page.insert_text(
            (MARGIN + 8, baseline), s, fontsize=size, fontname="hebo", color=(1, 1, 1)
        )
        if right:
            w = fitz.get_text_length(right, fontname="hebo", fontsize=size - 1)
            self.page.insert_text(
                (MARGIN + CONTENT_W - 10 - w, baseline),
                right,
                fontsize=size - 1,
                fontname="hebo",
                color=(1, 1, 1),
            )
        self.y += ROW_H + 4

    # -- tables ------------------------------------------------------------
    def _cell(self, x, w, val, align=0, bold=False, size=10, color=INK):
        font = "hebo" if bold else "helv"
        self.page.insert_textbox(
            fitz.Rect(MARGIN + x + 4, self.y + 5, MARGIN + x + w - 4, self.y + ROW_H),
            str(val),
            fontsize=size,
            fontname=font,
            color=color,
            align=align,
        )

    def _hline(self):
        self.page.draw_line(
            (MARGIN, self.y), (MARGIN + CONTENT_W, self.y), color=GRID, width=0.5
        )

    def table(self, columns, rows, checkbox=True):
        """columns: list of (label, x, w, align). rows: list of value-lists.

        Draws a checklist table with a header, a leading checkbox column, zebra
        striping and gridlines; repeats the header after a page break.
        """

        def header():
            top = self.y
            self.page.draw_rect(
                fitz.Rect(MARGIN, top, MARGIN + CONTENT_W, top + ROW_H),
                fill=HEADER_FILL,
                color=GRID,
                width=0.6,
            )
            if checkbox:
                self._cell(0, 30, "Done", align=1, bold=True, size=9)
            for (label, x, w, align) in columns:
                self._cell(x, w, label, align=align, bold=True)
            self.y += ROW_H

        self.ensure(ROW_H * 2)
        header()
        for idx, vals in enumerate(rows):
            if self.ensure(ROW_H):
                header()
            top = self.y
            if idx % 2:
                self.page.draw_rect(
                    fitz.Rect(MARGIN, top, MARGIN + CONTENT_W, top + ROW_H),
                    fill=STRIPE_FILL,
                    color=None,
                )
            if checkbox:
                self.page.draw_rect(
                    fitz.Rect(MARGIN + 9, top + 6, MARGIN + 9 + 12, top + 18),
                    color=(0.3, 0.3, 0.3),
                    width=0.9,
                )
            for (label, x, w, align), val in zip(columns, vals):
                self._cell(x, w, val, align=align)
            self._hline()
            self.y += ROW_H
        # outer border around the whole table body's last edge already drawn
        self.y += 8


def render_summary(rend, spec, color):
    rend.new_page()
    rend.title(spec["job"], size=24)
    rend.y += 4
    rend.line_text(f"Customer:  {spec['customer']}", size=13, gap=22)
    rend.line_text(f"Hardware Color:  {color}", size=13, gap=22)
    pulls = ", ".join(spec["pulls"]) if spec["pulls"] else "-"
    rend.line_text(f"Pulls:  {pulls}", size=13, gap=28)
    rend.section_bar("Room Legend")
    cols = [("Code", 0, 70, 0), ("Room", 70, CONTENT_W - 70, 0)]
    rows = [[code, name] for code, name in spec["legend"]]
    rend.table(cols, rows, checkbox=False)


def render_hardware(rend, records):
    rend.new_page()
    rend.title("Hardware List", size=20)
    rend.y += 2
    cols = [
        ("Qty", 30, 46, 1),
        ("Hardware", 76, 224, 0),
        ("Length / Locations", 300, CONTENT_W - 300, 0),
    ]
    rows = []
    for r in records:
        details = ""
        if r["length"]:
            details = f'{r["length"]}"  '
        locs = ", ".join(x for x in r["locs"] if x and x.strip())
        details = (details + locs).strip()
        if len(details) > 64:
            details = details[:61] + "..."
        rows.append([r["quan"], r["name"], details])
    rend.table(cols, rows, checkbox=True)


def render_stock(rend, rod_stock, cleat_stock, cleat_span):
    """Append a 'Stock to Cut' block to the hardware page: how many 96in closet
    rods and 95in wall cleats to buy."""
    rend.y += 6
    rend.section_bar("Stock to Cut")
    cols = [
        ("Qty", 30, 46, 1),
        ("Material", 76, 224, 0),
        ("Notes", 300, CONTENT_W - 300, 0),
    ]
    rows = [[rod_stock, 'Closet Rod (96" sticks)',
             "no splicing; several rods cut per stick"]]
    if cleat_stock:
        rows.append([
            cleat_stock, 'Wall Cleat (95" sticks)',
            f'{int(round(cleat_span))}" total span; pieced end-to-end',
        ])
    rend.table(cols, rows, checkbox=True)


def render_parts(rend, data_rows):
    rend.new_page()
    rend.title("Parts List (by type)", size=20)
    rend.y += 2

    # aggregate: section -> {(width,length): qty}
    agg = defaultdict(lambda: defaultdict(int))
    for r in data_rows:
        sec = section_for(r["part"]) or "Other"
        agg[sec][(r["width"], r["length"])] += r["qty"]

    order = [s[0] for s in PART_SECTIONS] + ["Other"]
    cols = [
        ("Qty", 30, 60, 1),
        ("Width", 90, (CONTENT_W - 90) // 2, 1),
        ("Length", 90 + (CONTENT_W - 90) // 2, (CONTENT_W - 90) // 2, 1),
    ]
    for sec in order:
        if sec not in agg:
            continue
        sizes = agg[sec]
        sec_total = sum(sizes.values())
        rend.ensure(ROW_H * 3)
        rend.section_bar(sec, right=f"total {sec_total}")
        rows = [
            [q, w, l]
            for (w, l), q in sorted(
                sizes.items(),
                key=lambda kv: (-dim_value(kv[0][1]), -dim_value(kv[0][0])),
            )
        ]
        rend.table(cols, rows, checkbox=True)


def render_drawers(rend, drawer_rows):
    """Render the assembled-drawer-box list (Qty / Height / Width / Depth).

    One row per unique H x W x D (summed qty), largest first. Skipped entirely
    when the export has no Drawer List table.
    """
    if not drawer_rows:
        return
    rend.new_page()
    rend.title("Drawer List", size=20)
    rend.y += 2

    agg = defaultdict(int)
    for r in drawer_rows:
        agg[(r["height"], r["width"], r["depth"])] += r["qty"]

    rend.section_bar("Assembled Drawer Boxes", right=f"total {sum(agg.values())}")
    third = (CONTENT_W - 80) // 3
    cols = [
        ("Qty", 30, 50, 1),
        ("Height", 80, third, 1),
        ("Width", 80 + third, third, 1),
        ("Depth", 80 + 2 * third, CONTENT_W - 80 - 2 * third, 1),
    ]
    rows = [
        [q, h, w, d]
        for (h, w, d), q in sorted(
            agg.items(),
            key=lambda kv: (
                -dim_value(kv[0][0]),
                -dim_value(kv[0][1]),
                -dim_value(kv[0][2]),
            ),
        )
    ]
    rend.table(cols, rows, checkbox=True)


# ---------------------------------------------------------------------------
# Drawing pages (rendered large / full width)
# ---------------------------------------------------------------------------
# Landscape letter, so portrait elevations and landscape plans both get the
# full page width. The source drawing is scaled to fit (aspect preserved).
LAND_W, LAND_H = 792, 612
DRAW_MARGIN = 16
CAP_BAND = 26  # reserved strip at top for the caption


def drawing_clip(page, cut):
    """Tight bounding box around the actual drawing (and its dimension labels).

    Built from the vector drawing rects above `cut` (the cabinet-table line, if
    any), then expanded to include dimension words that sit near the drawing.
    This excludes the title block (plan pages) and the page footer / cabinet
    table (elevations), so the drawing itself fills the output page.
    """
    pr = page.rect
    ymax = cut if cut is not None else pr.height
    # The Closetologi sheet template puts a title block on the right of plan
    # pages; its label column ("Project No:", "Sheet No:", ...) is a reliable
    # anchor for the block's left edge. Cap the clip just left of it so the
    # drawing (not the title block) fills the output width.
    xmax = pr.width
    for anchor in ("Project No:", "Sheet No:", "Revision:", "Sheet Title:"):
        for r in page.search_for(anchor):
            if r.x0 > pr.width * 0.55:
                xmax = min(xmax, r.x0 - 8)
    # Bounding box of the *visible* vector paths -- the drawing itself. Mozaik
    # pages carry invisible/white helper rects far wider than the drawing;
    # counting those makes the clip too wide and the drawing renders small.
    outer = fitz.Rect(0, 0, xmax, ymax)
    vbox = None
    for d in page.get_drawings():
        stroke = d.get("color")
        fill = d.get("fill")
        visible = stroke is not None or (fill is not None and min(fill) < 0.92)
        if not visible:
            continue
        if d["rect"].width < 2 or d["rect"].height < 2:
            continue
        r = d["rect"] & outer
        if r.is_empty or r.width < 1 or r.height < 1:
            continue
        vbox = r if vbox is None else (vbox | r)
    if vbox is None:
        return outer

    # Drop header text (wall title / materials line) sitting above the drawing:
    # start the clip below the lowest "... Wall #n" title that is above it.
    # Anchoring on the drawing's own top (rather than a fraction of the page)
    # keeps this right when the cabinet table -- and so `cut` -- sits higher.
    ymin = 0
    for r in page.search_for("Wall #"):
        if r.y1 <= vbox.y0 + 2:
            ymin = max(ymin, r.y1 + 2)
    clip_box = fitz.Rect(0, ymin, xmax, ymax)

    bbox = vbox & clip_box
    if bbox.is_empty:
        bbox = vbox
    # Include dimension labels (text), which sit just outside the cabinet lines
    # and must stay in frame. Header/title-block text is outside clip_box (its
    # x/y were capped above), so it is excluded.
    for w in page.get_text("words"):
        r = fitz.Rect(w[:4]) & clip_box
        if r.is_empty or r.width < 1 or r.height < 1:
            continue
        bbox = bbox | r
    pad = 8
    bbox = fitz.Rect(bbox.x0 - pad, bbox.y0 - pad, bbox.x1 + pad, bbox.y1 + pad)
    return bbox & clip_box


def page_caption(page, kind):
    """A short title for a drawing page, parsed from its text."""
    lines = [l.strip() for l in page.get_text().splitlines() if l.strip()]
    if kind == "elevation":
        for l in lines:
            if re.search(r"Elevation Wall\s*#\s*\d", l):
                return l
        for l in lines:
            if WALL_RE.search(l) and len(l) < 40:
                return l
        return "Wall Elevation"
    room = None
    for l in lines:
        m = re.match(r"^(Room \d+)$", l)
        if m:
            room = m.group(1)
    return f"Plan View - {room}" if room else "Plan View"


def render_drawing_page(out, src, pidx, kind, cut):
    clip = drawing_clip(src[pidx], cut)
    page = out.new_page(width=LAND_W, height=LAND_H)
    cap = page_caption(src[pidx], kind)
    page.insert_text((DRAW_MARGIN, DRAW_MARGIN + 13), cap, fontsize=14,
                     fontname="hebo", color=INK)
    # Available area below the caption band.
    avail = fitz.Rect(DRAW_MARGIN, DRAW_MARGIN + CAP_BAND,
                      LAND_W - DRAW_MARGIN, LAND_H - DRAW_MARGIN)
    cw, ch = clip.width, clip.height
    if cw <= 0 or ch <= 0:
        return
    # Embed the clipped drawing as vectors (crisp + tiny file). show_pdf_page
    # scales the clip to fill `target`, aspect preserved; with a tight clip (just
    # the drawing + its dimension labels) this fills the page. Size target to the
    # clip aspect and center it in avail.
    scale = min(avail.width / cw, avail.height / ch)
    tw, th = cw * scale, ch * scale
    cx = (avail.x0 + avail.x1) / 2.0
    cy = (avail.y0 + avail.y1) / 2.0
    target = fitz.Rect(cx - tw / 2, cy - th / 2, cx + tw / 2, cy + th / 2)
    page.show_pdf_page(target, src, pidx, clip=clip)


def order_drawings_by_room(src, draw_idxs, kinds, legend):
    """Order drawing/elevation pages so each room's plan comes right before that
    room's wall elevations.

    A page's room is found by matching a legend room name against the page text
    (plans carry it in the Sheet Title, elevations in the '(Room)' caption);
    longest name first so 'Coat Closet 2' wins over 'Coat Closet'. Rooms are
    emitted in legend order, plans before elevations. Pages whose room can't be
    determined keep their original order at the end -- so jobs whose drawings
    don't name a room (older exports) are unchanged.
    """
    names = [name for _, name in legend if name]
    by_len = sorted(names, key=len, reverse=True)

    def room_of(i):
        # Collapse whitespace: a plan's Sheet Title wraps the room name across
        # lines ("Linen \nCloset"), which would defeat a raw substring match.
        text = " ".join(src[i].get_text().split())
        for name in by_len:
            if name in text:
                return name
        return None

    plans = {n: [] for n in names}
    elevs = {n: [] for n in names}
    tail = []
    for i in draw_idxs:
        rm = room_of(i)
        if rm is None:
            tail.append(i)
        elif kinds[i] == "drawing":
            plans[rm].append(i)
        else:
            elevs[rm].append(i)

    ordered = []
    for n in names:
        ordered.extend(plans[n])
        ordered.extend(elevs[n])
    # Append anything unmatched (and pages for rooms not in the legend) last,
    # preserving their original order.
    placed = set(ordered)
    ordered.extend(i for i in draw_idxs if i not in placed)
    return ordered


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def process(input_path, output_path, cutlist=None, verbose=True):
    """Reformat one Mozaik job PDF and write it to `output_path`.

    Returns a summary dict. Raises ValueError if the PDF is missing the required
    spec / hardware / parts pages.
    """
    def log(*a):
        if verbose:
            print(*a)

    src = fitz.open(input_path)
    kinds = classify_pages(src)

    spec_idxs = [i for i, k in kinds.items() if k == "spec"]
    spec_idx = spec_idxs[0] if spec_idxs else None
    hw_idx = next((i for i, k in kinds.items() if k == "hardware"), None)
    parts_idxs = [i for i, k in kinds.items() if k == "parts"]
    drawing_idxs = [i for i, k in kinds.items() if k in ("drawing", "elevation")]
    empty_idxs = [i for i, k in kinds.items() if k == "empty_wall"]

    log("Page classification:")
    for i in range(src.page_count):
        log(f"  p{i+1:>2}: {kinds[i]}")
    log(
        f"Summary: spec={spec_idx is not None}, hardware={hw_idx is not None}, "
        f"parts={len(parts_idxs)}, drawings kept={len(drawing_idxs)}, "
        f"empty walls dropped={len(empty_idxs)}"
    )

    if not parts_idxs:
        raise ValueError("no parts-image pages found; cannot build parts list.")
    if hw_idx is None:
        raise ValueError("no hardware list page found.")
    if spec_idx is None:
        raise ValueError("no spec/summary page found.")

    with tempfile.TemporaryDirectory() as tmp:
        data_rows, color, warnings = parse_parts_pages(src, parts_idxs, tmp)
        drawer_rows, dwarn = parse_drawer_list(src, parts_idxs, tmp)
        warnings.extend(dwarn)

    spec = parse_spec(src, spec_idxs)
    if not color:
        # fallback: look for "<Color> Hardware" in a sibling Job_<job>.pdf
        color = find_color_fallback(input_path, spec["job"]) or "Unknown"

    # Cutlist cross-check
    if cutlist and os.path.exists(cutlist):
        ct = cutlist_totals(cutlist)
        agg = defaultdict(int)
        for r in data_rows:
            agg[(r["length"], r["width"])] += r["qty"]
        for key, tot in ct.items():
            if key in agg and agg[key] != tot:
                warnings.append(
                    f"cutlist mismatch {key[0]} x {key[1]}: OCR {agg[key]} != cutlist {tot}"
                )

    hw_records = parse_hardware(src, hw_idx)
    hw_out, rod_total = rebuild_hardware(hw_records, color)

    # Stock to cut: closet rods (96", no splicing -> bin packed) and wall cleats
    # (95", spliceable -> total wall-mount span / 95).
    rod_lengths = []
    for r in hw_records:
        if r["name"] == ROD_NAME and r["length"]:
            rod_lengths += [dim_value(r["length"])] * r["quan"]
    rod_stock = pack_no_splice(rod_lengths, 96.0)
    cleat_span = wall_mount_cleat_span(src)
    cleat_stock = math.ceil(cleat_span / 95.0) if cleat_span else 0

    log(f"\nHardware color: {color}")
    log(f"Closet rods: {rod_total} -> holders: {rod_total*2}")
    log(f"Closet rod stock (96\", no splice): {rod_stock} piece(s)")
    log(f"Wall cleat stock (95\", spliced): {cleat_stock} piece(s) "
        f"({int(round(cleat_span))}\" wall-mount span)")
    log(f"Parts rows OCR'd: {len(data_rows)}")
    if warnings:
        log("\nWARNINGS:")
        for w in warnings:
            log("  ! " + w)
    else:
        log("\nNo checksum warnings.")

    # Build output document
    out = fitz.open()
    rend = Renderer(out)
    render_summary(rend, spec, color)
    # Render each drawing/elevation large (full width) on its own landscape page.
    # Pages are reordered so every room's plan sits right before that room's wall
    # elevations. Empty walls are already dropped; the clip excludes the cabinet
    # table and title block so the drawing itself fills the page.
    drawn = 0
    for i in order_drawings_by_room(src, drawing_idxs, kinds, spec["legend"]):
        cut = table_cut_y(src[i])
        render_drawing_page(out, src, i, kinds[i], cut)
        drawn += 1
    render_hardware(rend, hw_out)
    render_stock(rend, rod_stock, cleat_stock, cleat_span)
    render_parts(rend, data_rows)
    render_drawers(rend, drawer_rows)
    if drawn:
        log(f"Rendered {drawn} drawing/elevation page(s) full width.")
    if drawer_rows:
        log(f"Drawer list: {len(drawer_rows)} size(s), "
            f"{sum(r['qty'] for r in drawer_rows)} drawer(s).")

    out.save(output_path)
    log(f"\nWrote {output_path} ({out.page_count} pages)")
    return {
        "pages": out.page_count,
        "color": color,
        "rods": rod_total,
        "parts_rows": len(data_rows),
        "drawings": drawn,
        "drawers": sum(r["qty"] for r in drawer_rows),
        "rod_stock": rod_stock,
        "cleat_stock": cleat_stock,
        "empty_dropped": len(empty_idxs),
        "warnings": warnings,
    }


def main():
    ap = argparse.ArgumentParser(description="Reformat a Mozaik job print PDF.")
    ap.add_argument("input", help="path to the Mozaik job print PDF")
    ap.add_argument("-o", "--output", help="output PDF path")
    ap.add_argument("--cutlist", help="optional <job>_cutlist.pdf for checksum")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="print per-page classification and OCR details")
    args = ap.parse_args()

    out_path = args.output or os.path.splitext(args.input)[0] + "_formatted.pdf"
    try:
        process(args.input, out_path, cutlist=args.cutlist, verbose=args.verbose)
    except ValueError as e:
        sys.exit(f"ERROR: {e}")


def find_color_fallback(input_path, job):
    """Look for a sibling Job_<job>.pdf containing '<Color> Hardware'."""
    folder = os.path.dirname(os.path.abspath(input_path))
    base = job.replace("JOB_", "").replace("Job_", "").strip()
    candidates = [
        os.path.join(folder, f"Job_{base}.pdf"),
        os.path.join(os.path.dirname(folder), f"Job_{base}.pdf"),
    ]
    for c in candidates:
        if os.path.exists(c):
            try:
                d = fitz.open(c)
                txt = d[0].get_text()
                m = re.search(r"([A-Za-z]+)\s+Hardware", txt)
                if m:
                    return m.group(1)
            except Exception:
                pass
    return None


if __name__ == "__main__":
    main()
