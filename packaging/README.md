# AlphaCut AI Studio — Multi-Platform Packaging Guide

## Persistent User Settings & API Keys
User configuration and API keys are stored outside the installation directory so automatic updates never overwrite or erase secrets:
- **Windows:** `%APPDATA%\AlphaCutAI\.env`
- **macOS:** `~/Library/Application Support/AlphaCutAI/.env`

Do **not** place real secrets inside `.env.example` or inside any committed file.

## Local Bundled Desktop Builds
- **Windows (`alphacut-ai-windows-x64.zip`):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File packaging/build_windows.ps1
  ```
  Bundles `alphacut_ai_studio.exe` + `backend_bin\alphacut-backend.exe`, which auto-starts headless on `127.0.0.1:49152` when launched.
- **macOS (`alphacut-ai-macos-universal.zip`):**
  ```bash
  bash packaging/build_macos.sh
  ```
  Bundles the Flutter `.app` + `Contents/Resources/backend_bin/alphacut-backend`.
- **Android (`alphacut-ai-android.apk`):**
  ```bash
  cd flutter_app && flutter build apk --release
  ```
