import asyncio
from contextlib import asynccontextmanager, suppress
from io import BytesIO
from pathlib import Path
import sys
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageFile, ImageOps

from .cleanup import cleanup_old_files
from .config import ensure_user_env_file, get_app_data_dir, get_bundle_root, get_settings, get_user_env_path
from .cutout_engine import (
    CutoutError,
    composite_rgba,
    decode_image_rgba,
    detect_aspect_ratio_label,
    detect_hardware_profile,
    extract_video_first_frame,
    frame_to_aspect_ratio,
    probe_video_dimensions,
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
from .providers_client import _run_nvidia_nim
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


_IMAGE_MIME_ALLOW = {
    "image/png",
    "image/x-png",
    "image/jpeg",
    "image/jpg",
    "image/pjpeg",
    "image/webp",
    "image/x-webp",
    "application/octet-stream",
    "binary/octet-stream",
    "",
}
_IMAGE_EXT_ALLOW = {".png", ".jpg", ".jpeg", ".webp"}


def _validate_image_upload(
    raw: bytes,
    filename: str | None,
    content_type: str | None,
    *,
    allow_gif: bool = False,
) -> tuple[str, int, int, str]:
    """Validate uploaded image via MIME/extension aliases plus actual Pillow header decoding."""
    if not raw:
        raise HTTPException(400, "The uploaded image is empty.")
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    allowed_mimes = _IMAGE_MIME_ALLOW | ({"image/gif"} if allow_gif else set())
    ext = Path(filename or "").suffix.lower()
    allowed_exts = _IMAGE_EXT_ALLOW | ({".gif"} if allow_gif else set())
    if ctype and not ctype.startswith("image/") and ctype not in allowed_mimes and ext not in allowed_exts:
        raise HTTPException(415, "Upload PNG, JPG/JPEG, or WEBP image files.")
    prev_trunc = ImageFile.LOAD_TRUNCATED_IMAGES
    try:
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        im = Image.open(BytesIO(raw))
        fmt = (im.format or "").upper()
        if getattr(im, "is_animated", False):
            im.seek(0)
        im.load()
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        w, h = im.size
    except Exception as exc:
        if ext and ext not in allowed_exts and ctype in {"", "application/octet-stream", "binary/octet-stream"}:
            raise HTTPException(415, "Upload PNG, JPG/JPEG, or WEBP image files.") from exc
        raise HTTPException(415, f"Corrupted or unsupported image payload ({exc}).") from exc
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = prev_trunc
    valid_fmts = {"PNG", "JPEG", "MPO", "WEBP"} | ({"GIF"} if allow_gif else set())
    if fmt not in valid_fmts:
        raise HTTPException(415, f"Unsupported image container '{fmt or 'unknown'}'. Upload PNG, JPG, or WEBP.")
    return ("JPEG" if fmt == "MPO" else fmt), w, h, detect_aspect_ratio_label(w, h)


@app.post("/api/cutout")
async def cutout(
    file: UploadFile = File(...),
    quality: str = Form("Fast"),
    backdrop: str = Form("Alpha"),
    engine: str = Form(""),
    sub_model: str = Form(""),
    aspect_ratio: str = Form("Original"),
):
    raw = await file.read(25 * 1024 * 1024 + 1)
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(413, "Image must be 25 MB or smaller.")
    src_fmt, src_w, src_h, detected_ratio = _validate_image_upload(raw, file.filename, file.content_type)

    s = get_settings()
    cleanup_old_files(DATA, s.auto_delete_hours)

    default_engine = "Groq" if quality == "Fast" else "Bria"
    selected_engine = (engine or "").strip() or default_engine
    if selected_engine.lower() == "openrouter":
        raise HTTPException(400, "OpenRouter runs strictly in AI Mode Better tier and cannot be used in cutout mode.")
    if selected_engine.lower() in {"kaggle", "nvidia online"} and quality != "Fast":
        raise HTTPException(400, "Kaggle-hosted NVIDIA models run ONLY in Fast Mode when internet is connected and are hidden in Better Mode.")

    result: bytes | None = None
    meta: dict = {}
    nim_cutout_note: dict | None = None
    if selected_engine.lower() == "nvidia nim" and s.nvidia_api_key.strip():
        try:
            nim_cutout_note = _run_nvidia_nim(
                f"Analyze foreground cutout subject and edge regions for {quality} mode.",
                mode="Better" if quality == "Better" else "Fast",
                workflow="Smart Edit & Multi-Ref",
                references=[raw],
                model_override=sub_model or None,
            )
        except ProviderUnavailable:
            nim_cutout_note = None

    if quality == "Better" and selected_engine.lower() in {"bria", "auto"} and s.bria_api_key.strip():
        try:
            bria_bytes, bria_meta = remove_background_bria(raw, prompt="High precision subject cutout")
            bria_rgba, _ = decode_image_rgba(bria_bytes)
            framed_bria = frame_to_aspect_ratio(bria_rgba, aspect_ratio)
            buf = BytesIO()
            framed_bria.save(buf, format="PNG", optimize=True)
            result = composite_rgba(buf.getvalue(), backdrop)
            meta = {
                "quality": "Better",
                "model": bria_meta.get("model", "rmbg-2.0"),
                "provider": "Bria",
                "default_provider": "Bria",
                "selected_engine": selected_engine,
                "source_format": src_fmt,
                "source_size": [src_w, src_h],
                "detected_aspect_ratio": detected_ratio,
                "aspect_ratio": aspect_ratio or "Original",
                "alpha_matting": True,
                "remove_bg_web": bria_meta.get("remove_bg_web"),
            }
        except BriaUnavailable:
            result = None

    if result is None:
        try:
            # Standalone local ONNX cutout and local enhancement run strictly locally; no cloud staging forced.
            result, meta = process_image_local(raw, quality=quality, backdrop=backdrop, aspect_ratio=aspect_ratio)
            meta["default_provider"] = default_engine
            meta["selected_engine"] = selected_engine
            meta.setdefault("source_format", src_fmt)
            meta.setdefault("detected_aspect_ratio", detected_ratio)
            meta.setdefault("aspect_ratio", aspect_ratio or "Original")
            if sub_model.strip():
                meta["selected_sub_model"] = sub_model.strip()
            if nim_cutout_note:
                meta["nvidia_nim_active"] = True
                meta["nvidia_nim_model"] = nim_cutout_note.get("model")
                meta["nvidia_nim_guidance"] = nim_cutout_note.get("directive")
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
    mode: str = Form("Fast"),
    sub_model: str = Form(""),
    aspect_ratio: str = Form("Original"),
    backdrop: str = Form("Alpha"),
    upscale_factor: float = Form(2.0),
    preserve_alpha: bool = Form(True),
    prompt: str = Form(""),
):
    s = get_settings()
    max_bytes = s.max_cloud_file_bytes
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(413, "File exceeds the 50 MB limit.")
    _fmt, _w, _h, detected_ratio = _validate_image_upload(raw, file.filename, file.content_type)

    cleanup_old_files(DATA, s.auto_delete_hours)

    effective_ratio = (aspect_ratio or "").strip() or "Original"
    try:
        result = enhance_image(
            raw,
            provider=provider,
            upscale_factor=upscale_factor,
            preserve_alpha=preserve_alpha,
            prompt=prompt,
            mode=mode,
            aspect_ratio=effective_ratio,
            backdrop=backdrop,
            sub_model=sub_model or None,
        )
    except ProviderUnavailable as e:
        raise HTTPException(503, str(e))

    result.setdefault("detected_aspect_ratio", detected_ratio)
    if not result.get("offline_fallback"):
        record_job("enhance", mode, result.get("provider", provider), "completed", result.get("meta"))
    return result


@app.post("/api/video/validate")
async def video_validate(
    file: UploadFile = File(...),
    quality: str = Form("Fast"),
    engine: str = Form(""),
    sub_model: str = Form(""),
    aspect_ratio: str = Form("Original"),
):
    max_bytes = get_settings().max_video_bytes
    raw = await file.read(max_bytes + 1)
    try:
        validate_video(file.filename or "", len(raw))
    except VideoRejected as e:
        raise HTTPException(413 if len(raw) >= get_settings().max_video_bytes else 400, str(e))
    default_engine = "Groq" if quality == "Fast" else "Bria"
    selected_engine = (engine or "").strip() or default_engine
    if selected_engine.lower() == "openrouter":
        raise HTTPException(400, "OpenRouter runs strictly in AI Mode Better tier and cannot be used in video mode.")
    if selected_engine.lower() in {"kaggle", "nvidia online"} and quality != "Fast":
        raise HTTPException(400, "Kaggle-hosted NVIDIA models run ONLY in Fast Mode when internet is connected and are hidden in Better Mode.")
    safe_name = Path(file.filename or "clip.mp4").name
    name = f"{uuid.uuid4().hex}_{safe_name}"
    (DATA / name).write_bytes(raw)
    dims = probe_video_dimensions(raw, safe_name)
    vid_w, vid_h = dims if dims else (0, 0)
    detected_ratio = detect_aspect_ratio_label(vid_w, vid_h) if dims else "Original"
    preview_url: str | None = None
    frame_png = extract_video_first_frame(raw, Path(safe_name).suffix.lower() or ".mp4")
    if frame_png:
        if vid_w <= 0 or vid_h <= 0:
            try:
                f_img, _ = decode_image_rgba(frame_png)
                vid_w, vid_h = f_img.size
                detected_ratio = detect_aspect_ratio_label(vid_w, vid_h)
            except Exception:
                pass
        frame_name = f"{uuid.uuid4().hex}_frame.png"
        (DATA / frame_name).write_bytes(frame_png)
        preview_url = f"/api/download/{frame_name}"
    s = get_settings()
    nim_video_note: dict | None = None
    if selected_engine.lower() == "nvidia nim" and s.nvidia_api_key.strip():
        try:
            nim_video_note = _run_nvidia_nim(
                f"Analyze motion cutout region and temporal boundaries for {quality} video clip: {safe_name}",
                mode="Better" if quality == "Better" else "Fast",
                workflow="Generate & Motion",
                model_override=sub_model or None,
            )
        except ProviderUnavailable:
            nim_video_note = None
    nv = guide_with_nvidia(workspace="video", mode=quality, prompt=f"Video clip staged ({quality}): {safe_name}")
    frame_role = "fast-region-detection" if quality == "Fast" else ("upscale-refinement" if quality == "Upscale / Clean" else "frame-level-refinement")
    resolved_ratio = (aspect_ratio or "").strip() or "Original"
    if resolved_ratio.lower() in {"original", "auto"} and detected_ratio != "Original":
        resolved_ratio = detected_ratio
    return {
        "ok": True,
        "staged": True,
        "quality": quality,
        "width": vid_w or None,
        "height": vid_h or None,
        "detected_aspect_ratio": detected_ratio,
        "aspect_ratio": resolved_ratio,
        "preview_url": preview_url,
        "default_provider": default_engine,
        "selected_engine": selected_engine,
        "selected_sub_model": sub_model.strip() or None,
        "frame_analysis": frame_role,
        "kaggle_available": quality == "Fast" and kaggle_small_models_status()["enabled"],
        "nvidia_model": nv["model"],
        "nvidia_active": nv["available"],
        "nvidia_guidance": nv.get("guidance"),
        "nvidia_nim_active": bool(nim_video_note),
        "nvidia_nim_model": nim_video_note.get("model") if nim_video_note else None,
        "nvidia_nim_guidance": nim_video_note.get("directive") if nim_video_note else None,
        "message": f"Video accepted and staged ({selected_engine} · {nim_video_note['model'] if nim_video_note else nv['model']}). Frame-by-frame alpha-video matting is not enabled in this build.",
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


_DOWNLOAD_MEDIA_TYPES = {
    ".png": ("image/png", "alphacut-result.png"),
    ".jpg": ("image/jpeg", "alphacut-result.jpg"),
    ".jpeg": ("image/jpeg", "alphacut-result.jpg"),
    ".webp": ("image/webp", "alphacut-result.webp"),
    ".gif": ("image/gif", "alphacut-result.gif"),
    ".mp4": ("video/mp4", "alphacut-result.mp4"),
    ".webm": ("video/webm", "alphacut-result.webm"),
    ".mov": ("video/quicktime", "alphacut-result.mov"),
}


@app.get("/api/download/{name}")
def download(name: str, preview: bool = False):
    if Path(name).name != name:
        raise HTTPException(400, "Invalid file name")
    p = DATA / name
    if not p.is_file() or p.stat().st_size <= 0:
        raise HTTPException(404, "File not found or empty")
    if not preview:
        record_download(name)
    media, out_name = _DOWNLOAD_MEDIA_TYPES.get(p.suffix.lower(), ("application/octet-stream", name))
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
    aspect_ratio: str = Form("Original"),
    look: str = Form("kodak_film"),
    media: UploadFile | None = File(default=None),
    references: list[UploadFile] = File(default=[]),
):
    if len(references) > 4:
        raise HTTPException(400, "Use up to four reference images.")
    s = get_settings()
    max_bytes = s.max_cloud_file_bytes
    ref_bytes: list[bytes] = []
    detected_ref_ratio: str | None = None
    has_video_media_without_frame = False

    if media is not None and (media.filename or "").strip():
        m_name = media.filename or ""
        m_ext = Path(m_name).suffix.lower()
        m_type = (media.content_type or "").lower()
        is_video_import = m_ext in {".mp4", ".mov", ".webm"} or m_type.startswith("video/")
        if is_video_import:
            vid_limit = s.max_video_bytes
            m_data = await media.read(vid_limit + 1)
            try:
                validate_video(m_name, len(m_data))
            except VideoRejected as exc:
                raise HTTPException(413 if len(m_data) >= vid_limit else 400, str(exc))
            dims = probe_video_dimensions(m_data, m_name)
            if dims:
                detected_ref_ratio = detect_aspect_ratio_label(dims[0], dims[1])
            frame_png = extract_video_first_frame(m_data, m_ext or ".mp4")
            if frame_png:
                ref_bytes.append(frame_png)
                if not detected_ref_ratio or detected_ref_ratio == "Original":
                    f_im, _ = decode_image_rgba(frame_png)
                    detected_ref_ratio = detect_aspect_ratio_label(f_im.width, f_im.height)
            else:
                has_video_media_without_frame = True
        else:
            m_data = await media.read(25 * 1024 * 1024 + 1)
            if len(m_data) > 25 * 1024 * 1024:
                raise HTTPException(413, "Imported image must be 25 MB or smaller.")
            _fmt, _w, _h, m_ratio = _validate_image_upload(m_data, m_name, media.content_type, allow_gif=True)
            detected_ref_ratio = m_ratio
            ref_bytes.append(m_data)

    for ref in references:
        data = await ref.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(413, "Each reference file must be 50 MB or smaller.")
        _fmt, _w, _h, ratio_label = _validate_image_upload(data, ref.filename, ref.content_type, allow_gif=True)
        if detected_ref_ratio is None:
            detected_ref_ratio = ratio_label
        ref_bytes.append(data)

    effective_aspect_ratio = (aspect_ratio or "").strip() or "Original"
    if effective_aspect_ratio.lower() in {"original", "auto"} and detected_ref_ratio and detected_ref_ratio != "Original":
        effective_aspect_ratio = detected_ref_ratio

    if not prompt.strip() and not ref_bytes:
        if has_video_media_without_frame:
            raise HTTPException(400, "Imported video frame extraction requires ffmpeg; add a creative direction prompt or upload an image.")
        raise HTTPException(400, "Add a creative direction or upload a reference image.")
    if provider.strip().lower() == "openrouter" and mode.strip().title() != "Better":
        raise HTTPException(400, "OpenRouter runs strictly in AI Mode Better tier and cannot be used in Fast mode.")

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
            aspect_ratio=effective_aspect_ratio,
            look=look,
        )
    except ProviderUnavailable as e:
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"AI processing failed unexpectedly: {e}")

    if detected_ref_ratio and detected_ref_ratio != "Original":
        result.setdefault("detected_aspect_ratio", detected_ref_ratio)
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
