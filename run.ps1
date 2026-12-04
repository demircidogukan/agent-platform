# Agent Studio - starts Qdrant, the backend and the frontend. Ctrl+C stops backend and frontend.
#   powershell -ExecutionPolicy Bypass -File .\run.ps1
# -Check only verifies that everything starts, then stops again.
param([switch]$Check)

$ErrorActionPreference = 'Stop'
$root     = $PSScriptRoot
$backend  = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$venvPy   = Join-Path $backend '.venv\Scripts\python.exe'

function Test-PortBusy($port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', $port); return $true }
    catch { return $false }
    finally { $client.Close() }
}

function Wait-Url($url, $name, $seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try { Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 3 | Out-Null; return }
        catch { Start-Sleep -Milliseconds 500 }
    }
    throw "$name did not answer at $url within $seconds seconds."
}

if (-not (Test-Path $venvPy) -or -not (Test-Path (Join-Path $frontend 'node_modules'))) {
    throw 'Not set up yet. Run setup.ps1 first.'
}
foreach ($port in 8000, 5173) {
    if (Test-PortBusy $port) { throw "Port $port is already in use. Is the app already running?" }
}

& docker start agent-platform-qdrant
if ($LASTEXITCODE -ne 0) { throw 'Could not start Qdrant. Is Docker Desktop running? Did you run setup.ps1?' }
Wait-Url 'http://127.0.0.1:6333/' 'Qdrant' 60

$api = Start-Process $venvPy -ArgumentList '-m uvicorn app.main:app --host 127.0.0.1 --port 8000' `
    -WorkingDirectory $backend -NoNewWindow -PassThru
try {
    Wait-Url 'http://127.0.0.1:8000/openapi.json' 'Backend' 90
    if ($Check) {
        Write-Host 'Check passed: Qdrant and backend are up.' -ForegroundColor Green
    } else {
        Write-Host "`nOpen http://localhost:5173  (Ctrl+C to stop)`n" -ForegroundColor Green
        Push-Location $frontend
        try { & npm run dev } finally { Pop-Location }
    }
} finally {
    # /T also stops the per-project Parlant servers the backend started.
    if (-not $api.HasExited) { & taskkill /PID $api.Id /T /F | Out-Null }
}
