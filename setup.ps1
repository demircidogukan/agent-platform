# Agent Studio - one-time setup (safe to run again).
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
# Needs: Python 3.12-3.14, Node.js 20.19+ / 22.12+, Docker Desktop (running).

$ErrorActionPreference = 'Stop'
$root     = $PSScriptRoot
$backend  = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$venvPy   = Join-Path $backend '.venv\Scripts\python.exe'

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)." } }
function Has($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

function Find-Python {
    $check = 'import sys; sys.exit(0 if (3, 12) <= sys.version_info[:2] < (3, 15) else 1)'
    $candidates = @(
        @('py', '-3.12'), @('py', '-3.13'), @('py', '-3.14'),
        @('python'), @('python3')
    )
    foreach ($c in $candidates) {
        if (-not (Has $c[0])) { continue }
        $extra = @($c | Select-Object -Skip 1)
        try { & $c[0] @extra -c $check *> $null } catch { continue }
        if ($LASTEXITCODE -eq 0) { return ,$c }
    }
    throw 'Python 3.12-3.14 not found. Install it: winget install Python.Python.3.12'
}

Step 'Python virtual environment (backend\.venv)'
if (Test-Path $venvPy) {
    Write-Host 'Already exists, reusing it.'
} else {
    $py = Find-Python
    $extra = @($py | Select-Object -Skip 1)
    & $py[0] @extra -m venv (Join-Path $backend '.venv')
    Assert-Ok 'Creating the virtual environment'
}

Step 'Python packages (backend\requirements.txt)'
# A venv created by uv has no pip; ensurepip adds it and does nothing otherwise.
& $venvPy -m ensurepip --upgrade
Assert-Ok 'ensurepip'
& $venvPy -m pip install --upgrade pip
Assert-Ok 'Upgrading pip'
& $venvPy -m pip install -r (Join-Path $backend 'requirements.txt')
Assert-Ok 'pip install'

Step 'Frontend packages (npm ci)'
if (-not (Has 'npm')) { throw 'Node.js not found. Install it: winget install OpenJS.NodeJS.LTS' }
Push-Location $frontend
try {
    & npm ci
    Assert-Ok 'npm ci'
} finally { Pop-Location }

Step 'Qdrant (Docker)'
if (-not (Has 'docker')) { throw 'Docker not found. Install Docker Desktop: winget install Docker.DockerDesktop' }
& docker version --format '{{.Server.Version}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker is not running. Start Docker Desktop and run setup again.' }

$existing = & docker ps -a --filter 'name=^agent-platform-qdrant$' --format '{{.Names}}'
Assert-Ok 'docker ps'
if ($existing) {
    Write-Host 'Container agent-platform-qdrant already exists.'
} else {
    $data = Join-Path $root 'qdrant-data'
    New-Item -ItemType Directory -Force $data | Out-Null
    & docker create --name agent-platform-qdrant `
        -p 127.0.0.1:6333:6333 -p 127.0.0.1:6334:6334 `
        -v "${data}:/qdrant/storage" qdrant/qdrant:v1.20.3
    Assert-Ok 'Creating the Qdrant container'
}

Write-Host "`nSetup finished. Start the app with:" -ForegroundColor Green
Write-Host '  powershell -ExecutionPolicy Bypass -File .\run.ps1'
