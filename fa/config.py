"""Small JSON application config: asset-hub keys/folders and LM Studio."""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

from fa.contracts import LLMConfig


def _default_dir() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME")
    base = Path(root) if root else Path.home() / ".config"
    return base / "frame-atelier"


class AppConfig:
    def __init__(self, path=None, data: dict | None = None):
        self.path = Path(path) if path is not None else _default_dir() / "config.json"
        self.data = dict(data or {})
        if data is None:
            self.load()

    def load(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            value = {}
        self.data = value if isinstance(value, dict) else {}
        return self.data

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.data, ensure_ascii=False, indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json",
                                   dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.data[key] = value

    # -- asset hub ------------------------------------------------------
    def repo_settings(self) -> dict:
        repos = self.data.get("repos")
        if not isinstance(repos, dict):
            repos = {}
        folders = repos.get("local_folders")
        return {
            "local_folders": ([str(item) for item in folders
                               if str(item).strip()]
                              if isinstance(folders, (list, tuple)) else []),
            "unsplash_key": str(repos.get("unsplash_key") or ""),
            "pexels_key": str(repos.get("pexels_key") or ""),
            "pixabay_key": str(repos.get("pixabay_key") or ""),
            "smithsonian_key": str(repos.get("smithsonian_key") or ""),
            "github_token": str(repos.get("github_token") or ""),
            "thumb_cache_dir": str(repos.get("thumb_cache_dir") or ""),
        }

    def set_repo_settings(self, settings: dict) -> None:
        repos = self.data.get("repos")
        if not isinstance(repos, dict):
            repos = {}
        for key in ("local_folders", "unsplash_key", "pexels_key",
                    "pixabay_key", "smithsonian_key", "github_token",
                    "thumb_cache_dir"):
            if key not in settings:
                continue
            value = settings[key]
            if key == "local_folders":
                folders = value if isinstance(value, (list, tuple)) else []
                repos[key] = [str(item) for item in folders if str(item).strip()]
            else:
                repos[key] = str(value or "")
        self.data["repos"] = repos

    # -- recent imports -------------------------------------------------
    def recent_assets(self) -> list[dict]:
        """Return the saved Asset Hub shelf, dropping malformed entries."""
        from fa.repos.recent import normalize_records

        return normalize_records(self.data.get("recent_assets"))

    def set_recent_assets(self, records) -> None:
        from fa.repos.recent import normalize_records

        self.data["recent_assets"] = normalize_records(records)

    # -- export range presets -------------------------------------------
    def export_ranges(self) -> list[dict]:
        """Return saved in/out presets, dropping malformed entries."""
        raw = self.data.get("export_ranges")
        out = []
        if not isinstance(raw, list):
            return out
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()[:40]
            try:
                start = float(item.get("start"))
                end = float(item.get("end"))
            except (TypeError, ValueError, OverflowError):
                continue
            if not name or not math.isfinite(start) or not math.isfinite(end):
                continue
            if not 0 <= start < end <= 600:
                continue
            fmt = str(item.get("format") or "mp4").lower()
            if fmt not in ("mp4", "webm", "gif"):
                fmt = "mp4"
            out.append({"name": name, "start": start, "end": end, "format": fmt})
        return out[:50]

    def set_export_ranges(self, ranges) -> None:
        cleaned = []
        for item in ranges if isinstance(ranges, (list, tuple)) else ():
            if not isinstance(item, dict):
                continue
            try:
                start = float(item.get("start"))
                end = float(item.get("end"))
            except (TypeError, ValueError, OverflowError):
                continue
            name = str(item.get("name") or "").strip()[:40]
            fmt = str(item.get("format") or "mp4").lower()
            if fmt not in ("mp4", "webm", "gif"):
                fmt = "mp4"
            if not name:
                continue
            if not (math.isfinite(start) and math.isfinite(end)) or not 0 <= start < end <= 600:
                continue
            cleaned.append({"name": name, "start": start, "end": end, "format": fmt})
        self.data["export_ranges"] = cleaned[:50]

    # -- LM Studio ------------------------------------------------------
    def llm_config(self) -> LLMConfig:
        value = self.data.get("llm")
        return LLMConfig.from_dict(value if isinstance(value, dict) else {})

    def set_llm_config(self, config: LLMConfig | dict) -> None:
        if isinstance(config, LLMConfig):
            self.data["llm"] = config.to_dict()
        elif isinstance(config, dict):
            self.data["llm"] = dict(config)
        else:
            raise TypeError("LLM config must be LLMConfig or dict")

    @property
    def unload_before_generation(self) -> bool:
        return bool(self.llm_config().unload_before_generation)

    @unload_before_generation.setter
    def unload_before_generation(self, value: bool) -> None:
        config = self.llm_config()
        config.unload_before_generation = bool(value)
        self.set_llm_config(config)
