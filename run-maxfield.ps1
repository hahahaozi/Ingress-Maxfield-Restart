param([switch]$NoBrowser)

$ErrorActionPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Port = 8010
$Url = "http://127.0.0.1:$Port/"
$HealthUrl = "http://127.0.0.1:$Port/api/health"
$Python = Join-Path $Root '.venv\Scripts\python.exe'

function Test-MaxfieldServer {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 $HealthUrl
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Open-MaxfieldBrowser {
    if (-not $NoBrowser) {
        Start-Process $Url
    }
}

function Show-MaxfieldError([string]$Message) {
    if ($NoBrowser) {
        Write-Host $Message -ForegroundColor Red
    } else {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show($Message, 'Ingress Maxfield', 'OK', 'Error') | Out-Null
    }
}

if (Test-MaxfieldServer) {
    Write-Host "Ingress Maxfield is already running: $Url"
    Open-MaxfieldBrowser
    exit 0
}

if (-not (Test-Path $Python)) {
    Show-MaxfieldError "Python virtual environment not found: $Python"
    exit 1
}

if (-not (Test-Path (Join-Path $Root 'serve.py'))) {
    Show-MaxfieldError "serve.py not found in: $Root"
    exit 1
}

$LogDir = Join-Path $Root 'data'
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

$env:PORT = "$Port"
Start-Process -FilePath $Python `
    -ArgumentList 'serve.py' `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir 'server.out.log') `
    -RedirectStandardError (Join-Path $LogDir 'server.err.log')

for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-MaxfieldServer) {
        Write-Host "Ingress Maxfield started: $Url"
        Open-MaxfieldBrowser
        exit 0
    }
}

Show-MaxfieldError "Failed to start Ingress Maxfield on port $Port. Check data\server.err.log."
exit 1
