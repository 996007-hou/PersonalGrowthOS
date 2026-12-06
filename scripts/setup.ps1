$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$env:npm_config_cache = Join-Path $projectRoot '.tools\npm-cache'
$env:PYTHONUTF8 = '1'
function Assert-Success([string]$Label) {
    if ($LASTEXITCODE -ne 0) { throw "$Label failed (exit $LASTEXITCODE)" }
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Install Python 3.12 first.' }
if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw 'Install Node.js 24 LTS first.' }
python -c "import sys; assert sys.version_info[:2] == (3, 12), 'Use Python 3.12 to match the tested runtime'"
Assert-Success 'Python version check'
node -e "const [a,b] = process.versions.node.split('.').map(Number); if (a < 22 || (a === 22 && b < 12)) process.exit(1)"
Assert-Success 'Node version check'
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    python -m venv .venv
    Assert-Success 'Virtual environment creation'
}
& '.\.venv\Scripts\python.exe' -m pip install --disable-pip-version-check --no-cache-dir -r backend\requirements.lock.txt
Assert-Success 'Backend dependency installation'
npm.cmd --prefix frontend ci --no-audit --no-fund
Assert-Success 'Frontend dependency installation'
Write-Host 'Environment ready. Run scripts\check.ps1, then scripts\start-dev.ps1.'
