"""Scale / change / stop recommendations and budget reallocation, driven by editable thresholds.

Efficiency metric:
  * once admissions exist (during / post event): actual cost per verified visitor (CPV)
  * before the event: expected CPV = cost per confirmed registration / assumed show-up rate
Rules (thresholds live in the settings table, editable in the app):
  Evaluated in this order (first match wins):
  STOP    CPV >= stop_cpv_ratio x blended CPV (cost alone; show-up is NOT part of this rule)
  SCALE   CPV <= scale_cpv_ratio x blended CPV AND (after the event) show-up >= min_show_up_rate
  CHANGE  (after the event) show-up < min_show_up_rate, or registration rate is the weakest in the portfolio
  MAINTAIN otherwise
  Show-up rules apply only post-event, when admissions are complete.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .db import get_settings
from .metrics import UNATTRIBUTED, campaign_table, load_frames, overview

# ASSUMPTION: re-allocated money buys visitors at 70% of the receiving campaign's historical efficiency
# (diminishing returns: the cheapest audience is reached first).
DIMINISHING_RETURNS = 0.7


def recommendations(conn, asof, f=None) -> pd.DataFrame:
    s = get_settings(conn)
    scale_r, stop_r = float(s["scale_cpv_ratio"]), float(s["stop_cpv_ratio"])
    min_su = float(s["min_show_up_rate"])
    assumed_su = float(s["assumed_show_up_rate"])
    f = f or load_frames(conn, asof)
    ov = overview(conn, asof, f)
    df = campaign_table(conn, asof, f)
    df = df[(df.campaign_id != UNATTRIBUTED)].copy()
    have_visits = ov["actuals"]["unique_verified_external_visitors"] > 0
    if have_visits:
        df["eff_cpv"] = df["cost_per_visitor_inr"]
        df["eff_basis"] = "actual cost per verified visitor"
        tot_vis = df["verified_visitors"].sum()
        blended = df["spend_inr"].sum() / tot_vis if tot_vis else np.nan
    else:
        df["eff_cpv"] = df["cost_per_confirmed_inr"] / assumed_su
        df["eff_basis"] = f"expected CPV = cost per confirmed / assumed show-up {assumed_su:.0%}"
        tot_conf = df["confirmed"].sum()
        blended = (df["spend_inr"].sum() / tot_conf) / assumed_su if tot_conf else np.nan
    df["blended_cpv"] = blended
    df["cpv_vs_blended"] = df["eff_cpv"] / blended
    min_reg = df["registration_rate"].min()

    decs, reasons = [], []
    for _, r in df.iterrows():
        why = []
        if r["status"] in ("stopped", "completed"):
            decs.append("—")
            reasons.append(f"Campaign status is '{r['status']}'.")
            continue
        if pd.isna(r["eff_cpv"]) or r["spend_inr"] <= 0:
            decs.append("INSUFFICIENT DATA")
            reasons.append("No spend or no conversions yet as of this date.")
            continue
        ratio = r["cpv_vs_blended"]
        # show-up is only meaningful once admissions are complete (after the event ends)
        su = r["show_up_rate"] if ov["phase"] == "post-event" else None
        why.append(f"CPV Rs {r['eff_cpv']:.0f} = {ratio:.2f}x blended Rs {blended:.0f}")
        if su is not None and not pd.isna(su):
            why.append(f"show-up {su:.0%} (min {min_su:.0%})")
        if ratio >= stop_r:
            d = "STOP / REWORK"
            why.append(f"CPV >= {stop_r}x blended")
        elif ratio <= scale_r and (su is None or pd.isna(su) or su >= min_su):
            d = "SCALE"
            why.append(f"CPV <= {scale_r}x blended")
        elif (su is not None and not pd.isna(su) and su < min_su) or r["registration_rate"] == min_reg:
            d = "CHANGE"
            why.append("weakest registration rate in portfolio" if r["registration_rate"] == min_reg
                       else "show-up below minimum")
        else:
            d = "MAINTAIN"
        decs.append(d)
        reasons.append("; ".join(why))
    df["recommendation"] = decs
    df["reasoning"] = reasons
    return df[["campaign_id", "campaign_name", "status", "spend_inr", "allocated_budget_inr", "registrations",
               "confirmed", "verified_visitors", "registration_rate", "show_up_rate", "eff_cpv", "eff_basis",
               "blended_cpv", "cpv_vs_blended", "recommendation", "reasoning"]]


def reallocation_scenario(conn, asof, amount_inr: float, from_ids: list[str] | None = None,
                          to_ids: list[str] | None = None) -> dict:
    """What-if: move `amount_inr` from the least efficient to the most efficient campaigns."""
    rec = recommendations(conn, asof)
    rec = rec[rec.eff_cpv.notna() & (rec.eff_cpv > 0)]
    if rec.empty:
        return {"error": "No campaign has enough data to estimate efficiency."}
    rec = rec.sort_values("eff_cpv")
    to = rec[rec.campaign_id.isin(to_ids)] if to_ids else rec[rec.recommendation == "SCALE"]
    frm = rec[rec.campaign_id.isin(from_ids)] if from_ids else rec[rec.recommendation == "STOP / REWORK"]
    if to.empty:
        to = rec.head(2)
    if frm.empty:
        frm = rec.tail(1)
    lost = sum(amount_inr / len(frm) / r.eff_cpv for _, r in frm.iterrows())
    gained = sum(amount_inr / len(to) / r.eff_cpv * DIMINISHING_RETURNS for _, r in to.iterrows())
    return {
        "amount_inr": amount_inr,
        "from": frm.campaign_name.tolist(), "to": to.campaign_name.tolist(),
        "visitors_lost_from_sources": round(lost), "visitors_gained_in_targets": round(gained),
        "net_visitor_change": round(gained - lost),
        "assumptions": [f"Money moved buys visitors at {DIMINISHING_RETURNS:.0%} of the receiving campaign's "
                        "historical efficiency (diminishing returns, assumption).",
                        "Money removed loses visitors at the source campaign's average efficiency (assumption; "
                        "marginal efficiency is likely worse than average, so the loss may be overstated).",
                        "Efficiency = " + rec.eff_basis.iloc[0] + "."],
    }
