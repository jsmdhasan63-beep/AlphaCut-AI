#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$ROOT/dist"
STAGE="$DIST/alphacut-ai-macos-universal"
ZIP_PATH="$DIST/alphacut-ai-macos-universal.zip"

cd "$ROOT"
rm -rf "$STAGE" "$ZIP_PATH" "$ZIP_PATH.sha256"
mkdir -p "$DIST" "$STAGE"

python3 -m PyInstaller --noconfirm --clean --distpath "$DIST" --workpath "$ROOT/packaging/build" "$ROOT/packaging/alphacut_backend.spec"

pushd "$ROOT/flutter_app" >/dev/null
flutter config --enable-macos-desktop
flutter pub get
flutter build macos --release
popd >/dev/null

APP_SRC="$(find "$ROOT/flutter_app/build/macos/Build/Products/Release" -maxdepth 1 -name '*.app' | head -n 1)"
if [[ -z "${APP_SRC:-}" || ! -d "$APP_SRC" ]]; then
  echo "Flutter macOS .app bundle not found under flutter_app/build/macos/Build/Products/Release" >&2
  exit 1
fi

APP_NAME="$(basename "$APP_SRC")"
cp -R "$APP_SRC" "$STAGE/$APP_NAME"
mkdir -p "$STAGE/$APP_NAME/Contents/Resources/backend_bin"
cp -R "$DIST/alphacut-backend/"* "$STAGE/$APP_NAME/Contents/Resources/backend_bin/"
chmod +x "$STAGE/$APP_NAME/Contents/Resources/backend_bin/alphacut-backend" || true
cp "$ROOT/.env.example" "$STAGE/.env.example"
cp "$ROOT/VERSION" "$STAGE/VERSION"

ditto -c -k --sequesterRsrc --keepParent "$STAGE/$APP_NAME" "$ZIP_PATH"
shasum -a 256 "$ZIP_PATH" > "$ZIP_PATH.sha256"
echo "Built macOS release archive: $ZIP_PATH"
