"""Compiled-rule cache: exact rule text -> {"when","then","stop"}; in-memory dict + write-through JSON file."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import threading
from pathlib import Path

import orjson

from .validate import InvalidRule, validate_when

log = logging.getLogger("byte_city.compiler")


class CompileCache:
    def __init__(self, path: str | None = None):
        self.path = path
        self.mem: dict[str, dict] = {}
        self.persisted: set[str] = set()
        self._lock = threading.Lock()
        self._dirty = False
        self._save_loop: asyncio.AbstractEventLoop | None = None
        self._save_alock: asyncio.Lock | None = None
        if path:
            self._load()

    def _load(self) -> None:
        try:
            p = Path(self.path)
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                for text, rule in (data.get("rules") or {}).items():
                    if isinstance(rule, dict) and "when" in rule and "then" in rule and "stop" in rule:
                        try:
                            when = validate_when(rule["when"])
                        except InvalidRule:
                            continue
                        self.mem[text] = {**rule, "when": when}
                        self.persisted.add(text)
        except Exception as e:  # corrupt cache must never break startup
            log.warning("compile cache unreadable (%s): %s", self.path, e)

    def get(self, text: str):
        return self.mem.get(text)

    def put(self, text: str, rule: dict, persist: bool = True) -> None:
        with self._lock:
            self.mem[text] = rule
            if persist:
                self.persisted.add(text)
                self._dirty = True

    def save(self) -> None:
        if not self.path:
            return
        tmp: str | None = None
        with self._lock:
            if not self._dirty:
                return
            try:
                p = Path(self.path)
                p.parent.mkdir(parents=True, exist_ok=True)
                payload = {"v": 1, "rules": {t: self.mem[t] for t in self.persisted if t in self.mem}}
                try:
                    raw = orjson.dumps(payload)
                except TypeError:
                    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".cc_", suffix=".tmp")
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                os.replace(tmp, p)
                tmp = None
                self._dirty = False
            except Exception as e:
                log.warning("compile cache write failed: %s", e)
                if tmp is not None:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    async def save_async(self) -> None:
        if not self.path or not self._dirty:
            return
        loop = asyncio.get_running_loop()
        if self._save_loop is not loop or self._save_alock is None:
            self._save_loop = loop
            self._save_alock = asyncio.Lock()
        async with self._save_alock:
            if self._dirty:
                await asyncio.to_thread(self.save)
