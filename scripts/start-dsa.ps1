param(
    [ValidateRange(1, 65535)][int]$PanelPort = 3011,
    [ValidateRange(1, 65535)][int]$BackendPort = 3018
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$checkout = Join-Path $root 'data/daily-stock-analysis'
$tools = Join-Path $root '.venv/tools'
$repository = 'https://github.com/ZhuLinsen/daily_stock_analysis.git'
$version = 'v3.35.0'
$commit = 'aa7228986f0ac8fc78e9147be81dddb277ef342d'
$port = 3020

function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE." }
}

if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $port is in use. Close the existing service before starting Daily Stock Analysis."
}

if (-not (Test-Path -LiteralPath $checkout)) {
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $checkout)
    Invoke-Checked 'git' @('clone', '--depth', '1', '--branch', $version, $repository, $checkout)
}

$currentCommit = Invoke-Checked 'git' @('-C', $checkout, 'rev-parse', 'HEAD')
if ($currentCommit -ne $commit) { throw "Expected Daily Stock Analysis $version at $checkout." }

if (Test-Path -LiteralPath $tools) { $env:Path = "$tools;$env:Path" }
$pythonCache = Join-Path $tools 'python'
if (Test-Path -LiteralPath $pythonCache) { $env:UV_PYTHON_INSTALL_DIR = $pythonCache }
$python = Join-Path $checkout '.venv/Scripts/python.exe'
$ready = Join-Path $checkout '.venv/tsp-dsa-ready'
$config = Join-Path $checkout '.env'
if (-not (Test-Path -LiteralPath $config)) {
    $configFile = [IO.File]::Open($config, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        $defaults = [Text.Encoding]::UTF8.GetBytes("ADMIN_AUTH_ENABLED=true`nSCHEDULE_ENABLED=false`n")
        $configFile.Write($defaults, 0, $defaults.Length)
    } finally { $configFile.Dispose() }
}

Push-Location -LiteralPath $checkout
try {
    if (-not (Test-Path -LiteralPath $python)) {
        Invoke-Checked 'uv' @('venv', '--python', '3.12', '.venv')
    }
    if (-not (Test-Path -LiteralPath $ready)) {
        Invoke-Checked 'uv' @('pip', 'install', '--python', $python, '--requirement', 'requirements.txt')
        $null = New-Item -Path $ready -ItemType File
    }
    if (-not (Test-Path -LiteralPath 'static/index.html')) {
        Push-Location -LiteralPath 'apps/dsa-web'
        try {
            Invoke-Checked 'npm.cmd' @('ci', '--no-audit', '--no-fund')
            Invoke-Checked 'npm.cmd' @('run', 'build')
        } finally { Pop-Location }
    }

    $env:ENV_FILE = $config
    $panelPorts = @($PanelPort, $BackendPort) | Select-Object -Unique
    $origins = foreach ($localPort in $panelPorts) {
        "http://127.0.0.1:$localPort"
        "http://localhost:$localPort"
    }
    $env:CORS_ORIGINS = $origins -join ','
    Write-Host "Daily Stock Analysis: http://127.0.0.1:$port (Ctrl+C to stop)"
    $bootstrap = Join-Path $PSScriptRoot 'dsa_ai_config.py'
    Invoke-Checked $python @($bootstrap, '--checkout', $checkout, '--backend-port', [string]$BackendPort, '--web-port', [string]$port)
} finally { Pop-Location }
