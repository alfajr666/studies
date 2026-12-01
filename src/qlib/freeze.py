"""Write frozen study data (Parquet + CSV) and its manifest.

Usage in a study's build.py:

    from qlib.freeze import Freezer
    fz = Freezer(study_dir, slug="...", data_cutoff=date(...),
                 window_start=date(...), window_end=date(...))
    fz.add_source("DJPPR SBN ownership", url, retrieved_at)
    fz.write(df, "ownership_weekly")
    fz.finalize()
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from .manifest import FileEntry, Manifest, SourceEntry, sha256_file


class Freezer:
    def __init__(
        self,
        study_dir: str | Path,
        *,
        slug: str,
        data_cutoff: date,
        window_start: date,
        window_end: date,
        tz: str = "Asia/Jakarta",
        synthetic: bool = False,
        notes: str = "",
    ) -> None:
        self.frozen_dir = Path(study_dir) / "data" / "frozen"
        self.frozen_dir.mkdir(parents=True, exist_ok=True)
        self._pending = dict(
            study_slug=slug,
            data_cutoff=data_cutoff,
            window_start=window_start,
            window_end=window_end,
            timezone=tz,
            synthetic=synthetic,
            notes=notes,
        )
        self._sources: list[SourceEntry] = []
        self._files: list[FileEntry] = []

    def add_source(self, name: str, url: str, retrieved_at: datetime | None = None, terms_note: str = "") -> None:
        self._sources.append(
            SourceEntry(
                name=name,
                url=url,
                retrieved_at=retrieved_at or datetime.now(UTC),
                terms_note=terms_note,
            )
        )

    def write(self, df: pl.DataFrame, name: str, csv: bool = True) -> Path:
        """Write df as {name}.parquet (and {name}.csv for the simulator/readers)."""
        pq = self.frozen_dir / f"{name}.parquet"
        df.write_parquet(pq)
        self._files.append(FileEntry(path=pq.name, sha256=sha256_file(pq), rows=df.height, columns=df.columns))
        if csv:
            cp = self.frozen_dir / f"{name}.csv"
            df.write_csv(cp)
            self._files.append(FileEntry(path=cp.name, sha256=sha256_file(cp), rows=df.height, columns=df.columns))
        return pq

    def finalize(self) -> Path:
        m = Manifest(**self._pending, sources=self._sources, files=self._files)
        out = self.frozen_dir / "manifest.json"
        out.write_text(m.model_dump_json(indent=2))
        return out
