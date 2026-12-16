# AlphaCut AI Studio

AlphaCut is a local-first creative workspace with an interactive browser UI, a FastAPI backend and a Flutter shell. This milestone delivers the 0.3.0 three-mode UI/UX handoff.

## Run the browser workspace

1. Create and activate a Python virtual environment.
2. Install dependencies with `pip install -r requirements.txt`.
3. Copy `.env.example` to `.env` only when configuring optional integrations. Local cutout does not require provider keys.
4. Start the app:

   ```bash
   uvicorn backend.main:app --host 127.0.0.1 --port 49152
   ```

5. Open `http://127.0.0.1:49152`.

## UI features

- Three workspaces: `image`, `Video`, and `AI Mode`.
- Four live accent themes, responsive dark obsidian/charcoal surfaces, and interactive controls.
- Image/video file selection and drag/drop, image comparison, ratio and backdrop controls.
- AI workflow cards, provider/quality selection, camera/look presets, and up to four reference images.
- Verified NLE bridge controls only; standalone launch keeps them hidden.

## Strict rules

- Image upload maximum: 25 MiB.
- Video upload maximum: strictly less than 50 MiB; `>= 50 MiB` is rejected.
- Local ONNX image cutout is independent of cloud API keys.
- No geometric/oval/circular fallback masks.
- Groq is Better-only; Fast is unavailable for Groq.
- Video preview uses only an icon-only Play/Pause control.
- No timeline editor or Set In/Set Out/Clear controls.
- NLE controls remain hidden unless a supported NLE launch context is verified by the backend.
- No credit counters, fake paywalls, or hardcoded secrets.

## Processing status

The browser UI is fully interactive. The local image cutout and video upload validation routes are connected. AI generation depends on real server-side provider adapters and configured credentials. Upscale / Clean, video segmentation/alpha export, and host-specific timeline insertion still require backend/native implementations. The UI reports these boundaries honestly and never fabricates outputs.

See `ANTIGRAVITY_HANDOFF.md` for the integration contract and remaining engineering work. See `BUILD_STATUS.md` for verification.

## Tests

```bash
node --check frontend/app.js
python -m compileall -q backend
PYTHONPATH=. pytest -v
```
