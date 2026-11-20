# Warmistry POD: one safe local command for all QA gates and read-only audit.
# Run from any directory: powershell -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $python = Join-Path (Split-Path $root -Parent) ".venv\Scripts\python.exe"
}
if (-not (Test-Path $python)) {
    $python = "python"
    if (-not (Get-Command $python -ErrorAction SilentlyContinue)) {
        throw "Chua tim thay Python. Hay tao .venv va pip install -r requirements.txt."
    }
}
# Install any new runtime dependencies as part of the ONE requested command.
Write-Host ">>> python -m pip install -r requirements.txt" -ForegroundColor Cyan
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    throw "Dependency install failed. Khong khoi dong Django khi chua du goi."
}
function Invoke-Django {
    param([string[]]$Parameters)
    Write-Host ">>> python manage.py $($Parameters -join ' ')" -ForegroundColor Cyan
    & $python manage.py @Parameters
    if ($LASTEXITCODE -ne 0) {
        throw "Django QA failed. Khong khoi dong server de tranh dung ban code loi."
    }
}

Invoke-Django -Parameters @("check")
Invoke-Django -Parameters @("makemigrations", "--check", "--dry-run")
Invoke-Django -Parameters @("test", "--verbosity", "2")
# This release introduces Teeinblue assignment and routing plan tables.
# Apply migrations before the read-only audits and start of the local server.
Invoke-Django -Parameters @("migrate", "--noinput")
$reportDir = Join-Path $root ".local-reports"
New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
$report = Join-Path $reportDir "routing_audit.csv"
Invoke-Django -Parameters @("audit_routing_readiness", "--limit", "100", "--csv", $report)
Invoke-Django -Parameters @("review_mapping_catalog", "--limit", "100")
Invoke-Django -Parameters @("core_readiness_report")
Invoke-Django -Parameters @("production_readiness")
Invoke-Django -Parameters @("pilot_audit")
Write-Host "Audit CSV (no PII): $report" -ForegroundColor Green
Write-Host "Starting local Django at http://127.0.0.1:8000/routing/" -ForegroundColor Green
Write-Host "No Shopify/provider production API writes are executed." -ForegroundColor Yellow
$syncWorker = Start-Process -FilePath $python -ArgumentList @(
    "-u", "manage.py", "watch_shopify_orders"
) -WorkingDirectory $root -WindowStyle Hidden -PassThru
try {
    & $python manage.py runserver
} finally {
    if (-not $syncWorker.HasExited) {
        & taskkill.exe /PID $syncWorker.Id /T /F | Out-Null
    }
}
