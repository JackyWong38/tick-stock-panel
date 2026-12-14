param(
    [ValidateRange(1, 65535)][int]$PanelPort = 3011,
    [ValidateRange(1, 65535)][int]$BackendPort = 3018
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$checkout = Join-Path $root 'data/daily-stock-analysis'
$tools = Join-Path $root '.venv/tools'
$repository = 'https://github.com/ZhuLinsen/daily_stock_analysis.git'
$version = 'v3.36.0'
$commit = 'c70a4a528dd73d828e909f8ce8f188526f3a976d'
$previousCommit = 'aa7228986f0ac8fc78e9147be81dddb277ef342d'
$downloadProxy = 'http://127.0.0.1:10808'
$port = 3020

function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE." }
}

function Invoke-ProxiedDownload([scriptblock]$Action) {
    $originalHttpProxy = $env:HTTP_PROXY
    $originalHttpsProxy = $env:HTTPS_PROXY
    try {
        $env:HTTP_PROXY = $downloadProxy
        $env:HTTPS_PROXY = $downloadProxy
        & $Action
    } finally {
        $env:HTTP_PROXY = $originalHttpProxy
        $env:HTTPS_PROXY = $originalHttpsProxy
    }
}

function Test-ReadyStamp([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    return [IO.File]::ReadAllText($Path).Trim() -eq $commit
}

if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $port is in use. Close the existing service before starting Daily Stock Analysis."
}

if (-not (Test-Path -LiteralPath $checkout)) {
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $checkout)
    Invoke-Checked 'git' @('-c', "http.proxy=$downloadProxy", 'clone', '--depth', '1', '--branch', $version, $repository, $checkout)
}

$currentCommit = Invoke-Checked 'git' @('-C', $checkout, 'rev-parse', 'HEAD')
$webLock = Join-Path $checkout 'apps/dsa-web/package-lock.json'
$previousWebLock = $null
if ($currentCommit -eq $previousCommit) {
    $changes = Invoke-Checked 'git' @('-C', $checkout, 'status', '--porcelain', '--untracked-files=no')
    if ($changes) { throw 'The Daily Stock Analysis checkout has modified source files. Preserve them before upgrading.' }
    if ((Test-Path (Join-Path $checkout 'apps/dsa-web/node_modules')) -and (Test-Path $webLock)) {
        $previousWebLock = Invoke-Checked 'git' @('hash-object', '--', $webLock)
    }
    Invoke-Checked 'git' @('-C', $checkout, '-c', "http.proxy=$downloadProxy", 'fetch', '--no-tags', '--depth=1', $repository, "refs/tags/${version}:refs/tags/$version")
    $resolvedCommit = Invoke-Checked 'git' @('-C', $checkout, 'rev-parse', "$version^{commit}")
    if ($resolvedCommit -ne $commit) { throw "The upstream tag $version did not match the pinned commit." }
    Invoke-Checked 'git' @('-C', $checkout, 'checkout', '--detach', $commit)
    $currentCommit = $resolvedCommit
}
if ($currentCommit -ne $commit) { throw "Expected Daily Stock Analysis $version at $checkout." }

if (Test-Path -LiteralPath $tools) { $env:Path = "$tools;$env:Path" }
$pythonCache = Join-Path $tools 'python'
if (Test-Path -LiteralPath $pythonCache) { $env:UV_PYTHON_INSTALL_DIR = $pythonCache }
$python = Join-Path $checkout '.venv/Scripts/python.exe'
$ready = Join-Path $checkout '.venv/tsp-dsa-ready'
$webReady = Join-Path $checkout '.venv/tsp-dsa-web-ready'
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
        Invoke-ProxiedDownload { Invoke-Checked 'uv' @('venv', '--python', '3.12', '.venv') }
    }
    if (-not (Test-ReadyStamp $ready)) {
        Invoke-ProxiedDownload { Invoke-Checked 'uv' @('pip', 'install', '--python', $python, '--requirement', 'requirements.txt') }
        Set-Content -LiteralPath $ready -Value $commit -Encoding ASCII -NoNewline
    }
    if (-not (Test-Path -LiteralPath 'static/index.html') -or -not (Test-ReadyStamp $webReady)) {
        Push-Location -LiteralPath 'apps/dsa-web'
        try {
            if (-not $previousWebLock -or $previousWebLock -ne (Invoke-Checked 'git' @('hash-object', '--', $webLock))) {
                Invoke-ProxiedDownload { Invoke-Checked 'npm.cmd' @('ci', '--no-audit', '--no-fund') }
            }
            Invoke-Checked 'npm.cmd' @('run', 'build')
        } finally { Pop-Location }
        Set-Content -LiteralPath $webReady -Value $commit -Encoding ASCII -NoNewline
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
