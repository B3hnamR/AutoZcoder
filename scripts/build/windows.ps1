# windows.ps1 - package the Zcode Gateway desktop client as a single .exe
#
#   .\scripts\build\windows.ps1              build
#   .\scripts\build\windows.ps1 -Clean       wipe .local/build/ .local/dist/ first
#   .\scripts\build\windows.ps1 -Console     keep a console window (useful for debugging)
#
# Output: .\.local\dist\ZcodeGateway.exe   (~single file, no Python needed to run)

[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$Console
)

$ErrorActionPreference = "Stop"
$Here = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
Set-Location $Here

Write-Host "Zcode Gateway - exe build" -ForegroundColor Cyan
Write-Host "  workdir: $Here"

if ($Clean) {
    foreach ($d in @(".local\build", ".local\dist")) {
        $buildTarget = [System.IO.Path]::GetFullPath((Join-Path $Here $d))
        $buildRoot = [System.IO.Path]::GetFullPath($Here).TrimEnd('\') + '\'
        if (-not $buildTarget.StartsWith($buildRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to clean a path outside this project"
        }
        if (Test-Path -LiteralPath $buildTarget) { Remove-Item -LiteralPath $buildTarget -Recurse -Force }
    }
}

# find a python (prefer the venv; a PATH python is used read-only, never pip-installed into)
$py = Join-Path $Here ".venv\Scripts\python.exe"
$usingVenv = Test-Path $py
if (-not $usingVenv) { $py = (Get-Command python -ErrorAction Stop).Source }
Write-Host "  python : $py$(if (-not $usingVenv) { '  (no .venv — will NOT pip install)' })"

# make sure the build deps are present (install only into the project venv —
# installing into a shared/system Python mutates the user's machine)
& $py -c "import PyInstaller" 2>$null
$needInstaller = $LASTEXITCODE -ne 0
& $py -c "import yaml, httpx, fastapi, uvicorn, socks, webview, clr" 2>$null
$needRuntime = $LASTEXITCODE -ne 0
if (($needInstaller -or $needRuntime) -and -not $usingVenv) {
    throw "build deps missing and no .venv found at $Here\.venv - " +
          "create it first:  python -m venv .venv; .\.venv\Scripts\python -m pip install -r requirements/windows.txt pyinstaller"
}
if ($needInstaller) {
    Write-Host "  installing pyinstaller (venv)..." -ForegroundColor Yellow
    & $py -m pip install --upgrade pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller installation failed" }
}
if ($needRuntime) {
    Write-Host "  installing runtime deps (venv)..." -ForegroundColor Yellow
    & $py -m pip install -r (Join-Path $Here "requirements\windows.txt")
    if ($LASTEXITCODE -ne 0) { throw "Runtime dependency installation failed" }
}

$mode = if ($Console) { "--console" } else { "--windowed" }

# Stage only the generator sources. The live folder accumulates Playwright
# profiles (browser cookies), proxy ledgers and token caches; none of that
# belongs inside a shipped exe.
$genStage = Join-Path ([System.IO.Path]::GetTempPath()) ("zcoder-generator-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $genStage | Out-Null
Copy-Item -Path (Join-Path $Here "generator\*.py") -Destination $genStage
foreach ($f in @("README.md", "requirements.txt")) {
    $src = Join-Path $Here "generator\$f"
    if (Test-Path $src) { Copy-Item -LiteralPath $src -Destination $genStage }
}
Write-Host "  generator sources staged: $((Get-ChildItem $genStage -File).Count) files"
$mailStage = Join-Path ([System.IO.Path]::GetTempPath()) ("zcoder-mail-" + [guid]::NewGuid().ToString("N"))
try {
    # Generate pristine deployment config; never bundle the local wrangler.toml.
    & $py (Join-Path $Here "scripts\packaging\stage_mail_worker.py") (Join-Path $Here "mail-worker") $mailStage
    if ($LASTEXITCODE -ne 0) { throw "Mail-worker staging failed with exit code $LASTEXITCODE" }
} catch {
    Remove-Item -LiteralPath $genStage -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $mailStage -Recurse -Force -ErrorAction SilentlyContinue
    throw
}

# captcha-mint sidecar: the Start Plan claim needs an Aliyun verify param, and
# the happy-dom solver is JS. Compile it to a standalone exe and ship it inside
# the bundle; claim_start.py looks for it under <_MEIPASS>/captcha-mint/.
$mintDir = Join-Path $Here "tools\captcha-mint"
$mintExe = Join-Path $mintDir "captcha-mint.exe"
$mintData = @()
if (Test-Path (Join-Path $mintDir "mint.ts")) {
    $bun = Get-Command bun -ErrorAction SilentlyContinue
    if ($bun) {
        if (-not (Test-Path (Join-Path $mintDir "node_modules"))) {
            Write-Host "  installing captcha-mint deps (bun)..." -ForegroundColor Yellow
            Push-Location $mintDir
            & bun install
            Pop-Location
            if ($LASTEXITCODE -ne 0) { throw "bun install failed in $mintDir" }
        }
        Write-Host "  compiling captcha-mint sidecar (bun)..." -ForegroundColor Yellow
        Push-Location $mintDir
        & bun build --compile --outfile captcha-mint.exe mint.ts
        $mintRc = $LASTEXITCODE
        Pop-Location
        if ($mintRc -ne 0) { throw "captcha-mint build failed (exit $mintRc)" }
    } else {
        Write-Host "  bun not found - reusing existing captcha-mint.exe" -ForegroundColor Yellow
    }
}
if (Test-Path $mintExe) {
    $mintData = @("--add-data", "$mintExe;captcha-mint")
    Write-Host ("  captcha-mint: {0:N1} MB (bundled)" -f ((Get-Item $mintExe).Length / 1MB))
} else {
    throw "Required native helper is missing. Install Bun to build it."
}

# icon: official Zcode logo, extracted to assets/ by tools/make_icon.py
$icon = Join-Path $Here "assets\zcode.ico"
$iconArg = @()
if (Test-Path $icon) { $iconArg = @("--icon", $icon) }

# exe properties (right-click -> Details) with the branding line
$versionFile = Join-Path $Here "scripts\packaging\exe_version.txt"
$versionArg = @()
if (Test-Path $versionFile) { $versionArg = @("--version-file", $versionFile) }

$buildArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    $mode,
    "--name", "ZcodeGateway",
    # uvicorn loads these dynamically, so PyInstaller cannot see them
    "--collect-submodules", "uvicorn",
    "--hidden-import", "uvicorn.logging",
    "--hidden-import", "uvicorn.loops",
    # the gateway registers new accounts through generator/plan_check.py, which
    # imports requests at runtime (loaded from disk, so PyInstaller can't see it)
    "--hidden-import", "requests",
    "--hidden-import", "urllib3",
    "--hidden-import", "urllib3.contrib.socks",
    "--hidden-import", "socks",
    "--hidden-import", "socksio",
    "--hidden-import", "socksio.socks5",
    "--hidden-import", "certifi",
    "--hidden-import", "uvicorn.loops.auto",
    "--hidden-import", "uvicorn.protocols",
    "--hidden-import", "uvicorn.protocols.http",
    "--hidden-import", "uvicorn.protocols.http.auto",
    "--hidden-import", "uvicorn.protocols.http.h11_impl",
    "--hidden-import", "uvicorn.protocols.websockets",
    "--hidden-import", "uvicorn.protocols.websockets.auto",
    "--hidden-import", "uvicorn.lifespan",
    "--hidden-import", "uvicorn.lifespan.on",
    "--hidden-import", "uvicorn.lifespan.off",
    "--hidden-import", "anyio._backends._asyncio",
    "--hidden-import", "httpcore",
    "--hidden-import", "h11",
    "--hidden-import", "yaml",
    "--hidden-import", "fastapi.staticfiles",
    # pywebview + its Windows WebView2 backend
    "--collect-submodules", "webview",
    "--hidden-import", "clr",
    "--hidden-import", "pythonnet",
    # account-generator integration: imported lazily inside api_dash handlers,
    # so PyInstaller cannot see them
    "--hidden-import", "zcode_gateway.generator",
    "--hidden-import", "zcode_gateway.accounts_dir_bridge",
    # ship the example config, the app icon assets, the dashboard page, the
    # Cloudflare mail-worker template, and the bundled generator scripts
    "--add-data", "$(Join-Path $Here 'config.example.yaml');.",
    "--add-data", "$(Join-Path $Here 'assets');assets",
    "--add-data", "$(Join-Path $Here 'zcode_gateway/dashboard');zcode_gateway/dashboard",
    "--add-data", "$(Join-Path $Here 'zcode_gateway/solve_app');zcode_gateway/solve_app",
    "--add-data", "$mailStage;mail-worker",
    "--add-data", "$genStage;generator",
    # bundled exit networks for Generator -> IP source (Psiphon + Surfshark's
    # WireGuard client); zcode_gateway/vpn.py looks in <_MEIPASS>/<kind>
    "--add-binary", "$(Join-Path $Here 'vendor/psiphon/psiphon-tunnel-core-windows-i686.exe');psiphon",
    "--add-data", "$(Join-Path $Here 'vendor/psiphon/psiphon.json');psiphon",
    "--add-data", "$(Join-Path $Here 'vendor/psiphon/server-list.dat');psiphon",
    "--add-data", "$(Join-Path $Here 'vendor/psiphon/LICENSE');psiphon",
    "--add-binary", "$(Join-Path $Here 'vendor/surfshark/wireproxy-windows-amd64.exe');surfshark",
    "--add-data", "$(Join-Path $Here 'vendor/surfshark/LICENSE');surfshark"
) + $mintData + @(
    "--paths", $Here,
    "--workpath", (Join-Path $Here ".local\build"),
    "--distpath", (Join-Path $Here ".local\dist"),
    "--specpath", (Join-Path $Here ".local\build\specs")
) + $iconArg + $versionArg + @((Join-Path $Here "gui_main.py"))

Write-Host "`n  building (this takes a minute)...`n" -ForegroundColor Cyan
& $py @buildArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
Remove-Item -LiteralPath $genStage -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $mailStage -Recurse -Force -ErrorAction SilentlyContinue

$exe = Join-Path $Here ".local\dist\ZcodeGateway.exe"
if (-not (Test-Path $exe)) { throw "expected output missing: $exe" }

$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "`n  built: $exe  ($size MB)" -ForegroundColor Green
Write-Host "`nRun it, or copy it next to your accounts/ folder." -ForegroundColor Cyan
Write-Host "It writes config.yaml beside itself on first launch." -ForegroundColor Cyan
