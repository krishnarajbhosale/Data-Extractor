"""Loads config/templates.yaml and config/settings.yaml.

Works both from source and from inside a PyInstaller one-file bundle, where the config
files are unpacked to sys._MEIPASS.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml


def _base_dir() -> Path:
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        return Path(bundled)
    return Path(__file__).resolve().parent.parent


def config_dir() -> Path:
    return _base_dir() / "config"


def _load_yaml(name: str) -> dict[str, Any]:
    path = config_dir() / name
    if not path.exists():
        raise FileNotFoundError(f"Required config file is missing: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} did not parse to a mapping.")
    return data


class Config:
    """Both config files, loaded once."""

    def __init__(self, templates: dict[str, Any], settings: dict[str, Any]) -> None:
        self.templates = templates
        self.settings = settings

    @classmethod
    def load(cls) -> "Config":
        return cls(_load_yaml("templates.yaml"), _load_yaml("settings.yaml"))

    # -- convenience accessors, so callers never index raw dicts --------------

    @property
    def column_roles(self) -> dict[str, Any]:
        return self.templates["column_roles"]

    @property
    def non_item_row_markers(self) -> list[str]:
        return self.templates.get("non_item_row_markers", [])

    @property
    def basic_price_labels(self) -> list[str]:
        return self.templates.get("basic_price_labels", [])

    @property
    def header_cfg(self) -> dict[str, Any]:
        return self.templates.get("header", {})

    @property
    def part_code_cfg(self) -> dict[str, Any]:
        return self.templates.get("part_code", {})

    @property
    def validation(self) -> dict[str, Any]:
        return self.settings.get("validation", {})

    @property
    def company_guard_cfg(self) -> dict[str, Any]:
        return self.settings.get("company_guard", {})
