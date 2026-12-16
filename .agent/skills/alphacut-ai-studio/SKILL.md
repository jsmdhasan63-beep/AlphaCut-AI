---
name: alphacut-ai-studio
description: >-
  Enforce the AlphaCut AI Studio architecture, UI layout rules, offline ONNX cutout
  engine, Leonardo.ai REST/MCP integration, NLE bridge workflow, and multi-platform
  packaging across c:\Alphacut AI. Use when modifying, extending, debugging, or verifying
  any backend, frontend, Flutter, NLE plugin, or Android target in AlphaCut AI Studio.
metadata:
  author: AlphaCut AI Studio
  version: "1.0.0"
---

# AlphaCut AI Studio — Architecture & Rulebook

Follow every rule in this skill strictly ("Rule is Rule"). Use the workspace blueprint at
`c:\Alphacut AI` (and `AlphaCut-AI-Studio-Final.zip`) as the authoritative source of truth.

## Strict Rule Lock (Non-Negotiable)

- **Do NOT add unrequested bloat:** no credit counters, no fake paywalls, no login walls,
  and no hardcoded secrets or API keys anywhere in source files.
- **Do NOT add `"White / Gray"` text:** never render `"White / Gray"` in theme labels,
  tooltips, buttons, or UI copy.
- **Do NOT add timeline editing controls:** keep the timeline editor bar and `Set In`,
  `Set Out`, and `Clear` buttons completely removed.
- **Do NOT use fake fallback masks:** never generate oval, elliptical, circular, or
  border-color flood fallback masks in image or video segmentation.
- **Do NOT remove or break existing platform targets or tests:** preserve `backend/`,
  `frontend/`, `flutter_app/`, `01_Windows_App/`, `02_macOS_App/`,
  `03_Android_Mobile_APK/`, `04_Desktop_NLE_Plugins/`, `tests/`, `.env.example`,
  `requirements.txt`, `README.md`, and `Start_AlphaCut_Flutter.bat`.

---

## 1. UI & Layout Rules

### Single-Row Top Bar (Always Visible in One Line)
- **Top-Left (Theme Switch):** Cycles Dark Obsidian and glowing gradient presets
  (`Obsidian`, `Emerald-Mint`, `Violet-Cyan`, `Amber-Rose`, `Silver-Slate`) with **no**
  `"White / Gray"` text label.
- **Top-Middle (Plugin Icon Only):** Shows **only** the plugin icon (no text). Completely
  hidden on direct standalone launch; appears and activates **only** when launched from an
  NLE bridge (`resolve`, `premiere`, `ae`, `capcut`).
- **Top-Right (`Follow @maisaifulhoon`):** Always visible on the top-right, opening
  `https://www.instagram.com/maisaifulhoon/`.

### Dynamic Center Workspace (`Image Background Remove` vs `Video`)
Two dynamic switcher buttons toggle between `Image Background Remove` and `Video`
(`< 50 MB` strictly enforced; files `>= 50 MB` must be rejected cleanly client-side and
server-side with HTTP `413`).

- **When `Image Background Remove` is active:**
  1. Upload / drag-and-drop (`.png`, `.jpg`, `.jpeg`, `.webp`)
  2. `Fast`, `Better`, and `Upscale / Clean` buttons
  3. Single horizontal row of 4 separate backdrop buttons: `Alpha`, `Green`, `White`, `Black`
  4. Ratio selector (`Original`, `16:9`, `9:16`, `1:1`, `4:5`, `4:3`)
  5. Interactive Before / After preview
  6. Bottom-left `Remove Background` button and bottom-right `Download PNG` button

- **When `Video` (`< 50 MB`) is active:**
  1. Upload / drag-and-drop (`.mp4`, `.mov`, `.webm`, strictly `< 50 MB`)
  2. `Fast`, `Better`, and `Upscale / Clean` buttons
  3. Single horizontal row of 4 separate backdrop buttons: `Alpha`, `Green`, `White`, `Black`
  4. Clean playback showing **only** a Play / Pause icon (no timeline editor strip, no
     `Set In`, `Set Out`, or `Clear` controls, and no extra playback text labels) +
     Before / After preview
  5. Ratio selector (`Original`, `16:9`, `9:16`, `1:1`, `4:5`, `4:3`)
  6. Bottom-left `Remove Background` button and bottom-right `Download Alpha` button

### NLE Bridge Mode vs Direct Launch
- **Direct standalone launch:** no top-middle plugin icon, no track selector, and no
  `Insert to Timeline` button.
- **NLE bridge launch (`?nle=resolve|premiere|ae|capcut` or `--nle=...`):** shows the
  top-middle plugin icon, track selector (`V1`–`V6`), and `Insert to Timeline` button.
- **NLE workflow:** target **only** the currently selected timeline clip -> stage via system
  memory & GPU (`POST /api/nle/stage`) -> run background removal + optional refine/clean
  (`POST /api/nle/process`) -> insert onto the chosen track `V1`–`V6`
  (`POST /api/nle/insert`).

---

## 2. Backend, AI Engines & Launcher Blueprint

- **Offline ONNX Engine ([`backend/cutout_engine.py`](../../../backend/cutout_engine.py)):**
  - `Fast` mode uses `isnet-general-use` via `rembg` + `onnxruntime`.
  - `Better` mode uses `birefnet-general` with `alpha_matting=True`.
  - Zero oval, elliptical, circular, or border-color flood fallback masks.
  - `refine_upscale_clean_rgba()` and `apply_backdrop_and_ratio()` handle local clean
    upscaling, backdrop compositing (`alpha`, `green`, `white`, `black`), and framing.

- **Leonardo.ai REST/MCP, Groq (`Better` Mode Only) & AIML API ([`backend/leonardo_client.py`](../../../backend/leonardo_client.py), [`backend/ai_providers.py`](../../../backend/ai_providers.py)):**
  - Leonardo v2 typed routing (`create_generation_v2`) across
    `https://cloud.leonardo.ai/api/rest/v2/generationssync` (`model: "remove-bg"`,
    `public: false`, `ephemeral: true`) and
    `https://cloud.leonardo.ai/api/rest/v2/generations` (`remove-bg`,
    `aurora-upscaler-precise` with `upscale_mode: "clean"`, `motion_2.0`, image/video models),
    plus `https://cloud.leonardo.ai/api/rest/v1/generations` (`v1/init-image`) and MCP
    `https://mcp.leonardo.ai/v2/mcp`.
  - **Groq (`GROQ_API_KEY`, `GROQ_BETTER_MODEL`):** strictly restricted to `Better` mode only;
    never invoked in `Fast` mode.
  - **AIML API (`AIML_API_KEY`):** optional subject detection and quality enhancement.
  - Reads keys from `.env` via [`backend/config.py`](../../../backend/config.py), safely handles
    `access-denied` and `invalid file extension` errors without leaking keys, and pairs with
    [`backend/cleanup.py`](../../../backend/cleanup.py) for `AUTO_DELETE_HOURS=24` retention.

- **Server & Launcher ([`backend/main.py`](../../../backend/main.py), [`Start_AlphaCut_Flutter.bat`](../../../Start_AlphaCut_Flutter.bat)):**
  - Listens on `127.0.0.1:49152`.
  - Guard `sys.stdout` / `sys.stderr` when running headless via `pythonw.exe`.
  - Native Windows Flutter binary at
    `flutter_app/build/windows/x64/runner/Release/alphacut_ai_studio.exe` runs with zero
    Python DLL pop-ups.

- **Platform Folders:**
  - `01_Windows_App/` — Windows launcher and synced backend engine.
  - `02_macOS_App/` — macOS `.command` launcher and synced backend engine.
  - `03_Android_Mobile_APK/` — Android share-intent integration for CapCut, VN, and InShot.
  - `04_Desktop_NLE_Plugins/` — DaVinci Resolve, Adobe Premiere Pro, Adobe After Effects,
    and CapCut Desktop bridges.

---

## 3. Verification Checklist

Run all checks from `c:\Alphacut AI` after any edit and confirm zero regressions:

1. **Backend & Rule Tests:**
   ```powershell
   .venv\Scripts\pytest.exe -v
   ```
2. **Flutter Analysis, Widget Tests & Builds:**
   ```powershell
   cd flutter_app
   flutter analyze
   flutter test
   flutter build web --release
   flutter build windows --release
   ```
3. **Rule Audit:**
   Confirm `frontend/` and `flutter_app/lib/` contain no `"White / Gray"`, no `Set In` /
   `Set Out` / `Clear`, no credit counters, no paywalls, and no hardcoded API secrets.
