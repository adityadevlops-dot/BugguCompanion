#Requires -Version 5.1
<#
.SYNOPSIS
    Create (or repair) Buggu's virtual environment and install its dependencies.

.DESCRIPTION
    Run this after copying the project to a new folder, or after a Python
    upgrade. It is idempotent: running it twice does not break anything.

    Steps:
      1. locate the project root from this script's own path (no hardcoded paths);
      2. create venv\ with the current Python if it is missing;
      3. upgrade pip, install requirements.txt, then requirements-dev.txt;
      4. download + SHA-256 verify the model weights (skipped with -NoModels);
      5. print the environment check and the verification commands.

.PARAMETER Dev
    Install only requirements-dev.txt on top of an existing environment.
    Useful when the runtime is already fine and you just need pytest.

.PARAMETER NoModels
    Do not call tools/fetch_models.py. Use when the models are already in place
    or when you are offline and only want the packages.

.PARAMETER Python
    Interpreter to build the venv with. Default: "python" from PATH.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup_venv.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup_venv.ps1 -Dev
#>
[CmdletBinding()]
param(
    [switch]$Dev,
    [switch]$NoModels,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

# ------------------------------------------------ project root from this file
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $scriptDir
Set-Location -LiteralPath $root

$venvDir = Join-Path $root "venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$reqRuntime = Join-Path $root "requirements.txt"
$reqDev = Join-Path $root "requirements-dev.txt"

Write-Host ""
Write-Host "Buggu environment setup" -ForegroundColor Cyan
Write-Host "  project : $root"
Write-Host "  venv    : $venvDir"
Write-Host ""

# -------------------------------------------------------------- sanity checks
if (-not (Test-Path -LiteralPath $reqRuntime)) {
    throw "requirements.txt not found at $reqRuntime - is this the project root?"
}

$pyCmd = Get-Command $Python -ErrorAction SilentlyContinue
if (-not $pyCmd) {
    throw "Python not found ('$Python'). Install Python 3.11+ and re-run, or pass -Python <path>."
}
$pyVersion = & $Python --version 2>&1
Write-Host "  python  : $pyVersion"

$majorMinor = (& $Python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
$parts = $majorMinor.Split(".")
if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 11)) {
    Write-Warning "Python $majorMinor detected. Buggu targets 3.13 and is tested on 3.11+; older interpreters may lack wheels for mediapipe/onnxruntime."
}

# ------------------------------------------------------------------- create venv
if (-not (Test-Path -LiteralPath $venvPy)) {
    Write-Host ""
    Write-Host "Creating virtual environment..." -ForegroundColor Yellow
    & $Python -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed." }
}
else {
    Write-Host "  venv    : already present, reusing"
}

# ------------------------------------------------------------- install packages
function Invoke-Pip {
    param([string[]]$Args)
    & $venvPy -m pip @Args
    if ($LASTEXITCODE -ne 0) { throw "pip $($Args -join ' ') failed." }
}

Write-Host ""
Write-Host "Upgrading pip..." -ForegroundColor Yellow
Invoke-Pip @("install", "--upgrade", "pip", "--quiet")

if (-not $Dev) {
    Write-Host "Installing runtime requirements..." -ForegroundColor Yellow
    Invoke-Pip @("install", "-r", $reqRuntime)
}

if (Test-Path -LiteralPath $reqDev) {
    Write-Host "Installing dev requirements..." -ForegroundColor Yellow
    Invoke-Pip @("install", "-r", $reqDev)
}

# --------------------------------------------------------------------- models
if (-not $NoModels) {
    Write-Host ""
    Write-Host "Fetching + verifying model weights..." -ForegroundColor Yellow
    & $venvPy (Join-Path $scriptDir "..\tools\fetch_models.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Model fetch did not complete. The app still launches, but features degrade. Re-run: $venvPy tools\fetch_models.py"
    }
}

# --------------------------------------------------------------------- output
$env:PYTHONPATH = $root
Write-Host ""
Write-Host "Done. Environment is ready." -ForegroundColor Green
Write-Host ""
Write-Host "PYTHONPATH for this session is set to: $root"
Write-Host "To persist it for future terminals:"
Write-Host "  [Environment]::SetEnvironmentVariable('PYTHONPATH', '$root', 'User')"
Write-Host ""
Write-Host "Verify:"
Write-Host "  $venvPy main.py --selftest"
Write-Host "  $venvPy tools\fetch_models.py --check"
Write-Host "  $venvPy -m pytest -q"
Write-Host ""
Write-Host "Launch:  Start_Buggu.bat"
Write-Host ""
