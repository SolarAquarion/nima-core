#!/usr/bin/env pwsh
# NIMA Standard Installer for Windows — uv-based setup
# Usage: irm https://raw.githubusercontent.com/lilubot/nima-core/main/install.ps1 | iex

$ErrorActionPreference = "Stop"

Write-Host "🌙 NIMA Standard Installer (Windows)" -ForegroundColor Cyan
Write-Host "====================================" -ForegroundColor Cyan
Write-Host ""

$NIMA_HOME = if ($env:NIMA_HOME) { $env:NIMA_HOME } else { "$env:USERPROFILE\.nima" }
$REPO_URL = "https://github.com/lilubot/nima-core.git"
$REPO_DIR = "$NIMA_HOME\repo"

Write-Host "📁 Install dir: $NIMA_HOME" -ForegroundColor Gray
Write-Host ""

# Install uv
Write-Host "📦 Installing uv..." -ForegroundColor Yellow
$uvPath = Get-Command uv -ErrorAction SilentlyContinue
if ($uvPath) {
    Write-Host "   ✅ uv already installed" -ForegroundColor Green
} else {
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    Write-Host "   ✅ uv installed" -ForegroundColor Green
}
Write-Host ""

# Create directories
Write-Host "📂 Creating directories..." -ForegroundColor Yellow
@("memory", "affect", "logs", "precog_prep") | ForEach-Object {
    New-Item -ItemType Directory -Path (Join-Path $NIMA_HOME $_) -Force | Out-Null
}
Write-Host "   ✅ Created" -ForegroundColor Green
Write-Host ""

# Clone repo
Write-Host "📥 Installing nima-core..." -ForegroundColor Yellow
if (Test-Path "$REPO_DIR\.git") {
    Set-Location $REPO_DIR
    git fetch origin
    git reset --hard origin/main
} else {
    git clone --depth 1 $REPO_URL $REPO_DIR
}
Write-Host "   ✅ Repo ready" -ForegroundColor Green
Write-Host ""

# Create venv
Write-Host "🐍 Creating environment..." -ForegroundColor Yellow
Set-Location $REPO_DIR
if (!(Test-Path ".venv")) {
    uv venv .venv
}
uv pip install -e .
uv pip install real-ladybug==0.15.2
Write-Host "   ✅ Environment ready" -ForegroundColor Green
Write-Host ""

# Verify
Write-Host "🔍 Verifying..." -ForegroundColor Yellow
$pythonExe = "$REPO_DIR\.venv\Scripts\python.exe"
$lbv = & $pythonExe -c "import real_ladybug; print(real_ladybug.__version__)"
Write-Host "   ✅ real_ladybug: $lbv" -ForegroundColor Green
Write-Host ""

# Environment variables
Write-Host "⚙️  Set these environment variables:" -ForegroundColor Yellow
Write-Host "   NIMA_HOME = $NIMA_HOME" -ForegroundColor Cyan
Write-Host "   NIMA_DB_BACKEND = ladybug" -ForegroundColor Cyan
Write-Host "   NIMA_LADYBUG_DB = $NIMA_HOME\memory\ladybug.lbug" -ForegroundColor Cyan
Write-Host ""

Write-Host "✅ Installation complete!" -ForegroundColor Green
Write-Host "   Restart shell, then run: doctor.sh"
