"""Embedded AI Growth Analyst (Gemini + function calling over live app data).

The model never sees a pre-written answer. Every number it gives must come from a tool that queries
the current SQLite data (so edits / uploaded datasets change its answers). Actions it suggests are
stored as *proposals* and only executed after a human clicks Approve in the UI.
"""
from __future__ import annotations

import ast
import json
import math
import operator
import os
import re
from datetime import date, datetime

import numpy as np
import pandas as pd

from . import decisions, metrics
from .db import log, now_str, query_df

# Free-tier limits (Google AI Studio, checked 2026-11-25): Flash Lite models = 15 req/min and 500 req/day each;
# full Flash models = 5 req/min and only 20 req/day. Lite models go first so evaluators get ~1,000 requests/day;
# full Flash models are a last resort. Override with GEMINI_MODEL in .env.
FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash",
                   "gemini-3.5-flash"]
_COOLDOWN: dict[str, float] = {}  # model -> unix time until which it is skipped (quota / overload / retired)
_LAST_GOOD_MODEL: str | None = None  # remembered per server process so later turns skip a busy model

KNOWN_GAPS = [
    "No demographic data (age, gender, college name, year of study, city/locality) for people.",
    "No ticket price, ticket revenue, F&B or sponsor revenue in this dataset (attendee track only).",
    "No per-campaign planned budget in source; allocations in the app are an ASSUMPTION (editable).",
    "Anonymous platform counts (impressions, clicks, reach, sessions, form starts) are events, not unique people; "
    "summing reported_reach across days does not give unique reach.",
    "Attribution is the recorded registration source (single-touch). No multi-touch path or incrementality test exists, "
    "so 'campaign X caused visitors' is an association, not proven causality.",
    "Walk-in visitors have no campaign; their acquisition cost is unknown (not zero).",
    "No venue capacity in source; capacity in settings is an ASSUMPTION.",
    "No competitor events, weather, or exam-calendar data.",
]

SYSTEM_PROMPT = """You are the embedded Growth Analyst & Copilot inside "Growth Center", the command centre for the
CampusFest attendee-growth campaign. Users are the growth team. Today's selected analysis date (as-of) is {asof}
(phase: {phase}). Campaigns: {campaigns}.

GROUNDING RULES (non-negotiable):
1. Every number you state must come from a tool result in THIS conversation turn or an earlier one. Never use general
   marketing knowledge or invent figures. If you need a number, call a tool. Data can change between questions, so
   re-query rather than relying on old results when the user says data changed.
2. For arithmetic not already present in a tool result, call `calculate` ONCE with all expressions in a list and
   show the formula, e.g. "cost per visitor = 93000 / 340 = Rs 273.5". Work efficiently: request every tool you need
   for a step in parallel (one step), and do not re-fetch data you already have unless the user says data changed.
3. Separate EVIDENCE (from data) from ASSUMPTIONS / INTERPRETATION. Label them explicitly. Attribution is
   association, not causation.
4. If the data cannot answer (see `get_schema_and_definitions` -> known_gaps), say so plainly, explain what data
   would be needed, and offer the closest answer the data CAN support. Never guess.
5. Use `run_sql` for questions the summary tools do not cover (e.g. by person, by day, by status, by event type).
   Only SELECT queries. Respect definitions: external people only for targets; verified visitor = admitted + verified;
   latest registration_history version per registration_id at or before the as-of date; dedupe is already done.
6. When recommending, rank options, quantify expected impact, and state the threshold/rule used.
7. To turn an insight into action, call `propose_task` or `propose_campaign_change`. These create a PENDING proposal
   that the user must approve with the button in the UI; tell the user that. Never claim a task was created until
   approved. Do not propose actions the user did not ask for unless you clearly label them as suggestions.
8. Be concise: lead with the answer, then evidence (bullets / small table), then caveats, then next step.
   Use INR with Indian formatting where sensible (Rs 2,74,000). Dates default to the as-of date unless the user
   names another date (format YYYY-MM-DD).
"""


# ---------------------------------------------------------------- helpers
def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, pd.DataFrame):
        return _clean(o.to_dict(orient="records"))
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if (math.isnan(f) or math.isinf(f)) else round(f, 4)
    if isinstance(o, (pd.Timestamp, datetime, date)):
        return str(o)
    if o is pd.NA or o is pd.NaT:
        return None
    return o


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"round": round, "min": min, "max": max, "abs": abs, "sum": lambda *a: sum(a), "sqrt": math.sqrt}


def safe_eval(expr: str) -> float:
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ValueError("Unsupported expression element")
    return ev(ast.parse(expr.replace(",", "") if re.search(r"\d,\d{3}", expr) else expr, mode="eval"))


class Copilot:
    def __init__(self, conn, asof: str):
        self.conn = conn
        self.asof = str(asof)
        self.trace: list[dict] = []

    # ------------------------------------------------------------ resolution
    def _date(self, d: str) -> str:
        d = (d or "").strip()
        if not d:
            return self.asof
        return str(pd.to_datetime(d).date())

    def _campaign_id(self, c: str) -> str | None:
        if not c:
            return None
        c = c.strip()
        camps = query_df(self.conn, "SELECT campaign_id, campaign_name, channel FROM campaigns")
        for _, r in camps.iterrows():
            if c.lower() in (r.campaign_id.lower(), r.campaign_name.lower(), str(r.channel).lower()):
                return r.campaign_id
        for _, r in camps.iterrows():
            if c.lower() in r.campaign_name.lower():
                return r.campaign_id
        if c.lower().startswith("unattr") or "walk" in c.lower():
            return metrics.UNATTRIBUTED
        raise ValueError(f"Unknown campaign '{c}'. Known: " + ", ".join(camps.campaign_id + "=" + camps.campaign_name))

    def _record(self, name, args, result):
        self.trace.append({"tool": name, "args": args, "result_preview": json.dumps(result, default=str)[:600]})
        return result

    # ------------------------------------------------------------ tools
    def tools(self):
        cp = self

        def get_overview(as_of_date: str = "") -> dict:
            """Headline KPIs as of a date: targets in force (target version), actuals (identified external people,
            registered, confirmed/cancelled/waitlisted, unique verified external visitors, walk-ins, spend), attainment
            %, key rates (registration rate, show-up rate, cost per registration, cost per visitor), plus the run-rate
            projection to event day. as_of_date: YYYY-MM-DD, empty = currently selected date."""
            d = cp._date(as_of_date)
            res = {"overview": metrics.overview(cp.conn, d), "projection": metrics.projection(cp.conn, d)}
            return cp._record("get_overview", {"as_of_date": d}, _clean(res))

        def get_campaign_metrics(campaign: str = "", as_of_date: str = "") -> dict:
            """Per-campaign metrics as of a date (all campaigns if campaign is empty). Includes spend, allocated budget
            (assumption), anonymous impressions/clicks/sessions, identified people, registrations, confirmed, cancelled,
            waitlisted, verified visitors, registration/confirm/show-up/opt-out rates, cost per identified/registration/
            confirmed/visitor, visitor and spend share. campaign: id (C01) or name; 'unattributed' for walk-ins."""
            d = cp._date(as_of_date)
            df = metrics.campaign_table(cp.conn, d)
            if campaign:
                df = df[df.campaign_id == cp._campaign_id(campaign)]
            return cp._record("get_campaign_metrics", {"campaign": campaign, "as_of_date": d},
                              _clean({"as_of": d, "rows": df}))

        def get_funnel(campaign: str = "", as_of_date: str = "") -> dict:
            """Stage-by-stage funnel with step conversion: anonymous impressions->clicks->sessions (events, not people),
            then person-level identified->engaged->started registration->registered->confirmed->verified visitors."""
            d = cp._date(as_of_date)
            cid = cp._campaign_id(campaign) if campaign else None
            return cp._record("get_funnel", {"campaign": campaign, "as_of_date": d},
                              _clean({"as_of": d, "campaign_id": cid, "stages": metrics.funnel(cp.conn, d, cid)}))

        def get_trend(campaign: str = "", as_of_date: str = "", last_n_days: int = 14) -> dict:
            """Daily trend ending at as_of_date for the last N days (new identified, new registrations, visitors,
            daily spend, cumulative values) plus last-7-days vs prior-7-days change, to explain what is driving changes."""
            d = cp._date(as_of_date)
            cid = cp._campaign_id(campaign) if campaign else None
            ts = metrics.timeseries(cp.conn, d, cid).tail(max(1, min(int(last_n_days), 120)))
            ts["date"] = ts["date"].dt.strftime("%Y-%m-%d")
            return cp._record("get_trend", {"campaign": campaign, "as_of_date": d, "last_n_days": last_n_days},
                              _clean({"daily": ts, "week_over_week": metrics.week_over_week(cp.conn, d, cid)}))

        def get_recommendations(as_of_date: str = "") -> dict:
            """Rule-based SCALE / MAINTAIN / CHANGE / STOP recommendation per campaign with reasoning, the thresholds
            in force, and each campaign's weakest funnel stage (bottleneck) vs the blended portfolio rate."""
            d = cp._date(as_of_date)
            s = {r["key"]: r["value"] for r in cp.conn.execute("SELECT key, value FROM settings")}
            return cp._record("get_recommendations", {"as_of_date": d}, _clean({
                "as_of": d, "thresholds": s, "decision_rules_exact": decisions.__doc__,
                "recommendations": decisions.recommendations(cp.conn, d),
                "bottlenecks": metrics.bottlenecks(cp.conn, d)}))

        def simulate_reallocation(amount_inr: float, from_campaigns: list[str] = [], to_campaigns: list[str] = [],
                                  as_of_date: str = "") -> dict:
            """What-if: move amount_inr of budget from some campaigns to others and estimate net change in verified
            visitors. Empty lists = auto (from STOP campaigns to SCALE campaigns). Returns assumptions used."""
            d = cp._date(as_of_date)
            f = [cp._campaign_id(x) for x in from_campaigns] or None
            t = [cp._campaign_id(x) for x in to_campaigns] or None
            return cp._record("simulate_reallocation", {"amount_inr": amount_inr, "from": from_campaigns,
                                                        "to": to_campaigns, "as_of_date": d},
                              _clean(decisions.reallocation_scenario(cp.conn, d, float(amount_inr), f, t)))

        def run_sql(query: str) -> dict:
            """Run a read-only SQLite SELECT over the live data for questions other tools don't cover. Tables:
            campaigns, daily_marketing, people, interactions, registrations, registration_history, checkins, targets,
            event, tasks, proposals, change_log, settings. Timestamps are text 'YYYY-MM-DD HH:MM:SS' IST. Max 200 rows.
            Call get_schema_and_definitions first if unsure of columns."""
            q = query.strip().rstrip(";")
            if not re.match(r"(?is)^\s*(select|with)\b", q) or ";" in q:
                return cp._record("run_sql", {"query": query}, {"error": "Only a single SELECT/WITH query is allowed."})
            try:
                df = cp.conn.readonly_df(q)
            except Exception as e:  # noqa: BLE001
                return cp._record("run_sql", {"query": query}, {"error": str(e)})
            res = {"row_count": len(df), "truncated": len(df) > 200, "rows": df.head(200)}
            return cp._record("run_sql", {"query": q}, _clean(res))

        run_sql.__doc__ += (" SQL dialect: PostgreSQL (timestamps are TEXT; use LEFT(col,10) or SUBSTRING for dates)."
                            if cp.conn.kind == "postgres" else
                            " SQL dialect: SQLite (timestamps are TEXT; use substr(col,1,10) for dates).")

        def calculate(expressions: list[str]) -> dict:
            """Evaluate one or MORE arithmetic expressions exactly in a single call (+ - * / ** %, round, min, max,
            abs, sqrt). Put every calculation you need for the answer in one list, e.g.
            ['93000/340', '(2050-2200)/2200*100']."""
            out = []
            for ex in expressions:
                try:
                    out.append({"expression": ex, "result": safe_eval(ex)})
                except Exception as e:  # noqa: BLE001
                    out.append({"expression": ex, "error": str(e)})
            return cp._record("calculate", {"expressions": expressions}, {"results": out})

        def get_schema_and_definitions() -> dict:
            """Table columns, metric definitions, attribution rules and KNOWN DATA GAPS (things the data cannot answer)."""
            tables = {}
            for t in ["campaigns", "daily_marketing", "people", "interactions", "registrations",
                      "registration_history", "checkins", "targets", "event", "tasks", "proposals", "settings"]:
                tables[t] = cp.conn.columns(t)
            enums = {
                "people.person_type": ["external", "internal", "staff", "test"],
                "people.first_touch_source": ["campaign", "walk_in", "internal_registration", "event_access"],
                "interactions.event_type": [r[0] for r in cp.conn.execute("SELECT DISTINCT event_type FROM interactions")],
                "registration_history.status": ["interested", "confirmed", "cancelled", "waitlisted"],
                "checkins.result": ["admitted", "denied", "pending"], "checkins.verification": ["verified", "unverified"],
                "tasks.status": ["todo", "in_progress", "blocked", "done"],
            }
            return cp._record("get_schema_and_definitions", {}, {
                "tables": tables, "enums": enums, "definitions": metrics.__doc__, "known_gaps": KNOWN_GAPS})

        def list_tasks(status: str = "", campaign: str = "", owner: str = "") -> dict:
            """List execution tasks (title, campaign, owner, due date, priority, status, source) with optional filters.
            Also reports overdue tasks relative to the as-of date."""
            df = query_df(cp.conn, "SELECT * FROM tasks ORDER BY due_date")
            if status:
                df = df[df.status == status]
            if campaign:
                df = df[df.campaign_id == cp._campaign_id(campaign)]
            if owner:
                df = df[df.owner_name.fillna("").str.contains(owner, case=False)]
            overdue = df[(df.status != "done") & (df.due_date < cp.asof)]
            return cp._record("list_tasks", {"status": status, "campaign": campaign, "owner": owner},
                              _clean({"tasks": df, "overdue_count": len(overdue)}))

        def propose_task(title: str, rationale: str, campaign: str = "", owner_name: str = "", due_date: str = "",
                         priority: str = "medium", description: str = "") -> dict:
            """Create a PENDING task proposal for the user to approve in the UI (does not create the task yet).
            priority: low|medium|high. rationale must cite the data that motivates it."""
            payload = {"title": title, "description": description, "owner_name": owner_name or None,
                       "campaign_id": cp._campaign_id(campaign) if campaign else None,
                       "due_date": cp._date(due_date) if due_date else None,
                       "priority": priority if priority in ("low", "medium", "high") else "medium"}
            pid = cp.conn.insert("INSERT INTO proposals(kind, payload, rationale, status, created_at) VALUES (?,?,?,?,?)",
                                 ("task", json.dumps(payload), rationale, "pending", now_str()), "proposal_id")
            return cp._record("propose_task", payload, {"proposal_id": pid, "status": "pending_user_approval"})

        def propose_campaign_change(campaign: str, rationale: str, new_status: str = "",
                                    new_allocated_budget_inr: float = -1) -> dict:
            """Create a PENDING proposal to change a campaign's status (active|paused|stopped|completed) and/or its
            allocated budget in INR (-1 = unchanged). User must approve in the UI."""
            cid = cp._campaign_id(campaign)
            payload = {"campaign_id": cid}
            if new_status:
                payload["status"] = new_status
            if new_allocated_budget_inr is not None and new_allocated_budget_inr >= 0:
                payload["allocated_budget_inr"] = int(new_allocated_budget_inr)
            pid = cp.conn.insert("INSERT INTO proposals(kind, payload, rationale, status, created_at) VALUES (?,?,?,?,?)",
                                 ("campaign_change", json.dumps(payload), rationale, "pending", now_str()), "proposal_id")
            return cp._record("propose_campaign_change", payload,
                              {"proposal_id": pid, "status": "pending_user_approval"})

        return [get_overview, get_campaign_metrics, get_funnel, get_trend, get_recommendations, simulate_reallocation,
                run_sql, calculate, get_schema_and_definitions, list_tasks, propose_task, propose_campaign_change]

    def system_prompt(self) -> str:
        camps = query_df(self.conn, "SELECT campaign_id, campaign_name FROM campaigns")
        return SYSTEM_PROMPT.format(asof=self.asof, phase=metrics.phase(self.conn, self.asof),
                                    campaigns=", ".join(camps.campaign_id + "=" + camps.campaign_name))


# ---------------------------------------------------------------- proposals
def apply_proposal(conn, proposal_id: int, approve: bool, actor: str = "user") -> str:
    row = conn.execute("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
    if not row or row["status"] != "pending":
        return "Proposal not pending."
    p = json.loads(row["payload"])
    if not approve:
        conn.execute("UPDATE proposals SET status='rejected', decided_at=? WHERE proposal_id=?", (now_str(), proposal_id))
        log(conn, actor, "proposal", proposal_id, "reject", row["payload"])
        return "Rejected."
    if row["kind"] == "task":
        conn.execute(
            "INSERT INTO tasks(title, description, campaign_id, owner_name, due_date, priority, status, source, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (p["title"], (p.get("description") or "") + f"\n\nWhy (AI): {row['rationale']}", p.get("campaign_id"),
             p.get("owner_name"), p.get("due_date"), p.get("priority", "medium"), "todo", "ai_copilot", now_str(), now_str()))
        msg = f"Task created: {p['title']}"
    else:
        sets, vals = [], []
        for k in ("status", "allocated_budget_inr"):
            if k in p:
                sets.append(f"{k}=?")
                vals.append(p[k])
        if sets:
            conn.execute(f"UPDATE campaigns SET {', '.join(sets)} WHERE campaign_id=?", (*vals, p["campaign_id"]))
        msg = f"Campaign {p['campaign_id']} updated: {p}"
    conn.execute("UPDATE proposals SET status='approved', decided_at=? WHERE proposal_id=?", (now_str(), proposal_id))
    log(conn, actor, "proposal", proposal_id, "approve", row["payload"])
    conn.commit()
    return msg


# ---------------------------------------------------------------- LLM call
def get_api_key() -> str | None:
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if key:
        return key
    try:
        import streamlit as st
        return st.secrets.get("GEMINI_API_KEY")
    except Exception:  # noqa: BLE001
        return None


def chat_turn(conn, asof: str, history: list, user_msg: str, api_key: str, model: str | None = None):
    """Run one user turn with automatic function calling. Returns (answer_text, new_history, trace, model_used)."""
    from google import genai
    from google.genai import types

    global _LAST_GOOD_MODEL
    cp = Copilot(conn, asof)
    # Fail fast on an overloaded model (one quick retry) and fall through to the next model instead of
    # waiting minutes in the SDK's default exponential back-off.
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(
        timeout=45_000, retry_options=types.HttpRetryOptions(attempts=1)))
    config = types.GenerateContentConfig(
        system_instruction=cp.system_prompt(), tools=cp.tools(), temperature=0.2,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(maximum_remote_calls=15))
    import time as _t
    # Cooldowns are persisted in the settings table so a server restart does not re-hit exhausted/busy models.
    row = conn.execute("SELECT value FROM settings WHERE key='model_cooldown'").fetchone()
    if row:
        for k_, v_ in json.loads(row[0]).items():
            _COOLDOWN[k_] = max(_COOLDOWN.get(k_, 0), float(v_))

    def _save_cooldown():
        conn.execute("INSERT INTO settings(key, value) VALUES ('model_cooldown', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (json.dumps({k_: v_ for k_, v_ in _COOLDOWN.items() if v_ > _t.time()}),))
        conn.commit()

    models = [m for m in [model or os.environ.get("GEMINI_MODEL"), _LAST_GOOD_MODEL] if m] + FALLBACK_MODELS
    ready = [m for m in dict.fromkeys(models) if _COOLDOWN.get(m, 0) <= _t.time()]
    last_err = None
    for m in ready or list(dict.fromkeys(models)):
        try:
            chat = client.chats.create(model=m, config=config, history=history)
            resp = chat.send_message(user_msg)
            text = resp.text or "(No text returned — try rephrasing.)"
            _LAST_GOOD_MODEL = m
            return text, chat.get_history(), cp.trace, m
        except Exception as e:  # noqa: BLE001
            last_err = e
            msg = str(e).lower()
            if "api key" in msg or "api_key_invalid" in msg or "unauthenticated" in msg:
                raise RuntimeError("The Gemini API key was rejected. Check GEMINI_API_KEY in .env.") from e
            # Anything else (overload 503, timeout 504, quota 429, model retired 404, dropped connection)
            # is model- or network-specific: try the next model.
            if _LAST_GOOD_MODEL == m:
                _LAST_GOOD_MODEL = None
            if "429" in msg or "resource_exhausted" in msg:
                hit = re.search(r"retrydelay'?:\s*'?(\d+)s", msg)
                _COOLDOWN[m] = _t.time() + (int(hit.group(1)) if hit else 3600)
            elif "404" in msg or "not found" in msg:
                _COOLDOWN[m] = _t.time() + 86400
            else:  # overload / timeout / dropped connection: pause this model for 10 minutes
                _COOLDOWN[m] = _t.time() + 600
            _save_cooldown()
            cp.trace.clear()
            continue
    raise RuntimeError("Gemini is unavailable right now (all fallback models failed; often temporary high demand "
                       f"or a network drop). Please retry in a minute. Last error: {str(last_err)[:300]}")
