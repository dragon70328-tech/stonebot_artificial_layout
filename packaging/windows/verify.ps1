param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA "StoneBot")
)

$ErrorActionPreference = "Stop"
$currentPath = Join-Path $InstallRoot "current.json"
if (-not (Test-Path -LiteralPath $currentPath)) {
    throw "StoneBot current.json is missing."
}
$current = Get-Content -LiteralPath $currentPath -Raw -Encoding UTF8 | ConvertFrom-Json
$release = [string]$current.release_directory
$python = Join-Path $release "runtime\python\python.exe"
$appRoot = Join-Path $release "app"
$pack = Join-Path $release "assets.pak"
$publicKey = Join-Path $release "license-public-key.txt"
if (-not (Test-Path -LiteralPath $python)) { throw "Embedded Python is missing." }
if (-not (Test-Path -LiteralPath $pack)) { throw "Protected asset pack is missing." }
if (-not (Test-Path -LiteralPath $publicKey)) { throw "License public key is missing." }
$pyFiles = Get-ChildItem -LiteralPath (Join-Path $appRoot "src") -Recurse -File -Include *.py,*.pyc -ErrorAction SilentlyContinue
if ($pyFiles) { throw "Readable first-party Python files were found in the protected app." }
$env:STONEBOT_PROTECTED_ASSET_PACK = $pack
$env:PYTHONPATH = $appRoot
Push-Location $appRoot
try {
    & $python -X utf8 -m src.mcp_server --version
    if ($LASTEXITCODE -ne 0) { throw "Compiled MCP entrypoint failed to start." }
    & $python -X utf8 -c "from src.rule_registry import DEFAULT_RULE_REGISTRY; from src.profile_paths import load_merged_profiles; print(len(DEFAULT_RULE_REGISTRY.versions()), len(load_merged_profiles()))"
    if ($LASTEXITCODE -ne 0) { throw "Protected rule/profile assets failed to load." }
} finally {
    Pop-Location
}
Write-Host "StoneBot runtime verification passed."
