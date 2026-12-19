param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA "StoneBot"),
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"
$InstallRoot = [System.IO.Path]::GetFullPath($InstallRoot)
if (-not (Test-Path -LiteralPath $InstallRoot)) {
    Write-Host "StoneBot is not installed at $InstallRoot"
    exit 0
}

try {
    $codex = Get-Command codex -ErrorAction Stop
    & $codex.Source plugin remove "stonebot-artificial-stone-layout@stonebot-offline" 2>$null | Out-Null
    & $codex.Source plugin marketplace remove stonebot-offline 2>$null | Out-Null
} catch {
    Write-Warning "Codex CLI was unavailable; plugin registration was not removed."
}

foreach ($name in @("versions", "marketplace", "bin")) {
    $target = [System.IO.Path]::GetFullPath((Join-Path $InstallRoot $name))
    if (-not $target.StartsWith($InstallRoot + [System.IO.Path]::DirectorySeparatorChar)) {
        throw "Refusing to remove a path outside InstallRoot: $target"
    }
    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
    }
}
Remove-Item -LiteralPath (Join-Path $InstallRoot "current.json") -Force -ErrorAction SilentlyContinue

if ($PurgeData) {
    $data = [System.IO.Path]::GetFullPath((Join-Path $InstallRoot "data"))
    if (-not $data.StartsWith($InstallRoot + [System.IO.Path]::DirectorySeparatorChar)) {
        throw "Refusing to remove a path outside InstallRoot: $data"
    }
    if (Test-Path -LiteralPath $data) {
        Remove-Item -LiteralPath $data -Recurse -Force
    }
    Write-Host "StoneBot and all local data were removed."
} else {
    Write-Host "StoneBot programs were removed; user data remains at $(Join-Path $InstallRoot 'data')."
}
