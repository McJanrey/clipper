# Build Clipper.exe + Clipper-Setup.exe.
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "==> Preparing build venv" -ForegroundColor Cyan
if (-not (Test-Path ".build-venv")) { py -3.13 -m venv .build-venv }
$py = ".\.build-venv\Scripts\python.exe"
& $py -m pip install --upgrade pip -q
& $py -m pip install pyinstaller -q

Write-Host "==> Vendoring uv.exe" -ForegroundColor Cyan
New-Item -ItemType Directory -Force vendor | Out-Null
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = "$env:USERPROFILE\.local\bin\uv.exe" }
if (-not (Test-Path $uv)) { throw "uv.exe not found. Install uv first: https://astral.sh/uv" }
Copy-Item $uv vendor\uv.exe -Force

Write-Host "==> Freezing GUI with PyInstaller" -ForegroundColor Cyan
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
& $py -m PyInstaller clipper.spec --noconfirm --clean
if (-not (Test-Path "dist\Clipper\Clipper.exe")) { throw "PyInstaller build failed" }
Write-Host "    -> dist\Clipper\Clipper.exe" -ForegroundColor Green

Write-Host "==> Building installer with Inno Setup" -ForegroundColor Cyan
$iscc = Get-Command iscc -ErrorAction SilentlyContinue
if (-not $iscc) {
    foreach ($guess in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe")) {
        if (Test-Path $guess) { $iscc = $guess; break }
    }
}
if (-not $iscc) {
    Write-Host "    Inno Setup missing -> installing via winget" -ForegroundColor Yellow
    winget install --id JRSoftware.InnoSetup -e --accept-package-agreements --accept-source-agreements
    $iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
}
$isccPath = if ($iscc -is [string]) { $iscc } else { $iscc.Source }
& $isccPath installer.iss
if (-not (Test-Path "installer_out\Clipper-Setup.exe")) { throw "Inno build failed" }

Write-Host "`nDONE" -ForegroundColor Green
Write-Host "  Portable app : dist\Clipper\Clipper.exe"
Write-Host "  Installer    : installer_out\Clipper-Setup.exe"
