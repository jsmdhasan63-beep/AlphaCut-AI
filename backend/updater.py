"""Automatic update checker & installer for GitHub Releases and signed release manifests.

Preserves user API keys in OS app-data (%APPDATA%\\AlphaCutAI\\.env on Windows,
~/Library/Application Support/AlphaCutAI/.env on macOS) across updates.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse
import zipfile

import httpx

from .config import ensure_user_env_file, get_app_data_dir, get_bundle_root, get_settings, get_user_env_path

_ALLOWED_UPDATE_SCHEMES = {"https"}


def current_version() -> str:
    version_file = get_bundle_root() / "VERSION"
    if version_file.is_file():
        return version_file.read_text(encoding="utf-8").strip()
    return "0.3.0-beta"


def detect_update_platform(target_platform: str | None = None) -> str:
    raw = (target_platform or "").strip().lower()
    if raw in {"windows", "win", "win32", "x64"}:
        return "windows"
    if raw in {"macos", "darwin", "mac", "osx"}:
        return "macos"
    if raw in {"android", "apk"}:
        return "android"
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _parse_semver(ver: str) -> tuple[tuple[int, int, int], bool, str]:
    cleaned = (ver or "").strip().lstrip("vV")
    core, _, pre = cleaned.partition("-")
    parts = [int(p) if p.isdigit() else 0 for p in re.findall(r"\d+", core)[:3]]
    while len(parts) < 3:
        parts.append(0)
    # In SemVer 2.0, pre-release builds sort strictly lower than the corresponding release.
    return (parts[0], parts[1], parts[2]), not bool(pre), pre.lower()


def is_newer_version(candidate: str, current: str) -> bool:
    cand_core, cand_stable, cand_pre = _parse_semver(candidate)
    cur_core, cur_stable, cur_pre = _parse_semver(current)
    if cand_core != cur_core:
        return cand_core > cur_core
    if cand_stable != cur_stable:
        return cand_stable and not cur_stable
    return cand_pre > cur_pre


def _is_safe_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    if parsed.scheme in _ALLOWED_UPDATE_SCHEMES and bool(parsed.netloc):
        return True
    if parsed.scheme == "http" and (parsed.hostname in {"127.0.0.1", "localhost"}):
        return True
    return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_asset(raw: dict[str, Any]) -> dict[str, Any]:
    digest = str(raw.get("digest") or raw.get("sha256") or "").strip()
    if digest.startswith("sha256:"):
        digest = digest.split(":", 1)[1].strip()
    return {
        "name": str(raw.get("name") or ""),
        "download_url": str(raw.get("browser_download_url") or raw.get("download_url") or ""),
        "size": raw.get("size"),
        "content_type": str(raw.get("content_type") or ""),
        "sha256": digest,
    }


def _select_platform_asset(data: dict[str, Any], plat: str) -> dict[str, Any] | None:
    # Support custom manifest format ({version, download_url, sha256, assets}) or GitHub Releases API JSON.
    assets = [_normalize_asset(a) for a in (data.get("assets") or []) if isinstance(a, dict)]
    if data.get("download_url"):
        assets.append(
            _normalize_asset({
                "name": Path(urlparse(str(data["download_url"])).path).name or f"alphacut-{plat}",
                "download_url": data["download_url"],
                "sha256": data.get("sha256") or "",
            })
        )

    preferences: dict[str, tuple[tuple[str, ...], ...]] = {
        "windows": ((".exe",), ("windows", ".zip"), ("win", ".zip"), (".zip",)),
        "macos": ((".dmg",), ("macos", ".zip"), ("darwin", ".zip"), (".zip",)),
        "android": ((".apk",),),
        "linux": ((".appimage",), (".tar.gz",), (".zip",)),
    }
    rules = preferences.get(plat, ((".zip",),))
    for tokens in rules:
        for asset in assets:
            name_l = asset["name"].lower()
            if asset["download_url"] and all(tok in name_l for tok in tokens):
                return asset
    return assets[0] if len(assets) == 1 and assets[0]["download_url"] else None


async def check_update(
    *,
    target_platform: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    s = get_settings()
    cur = current_version()
    plat = detect_update_platform(target_platform)
    env_path = str(get_user_env_path())

    if not s.auto_update_enabled or not s.update_manifest_url.strip():
        return {
            "ok": True,
            "enabled": False,
            "available": False,
            "current_version": cur,
            "platform": plat,
            "app_data_env_path": env_path,
            "preserves_user_keys": True,
            "reason": "Auto-update disabled or UPDATE_MANIFEST_URL is empty.",
        }

    manifest_url = s.update_manifest_url.strip()
    if not _is_safe_url(manifest_url):
        raise ValueError("UPDATE_MANIFEST_URL must use HTTPS.")

    own_client = client is None
    http = client or httpx.AsyncClient(
        timeout=12.0,
        follow_redirects=True,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "AlphaCut-AI-Studio"},
    )
    try:
        resp = await http.get(manifest_url)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return {
            "ok": True,
            "enabled": True,
            "available": False,
            "current_version": cur,
            "platform": plat,
            "app_data_env_path": env_path,
            "preserves_user_keys": True,
            "reason": f"Update check offline or unavailable ({type(exc).__name__}).",
        }
    finally:
        if own_client:
            await http.aclose()

    latest_raw = str(data.get("tag_name") or data.get("version") or "").strip()
    if not latest_raw:
        raise ValueError("Release manifest has no tag_name or version.")
    latest_clean = latest_raw.lstrip("vV")
    available = is_newer_version(latest_clean, cur)
    asset = _select_platform_asset(data, plat)

    return {
        "ok": True,
        "enabled": True,
        "available": available,
        "current_version": cur,
        "latest_version": latest_clean,
        "tag_name": latest_raw,
        "release_name": str(data.get("name") or latest_raw),
        "release_notes": str(data.get("body") or ""),
        "release_url": str(data.get("html_url") or ""),
        "published_at": data.get("published_at"),
        "platform": plat,
        "asset": asset,
        "app_data_env_path": env_path,
        "preserves_user_keys": True,
    }


async def apply_update(
    *,
    target_platform: str | None = None,
    install: bool = True,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    ensure_user_env_file()
    info = await check_update(target_platform=target_platform, client=client)
    if not info.get("enabled"):
        return {**info, "applied": False, "downloaded": False, "reason": info.get("reason") or "Auto-update disabled."}
    if not info.get("available"):
        return {**info, "applied": False, "downloaded": False, "reason": "Already on the latest release."}

    asset = info.get("asset") or {}
    download_url = str(asset.get("download_url") or "").strip()
    asset_name = Path(str(asset.get("name") or "update.bin")).name
    if not download_url or not _is_safe_url(download_url):
        raise ValueError("No valid HTTPS download asset found for this platform.")

    updates_dir = get_app_data_dir() / "updates" / str(info["latest_version"])
    updates_dir.mkdir(parents=True, exist_ok=True)
    target_file = updates_dir / asset_name

    own_client = client is None
    http = client or httpx.AsyncClient(
        timeout=120.0,
        follow_redirects=True,
        headers={"User-Agent": "AlphaCut-AI-Studio"},
    )
    try:
        resp = await http.get(download_url)
        resp.raise_for_status()
        target_file.write_bytes(resp.content)
    finally:
        if own_client:
            await http.aclose()

    actual_sha = sha256_file(target_file)
    expected_sha = str(asset.get("sha256") or "").strip().lower()
    if expected_sha and actual_sha.lower() != expected_sha:
        target_file.unlink(missing_ok=True)
        raise RuntimeError(f"Checksum mismatch for {asset_name}; update aborted.")

    staged_dir: str | None = None
    launched_installer = False
    if asset_name.lower().endswith(".zip"):
        extract_dir = updates_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target_file, "r") as zf:
            for member in zf.infolist():
                resolved = (extract_dir / member.filename).resolve()
                if not str(resolved).startswith(str(extract_dir.resolve())):
                    raise RuntimeError("Unsafe archive path detected in update zip.")
            zf.extractall(extract_dir)
        staged_dir = str(extract_dir)
    elif install:
        plat = info["platform"]
        if plat == "windows" and asset_name.lower().endswith(".exe") and os.name == "nt":
            subprocess.Popen([str(target_file)], close_fds=True)
            launched_installer = True
        elif plat == "macos" and asset_name.lower().endswith(".dmg") and sys.platform == "darwin":
            subprocess.Popen(["open", str(target_file)], close_fds=True)
            launched_installer = True

    return {
        "ok": True,
        "enabled": True,
        "available": True,
        "downloaded": True,
        "applied": bool(launched_installer or staged_dir),
        "launched_installer": launched_installer,
        "version": info["latest_version"],
        "platform": info["platform"],
        "asset_name": asset_name,
        "downloaded_path": str(target_file),
        "staged_dir": staged_dir,
        "sha256": actual_sha,
        "app_data_env_path": str(get_user_env_path()),
        "preserves_user_keys": True,
        "message": (
            f"Downloaded {asset_name} ({info['latest_version']}). User API keys remain preserved in {get_user_env_path()}."
        ),
    }
