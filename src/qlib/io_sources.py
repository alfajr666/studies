"""Polite, cached HTTP fetching for pull.py scripts only."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

UA = "DelomiteResearch/0.1 (+https://research.delomite.com; research use)"
CACHE_DIR = Path(".cache/http")


def _cache_path(url: str, params: dict | None) -> Path:
    key = hashlib.sha256((url + repr(sorted((params or {}).items()))).encode()).hexdigest()[:24]
    return CACHE_DIR / key


@retry(stop=stop_after_attempt(4), wait=wait_exponential(multiplier=1, min=2, max=30))
def _fetch(url: str, params: dict | None, timeout: float) -> bytes:
    with httpx.Client(headers={"User-Agent": UA}, timeout=timeout, follow_redirects=True) as c:
        r = c.get(url, params=params)
        r.raise_for_status()
        return r.content


def get(url: str, params: dict | None = None, *, cache: bool = True, timeout: float = 30.0, pause: float = 0.5) -> bytes:
    """GET with on-disk cache, retries and a small pause between live requests."""
    cp = _cache_path(url, params)
    if cache and cp.exists():
        return cp.read_bytes()
    data = _fetch(url, params, timeout)
    if cache:
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_bytes(data)
    time.sleep(pause)
    return data


def download(url: str, dest: str | Path, params: dict | None = None, **kw) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(get(url, params, **kw))
    return dest
