# label-tools

Automation for two PDF pipelines used in the shop. Both watch a folder and
process new PDFs automatically.

## Pipelines

| Task (Windows) | Script | Watches | Output |
|---|---|---|---|
| **LabelWatcher** | `watch_prints.py` → `make_labels.py` | Prints folder (`job_*/*_prints.pdf`) | `*_4020.pdf` (LaserInkjetLabels 4020, 10 labels/sheet) |
| **JobFormatter** | `sync_jobs.py` → `reformat_job.py` | job-PDF folder's `job_print/` | formatted PDF in the parent folder |

`make_labels.py` crops the top-left 4"×2" label from each page and tiles it onto
the 4020 sheet, skipping labels whose text contains `Drawer`, `Drw`, or `Tray`.
`reformat_job.py` re-formats each job export (uses Tesseract OCR).

## Dependencies
- Python 3
- `pymupdf`, `pillow`  (`pip install pymupdf pillow`)
- **Tesseract OCR** (only needed by `reformat_job.py`)

## First-time Windows setup
1. Copy the `.py` files + `setup-windows.ps1` into `C:\LabelTools`.
2. Edit the two paths at the top of `setup-windows.ps1` (`$PrintsDir`, `$JobsDir`).
3. Double-click **`Run Setup.bat`** (or run `setup-windows.ps1` in an Admin PowerShell).

It installs Python + deps + Tesseract, stops the PC from sleeping, and registers
both watchers as scheduled tasks that start at logon and restart on failure.

## Updating the Windows box
When these scripts change here, pull the latest onto the shop PC — no git needed.
In an **Admin** PowerShell:

```powershell
irm https://raw.githubusercontent.com/rfedoruk/label-tools/main/update-windows.ps1 | iex
```

Or, if `update-windows.ps1` is already in `C:\LabelTools`, just run it — it
downloads the latest scripts and restarts both watchers. (GitHub's raw files can
take a couple minutes to reflect a fresh push.)

## Data folders
The `Prints` and job-PDF data folders live in Google Drive (Mirror mode); the
scripts stay local in `C:\LabelTools`. Only the code is in this repo.
