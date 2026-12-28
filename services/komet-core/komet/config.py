"""Configuration loading. All config lives in the repo's config/ folder (mounted read-only)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


def config_dir() -> Path:
    return Path(os.environ.get("KOMET_CONFIG_DIR", REPO_ROOT / "config"))


def data_dir() -> Path:
    path = Path(os.environ.get("KOMET_DATA_DIR", REPO_ROOT / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


@lru_cache(maxsize=32)
def _load(path: str, mtime: float) -> Any:
    with open(path, encoding="utf-8-sig") as handle:
        return yaml.safe_load(handle)


def load_yaml(name: str) -> Any:
    path = config_dir() / name
    return _load(str(path), path.stat().st_mtime)


def features() -> dict[str, dict[str, Any]]:
    return load_yaml("features.yaml")["features"]


def feature_on(name: str) -> bool:
    return bool(features().get(name, {}).get("enabled", False))
