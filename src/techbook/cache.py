"""Content-addressed stage cache (review v0.2 R-14).

A cache entry is keyed by everything that can change the stage output: input
hash, page(s), stage name, stage version (the hash of the code that produces
it) and configuration. A changed key simply misses; nothing is invalidated in
place. Writes are atomic so an interrupted run never leaves a half entry.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def code_version(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(Path(p).read_bytes())
    return h.hexdigest()[:16]


class StageCache:
    def __init__(self, root: Path | None):
        self.root = Path(root) if root else None
        self.hits = 0
        self.misses = 0
        self.unreadable = 0

    @staticmethod
    def key(**parts) -> str:
        return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _path(self, stage: str, key: str) -> Path:
        return self.root / stage / key[:2] / f"{key}.json"

    def get(self, stage: str, key: str):
        if not self.root:
            self.misses += 1
            return None
        p = self._path(stage, key)
        if p.exists():
            try:
                value = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                # a damaged entry (a disk fault, a file cut by another program) is a miss:
                # the stage runs again and its put() replaces the entry
                self.misses += 1
                self.unreadable += 1
                return None
            self.hits += 1
            return value
        self.misses += 1
        return None

    def put(self, stage: str, key: str, value) -> None:
        if not self.root:
            return
        p = self._path(stage, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
