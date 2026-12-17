import os
os.environ["MAX_VIDEO_BYTES"]="52428800"
from backend.video_engine import validate_video, VideoRejected
from backend.cutout_engine import composite_rgba
from backend.providers_client import route_ai, ProviderUnavailable
from PIL import Image
from io import BytesIO
import pytest

def test_video_rejects_exactly_50mb():
    with pytest.raises(VideoRejected): validate_video("clip.mp4",50*1024*1024)

def test_video_accepts_under_limit():
    assert validate_video("clip.webm",50*1024*1024-1)

def test_video_extension_validation():
    with pytest.raises(VideoRejected): validate_video("clip.avi",10)

def test_fast_defaults_to_groq_and_better_defaults_to_bria():
    from backend.ai_providers import (
        BETTER_MODE_PROVIDERS,
        DEFAULT_PROVIDER_BY_MODE,
        ENHANCEMENT_PROVIDERS,
        FAST_MODE_PROVIDERS,
        smart_switch_status,
    )

    assert DEFAULT_PROVIDER_BY_MODE == {"Fast": "groq", "Better": "bria"}
    assert FAST_MODE_PROVIDERS[0] == "groq"
    assert BETTER_MODE_PROVIDERS[0] == "bria"
    assert "bria" in ENHANCEMENT_PROVIDERS
    status = smart_switch_status()
    assert status["defaults"] == {"Fast": "Groq", "Better": "Bria"}
    assert "local onnx" in status["chains"]["Fast"]
    assert "local onnx" in status["chains"]["Better"]

def test_composite_alpha_passthrough():
    im=Image.new("RGBA",(2,2),(10,20,30,100)); b=BytesIO(); im.save(b,format="PNG")
    assert composite_rgba(b.getvalue(),"Alpha")==b.getvalue()

def test_no_geometric_fallback_contract():
    from backend.cutout_engine import MODEL_BY_QUALITY
    assert MODEL_BY_QUALITY=={"Fast":"isnet-general-use","Better":"birefnet-general"}

def test_bridge_fails_closed_without_configured_shared_token(monkeypatch):
    from fastapi import Request
    from backend.config import get_settings
    from backend.nle_bridge import bridge_context
    monkeypatch.delenv('BRIDGE_SHARED_TOKEN', raising=False)
    get_settings.cache_clear()
    scope = {'type': 'http', 'method': 'GET', 'path': '/api/bridge', 'query_string': b'bridge=resolve&bridge_token=anything', 'headers': [], 'server': ('127.0.0.1', 49152), 'client': ('127.0.0.1', 1234), 'scheme': 'http'}
    request = Request(scope)
    assert bridge_context(request)['active'] is False
    get_settings.cache_clear()


def test_bridge_requires_matching_shared_token(monkeypatch):
    from fastapi import Request
    from backend.config import get_settings
    from backend.nle_bridge import bridge_context
    monkeypatch.setenv('BRIDGE_SHARED_TOKEN', 'expected-secret')
    get_settings.cache_clear()
    def request(token):
        scope = {'type': 'http', 'method': 'GET', 'path': '/api/bridge', 'query_string': f'bridge=resolve&bridge_token={token}'.encode(), 'headers': [], 'server': ('127.0.0.1', 49152), 'client': ('127.0.0.1', 1234), 'scheme': 'http'}
        return Request(scope)
    assert bridge_context(request('wrong'))['active'] is False
    assert bridge_context(request('expected-secret'))['active'] is True
    get_settings.cache_clear()


def test_bridge_session_exposes_tracks_and_standalone_stays_inactive(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    from pathlib import Path
    monkeypatch.setenv("BRIDGE_SHARED_TOKEN", "valid-bridge-token")
    from backend.config import get_settings
    get_settings.cache_clear()
    client = TestClient(app)
    standalone = client.get("/api/bridge")
    assert standalone.status_code == 200
    assert standalone.json()["active"] is False
    launched = client.get("/api/bridge?bridge=resolve&bridge_token=valid-bridge-token")
    data = launched.json()
    assert data["active"] is True
    assert data["host"] == "resolve"
    assert data["available_tracks"] == [f"V{i}" for i in range(1, 7)]
    assert data["session_id"]
    assert data["adapter_available"] is False
    tracks = client.get(
        "/api/nle/tracks?bridge=resolve&bridge_token=valid-bridge-token",
        headers={"X-Bridge-Session": data["session_id"]},
    )
    assert tracks.status_code == 200
    assert tracks.json()["tracks"] == data["available_tracks"]
    # The static UI markup keeps the bridge-only controls hidden by default.
    html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text()
    assert 'id="bridgeControls" class="bridge-controls hidden"' in html
    get_settings.cache_clear()


def test_nle_insert_requires_verified_session_and_real_adapter(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.config import get_settings
    monkeypatch.setenv("BRIDGE_SHARED_TOKEN", "valid-bridge-token")
    get_settings.cache_clear()
    client = TestClient(app)
    asset = {"asset": ("cutout.png", b"not-a-real-png-but-an-upload", "image/png")}
    denied = client.post(
        "/api/nle/insert?bridge=resolve&bridge_token=valid-bridge-token",
        data={"track": "V1"}, files=asset,
    )
    assert denied.status_code == 403
    launch = client.get("/api/bridge?bridge=resolve&bridge_token=valid-bridge-token").json()
    headers = {"X-Bridge-Session": launch["session_id"]}
    unavailable = client.post(
        "/api/nle/insert?bridge=resolve&bridge_token=valid-bridge-token",
        data={"track": "V1"}, files=asset, headers=headers,
    )
    assert unavailable.status_code == 501
    assert "adapter is not installed" in unavailable.json()["detail"]
    invalid_track = client.post(
        "/api/nle/insert?bridge=resolve&bridge_token=valid-bridge-token",
        data={"track": "A1"}, files=asset, headers=headers,
    )
    assert invalid_track.status_code == 400
    get_settings.cache_clear()


def test_nle_insert_rejects_missing_processed_asset(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.config import get_settings
    monkeypatch.setenv("BRIDGE_SHARED_TOKEN", "valid-bridge-token")
    get_settings.cache_clear()
    client = TestClient(app)
    launch = client.get("/api/bridge?bridge=premiere&bridge_token=valid-bridge-token").json()
    response = client.post(
        "/api/nle/insert?bridge=premiere&bridge_token=valid-bridge-token",
        data={"track": "V2"},
        files={"asset": ("empty.png", b"", "image/png")},
        headers={"X-Bridge-Session": launch["session_id"]},
    )
    assert response.status_code == 400
    get_settings.cache_clear()


def test_ui_typography_banner_and_plugin_icon_contract():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")
    js = (root / "frontend" / "app.js").read_text(encoding="utf-8")

    expected_font = "'SF Pro Display', 'SF Pro Text', 'Inter', -apple-system, BlinkMacSystemFont, sans-serif"
    assert expected_font in css
    assert "ui-monospace" not in css
    assert "Arial" not in css
    assert "White / Gray" not in html and "White / Gray" not in css and "White / Gray" not in js

    assert "Alphacut AI Studio." in html
    assert "Install DaVinci Resolve | Premiere Pro | After Effects | CapCut - plugin" in html
    assert html.count("png · jpg · webp · video") == 2
    assert 'id="topPluginBtn" class="plugin-icon-only hidden"' in html
    assert 'id="bridgeControls" class="bridge-controls hidden"' in html
    assert "nlePromoBanner" in js and "topPluginBtn" in js


def _sample_rgba_png(size: tuple[int, int] = (32, 32)) -> bytes:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(8, size[0] - 8):
        for y in range(8, size[1] - 8):
            im.putpixel((x, y), (40, 180, 140, 255))
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_hardware_vram_tiers_and_system_memory(monkeypatch):
    from backend.config import get_settings
    from backend.cutout_engine import detect_hardware_profile

    for vram, expected_tier in [("4.0", "4gb-minimum"), ("8.0", "6-8gb-recommended"), ("16.0", "12gb+-batch")]:
        monkeypatch.setenv("ALPHACUT_VRAM_GB", vram)
        get_settings.cache_clear()
        profile = detect_hardware_profile()
        assert profile["tier"] == expected_tier
        assert profile["system_ram_gb"] > 0

    monkeypatch.setenv("ALPHACUT_VRAM_GB", "0")
    monkeypatch.setenv("ALPHACUT_DEVICE", "cpu")
    get_settings.cache_clear()
    cpu_profile = detect_hardware_profile()
    assert cpu_profile["active_provider"] == "CPUExecutionProvider"
    assert cpu_profile["tier"] == "system-memory"
    monkeypatch.delenv("ALPHACUT_DEVICE", raising=False)
    monkeypatch.delenv("ALPHACUT_VRAM_GB", raising=False)
    get_settings.cache_clear()


def test_local_enhancement_upscale_clean_and_api_enhance():
    from fastapi.testclient import TestClient
    from backend.main import app, DATA
    from backend.cutout_engine import enhance_image_local

    src_bytes = _sample_rgba_png((40, 40))
    enhanced_bytes, meta = enhance_image_local(src_bytes, upscale_factor=2.0, preserve_alpha=True)
    enhanced = Image.open(BytesIO(enhanced_bytes))
    assert enhanced.size == (80, 80)
    assert enhanced.mode == "RGBA"
    assert enhanced.getpixel((0, 0))[3] == 0
    assert enhanced.getpixel((40, 40))[3] == 255
    assert meta["scale_applied"] == 2.0

    client = TestClient(app)
    resp = client.post(
        "/api/cutout",
        data={"quality": "Upscale / Clean", "backdrop": "Alpha"},
        files={"file": ("subject.png", src_bytes, "image/png")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["meta"]["quality"] == "Upscale / Clean"
    (DATA / data["filename"]).unlink(missing_ok=True)

    enh_resp = client.post(
        "/api/enhance",
        data={"provider": "Local GPU", "upscale_factor": "2.0"},
        files={"file": ("subject.png", src_bytes, "image/png")},
    )
    assert enh_resp.status_code == 200
    enh_data = enh_resp.json()
    assert enh_data["offline_fallback"] is True
    assert enh_data["provider"] == "Local ONNX"
    (DATA / enh_data["filename"]).unlink(missing_ok=True)


def test_unified_smart_switcher_fast_groq_and_better_bria(monkeypatch):
    import base64
    import httpx
    from backend.ai_providers import ProviderUnavailable, route_ai
    from backend.config import get_settings
    from backend.main import DATA

    sample = _sample_rgba_png((40, 40))
    sample_b64 = base64.b64encode(sample).decode("ascii")

    # 1. With no keys configured and no reference image: fail cleanly without fabricating images.
    for env in (
        "BRIA_API_KEY",
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "LEONARDO_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "AIML_API_KEY",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
        "KAGGLE_API_KEY",
        "TINYFISH_API_KEY",
    ):
        monkeypatch.setenv(env, "")
    monkeypatch.setenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("FAST_MODE_DEFAULT_PROVIDER", "groq")
    monkeypatch.setenv("AI_MODE_DEFAULT_PROVIDER", "bria")
    get_settings.cache_clear()

    with pytest.raises(ProviderUnavailable, match="Upload an image"):
        route_ai("Auto", "Fast", "neon portrait", workflow="Generate & Motion")
    with pytest.raises(ProviderUnavailable, match="Upload an image"):
        route_ai("Auto", "Better", "neon portrait", workflow="Generate & Motion")

    # 2. Fast Mode default = Groq first -> smart-chains into OpenAI pixel renderer.
    monkeypatch.setenv("GROQ_API_KEY", "groq-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "oa-secret")
    monkeypatch.setenv("BRIA_API_KEY", "bria-secret")
    get_settings.cache_clear()

    fast_calls = []

    def fast_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        fast_calls.append(url)
        if "api.groq.com" in url:
            return httpx.Response(200, json={"choices": [{"message": {"content": "Crisp neon cyberpunk skyline directive"}}]})
        if "api.openai.com" in url:
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(fast_handler)) as mock_client:
        fast_res = route_ai("Auto", "Fast", "neon skyline", workflow="Generate & Motion", client=mock_client)
    assert fast_res["ok"] is True
    assert fast_res["provider"] == "Groq + OpenAI"
    assert "Crisp neon cyberpunk skyline directive" == fast_res["groq_directive"]
    assert any("api.groq.com" in u for u in fast_calls)
    (DATA / fast_res["filename"]).unlink(missing_ok=True)

    # 3. Groq 429 rate-limit automatically smart-switches to OpenAI seamlessly.
    def rate_limit_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.groq.com" in url:
            return httpx.Response(429, json={"error": "rate limit"})
        if "api.openai.com" in url:
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(rate_limit_handler)) as mock_client:
        failover_res = route_ai("Auto", "Fast", "minimalist chair", workflow="Generate & Motion", client=mock_client)
    assert failover_res["provider"] == "OpenAI"
    assert any(item["provider"] == "groq" for item in failover_res["switched_from"])
    (DATA / failover_res["filename"]).unlink(missing_ok=True)

    # 4. Better Mode default = Bria AI first (including remove-bg.bria.ai workflows), with 429 failover.
    bria_calls = []

    def better_bria_handler(request: httpx.Request) -> httpx.Response:
        bria_calls.append(str(request.url))
        if request.url.path == "/v2/image/edit/remove_background/guided":
            return httpx.Response(404)
        if request.url.path == "/v2/image/edit/remove_background":
            return httpx.Response(200, json={"result": {"image_url": "https://cdn.example/bria-cut.png"}})
        if str(request.url) == "https://cdn.example/bria-cut.png":
            return httpx.Response(200, content=sample)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(better_bria_handler)) as mock_client:
        better_res = route_ai("Auto", "Better", "remove background only the subject", references=[sample], workflow="Smart Edit & Multi-Ref", client=mock_client)
    assert better_res["provider"] == "Bria"
    assert better_res["meta"]["remove_bg_web"] == "https://remove-bg.bria.ai/"
    assert any("/v2/image/edit/remove_background" in u for u in bria_calls)
    (DATA / better_res["filename"]).unlink(missing_ok=True)

    # 5. Better Mode Bria 429 cleanly smart-switches to OpenAI Better model.
    def better_failover_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "bria-api.com" in url:
            return httpx.Response(429, json={"error": "rate limit"})
        if "api.openai.com" in url:
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(better_failover_handler)) as mock_client:
        better_failover = route_ai("Bria", "Better", "luxury watch editorial", workflow="Generate & Motion", client=mock_client)
    assert better_failover["provider"] == "OpenAI"
    assert better_failover["model"] == "gpt-image-1"
    assert any(item["provider"] == "bria" for item in better_failover["switched_from"])
    (DATA / better_failover["filename"]).unlink(missing_ok=True)

    get_settings.cache_clear()


def test_image_enhancement_includes_bria_and_offline_fallback(monkeypatch):
    import httpx
    from backend.config import get_settings
    from backend.main import DATA
    from backend.providers_client import route_ai

    src_bytes = _sample_rgba_png((300, 300))

    # 1. Offline / unconfigured keys in Upscale & Enhance fall back cleanly to Local ONNX.
    for env in (
        "BRIA_API_KEY",
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "LEONARDO_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "AIML_API_KEY",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
    ):
        monkeypatch.setenv(env, "")
    get_settings.cache_clear()

    fallback_res = route_ai("Auto", "Fast", "", references=[src_bytes], workflow="Upscale & Enhance")
    assert fallback_res["ok"] is True
    assert fallback_res["offline_fallback"] is True
    assert fallback_res["provider"] == "Local ONNX"
    (DATA / fallback_res["filename"]).unlink(missing_ok=True)

    # 2. Online Bria enhancement uses Bria v2 upscale endpoint + polling cleanly.
    monkeypatch.setenv("BRIA_API_KEY", "test-bria-secret")
    get_settings.cache_clear()
    out_png = _sample_rgba_png((64, 64))
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), request.headers.get("api_token"), request.headers.get("user-agent")))
        if request.url.path == "/v2/image/upscale/exact":
            return httpx.Response(202, json={"request_id": "req-1", "status_url": "https://engine.prod.bria-api.com/v2/status/req-1"})
        if request.url.path == "/v2/status/req-1":
            return httpx.Response(200, json={"status": "COMPLETED", "result": {"image_url": "https://cdn.example/out.png"}})
        if str(request.url) == "https://cdn.example/out.png":
            return httpx.Response(200, content=out_png)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        bria_res = route_ai("Bria", "Fast", "", references=[src_bytes], workflow="Upscale & Enhance", client=mock_client)

    assert bria_res["ok"] is True
    assert bria_res["provider"] == "Bria"
    assert bria_res["offline_fallback"] is False
    assert calls[0][1].endswith("/v2/image/upscale/exact")
    assert calls[0][2] == "test-bria-secret"
    assert calls[0][3].startswith("BriaSkills/")
    (DATA / bria_res["filename"]).unlink(missing_ok=True)
    get_settings.cache_clear()


def test_leonardo_v2_schema_and_all_fast_adapters(monkeypatch):
    import base64
    import httpx
    from backend.config import get_settings
    from backend.leonardo_client import LEONARDO_ALL_FAST_MODELS, build_v2_generation_payload
    from backend.main import DATA
    from backend.providers_client import route_ai
    from backend.supabase_client import record_job

    for model_name in (
        "flux-schnell",
        "lightning-xl",
        "motion_2.0-fast",
        "veo-3.1-fast-generate-001",
        "ltxv-2.3-fast",
        "hailuo-2_3-fast",
        "gemini-2.5-flash-image",
        "nano-banana-2-lite",
    ):
        assert model_name in LEONARDO_ALL_FAST_MODELS

    payload = build_v2_generation_payload(
        model="flux-schnell",
        prompt="cinematic watch",
        width=1024,
        height=1024,
        quantity=1,
        public=False,
        guidances={"image_reference": [{"image": {"id": "img-1", "type": "UPLOADED"}}]},
        style_ids=["style-1"],
        prompt_enhance="OFF",
        negative_prompt="blurry",
    )
    assert payload["model"] == "flux-schnell"
    assert payload["public"] is False
    assert payload["parameters"]["prompt"] == "cinematic watch"
    assert payload["parameters"]["guidances"]["image_reference"][0]["image"]["id"] == "img-1"
    assert payload["parameters"]["style_ids"] == ["style-1"]
    assert payload["parameters"]["prompt_enhance"] == "OFF"
    assert payload["parameters"]["negative_prompt"] == "blurry"

    sample = _sample_rgba_png((32, 32))
    sample_b64 = base64.b64encode(sample).decode("ascii")

    monkeypatch.setenv("LEONARDO_API_KEY", "leo-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "oa-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret")
    monkeypatch.setenv("AIML_API_KEY", "aiml-secret")
    get_settings.cache_clear()

    def multi_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/rest/v2/generations"):
            return httpx.Response(200, json={"generate": {"generationId": "gen-fast-1"}})
        if url.endswith("/api/rest/v1/generations/gen-fast-1"):
            return httpx.Response(200, json={"generations_by_pk": {"status": "COMPLETE", "generated_images": [{"id": "i1", "url": "https://cdn.example/leo.png"}]}})
        if url == "https://cdn.example/leo.png":
            return httpx.Response(200, content=sample)
        if url == "https://api.openai.com/v1/images/generations":
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": sample_b64}}]}}]})
        if url == "https://api.aimlapi.com/v1/images/generations":
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(multi_handler)) as mock_client:
        for prov in ("Leonardo v2", "OpenAI", "Gemini", "AIML"):
            res = route_ai(prov, "Fast", "editorial studio lighting", workflow="Generate & Motion", fast_model="flux-schnell", client=mock_client)
            assert res["ok"] is True
            assert res["provider"] == prov
            (DATA / res["filename"]).unlink(missing_ok=True)

    # Supabase offline / unconfigured fallback stays silent and local-only.
    rec = record_job("cutout", "Fast", "local-onnx", "completed", {"tier": "system-memory"})
    assert rec == {"recorded": False, "mode": "local-only", "fallback": True}
    get_settings.cache_clear()


def test_cloud_storage_50mb_limit_and_s3_endpoint(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.config import get_settings
    from backend.main import app
    from backend.supabase_client import (
        CloudStorageLimitError,
        derive_s3_endpoint,
        validate_cloud_file_size,
    )

    assert derive_s3_endpoint("https://projref.supabase.co") == "https://projref.storage.supabase.co/storage/v1/s3"
    validate_cloud_file_size(50 * 1024 * 1024)
    with pytest.raises(CloudStorageLimitError):
        validate_cloud_file_size(50 * 1024 * 1024 + 1)

    client = TestClient(app)
    oversized = b"x" * (50 * 1024 * 1024 + 1)
    resp = client.post(
        "/api/storage/stage",
        data={"purpose": "online-analysis"},
        files={"file": ("too_big.png", oversized, "image/png")},
    )
    assert resp.status_code == 413
    get_settings.cache_clear()


def test_supabase_bucket_upload_preview_vs_download_and_6h_cleanup(monkeypatch, tmp_path):
    import json
    import time
    import httpx
    from fastapi.testclient import TestClient
    from backend import supabase_client as sc
    from backend.config import get_settings
    from backend.main import app, DATA

    monkeypatch.setattr(sc, "TRACKING_FILE", tmp_path / "cloud_downloads.json")
    monkeypatch.setenv("SUPABASE_URL", "https://alphacuttest.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    monkeypatch.setenv("SUPABASE_BUCKET", "alphacut-outputs")
    monkeypatch.setenv("DOWNLOAD_DELETE_HOURS", "6")
    get_settings.cache_clear()

    requests_seen = []
    bucket_created = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bucket_created
        url = str(request.url)
        body = request.content.decode("utf-8", errors="ignore") if request.content else ""
        requests_seen.append((request.method, request.url.path, body))

        if request.method == "GET" and request.url.path == "/storage/v1/bucket/alphacut-outputs":
            return httpx.Response(200, json={"id": "alphacut-outputs"}) if bucket_created else httpx.Response(404, json={"error": "not found"})
        if request.method == "POST" and request.url.path == "/storage/v1/bucket":
            payload = json.loads(body)
            assert payload["file_size_limit"] == 50 * 1024 * 1024
            bucket_created = True
            return httpx.Response(201, json={"name": "alphacut-outputs"})
        if request.method == "POST" and request.url.path.startswith("/storage/v1/object/alphacut-outputs/"):
            return httpx.Response(200, json={"Key": "alphacut-outputs/obj"})
        if request.method == "POST" and request.url.path.startswith("/storage/v1/object/sign/"):
            return httpx.Response(200, json={"signedURL": "/object/sign/alphacut-outputs/test?token=abc"})
        if request.method == "DELETE" and request.url.path == "/storage/v1/object/alphacut-outputs":
            return httpx.Response(200, json=[{"name": "deleted"}])
        return httpx.Response(404)

    sample = _sample_rgba_png((32, 32))
    local_name = "test_cloud_tracked_asset.png"
    (DATA / local_name).write_bytes(sample)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
            up = sc.upload_cloud_file(
                sample,
                "render.png",
                content_type="image/png",
                purpose="ai-mode",
                local_filename=local_name,
                client=mock_client,
            )
            assert up["uploaded"] is True
            assert up["bucket"] == "alphacut-outputs"
            assert up["delete_after_download_hours"] == 6
            assert bucket_created is True

            # Before download: never auto-deleted even 8 hours after upload.
            before_dl = sc.cleanup_expired_cloud_downloads(6, now=time.time() + 8 * 3600, client=mock_client)
            assert before_dl["deleted"] == 0

            # Preview (?preview=1) must NOT start the 6-hour post-download timer.
            api_client = TestClient(app)
            prev_resp = api_client.get(f"/api/download/{local_name}?preview=1")
            assert prev_resp.status_code == 200
            tracked_after_preview = sc.list_tracked_cloud_objects()
            assert tracked_after_preview[0]["downloaded_at"] is None

            # Genuine download DOES start the 6-hour post-download timer.
            dl_resp = api_client.get(f"/api/download/{local_name}")
            assert dl_resp.status_code == 200
            dl_ts = sc.list_tracked_cloud_objects()[0]["downloaded_at"]
            assert dl_ts is not None

            # At 5h59m after download: still retained.
            too_early = sc.cleanup_expired_cloud_downloads(6, now=dl_ts + 5 * 3600 + 59 * 60, client=mock_client)
            assert too_early["deleted"] == 0

            # Past 6h after download: removed cleanly from Supabase bucket & local cache.
            expired = sc.cleanup_expired_cloud_downloads(6, now=dl_ts + 6 * 3600 + 5, client=mock_client)
            assert expired["deleted"] == 1
            assert expired["deleted_objects"] == [up["object_path"]]
            assert not (DATA / local_name).exists()
            assert any(m == "DELETE" and p == "/storage/v1/object/alphacut-outputs" for m, p, _ in requests_seen)
    finally:
        (DATA / local_name).unlink(missing_ok=True)
        get_settings.cache_clear()


def test_local_cutout_never_forces_cloud_storage(monkeypatch):
    from fastapi.testclient import TestClient
    from backend import supabase_client as sc
    from backend.main import app, DATA

    called = False

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Cloud storage must not be called for standalone local operations.")

    monkeypatch.setattr(sc, "upload_cloud_file", fail_if_called)
    src = _sample_rgba_png((32, 32))
    client = TestClient(app)
    resp = client.post(
        "/api/cutout",
        data={"quality": "Upscale / Clean", "backdrop": "Alpha"},
        files={"file": ("local_only.png", src, "image/png")},
    )
    assert resp.status_code == 200
    assert called is False
    (DATA / resp.json()["filename"]).unlink(missing_ok=True)


def test_nvidia_strict_two_model_lock_and_installer_manifest():
    from pathlib import Path
    import json
    from backend.nvidia_local import (
        ALLOWED_NVIDIA_MODELS,
        NVIDIA_BETTER_MODEL,
        NVIDIA_FAST_MODEL,
        NvidiaLocalError,
        nvidia_local_status,
        select_nvidia_model_for_mode,
        validate_nvidia_model,
    )
    from scripts.install_nvidia_local import validate_requested_models

    assert ALLOWED_NVIDIA_MODELS == (
        "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B",
        "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1",
    )
    with pytest.raises(NvidiaLocalError):
        validate_nvidia_model("nvidia/Llama-3.1-Nemotron-70B-Instruct")
    with pytest.raises(ValueError):
        validate_requested_models(["meta-llama/Llama-3.3-70B-Instruct"])

    assert select_nvidia_model_for_mode("Fast")[0] == NVIDIA_FAST_MODEL
    assert select_nvidia_model_for_mode("Better")[0] == NVIDIA_BETTER_MODEL
    assert select_nvidia_model_for_mode("Upscale / Clean")[0] == NVIDIA_BETTER_MODEL

    manifest_path = Path(__file__).resolve().parents[2] / "models" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["strict_two_model_lock"] is True
    assert manifest["allowed_models"] == list(ALLOWED_NVIDIA_MODELS)
    status = nvidia_local_status()
    assert status["strict_two_model_lock"] is True


def test_nvidia_two_models_wired_across_image_video_and_ai_modes(monkeypatch):
    import json
    import httpx
    from fastapi.testclient import TestClient
    from backend.config import get_settings
    from backend.cutout_engine import enhance_image_local
    from backend.main import app, DATA
    from backend.ai_providers import route_ai

    sample = _sample_rgba_png((40, 40))
    seen_models = []

    def nv_handler(request: httpx.Request) -> httpx.Response:
        if request.url.port in {49160, 49161} and request.url.path.endswith("/chat/completions"):
            payload = json.loads(request.content.decode("utf-8"))
            seen_models.append((request.url.port, payload["model"]))
            if payload["model"] == "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B":
                return httpx.Response(200, json={"choices": [{"message": {"content": "Fast Bolt-E4B subject isolation directive"}}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "Better Nano-VL-8B multimodal sharpness & edge clarity guidance"}}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(nv_handler)) as mock_client:
        # 1. Upscale / Clean routes cleanly through Nano-VL-8B-V1 + real local enhancement.
        enh_bytes, enh_meta = enhance_image_local(sample, upscale_factor=2.0, nvidia_client=mock_client)
        assert enh_meta["nvidia_model"] == "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
        assert enh_meta["nvidia_active"] is True
        assert "Nano-VL-8B" in enh_meta["nvidia_guidance"]
        assert Image.open(BytesIO(enh_bytes)).size == (80, 80)

        # 2. Fast AI Mode via NVIDIA Local invokes Bolt-E4B + real Local ONNX cutout/guidance cleanly.
        # Avoid downloading multi-hundred-MB rembg weights in unit tests by mocking ONNX cutout only in this call.
        from backend import providers_client as pc
        orig_process = pc.process_image_local
        monkeypatch.setattr(
            pc,
            "process_image_local",
            lambda img_bytes, quality="Fast", backdrop="Alpha": (
                sample,
                {"quality": quality, "model": "isnet-general-use" if quality == "Fast" else "birefnet-general", "tier": "test"},
            ),
        )
        nv_fast = route_ai("NVIDIA Local", "Fast", "clean neon portrait", references=[sample], workflow="Smart Edit & Multi-Ref", client=mock_client)
        monkeypatch.setattr(pc, "process_image_local", orig_process)
        assert nv_fast["nvidia_active"] is True
        assert nv_fast["nvidia_model"] == "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
        assert "Bolt-E4B" in nv_fast["nvidia_guidance"]
        (DATA / nv_fast["filename"]).unlink(missing_ok=True)

        # 3. Better AI Mode via NVIDIA Local invokes Nano-VL-8B-V1 cleanly.
        nv_better = route_ai("NVIDIA Local", "Better", "", references=[sample], workflow="Upscale & Enhance", client=mock_client)
        assert nv_better["nvidia_active"] is True
        assert nv_better["nvidia_model"] == "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
        (DATA / nv_better["filename"]).unlink(missing_ok=True)

    assert (49160, "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B") in seen_models
    assert (49161, "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1") in seen_models

    # 4. Video mode (< 50 MB) reports exact NVIDIA model assignment cleanly via API.
    client = TestClient(app)
    resp_fast = client.post("/api/video/validate", data={"quality": "Fast"}, files={"file": ("clip.mp4", b"0" * 128, "video/mp4")})
    assert resp_fast.status_code == 200
    assert resp_fast.json()["nvidia_model"] == "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"

    resp_better = client.post("/api/video/validate", data={"quality": "Better"}, files={"file": ("clip.mp4", b"0" * 128, "video/mp4")})
    assert resp_better.status_code == 200
    assert resp_better.json()["nvidia_model"] == "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"

    # Clean up staged test video artifacts created inside DATA.
    for path in DATA.glob("*_clip.mp4"):
        path.unlink(missing_ok=True)
    get_settings.cache_clear()


def test_nvidia_installed_count_locate_download_missing_and_blurry_ad(monkeypatch, tmp_path):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from backend.config import get_settings
    from backend import nvidia_local as nl
    from backend.main import app

    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")

    # Blurry fade-in & blurry fade-out + NVIDIA count & Locate/Download markup checks.
    assert "promoCopyPrimary" in html and "promoCopySecondary" in html
    assert "nvidiaModelCount" in html
    assert 'data-nv-locate="nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"' in html
    assert 'data-nv-download="nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"' in html
    assert "@keyframes promoBlurIn" in css
    assert "filter: blur(8px);" in css
    assert ".nle-promo-banner:not(.is-visible) .promo-copy" in css

    # Use isolated temp models directory so real workspace manifest stays clean.
    models_tmp = tmp_path / "models"
    models_tmp.mkdir()
    monkeypatch.setenv("NVIDIA_MODELS_DIR", str(models_tmp))
    get_settings.cache_clear()

    client = TestClient(app)
    s0 = client.get("/api/nvidia/status").json()
    assert s0["installed_count"] == 0
    assert s0["total_count"] == 2
    assert s0["installed_ratio"] == "0 / 2"
    assert len(s0["remaining_models"]) == 2

    # Invalid path is rejected cleanly.
    bad_loc = client.post(
        "/api/nvidia/locate",
        data={"model_id": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B", "local_path": str(tmp_path / "missing")},
    )
    assert bad_loc.status_code == 400

    # Create a real local weight file in a custom folder and Locate it -> 1 / 2 installed.
    custom_bolt = tmp_path / "existing_bolt"
    custom_bolt.mkdir()
    bolt_file = custom_bolt / "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf"
    bolt_file.write_bytes(b"gguf-data")

    loc_ok = client.post(
        "/api/nvidia/locate",
        data={"model_id": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B", "local_path": str(custom_bolt)},
    )
    assert loc_ok.status_code == 200
    assert loc_ok.json()["status"]["installed_count"] == 1
    assert loc_ok.json()["status"]["installed_ratio"] == "1 / 2"

    # Calling download for missing skips the already-installed model cleanly (only targets Nano-VL).
    import scripts.install_nvidia_local as installer
    called_targets = []
    monkeypatch.setattr(installer, "install_models", lambda targets, download=False, use_fp4_vl=False: called_targets.append(list(targets)))
    dl_res = nl.start_download_missing_models(None, run_async=False)
    assert dl_res["skipped_already_installed"] == ["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]
    assert dl_res["target_models"] == ["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]
    assert called_targets == [["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]]

    # Locating the second model completes 2 / 2 without downloading anything further.
    custom_vl = tmp_path / "existing_vl"
    custom_vl.mkdir()
    (custom_vl / "model.safetensors").write_bytes(b"vl-safetensors")
    loc_vl = client.post(
        "/api/nvidia/locate",
        data={"model_id": "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1", "local_path": str(custom_vl)},
    )
    assert loc_vl.status_code == 200
    assert loc_vl.json()["status"]["installed_ratio"] == "2 / 2"
    dl_done = client.post("/api/nvidia/download", data={"model_id": ""}).json()
    assert dl_done["already_complete"] is True
    assert dl_done["target_models"] == []
    assert bolt_file.read_bytes() == b"gguf-data"  # Existing weights untouched.

    monkeypatch.delenv("NVIDIA_MODELS_DIR", raising=False)
    get_settings.cache_clear()


def test_system_capabilities_probe_and_compatibility_matching():
    from fastapi.testclient import TestClient
    from backend import nvidia_local as nl
    from backend.main import app

    client = TestClient(app)
    resp = client.get("/api/system/capabilities")
    assert resp.status_code == 200
    caps = resp.json()
    assert caps["ok"] is True
    assert "cpu" in caps and caps["cpu"]["logical_cores"] >= 1
    assert caps["cpu"]["total_ram_gb"] > 0
    assert "gpu" in caps and isinstance(caps["gpu"]["onnx_providers"], list)
    assert "disk" in caps and caps["disk"]["free_gib"] >= 0
    assert set(caps["models"].keys()) == set(nl.ALLOWED_NVIDIA_MODELS)

    # NVIDIA status also embeds detected hardware capabilities.
    nv_status = client.get("/api/nvidia/status").json()
    assert "capabilities" in nv_status

    # Verify compatibility tiers: compatible (16 GB NVIDIA), partial_warning (4 GB NVIDIA), incompatible (non-NVIDIA).
    strong_caps = {
        "cpu": {"physical_cores": 8, "logical_cores": 16, "total_ram_gb": 32.0},
        "gpu": {"name": "NVIDIA RTX 4080", "vendor": "NVIDIA", "vram_gb": 16.0, "cuda_available": True},
        "disk": {"free_gib": 80.0},
    }
    assert nl.assess_model_compatibility(strong_caps, "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B")["match_status"] == "compatible"
    assert nl.assess_model_compatibility(strong_caps, "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1")["match_status"] == "compatible"

    mid_caps = {
        "cpu": {"physical_cores": 4, "logical_cores": 8, "total_ram_gb": 16.0},
        "gpu": {"name": "NVIDIA RTX 3050", "vendor": "NVIDIA", "vram_gb": 4.0, "cuda_available": True},
        "disk": {"free_gib": 40.0},
    }
    assert nl.assess_model_compatibility(mid_caps, "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B")["match_status"] == "partial_warning"

    weak_caps = {
        "cpu": {"physical_cores": 2, "logical_cores": 4, "total_ram_gb": 8.0},
        "gpu": {"name": "AMD Radeon Graphics", "vendor": "AMD", "vram_gb": 0.5, "cuda_available": False},
        "disk": {"free_gib": 60.0},
    }
    assert nl.assess_model_compatibility(weak_caps, "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B")["match_status"] == "incompatible"
    assert nl.assess_model_compatibility(weak_caps, "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1")["match_status"] == "incompatible"


def test_three_dot_menu_plugins_download_icon_and_confirm_modal():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (root / "frontend" / "app.js").read_text(encoding="utf-8")

    # 3-dot menu button and popover sit in topbar and house Plugins + Offline NVIDIA Models.
    assert 'id="menuTrigger"' in html
    popover_start = html.index('id="moreMenuPopover"')
    popover_end = html.index("</header>", popover_start)
    popover_html = html[popover_start:popover_end]
    assert 'id="pluginsMenuSection"' in popover_html
    assert 'id="bridgeControls" class="bridge-controls hidden"' in popover_html
    assert 'id="nvidiaMenuSection"' in popover_html
    assert 'class="nv-dl-icon"' in popover_html
    assert 'id="nvidiaModelsPanel"' not in html

    # Confirmation modal shows hardware specs vs requirements before download.
    assert 'id="nvidiaConfirmModal"' in html
    assert 'id="confirmCompatBadge"' in html
    assert 'id="confirmUserCpu"' in html and 'id="confirmUserGpu"' in html and 'id="confirmUserVram"' in html
    assert 'id="confirmReqVram"' in html and 'id="confirmDownload"' in html
    assert "openConfirmDownloadModal(btn.dataset.nvDownload)" in js


def test_env_config_bucket_alignment_and_dynamic_cutout_settings(monkeypatch):
    from pathlib import Path
    from backend.config import get_settings
    from backend.cutout_engine import _resolve_onnx_model
    from backend.nvidia_local import MODEL_REQUIREMENTS, NVIDIA_BETTER_MODEL, NVIDIA_FAST_MODEL

    root = Path(__file__).resolve().parents[2]
    env_text = (root / ".env").read_text(encoding="utf-8")
    ex_text = (root / ".env.example").read_text(encoding="utf-8")
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")

    for txt in (env_text, ex_text):
        assert "HOST=127.0.0.1" in txt
        assert "PORT=49152" in txt
        assert "MAX_VIDEO_MB=50" in txt
        assert "MAX_VIDEO_BYTES=52428800" in txt
        assert "MAX_CLOUD_FILE_BYTES=52428800" in txt
        assert "AUTO_DELETE_HOURS=24" in txt
        assert "DOWNLOAD_DELETE_HOURS=6" in txt
        assert "SUPABASE_BUCKET=alphacut-outputs" in txt
        assert "FAST_MODE_DEFAULT_PROVIDER=groq" in txt
        assert "AI_MODE_DEFAULT_PROVIDER=bria" in txt
        assert "KAGGLE_SMALL_MODELS_ENABLED=true" in txt
        assert "KAGGLE_FAST_MODE_ONLY=true" in txt
        assert "KAGGLE_REQUIRES_INTERNET=true" in txt

    get_settings.cache_clear()
    s = get_settings()
    assert s.supabase_bucket == "alphacut-outputs"
    assert s.fast_mode_default_provider == "groq"
    assert s.ai_mode_default_provider == "bria"

    monkeypatch.setenv("OFFLINE_FAST_MODEL", "u2netp")
    monkeypatch.setenv("OFFLINE_BETTER_MODEL", "birefnet-general-lite")
    get_settings.cache_clear()
    assert _resolve_onnx_model("Fast") == "u2netp"
    assert _resolve_onnx_model("Better") == "birefnet-general-lite"
    get_settings.cache_clear()

    # Fallback specs in frontend/app.js align identically with backend/nvidia_local.py.
    assert MODEL_REQUIREMENTS[NVIDIA_FAST_MODEL]["required_ram_gb"] == 16.0
    assert MODEL_REQUIREMENTS[NVIDIA_BETTER_MODEL]["min_vram_gb"] == 8.0
    assert MODEL_REQUIREMENTS[NVIDIA_BETTER_MODEL]["required_ram_gb"] == 24.0
    assert "required_ram_gb: 16.0" in app_js
    assert "min_vram_gb: 8.0" in app_js and "required_ram_gb: 24.0" in app_js


def test_kaggle_fast_mode_only_online_only_routing(monkeypatch):
    import base64
    import httpx
    from backend.ai_providers import ProviderUnavailable, route_ai
    from backend.config import get_settings
    from backend.main import DATA

    sample = _sample_rgba_png((32, 32))
    sample_b64 = base64.b64encode(sample).decode("ascii")

    for env in ("BRIA_API_KEY", "GROQ_API_KEY", "LEONARDO_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("KAGGLE_SMALL_MODELS_ENABLED", "true")
    monkeypatch.setenv("KAGGLE_FAST_MODE_ONLY", "true")
    monkeypatch.setenv("KAGGLE_REQUIRES_INTERNET", "true")
    monkeypatch.setenv("KAGGLE_API_KEY", "kag-secret")
    monkeypatch.setenv("KAGGLE_BASE_URL", "https://www.kaggle.com/api/v1")
    monkeypatch.setenv("KAGGLE_INFERENCE_URL", "https://kaggle-infer.example/predict")
    monkeypatch.setenv("AIML_API_KEY", "aiml-secret")
    get_settings.cache_clear()

    # 1. Offline/error HEAD probe blocks Kaggle cleanly in Fast Mode.
    def offline_handler(request: httpx.Request) -> httpx.Response:
        if "kaggle.com" in str(request.url):
            raise httpx.ConnectError("offline")
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(offline_handler)) as off_client:
        with pytest.raises(ProviderUnavailable, match="active internet connection"):
            route_ai("Kaggle", "Fast", "sunset portrait", smart_switch=False, client=off_client)

    # 2. Online in Fast Mode runs Kaggle small model cleanly.
    def online_kaggle_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "kaggle.com" in url and request.method == "HEAD":
            return httpx.Response(200)
        if "kaggle-infer.example" in url:
            return httpx.Response(200, json={"b64_json": sample_b64})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(online_kaggle_handler)) as on_client:
        kag_res = route_ai("Kaggle", "Fast", "clean product shot", smart_switch=False, client=on_client)
    assert kag_res["ok"] is True
    assert kag_res["meta"]["provider"] == "Kaggle"
    assert kag_res["meta"]["fast_mode_only"] is True
    (DATA / kag_res["filename"]).unlink(missing_ok=True)

    # 3. Kaggle is strictly disabled/rejected in AI Mode (Better).
    with httpx.Client(transport=httpx.MockTransport(online_kaggle_handler)) as on_client:
        with pytest.raises(ProviderUnavailable, match="ONLY in Fast Mode"):
            route_ai("Kaggle", "Better", "clean product shot", client=on_client)

    # 4. AIML API works in BOTH Fast Mode and AI Mode (Better).
    def aiml_handler(request: httpx.Request) -> httpx.Response:
        if "api.aimlapi.com" in str(request.url):
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(aiml_handler)) as aiml_client:
        r_fast = route_ai("AIML", "Fast", "fast hero frame", smart_switch=False, client=aiml_client)
        r_better = route_ai("AIML", "Better", "studio editorial", smart_switch=False, client=aiml_client)
    assert r_fast["meta"]["model"] == "flux/schnell"
    assert r_better["meta"]["model"] == "flux-pro/v1.1"
    (DATA / r_fast["filename"]).unlink(missing_ok=True)
    (DATA / r_better["filename"]).unlink(missing_ok=True)
    get_settings.cache_clear()


def test_nvidia_auto_activate_on_locate_and_download(monkeypatch, tmp_path):
    import json
    from fastapi.testclient import TestClient
    from backend.ai_providers import ProviderUnavailable, route_ai
    from backend.config import get_settings
    from backend import nvidia_local as nl
    from backend.main import app

    models_tmp = tmp_path / "models_auto"
    models_tmp.mkdir()
    monkeypatch.setenv("NVIDIA_MODELS_DIR", str(models_tmp))
    monkeypatch.setenv("NVIDIA_AUTO_ACTIVATE_ON_DOWNLOAD", "true")
    get_settings.cache_clear()

    client = TestClient(app)

    # 1. Locating Bolt-E4B immediately marks it active in manifest & status without manual switching.
    bolt_dir = tmp_path / "bolt_weights"
    bolt_dir.mkdir()
    (bolt_dir / "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf").write_bytes(b"gguf-bytes")

    loc = client.post(
        "/api/nvidia/locate",
        data={"model_id": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B", "local_path": str(bolt_dir)},
    )
    assert loc.status_code == 200
    loc_data = loc.json()
    assert loc_data["auto_activated"] is True
    assert loc_data["activation"]["recommended_provider"] == "NVIDIA Local"
    assert loc_data["activation"]["recommended_quality"] == "Fast"
    assert loc_data["status"]["active_model"] == "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
    assert loc_data["status"]["fast_model"]["active"] is True

    manifest = json.loads((models_tmp / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["active_model"] == "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"

    # 2. Downloading Nano-VL-8B-V1 automatically stages and switches active model to Nano-VL-8B-V1.
    import scripts.install_nvidia_local as installer

    def fake_install(targets, download=False, use_fp4_vl=False):
        vl_dir = models_tmp / "Llama-3.1-Nemotron-Nano-VL-8B-V1"
        vl_dir.mkdir(parents=True, exist_ok=True)
        (vl_dir / "model.safetensors").write_bytes(b"vl-bytes")
        return {}

    monkeypatch.setattr(installer, "install_models", fake_install)
    dl = nl.start_download_missing_models("nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1", run_async=False)
    assert dl["ok"] is True
    assert dl["active_model"] == "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
    assert dl["download_job"]["auto_activated_model"] == "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
    assert dl["better_model"]["active"] is True

    # 3. Offline text-to-image / text-to-video returns an explicit unsupported notice when no ref image exists.
    for env in ("BRIA_API_KEY", "GROQ_API_KEY", "LEONARDO_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "AIML_API_KEY", "KAGGLE_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    get_settings.cache_clear()
    with pytest.raises(ProviderUnavailable, match="No offline diffusion or video-synthesis model is loaded"):
        route_ai("Auto", "Fast", "cinematic drone shot", workflow="Generate & Motion")

    monkeypatch.delenv("NVIDIA_MODELS_DIR", raising=False)
    get_settings.cache_clear()


def test_dynamic_mode_matrix_defaults_visibility_and_boundary_detection(monkeypatch):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw
    from backend.ai_providers import get_mode_model_matrix
    from backend.config import get_settings
    from backend.cutout_engine import _analyze_boundary_complexity
    from backend.main import DATA, app

    monkeypatch.setenv("NVIDIA_API_KEY", "")
    monkeypatch.setenv("NVIDIA_ONLINE_MODEL_3", "")
    monkeypatch.setenv("NVIDIA_ONLINE_MODEL_4", "")
    get_settings.cache_clear()

    # 1. Online vs Offline dynamic visibility across Image, Video, and AI Mode.
    online_matrix = get_mode_model_matrix(internet_online=True)
    offline_matrix = get_mode_model_matrix(internet_online=False)

    assert online_matrix["defaults"]["Fast"] == "Groq"
    assert online_matrix["defaults"]["Better"] == "Bria"

    for sec in ("image", "video"):
        fast_on_ids = [m["id"] for m in online_matrix["sections"][sec]["Fast"]["visible_models"]]
        fast_off_ids = [m["id"] for m in offline_matrix["sections"][sec]["Fast"]["visible_models"]]
        better_ids = [m["id"] for m in online_matrix["sections"][sec]["Better"]["visible_models"]]

        assert fast_on_ids == ["Groq", "NVIDIA Online", "NVIDIA Offline", "Local ONNX"]
        assert fast_off_ids == ["Groq", "NVIDIA Offline", "Local ONNX"]
        assert "NVIDIA Online" in offline_matrix["sections"][sec]["Fast"]["hidden_models"]

        assert online_matrix["sections"][sec]["Better"]["default"] == "Bria"
        assert better_ids == ["Bria", "Groq", "NVIDIA Offline", "Local ONNX"]
        assert "NVIDIA Online" in online_matrix["sections"][sec]["Better"]["hidden_models"]

    ai_fast = online_matrix["sections"]["ai"]["Fast"]
    ai_better = online_matrix["sections"]["ai"]["Better"]
    assert ai_fast["default"] == "Groq" and ai_fast["generation_only"] is True
    assert ai_better["default"] == "Bria" and ai_better["generation_only"] is True
    for hidden_id in ("NVIDIA Offline", "NVIDIA Online", "Local ONNX"):
        assert hidden_id not in [m["id"] for m in ai_fast["visible_models"]]
        assert hidden_id not in [m["id"] for m in ai_better["visible_models"]]

    sub_map = online_matrix["provider_sub_models"]
    assert len(sub_map["NVIDIA Online"]) == 4
    assert [m["id"] for m in sub_map["NVIDIA Online"][:2]] == [
        "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B",
        "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1",
    ]
    assert len(sub_map["NVIDIA Offline"]) == 2
    assert len(sub_map["Auto"]) == 2
    assert any(m["id"] == "gemini-2.5-flash-image" for m in sub_map["Gemini"])
    assert any(m["id"] == "gpt-image-1" for m in sub_map["OpenAI"])

    # 2. Scene complexity classifier distinguishes simple vs complex cutout edges without masks.
    simple_img = Image.new("RGBA", (64, 64), (20, 20, 20, 255))
    complex_img = Image.new("RGBA", (64, 64), (20, 20, 20, 255))
    draw = ImageDraw.Draw(complex_img)
    for y in range(2, 62, 3):
        draw.line((2, y, 61, 63 - y), fill=(240, 250, 255, 255), width=1)
    assert _analyze_boundary_complexity(simple_img)["scene_complexity"] == "simple"
    assert _analyze_boundary_complexity(complex_img)["scene_complexity"] == "complex"

    # 3. API matrix, cutout Better/NVIDIA Online rejection, and video Fast/Better defaults.
    client = TestClient(app)
    assert client.get("/api/modes/matrix").status_code == 200

    sample = _sample_rgba_png((32, 32))
    bad_img = client.post(
        "/api/cutout",
        data={"quality": "Better", "backdrop": "Alpha", "engine": "NVIDIA Online"},
        files={"file": ("sub.png", sample, "image/png")},
    )
    assert bad_img.status_code == 400

    v_fast = client.post("/api/video/validate", data={"quality": "Fast"}, files={"file": ("demo.mp4", b"1" * 64, "video/mp4")})
    assert v_fast.status_code == 200
    assert v_fast.json()["default_provider"] == "Groq"
    assert v_fast.json()["frame_analysis"] == "fast-region-detection"

    v_better = client.post("/api/video/validate", data={"quality": "Better"}, files={"file": ("demo.mp4", b"1" * 64, "video/mp4")})
    assert v_better.status_code == 200
    assert v_better.json()["default_provider"] == "Bria"
    assert v_better.json()["frame_analysis"] == "frame-level-refinement"

    v_bad = client.post("/api/video/validate", data={"quality": "Better", "engine": "NVIDIA Online"}, files={"file": ("demo.mp4", b"1" * 64, "video/mp4")})
    assert v_bad.status_code == 400

    for path in DATA.glob("*_demo.mp4"):
        path.unlink(missing_ok=True)

    # 4. Frontend HTML/JS state matches 0.3.0 beta footer and compact available-only popover selector.
    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    assert 'id="imageModelTrigger"' in html and 'id="videoModelTrigger"' in html and 'id="aiModelTrigger"' in html
    assert 'id="imageModelPopover"' in html and 'id="videoModelPopover"' in html and 'id="aiModelPopover"' in html
    assert "0.3.0 beta" in html
    assert "Inline (Kaggle)" not in html and "Inline (Kaggle)" not in js
    assert 'id="imageModelsBar"' not in html and 'id="videoModelsBar"' not in html
    assert '<body spellcheck="false">' in html
    assert "syncAvailableModels" in js and "renderModelPicker" in js and "spellcheck', 'false'" in js


def test_preview_loading_ripple_and_before_after_comparison_contract():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")
    js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")

    # Auto-Sweep & Video comparison controls without timeline trim bloat.
    for elem_id in ("imageAutoSweep", "videoAutoSweep", "aiAutoSweep", "videoCompare", "pointerFxLayer", "pointerGlowAura"):
        assert f'id="{elem_id}"' in html
    for forbidden in ("Set In", "Set Out", "Clear", "White / Gray"):
        assert forbidden not in html
        assert forbidden not in dart

    # GPU-friendly water-drop ripple loader & luminous reveal sweep keyframes/classes.
    for token in (
        ".preview-loader-overlay",
        ".loader-noise-grain",
        ".water-drop-lens",
        ".ripple-wave-4",
        "#171717",
        "#12f1a8",
        "@keyframes waterRippleExpand",
        "@keyframes dropletFallPulse",
        "@keyframes luminousRevealSweep",
        "@keyframes tapWaterRipple",
        ".pointer-fx-layer",
        ".pointer-glow-aura",
        ".tap-ripple-burst",
        ".compare-divider",
        ".compare-handle",
        ".compare-badge-before",
        ".compare-badge-after",
        ".video-stage:not(.checker)",
    ):
        assert token in css

    for fn in (
        "showPreviewLoader",
        "hidePreviewLoader",
        "triggerRevealSweep",
        "runAutoSweep",
        "initPointerRippleFX",
        "spawnTapRipple",
        "_attachSyncedVideoPair",
        "_attachStageDrag",
    ):
        assert fn in js

    for widget in (
        "_PreviewStageCard",
        "_WaterDropLoaderOverlay",
        "_WaterDropPainter",
        "_CheckerPainter",
        "_RevealSweepOverlay",
        "_PointerRippleOverlayHost",
        "_TapWaterRippleBurst",
        "Auto-Sweep",
    ):
        assert widget in dart


def test_live_available_only_model_sync_and_compact_popover(monkeypatch, tmp_path):
    import json
    from pathlib import Path
    import httpx
    from fastapi.testclient import TestClient
    from backend.config import get_settings
    from backend.main import app
    from backend.nvidia_local import locate_nvidia_model
    from backend.providers_client import invalidate_model_sync_cache, sync_available_models

    # Isolate settings & local weight folders so no residual key or weight leaks into this test.
    for key_var in (
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_BETTER_MODEL",
        "BRIA_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "AIML_API_KEY",
        "LEONARDO_API_KEY",
        "KAGGLE_API_KEY",
        "KAGGLE_INFERENCE_URL",
        "OPENAI_EXTRA_MODEL",
        "GEMINI_EXTRA_MODEL",
    ):
        monkeypatch.setenv(key_var, "")
    models_dir = tmp_path / "models"
    u2net_dir = tmp_path / "u2net"
    models_dir.mkdir(parents=True, exist_ok=True)
    u2net_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("NVIDIA_MODELS_DIR", str(models_dir))
    monkeypatch.setenv("U2NET_HOME", str(u2net_dir))
    get_settings.cache_clear()
    invalidate_model_sync_cache()

    # 1. Zero keys + zero weights -> NO cloud/ONNX leakage, AI Mode stays empty,
    # while both manifest local NVIDIA models remain exposed with "Weights not downloaded" metadata.
    empty_res = sync_available_models(force_live=False, internet_online=True)
    assert empty_res["available_providers"] == ["NVIDIA Offline"]
    assert empty_res["local_weights"]["nvidia_installed_count"] == 0
    assert empty_res["empty_message"] == "Add an API key or install a local model to unlock models"
    for sec in ("image", "video"):
        for q, qdata in empty_res["sections"][sec].items():
            assert [p["id"] for p in qdata["providers"]] == ["NVIDIA Offline"]
            nv_entry = qdata["providers"][0]
            assert nv_entry["weights_present"] is False
            subs_by_id = {m["id"]: m for m in nv_entry["sub_models"]}
            assert set(subs_by_id.keys()) == {
                "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B",
                "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1",
            }
            assert subs_by_id["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["weights_present"] is False
            assert subs_by_id["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["model_role"] == "Fast"
            assert subs_by_id["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["approx_gib"] == 6.71
            assert subs_by_id["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["status_badge"] == "Weights not downloaded"
            assert subs_by_id["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["download_endpoint"] == "/api/nvidia/download"
            assert subs_by_id["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]["weights_present"] is False
            assert subs_by_id["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]["model_role"] == "Better"
            assert subs_by_id["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]["approx_gib"] == 16.26
            assert subs_by_id["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]["status_badge"] == "Weights not downloaded"
    for q, qdata in empty_res["sections"]["ai"].items():
        assert qdata["providers"] == []
        assert qdata["empty"] is True

    # 2. Offline with keys configured still hides online-only cloud providers while keeping local NVIDIA Offline visible.
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    get_settings.cache_clear()
    invalidate_model_sync_cache()

    off_res = sync_available_models(force_live=False, internet_online=False)
    assert off_res["available_providers"] == ["NVIDIA Offline"]
    assert off_res["sections"]["ai"]["Fast"]["empty"] is True

    # 3. Online + live provider query discovers configured/live models only (no Bria/Gemini/AIML leakage).
    def live_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.groq.com" in url:
            return httpx.Response(200, json={"data": [{"id": "meta-llama/llama-4-scout-17b-16e-instruct"}, {"id": "llama-3.3-70b-versatile"}]})
        if "api.openai.com" in url:
            return httpx.Response(200, json={"data": [{"id": "gpt-image-1-mini"}, {"id": "gpt-image-1"}]})
        return httpx.Response(200, json={})

    mock_http = httpx.Client(transport=httpx.MockTransport(live_handler))
    live_res = sync_available_models(force_live=True, internet_online=True, client=mock_http)
    assert set(live_res["available_providers"]) == {"Groq", "OpenAI", "NVIDIA Offline"}
    assert live_res["sections"]["image"]["Fast"]["default"] == "Groq"
    ai_fast_provs = [p["id"] for p in live_res["sections"]["ai"]["Fast"]["providers"]]
    assert ai_fast_provs == ["Groq", "OpenAI", "Auto"]
    for unconfigured in ("Bria", "Gemini", "AIML", "Leonardo v2"):
        assert unconfigured not in ai_fast_provs

    # 4. Bria + Kaggle Fast-only + Local ONNX & NVIDIA Offline auto-sync cleanly.
    monkeypatch.setenv("BRIA_API_KEY", "test-bria-key")
    monkeypatch.setenv("KAGGLE_API_KEY", "test-kag-key")
    monkeypatch.setenv("KAGGLE_INFERENCE_URL", "https://kaggle.example/infer")
    (u2net_dir / "isnet-general-use.onnx").write_bytes(b"onnx-fast")
    bolt_dir = tmp_path / "bolt_weights"
    bolt_dir.mkdir()
    (bolt_dir / "model-q4.gguf").write_bytes(b"gguf-bolt")
    get_settings.cache_clear()
    locate_nvidia_model("nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B", str(bolt_dir))

    synced = sync_available_models(force_live=False, internet_online=True)
    img_fast_ids = [p["id"] for p in synced["sections"]["image"]["Fast"]["providers"]]
    img_better_ids = [p["id"] for p in synced["sections"]["image"]["Better"]["providers"]]
    ai_better_ids = [p["id"] for p in synced["sections"]["ai"]["Better"]["providers"]]

    assert img_fast_ids == ["Groq", "NVIDIA Online", "NVIDIA Offline", "Local ONNX"]
    assert img_better_ids == ["Bria", "Groq", "NVIDIA Offline", "Local ONNX"]
    assert "NVIDIA Online" not in img_better_ids
    assert synced["sections"]["image"]["Fast"]["default"] == "Groq"
    assert synced["sections"]["image"]["Better"]["default"] == "Bria"
    assert synced["sections"]["ai"]["Better"]["default"] == "Bria"
    assert "Local ONNX" not in ai_better_ids and "NVIDIA Offline" not in ai_better_ids

    # Local ONNX exposes ONLY installed .onnx weights, while NVIDIA Offline always lists both manifest models with accurate statuses.
    onnx_subs = [m["id"] for m in next(p for p in synced["sections"]["image"]["Fast"]["providers"] if p["id"] == "Local ONNX")["sub_models"]]
    assert onnx_subs == ["isnet-general-use"]
    nv_subs_map = {
        m["id"]: m
        for m in next(p for p in synced["sections"]["image"]["Fast"]["providers"] if p["id"] == "NVIDIA Offline")["sub_models"]
    }
    assert set(nv_subs_map.keys()) == {
        "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B",
        "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1",
    }
    assert nv_subs_map["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["weights_present"] is True
    assert nv_subs_map["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]["status_badge"] == "Installed locally"
    assert nv_subs_map["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]["weights_present"] is False
    assert nv_subs_map["nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]["status_badge"] == "Weights not downloaded"

    # 5. Live HTTP routes (/api/models/available & /api/models/sync) + Single-button popover UI contract.
    client = TestClient(app)
    r_avail = client.get("/api/models/available")
    assert r_avail.status_code == 200 and r_avail.json()["ok"] is True
    assert len(r_avail.json()["nvidia_offline"]["sub_models"]) == 2
    r_sync = client.post("/api/models/sync")
    assert r_sync.status_code == 200 and r_sync.json()["live_queried"] is True

    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")
    js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")

    for doc in (html, js, dart):
        assert "No models ready" in doc
    for doc in (js, dart):
        assert "Sync Models" in doc
        assert "Add an API key or install a local model to unlock models" in doc
        assert "Weights not downloaded" in doc
        assert "/api/nvidia/download" in doc
    assert ".model-trigger-btn" in css and ".model-popover" in css and ".model-sub-dl-btn" in css

    get_settings.cache_clear()
    invalidate_model_sync_cache()

def test_packaging_hygiene_appdata_env_and_github_auto_updater(monkeypatch, tmp_path):
    import asyncio
    import hashlib
    import io
    from pathlib import Path
    import zipfile
    import httpx
    from fastapi.testclient import TestClient
    from backend.config import ensure_user_env_file, get_app_data_dir, get_settings, get_user_env_path
    from backend.main import app
    from backend.updater import apply_update, check_update, is_newer_version

    root = Path(__file__).resolve().parents[2]
    gitignore = (root / ".gitignore").read_text(encoding="utf-8")
    env_example = (root / ".env.example").read_text(encoding="utf-8")
    release_yml = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    dart_main = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")

    # 1. Public repo hygiene rules in .gitignore & .env.example.
    for rule in (".env", "!.env.example", "models/", "__pycache__/", ".venv/", "build/", "*.gguf", "*.safetensors", "*.onnx"):
        assert rule in gitignore
    assert "AUTO_UPDATE_ENABLED=true" in env_example
    assert "UPDATE_MANIFEST_URL=https://api.github.com/" in env_example

    # 2. Packaging scripts & multi-platform GitHub Actions workflow exist with expected targets.
    for rel in (
        "packaging/backend_runner.py",
        "packaging/alphacut_backend.spec",
        "packaging/build_windows.ps1",
        "packaging/build_macos.sh",
        "packaging/README.md",
        "flutter_app/lib/desktop_runtime_io.dart",
        "flutter_app/lib/desktop_runtime_stub.dart",
    ):
        assert (root / rel).is_file()
    for token in ("alphacut-ai-android.apk", "alphacut-ai-windows-x64.zip", "alphacut-ai-macos-universal.zip", "v*.*.*"):
        assert token in release_yml

    # 3. Persistent OS app-data .env preserves user keys cleanly across app versions.
    app_data = tmp_path / "AlphaCutUserData"
    monkeypatch.setenv("ALPHACUT_DATA_DIR", str(app_data))
    user_env = ensure_user_env_file()
    assert user_env == get_user_env_path()
    user_env.write_text("GROQ_API_KEY=persisted-user-key\n", encoding="utf-8")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    get_settings.cache_clear()
    assert get_app_data_dir() == app_data.resolve()
    assert get_settings().groq_api_key == "persisted-user-key"

    # 4. SemVer pre-release vs release tag comparison & GitHub Release asset selection/apply.
    assert is_newer_version("0.3.0", "0.3.0-beta") is True
    assert is_newer_version("v0.3.1", "0.3.0-beta") is True
    assert is_newer_version("0.3.0-beta", "0.3.0-beta") is False

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("alphacut_ai_studio.exe", b"stub-exe-payload")
    zip_bytes = zip_buf.getvalue()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()

    monkeypatch.setenv("AUTO_UPDATE_ENABLED", "true")
    monkeypatch.setenv("UPDATE_MANIFEST_URL", "https://api.github.com/repos/example/alphacut/releases/latest")
    get_settings.cache_clear()

    def release_handler(request: httpx.Request) -> httpx.Response:
        if "releases/latest" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "tag_name": "v0.3.1",
                    "name": "AlphaCut v0.3.1",
                    "body": "Bug fixes and speedups",
                    "html_url": "https://github.com/example/alphacut/releases/tag/v0.3.1",
                    "assets": [
                        {
                            "name": "alphacut-ai-android.apk",
                            "browser_download_url": "https://github.com/example/alphacut/releases/download/v0.3.1/alphacut-ai-android.apk",
                        },
                        {
                            "name": "alphacut-ai-windows-x64.zip",
                            "browser_download_url": "https://github.com/example/alphacut/releases/download/v0.3.1/alphacut-ai-windows-x64.zip",
                            "digest": f"sha256:{zip_sha}",
                        },
                        {
                            "name": "alphacut-ai-macos-universal.zip",
                            "browser_download_url": "https://github.com/example/alphacut/releases/download/v0.3.1/alphacut-ai-macos-universal.zip",
                        },
                    ],
                },
            )
        if str(request.url).endswith("alphacut-ai-windows-x64.zip"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    async def _run_updater_checks():
        async with httpx.AsyncClient(transport=httpx.MockTransport(release_handler)) as mock_async:
            win_info = await check_update(target_platform="windows", client=mock_async)
            and_info = await check_update(target_platform="android", client=mock_async)
            mac_info = await check_update(target_platform="macos", client=mock_async)
            applied = await apply_update(target_platform="windows", install=False, client=mock_async)
            return win_info, and_info, mac_info, applied

    win_info, and_info, mac_info, applied = asyncio.run(_run_updater_checks())
    assert win_info["available"] is True and win_info["asset"]["name"] == "alphacut-ai-windows-x64.zip"
    assert and_info["asset"]["name"] == "alphacut-ai-android.apk"
    assert mac_info["asset"]["name"] == "alphacut-ai-macos-universal.zip"
    assert applied["downloaded"] is True and applied["applied"] is True
    assert Path(applied["staged_dir"], "alphacut_ai_studio.exe").is_file()
    # User API keys in OS app-data remain completely intact after update staging.
    assert "GROQ_API_KEY=persisted-user-key" in user_env.read_text(encoding="utf-8")

    # 5. FastAPI /api/system/update-check endpoint & Flutter UI updater wiring.
    client = TestClient(app)
    r_chk = client.get("/api/system/update-check?platform=windows")
    assert r_chk.status_code == 200 and r_chk.json()["ok"] is True
    assert "/api/system/update-check" in dart_main and "/api/system/update-apply" in dart_main
    assert "_updateAvailableBanner" in dart_main and "ensureEmbeddedBackendRunning" in dart_main

    get_settings.cache_clear()


def test_nvidia_nim_registration_catalog_sync_and_secret_slot_guard(monkeypatch):
    import base64
    import httpx
    from fastapi.testclient import TestClient
    from backend.ai_providers import get_mode_model_matrix, route_ai, sync_available_models
    from backend.config import get_settings
    from backend.main import DATA, app
    from backend.providers_client import invalidate_model_sync_cache

    for key_var in (
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "BRIA_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "AIML_API_KEY",
        "LEONARDO_API_KEY",
        "KAGGLE_API_KEY",
        "KAGGLE_INFERENCE_URL",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
    ):
        monkeypatch.setenv(key_var, "")

    # 1. Misconfigured secret-shaped strings in *_EXTRA_MODEL slots must never appear in catalogs.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-secret")
    monkeypatch.setenv("OPENAI_EXTRA_MODEL", "sk-proj-secret-value-must-never-leak-into-ui")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-gemini")
    monkeypatch.setenv("GEMINI_EXTRA_MODEL", "AIza-secret-value-must-never-leak")
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-nim-secret")
    monkeypatch.setenv("NVIDIA_NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setenv("NVIDIA_NIM_FAST_MODEL", "nvidia/nemotron-nano-12b-v2-vl")
    get_settings.cache_clear()
    invalidate_model_sync_cache()

    def nim_live_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "integrate.api.nvidia.com/v1/models" in url:
            assert request.headers.get("authorization") == "Bearer nvapi-test-nim-secret"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "nvidia/nemotron-nano-12b-v2-vl"},
                        {"id": "nvidia/llama-3.1-nemotron-nano-vl-8b-v1"},
                        {"id": "black-forest-labs/flux.1-dev"},
                    ]
                },
            )
        if "api.openai.com/v1/models" in url:
            return httpx.Response(200, json={"data": [{"id": "gpt-image-1-mini"}]})
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-flash-image"}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(nim_live_handler)) as mock_http:
        catalog = sync_available_models(force_live=True, internet_online=True, client=mock_http)

    assert "NVIDIA NIM" in catalog["available_providers"]
    for sec in ("image", "video"):
        for q in ("Fast", "Better", "Upscale / Clean"):
            prov_ids = [p["id"] for p in catalog["sections"][sec][q]["providers"]]
            assert "NVIDIA NIM" in prov_ids
    for q in ("Fast", "Better"):
        ai_ids = [p["id"] for p in catalog["sections"]["ai"][q]["providers"]]
        assert "NVIDIA NIM" in ai_ids

    nim_entry = next(p for p in catalog["sections"]["image"]["Fast"]["providers"] if p["id"] == "NVIDIA NIM")
    nim_sub_ids = [m["id"] for m in nim_entry["sub_models"]]
    assert "nvidia/nemotron-nano-12b-v2-vl" in nim_sub_ids
    assert "black-forest-labs/flux.1-dev" in nim_sub_ids

    openai_subs = [m["id"] for m in next(p for p in catalog["sections"]["ai"]["Fast"]["providers"] if p["id"] == "OpenAI")["sub_models"]]
    gemini_subs = [m["id"] for m in next(p for p in catalog["sections"]["ai"]["Fast"]["providers"] if p["id"] == "Gemini")["sub_models"]]
    assert not any("secret-value-must-never-leak" in mid for mid in openai_subs + gemini_subs)

    matrix = get_mode_model_matrix(internet_online=True)
    assert any(m["id"] == "NVIDIA NIM" for m in matrix["sections"]["image"]["Fast"]["visible_models"])
    assert any(m["id"] == "NVIDIA NIM" for m in matrix["sections"]["ai"]["Better"]["visible_models"])

    # 2. Executing NVIDIA NIM in route_ai works cleanly with image artifact or directive->OpenAI chain.
    sample = _sample_rgba_png((32, 32))
    sample_b64 = base64.b64encode(sample).decode("ascii")
    calls = []

    def nim_exec_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "integrate.api.nvidia.com/v1/chat/completions" in url:
            return httpx.Response(200, json={"choices": [{"message": {"content": "Crisp subject contour directive"}}]})
        if "api.openai.com/v1/images/generations" in url:
            return httpx.Response(200, json={"data": [{"b64_json": sample_b64}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(nim_exec_handler)) as mock_exec:
        res = route_ai(
            "NVIDIA NIM",
            "Fast",
            "studio sneaker",
            workflow="Generate & Motion",
            sub_model="nvidia/nemotron-nano-12b-v2-vl",
            client=mock_exec,
        )
    assert res["ok"] is True
    assert res["provider"] == "NVIDIA NIM + OpenAI"
    assert res["nvidia_nim_model"] == "nvidia/nemotron-nano-12b-v2-vl"
    assert any("integrate.api.nvidia.com/v1/chat/completions" in u for u in calls)
    (DATA / res["filename"]).unlink(missing_ok=True)

    # 3. Direct NIM model selection via /api/cutout & /api/video/validate safely falls back to Local ONNX when offline.
    client = TestClient(app)
    cut_resp = client.post(
        "/api/cutout",
        data={"quality": "Upscale / Clean", "backdrop": "Alpha", "engine": "NVIDIA NIM", "sub_model": "nvidia/nemotron-nano-12b-v2-vl"},
        files={"file": ("sub.png", sample, "image/png")},
    )
    assert cut_resp.status_code == 200
    assert cut_resp.json()["meta"]["selected_engine"] == "NVIDIA NIM"
    assert cut_resp.json()["meta"]["selected_sub_model"] == "nvidia/nemotron-nano-12b-v2-vl"
    (DATA / cut_resp.json()["filename"]).unlink(missing_ok=True)

    vid_resp = client.post(
        "/api/video/validate",
        data={"quality": "Fast", "engine": "NVIDIA NIM", "sub_model": "nvidia/nemotron-nano-12b-v2-vl"},
        files={"file": ("clip.mp4", b"0" * 64, "video/mp4")},
    )
    assert vid_resp.status_code == 200
    assert vid_resp.json()["selected_engine"] == "NVIDIA NIM"
    assert vid_resp.json()["selected_sub_model"] == "nvidia/nemotron-nano-12b-v2-vl"
    for path in DATA.glob("*_clip.mp4"):
        path.unlink(missing_ok=True)

    get_settings.cache_clear()
    invalidate_model_sync_cache()

def test_image_upload_modes_exif_aspect_detection_and_ratio_framing(monkeypatch):
    from pathlib import Path
    import numpy as np
    from PIL import Image
    from fastapi.testclient import TestClient

    from backend.cutout_engine import decode_image_rgba, detect_aspect_ratio_label
    from backend.main import DATA, app

    assert detect_aspect_ratio_label(1080, 1920) == "9:16"
    assert detect_aspect_ratio_label(1920, 1080) == "16:9"
    assert detect_aspect_ratio_label(1000, 1000) == "1:1"
    assert detect_aspect_ratio_label(1200, 900) == "4:3"
    assert detect_aspect_ratio_label(2100, 900) == "Original"

    def _to_bytes(im: Image.Image, fmt: str, **kwargs) -> bytes:
        buf = BytesIO()
        im.save(buf, format=fmt, **kwargs)
        return buf.getvalue()

    # 1. Decode coverage: PNG (RGBA, LA, P, I;16), JPG/JPEG (RGB, CMYK, EXIF Orientation=6 -> 9:16), WEBP (RGB, RGBA)
    la_img = Image.new("LA", (36, 64), (180, 128))
    p_img = Image.new("RGB", (64, 36), (30, 140, 220)).convert("P")
    i16_arr = (np.arange(36 * 64, dtype=np.uint16).reshape(36, 64)) * 10
    i16_img = Image.frombytes("I;16", (64, 36), i16_arr.tobytes())
    cmyk_img = Image.new("CMYK", (40, 50), (10, 40, 90, 5))
    webp_rgba = Image.new("RGBA", (64, 36), (12, 240, 168, 200))
    webp_rgb = Image.new("RGB", (50, 40), (240, 80, 40))

    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 CW -> 64x36 raw becomes 36x64 portrait (9:16)
    exif_jpg_bytes = _to_bytes(Image.new("RGB", (64, 36), (25, 190, 140)), "JPEG", exif=exif.tobytes())

    for payload, expected_fmt, expected_size in [
        (_to_bytes(la_img, "PNG"), "PNG", (36, 64)),
        (_to_bytes(p_img, "PNG"), "PNG", (64, 36)),
        (_to_bytes(i16_img, "PNG"), "PNG", (64, 36)),
        (_to_bytes(cmyk_img, "JPEG"), "JPEG", (40, 50)),
        (exif_jpg_bytes, "JPEG", (36, 64)),
        (_to_bytes(webp_rgba, "WEBP"), "WEBP", (64, 36)),
        (_to_bytes(webp_rgb, "WEBP"), "WEBP", (50, 40)),
    ]:
        decoded, fmt = decode_image_rgba(payload)
        assert decoded.mode == "RGBA"
        assert decoded.size == expected_size
        assert fmt == expected_fmt

    client = TestClient(app)

    # 2. Flutter octet-stream / alias MIME uploads with EXIF 9:16 JPEG + WEBP + transparent LA PNG
    monkeypatch.setattr(
        "backend.cutout_engine._run_onnx_cutout",
        lambda src, quality, profile: (src.convert("RGBA"), ["CPUExecutionProvider"], "isnet-general-use"),
    )

    upload_cases = [
        ("portrait.jpg", exif_jpg_bytes, "application/octet-stream", "Original", "9:16", (36, 64)),
        ("portrait_square.jpeg", exif_jpg_bytes, "image/pjpeg", "1:1", "9:16", (36, 36)),
        ("scene.webp", _to_bytes(webp_rgba, "WEBP"), "application/octet-stream", "Original", "16:9", (64, 36)),
        ("badge.png", _to_bytes(la_img, "PNG"), "", "4:5", "9:16", (36, 45)),
        ("legacy_p.png", _to_bytes(p_img, "PNG"), "image/x-png", "16:9", "16:9", (64, 36)),
    ]

    for fname, raw_bytes, mime, req_aspect, expected_detected, expected_out_size in upload_cases:
        resp = client.post(
            "/api/cutout",
            data={"quality": "Fast", "backdrop": "Alpha", "aspect_ratio": req_aspect},
            files={"file": (fname, raw_bytes, mime)},
        )
        assert resp.status_code == 200, f"{fname} ({mime}) failed: {resp.text}"
        body = resp.json()
        meta = body["meta"]
        assert meta["detected_aspect_ratio"] == expected_detected
        assert (meta["width"], meta["height"]) == expected_out_size
        out_path = DATA / body["filename"]
        out_img = Image.open(out_path)
        assert out_img.size == expected_out_size
        out_img.close()
        out_path.unlink(missing_ok=True)

    # 3. Corrupted or non-image payloads return clear 415 diagnostic errors instead of opaque 500s
    bad_mime = client.post(
        "/api/cutout",
        data={"quality": "Fast", "backdrop": "Alpha"},
        files={"file": ("notes.txt", b"hello world", "text/plain")},
    )
    assert bad_mime.status_code == 415
    assert "Upload PNG, JPG/JPEG, or WEBP" in bad_mime.json()["detail"]

    bad_payload = client.post(
        "/api/cutout",
        data={"quality": "Fast", "backdrop": "Alpha"},
        files={"file": ("broken.png", b"not-a-valid-png-stream", "application/octet-stream")},
    )
    assert bad_payload.status_code == 415
    assert "Corrupted or unsupported image payload" in bad_payload.json()["detail"]

    # 4. /api/video/validate echoes aspect_ratio cleanly
    vresp = client.post(
        "/api/video/validate",
        data={"quality": "Fast", "aspect_ratio": "9:16"},
        files={"file": ("vertical.mp4", b"0" * 64, "application/octet-stream")},
    )
    assert vresp.status_code == 200
    assert vresp.json()["aspect_ratio"] == "9:16"
    for path in DATA.glob("*_vertical.mp4"):
        path.unlink(missing_ok=True)

    # 5. Frontend & Flutter contain auto-detect aspect sync + fit-to-fill framing + aspect_ratio payload wiring
    root = Path(__file__).resolve().parents[2]
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    styles_css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")
    main_dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")
    assert "detectNearestRatioLabel" in app_js
    assert "body.append('aspect_ratio'" in app_js
    assert "has-media" in styles_css and "object-fit: cover" in styles_css
    assert "_detectNearestRatioLabel" in main_dart
    assert "request.fields['aspect_ratio']" in main_dart
    assert "_extractErrorMessage" in main_dart
    assert "BoxFit.cover" in main_dart


def test_gpu_vram_oom_fallback_media_mime_and_ai_mode_reliability(monkeypatch):
    import base64
    from pathlib import Path
    import httpx
    import rembg
    from fastapi.testclient import TestClient

    from backend.config import get_settings
    from backend.cutout_engine import (
        _SESSIONS,
        detect_hardware_profile,
        process_image_local,
    )
    from backend.main import DATA, app
    from backend.providers_client import ProviderUnavailable, invalidate_model_sync_cache, route_ai

    # 1. GPU/VRAM-first profile prioritization + live free VRAM bounding
    monkeypatch.setattr("backend.cutout_engine._probe_nvidia_smi", lambda: ("NVIDIA GeForce RTX 4070", 12.0, 1.4))
    monkeypatch.setattr("onnxruntime.get_available_providers", lambda: ["CPUExecutionProvider", "DmlExecutionProvider", "CUDAExecutionProvider"])
    monkeypatch.delenv("ALPHACUT_DEVICE", raising=False)
    monkeypatch.delenv("ALPHACUT_VRAM_GB", raising=False)
    get_settings.cache_clear()

    hw = detect_hardware_profile()
    assert hw["active_provider"] == "CUDAExecutionProvider"
    assert hw["execution_mode"] == "gpu-cuda"
    assert hw["gpu_accelerated"] is True
    assert hw["vram_free_gb"] == 1.4
    assert hw["max_dimension"] <= 1280  # Tight free VRAM automatically scales working buffer safely

    # 2. GPU runtime OOM recovers cleanly via session eviction -> CPU fallback without silent failure
    _SESSIONS.clear()
    sample_out = _sample_rgba_png((16, 16))
    attempts: list[list[str]] = []

    def fake_new_session(model_name, **kwargs):
        return {"model": model_name, "providers": kwargs.get("providers")}

    def fake_remove(raw_bytes, **kwargs):
        prov = kwargs["session"]["providers"]
        attempts.append(prov)
        if prov != ["CPUExecutionProvider"]:
            raise RuntimeError("CUDA out of memory")
        return sample_out

    monkeypatch.setattr(rembg, "new_session", fake_new_session)
    monkeypatch.setattr(rembg, "remove", fake_remove)
    png_out, meta = process_image_local(_sample_rgba_png((100, 100)), quality="Fast", backdrop="Alpha")
    assert len(png_out) > 0
    assert attempts[-1] == ["CPUExecutionProvider"]
    assert meta["gpu_fallback_used"] is True
    assert meta["active_provider"] == "CPUExecutionProvider"
    _SESSIONS.clear()

    # 3. /api/download/{name} serves accurate MIME headers for video & image formats
    client = TestClient(app)
    for ext, expected_mime in [(".mp4", "video/mp4"), (".webm", "video/webm"), (".webp", "image/webp"), (".jpg", "image/jpeg")]:
        fname = f"mime_probe{ext}"
        p = DATA / fname
        p.write_bytes(b"\x00\x01\x02\x03")
        try:
            r = client.get(f"/api/download/{fname}?preview=1")
            assert r.status_code == 200
            assert r.headers["content-type"].startswith(expected_mime)
        finally:
            p.unlink(missing_ok=True)

    # 4. AI Mode: Smart Route provider alias does NOT leak as Gemini model name + transient 429 retries cleanly
    for env_key in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "BRIA_API_KEY", "OPENAI_API_KEY", "AIML_API_KEY", "LEONARDO_API_KEY", "NVIDIA_API_KEY", "SUPABASE_URL", "SUPABASE_ANON_KEY"):
        monkeypatch.setenv(env_key, "")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret-key")
    monkeypatch.setenv("GEMINI_FAST_MODEL", "gemini-2.5-flash-image")
    get_settings.cache_clear()
    invalidate_model_sync_cache()

    gem_calls = []
    valid_png_b64 = base64.b64encode(_sample_rgba_png((12, 12))).decode("ascii")

    def gemini_retry_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "generativelanguage" in url_str:
            gem_calls.append(url_str)
            if len(gem_calls) == 1:
                return httpx.Response(429, json={"error": {"message": "Rate limit hit temporarily"}})
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": valid_png_b64}}]}}]})
        return httpx.Response(200, json={})

    res = route_ai(
        "Auto",
        "Fast",
        "cinematic product frame",
        sub_model="Gemini",
        client=httpx.Client(transport=httpx.MockTransport(gemini_retry_handler)),
    )
    assert res["ok"] is True
    assert len(gem_calls) == 2
    assert "/models/gemini-2.5-flash-image:generateContent" in gem_calls[0]
    assert "/models/Gemini:" not in gem_calls[0]
    (DATA / res["filename"]).unlink(missing_ok=True)

    # 5. HTML / JSON error payload from remote provider surfaces actionable error (secret redacted)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-openai-999")
    get_settings.cache_clear()

    def openai_err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Prompt rejected by safety policy for sk-test-secret-openai-999"}})

    with pytest.raises(ProviderUnavailable) as exc_info:
        route_ai(
            "OpenAI",
            "Fast",
            "bad prompt",
            smart_switch=False,
            client=httpx.Client(transport=httpx.MockTransport(openai_err_handler)),
        )
    msg = str(exc_info.value)
    assert "Prompt rejected by safety policy" in msg
    assert "sk-test-secret-openai-999" not in msg

    # 6. Frontend & Flutter timeout + broken media guards are present
    root = Path(__file__).resolve().parents[2]
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    main_dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")
    assert "fetchWithTimeout" in app_js and "beforeIsImage" in app_js
    assert "_buildMemoryImage" in main_dart and "_formatRequestError" in main_dart

    get_settings.cache_clear()
    invalidate_model_sync_cache()



def test_openrouter_exclusive_better_ai_mode_exposure_and_routing(monkeypatch):
    import base64
    from pathlib import Path
    import httpx
    from fastapi.testclient import TestClient

    from backend.ai_providers import (
        BETTER_MODE_PROVIDERS,
        FAST_MODE_PROVIDERS,
        get_mode_model_matrix,
        route_ai,
        sync_available_models,
    )
    from backend.config import get_settings
    from backend.main import DATA, app
    from backend.providers_client import (
        OPENROUTER_BETTER_ONLY_ERROR,
        ProviderUnavailable,
        invalidate_model_sync_cache,
    )

    assert "openrouter" not in FAST_MODE_PROVIDERS
    assert "openrouter" in BETTER_MODE_PROVIDERS

    for key_var in (
        "GROQ_API_KEY",
        "BRIA_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "AIML_API_KEY",
        "LEONARDO_API_KEY",
        "NVIDIA_API_KEY",
        "KAGGLE_API_KEY",
        "KAGGLE_INFERENCE_URL",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
    ):
        monkeypatch.setenv(key_var, "")

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-test-openrouter-secret")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OPENROUTER_BETTER_MODEL", "google/gemini-2.5-flash-image-preview")
    get_settings.cache_clear()
    invalidate_model_sync_cache()


    sample = _sample_rgba_png((16, 16))
    sample_b64 = base64.b64encode(sample).decode("ascii")
    calls: list[tuple[str, str]] = []

    def openrouter_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append((request.method, url))
        if request.method == "GET" and url.endswith("openrouter.ai/api/v1/models"):
            assert request.headers.get("authorization") == "Bearer sk-or-v1-test-openrouter-secret"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "google/gemini-2.5-flash-image-preview",
                            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text", "image"]},
                        },
                        {
                            "id": "black-forest-labs/flux.2-pro",
                            "architecture": {"input_modalities": ["text"], "output_modalities": ["image"]},
                        },
                    ]
                },
            )
        if request.method == "POST" and url.endswith("openrouter.ai/api/v1/chat/completions"):
            assert request.headers.get("authorization") == "Bearer sk-or-v1-test-openrouter-secret"
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "Rendered in studio lighting.",
                                "images": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{sample_b64}"}}],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(openrouter_handler)) as mock_http:
        # 1. /api/models/available fetches & exposes OpenRouter ONLY in AI Mode Better tier.
        avail = sync_available_models(force_live=False, internet_online=True, client=mock_http)
        assert "OpenRouter" in avail["available_providers"]
        assert avail["openrouter"]["enabled"] is True
        assert avail["openrouter"]["mode_tier"] == "Better"
        assert avail["openrouter"]["ai_mode_only"] is True
        or_models = avail["openrouter"]["models"]
        assert any(m["id"] == "black-forest-labs/flux.2-pro" for m in or_models)
        assert all(m.get("mode_tier") == "Better" and m.get("ai_mode_only") is True for m in or_models)

        ai_better_provs = [p["id"] for p in avail["sections"]["ai"]["Better"]["providers"]]
        ai_fast_provs = [p["id"] for p in avail["sections"]["ai"]["Fast"]["providers"]]
        assert "OpenRouter" in ai_better_provs
        assert "OpenRouter" not in ai_fast_provs
        for sec in ("image", "video"):
            for q, qdata in avail["sections"][sec].items():
                assert "OpenRouter" not in [p["id"] for p in qdata["providers"]], f"OpenRouter leaked into {sec}/{q}"

        # Mode matrix reflects OpenRouter exclusively in AI Mode Better tier.
        matrix = get_mode_model_matrix(internet_online=True, client=mock_http)
        assert "OpenRouter" in [m["id"] for m in matrix["sections"]["ai"]["Better"]["visible_models"]]
        assert "OpenRouter" not in [m["id"] for m in matrix["sections"]["ai"]["Fast"]["visible_models"]]
        assert "OpenRouter" in matrix["sections"]["ai"]["Fast"]["hidden_models"]

        # 2. Fast Mode MUST reject OpenRouter and Auto(Fast) must never hit OpenRouter.
        before_fast_calls = len(calls)
        with pytest.raises(ProviderUnavailable) as exc_fast:
            route_ai("OpenRouter", "Fast", "sunset portrait", client=mock_http)
        assert OPENROUTER_BETTER_ONLY_ERROR in str(exc_fast.value)
        with pytest.raises(ProviderUnavailable):
            route_ai("Auto", "Fast", "sunset portrait", client=mock_http)
        assert not any(
            "openrouter" in url.lower() and url.endswith("/chat/completions") for _, url in calls[before_fast_calls:]
        ), f"Unexpected OpenRouter calls in Fast mode: {calls[before_fast_calls:]}"

        # 3. AI Mode Better routes cleanly to OpenRouter and decodes message.images data URI output.
        better_res = route_ai(
            "OpenRouter",
            "Better",
            "editorial studio portrait",
            workflow="Generate & Motion",
            sub_model="black-forest-labs/flux.2-pro",
            client=mock_http,
        )
        assert better_res["ok"] is True
        assert better_res["provider"] == "OpenRouter"
        assert better_res["model"] == "black-forest-labs/flux.2-pro"
        assert better_res["mode"] == "Better"
        (DATA / better_res["filename"]).unlink(missing_ok=True)

    # 4. HTTP endpoint guards reject OpenRouter in Fast Mode / cutout / video validation.
    client = TestClient(app)
    r_ai_fast = client.post("/api/ai/run", data={"provider": "OpenRouter", "mode": "Fast", "prompt": "demo"})
    assert r_ai_fast.status_code == 400
    r_cut = client.post(
        "/api/cutout",
        data={"quality": "Fast", "backdrop": "Alpha", "engine": "OpenRouter"},
        files={"file": ("sub.png", sample, "image/png")},
    )
    assert r_cut.status_code == 400
    r_vid = client.post(
        "/api/video/validate",
        data={"quality": "Better", "engine": "OpenRouter"},
        files={"file": ("clip.mp4", b"0" * 64, "video/mp4")},
    )
    assert r_vid.status_code == 400

    # 5. Web & Flutter UI dropdown guards hide OpenRouter outside AI Mode Better.
    root = Path(__file__).resolve().parents[2]
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    main_dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")
    assert "p.id !== 'OpenRouter'" in app_js and "mode_tier !== 'Better'" in app_js
    assert "p['id'] != 'OpenRouter'" in main_dart and "p['mode_tier'] != 'Better'" in main_dart

    get_settings.cache_clear()
    invalidate_model_sync_cache()



def test_ai_mode_aspect_ratio_sync_and_fit_to_fill_framing(monkeypatch):
    import base64
    from io import BytesIO
    from pathlib import Path
    import httpx
    from PIL import Image
    from fastapi.testclient import TestClient
    from backend.config import get_settings
    from backend.main import DATA, app
    from backend.providers_client import invalidate_model_sync_cache, route_ai

    for env in ("BRIA_API_KEY", "GROQ_API_KEY", "LEONARDO_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "AIML_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    get_settings.cache_clear()
    invalidate_model_sync_cache()


    portrait_ref = _sample_rgba_png((90, 160))
    square_out = _sample_rgba_png((64, 64))
    square_b64 = base64.b64encode(square_out).decode("ascii")

    monkeypatch.setattr(
        "backend.providers_client.process_image_local",
        lambda data, quality="Fast", backdrop="Alpha": (data, {"tier": "local-onnx", "active_provider": "CPUExecutionProvider"}),
    )

    # 1. Uploaded 9:16 reference + Local ONNX fallback detects 9:16 and outputs 9:16 portrait PNG.
    client = TestClient(app)
    r_portrait = client.post(
        "/api/ai/run",
        data={"provider": "Local ONNX", "mode": "Fast", "workflow": "Generate & Motion", "aspect_ratio": "Original", "prompt": ""},
        files={"references": ("portrait.png", portrait_ref, "image/png")},
    )
    assert r_portrait.status_code == 200
    body_p = r_portrait.json()
    assert body_p["aspect_ratio"] == "9:16"
    assert body_p["detected_aspect_ratio"] == "9:16"
    assert body_p["height"] > body_p["width"]
    out_p = DATA / body_p["filename"]
    with Image.open(out_p) as im_p:
        assert abs((im_p.width / im_p.height) - (9 / 16)) < 0.04
    out_p.unlink(missing_ok=True)

    # 2. Explicit 16:9 target aspect ratio overrides a square cloud output edge-to-edge cleanly.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-test-ratio")
    get_settings.cache_clear()
    captured_payloads = []

    def or_ratio_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and "openrouter" in url:
            captured_payloads.append(request.read())
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "images": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{square_b64}"}}]}}]},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(or_ratio_handler)) as mock_http:
        res_16_9 = route_ai(
            "OpenRouter",
            "Better",
            "cinematic skyline",
            aspect_ratio="16:9",
            sub_model="black-forest-labs/flux.2-pro",
            client=mock_http,
        )
    assert len(captured_payloads) == 1
    assert res_16_9["aspect_ratio"] == "16:9"
    assert res_16_9["requested_aspect_ratio"] == "16:9"
    out_w_file = DATA / res_16_9["filename"]
    with Image.open(out_w_file) as im_w:
        assert im_w.width > im_w.height
        assert abs((im_w.width / im_w.height) - (16 / 9)) < 0.05
    out_w_file.unlink(missing_ok=True)

    # 3. Verify web CSS, web JS, and Flutter implement AI Mode ratio sync + cover fit-to-fill.
    root = Path(__file__).resolve().parents[2]
    styles_css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    main_dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")

    assert ".ai-canvas.has-media" in styles_css
    assert ".ai-canvas.has-media img" in styles_css
    assert "object-fit: cover;" in styles_css
    assert "resolveAiTargetFraming" in app_js
    assert "syncAiReferencePreview" in app_js
    assert "body.append('aspect_ratio', aiTarget.aspectRatio)" in app_js
    assert "setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize)" in app_js
    assert "String aiAspect = 'Original'" in main_dart
    assert "double? aiNaturalRatio" in main_dart
    assert "_aiTargetDimensions" in main_dart
    assert "BoxFit.cover" in main_dart

    get_settings.cache_clear()
    invalidate_model_sync_cache()


def test_upscale_clean_action_video_ratio_probe_and_ai_media_import(monkeypatch):
    from pathlib import Path
    import struct
    from PIL import Image
    from fastapi.testclient import TestClient
    from backend.config import get_settings
    from backend.cutout_engine import probe_video_dimensions
    from backend.main import DATA, app
    from backend.providers_client import invalidate_model_sync_cache

    for env in ("BRIA_API_KEY", "GROQ_API_KEY", "LEONARDO_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "AIML_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    get_settings.cache_clear()
    invalidate_model_sync_cache()

    # 1. Pure-Python MP4 (tkhd) and WEBM (EBML PixelWidth/Height) ratio detection.
    mp4_portrait = b"ftypisom" + b"tkhd" + bytes([0, 0, 0, 1]) + (b"\x00" * 72) + struct.pack(">II", 1080 << 16, 1920 << 16)
    webm_wide = b"\x1a\x45\xdf\xa3" + b"\xb0\x82" + struct.pack(">H", 1920) + b"\xba\x82" + struct.pack(">H", 1080)
    assert probe_video_dimensions(mp4_portrait, "reel.mp4") == (1080, 1920)
    assert probe_video_dimensions(webm_wide, "wide.webm") == (1920, 1080)

    client = TestClient(app)
    r_vid = client.post(
        "/api/video/validate",
        data={"quality": "Fast", "aspect_ratio": "Original"},
        files={"file": ("reel.mp4", mp4_portrait, "video/mp4")},
    )
    assert r_vid.status_code == 200
    v_body = r_vid.json()
    assert v_body["width"] == 1080 and v_body["height"] == 1920
    assert v_body["detected_aspect_ratio"] == "9:16"
    assert v_body["aspect_ratio"] == "9:16"
    for p in DATA.glob("*_reel.mp4"):
        p.unlink(missing_ok=True)

    # 2. /api/enhance supports Upscale / Clean with aspect_ratio + backdrop cleanly.
    src_img = _sample_rgba_png((40, 40))
    r_enh = client.post(
        "/api/enhance",
        data={"provider": "Auto", "mode": "Fast", "aspect_ratio": "16:9", "backdrop": "Black", "upscale_factor": "2.0"},
        files={"file": ("subject.png", src_img, "image/png")},
    )
    assert r_enh.status_code == 200
    e_body = r_enh.json()
    assert e_body["aspect_ratio"] == "16:9"
    out_enh = DATA / e_body["filename"]
    with Image.open(out_enh) as im_e:
        assert im_e.width > im_e.height
        assert abs((im_e.width / im_e.height) - (16 / 9)) < 0.05
    out_enh.unlink(missing_ok=True)

    # 3. AI Mode "Import Image or Video" endpoint accepts imported image/video media and rejects >= 50 MB video.
    monkeypatch.setattr(
        "backend.providers_client.process_image_local",
        lambda data, quality="Fast", backdrop="Alpha": (data, {"tier": "local-onnx", "active_provider": "CPUExecutionProvider"}),
    )
    r_ai_img = client.post(
        "/api/ai/run",
        data={"provider": "Local ONNX", "mode": "Fast", "workflow": "Generate & Motion", "aspect_ratio": "Original", "prompt": ""},
        files={"media": ("hero_wide.png", _sample_rgba_png((160, 90)), "image/png")},
    )
    assert r_ai_img.status_code == 200
    ai_img_body = r_ai_img.json()
    assert ai_img_body["aspect_ratio"] == "16:9"
    (DATA / ai_img_body["filename"]).unlink(missing_ok=True)

    r_ai_big_vid = client.post(
        "/api/ai/run",
        data={"provider": "Local ONNX", "mode": "Fast", "workflow": "Generate & Motion", "prompt": "keep ratio"},
        files={"media": ("oversize.mp4", b"\x00" * (50 * 1024 * 1024), "video/mp4")},
    )
    assert r_ai_big_vid.status_code == 413

    # 4. Verify web HTML, CSS, JS, and Flutter expose Remove Background, Upscale / Clean, Download PNG, all ratios, and Import Image or Video.
    root = Path(__file__).resolve().parents[2]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (root / "frontend" / "styles.css").read_text(encoding="utf-8")
    js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")

    assert 'id="removeImage"' in html and "Remove Background" in html
    assert 'id="upscaleImage"' in html and "Upscale / Clean" in html
    assert 'id="downloadImage"' in html and "Download PNG" in html
    assert 'id="aiAspect"' in html
    assert 'id="aiMediaInput"' in html and "IMPORT IMAGE OR VIDEO" in html
    assert ".ai-canvas:not(.has-media)" in css
    assert "setAiMediaFile" in js and "#upscaleImage" in js
    assert "Future<void> upscaleImage()" in dart
    assert "Future<void> pickAiMedia()" in dart
    assert "IMPORT IMAGE OR VIDEO" in dart

    get_settings.cache_clear()
    invalidate_model_sync_cache()


def test_image_modes_binary_mime_and_better_onnx_recovery(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from backend import cutout_engine as ce
    from backend.main import _validate_image_upload

    # 1. Verify binary/octet-stream and image/x-webp MIME aliases + LA, P, RGBA, CMYK, WEBP conversions.
    for ext, fmt, mode, color, ctype in [
        ("p.png", "PNG", "P", 3, "binary/octet-stream"),
        ("la.png", "PNG", "LA", (120, 200), "image/x-png"),
        ("cmyk.jpg", "JPEG", "CMYK", (10, 40, 20, 5), "image/pjpeg"),
        ("pic.webp", "WEBP", "RGBA", (90, 140, 250, 255), "image/x-webp"),
    ]:
        buf = BytesIO()
        Image.new(mode, (90, 160), color).save(buf, format=fmt)
        raw = buf.getvalue()
        det_fmt, w, h, ratio = _validate_image_upload(raw, ext, ctype)
        assert (w, h) == (90, 160)
        assert ratio == "9:16"
        rgba_im, dec_fmt = ce.decode_image_rgba(raw)
        assert rgba_im.mode == "RGBA" and rgba_im.size == (90, 160)

    # 2. Verify _run_onnx_cutout recovers cleanly when alpha_matting or birefnet-general ASPP throws ONNX error.
    calls = []
    out_buf = BytesIO()
    Image.new("RGBA", (128, 228), (20, 200, 140, 255)).save(out_buf, format="PNG")
    out_png = out_buf.getvalue()

    class FakeRembg:
        @staticmethod
        def new_session(model_name, **kwargs):
            return {"model": model_name}

        @staticmethod
        def remove(data, session=None, alpha_matting=False):
            calls.append((session["model"], alpha_matting))
            if session["model"] == "birefnet-general":
                raise RuntimeError("ONNXRuntimeError: atrous_conv/Sum")
            return out_png

    import sys
    monkeypatch.setitem(sys.modules, "rembg", FakeRembg)
    monkeypatch.setattr(ce, "_SESSIONS", {})
    prof = {"execution_providers": ["CPUExecutionProvider"], "max_dimension": 1024, "tier": "system-memory", "gpu_accelerated": False}
    cutout_im, provs, used_model = ce._run_onnx_cutout(Image.new("RGBA", (64, 96), (255, 255, 255, 255)), "Better", prof)
    assert used_model == "isnet-general-use"
    assert ("birefnet-general", True) in calls
    assert ("birefnet-general", False) in calls
    assert ("isnet-general-use", False) in calls
    assert cutout_im.size == (64, 96)
    monkeypatch.setattr(ce, "_SESSIONS", {})


def test_provider_reference_normalization_and_ui_ratio_resets(monkeypatch):
    from io import BytesIO
    from pathlib import Path
    from PIL import Image
    from backend.cutout_engine import composite_rgba
    from backend.providers_client import _normalize_reference_png

    # 1. Non-PNG / CMYK / EXIF-rotated inputs normalize cleanly to canonical RGBA PNG for providers & compositing.
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 CW -> 40x20 becomes 20x40
    jpg_buf = BytesIO()
    Image.new("RGB", (40, 20), (20, 120, 210)).save(jpg_buf, format="JPEG", exif=exif.tobytes())
    norm_png = _normalize_reference_png(jpg_buf.getvalue())
    with Image.open(BytesIO(norm_png)) as im:
        assert im.format == "PNG"
        assert im.mode == "RGBA"
        assert im.size == (20, 40)

    cmyk_buf = BytesIO()
    Image.new("CMYK", (24, 24), (10, 20, 30, 5)).save(cmyk_buf, format="JPEG")
    comp = composite_rgba(cmyk_buf.getvalue(), "White")
    with Image.open(BytesIO(comp)) as im_comp:
        assert im_comp.format == "PNG"
        assert im_comp.size == (24, 24)

    # 2. Verify web & Flutter reset ratio on re-import, handle video-before AI compare, and expose clear AI import errors.
    root = Path(__file__).resolve().parents[2]
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    main_dart = (root / "flutter_app" / "lib" / "main.dart").read_text(encoding="utf-8")
    assert "beforeIsVideo: state.aiMedia?.type === 'video'" in app_js
    assert "options.beforeIsVideo === true" in app_js
    assert "statusHint.classList.add('is-error')" in app_js
    assert "_probeVideoRatio" in main_dart
    assert "String? aiMediaError;" in main_dart







