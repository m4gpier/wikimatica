# Wikimatica bootstrap: make ".venv" exist and work, whatever this machine has.
#
# Called by install.bat (always) and by start.bat (only when no usable Python
# was found). Safe to re-run: each step checks before it acts.
#
#   1. .venv already imports fastapi          -> done
#   2. system Python >= 3.11 (py -3 / python) -> venv + pip install
#   3. no Python at all                       -> download uv.exe (single
#      binary, no admin) and let it fetch a portable CPython + deps
#
# AI backends are deliberately NOT installed here: the first-run wizard
# inside the app walks through those with per-backend guidance.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Say([string]$msg) { Write-Host "  $msg" }
function Fail([string]$msg) {
    Write-Host ""
    Write-Host "  PROBLEM: $msg" -ForegroundColor Red
    Write-Host "  Nothing was broken; run install.bat again after fixing this."
    exit 1
}

$venvPy = Join-Path $root '.venv\Scripts\python.exe'

# ---- 1. an existing, working venv wins immediately -------------------------
if (Test-Path $venvPy) {
    & $venvPy -c "import fastapi" 2>$null
    if ($LASTEXITCODE -eq 0) { Say "Environment already set up."; exit 0 }
    Say "A .venv exists but is broken or incomplete - rebuilding its packages."
}

# ---- 2. a system Python >= 3.11 ---------------------------------------------
function Find-Python {
    foreach ($probe in @(@('py', '-3'), @('python'))) {
        $exe = $probe[0]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        try {
            $v = & @probe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        } catch { continue }
        if ($LASTEXITCODE -ne 0 -or -not $v) { continue }
        $parts = "$v".Trim().Split('.')
        if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)) {
            return $probe
        }
        Say "Found $exe $v - too old (need 3.11+), looking further."
    }
    return $null
}

$sys = Find-Python
if ($sys) {
    Say "Using system Python ($($sys -join ' ')) to build .venv ..."
    if (-not (Test-Path $venvPy)) {
        & @sys -m venv .venv
        if ($LASTEXITCODE -ne 0) { Fail "python -m venv failed (exit $LASTEXITCODE)." }
    }
    Say "Installing packages (fastapi, uvicorn, ...) - first run takes a minute."
    & $venvPy -m pip install --disable-pip-version-check -q -r requirements.txt
    if ($LASTEXITCODE -ne 0) { Fail "pip install failed (exit $LASTEXITCODE). Check your network and retry." }
} else {
    # ---- 3. no Python: uv fetches a portable one (no admin needed) ---------
    Say "No Python 3.11+ found - fetching the uv installer (one ~15 MB file, no admin)."
    $tools = Join-Path $root 'tools'
    New-Item -ItemType Directory -Force $tools | Out-Null
    $uv = Join-Path $tools 'uv.exe'
    if (-not (Test-Path $uv)) {
        $zip = Join-Path $tools 'uv.zip'
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -OutFile $zip `
                'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip'
            Expand-Archive -Path $zip -DestinationPath $tools -Force
            Remove-Item $zip -Force
        } catch { Fail "Could not download uv ($($_.Exception.Message)). Install Python 3.11+ from python.org instead, then re-run install.bat." }
        # The zip may nest uv.exe one folder down depending on release layout.
        if (-not (Test-Path $uv)) {
            $found = Get-ChildItem $tools -Recurse -Filter 'uv.exe' | Select-Object -First 1
            if ($found) { Move-Item $found.FullName $uv -Force }
        }
        if (-not (Test-Path $uv)) { Fail "uv.exe was not in the downloaded archive." }
    }
    Say "Asking uv for a portable Python 3.12 + the packages (cached in %LOCALAPPDATA%\uv)."
    & $uv venv .venv --python 3.12
    if ($LASTEXITCODE -ne 0) { Fail "uv venv failed (exit $LASTEXITCODE)." }
    & $uv pip install --python $venvPy -r requirements.txt
    if ($LASTEXITCODE -ne 0) { Fail "uv pip install failed (exit $LASTEXITCODE)." }
}

# ---- prove it, so start.bat can trust .venv unconditionally -----------------
& $venvPy -c "import fastapi, uvicorn, jinja2, docx, multipart, httpx" 2>$null
if ($LASTEXITCODE -ne 0) { Fail "The environment built but imports still fail - delete .venv and re-run install.bat." }
Say "Environment ready."

# ---- 4. optional shortcut ---------------------------------------------------
if ($env:WIKIMATICA_NO_SHORTCUT -ne '1') {
    $ans = Read-Host "  Put a 'Wikimatica' shortcut on your Desktop? [y/N]"
    if ($ans -match '^[yY]') {
        try {
            $ws = New-Object -ComObject WScript.Shell
            $lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Wikimatica.lnk'))
            $lnk.TargetPath = Join-Path $root 'start.bat'
            $lnk.WorkingDirectory = $root
            $ico = Join-Path $root 'assets\wikimatica.ico'
            if (Test-Path $ico) { $lnk.IconLocation = $ico }
            $lnk.Save()
            Say "Shortcut created."
        } catch { Say "Could not create the shortcut ($($_.Exception.Message)) - skipping." }
    }
}
exit 0
