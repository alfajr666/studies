"""Manifest schema, hashing and validation for frozen study data.

CLI:
    python -m qlib.manifest validate studies/<slug>/data/frozen/manifest.json
"""

from __future__ import annotations

import hashlib
import sys
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class SourceEntry(BaseModel):
    name: str
    url: str
    retrieved_at: datetime
    terms_note: str = ""


class FileEntry(BaseModel):
    path: str
    sha256: str
    rows: int
    columns: list[str]


class Manifest(BaseModel):
    study_slug: str
    data_cutoff: date
    window_start: date
    window_end: date
    timezone: str = "Asia/Jakarta"
    synthetic: bool = False
    sources: list[SourceEntry] = Field(default_factory=list)
    files: list[FileEntry] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _check_dates(self) -> Manifest:
        if self.window_start > self.window_end:
            raise ValueError("window_start is after window_end")
        if self.window_end > self.data_cutoff:
            raise ValueError("window_end is after data_cutoff")
        if not self.synthetic and not self.sources:
            raise ValueError("non-synthetic data must list at least one source")
        return self


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(manifest_path: str | Path) -> Manifest:
    return Manifest.model_validate_json(Path(manifest_path).read_text())


def validate(manifest_path: str | Path) -> Manifest:
    mp = Path(manifest_path)
    m = load(mp)
    for fe in m.files:
        fp = mp.parent / fe.path
        if not fp.exists():
            raise FileNotFoundError(f"missing frozen file: {fe.path}")
        actual = sha256_file(fp)
        if actual != fe.sha256:
            raise ValueError(f"hash mismatch: {fe.path}")
    return m


def _main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "validate":
        print("usage: python -m qlib.manifest validate <manifest.json>")
        return 2
    try:
        m = validate(argv[2])
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc}")
        return 1
    print(f"OK: {m.study_slug} · cutoff {m.data_cutoff} · {len(m.files)} files")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
