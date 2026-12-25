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
$checkEnv = Join-Path $root 'scripts\check_env.py'

# Run a native command whose stderr is NOT an error condition. Under
# $ErrorActionPreference = 'Stop' any stderr from a native exe becomes a
# TERMINATING NativeCommandError - which is how an ordinary "that module is not
# installed" traceback killed this script on 2026-08-29, before it could reach
# its own "rebuild the packages" branch three lines below. Every call here is
# judged by its exit code instead, which is what we actually want to branch on.
# Out-Host, not a bare call: a PowerShell function returns EVERYTHING written to
# the output stream, so `& $cmd` alone makes the command's stdout part of the
# return value and the caller compares an array to 0. Out-Host sends it to the
# console instead, leaving the exit code as the only thing this returns.
function Native([scriptblock]$cmd) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $cmd | Out-Host; return $LASTEXITCODE } finally { $ErrorActionPreference = $prev }
}

# Run a step that downloads. If it fails, run it once more with this
# computer's own certificate store switched on for pip and for uv.
#
# An antivirus or a company proxy that inspects secure traffic signs it with a
# certificate of its own, which Windows trusts and a tool carrying its own
# list does not. pip reads the Windows store by default only from 24.2, and
# the pip that Python 3.11 ships is older: measured 2026-12-25 on a PC with
# such an antivirus, `pip install` failed on Python 3.11 and worked on 3.14.
# uv carries its own list too.
#
# SECOND, NOT FIRST: a pip too old to know the option refuses it outright, and
# on that pip the plain attempt is the one that works.
$systemCerts = $false
function Fetching([scriptblock]$cmd) {
    $code = Native $cmd
    if ($code -ne 0 -and -not $script:systemCerts) {
        Say "That did not get through - trying again with this computer's own certificates."
        $script:systemCerts = $true
        $env:PIP_USE_FEATURE = 'truststore'
        $env:UV_SYSTEM_CERTS = '1'
        $env:UV_NATIVE_TLS = '1'
        $code = Native $cmd
    }
    return $code
}

# ---- 1. an existing, working venv wins immediately -------------------------
if (Test-Path $venvPy) {
    if ((Native { & $venvPy $checkEnv --quiet }) -eq 0) {
        Say "Environment already set up."; exit 0
    }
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
    Say "Installing packages (fastapi, uvicorn, spacy, ...) - first run takes a few minutes."
    $code = Fetching { & $venvPy -m pip install --disable-pip-version-check -q -r requirements.txt }
    if ($code -ne 0) { Fail "pip install failed (exit $code). Check your network and retry." }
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
    # --seed puts pip inside the venv. Without it `spacy download` below has
    # no pip to shell out to, and this path fails where the other one works.
    #
    # ONLY WHERE THERE IS NO ENVIRONMENT. This also runs to REPAIR one (a copy
    # updated by hand has the earlier version's packages), and uv refuses to
    # build over a folder that exists. --clear is for the case that is left:
    # a .venv folder with no Python in it, from an install that was cut short.
    if (-not (Test-Path $venvPy)) {
        $code = Fetching { & $uv venv .venv --python 3.12 --seed --clear }
        # Named, because "exit 2" tells nobody what to do next. The usual
        # cause is a firewall or antivirus that will not let a program it has
        # never seen open a connection, and the way round it is the other
        # branch of this script.
        if ($code -ne 0) { Fail "uv could not fetch Python (exit $code). A firewall or antivirus may be blocking it. Install Python 3.11 or newer from python.org, then run install.bat again." }
    }
    # `pip` by name as well: an environment 0.3.0 built was not seeded, and
    # the language model step needs it.
    $code = Fetching { & $uv pip install --python $venvPy -r requirements.txt pip }
    if ($code -ne 0) { Fail "uv pip install failed (exit $code)." }
}

# ---- Microsoft's Visual C++ runtime -----------------------------------------
# spaCy's compiled parts load msvcp140.dll from Windows. Python brings the C
# half of that runtime and no package here brings the C++ half, so a PC has it
# only once some program has installed it: most have, and a clean one has not.
# Asked before the language model is fetched, because that step is the first
# to load spaCy and would otherwise stop here as "check your network".
# The words and the link come from check_env.py, which gives the same ones to
# an update. Exit code 3 is its "the runtime is missing".
$prev = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$why = & $venvPy $checkEnv --runtime 2>$null
$runtimeCode = $LASTEXITCODE
$ErrorActionPreference = $prev
if ($runtimeCode -eq 3) { Fail (($why | ForEach-Object { "$_" }) -join "`n  ") }

# ---- the English language model --------------------------------------------
# Used to split chapters into numbered sentences (what facts cite) and to derive
# each fact's subject/predicate/object (what duplicate detection compares).
# Guarded, so re-running install.bat does not re-download it.
# find_spec rather than import: it returns None for a missing module instead of
# raising, so an expected miss does not spray a traceback across the install.
$probe = "import importlib.util as u, sys; sys.exit(0 if u.find_spec('en_core_web_sm') else 1)"
if ((Native { & $venvPy -c $probe }) -ne 0) {
    Say "Downloading the English language model (~12 MB, once) ..."
    # language_model.py rather than `spacy download` on its own: that command
    # is refused where an antivirus inspects secure traffic, on machines where
    # pip gets through. The script tries it, then asks pip directly.
    $code = Native { & $venvPy (Join-Path $root 'scripts\language_model.py') }
    if ($code -ne 0) {
        Fail "Could not download the language model (exit $code). Check your network and re-run install.bat."
    }
}

# ---- prove it, so start.bat can trust .venv unconditionally -----------------
# The full form, not --quiet: if something is still missing, name it.
if ((Native { & $venvPy $checkEnv }) -ne 0) {
    Fail "The environment built but the packages above are still missing - delete .venv and re-run install.bat."
}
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
