from functools import lru_cache
import os
from pathlib import Path
import sys

from pydantic_settings import BaseSettings, SettingsConfigDict


def get_bundle_root() -> Path:
    """Resolve bundled read-only assets root (PyInstaller _MEIPASS or repo root)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def get_app_data_dir(*, create: bool = False) -> Path:
    """Return persistent per-user app-data folder so updates never wipe API keys."""
    override = os.getenv("ALPHACUT_DATA_DIR", "").strip()
    if override:
        target = Path(override).expanduser().resolve()
    elif os.name == "nt":
        base = os.getenv("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        target = Path(base) / "AlphaCutAI"
    elif sys.platform == "darwin":
        target = Path.home() / "Library" / "Application Support" / "AlphaCutAI"
    else:
        base = os.getenv("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        target = Path(base) / "AlphaCutAI"
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def get_user_env_path() -> Path:
    return get_app_data_dir(create=False) / ".env"


def ensure_user_env_file() -> Path:
    """Create a user-owned .env inside OS app-data if missing without overwriting existing keys."""
    env_path = get_app_data_dir(create=True) / ".env"
    if not env_path.exists():
        env_path.write_text(
            "# AlphaCut AI Studio — Persistent User API Keys & Settings\n"
            "# Stored outside the application install directory so updates preserve your keys.\n",
            encoding="utf-8",
        )
    return env_path


class Settings(BaseSettings):
    host: str = "127.0.0.1"
    port: int = 49152
    max_video_mb: int = 50
    max_video_bytes: int = 50 * 1024 * 1024
    max_cloud_file_bytes: int = 50 * 1024 * 1024
    auto_delete_hours: int = 24
    download_delete_hours: int = 6
    offline_fast_model: str = "isnet-general-use"
    offline_better_model: str = "birefnet-general"
    offline_alpha_matting: bool = True
    fast_mode_default_provider: str = "groq"
    ai_mode_default_provider: str = "bria"
    auto_update_enabled: bool = True
    bridge_shared_token: str = ""
    update_manifest_url: str = "https://api.github.com/repos/jsmdhasan63-beep/AlphaCut-AI/releases/latest"
    tinyfish_api_key: str = ""
    tinyfish_base_url: str = "https://agent.tinyfish.ai/v1"
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    supabase_bucket: str = "alphacut-outputs"
    supabase_s3_endpoint: str = ""
    supabase_s3_region: str = "us-east-1"
    supabase_s3_access_key_id: str = ""
    supabase_s3_secret_access_key: str = ""
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_fast_model: str = "meta-llama/llama-4-scout-17b-16e-instruct"
    groq_better_model: str = "meta-llama/llama-4-scout-17b-16e-instruct"
    aiml_api_key: str = ""
    aiml_base_url: str = "https://api.aimlapi.com/v1"
    aiml_fast_model: str = "flux/schnell"
    aiml_better_model: str = "flux-pro/v1.1"
    aiml_subject_model: str = "bria/remove-background"
    leonardo_api_key: str = ""
    leonardo_base_url: str = "https://cloud.leonardo.ai/api/rest/v2"
    leonardo_v1_url: str = "https://cloud.leonardo.ai/api/rest/v1"
    leonardo_fast_model: str = "flux-schnell"
    leonardo_better_model: str = "lucid-origin"
    leonardo_motion_fast_model: str = "motion_2.0-fast"
    leonardo_mcp_url: str = "https://mcp.leonardo.ai/v2/mcp"
    bria_api_key: str = ""
    bria_base_url: str = "https://engine.prod.bria-api.com"
    bria_remove_bg_web_url: str = "https://remove-bg.bria.ai/"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_fast_model: str = "gpt-image-1-mini"
    openai_better_model: str = "gpt-image-1"
    openai_extra_model: str = ""
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_better_model: str = "google/gemini-2.5-flash-image-preview"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_fast_model: str = "gemini-2.5-flash-image"
    gemini_better_model: str = "gemini-2.5-flash-image"
    gemini_extra_model: str = ""
    kaggle_small_models_enabled: bool = True
    kaggle_fast_mode_only: bool = True
    kaggle_requires_internet: bool = True
    kaggle_small_model_1: str = "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
    kaggle_small_model_2: str = "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
    kaggle_username: str = ""
    kaggle_api_key: str = ""
    kaggle_base_url: str = "https://www.kaggle.com/api/v1"
    kaggle_inference_url: str = ""
    nvidia_online_model_3: str = ""
    nvidia_online_model_4: str = ""
    nvidia_api_key: str = ""
    nvidia_nim_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_nim_fast_model: str = ""
    nvidia_nim_better_model: str = ""
    nvidia_local_enabled: bool = True
    nvidia_auto_activate_on_download: bool = True
    nvidia_models_dir: str = "models"
    nvidia_fast_model: str = "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
    nvidia_fast_repo: str = "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB"
    nvidia_better_model: str = "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
    nvidia_bolt_base_url: str = "http://127.0.0.1:49160/v1"
    nvidia_vl_base_url: str = "http://127.0.0.1:49161/v1"
    nvidia_local_api_key: str = ""
    alphacut_device: str = "auto"
    alphacut_vram_gb: float = 0.0
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)


@lru_cache
def get_settings() -> Settings:
    bundle_env = get_bundle_root() / ".env"
    user_env = get_user_env_path()
    candidates: list[Path] = [bundle_env]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir / ".env", exe_dir.parent / ".env"])
    candidates.append(user_env)
    found: list[str] = []
    for p in candidates:
        try:
            if p.is_file() and str(p) not in found:
                with p.open("r", encoding="utf-8"):
                    pass
                found.append(str(p))
        except OSError:
            continue
    return Settings(_env_file=tuple(found) if found else ".env")
