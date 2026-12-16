$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $pythonw)) {
    py -3 -m venv .venv *> (Join-Path $PSScriptRoot 'setup.log')
    if ($LASTEXITCODE -ne 0) { exit 1 }
    & $python -m pip install --disable-pip-version-check -r requirements.txt *> (Join-Path $PSScriptRoot 'setup.log')
    if ($LASTEXITCODE -ne 0) { exit 1 }
}
Start-Process -FilePath $pythonw -ArgumentList '-m uvicorn backend.main:app --host 127.0.0.1 --port 49152' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
$ready = $false
for ($i = 0; $i -lt 25; $i++) {
    try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:49152/api/health' -TimeoutSec 1 | Out-Null; $ready = $true; break } catch { Start-Sleep -Seconds 1 }
}
if ($ready) { Start-Process 'http://127.0.0.1:49152' }
