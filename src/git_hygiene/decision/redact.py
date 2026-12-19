"""Path redaction applied to anything leaving the machine."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path


def tildify(p: str) -> str:
    home = str(Path.home())
    if p == home or p.startswith(home + os.sep) or p.startswith(home + "/"):
        return "~" + p[len(home):]
    return p


def hash_segments(p: str) -> str:
    parts = p.replace("\\", "/").split("/")
    out = []
    for seg in parts:
        if seg in ("", "~", "."):
            out.append(seg)
        else:
            out.append(hashlib.sha256(seg.encode()).hexdigest()[:8])
    return "/".join(out)


def redact_path(p: str, hash_paths: bool = False) -> str:
    p = tildify(p)
    return hash_segments(p) if hash_paths else p
