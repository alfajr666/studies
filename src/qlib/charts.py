"""Delomite chart theme and helpers for Plotly (Python pieces).

Aligned with delomite.com's design tokens (dark slate-navy defaults with
transparent paper/plot backgrounds and JS theme-sync for light mode). The
simulators use Observable Plot with matching CSS custom properties.
"""

from __future__ import annotations

import plotly.graph_objects as go
import plotly.io as pio

GOLD = "#f5a623"        # delomite.com --accent (dark)
TEAL = "#68a89e"        # muted teal harmonizing with --chart-positive (#8cab8c)
GREEN = "#8cab8c"       # delomite.com --chart-positive (dark)
GREY = "#a0adb1"        # delomite.com --muted (dark)
GREY_DARK = "#334047"   # delomite.com --line (dark)
RED = "#e06c60"         # readable coral-red harmonizing with --error
BG = "#10171c"          # delomite.com --bg (dark)
PANEL = "#182128"       # delomite.com --surface (dark)
PAPER = "rgba(0,0,0,0)" # transparent canvas so charts blend into light or dark
GRID = "#334047"        # delomite.com --line (dark)
TEXT = "#e6eceb"        # delomite.com --ink (dark)
FG = TEXT               # backward-compatible alias
FONT = "Satoshi, Arial, sans-serif"
MONO_FONT = "Consolas, 'IBM Plex Mono', monospace"

SERIES = [GOLD, TEAL, GREY, "#b07cc6", GREEN, "#c49354", GREY_DARK]

_template = go.layout.Template(
    layout=go.Layout(
        paper_bgcolor=PAPER,
        plot_bgcolor=PAPER,
        font=dict(family=FONT, color=TEXT, size=13),
        colorway=SERIES,
        xaxis=dict(
            gridcolor=GRID,
            zerolinecolor=GRID,
            linecolor=GRID,
            tickfont=dict(color=GREY),
            title_font=dict(color=GREY),
        ),
        yaxis=dict(
            gridcolor=GRID,
            zerolinecolor=GRID,
            linecolor=GRID,
            tickfont=dict(color=GREY),
            title_font=dict(color=GREY),
        ),
        legend=dict(bgcolor="rgba(0,0,0,0)", orientation="h", y=-0.18, font=dict(color=TEXT)),
        margin=dict(l=60, r=20, t=60, b=75),
        hoverlabel=dict(bgcolor=PANEL, bordercolor=GREY_DARK, font=dict(family=FONT, color=TEXT)),
        title=dict(font=dict(size=16, color=TEXT)),
    )
)
pio.templates["delomite"] = _template
pio.templates.default = "delomite"


def apply_theme(fig: go.Figure, *, title: str | None = None, source: str | None = None, cutoff: str | None = None) -> go.Figure:
    """Apply the theme and an optional source/cutoff footnote."""
    fig.update_layout(template="delomite", paper_bgcolor=PAPER, plot_bgcolor=PAPER)
    if title:
        fig.update_layout(title=dict(text=title))
    note = " · ".join(x for x in [f"Source: {source}" if source else None, f"Data as of {cutoff}" if cutoff else None] if x)
    if note:
        fig.add_annotation(
            text=note, xref="paper", yref="paper", x=0, y=-0.28, showarrow=False,
            xanchor="left", font=dict(size=11, color=GREY, family=MONO_FONT),
        )
    return fig


def pct_axis(fig: go.Figure, axis: str = "y", decimals: int = 1) -> go.Figure:
    fig.update_layout({f"{axis}axis": dict(tickformat=f".{decimals}%")})
    return fig


def annotate_event(fig: go.Figure, x, label: str, color: str = GREY) -> go.Figure:
    """Vertical dashed line with a label, e.g. a BI Rate decision."""
    fig.add_vline(x=x, line=dict(color=color, dash="dot", width=1))
    fig.add_annotation(x=x, yref="paper", y=1.02, text=label, showarrow=False, font=dict(size=10, color=color, family=MONO_FONT))
    return fig


def shade_period(fig: go.Figure, x0, x1, label: str | None = None) -> go.Figure:
    fig.add_vrect(x0=x0, x1=x1, fillcolor=GOLD, opacity=0.08, line_width=0)
    if label:
        fig.add_annotation(x=x0, yref="paper", y=0.98, text=label, showarrow=False, xanchor="left",
                           font=dict(size=10, color=GOLD, family=MONO_FONT))
    return fig
