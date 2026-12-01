"""Delomite chart theme and helpers for Plotly (Python pieces).

The simulator uses Observable Plot; the colors below are mirrored in
_templates/study/simulator.qmd so both look the same.
"""

from __future__ import annotations

import plotly.graph_objects as go
import plotly.io as pio

GOLD = "#d4a843"
TEAL = "#4fb3bf"
GREY = "#8a8a93"
GREY_DARK = "#4a4a52"
RED = "#d9534f"
BG = "#0e0e10"
PANEL = "#141418"
GRID = "#24242a"
TEXT = "#e6e6e6"
FONT = "IBM Plex Mono, monospace"

SERIES = [GOLD, TEAL, GREY, "#b07cc6", "#7fb069", GREY_DARK]

_template = go.layout.Template(
    layout=go.Layout(
        paper_bgcolor=BG,
        plot_bgcolor=BG,
        font=dict(family=FONT, color=TEXT, size=13),
        colorway=SERIES,
        xaxis=dict(gridcolor=GRID, zerolinecolor=GRID, linecolor=GRID),
        yaxis=dict(gridcolor=GRID, zerolinecolor=GRID, linecolor=GRID),
        legend=dict(bgcolor="rgba(0,0,0,0)", orientation="h", y=-0.18),
        margin=dict(l=60, r=20, t=60, b=70),
        hoverlabel=dict(font=dict(family=FONT)),
        title=dict(font=dict(size=16)),
    )
)
pio.templates["delomite"] = _template
pio.templates.default = "delomite"


def apply_theme(fig: go.Figure, *, title: str | None = None, source: str | None = None, cutoff: str | None = None) -> go.Figure:
    """Apply the theme and an optional source/cutoff footnote."""
    fig.update_layout(template="delomite")
    if title:
        fig.update_layout(title=dict(text=title))
    note = " · ".join(x for x in [f"Source: {source}" if source else None, f"Data as of {cutoff}" if cutoff else None] if x)
    if note:
        fig.add_annotation(
            text=note, xref="paper", yref="paper", x=0, y=-0.28, showarrow=False,
            xanchor="left", font=dict(size=11, color=GREY),
        )
    return fig


def pct_axis(fig: go.Figure, axis: str = "y", decimals: int = 1) -> go.Figure:
    fig.update_layout({f"{axis}axis": dict(tickformat=f".{decimals}%")})
    return fig


def annotate_event(fig: go.Figure, x, label: str, color: str = GREY) -> go.Figure:
    """Vertical dashed line with a label, e.g. a BI Rate decision."""
    fig.add_vline(x=x, line=dict(color=color, dash="dot", width=1))
    fig.add_annotation(x=x, yref="paper", y=1.02, text=label, showarrow=False, font=dict(size=10, color=color))
    return fig


def shade_period(fig: go.Figure, x0, x1, label: str | None = None) -> go.Figure:
    fig.add_vrect(x0=x0, x1=x1, fillcolor=GOLD, opacity=0.08, line_width=0)
    if label:
        fig.add_annotation(x=x0, yref="paper", y=0.98, text=label, showarrow=False, xanchor="left",
                           font=dict(size=10, color=GOLD))
    return fig
