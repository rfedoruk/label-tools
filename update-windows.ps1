# ============================================================================
#  Pull the latest scripts from GitHub into this folder, then restart the
#  watchers so they run the new code. Run this whenever there's an update.
#  (No git needed - just downloads the raw files.)
# ============================================================================
$ErrorActionPreference = "Stop"
$dest  = "C:\LabelTools"
$base  = "https://raw.githubusercontent.com/rfedoruk/label-tools/main"
$files = "make_labels.py","watch_prints.py","sync_jobs.py","reformat_job.py",
         "setup-windows.ps1","update-windows.ps1"

Write-Host "Downloading latest scripts..." -ForegroundColor Cyan
foreach ($f in $files) {
    Invoke-WebRequest "$base/$f" -OutFile (Join-Path $dest $f) -UseBasicParsing
    Write-Host "  updated $f"
}

Write-Host "Restarting watchers..." -ForegroundColor Cyan
foreach ($t in "LabelWatcher","JobFormatter") {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
        Restart-ScheduledTask -TaskName $t
        Write-Host "  restarted $t"
    }
}
Write-Host "`nDone. (GitHub's raw files can take a couple minutes to reflect a fresh push.)" -ForegroundColor Green
Read-Host "Press Enter to close"
