from html.parser import HTMLParser
import pathlib
import re
import sys

_ROOT = pathlib.Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
_VENV_SITE = _ROOT / ".venv" / "Lib" / "site-packages"
if _VENV_SITE.is_dir() and str(_VENV_SITE) not in sys.path:
    sys.path.insert(0, str(_VENV_SITE))

from backend.config import Settings, get_settings

html_path = pathlib.Path("frontend/index.html")
css_path = pathlib.Path("frontend/styles.css")
js_path = pathlib.Path("frontend/app.js")
dart_path = pathlib.Path("flutter_app/lib/main.dart")

html = html_path.read_text(encoding="utf-8")
css = css_path.read_text(encoding="utf-8")
js = js_path.read_text(encoding="utf-8")
dart = dart_path.read_text(encoding="utf-8")

# 1. HTML structure & unique IDs
HTMLParser().feed(html)
ids = re.findall(r'id="([^"]+)"', html)
assert len(ids) == len(set(ids)), f"Duplicate HTML IDs detected: {ids}"

# 2. Spellcheck, popover containment & chip rules
assert '<body spellcheck="false">' in html
assert "spellcheck', 'false'" in js
assert "0.3.0 beta" in html and "0.3.0 beta" in dart
assert "Inline (Kaggle)" not in html and "Inline (Kaggle)" not in js and "Inline (Kaggle)" not in dart
assert 'id="imageModelTrigger"' in html and 'id="videoModelTrigger"' in html and 'id="aiModelTrigger"' in html
assert 'id="imageModelPopover"' in html and 'id="videoModelPopover"' in html and 'id="aiModelPopover"' in html
assert 'id="imageModelChips"' not in html and 'id="videoModelChips"' not in html and 'id="aiModelChips"' not in html
assert "imageModelsBar" not in html and "videoModelsBar" not in html
assert "ACTIVE MODELS" not in html and "ACTIVE MODELS" not in dart
assert "Install DaVinci Resolve | Premiere Pro | After Effects | CapCut - plugin" in html
assert "Install DaVinci Resolve | Premiere Pro | After Effects | CapCut - plugin" in dart

for old_typo in ("Davinci", "Premier pro", "Efects", "gen-capable"):
    assert old_typo not in html, f"Stale typo in HTML: {old_typo}"
    assert old_typo not in js, f"Stale typo in JS: {old_typo}"
    assert old_typo not in dart, f"Stale typo in Dart: {old_typo}"

# 3. CSS brace balance & layout guards
assert css.count("{") == css.count("}"), f"Unbalanced CSS braces: {css.count('{')} vs {css.count('}')}"
assert ".toolbar-row .control-group-model-picker .model-popover" in css
assert "flex-wrap: wrap;" in css
assert ".pill-tag" in css

# 4. Settings / .env.example & .gitignore hygiene check (no hardcoded secrets)
get_settings.cache_clear()
s = Settings(_env_file=".env.example")
assert s.host == "127.0.0.1"
assert s.port == 49152
assert s.max_video_bytes == 52428800
assert s.supabase_bucket == "alphacut-outputs"
assert s.fast_mode_default_provider == "groq"
assert s.ai_mode_default_provider == "bria"
assert s.auto_update_enabled is True
assert s.nvidia_nim_base_url == "https://integrate.api.nvidia.com/v1"
for secret_val in (
    s.groq_api_key,
    s.nvidia_api_key,
    s.bria_api_key,
    s.leonardo_api_key,
    s.openai_api_key,
    s.gemini_api_key,
    s.aiml_api_key,
    s.kaggle_api_key,
    s.supabase_anon_key,
    s.supabase_service_role_key,
):
    assert secret_val == "", "Unexpected hardcoded API secret in .env.example/config"
gitignore_text = pathlib.Path(".gitignore").read_text(encoding="utf-8")
assert ".env" in gitignore_text and "models/" in gitignore_text

print(f"STATIC_CHECKS_OK unique_html_ids={len(ids)} css_rules_balanced=True env_keys_clean=True")
