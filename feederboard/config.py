"""Persistent configuration loading for feederboard."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CONFIG_KEYS = frozenset({
    "display", "latitude", "longitude", "host", "port", "closest_count", "dwell_seconds",
    "stale_seconds", "flightradar_api_key", "flightaware_api_key",
    "flightradar_enabled", "flightaware_enabled", "cache_database_file", "overview_interval_seconds",
    "overview_duration_seconds", "list_duration_seconds", "list_page_seconds",
    "list_api_lookups", "overview_radius_miles", "overview_zoom_levels",
})


def load_config(path: str) -> dict[str, Any]:
    """Read a JSON object, accepting only known application settings."""
    config_path = Path(path)
    if not config_path.exists():
        return {}
    try:
        contents = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"Unable to read configuration {config_path}: {error}") from error
    if not isinstance(contents, dict):
        raise SystemExit(f"Configuration {config_path} must contain a JSON object")
    return {key: value for key, value in contents.items() if key in CONFIG_KEYS}
