# Upload Heroes V (1C 1.6) data and the recompiled NRO to the Switch over FTP.
#
# The console must already be running an FTP server (ftpd / sys-ftpd) on the
# address below; the NRO itself cannot start it.
#
# Layout on the SD card (all under /switch/heroes5):
#   heroes5_game.nro   this build
#   game/              the player's own installation (read-only)
#   lifted/            the nine rebased module images from generated/vanilla/input
#   userdata/          created by the game (profiles, logs)
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File switch\upload.ps1
#   powershell -ExecutionPolicy Bypass -File switch\upload.ps1 -HostAddress 192.168.0.163 -Port 5000
param(
    [string]$HostAddress = '192.168.0.163',
    [int]$Port = 5000,
    [string]$Install = '',
    [switch]$SkipGame,
    [switch]$SkipNro,
    [switch]$SkipLifted
)

$ErrorActionPreference = 'Stop'

$root    = Split-Path -Parent $PSScriptRoot
$upstream = Join-Path $root 'upstream\pc_decomp_homm5'
$build   = Join-Path $root 'build\switch'
$nro     = Join-Path $build 'heroes5_game.nro'
$lifted  = Join-Path $upstream 'generated\vanilla\input'
$ftp     = "ftp://${HostAddress}:${Port}"
$remote  = '/switch/heroes5'

if (-not $Install) {
    # The player's own legal copy, found by its executable so the script stays
    # pure ASCII (Windows PowerShell reads .ps1 as ANSI, not UTF-8).
    $candidate = Get-ChildItem $root -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName 'Bin\H5_Game.exe') } |
        Select-Object -First 1
    if ($candidate) { $Install = $candidate.FullName }
}
if (-not $Install -and -not $SkipGame) {
    throw 'pass -Install <folder containing Bin\H5_Game.exe>'
}

$curl = 'curl.exe'
if (-not (Get-Command $curl -ErrorAction SilentlyContinue)) { throw 'curl.exe not found' }

function Send-File([string]$local, [string]$remotePath)
{
    Write-Host ("  -> {0}" -f $remotePath)
    & $curl --ipv4 --fail --silent --show-error --ftp-create-dirs `
        -T $local ("{0}{1}" -f $ftp, $remotePath)
    if ($LASTEXITCODE -ne 0) { throw ("upload failed ({0}): {1}" -f $LASTEXITCODE, $local) }
}

function Send-Tree([string]$localDir, [string]$remoteDir)
{
    $base = (Resolve-Path $localDir).Path
    Get-ChildItem $localDir -Recurse -File | ForEach-Object {
        $relative = $_.FullName.Substring($base.Length).TrimStart('\')
        $remotePath = ($remoteDir + '/' + ($relative -replace '\\', '/'))
        Send-File $_.FullName $remotePath
    }
}

if (-not $SkipNro) {
    if (-not (Test-Path $nro)) { throw "build the game first: $nro is missing" }
    Send-File $nro "$remote/heroes5_game.nro"
}

if (-not $SkipLifted) {
    if (-not (Test-Path $lifted)) { throw "missing lifted images: $lifted" }
    Get-ChildItem $lifted -File | ForEach-Object {
        Send-File $_.FullName ("{0}/lifted/{1}" -f $remote, $_.Name)
    }
}

if (-not $SkipGame) {
    if (-not (Test-Path (Join-Path $Install 'Bin'))) { throw "not a Heroes V install: $Install" }

    # Everything the engine reads at run time.  Editor, Manual, Support and the
    # PDFs are not needed on the console.
    $folders = @('Bin', 'Data', 'DataLS', 'music', 'Video', 'hwcursors', 'profiles')
    foreach ($folder in $folders) {
        $source = Join-Path $Install $folder
        if (Test-Path $source) { Send-Tree $source ("{0}/game/{1}" -f $remote, $folder) }
    }
    $splash = Join-Path $Install 'splash.bmp'
    if (Test-Path $splash) { Send-File $splash "$remote/game/splash.bmp" }
}

Write-Host 'Upload complete.'
