# Default to the PayRecon app from this checkout. -OpenAgent keeps the legacy stack.
param([switch]$OpenAgent)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $OpenAgent) {
    & (Join-Path $root 'payrecon.cmd')
    exit $LASTEXITCODE
}
$api = Join-Path $root 'api'
$native = Join-Path $api 'tmp/native'
$python = Join-Path $api '.venv/Scripts/python.exe'
function Test-LocalPort([int]$port) {
    $client = [Net.Sockets.TcpClient]::new()
    try { return $client.ConnectAsync('127.0.0.1', $port).Wait(700) -and $client.Connected }
    catch { return $false } finally { $client.Dispose() }
}
function Start-LocalService($program, $arguments, $directory, $name) {
    Start-Process -FilePath $program -ArgumentList $arguments -WorkingDirectory $directory -WindowStyle Hidden -RedirectStandardOutput (Join-Path $native "$name.stdout.log") -RedirectStandardError (Join-Path $native "$name.stderr.log")
}
function Wait-LocalPort([int]$port) {
    foreach ($attempt in 1..60) {
        if (Test-LocalPort $port) { return }
        Start-Sleep -Seconds 1
    }
    throw "Port $port did not become available. See api/tmp/native/*.stderr.log."
}
Push-Location $root
try {
    if (!(Test-LocalPort 5432)) { & $python scripts/local_service.py postgres; if ($LASTEXITCODE) {throw 'Postgres failed'} }
    if (!(Test-LocalPort 6379)) { Start-LocalService $python @('scripts/local_service.py','redis') $root 'redis' }
    Wait-LocalPort 6379
    if (!(Test-LocalPort 8091)) {
        Start-LocalService (Join-Path $native 'llama/llama-server.exe') @('-m','qwen.gguf','--alias','qwen-local','--host','127.0.0.1','--port','8091','-c','8192','-np','1','-t','4','--jinja') $native 'llama'
    }
    Wait-LocalPort 8091
    if (!(Test-LocalPort 5001)) { Start-LocalService $python @('-X','utf8','-m','app.http.app') $api 'api' }
    Wait-LocalPort 5001
    if ((Invoke-RestMethod 'http://127.0.0.1:5001/healthz').data.service -ne 'llmops-api') {throw 'Unexpected API listener on 5001'}
    Push-Location $api
    try {
        & $python -X utf8 -c "from app.http.app import celery; import sys; sys.exit(0 if celery.control.ping(timeout=2) else 1)" 2>$null
        if ($LASTEXITCODE) { Start-LocalService $python @('-X','utf8','-m','celery','-A','app.http.app:celery','worker','--pool=solo','--concurrency=1','--loglevel=WARNING') $api 'celery' }
    } finally {Pop-Location}
    if (!(Test-LocalPort 3000)) {
        Start-LocalService (Get-Command node.exe).Source @('node_modules/vite/bin/vite.js','--host','127.0.0.1','--port','3000','--strictPort') (Join-Path $root 'ui') 'ui'
    }
    Wait-LocalPort 3000
    Write-Output 'OpenAgent Pro: http://127.0.0.1:3000/home?login=1'
} finally { Pop-Location }

