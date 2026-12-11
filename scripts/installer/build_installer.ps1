# build_installer.ps1 - build the app exe and wrap it in a signed-free Setup.exe
#
#   .\scripts\installer\build_installer.ps1                 build app + installer
#   .\scripts\installer\build_installer.ps1 -SkipAppBuild   reuse .local\dist\ZcodeGateway.exe
#
# Requires Inno Setup 6.3+ (tested with 7.1.1). The script looks for
# ISCC.exe in .local\tools\InnoSetup (portable extraction), then PATH, then
# the default Inno Setup install folders.
#
# Output: .\.local\dist\ZcodeGateway-Setup-<version>.exe

[CmdletBinding()]
param(
    [switch]$SkipAppBuild
)

$ErrorActionPreference = "Stop"
$Here = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
Set-Location $Here

$py = Join-Path $Here ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = (Get-Command python -ErrorAction Stop).Source }

$version = (& $py -c "import zcode_gateway; print(zcode_gateway.__version__)").Trim()
if (-not $version) { throw "Could not read zcode_gateway.__version__" }
Write-Host "Zcode Gateway installer - v$version" -ForegroundColor Cyan

if (-not $SkipAppBuild) {
    & (Join-Path $Here "scripts\build\windows.ps1")
    if ($LASTEXITCODE -ne 0) { throw "App build failed with exit code $LASTEXITCODE" }
}

$exe = Join-Path $Here ".local\dist\ZcodeGateway.exe"
if (-not (Test-Path $exe)) {
    throw "Missing $exe - run without -SkipAppBuild to build it first"
}

$isccCandidates = @(
    (Join-Path $Here ".local\tools\InnoSetup\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 7\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
)
$iscc = $isccCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}
if (-not $iscc) {
    throw "ISCC.exe not found. Extract Inno Setup portably to .local\tools\InnoSetup " +
          "or install it from https://jrsoftware.org/isdl.php"
}
Write-Host "  iscc   : $iscc"

Write-Host "  wizard : regenerating brand bitmaps" -ForegroundColor DarkGray
& $py (Join-Path $Here "scripts\installer\make_wizard_images.py") --version $version
if ($LASTEXITCODE -ne 0) { throw "Wizard bitmap generation failed" }

Push-Location (Join-Path $Here "scripts\installer")
try {
    & $iscc "/DMyAppVersion=$version" "zcode-gateway.iss"
    if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

$setup = Join-Path $Here (".local\dist\ZcodeGateway-Setup-$version.exe")
if (-not (Test-Path $setup)) { throw "Expected installer missing: $setup" }

$size = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Write-Host "`n  built: $setup  ($size MB)" -ForegroundColor Green