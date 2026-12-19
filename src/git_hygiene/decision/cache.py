from __future__ import annotations

import hashlib
import json
from pathlib import Path

from platformdirs import user_cache_dir


def key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


class DiskCache:
    def __init__(self, name: str = "decision", root: Path | None = None):
        self.dir = (root or Path(user_cache_dir("git-hygiene"))) / name
        self.dir.mkdir(parents=True, exist_ok=True)

    def get(self, k: str) -> dict | None:
        f = self.dir / f"{k}.json"
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        return None

    def put(self, k: str, value: dict) -> None:
        try:
            (self.dir / f"{k}.json").write_text(json.dumps(value), encoding="utf-8")
        except OSError:
            pass


class NullCache:
    def get(self, k: str):  # noqa: D401
        return None

    def put(self, k: str, value: dict) -> None:
        return None
