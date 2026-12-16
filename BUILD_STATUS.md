# AlphaCut AI Studio — Build Status 0.3.0

## Delivered in this milestone

- Rebuilt the browser workspace as a complete interactive three-mode UI: `image`, `Video`, and `AI Mode`.
- Applied the existing Figma workspace hierarchy and local design tokens: obsidian `#121212`, charcoal `#171717`, raised surfaces, compact segmented controls, preview cards, and responsive desktop/mobile grids.
- Added live accent theme cycling: Emerald-Mint, Violet-Cyan, Amber-Rose, Silver-Slate.
- Added working mode, quality, backdrop, aspect-ratio, camera movement, visual-look, provider, and workflow selection states.
- Added image and video file selection, drag/drop, preview rendering, image comparison slider, reference image list (up to four), and download-state wiring.
- Enforced image maximum at 25 MiB and video rejection at `>= 50 MiB` in the browser. Backend upload routes continue enforcing the corresponding server-side limits.
- Kept local image cutout connected to `/api/cutout`; it does not require cloud provider credentials.
- Added Groq to the AI provider selector and enforce Better-only behavior in the UI. Backend must continue enforcing this rule independently.
- Video preview uses a single icon-only Play/Pause control. Video validation/staging is connected to `/api/video/validate`; video segmentation and alpha-video export remain unavailable and are never represented as successful.
- NLE controls remain hidden on standalone launch. They appear only after the backend verifies a supported NLE launch context and issues a session. Track options are populated from the verified response. Insertion remains fail-closed until a real host adapter is installed.
- No timeline editor, Set In/Set Out/Clear controls, credit counters, paywalls, hardcoded secrets, or prohibited backdrop label were added.

## Backend capability boundaries

- Local ONNX image cutout: connected (Fast and Better, subject to installed model/runtime).
- Upscale / Clean: UI state exists; processing adapter is not implemented.
- AI providers: UI submits to `/api/ai/run`; actual provider availability depends on configured server-side adapters and keys. Missing providers return explicit errors.
- Video: upload validation and staging only; frame segmentation and alpha export are not implemented.
- NLE: bridge authentication/session and API contracts exist; production Resolve/Premiere/After Effects/CapCut timeline adapters are not included. Insert endpoint must return an explicit unavailable error until a real adapter is installed.

## Run locally

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 49152
```

Open `http://127.0.0.1:49152`.

## Verification

- `node --check frontend/app.js`: passed.
- `python -m compileall -q backend`: passed.
- `PYTHONPATH=. pytest -v`: 11 passed.
- Figma MCP context retrieval was rate-limited during this task. Implementation uses the checked-in `FIGMA_DESIGN.md`, the existing AlphaCut Figma file reference, existing project layout, and the established design tokens; no new Figma structure was invented.
- Browser end-to-end automation was attempted, but the execution environment blocked Chromium navigation to both localhost and file URLs (`ERR_BLOCKED_BY_ADMINISTRATOR`). Static HTML/JS/CSS route checks passed; no browser E2E pass is claimed.
- Flutter SDK availability was not verified in this milestone; no Flutter files were changed.
