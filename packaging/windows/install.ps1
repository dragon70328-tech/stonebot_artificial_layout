param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA "StoneBot"),
    [switch]$SkipCodexRegistration
)

$ErrorActionPreference = "Stop"
$packageRoot = $PSScriptRoot

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$releasePath = Join-Path $packageRoot "release.json"
$release = Get-Content -LiteralPath $releasePath -Raw -Encoding UTF8 | ConvertFrom-Json
$version = [string]$release.version
$payloadRoot = Join-Path $packageRoot "payload"

foreach ($entry in $release.files.PSObject.Properties) {
    $relative = [string]$entry.Name
    if ([System.IO.Path]::IsPathRooted($relative) -or $relative -match "(^|/)\.\.(/|$)") {
        throw "Unsafe package path: $relative"
    }
    $path = Join-Path $packageRoot $relative
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Package file is missing: $relative"
    }
    if ((Get-Item -LiteralPath $path).Length -ne [int64]$entry.Value.size) {
        throw "Package size mismatch: $relative"
    }
    if ((Get-Sha256 $path) -ne [string]$entry.Value.sha256) {
        throw "Package hash mismatch: $relative"
    }
}

$InstallRoot = [System.IO.Path]::GetFullPath($InstallRoot)
$versionsRoot = Join-Path $InstallRoot "versions"
New-Item -ItemType Directory -Force -Path $versionsRoot | Out-Null
$versionDir = Join-Path $versionsRoot $version
$staging = Join-Path $versionsRoot (".$version." + [Guid]::NewGuid().ToString("N") + ".stage")
New-Item -ItemType Directory -Force -Path $staging | Out-Null

$previousPointer = $null
$currentPath = Join-Path $InstallRoot "current.json"
if (Test-Path -LiteralPath $currentPath) {
    $previousPointer = Get-Content -LiteralPath $currentPath -Raw -Encoding UTF8 | ConvertFrom-Json
}

try {
    Copy-Item -LiteralPath (Join-Path $payloadRoot "app") -Destination $staging -Recurse
    Copy-Item -LiteralPath (Join-Path $payloadRoot "runtime") -Destination $staging -Recurse
    foreach ($name in @("assets.pak", "license-public-key.txt")) {
        Copy-Item -LiteralPath (Join-Path $payloadRoot $name) -Destination $staging
    }
    if (Test-Path -LiteralPath $versionDir) {
        Remove-Item -LiteralPath $versionDir -Recurse -Force
    }
    Move-Item -LiteralPath $staging -Destination $versionDir

    $marketRoot = Join-Path $InstallRoot "marketplace"
    $marketStage = Join-Path $InstallRoot (".marketplace." + [Guid]::NewGuid().ToString("N") + ".stage")
    Copy-Item -LiteralPath (Join-Path $packageRoot "marketplace") -Destination $marketStage -Recurse
    if (Test-Path -LiteralPath $marketRoot) {
        Remove-Item -LiteralPath $marketRoot -Recurse -Force
    }
    Move-Item -LiteralPath $marketStage -Destination $marketRoot

    $history = @()
    if ($previousPointer) {
        if ($previousPointer.history) { $history = @($previousPointer.history) }
        if ($previousPointer.active) { $history += $previousPointer.active }
    }
    $active = @{
        version = $version
        activated_at = [DateTime]::UtcNow.ToString("o")
        package_digest = [string]$release.package_digest
    }
    $pointer = @{
        schema_version = 2
        generation = if ($previousPointer) { [int]$previousPointer.generation + 1 } else { 1 }
        active = $active
        previous = if ($previousPointer) { $previousPointer.active } else { $null }
        history = $history
        release_directory = $versionDir
    }
    $tempPointer = $currentPath + ".tmp"
    $pointer | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $tempPointer -Encoding UTF8
    Move-Item -LiteralPath $tempPointer -Destination $currentPath -Force

    $binRoot = Join-Path $InstallRoot "bin"
    New-Item -ItemType Directory -Force -Path $binRoot | Out-Null
    Copy-Item -LiteralPath (Join-Path $packageRoot "activate.ps1") -Destination (Join-Path $binRoot "activate.ps1") -Force
    Copy-Item -LiteralPath (Join-Path $packageRoot "stonebot-activate.cmd") -Destination (Join-Path $binRoot "stonebot-activate.cmd") -Force

    if (-not $SkipCodexRegistration) {
        $codex = Get-Command codex -ErrorAction Stop
        & $codex.Source plugin marketplace remove stonebot-offline 2>$null | Out-Null
        & $codex.Source plugin marketplace add $marketRoot | Out-Null
        & $codex.Source plugin remove "stonebot-artificial-stone-layout@stonebot-offline" 2>$null | Out-Null
        & $codex.Source plugin add "stonebot-artificial-stone-layout@stonebot-offline" --json | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Codex plugin registration failed with exit code $LASTEXITCODE"
        }
    }
    Write-Host "StoneBot $version installed at $InstallRoot"
    Write-Host "Restart Codex, then create an offline license request with:"
    Write-Host "  `"$binRoot\stonebot-activate.cmd`" request --output `"<request.json>`""
} catch {
    if (Test-Path -LiteralPath $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force
    }
    if ($previousPointer) {
        $previousPointer | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $currentPath -Encoding UTF8
    } else {
        Remove-Item -LiteralPath $currentPath -Force -ErrorAction SilentlyContinue
    }
    throw
}
