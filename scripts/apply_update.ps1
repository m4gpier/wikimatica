<#
    Applies a staged update after Wikimatica has shut down.

    The app cannot replace its own files while it is serving, so it writes
    .update-pending.json, spawns this script DETACHED, and exits. This script
    waits for the port to free, hands the actual file swap back to Python
    (updater.py --finish), restarts the app, and puts the old version back if
    the new one never answers.

    WHY THE SWAP IS NOT DONE HERE. Copying and deleting files is the one part
    of this feature that can destroy someone's novel, so it lives in
    wikimatica/updater.py where tests/test_updater.py drives it against a
    fake world on disk. PowerShell holds the sequencing; Python holds the
    decisions. Do not "simplify" this by moving Copy-Item loops in here.

    Run by install.bat --update, or by the app. Not meant to be run by hand.
#>
[CmdletBinding()]
param(
    [int]    $Port       = 8377,
    [int]    $WaitPort   = 60,
    [int]    $WaitStart  = 90,
    [string] $Root       = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'
Set-Location $Root

function Say($m) { Write-Host "[update] $m" }

function Test-AppUp {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -TimeoutSec 5 `
            -UseBasicParsing | Out-Null
        return $true
    } catch {
        # A running app that returns 500 still answers, and answering is the
        # bar. Only a connection failure counts as down.
        return ($_.Exception.Response -ne $null)
    }
}

$python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }

$pending = Join-Path $Root '.update-pending.json'
if (-not (Test-Path $pending)) {
    Say 'There is no pending update to apply.'
    exit 1
}

# --- 1. wait for the old app to let go of the port -----------------------
Say "Waiting for Wikimatica to close (up to $WaitPort seconds)..."
$deadline = (Get-Date).AddSeconds($WaitPort)
while ((Get-Date) -lt $deadline) {
    if (-not (Test-AppUp)) { break }
    Start-Sleep -Seconds 2
}
if (Test-AppUp) {
    Say "Wikimatica is still running on port $Port. Close it and run"
    Say "install.bat --update again. Nothing has been changed."
    exit 1
}

# --- 2. snapshot the database, then swap the files -----------------------
# The code snapshot is taken inside --finish, next to the swap it protects.
# The database is taken here and separately: the new version may migrate the
# schema forward, and old code cannot read a newer schema, so a code rollback
# without the matching database is not a rollback at all.
$plan    = Get-Content $pending -Raw | ConvertFrom-Json
$oldVer  = & $python -c "import wikimatica,sys; sys.stdout.write(wikimatica.__version__)"
$dbFile  = Join-Path $Root 'wikimatica.db'
$dbCopy  = Join-Path $Root "backups\pre-update-$oldVer.db"
if (Test-Path $dbFile) {
    New-Item -ItemType Directory -Force (Join-Path $Root 'backups') | Out-Null
    Copy-Item $dbFile $dbCopy -Force
    Say "Database copied to $dbCopy"
}

Say "Applying version $($plan.version)..."
& $python -m wikimatica.updater --finish
if ($LASTEXITCODE -ne 0) {
    Say 'The swap failed. The install has not been started.'
    exit 1
}

# The newest code zip is the one --finish just wrote.
$codeZip = Get-ChildItem (Join-Path $Root 'backups') -Filter 'code-*.zip' |
           Sort-Object LastWriteTime -Descending | Select-Object -First 1

# --- 3. start it, and see whether it lives -------------------------------
Say 'Starting Wikimatica...'
Start-Process -FilePath (Join-Path $Root 'start.bat') -WorkingDirectory $Root

$deadline = (Get-Date).AddSeconds($WaitStart)
$up = $false
while ((Get-Date) -lt $deadline) {
    if (Test-AppUp) { $up = $true; break }
    Start-Sleep -Seconds 3
}

if ($up) {
    Say "Wikimatica $($plan.version) is running."
    exit 0
}

# --- 4. it never answered: put the old one back --------------------------
# Deliberately narrow. This fires within ~90 seconds of a failed start, so
# what it discards is at most whatever the new version wrote during a boot it
# did not survive. It is NOT an "undo the update tomorrow" button.
Say "The new version did not start within $WaitStart seconds. Rolling back."
if ($codeZip) {
    & $python -c @"
import sys, zipfile, pathlib
root = pathlib.Path(r'$Root')
with zipfile.ZipFile(r'$($codeZip.FullName)') as zf:
    zf.extractall(root)
"@
    Say "Restored the previous code from $($codeZip.Name)"
}
if (Test-Path $dbCopy) {
    Copy-Item $dbCopy $dbFile -Force
    Say 'Restored the database from before the update.'
}
Start-Process -FilePath (Join-Path $Root 'start.bat') -WorkingDirectory $Root
Say 'The previous version has been put back and restarted.'
Say "The update that failed is still in .update-staging if you want to look."
exit 1
