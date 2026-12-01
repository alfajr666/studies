"""Shared library for Delomite Research snapshot studies.

Rules:
- Only a study's `pull.py` may touch the network (via `qlib.io_sources`).
- `build.py` turns raw files into frozen data with `qlib.freeze` and must run offline.
- All charts go through `qlib.charts.apply_theme`.
"""

__version__ = "0.1.0"
