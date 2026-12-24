param(
    [string]$OutDir = "",
    [string]$ZipName = "wechat-drama-speed-v1.25.0-win-x64-portable.zip",
    [string]$PythonExe = "",
    [string]$NodeExe = "",
    [switch]$KeepStage
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) {
    $OutDir = Join-Path $RepoRoot "dist"
}

if (-not $PythonExe) {
    $PythonExe = (Get-Command python -ErrorAction Stop).Source
}
if (-not $NodeExe) {
    $NodeExe = (Get-Command node -ErrorAction Stop).Source
}

$PyBase = (& $PythonExe -c "import sys; print(sys.base_prefix)").Trim()
if (-not (Test-Path (Join-Path $PyBase "python.exe"))) {
    throw "Invalid Python base_prefix: $PyBase"
}
if (-not (Test-Path $NodeExe)) {
    throw "Node.exe not found: $NodeExe"
}

& $PythonExe -c "import tkinter, frida, psutil, win32api" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Source Python is missing one of: tkinter, frida, psutil, pywin32"
}

$BundleName = [System.IO.Path]::GetFileNameWithoutExtension($ZipName)
$StageDir = Join-Path $OutDir $BundleName
$ZipPath = Join-Path $OutDir $ZipName

Write-Host "==> RepoRoot : $RepoRoot"
Write-Host "==> PyBase   : $PyBase"
Write-Host "==> NodeExe  : $NodeExe"
Write-Host "==> StageDir : $StageDir"
Write-Host "==> ZipPath  : $ZipPath"

if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

# 1. Copy application files (exclude data/, logs/, .git/, __pycache__, *.pyc, local branded exe)
$CopyFiles = @(
    "启动.bat",
    "启动-调试.bat",
    "package.json",
    "package-lock.json",
    "requirements.txt",
    "README.md",
    "THIRD_PARTY_NOTICES.md"
)
foreach ($f in $CopyFiles) {
    $src = Join-Path $RepoRoot $f
    if (Test-Path $src) {
        Copy-Item -Force $src (Join-Path $StageDir $f)
    }
}

$CopyDirs = @("app", "server", "frida", "assets", "licenses", "node_modules")
foreach ($d in $CopyDirs) {
    $src = Join-Path $RepoRoot $d
    $dst = Join-Path $StageDir $d
    if (Test-Path $src) {
        robocopy $src $dst /E /XD __pycache__ .git /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy failed for $d (exit $LASTEXITCODE)" }
    }
}

# 2. Build standalone portable Python runtime (includes tkinter + required site-packages only)
$PyDst = Join-Path $StageDir "runtime\python"
New-Item -ItemType Directory -Force -Path $PyDst | Out-Null

$RootPyPatterns = @("python.exe", "pythonw.exe", "python3*.dll", "vcruntime140*.dll", "LICENSE.txt")
foreach ($pat in $RootPyPatterns) {
    Get-ChildItem -Path $PyBase -Filter $pat -File -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -Force $_.FullName (Join-Path $PyDst $_.Name)
    }
}

foreach ($sub in @("DLLs", "tcl")) {
    $src = Join-Path $PyBase $sub
    $dst = Join-Path $PyDst $sub
    if (Test-Path $src) {
        robocopy $src $dst /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy failed for Python $sub (exit $LASTEXITCODE)" }
    }
}

$StdlibExclude = @("site-packages", "test", "idlelib", "ensurepip", "turtledemo", "pydoc_data", "lib2to3", "__pycache__")
robocopy (Join-Path $PyBase "Lib") (Join-Path $PyDst "Lib") /E /XD @StdlibExclude /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed for Python Lib (exit $LASTEXITCODE)" }

$SiteSrc = Join-Path $PyBase "Lib\site-packages"
$SiteDst = Join-Path $PyDst "Lib\site-packages"
New-Item -ItemType Directory -Force -Path $SiteDst | Out-Null

$SiteDirs = @("frida", "psutil", "win32", "win32com", "win32comext", "pywin32_system32", "adodbapi", "isapi")
foreach ($sd in $SiteDirs) {
    $s = Join-Path $SiteSrc $sd
    if (Test-Path $s) {
        robocopy $s (Join-Path $SiteDst $sd) /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy failed for site-packages/$sd (exit $LASTEXITCODE)" }
    }
}
Get-ChildItem -Path $SiteSrc -Directory -ErrorAction SilentlyContinue | Where-Object {
    $_.Name -match "^(frida|psutil|pywin32)-.*\.dist-info$"
} | ForEach-Object {
    robocopy $_.FullName (Join-Path $SiteDst $_.Name) /E /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed for dist-info/$($_.Name) (exit $LASTEXITCODE)" }
}
foreach ($sf in @("pythoncom.py", "pywin32.pth", "pywin32.version.txt")) {
    $s = Join-Path $SiteSrc $sf
    if (Test-Path $s) {
        Copy-Item -Force $s (Join-Path $SiteDst $sf)
    }
}

# 3. Bundle standalone node.exe
$NodeDst = Join-Path $StageDir "runtime\node"
New-Item -ItemType Directory -Force -Path $NodeDst | Out-Null
Copy-Item -Force $NodeExe (Join-Path $NodeDst "node.exe")

# Ensure no personal data/logs leaked
foreach ($bad in @("data", "logs")) {
    $p = Join-Path $StageDir $bad
    if (Test-Path $p) { throw "Unexpected directory in portable bundle: $p" }
}

# 4. Smoke test staged portable runtimes with stripped PATH
$PortablePy = Join-Path $PyDst "python.exe"
$PortableNode = Join-Path $NodeDst "node.exe"
$OldPath = $env:PATH
$OldPyHome = $env:PYTHONHOME
$OldPyPath = $env:PYTHONPATH
$OldNoUser = $env:PYTHONNOUSERSITE
try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:PYTHONHOME = ""
    $env:PYTHONPATH = ""
    $env:PYTHONNOUSERSITE = "1"

    & $PortablePy -c "import sys, tkinter, frida, psutil, win32api, win32gui, win32con; print('PORTABLE_PY_OK', sys.version.split()[0], frida.__version__, psutil.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "Portable Python smoke test failed" }

    & $PortablePy -c "import importlib.util, os; spec = importlib.util.spec_from_file_location('gb_main', r'$StageDir\app\main.py'); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); first = mod._candidate_node_paths()[0]; expected = os.path.normcase(os.path.abspath(r'$PortableNode')); assert os.path.normcase(os.path.abspath(first)) == expected, f'{first} != {expected}'; assert mod.BRIDGE_VERSION == 25; print('PORTABLE_NODE_PRIORITY_OK', first)"
    if ($LASTEXITCODE -ne 0) { throw "Portable Node priority check failed" }

    & $PortableNode -v
    if ($LASTEXITCODE -ne 0) { throw "Portable Node version check failed" }
    & $PortableNode -c (Join-Path $StageDir "server\bridge.cjs")
    if ($LASTEXITCODE -ne 0) { throw "Portable bridge syntax check failed" }

    # Verify bridge.cjs starts and responds to /api/health using bundled node.exe
    $env:GB_DEBUG_PORT = "19499"
    $env:GB_CDP_PORT = "16298"
    $env:GB_HTTP_PORT = "16299"
    $proc = Start-Process -FilePath $PortableNode -ArgumentList @((Join-Path $StageDir "server\bridge.cjs")) -PassThru -WindowStyle Hidden
    try {
        $ok = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 150
            try {
                $h = Invoke-RestMethod "http://127.0.0.1:16299/api/health" -TimeoutSec 1
                if ($h -and $h.ok -and $h.version -eq 25) { $ok = $true; break }
            } catch {}
        }
        if (-not $ok) { throw "Portable bridge /api/health smoke test failed" }
        Write-Host "PORTABLE_BRIDGE_HEALTH_OK (version=25)"
    } finally {
        if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
    }
} finally {
    $env:PATH = $OldPath
    $env:PYTHONHOME = $OldPyHome
    $env:PYTHONPATH = $OldPyPath
    $env:PYTHONNOUSERSITE = $OldNoUser
}

# Remove any data/logs created during the smoke test
foreach ($tmpDir in @("data", "logs")) {
    $p = Join-Path $StageDir $tmpDir
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
Get-ChildItem -Path $StageDir -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force

# 5. Zip portable bundle (prefer 7z if available, else .NET ZipFile for speed & reliability)
$StageBytes = (Get-ChildItem $StageDir -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("==> Uncompressed size: {0:N2} MB" -f ($StageBytes / 1MB))

$SevenZip = Get-Command 7z -ErrorAction SilentlyContinue
if ($SevenZip) {
    Push-Location $OutDir
    try {
        & $SevenZip.Source a -tzip -mx=5 $ZipPath $BundleName | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "7z failed with exit $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
} else {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($StageDir, $ZipPath, [System.IO.Compression.CompressionLevel]::Optimal, $true)
}

$ZipItem = Get-Item $ZipPath
$Sha256 = (Get-FileHash -Algorithm SHA256 $ZipPath).Hash
Write-Host ("==> Zip size: {0:N2} MB" -f ($ZipItem.Length / 1MB))
Write-Host "==> SHA256  : $Sha256"

if (-not $KeepStage) {
    Remove-Item -Recurse -Force $StageDir
    Write-Host "==> Cleaned staging directory: $StageDir"
}
