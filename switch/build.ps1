# Build heroes5.nro for Nintendo Switch.
#
# Toolchain layout: devkitPro packages unpacked into an msys2-style root,
#   C:\devkitPro\msys2\opt\devkitpro
# Only the switch-dev components are needed; the Windows devkitA64 binaries
# are native, so no msys2 runtime is required.
#
# Note: devkitPro's own cmake/Switch.cmake refuses to run under a native
# Windows CMake, so this project uses switch/switch-toolchain.cmake instead.

$ErrorActionPreference = 'Stop'

$dkp = 'C:\devkitPro\msys2\opt\devkitpro'

$env:DEVKITPRO = $dkp
$env:DEVKITARM  = Join-Path $dkp 'devkitA64'
$env:PATH       = (Join-Path $dkp 'tools\bin') + ';' +
                  (Join-Path $dkp 'devkitA64\bin') + ';' +
                  (Join-Path $dkp 'portlibs\switch\bin') + ';' + $env:PATH

$source    = $PSScriptRoot
$root      = Split-Path -Parent $source
$build     = Join-Path $root 'build\switch'
$toolchain = Join-Path $source 'switch-toolchain.cmake'

$cmake = 'C:\Program Files\CMake\bin\cmake.exe'
if (-not (Test-Path $cmake)) { $cmake = 'cmake' }

& $cmake -S $source -B $build -G Ninja `
    -DCMAKE_TOOLCHAIN_FILE="$toolchain" `
    -DCMAKE_BUILD_TYPE=Release
if ($LASTEXITCODE -ne 0) { throw "cmake configure failed ($LASTEXITCODE)" }

& $cmake --build $build
if ($LASTEXITCODE -ne 0) { throw "cmake build failed ($LASTEXITCODE)" }

$nro = Join-Path $build 'heroes5.nro'
if (Test-Path $nro) {
    $size = (Get-Item $nro).Length
    Write-Host ""
    Write-Host "OK: $nro ($([math]::Round($size/1KB)) KB)" -ForegroundColor Green
    Write-Host "Install: copy to SD:/switch/heroes5/heroes5.nro"
} else {
    throw "Build finished but heroes5.nro was not produced."
}
