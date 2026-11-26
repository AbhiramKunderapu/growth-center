"""Shared Streamlit helpers."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from . import db, metrics


@st.cache_resource
def get_conn():
    """One shared database connection for the whole app. Access is serialised by a lock inside `Conn`,
    which is safe across Streamlit's session threads and avoids a slow new Postgres connection per request."""
    return db.ensure_db(db.connect())


def asof() -> str:
    return str(st.session_state.get("asof"))


def inr(v, dec=0) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    neg = v < 0
    v = abs(float(v))
    s = f"{v:.{dec}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + "₹" + whole + (("." + frac) if frac else "")


def pct(v, dec=0) -> str:
    return "—" if v is None or pd.isna(v) else f"{v * 100:.{dec}f}%"


def num(v) -> str:
    return "—" if v is None or pd.isna(v) else f"{int(round(v)):,}"


def phase_badge(conn, d):
    ph = metrics.phase(conn, d)
    color = {"pre-event": "blue", "during-event": "orange", "post-event": "green"}[ph]
    return f":{color}-badge[{ph}]"


DECISION_COLORS = {"SCALE": "#1a7f37", "MAINTAIN": "#6e7781", "CHANGE": "#bf8700", "STOP / REWORK": "#cf222e",
                   "INSUFFICIENT DATA": "#8c959f", "—": "#8c959f"}
