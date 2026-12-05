"""Presentation only: the dashboard's two themes, their CSS, and CSV exports.

Nothing here queries the warehouse or defines a metric. Colours follow a three-colour
system per theme (canvas, ink, accent) plus derived borders and muted text.
"""

from __future__ import annotations

import pandas as pd

THEMES: dict[str, dict[str, str]] = {
    "Light": {
        "canvas": "#F8F7F4", "ink": "#141619", "accent": "#0057FF",
        "card": "#FFFFFF", "muted": "#5A5F66", "border": "rgba(20,22,25,0.10)",
        "grid": "rgba(20,22,25,0.07)", "soft": "rgba(0,87,255,0.08)",
        "partial": "rgba(0,87,255,0.30)", "on_accent": "#FFFFFF", "bar": "rgba(0,87,255,0.16)", "alert": "rgba(255,184,0,0.12)",
    },
    "Dark": {
        "canvas": "#1F2329", "ink": "#FFFFFF", "accent": "#B6FF2E",
        "card": "#272C33", "muted": "#B7BDC5", "border": "rgba(255,255,255,0.12)",
        "grid": "rgba(255,255,255,0.08)", "soft": "rgba(182,255,46,0.12)",
        "partial": "rgba(182,255,46,0.35)", "on_accent": "#141619", "bar": "rgba(182,255,46,0.26)", "alert": "rgba(255,196,0,0.14)",
    },
}

FONT = 'Inter, "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif'


def css(t: dict[str, str]) -> str:
    """Scoped CSS for the selected theme. Targets Streamlit test ids and keyed containers."""
    return f"""
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] {{
  background: {t['canvas']}; color: {t['ink']}; font-family: {FONT};
}}
.stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp p, .stApp li, .stApp label, .stApp span,
.stApp strong, [data-testid="stMarkdownContainer"] {{ color: {t['ink']}; }}
.stApp h1 {{ font-size: 1.9rem; font-weight: 650; letter-spacing: -0.02em; padding: 0; }}
.stApp h3 {{ font-size: 1.05rem; font-weight: 600; letter-spacing: -0.01em; }}
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p {{ color: {t['muted']}; }}
.stApp a {{ color: {t['accent']}; }}
[data-testid="stMainBlockContainer"] {{ padding-top: 3.6rem; max-width: 1480px; }}
[data-testid="stHeader"] {{ background: transparent; }}
.stApp code {{ background: {t['soft']}; color: {t['ink']}; }}
/* Cards: keyed containers (st-key-card-*) */
[class*="st-key-card"] {{
  background: {t['card']}; border: 1px solid {t['border']} !important; border-radius: 10px;
  box-shadow: 0 1px 2px rgba(0,0,0,0.04);
}}
[class*="st-key-card-toolbar"] {{ background: {t['card']}; }}
[data-testid="stMetricLabel"] p {{ color: {t['muted']}; font-size: 0.85rem; font-weight: 550; }}
[data-testid="stMetricValue"] {{ color: {t['ink']}; font-size: 1.85rem; font-weight: 650;
  font-variant-numeric: tabular-nums; letter-spacing: -0.02em; }}
.stApp table {{ font-variant-numeric: tabular-nums; }}
/* Pills for header metadata */
.orp-meta {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 2px 0 4px; }}
.orp-pill {{ font-size: 0.78rem; color: {t['muted']}; border: 1px solid {t['border']};
  border-radius: 999px; padding: 3px 10px; background: {t['card']}; }}
.orp-pill b {{ color: {t['ink']}; font-weight: 600; }}
.orp-scope {{ font-size: 0.85rem; color: {t['muted']}; }}
.orp-scope b {{ color: {t['ink']}; }}
.orp-scope .orp-tag {{ background: {t['soft']}; color: {t['ink']}; border-radius: 6px; padding: 2px 8px;
  font-weight: 600; }}
/* Controls */
[data-baseweb="select"] > div {{ background: {t['card']} !important; border-color: {t['border']} !important;
  color: {t['ink']} !important; }}
[data-baseweb="select"] div, [data-baseweb="select"] svg {{ color: {t['ink']} !important; fill: {t['ink']}; }}
[data-baseweb="popover"] ul, [data-baseweb="popover"] li {{ background: {t['card']}; color: {t['ink']}; }}
[data-testid="stSlider"] [role="slider"] {{ background: {t['accent']}; border-color: {t['accent']}; }}
[data-testid="stSliderThumbValue"], [data-testid="stSliderTickBarMin"], [data-testid="stSliderTickBarMax"] {{
  color: {t['ink']}; }}
.stButton button, [data-testid="stDownloadButton"] button {{
  background: {t['card']}; color: {t['ink']}; border: 1px solid {t['border']}; border-radius: 8px; }}
.stButton button:hover, [data-testid="stDownloadButton"] button:hover {{
  border-color: {t['accent']}; color: {t['ink']}; }}
[data-testid="stRadio"] label p {{ color: {t['ink']}; }}
/* Table */
[data-testid="stTable"] table {{ color: {t['ink']}; border-collapse: collapse; width: 100%; border: none !important; }}
[data-testid="stTable"] th, [data-testid="stTable"] td {{ border-left: none !important; border-right: none !important;
  border-top: none !important; }}
[data-testid="stTable"] th {{ color: {t['muted']}; font-weight: 600; font-size: 0.8rem;
  border-bottom: 1px solid {t['border']} !important; background: transparent !important; }}
[data-testid="stTable"] td {{ border-bottom: 1px solid {t['grid']} !important; padding: 6px 10px !important; }}
/* Alerts and expanders */
[data-testid="stAlertContainer"] {{ border: 1px solid {t['border']}; border-radius: 8px;
  background: {t['alert']} !important; }}
[data-testid="stAlertContainer"] p, [data-testid="stAlertContainer"] strong {{ color: {t['ink']} !important; }}
[data-testid="stExpander"] details {{ background: {t['card']}; border: 1px solid {t['border']}; border-radius: 10px; }}
[data-testid="stExpander"] summary p {{ color: {t['ink']}; font-weight: 600; }}
hr {{ border-color: {t['border']} !important; }}
</style>
"""


def revenue_csv(df: pd.DataFrame, scope_label: str) -> bytes:
    """Monthly revenue for the current selection, exact values, GBP."""
    out = pd.DataFrame({
        "month": [m.strftime("%Y-%m") for m in df.revenue_month],
        "scope": scope_label,
        "gross_merchandise_sales_gbp": df.gross_sales,
        "eligible_returns_gbp": df.returns,
        "net_merchandise_revenue_gbp": df.net_revenue,
        "is_partial_month": df.is_partial_month,
    })
    return out.to_csv(index=False).encode("utf-8")


def products_csv(top: pd.DataFrame, scope_label: str, period: str) -> bytes:
    """Top products for the current selection, ranked as shown, GBP."""
    out = pd.DataFrame({
        "rank": range(1, len(top) + 1),
        "stock_code": top.stock_code,
        "product_description": top.product_description,
        "net_revenue_gbp": top.net_revenue,
        "gross_sales_gbp": top.gross_sales,
        "returns_gbp": top.return_amount_abs,
        "units_sold": top.quantity_sold,
        "scope": scope_label,
        "period": period,
    })
    return out.to_csv(index=False).encode("utf-8")
