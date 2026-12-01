"""Layered configuration loader for silent-video-capture.

Precedence (highest -> lowest):
  1. Explicit CLI overrides (non-None values)
  2. Environment variables (CAPTURE_*)
  3. JSON config file (--config / CAPTURE_CONFIG / default config.local.json if present)
  4. Safe generic defaults
"""
from __future__ import annotations

import copy
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = SKILL_ROOT / "config.local.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 18765,
    "primary_root": "./output",
    "overflow_root": None,
    "staging_dir": "./_staging",
    "progress_path": "./video_progress.json",
    "slots_map_path": "./slot_pages.json",
    "video_subdir": "",
    "allowed_roots": [],
    "forbidden_path_segments": [],
    "cors_origins": [],
    "sink_pattern": "virtual|cable|vb-audio|blackhole|uu",
    "origin_sink_ids": {},
    "min_free_gb": 5.0,
    "primary_reserve_gb": 3.0,
    "max_retries": 2,
    "chrome_exe": None,
    "ffmpeg_path": None,
}

_ENV_SPECS: dict[str, tuple[str, str]] = {
    "CAPTURE_HOST": ("host", "str"),
    "CAPTURE_PORT": ("port", "int"),
    "CAPTURE_PRIMARY_ROOT": ("primary_root", "str"),
    "CAPTURE_OVERFLOW_ROOT": ("overflow_root", "str_or_none"),
    "CAPTURE_STAGING_DIR": ("staging_dir", "str"),
    "CAPTURE_PROGRESS": ("progress_path", "str"),
    "CAPTURE_SLOTS_MAP": ("slots_map_path", "str"),
    "CAPTURE_VIDEO_SUBDIR": ("video_subdir", "str"),
    "CAPTURE_ALLOWED_ROOTS": ("allowed_roots", "list"),
    "CAPTURE_FORBIDDEN_SEGMENTS": ("forbidden_path_segments", "list"),
    "CAPTURE_CORS_ORIGINS": ("cors_origins", "list"),
    "CAPTURE_SINK_PATTERN": ("sink_pattern", "str"),
    "CAPTURE_MIN_FREE_GB": ("min_free_gb", "float"),
    "CAPTURE_PRIMARY_RESERVE_GB": ("primary_reserve_gb", "float"),
    "CAPTURE_MAX_RETRIES": ("max_retries", "int"),
    "CAPTURE_CHROME_EXE": ("chrome_exe", "str_or_none"),
    "CAPTURE_FFMPEG_PATH": ("ffmpeg_path", "str_or_none"),
}


def _parse_env_value(raw: str, kind: str) -> Any:
    if kind == "str":
        return raw
    if kind == "str_or_none":
        s = raw.strip()
        return s if s else None
    if kind == "int":
        return int(raw.strip())
    if kind == "float":
        return float(raw.strip())
    if kind == "list":
        return [item.strip() for item in raw.split(",") if item.strip()]
    raise ValueError(f"Unsupported env parse kind: {kind}")


def load_config(
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    cli_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load layered configuration with strict error reporting on malformed or explicit-missing files."""
    env_map = os.environ if env is None else env
    cfg: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)

    explicit_path = config_path if config_path is not None else env_map.get("CAPTURE_CONFIG")
    file_to_load: Path | None = None
    if explicit_path:
        file_to_load = Path(explicit_path)
        if not file_to_load.exists():
            raise FileNotFoundError(f"Explicit config file not found: {file_to_load}")
    elif DEFAULT_CONFIG_PATH.exists():
        file_to_load = DEFAULT_CONFIG_PATH

    if file_to_load is not None:
        try:
            loaded = json.loads(file_to_load.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSON in config file {file_to_load}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError(f"Config file {file_to_load} must contain a JSON object at top level")
        cfg.update(loaded)

    for env_key, (cfg_key, kind) in _ENV_SPECS.items():
        if env_key in env_map and env_map[env_key] != "":
            cfg[cfg_key] = _parse_env_value(env_map[env_key], kind)

    if cli_overrides:
        for k, v in cli_overrides.items():
            if v is not None:
                cfg[k] = v

    return cfg
