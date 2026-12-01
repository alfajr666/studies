from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest

from qlib import manifest, stats
from qlib.freeze import Freezer


def test_freeze_roundtrip(tmp_path):
    fz = Freezer(tmp_path, slug="t", data_cutoff=date(2026, 11, 30),
                 window_start=date(2026, 1, 1), window_end=date(2026, 11, 30), synthetic=True)
    fz.write(pl.DataFrame({"a": [1, 2, 3]}), "x")
    mp = fz.finalize()
    m = manifest.validate(mp)
    assert m.study_slug == "t" and len(m.files) == 2


def test_hash_mismatch_detected(tmp_path):
    fz = Freezer(tmp_path, slug="t", data_cutoff=date(2026, 11, 30),
                 window_start=date(2026, 1, 1), window_end=date(2026, 11, 30), synthetic=True)
    fz.write(pl.DataFrame({"a": [1]}), "x", csv=False)
    mp = fz.finalize()
    (mp.parent / "x.parquet").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        manifest.validate(mp)


def test_window_after_cutoff_rejected(tmp_path):
    fz = Freezer(tmp_path, slug="t", data_cutoff=date(2026, 11, 30),
                 window_start=date(2026, 1, 1), window_end=date(2026, 12, 5), synthetic=True)
    with pytest.raises(ValueError):
        fz.finalize()


def test_real_data_needs_source(tmp_path):
    fz = Freezer(tmp_path, slug="t", data_cutoff=date(2026, 11, 30),
                 window_start=date(2026, 1, 1), window_end=date(2026, 11, 30))
    with pytest.raises(ValueError):
        fz.finalize()


def test_nelson_siegel_recovers_params():
    tau = np.array([0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30])
    y = stats.nelson_siegel(tau, 7.0, -1.5, 1.0, 2.0)
    fit = stats.nelson_siegel_fit(tau, y)
    assert fit["rmse"] < 1e-6
    assert abs(fit["b0"] - 7.0) < 1e-3


def test_event_study_car():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(30)]
    ret = pl.DataFrame({
        "date": days * 2,
        "id": ["A"] * 30 + ["B"] * 30,
        "ret": [0.01] * 30 + [0.0] * 30,
        "bench_ret": [0.0] * 60,
    })
    ev = pl.DataFrame({"id": ["A", "B"], "event_date": [days[10], days[10]]})
    es = stats.event_study(ret, ev, window=(-2, 2))
    a = es.filter(pl.col("id") == "A").sort("t")
    assert a["t"].to_list() == [-2, -1, 0, 1, 2]
    assert abs(a["car"][-1] - 0.05) < 1e-12


def test_bootstrap_ci_contains_mean():
    x = np.random.default_rng(1).normal(0, 1, 500)
    pt, lo, hi = stats.bootstrap_ci(x, n=500)
    assert lo < pt < hi
