$ErrorActionPreference = "Stop"

$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

function Resolve-StoneBotRelease {
    $homeRoot = $env:STONEBOT_RUNTIME_HOME
    if (-not $homeRoot) {
        $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $env:USERPROFILE "AppData\Local" }
        $homeRoot = Join-Path $base "StoneBot"
    }
    $pointer = Join-Path $homeRoot "current.json"
    if (-not (Test-Path -LiteralPath $pointer)) {
        return $null
    }
    $current = Get-Content -LiteralPath $pointer -Raw -Encoding UTF8 | ConvertFrom-Json
    $release = $current.release_directory
    if (-not $release -and $current.active -and $current.active.version) {
        $release = Join-Path (Join-Path $homeRoot "versions") $current.active.version
    }
    if (-not $release -or -not (Test-Path -LiteralPath $release)) {
        throw "StoneBot current release is missing: $pointer"
    }
    return @{ Home = $homeRoot; Release = $release }
}

$installed = Resolve-StoneBotRelease
$toolProfile = if ($env:STONEBOT_TOOL_PROFILE) { $env:STONEBOT_TOOL_PROFILE } else { "full" }
if ($installed) {
    $python = Join-Path $installed.Release "runtime\python\python.exe"
    $appRoot = Join-Path $installed.Release "app"
    $pack = Join-Path $installed.Release "assets.pak"
    $publicKey = Join-Path $installed.Release "license-public-key.txt"
    if (-not (Test-Path -LiteralPath $python)) {
        throw "StoneBot embedded Python is missing: $python"
    }
    if (-not (Test-Path -LiteralPath $pack)) {
        throw "StoneBot protected asset pack is missing: $pack"
    }
    if (-not (Test-Path -LiteralPath $publicKey)) {
        throw "StoneBot offline license public key is missing: $publicKey"
    }
    $dataRoot = if ($env:STONEBOT_MCP_DATA_ROOT) {
        $env:STONEBOT_MCP_DATA_ROOT
    } else {
        Join-Path $installed.Home "data"
    }
    $env:STONEBOT_PROTECTED_ASSET_PACK = $pack
    $env:STONEBOT_LOCAL_ROOT = $installed.Home
    Set-Location -LiteralPath $appRoot
    & $python -X utf8 -m src.mcp_server `
        --tool-profile $toolProfile `
        --data-root $dataRoot `
        --local-root $installed.Home `
        --offline-license-public-key-file $publicKey
    exit $LASTEXITCODE
}

# Development layout fallback: plugin lives inside the source repository.
$pluginRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$repoRoot = (Resolve-Path (Join-Path $pluginRoot "..\..")).Path
$python = $env:STONEBOT_PYTHON
if (-not $python) {
    $venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython) {
        $python = $venvPython
    }
}
if (-not $python) {
    $python = (Get-Command python -ErrorAction Stop).Source
}
Set-Location -LiteralPath $repoRoot
$arguments = @("-X", "utf8", "-m", "src.mcp_server", "--tool-profile", $toolProfile)
if ($env:STONEBOT_MCP_DATA_ROOT) {
    $arguments += @("--data-root", $env:STONEBOT_MCP_DATA_ROOT)
}
& $python @arguments
exit $LASTEXITCODE
