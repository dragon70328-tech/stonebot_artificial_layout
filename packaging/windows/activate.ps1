param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments
)

$ErrorActionPreference = "Stop"
$homeRoot = if ($env:STONEBOT_RUNTIME_HOME) { $env:STONEBOT_RUNTIME_HOME } else { Join-Path $env:LOCALAPPDATA "StoneBot" }
$current = Get-Content -LiteralPath (Join-Path $homeRoot "current.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$release = [string]$current.release_directory
$python = Join-Path $release "runtime\python\python.exe"
$scriptPath = Join-Path $release "app\tools\offline_license_client.py"
$env:PYTHONPATH = Join-Path $release "app"
$env:STONEBOT_PROTECTED_ASSET_PACK = Join-Path $release "assets.pak"
& $python -X utf8 $scriptPath --root $homeRoot @Arguments
exit $LASTEXITCODE
