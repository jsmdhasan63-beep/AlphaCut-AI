import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import sys
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .cleanup import cleanup_old_files
from .config import ensure_user_env_file, get_app_data_dir, get_bundle_root, get_settings, get_user_env_path
from .cutout_engine import (
    CutoutError,
    composite_rgba,
    detect_hardware_profile,
    process_image_local,
)
from .bria_client import BriaUnavailable, remove_background_bria
from .kaggle_client import is_internet_connected, kaggle_small_models_status
from .leonardo_client import config_status
from .nvidia_local import (
    NvidiaLocalError,
    activate_nvidia_model,
    detect_system_capabilities,
    guide_with_nvidia,
    locate_nvidia_model,
    nvidia_local_status,
    start_download_missing_models,
)
from .nle_bridge import (
    AVAILABLE_TRACKS,
    create_bridge_session,
    insert_asset,
    verified_session,
)
from .ai_providers import (
    BETTER_MODE_PROVIDERS,
    ENHANCEMENT_PROVIDERS,
    FAST_MODE_PROVIDERS,
    ProviderUnavailable,
    enhance_image,
    get_available_models,
    get_mode_model_matrix,
    route_ai,
    smart_switch_status,
    sync_available_models,
)
from .supabase_client import (
    CloudStorageError,
    CloudStorageLimitError,
    cleanup_expired_cloud_downloads,
    ensure_bucket_exists,
    list_tracked_cloud_objects,
    record_download,
    record_job,
    sync_status,
    upload_cloud_file,
)
from . import updater
from .video_engine import VideoRejected, validate_video

ROOT = get_bundle_root()
DATA = (get_app_data_dir() / "data") if getattr(sys, "frozen", False) else (ROOT / "backend" / "data")
DATA.mkdir(parents=True, exist_ok=True)


async def _storage_cleanup_loop() -> None:
    while True:
        await asyncio.sleep(900)
        s = get_settings()
        cleanup_expired_cloud_downloads(s.download_delete_hours)
        cleanup_old_files(DATA, s.auto_delete_hours)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if getattr(sys, "frozen", False):
        ensure_user_env_file()
    s = get_settings()
    cleanup_expired_cloud_downloads(s.download_delete_hours)
    task = asyncio.create_task(_storage_cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="AlphaCut AI Studio", version=(ROOT / "VERSION").read_text().strip(), lifespan=lifespan)


@app.get("/api/health")
def health():
    s = get_settings()
    hw = detect_hardware_profile()
    cleanup_summary = cleanup_expired_cloud_downloads(s.download_delete_hours)
    return {
        "status": "ok",
        "version": app.version,
        "local_cutout": "rembg/onnxruntime",
        "hardware": hw,
        "fast_providers": list(FAST_MODE_PROVIDERS),
        "better_providers": list(BETTER_MODE_PROVIDERS),
        "enhancement_providers": list(ENHANCEMENT_PROVIDERS),
        "smart_router": smart_switch_status(),
        "nvidia_local": nvidia_local_status(),
        "cloud_sync": sync_status(),
        "cloud_cleanup": cleanup_summary,
        "leonardo": config_status(),
        "video_limit_bytes": s.max_video_bytes,
        "cloud_file_limit_bytes": s.max_cloud_file_bytes,
    }


@app.get("/api/bridge")
def bridge(request: Request):
    return create_bridge_session(request)


@app.get("/api/modes/matrix")
def mode_matrix():
    return {"ok": True, **get_mode_model_matrix()}


@app.get("/api/models/available")
def available_models():
    return get_available_models()


@app.api_route("/api/models/sync", methods=["GET", "POST"])
def sync_models():
    return sync_available_models(force_live=True)


@app.post("/api/cutout")
async def cutout(
    file: UploadFile = File(...),
    quality: str = Form("Fast"),
    backdrop: str = Form("Alpha"),
    engine: str = Form(""),
    sub_model: str = Form(""),
):
    if file.content_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise HTTPException(415, "Upload PNG, JPG, or WEBP image files.")
    raw = await file.read(25 * 1024 * 1024 + 1)
    if not raw:
        raise HTTPException(400, "The uploaded image is empty.")
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(413, "Image must be 25 MB or smaller.")

    s = get_settings()
    cleanup_old_files(DATA, s.auto_delete_hours)

    default_engine = "Groq" if quality == "Fast" else "Bria"
    selected_engine = (engine or "").strip() or default_engine
    if selected_engine.lower() in {"kaggle", "nvidia online"} and quality != "Fast":
        raise HTTPException(400, "Kaggle-hosted NVIDIA models run ONLY in Fast Mode when internet is connected and are hidden in Better Mode.")

    result: bytes | None = None
    meta: dict = {}
    if quality == "Better" and selected_engine.lower() in {"bria", "auto"} and s.bria_api_key.strip():
        try:
            bria_bytes, bria_meta = remove_background_bria(raw, prompt="High precision subject cutout")
            result = composite_rgba(bria_bytes, backdrop)
            meta = {
                "quality": "Better",
                "model": bria_meta.get("model", "rmbg-2.0"),
                "provider": "Bria",
                "default_provider": "Bria",
                "selected_engine": selected_engine,
                "alpha_matting": True,
                "remove_bg_web": bria_meta.get("remove_bg_web"),
            }
        except BriaUnavailable:
            result = None

    if result is None:
        try:
            # Standalone local ONNX cutout and local enhancement run strictly locally; no cloud staging forced.
            result, meta = process_image_local(raw, quality=quality, backdrop=backdrop)
            meta["default_provider"] = default_engine
            meta["selected_engine"] = selected_engine
            if sub_model.strip():
                meta["selected_sub_model"] = sub_model.strip()
        except CutoutError as e:
            raise HTTPException(503, str(e))

    name = f"{uuid.uuid4().hex}.png"
    path = DATA / name
    path.write_bytes(result)
    sync_available_models(force_live=False)
    return {
        "ok": True,
        "download": f"/api/download/{name}",
        "filename": name,
        "bytes": len(result),
        "meta": meta,
    }


@app.post("/api/enhance")
async def enhance(
    file: UploadFile = File(...),
    provider: str = Form("Auto"),
    upscale_factor: float = Form(2.0),
    preserve_alpha: bool = Form(True),
    prompt: str = Form(""),
):
    if file.content_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise HTTPException(415, "Upload PNG, JPG, or WEBP image files.")
    s = get_settings()
    max_bytes = s.max_cloud_file_bytes
    raw = await file.read(max_bytes + 1)
    if not raw:
        raise HTTPException(400, "The uploaded image is empty.")
    if len(raw) > max_bytes:
        raise HTTPException(413, "File exceeds the 50 MB limit.")

    cleanup_old_files(DATA, s.auto_delete_hours)

    try:
        result = enhance_image(
            raw,
            provider=provider,
            upscale_factor=upscale_factor,
            preserve_alpha=preserve_alpha,
            prompt=prompt,
        )
    except ProviderUnavailable as e:
        raise HTTPException(503, str(e))

    if not result.get("offline_fallback"):
        record_job("enhance", "Fast", result.get("provider", provider), "completed", result.get("meta"))
    return result


@app.post("/api/video/validate")
async def video_validate(file: UploadFile = File(...), quality: str = Form("Fast"), engine: str = Form(""), sub_model: str = Form("")):
    max_bytes = get_settings().max_video_bytes
    raw = await file.read(max_bytes + 1)
    try:
        validate_video(file.filename or "", len(raw))
    except VideoRejected as e:
        raise HTTPException(413 if len(raw) >= get_settings().max_video_bytes else 400, str(e))
    default_engine = "Groq" if quality == "Fast" else "Bria"
    selected_engine = (engine or "").strip() or default_engine
    if selected_engine.lower() in {"kaggle", "nvidia online"} and quality != "Fast":
        raise HTTPException(400, "Kaggle-hosted NVIDIA models run ONLY in Fast Mode when internet is connected and are hidden in Better Mode.")
    name = f"{uuid.uuid4().hex}_{Path(file.filename or 'clip').name}"
    (DATA / name).write_bytes(raw)
    nv = guide_with_nvidia(workspace="video", mode=quality, prompt=f"Video clip staged ({quality}): {Path(file.filename or 'clip').name}")
    frame_role = "fast-region-detection" if quality == "Fast" else ("upscale-refinement" if quality == "Upscale / Clean" else "frame-level-refinement")
    return {
        "ok": True,
        "staged": True,
        "quality": quality,
        "default_provider": default_engine,
        "selected_engine": selected_engine,
        "selected_sub_model": sub_model.strip() or None,
        "frame_analysis": frame_role,
        "kaggle_available": quality == "Fast" and kaggle_small_models_status()["enabled"],
        "nvidia_model": nv["model"],
        "nvidia_active": nv["available"],
        "nvidia_guidance": nv.get("guidance"),
        "message": f"Video accepted and staged ({default_engine} default · {nv['model']}). Frame-by-frame alpha-video matting is not enabled in this build.",
    }


@app.get("/api/system/capabilities")
def system_capabilities():
    return {"ok": True, **detect_system_capabilities()}


@app.get("/api/nvidia/status")
def nvidia_status():
    return {"ok": True, **nvidia_local_status()}


@app.post("/api/nvidia/locate")
def nvidia_locate(model_id: str = Form(...), local_path: str = Form(...)):
    try:
        res = locate_nvidia_model(model_id, local_path)
        res["available_models"] = sync_available_models(force_live=False)
        return res
    except NvidiaLocalError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/nvidia/download")
def nvidia_download(model_id: str = Form(""), fp4_vl: bool = Form(False)):
    try:
        res = start_download_missing_models(model_id or None, use_fp4_vl=fp4_vl, run_async=True)
        res["available_models"] = sync_available_models(force_live=False)
        return res
    except NvidiaLocalError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/nvidia/activate")
def nvidia_activate(model_id: str = Form(...)):
    try:
        activation = activate_nvidia_model(model_id, auto_triggered=False)
        return {"ok": True, "activation": activation, "status": nvidia_local_status(), "available_models": sync_available_models(force_live=False)}
    except NvidiaLocalError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/download/{name}")
def download(name: str, preview: bool = False):
    if Path(name).name != name:
        raise HTTPException(400, "Invalid file name")
    p = DATA / name
    if not p.is_file():
        raise HTTPException(404, "File not found")
    if not preview:
        record_download(name)
    media = "video/mp4" if p.suffix.lower() == ".mp4" else "image/png"
    out_name = "alphacut-result.mp4" if media == "video/mp4" else "alphacut-result.png"
    return FileResponse(p, media_type=media, filename=out_name)


@app.get("/api/storage/status")
def storage_status():
    s = get_settings()
    cleanup = cleanup_expired_cloud_downloads(s.download_delete_hours)
    tracked = list_tracked_cloud_objects()
    return {
        "ok": True,
        "storage": sync_status(),
        "tracked_count": len(tracked),
        "tracked": tracked,
        "cleanup": cleanup,
    }


@app.post("/api/storage/init")
def storage_init():
    info = ensure_bucket_exists()
    return {"ok": bool(info.get("ok") or not sync_status()["enabled"]), **info}


@app.post("/api/storage/stage")
async def storage_stage(
    file: UploadFile = File(...),
    purpose: str = Form("online-analysis"),
):
    allowed = {
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "video/mp4",
        "video/quicktime",
        "video/webm",
    }
    if file.content_type and file.content_type not in allowed:
        raise HTTPException(415, "Unsupported media type for online cloud staging.")
    s = get_settings()
    max_bytes = s.max_cloud_file_bytes
    raw = await file.read(max_bytes + 1)
    if not raw:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(raw) > max_bytes:
        raise HTTPException(413, "Cloud storage file size exceeds the 50 MB limit.")
    try:
        res = upload_cloud_file(
            raw,
            file.filename or "staged_asset.bin",
            content_type=file.content_type or "application/octet-stream",
            purpose=purpose,
        )
        return {"ok": True, **res}
    except CloudStorageLimitError as e:
        raise HTTPException(413, str(e))
    except CloudStorageError as e:
        raise HTTPException(503, str(e))


@app.post("/api/storage/downloaded")
def storage_mark_downloaded(identifier: str = Form(...)):
    rec = record_download(identifier)
    return {"ok": True, "recorded": rec is not None, "record": rec}


@app.post("/api/storage/cleanup")
def storage_cleanup():
    s = get_settings()
    cloud_res = cleanup_expired_cloud_downloads(s.download_delete_hours)
    local_removed = cleanup_old_files(DATA, s.auto_delete_hours)
    return {"ok": True, "cloud": cloud_res, "local_removed": local_removed}


@app.post("/api/ai/run")
async def ai_run(
    provider: str = Form("Auto"),
    mode: str = Form("Fast"),
    prompt: str = Form(""),
    workflow: str = Form("Generate & Motion"),
    fast_model: str = Form(""),
    sub_model: str = Form(""),
    width: int = Form(1024),
    height: int = Form(1024),
    quantity: int = Form(1),
    negative_prompt: str = Form(""),
    upscale_factor: float = Form(2.0),
    aspect_ratio: str = Form("1:1"),
    look: str = Form("kodak_film"),
    references: list[UploadFile] = File(default=[]),
):
    if len(references) > 4:
        raise HTTPException(400, "Use up to four reference images.")
    s = get_settings()
    max_bytes = s.max_cloud_file_bytes
    ref_bytes: list[bytes] = []
    for ref in references:
        if ref.content_type not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            raise HTTPException(415, "Reference files must be images.")
        data = await ref.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(413, "Each reference file must be 50 MB or smaller.")
        ref_bytes.append(data)

    if not prompt.strip() and not ref_bytes:
        raise HTTPException(400, "Add a creative direction or upload a reference image.")

    cleanup_old_files(DATA, s.auto_delete_hours)
    cleanup_expired_cloud_downloads(s.download_delete_hours)

    try:
        result = route_ai(
            provider,
            mode,
            prompt,
            ref_bytes,
            workflow=workflow,
            fast_model=fast_model or None,
            sub_model=sub_model or None,
            width=width,
            height=height,
            quantity=quantity,
            negative_prompt=negative_prompt or None,
            upscale_factor=upscale_factor,
            aspect_ratio=aspect_ratio,
            look=look,
        )
    except ProviderUnavailable as e:
        raise HTTPException(503, str(e))

    if not result.get("offline_fallback"):
        record_job("ai_run", mode, result.get("provider", provider), "completed", result.get("meta"))
    return result


@app.get("/api/nle/tracks")
def nle_tracks(request: Request):
    session = verified_session(request)
    if not session:
        raise HTTPException(403, "A verified NLE bridge session is required.")
    return {"host": session["host"], "tracks": AVAILABLE_TRACKS.copy(), "adapter_available": False}


@app.post("/api/nle/insert")
async def nle_insert(
    request: Request,
    track: str = Form(...),
    asset: UploadFile = File(...),
):
    session = verified_session(request)
    if not session:
        raise HTTPException(403, "A verified NLE bridge session is required.")
    if track not in AVAILABLE_TRACKS:
        raise HTTPException(400, "Choose a valid timeline track (V1–V6).")
    filename = Path(asset.filename or "").name
    suffix = Path(filename).suffix.lower()
    allowed = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".webm"}
    if suffix not in allowed:
        raise HTTPException(415, "The processed asset must be PNG, JPG, WEBP, MP4, MOV or WEBM.")
    max_bytes = 25 * 1024 * 1024 if suffix in {".png", ".jpg", ".jpeg", ".webp"} else get_settings().max_video_bytes - 1
    raw = await asset.read(max_bytes + 1)
    if not raw:
        raise HTTPException(400, "No processed asset was supplied.")
    if len(raw) > max_bytes:
        raise HTTPException(413, "The processed asset exceeds its permitted size.")
    try:
        insert_asset(session["host"], "", track)
    except NotImplementedError as exc:
        raise HTTPException(501, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    raise HTTPException(501, "NLE insertion is unavailable; no timeline change was made.")


@app.post("/api/bridge/insert")
async def bridge_insert(request: Request, track: str = Form(...), asset: UploadFile = File(...)):
    return await nle_insert(request, track, asset)


@app.get("/api/status")
def status():
    s = get_settings()
    cleanup = cleanup_expired_cloud_downloads(s.download_delete_hours)
    return {
        "hardware": detect_hardware_profile(),
        "smart_router": smart_switch_status(),
        "nvidia_local": nvidia_local_status(),
        "cloud": sync_status(),
        "cloud_cleanup": cleanup,
        "leonardo": config_status(),
        "app_data_env_path": str(get_user_env_path()),
        "version": updater.current_version(),
    }


@app.get("/api/system/update-check")
@app.get("/api/update/check")
async def update_check(platform: str = ""):
    try:
        return await updater.check_update(target_platform=platform or None)
    except Exception as e:
        raise HTTPException(503, f"Update check unavailable: {e}")


@app.post("/api/system/update-apply")
@app.post("/api/update/apply")
async def update_apply(platform: str = Form(""), install: bool = Form(True)):
    try:
        return await updater.apply_update(target_platform=platform or None, install=install)
    except Exception as e:
        raise HTTPException(500, str(e))


app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")
