"""Metrics engine: every number shown in the dashboard and used by the AI copilot comes from here.

Definitions (follow the source Field guide):
  as-of date D       -> include records with timestamp <= D 23:59:59 IST (no later outcome leaks back).
  Identified people  -> distinct external person_id with first_seen_at <= D.
  Registered people  -> distinct external person_id with a registration registered_at <= D.
  Registration status-> latest registration_history version with effective_at <= D, per registration_id.
  Verified visitors  -> distinct external person_id with a check-in result='admitted' AND verification='verified'.
  Attribution        -> registration campaign_id (recorded acquisition source). Identified people use
                        first_campaign_id. Visitors with no campaign (walk-ins) are 'Unattributed'.
  Spend              -> sum of net marketing_spend_inr with activity_date <= D (credits are negative).
Anonymous platform counts (impressions/clicks/sessions/form starts) are NOT people and are never mixed
into person-level conversion rates.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from .db import get_settings, query_df

UNATTRIBUTED = "UNATTRIBUTED"


def cutoff(asof) -> str:
    d = pd.to_datetime(asof).date()
    return f"{d.isoformat()} 23:59:59"


_RAW_CACHE: dict = {}
_FRAME_CACHE: dict = {}


def _backend_key(conn):
    return str(conn.path) if conn.kind == "sqlite" else conn.url


_SOURCE_QUERIES = {
    "event": "SELECT * FROM event",
    "targets": "SELECT * FROM targets",
    # only the columns the metrics use, to keep the download small on a remote database
    "people": "SELECT person_id, person_type, first_seen_at, first_touch_source, first_campaign_id FROM people",
    "registrations": "SELECT registration_id, person_id, campaign_id, registered_at FROM registrations",
    "registration_history": "SELECT registration_id, status, effective_at, history_id FROM registration_history",
    "checkins": "SELECT event_id, person_id, registration_id, campaign_id, occurred_at, result, verification, source "
                "FROM checkins",
    "interactions": "SELECT interaction_id, person_id, campaign_id, event_type, occurred_at FROM interactions",
    "daily_marketing": "SELECT * FROM daily_marketing",
    "campaigns": "SELECT * FROM campaigns",
}


def _raw(conn) -> dict:
    """Source tables, each cached until THAT table changes (per-table write counters). Missing or changed tables
    are fetched together (one round trip on Postgres); date filtering then happens in memory, so moving the
    as-of date or editing tasks never re-queries the dataset."""
    backend = _backend_key(conn)
    out, keys, missing = {}, [], {}
    for name, sql in _SOURCE_QUERIES.items():
        k = (backend, name, conn.version_of(name))
        keys.append(k)
        if k in _RAW_CACHE:
            out[name] = _RAW_CACHE[k]
        else:
            missing[name] = sql
    if missing:
        fetched = conn.multi_df(missing)
        for name, df in fetched.items():
            if name == "campaigns":
                df = df.sort_values("campaign_id").reset_index(drop=True)
            for old in [k for k in _RAW_CACHE if k[0] == backend and k[1] == name]:
                del _RAW_CACHE[old]
            k = (backend, name, conn.version_of(name))
            _RAW_CACHE[k] = df
            out[name] = df
    out["__key__"] = tuple(keys)
    return out


def event_info(conn) -> dict:
    return _raw(conn)["event"].iloc[0].to_dict()


def default_asof(conn) -> date:
    return pd.to_datetime(event_info(conn)["history_end"]).date()


def targets_at(conn, asof) -> dict:
    t = _raw(conn)["targets"].sort_values("effective_at")
    eligible = t[t.effective_at <= cutoff(asof)]
    row = (eligible.iloc[-1] if len(eligible) else t.iloc[0]).to_dict()
    row["is_future_version"] = len(eligible) == 0
    return row


def _sdiv(a, b):
    return float(a) / float(b) if b not in (0, None) and not pd.isna(b) and b != 0 else None


def load_frames(conn, asof) -> dict:
    """Snapshot of all tables as of the date (records at or before the end of that day, IST).
    Cached per (data version, date); every write through the app invalidates it automatically."""
    raw = _raw(conn)
    key = (raw["__key__"], str(pd.to_datetime(asof).date()))
    if key not in _FRAME_CACHE:
        if len(_FRAME_CACHE) > 64:
            _FRAME_CACHE.clear()
        _FRAME_CACHE[key] = _load_frames(raw, asof)
    return {k: (v.copy() if isinstance(v, pd.DataFrame) else v) for k, v in _FRAME_CACHE[key].items()}


def _load_frames(raw: dict, asof) -> dict:
    c = cutoff(asof)
    d = pd.to_datetime(asof).date().isoformat()
    people = raw["people"][raw["people"].first_seen_at <= c]
    ext_ids = set(people.loc[people.person_type == "external", "person_id"])
    regs = raw["registrations"][raw["registrations"].registered_at <= c]
    regs = regs[regs.person_id.isin(ext_ids)]
    rh = raw["registration_history"][raw["registration_history"].effective_at <= c]
    latest = (rh.sort_values(["effective_at", "history_id"]).groupby("registration_id").tail(1)
              [["registration_id", "status", "effective_at"]])
    regs = regs.merge(latest, on="registration_id", how="left")
    regs["status"] = regs["status"].fillna("unknown")
    chk = raw["checkins"][raw["checkins"].occurred_at <= c]
    chk_ext = chk[chk.person_id.isin(ext_ids)]
    verified = chk_ext[(chk_ext.result == "admitted") & (chk_ext.verification == "verified")]
    g = verified.sort_values("occurred_at").groupby("person_id")
    visitors = g.agg(campaign_id=("campaign_id", "first"), registration_id=("registration_id", "first"),
                     first_admit=("occurred_at", "min"), admissions=("event_id", "count")).reset_index()
    visitors["campaign_id"] = visitors["campaign_id"].fillna(UNATTRIBUTED)
    inter = raw["interactions"][raw["interactions"].occurred_at <= c]
    inter = inter[inter.person_id.isin(ext_ids)]
    dm = raw["daily_marketing"][raw["daily_marketing"].activity_date <= d]
    camps = raw["campaigns"]
    return dict(people=people, ext_people=people[people.person_type == "external"], regs=regs, chk=chk,
                chk_ext=chk_ext, visitors=visitors, inter=inter, dm=dm, campaigns=camps)


def overview(conn, asof, f: dict | None = None) -> dict:
    f = f or load_frames(conn, asof)
    t = targets_at(conn, asof)
    ev = event_info(conn)
    ext = f["ext_people"]
    regs = f["regs"]
    status_counts = regs.status.value_counts().to_dict()
    dm = f["dm"]
    vis = f["visitors"]
    spend = int(dm.marketing_spend_inr.sum())
    identified = int(ext.person_id.nunique())
    registered = int(regs.person_id.nunique())
    confirmed = int(status_counts.get("confirmed", 0))
    visitors = int(vis.person_id.nunique())
    walk_in_visitors = int((vis.campaign_id == UNATTRIBUTED).sum())
    reg_visitors = int(vis.registration_id.notna().sum())
    chk = f["chk_ext"]
    out = {
        "as_of": str(pd.to_datetime(asof).date()),
        "event": ev["event_name"], "event_starts_at": ev["event_starts_at"], "event_ends_at": ev["event_ends_at"],
        "phase": phase(conn, asof),
        "target_version": t["target_version"],
        "targets": {
            "identified_external_people_goal": int(t["identified_external_people_goal"]),
            "registration_goal": int(t["registration_goal"]),
            "unique_external_visitors_goal": int(t["unique_external_visitors_goal"]),
            "marketing_budget_inr": int(t["marketing_budget_inr"]),
        },
        "actuals": {
            "identified_external_people": identified,
            "registered_external_people": registered,
            "confirmed_registrations": confirmed,
            "cancelled_registrations": int(status_counts.get("cancelled", 0)),
            "waitlisted_registrations": int(status_counts.get("waitlisted", 0)),
            "interested_registrations": int(status_counts.get("interested", 0)),
            "unique_verified_external_visitors": visitors,
            "visitors_with_registration": reg_visitors,
            "walk_in_visitors_unattributed": walk_in_visitors,
            "marketing_spend_inr": spend,
            "admission_records_external": int(len(chk)),
            "denied_admissions_external": int((chk.result == "denied").sum()),
            "pending_unverified_admissions_external": int((chk.result == "pending").sum()),
        },
        "anonymous_platform_counts": {
            "impressions": int(dm.impressions.sum()), "clicks": int(dm.clicks.sum()),
            "landing_page_sessions": int(dm.landing_page_sessions.sum()),
            "registration_starts_events": int(dm.registration_starts.sum()),
        },
    }
    a, g = out["actuals"], out["targets"]
    out["attainment"] = {
        "identified_pct": _sdiv(identified, g["identified_external_people_goal"]),
        "registration_pct": _sdiv(registered, g["registration_goal"]),
        "visitors_pct": _sdiv(visitors, g["unique_external_visitors_goal"]),
        "budget_used_pct": _sdiv(spend, g["marketing_budget_inr"]),
    }
    out["rates"] = {
        "registration_rate_of_identified": _sdiv(registered, identified),
        "confirmed_share_of_registered": _sdiv(confirmed, registered),
        "show_up_rate_confirmed_to_visitor": _sdiv(reg_visitors, confirmed) if visitors else None,
        "cost_per_registration_inr": _sdiv(spend, registered),
        "cost_per_verified_visitor_inr": _sdiv(spend, visitors) if visitors else None,
        "ctr_anonymous": _sdiv(dm.clicks.sum(), dm.impressions.sum()),
    }
    return out


def phase(conn, asof) -> str:
    ev = event_info(conn)
    c = cutoff(asof)
    if c < ev["event_starts_at"]:
        return "pre-event"
    if c <= ev["event_ends_at"]:
        return "during-event"
    return "post-event"


def campaign_table(conn, asof, f: dict | None = None) -> pd.DataFrame:
    """One row per campaign (+ an Unattributed row) with funnel, cost and efficiency metrics."""
    f = f or load_frames(conn, asof)
    camps = f["campaigns"][["campaign_id", "campaign_name", "channel", "owner_name", "status",
                            "allocated_budget_inr", "source_listed", "planned_start_at", "planned_end_at"]].copy()
    dm = f["dm"].groupby("campaign_id").agg(
        spend_inr=("marketing_spend_inr", "sum"), impressions=("impressions", "sum"), clicks=("clicks", "sum"),
        landing_page_sessions=("landing_page_sessions", "sum"), registration_start_events=("registration_starts", "sum"),
        active_days=("activity_date", "nunique"), last_activity=("activity_date", "max")).reset_index()
    ext = f["ext_people"]
    ident = ext.groupby("first_campaign_id").person_id.nunique().rename("identified_people").reset_index() \
        .rename(columns={"first_campaign_id": "campaign_id"})
    regs = f["regs"]
    rg = regs.groupby("campaign_id").agg(
        registrations=("person_id", "nunique"),
        confirmed=("status", lambda s: int((s == "confirmed").sum())),
        cancelled=("status", lambda s: int((s == "cancelled").sum())),
        waitlisted=("status", lambda s: int((s == "waitlisted").sum())),
        interested=("status", lambda s: int((s == "interested").sum()))).reset_index()
    vis = f["visitors"]
    vg = vis.groupby("campaign_id").agg(verified_visitors=("person_id", "nunique")).reset_index()
    inter = f["inter"]
    it = inter.pivot_table(index="campaign_id", columns="event_type", values="person_id", aggfunc="nunique", fill_value=0)
    it.columns = [f"people_{c}" for c in it.columns]
    it = it.reset_index()

    df = camps.merge(dm, on="campaign_id", how="left").merge(ident, on="campaign_id", how="left") \
        .merge(rg, on="campaign_id", how="left").merge(vg, on="campaign_id", how="left").merge(it, on="campaign_id", how="left")
    # Unattributed row (walk-ins etc.)
    un = {"campaign_id": UNATTRIBUTED, "campaign_name": "Unattributed (walk-in / no campaign)", "channel": "none",
          "owner_name": None, "status": None, "source_listed": None}
    un["identified_people"] = int(ext.first_campaign_id.isna().sum())
    un["verified_visitors"] = int((vis.campaign_id == UNATTRIBUTED).sum())
    un["registrations"] = int(regs.campaign_id.isna().sum())
    df = pd.concat([df, pd.DataFrame([un])], ignore_index=True)
    num = [c for c in df.columns if c not in ("campaign_id", "campaign_name", "channel", "owner_name", "status",
                                              "planned_start_at", "planned_end_at", "last_activity", "allocated_budget_inr")]
    df[num] = df[num].fillna(0)

    def r(a, b):
        return np.where(df[b] > 0, df[a] / df[b].replace(0, np.nan), np.nan)

    df["ctr"] = r("clicks", "impressions")
    df["registration_rate"] = r("registrations", "identified_people")
    df["confirm_rate"] = r("confirmed", "registrations")
    df["cancel_rate"] = r("cancelled", "registrations")
    df["show_up_rate"] = r("verified_visitors", "confirmed")
    df["visitor_yield_of_identified"] = r("verified_visitors", "identified_people")
    df["cost_per_identified_inr"] = r("spend_inr", "identified_people")
    df["cost_per_registration_inr"] = r("spend_inr", "registrations")
    df["cost_per_confirmed_inr"] = r("spend_inr", "confirmed")
    df["cost_per_visitor_inr"] = r("spend_inr", "verified_visitors")
    df["budget_used_pct"] = np.where(df["allocated_budget_inr"].fillna(0) > 0,
                                     df["spend_inr"] / df["allocated_budget_inr"].replace(0, np.nan), np.nan)
    if "people_opted_out" in df:
        df["opt_out_rate"] = r("people_opted_out", "identified_people")
    tot_vis = df["verified_visitors"].sum()
    df["visitor_share"] = df["verified_visitors"] / tot_vis if tot_vis else np.nan
    tot_sp = df["spend_inr"].sum()
    df["spend_share"] = df["spend_inr"] / tot_sp if tot_sp else np.nan
    return df


def funnel(conn, asof, campaign_id: str | None = None, f: dict | None = None) -> pd.DataFrame:
    """Identified-person funnel (and anonymous top-of-funnel shown separately)."""
    f = f or load_frames(conn, asof)
    ext, regs, vis, inter, dm = f["ext_people"], f["regs"], f["visitors"], f["inter"], f["dm"]
    if campaign_id:
        ext = ext[ext.first_campaign_id == campaign_id]
        regs = regs[regs.campaign_id == campaign_id]
        vis = vis[vis.campaign_id == campaign_id]
        inter = inter[inter.campaign_id == campaign_id]
        dm = dm[dm.campaign_id == campaign_id]
    ids = set(ext.person_id)
    engaged = inter[inter.person_id.isin(ids) & inter.event_type.isin(
        ["brochure_download", "event_question_submitted", "nurture_email_clicked", "registration_start"])].person_id.nunique()
    started = inter[inter.person_id.isin(ids) & (inter.event_type == "registration_start")].person_id.nunique()
    rows = [
        ("Impressions (anonymous)", int(dm.impressions.sum()), "anonymous"),
        ("Clicks (anonymous)", int(dm.clicks.sum()), "anonymous"),
        ("Landing-page sessions (anonymous)", int(dm.landing_page_sessions.sum()), "anonymous"),
        ("Identified external people", len(ids), "person"),
        ("Engaged (downloaded / asked / clicked / started form)", int(engaged), "person"),
        ("Started registration (identified)", int(started), "person"),
        ("Registered", int(regs.person_id.nunique()), "person"),
        ("Confirmed (latest status)", int((regs.status == "confirmed").sum()), "person"),
        ("Verified visitors", int(vis.person_id.nunique()), "person"),
    ]
    df = pd.DataFrame(rows, columns=["stage", "count", "kind"])
    df["conv_from_prev"] = df["count"] / df["count"].shift(1)
    df.loc[df.index[3], "conv_from_prev"] = np.nan  # anonymous -> person is not a conversion
    return df


def timeseries(conn, asof, campaign_id: str | None = None) -> pd.DataFrame:
    """Daily cumulative series from history start to as-of date."""
    f = load_frames(conn, asof)
    ev = event_info(conn)
    start = pd.to_datetime(ev["history_start"]).date()
    end = pd.to_datetime(asof).date()
    days = pd.date_range(start, end, freq="D")
    ext, regs, vis, dm = f["ext_people"], f["regs"], f["visitors"], f["dm"]
    if campaign_id:
        ext = ext[ext.first_campaign_id == campaign_id]
        regs = regs[regs.campaign_id == campaign_id]
        vis = vis[vis.campaign_id == campaign_id]
        dm = dm[dm.campaign_id == campaign_id]

    def cum(series_dates):
        s = pd.to_datetime(pd.Series(series_dates).str.slice(0, 10)).value_counts().reindex(days, fill_value=0).sort_index()
        return s.cumsum().values

    out = pd.DataFrame({"date": days})
    out["identified"] = cum(ext.first_seen_at)
    out["registered"] = cum(regs.registered_at)
    out["visitors"] = cum(vis.first_admit)
    sp = dm.groupby(pd.to_datetime(dm.activity_date)).marketing_spend_inr.sum().reindex(days, fill_value=0)
    out["daily_spend"] = sp.values
    out["spend"] = sp.cumsum().values
    out["new_registrations"] = np.diff(np.concatenate([[0], out["registered"].values]))
    return out


def projection(conn, asof, lookback_days: int = 14) -> dict:
    """Run-rate projection to event day. Clearly labelled as a model, not data."""
    s = get_settings(conn)
    ev = event_info(conn)
    ov = overview(conn, asof)
    ts = timeseries(conn, asof)
    asof_d = pd.to_datetime(asof).date()
    event_start = pd.to_datetime(ev["event_starts_at"]).date()
    days_left = max((event_start - asof_d).days - 1, 0)  # registration window assumed to close the day before
    recent = ts.tail(lookback_days)
    reg_rate = recent["new_registrations"].mean() if len(recent) else 0
    spend_rate = recent["daily_spend"].mean() if len(recent) else 0
    a = ov["actuals"]
    confirmed_share = ov["rates"]["confirmed_share_of_registered"] or 0
    show_up = float(s.get("assumed_show_up_rate", 0.75))
    observed_show_up = ov["rates"]["show_up_rate_confirmed_to_visitor"]
    if ov["phase"] == "post-event":
        return {"phase": "post-event", "note": "Event is over; actuals replace the projection.",
                "projected_visitors": a["unique_verified_external_visitors"],
                "projected_registrations": a["registered_external_people"],
                "projected_spend_inr": a["marketing_spend_inr"], "observed_show_up_rate": observed_show_up,
                "visitor_goal": ov["targets"]["unique_external_visitors_goal"],
                "budget_inr": ov["targets"]["marketing_budget_inr"]}
    proj_regs = a["registered_external_people"] + reg_rate * days_left
    proj_confirmed = proj_regs * confirmed_share
    proj_vis = proj_confirmed * show_up
    proj_spend = a["marketing_spend_inr"] + spend_rate * (days_left + 2)
    return {
        "phase": ov["phase"], "lookback_days": lookback_days, "days_until_event": days_left + 1,
        "recent_registrations_per_day": round(float(reg_rate), 1),
        "recent_spend_per_day_inr": round(float(spend_rate), 0),
        "projected_registrations": round(float(proj_regs)),
        "projected_confirmed": round(float(proj_confirmed)),
        "assumed_show_up_rate": show_up,
        "projected_visitors_excl_walkins": round(float(proj_vis)),
        "projected_spend_inr": round(float(proj_spend)),
        "visitor_goal": ov["targets"]["unique_external_visitors_goal"],
        "registration_goal": ov["targets"]["registration_goal"],
        "budget_inr": ov["targets"]["marketing_budget_inr"],
        "method": f"Registrations: current + mean daily new registrations over last {lookback_days} days x days left. "
                  "Visitors: projected registrations x current confirmed share x assumed show-up rate (assumption).",
    }


def bottlenecks(conn, asof, f: dict | None = None) -> list[dict]:
    """For each campaign find the funnel stage with the largest shortfall vs the blended rate."""
    df = campaign_table(conn, asof, f)
    df = df[df.campaign_id != UNATTRIBUTED]
    tot = df[["identified_people", "registrations", "confirmed", "verified_visitors", "spend_inr"]].sum()
    blended = {
        "registration_rate": _sdiv(tot.registrations, tot.identified_people),
        "confirm_rate": _sdiv(tot.confirmed, tot.registrations),
        "show_up_rate": _sdiv(tot.verified_visitors, tot.confirmed) if tot.verified_visitors else None,
    }
    out = []
    for _, r in df.iterrows():
        gaps = {}
        for k, b in blended.items():
            if b and not pd.isna(r[k]):
                gaps[k] = (r[k] - b) / b
        if not gaps:
            continue
        worst = min(gaps, key=gaps.get)
        out.append({"campaign_id": r.campaign_id, "campaign_name": r.campaign_name, "weakest_stage": worst,
                    "campaign_rate": round(float(r[worst]), 3), "blended_rate": round(float(blended[worst]), 3),
                    "relative_gap": round(float(gaps[worst]), 3)})
    return sorted(out, key=lambda x: x["relative_gap"])


def week_over_week(conn, asof, campaign_id: str | None = None) -> dict:
    """Last 7 days vs prior 7 days: what is driving change."""
    ts = timeseries(conn, asof, campaign_id)
    if len(ts) < 14:
        return {"note": "Fewer than 14 days of history before the as-of date."}
    last, prev = ts.iloc[-7:], ts.iloc[-14:-7]

    def d(col, cumulative=True):
        if cumulative:
            a = last[col].iloc[-1] - prev[col].iloc[-1]
            b = prev[col].iloc[-1] - (ts[col].iloc[-15] if len(ts) >= 15 else 0)
        else:
            a, b = last[col].sum(), prev[col].sum()
        return {"last_7d": int(a), "prior_7d": int(b), "change_pct": _sdiv(a - b, b)}

    return {"new_identified": d("identified"), "new_registrations": d("registered"),
            "new_visitors": d("visitors"), "spend_inr": d("daily_spend", cumulative=False)}
