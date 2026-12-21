"""Persistent user configuration stored outside the repository.

Environment variables always take precedence over saved config values.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir

APP_NAME = "git-hygiene"
CONFIG_ENV_KEYS = (
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OLLAMA_HOST",
    "HYGIENE_DECISION_MODEL",
    "HYGIENE_AI_PROVIDER",
    "HYGIENE_AI_MODEL",
    "HYGIENE_LOCAL_BASE_URL",
    "HYGIENE_LOCAL_MODEL",
    "HYGIENE_LOCAL_API_KEY",
    "HYGIENE_MAX_DIFF_CHARS",
    "HYGIENE_MAX_README_CHARS",
    "HYGIENE_LOCAL_TIMEOUT",
)
_LLM_INDICATOR_KEYS = (
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "HYGIENE_AI_PROVIDER",
)


def config_path() -> Path:
    return Path(user_config_dir(APP_NAME, appauthor=False)) / "config.json"


def load_config() -> dict[str, Any]:
    p = config_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(data: dict[str, Any]) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def load_into_env() -> dict[str, Any]:
    """Populate missing environment variables from saved config.json (never overwrites)."""
    cfg = load_config()
    for key in CONFIG_ENV_KEYS:
        val = cfg.get(key)
        if isinstance(val, str) and val.strip() and not os.environ.get(key):
            os.environ[key] = val.strip()
    return cfg


def has_llm_env() -> bool:
    return any(bool(os.environ.get(k, "").strip()) for k in _LLM_INDICATOR_KEYS)


def needs_first_run_setup(cfg: dict[str, Any] | None = None) -> bool:
    data = cfg if cfg is not None else load_config()
    return not has_llm_env() and not bool(data.get("setup_completed"))


def get_default_root(cfg: dict[str, Any] | None = None) -> Path | None:
    data = cfg if cfg is not None else load_config()
    raw = data.get("default_root")
    if isinstance(raw, str) and raw.strip():
        p = Path(raw).expanduser()
        if p.exists() and p.is_dir():
            return p.resolve()
    return None


VALID_DELETE_MODES = ("ask", "recycle", "permanent")


def get_delete_mode(cfg: dict[str, Any] | None = None) -> str:
    data = cfg if cfg is not None else load_config()
    val = str(data.get("cleanup_delete_mode") or "ask").strip().lower()
    return val if val in VALID_DELETE_MODES else "ask"


def get_page_size(cfg: dict[str, Any] | None = None, default: int = 10) -> int:
    data = cfg if cfg is not None else load_config()
    try:
        n = int(data.get("page_size", default))
        return max(5, min(50, n))
    except (TypeError, ValueError):
        return default


def mask_secret(value: str | None) -> str:
    if not value:
        return "(not set)"
    v = value.strip()
    if len(v) <= 8:
        return "***"
    return f"{v[:5]}...{v[-4:]}"
