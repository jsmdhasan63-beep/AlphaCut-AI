$ErrorActionPreference = "Stop"
$Root = (Resolve-Path "$PSScriptRoot\..").Path
$Dist = Join-Path $Root "dist"
$Stage = Join-Path $Dist "alphacut-ai-windows-x64"
$ZipPath = Join-Path $Dist "alphacut-ai-windows-x64.zip"

Set-Location $Root
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
New-Item -ItemType Directory -Force -Path $Dist | Out-Null

pyinstaller --noconfirm --clean --distpath $Dist --workpath (Join-Path $Root "packaging\build") (Join-Path $Root "packaging\alphacut_backend.spec")

Push-Location (Join-Path $Root "flutter_app")
flutter config --enable-windows-desktop
flutter pub get
flutter build windows --release
Pop-Location

$FlutterRelease = Join-Path $Root "flutter_app\build\windows\x64\runner\Release"
if (-not (Test-Path $FlutterRelease)) {
  throw "Flutter Windows release directory not found: $FlutterRelease"
}

Copy-Item -Recurse -Force $FlutterRelease $Stage
$BackendSrc = Join-Path $Dist "alphacut-backend"
$BackendDst = Join-Path $Stage "backend_bin"
Copy-Item -Recurse -Force $BackendSrc $BackendDst
Copy-Item -Force (Join-Path $Root ".env.example") (Join-Path $Stage ".env.example")
Copy-Item -Force (Join-Path $Root "VERSION") (Join-Path $Stage "VERSION")

Compress-Archive -Path "$Stage\*" -DestinationPath $ZipPath -Force
$Hash = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLower()
"$Hash  alphacut-ai-windows-x64.zip" | Set-Content -Encoding utf8 "$ZipPath.sha256"
Write-Host "Built Windows release archive: $ZipPath"
