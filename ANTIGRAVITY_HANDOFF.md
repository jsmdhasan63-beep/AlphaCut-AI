# AlphaCut AI Studio — Antigravity UI/UX Handoff (0.3.0)

## Scope

This milestone delivers the interactive browser UI and frontend behavior in `frontend/index.html`, `frontend/styles.css`, and `frontend/app.js`. It is a UI/UX and integration-contract handoff, not a claim that every native/cloud processing engine is complete.

## Design reference

- Existing editable Figma reference: `https://www.figma.com/design/BEJwhZZVg6nJrG66XNIyzT`
- Local reference notes: `FIGMA_DESIGN.md`
- Layout structure: one-row top bar, large intro/header, three-mode tab switcher, paired upload/preview workspace, compact processing/backdrop controls, and AI controls + creative canvas.
- Core surfaces: obsidian `#121212`, charcoal `#171717`, raised charcoal cards, subtle `#303030` borders.
- Accent themes: Emerald-Mint, Violet-Cyan, Amber-Rose, Silver-Slate.

## Hard constraints

1. Do not add the prohibited backdrop phrase or any credit/paywall UI.
2. Images must remain at or below 25 MiB; video files must be strictly smaller than 50 MiB. Reject `>= 50 MiB` on both client and server.
3. Local ONNX image cutout must remain independent of cloud API keys. Do not add geometric/oval/circular fallback masks.
4. Groq is Better-only. Enforce this in both frontend and backend/provider router.
5. Keep video preview to the icon-only Play/Pause control. Do not add transport bars, timeline editors, or Set In/Set Out/Clear controls.
6. NLE controls are hidden by default. Never add a client-only switch that can bypass bridge verification.
7. NLE controls may appear only after a supported host launch plus valid `BRIDGE_SHARED_TOKEN` verification and a backend-issued session.
8. Never report processing, export, or timeline insertion success without a real output/host response.

## Existing UI/API integration points

- `POST /api/cutout`: multipart fields `file`, `quality` (`Fast` or `Better`), `backdrop` (`Alpha`, `Green`, `White`, `Black`).
- `POST /api/video/validate`: multipart field `file`; validation/staging only. Do not treat this response as alpha-video output.
- `POST /api/ai/run`: multipart fields `provider`, `mode`, `prompt`, and repeated `references` (maximum four).
- `GET /api/bridge?bridge=<resolve|premiere|ae|capcut>&bridge_token=<server-shared-token>`: verifies launch context and issues a session.
- `GET /api/nle/tracks`: requires a valid bridge context/session according to the backend implementation.
- `POST /api/nle/insert`: requires query launch context, `X-Bridge-Session`, multipart `track` (`V1`–`V6`) and processed `asset`.

## Work still required by Antigravity/native backend

- Implement actual AI provider adapters and secure server-side secret management for Bria, Leonardo v2, OpenAI, Gemini, AIML API, and Groq Better mode. Normalize provider outputs and return actionable provider/key errors.
- Implement the Upscale / Clean processing pipeline.
- Implement real video segmentation, temporal consistency, alpha-video encoding/export, and only then enable Download Alpha when a verified output file exists.
- Implement separate host adapters for DaVinci Resolve, Premiere Pro, After Effects, and CapCut. Stage the real asset through each host's supported plugin/IPC mechanism and report insertion only after host acknowledgement.
- Keep the bridge auth/session checks on the backend. A URL query alone or a frontend preview flag must never activate the NLE controls.
- Add browser end-to-end tests for upload, comparison, theme, provider restriction, bridge hidden/verified states, and disabled export states.

## Run

```bash
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 49152
```

Open `http://127.0.0.1:49152`.

## Current verification

```bash
node --check frontend/app.js
python -m compileall -q backend
PYTHONPATH=. pytest -v
```

Latest run: JavaScript syntax passed, Python compilation passed, 11 backend tests passed.
