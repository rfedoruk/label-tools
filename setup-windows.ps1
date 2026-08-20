# ============================================================================
#  Label + Job-PDF watchers - Windows setup
#  Run in an ADMINISTRATOR PowerShell:
#     right-click Start -> "Terminal (Admin)" -> run this file
#     (if blocked: run  Set-ExecutionPolicy -Scope Process Bypass  first)
#
#  Sets up BOTH pipelines:
#    1. LabelWatcher  - watch_prints.py -> make_labels.py   (Prints -> _4020.pdf)
#    2. JobFormatter  - sync_jobs.py    -> reformat_job.py  (job_print -> formatted PDF)
#
#  It installs Python + all deps (incl. Tesseract OCR), stops the PC from
#  sleeping, and registers two scheduled tasks that start at logon and restart
#  if they die.
# ============================================================================

# ----- EDIT THESE PATHS ----------------------------------------------------
$ToolsDir  = "C:\LabelTools"                 # where the 4 .py scripts live
$PrintsDir = "G:\My Drive\Prints"            # labels folder (job_NNN\NNN_prints.pdf)
$JobsDir   = "G:\My Drive\Mozaik PDF"        # job-pdf folder (contains a job_print\ subfolder)
# --------------------------------------------------------------------------

$ErrorActionPreference = "Stop"
# Keep the window open and show the error if anything fails (so a double-click
# doesn't just flash and vanish).
trap {
    Write-Host "`nERROR: $($_.Exception.Message)" -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}
function Have($n){ [bool](Get-Command $n -ErrorAction SilentlyContinue) }

Write-Host "== 1/6  Checking the scripts are in place ==" -ForegroundColor Cyan
foreach ($f in @("watch_prints.py","make_labels.py","sync_jobs.py","reformat_job.py")) {
    if (-not (Test-Path (Join-Path $ToolsDir $f))) {
        throw "Missing $f in $ToolsDir - copy all four .py files there first."
    }
}
Write-Host "   OK"

Write-Host "== 2/6  Installing Python (if needed) ==" -ForegroundColor Cyan
if (-not (Have python)) {
    winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
}
# refresh PATH in this session
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
python --version

Write-Host "== 3/6  Installing Python packages (pymupdf, pillow) ==" -ForegroundColor Cyan
python -m pip install --upgrade pip
python -m pip install pymupdf pillow
python -c "import fitz, PIL; print('PyMuPDF + Pillow import OK')"

Write-Host "== 4/6  Installing Tesseract OCR (needed by reformat_job.py) ==" -ForegroundColor Cyan
if (-not (Have tesseract)) {
    winget install --id UB-Mannheim.TesseractOCR -e --accept-source-agreements --accept-package-agreements
    # UB-Mannheim installs to Program Files but may not add PATH; do it persistently.
    $tessDir = "C:\Program Files\Tesseract-OCR"
    if (Test-Path (Join-Path $tessDir "tesseract.exe")) {
        $machinePath = [Environment]::GetEnvironmentVariable("Path","Machine")
        if ($machinePath -notlike "*$tessDir*") {
            [Environment]::SetEnvironmentVariable("Path", "$machinePath;$tessDir", "Machine")
        }
        $env:Path += ";$tessDir"
    }
}
tesseract --version | Select-Object -First 1

Write-Host "== 5/6  Power settings: never sleep (screen may still turn off) ==" -ForegroundColor Cyan
powercfg /change standby-timeout-ac 0
powercfg /change standby-timeout-dc 0
powercfg /change hibernate-timeout-ac 0
powercfg /change hibernate-timeout-dc 0
powercfg /change disk-timeout-ac 0
powercfg /change monitor-timeout-ac 10
powercfg /hibernate off
Get-NetAdapter -Physical | ForEach-Object {
    try {
        $pm = Get-NetAdapterPowerManagement -Name $_.Name
        $pm.AllowComputerToTurnOffDevice = 'Disabled'
        $pm | Set-NetAdapterPowerManagement -ErrorAction Stop
    } catch {}
}

Write-Host "== 6/6  Registering the two auto-start scheduled tasks ==" -ForegroundColor Cyan
# Find pythonw.exe (windowless python) so no console window appears.
$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) {
    $pythonw = (Get-ChildItem "$env:LocalAppData\Programs\Python","C:\Program Files\Python*" `
                -Recurse -Filter pythonw.exe -ErrorAction SilentlyContinue |
                Select-Object -First 1).FullName
}
if (-not $pythonw) { throw "Could not find pythonw.exe" }

function Register-Watcher($taskName, $scriptName, $baseDir, $logName) {
    $script = Join-Path $ToolsDir $scriptName
    $log    = Join-Path $ToolsDir $logName
    $argline = "-u `"$script`" --watch --base `"$baseDir`" --interval 5 --settle 8 --log `"$log`""
    $action  = New-ScheduledTaskAction -Execute $pythonw -Argument $argline
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $trigger.Delay = "PT30S"     # wait 30s at logon so Google Drive can mount first
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero)
    # Interactive logon = runs in YOUR session so it can see the G: Google Drive.
    $principal = New-ScheduledTaskPrincipal -UserId "$env:UserName" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Host "   $taskName -> $scriptName  (base: $baseDir, log: $log)"
}

Register-Watcher "LabelWatcher" "watch_prints.py" $PrintsDir "watch.log"
Register-Watcher "JobFormatter" "sync_jobs.py"    $JobsDir   "sync.log"

Start-Sleep -Seconds 3
Write-Host "`nDone. Both watchers registered as scheduled tasks and started." -ForegroundColor Green
Write-Host "  Manage: Task Scheduler -> LabelWatcher / JobFormatter"
Write-Host "  Logs  : $ToolsDir\watch.log  and  $ToolsDir\sync.log"
Read-Host "`nPress Enter to close"
