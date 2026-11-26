"""Data layer: loads the provided Excel source into a database, cleaned, plus app-owned tables.

Two backends behind one small interface (`Conn`):
  * Supabase / Postgres when DATABASE_URL is set (used in the cloud so edits persist across restarts);
  * a local SQLite file otherwise (zero setup for running on a laptop).
Every statement auto-commits. SQL is written with `?` placeholders and translated for Postgres.

Source rules applied (from the dataset's own "Read me" / "Field guide" sheets):
  * Exact repeated stable IDs are import retries -> deduplicate on the stable ID.
  * Timestamps are IST (+05:30); stored as naive 'YYYY-MM-DD HH:MM:SS' IST text (compared as text).
  * A campaign that appears in activity data but not in the Campaigns sheet is added with
    source_listed = 0, so nothing is silently dropped (none in the original data).
App-owned tables (tasks, proposals, change_log, settings) are only reset when a full reset is requested.
"""
from __future__ import annotations

import os
import re
import sqlite3
import ssl
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SOURCE_XLSX = ROOT / "data" / "source" / "attendee_dataset.xlsx"
DB_PATH = Path(os.environ.get("GROWTH_DB_PATH", ROOT / "data" / "growth.db"))

# Sheet -> (table, stable id used for de-duplication)
SOURCE_SHEETS = {
    "Event": ("event", None),
    "Targets": ("targets", None),
    "Campaigns": ("campaigns", "campaign_id"),
    "Daily Marketing": ("daily_marketing", "activity_id"),
    "People": ("people", "person_id"),
    "Interest and Engagement": ("interactions", "interaction_id"),
    "Registrations": ("registrations", "registration_id"),
    "Registration History": ("registration_history", "history_id"),
    "Check-ins": ("checkins", "event_id"),
}

# ASSUMPTION (not in source): per-campaign budget allocation of the revised INR 3,00,000 plan.
ASSUMED_ALLOCATION_INR = {
    "C01": 45000, "C02": 95000, "C03": 60000, "C04": 35000,
    "C05": 20000, "C06": 15000, "C07": 20000,
}

DEFAULT_SETTINGS = {
    "assumed_show_up_rate": "0.75",     # ASSUMPTION used only for pre-event projections
    "scale_cpv_ratio": "0.8",           # cost per visitor <= 80% of blended -> scale
    "stop_cpv_ratio": "1.5",            # cost per visitor >= 150% of blended -> stop / rework
    "min_show_up_rate": "0.65",
    "venue_capacity_per_day": "2500",   # ASSUMPTION: venue capacity
}

APP_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id {pk}, title TEXT NOT NULL, description TEXT, campaign_id TEXT, owner_name TEXT, due_date TEXT,
    priority TEXT DEFAULT 'medium', status TEXT DEFAULT 'todo', source TEXT DEFAULT 'manual',
    created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id {pk}, kind TEXT NOT NULL, payload TEXT NOT NULL, rationale TEXT,
    status TEXT DEFAULT 'pending', created_at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS change_log (
    log_id {pk}, at TEXT, actor TEXT, entity TEXT, entity_id TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)
"""

# Per-table write counters. Every write bumps the counter of the table it touches, both in this process
# (instant cache invalidation) and in the `meta` table (other processes see it within 15 s). Cached data for
# a table is reused until that table changes, so editing tasks never forces a reload of the dataset.
_LOCAL_VERS: dict = {}
_LOCK = threading.Lock()
_WRITE_RE = re.compile(
    r"^\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|DROP\s+TABLE(?:\s+IF\s+EXISTS)?|"
    r"CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?|ALTER\s+TABLE|CREATE\s+INDEX(?:\s+IF\s+NOT\s+EXISTS)?\s+\w+\s+ON)"
    r"\s+\"?(\w+)", re.IGNORECASE)


def _tables_in(sql: str) -> set:
    m = _WRITE_RE.match(sql)
    return {m.group(1).lower()} if m else {"*"}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Row(tuple):
    """A result row usable as row[0], row['col'] and dict(row)."""

    def __new__(cls, values, cols):
        obj = super().__new__(cls, values)
        obj._cols = cols
        return obj

    def __getitem__(self, k):
        if isinstance(k, str):
            return super().__getitem__(self._cols.index(k))
        return super().__getitem__(k)

    def keys(self):
        return list(self._cols)


class Result:
    def __init__(self, rows, cols, lastrowid=None):
        self._rows = [Row(r, cols) for r in rows] if cols else []
        self.cols = cols or []
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


def _py(v):
    """numpy / pandas scalars -> plain Python for DB drivers."""
    if v is None:
        return None
    if isinstance(v, float) and np.isnan(v):
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else float(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if v is pd.NA or v is pd.NaT:
        return None
    return v


class Conn:
    """Minimal DB-API wrapper with identical behaviour on SQLite and Postgres (pg8000)."""

    def __init__(self, url: str | None = None, path: Path | str | None = None):
        self.url = url
        self.path = Path(path or DB_PATH)
        self.kind = "postgres" if url else "sqlite"
        self._raw = None
        self._ver_cache = (0.0, None)
        self._lock = threading.RLock()   # one shared connection, used by one thread at a time
        self._open()

    # ---------------------------------------------------------------- connection
    def _open(self):
        if self.kind == "sqlite":
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._raw = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        else:
            import pg8000.dbapi as pg
            p = parse_pg_url(self.url)
            ctx = ssl.create_default_context()
            ctx.check_hostname = False          # Supabase pooler: encrypted, like sslmode=require
            ctx.verify_mode = ssl.CERT_NONE
            try:
                self._raw = pg.connect(user=p["user"], password=p["password"], host=p["host"], port=p["port"],
                                       database=p["database"], ssl_context=ctx, timeout=60)
            except Exception as e:  # noqa: BLE001
                # never let the password reach logs or the UI
                msg = str(e).replace(p["password"], "***") if p["password"] else str(e)
                raise RuntimeError(f"Could not connect to Postgres at {p['host']}:{p['port']}: {msg[:300]}") from None
            self._raw.autocommit = True
        self._ensure_meta()

    def close(self):
        try:
            self._raw.close()
        except Exception:  # noqa: BLE001
            pass

    def _sql(self, sql: str, has_params: bool) -> str:
        if self.kind == "postgres" and has_params:
            return sql.replace("%", "%%").replace("?", "%s")
        return sql

    def _run(self, sql, params=(), many=False):
        params = tuple(_py(p) for p in params) if not many else [tuple(_py(p) for p in r) for r in params]
        with self._lock:
            return self._run_locked(sql, params, many)

    def _run_locked(self, sql, params, many):
        for attempt in (1, 2):
            try:
                cur = self._raw.cursor()
                q = self._sql(sql, bool(params))
                if many:
                    cur.executemany(q, params)
                elif params:
                    cur.execute(q, params)
                else:
                    cur.execute(q)
                cols = [d[0] for d in cur.description] if cur.description else None
                rows = cur.fetchall() if cols else []
                lastrowid = getattr(cur, "lastrowid", None) if self.kind == "sqlite" else None
                return Result(rows, cols, lastrowid)
            except Exception as e:  # noqa: BLE001
                # a dropped pooler connection: reconnect once and retry
                if attempt == 1 and self.kind == "postgres" and _is_conn_error(e):
                    self.close()
                    self._open()
                    continue
                raise

    def execute(self, sql: str, params=()) -> Result:
        res = self._run(sql, params)
        if not sql.lstrip().upper().startswith(("SELECT", "WITH", "PRAGMA", "START", "SET", "ROLLBACK")):
            self._bump(_tables_in(sql))
        return res

    def executemany(self, sql: str, rows) -> None:
        self._run(sql, rows, many=True)
        self._bump(_tables_in(sql))

    def executescript(self, script: str) -> None:
        touched = set()
        for stmt in [s.strip() for s in script.split(";") if s.strip()]:
            self._run(stmt)
            touched |= _tables_in(stmt)
        self._bump(touched)

    def insert(self, sql: str, params, pk: str) -> int:
        """INSERT returning the new row's primary key on both backends."""
        if self.kind == "postgres":
            res = self._run(sql + f" RETURNING {pk}", params)
            self._bump(_tables_in(sql))
            return int(res.fetchone()[0])
        res = self._run(sql, params)
        self._bump(_tables_in(sql))
        return int(res.lastrowid)

    def commit(self):  # statements auto-commit; kept for readability at call sites
        return None

    # ---------------------------------------------------------------- versioning (cache invalidation)
    def _ensure_meta(self):
        self._run("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v BIGINT)")
        self._run("INSERT INTO meta(k, v) VALUES ('data_version', 0) ON CONFLICT(k) DO NOTHING")

    def _bump(self, tables: set):
        tables = {t for t in tables if t != "meta"}
        if not tables:
            return
        with _LOCK:
            for t in tables:
                _LOCAL_VERS[t] = _LOCAL_VERS.get(t, 0) + 1
        keys = sorted(tables)
        self._run("INSERT INTO meta(k, v) VALUES " + ", ".join(["(?, 0)"] * len(keys)) + " ON CONFLICT(k) DO NOTHING",
                  keys)
        self._run("UPDATE meta SET v = v + 1 WHERE k IN (" + ", ".join(["?"] * len(keys)) + ")", keys)
        self._ver_cache = (0.0, None)

    def table_versions(self) -> dict:
        """{table: (local counter, persisted counter, persisted '*' counter)}; persisted part cached 15 s."""
        t, v = self._ver_cache
        if v is None or time.time() - t > 15:
            v = {r[0]: int(r[1]) for r in self._run("SELECT k, v FROM meta")}
            self._ver_cache = (time.time(), v)
        star = (_LOCAL_VERS.get("*", 0), v.get("*", 0))
        return {k: (_LOCAL_VERS.get(k, 0), v.get(k, 0)) + star for k in set(v) | set(_LOCAL_VERS)} | {"__star__": star}

    def version_of(self, table: str) -> tuple:
        vers = self.table_versions()
        return vers.get(table, (0, 0) + vers["__star__"])

    # ---------------------------------------------------------------- introspection / dataframes
    def tables(self) -> set[str]:
        if self.kind == "sqlite":
            return {r[0] for r in self._run("SELECT name FROM sqlite_master WHERE type='table'")}
        return {r[0] for r in self._run(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}

    def columns(self, table: str) -> list[str]:
        if self.kind == "sqlite":
            return [r[1] for r in self._run(f"PRAGMA table_info({table})")]
        return [r[0] for r in self._run(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = ? ORDER BY ordinal_position", (table,))]

    def df(self, sql: str, params=()) -> pd.DataFrame:
        res = self._run(sql, params)
        return pd.DataFrame([tuple(r) for r in res.fetchall()], columns=res.cols)

    def multi_df(self, queries: dict) -> dict:
        """Run several SELECTs; on Postgres in ONE round trip (each result as a JSON array)."""
        if self.kind == "sqlite" or len(queries) == 1:
            return {name: self.df(sql) for name, sql in queries.items()}
        parts = ", ".join(f"'{name}', (SELECT coalesce(json_agg(x), '[]'::json) FROM ({sql}) x)"
                          for name, sql in queries.items())
        obj = self._run(f"SELECT json_build_object({parts})").fetchone()[0]
        if isinstance(obj, str):
            import json
            obj = json.loads(obj)
        out = {}
        for name, sql in queries.items():
            rows = obj.get(name) or []
            out[name] = pd.DataFrame(rows) if rows else self.df(f"SELECT * FROM ({sql}) x LIMIT 0")
        return out

    def readonly_df(self, sql: str, timeout_ms: int = 8000) -> pd.DataFrame:
        """Run model-written SQL with no ability to modify data."""
        if self.kind == "sqlite":
            ro = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
            try:
                cur = ro.execute(sql)
                cols = [d[0] for d in cur.description] if cur.description else []
                return pd.DataFrame(cur.fetchall(), columns=cols)
            finally:
                ro.close()
        with self._lock:   # keep the whole read-only transaction on this connection uninterrupted
            self._run("START TRANSACTION READ ONLY")
            try:
                self._run(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
                res = self._run(sql)
                return pd.DataFrame([tuple(r) for r in res.fetchall()], columns=res.cols)
            finally:
                self._run("ROLLBACK")

    def write_df(self, table: str, df: pd.DataFrame, chunk: int = 1500) -> None:
        """Replace `table` with the contents of df (types inferred), using multi-row INSERTs."""
        pg = self.kind == "postgres"
        coldefs = []
        for c in df.columns:
            k = df[c].dtype.kind
            if k in "iu":
                t = "BIGINT" if pg else "INTEGER"
            elif k == "f":
                t = "DOUBLE PRECISION" if pg else "REAL"
            elif k == "b":
                t = "BOOLEAN" if pg else "INTEGER"
            else:
                t = 'TEXT COLLATE "C"' if pg else "TEXT"   # byte-order text compare, like SQLite
            coldefs.append(f'"{c}" {t}')
        self._run(f'DROP TABLE IF EXISTS "{table}"')
        self._run(f'CREATE TABLE "{table}" ({", ".join(coldefs)})')
        cols = ", ".join(f'"{c}"' for c in df.columns)
        rows = [tuple(_py(v) for v in r) for r in df.astype(object).itertuples(index=False, name=None)]
        ph = "(" + ", ".join(["?"] * len(df.columns)) + ")"
        for i in range(0, len(rows), chunk):
            part = rows[i:i + chunk]
            flat = [v for r in part for v in r]
            self._run(f'INSERT INTO "{table}" ({cols}) VALUES ' + ", ".join([ph] * len(part)), flat)
        self._bump({table.lower()})


def parse_pg_url(url: str) -> dict:
    """Parse postgresql://user:password@host:port/db even when the password contains @ : / % , ! # ? etc.
    The password is everything between the first ':' after the user and the LAST '@'."""
    rest = url.split("://", 1)[1] if "://" in url else url
    creds, _, hostpart = rest.rpartition("@")
    user, _, password = creds.partition(":")
    hostport, _, db = hostpart.partition("/")
    db = db.split("?", 1)[0] or "postgres"
    host, _, port = hostport.partition(":")
    try:
        password = unquote(password) if "%" in password and _looks_encoded(password) else password
    except Exception:  # noqa: BLE001
        pass
    return {"user": unquote(user), "password": password, "host": host,
            "port": int(port) if port.isdigit() else 5432, "database": db}


def _looks_encoded(s: str) -> bool:
    import re
    return all(re.fullmatch(r"%[0-9A-Fa-f]{2}", m) for m in re.findall(r"%..", s)) and bool(re.search(r"%[0-9A-Fa-f]{2}", s))


def _is_conn_error(e: Exception) -> bool:
    name = type(e).__name__.lower()
    msg = str(e).lower()
    return ("interfaceerror" in name or isinstance(e, (OSError, ConnectionError))
            or "network" in msg or "connection" in msg or "closed" in msg or "eof" in msg)


def database_url() -> str | None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        try:
            import streamlit as st
            url = st.secrets.get("DATABASE_URL")
        except Exception:  # noqa: BLE001
            url = None
    return url or None


def connect(path: Path | str | None = None) -> Conn:
    """Postgres if DATABASE_URL is set (and no explicit local path is given), else SQLite."""
    url = None if path else database_url()
    return Conn(url=url, path=path)


def _fmt_dates(df: pd.DataFrame) -> pd.DataFrame:
    for c in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            df[c] = df[c].dt.strftime("%Y-%m-%d %H:%M:%S")
    return df


def load_source(conn: Conn, xlsx: Path = SOURCE_XLSX) -> dict:
    """(Re)load all source tables from Excel. Returns a cleaning report."""
    sheets = pd.read_excel(xlsx, sheet_name=None)
    report = {}
    for sheet, (table, sid) in SOURCE_SHEETS.items():
        df = sheets[sheet].copy()
        before = len(df)
        if sid:
            df = df.drop_duplicates(subset=[sid], keep="first")
        report[table] = {"rows_raw": before, "rows_clean": len(df), "duplicates_removed": before - len(df)}
        df = _fmt_dates(df)
        if table == "daily_marketing":
            df["activity_date"] = df["activity_date"].str.slice(0, 10)
        if table == "campaigns":
            df["source_listed"] = 1
            df["status"] = "active"
            df["allocated_budget_inr"] = df["campaign_id"].map(ASSUMED_ALLOCATION_INR).astype("float64")
            df["notes"] = None
        conn.write_df(table, df)

    # Campaigns referenced in activity but missing from the Campaigns sheet.
    missing = conn.execute(
        """SELECT campaign_id, MIN(campaign_name) AS campaign_name, MIN(owner_name) AS owner_name,
                  MIN(owner_id) AS owner_id, MIN(activity_date) AS s
           FROM daily_marketing WHERE campaign_id NOT IN (SELECT campaign_id FROM campaigns)
           GROUP BY campaign_id""").fetchall()
    for m in missing:
        conn.execute(
            """INSERT INTO campaigns (campaign_name, channel, target_audience, objective, owner_name, created_at,
               planned_start_at, planned_end_at, campaign_id, owner_id, source_listed, status, allocated_budget_inr)
               VALUES (?,?,?,?,?,?,?,?,?,?,0,'active',NULL)""",
            (m["campaign_name"], "community", "Not described in source (campaign missing from Campaigns sheet)",
             "Not described in source", m["owner_name"], None, m["s"] + " 09:00:00", "2025-04-13 20:00:00",
             m["campaign_id"], m["owner_id"]))
    report["campaigns_added_from_activity"] = [m["campaign_id"] for m in missing]

    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS ix_dm ON daily_marketing(campaign_id, activity_date)",
        "CREATE INDEX IF NOT EXISTS ix_people ON people(person_id)",
        "CREATE INDEX IF NOT EXISTS ix_int ON interactions(person_id, event_type, occurred_at)",
        "CREATE INDEX IF NOT EXISTS ix_reg ON registrations(person_id)",
        "CREATE INDEX IF NOT EXISTS ix_rh ON registration_history(registration_id, effective_at)",
        "CREATE INDEX IF NOT EXISTS ix_chk ON checkins(person_id, occurred_at)",
    ]:
        conn.execute(idx_sql)
    return report


def init_app_tables(conn: Conn, reset: bool = False) -> None:
    if reset:
        for t in ("tasks", "proposals", "change_log", "settings"):
            conn.execute(f"DROP TABLE IF EXISTS {t}")
    pk = "BIGSERIAL PRIMARY KEY" if conn.kind == "postgres" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.executescript(APP_SCHEMA.format(pk=pk))
    items = list(DEFAULT_SETTINGS.items())
    conn.execute("INSERT INTO settings(key, value) VALUES " + ", ".join(["(?,?)"] * len(items)) +
                 " ON CONFLICT(key) DO NOTHING", [x for kv in items for x in kv])


def seed_tasks(conn: Conn) -> None:
    """Starter tasks so the execution board is not empty (clearly marked as seed data)."""
    if conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]:
        return
    seed = [
        ("Brief ambassadors on final-week referral push", "C01", "Meera Iyer", "2025-04-05", "high", "done"),
        ("Cap Paid Social daily spend at INR 1,000 pending CPA review", "C02", "Arjun Verma", "2025-03-20", "high", "in_progress"),
        ("Collect group RSVPs from 10 more college clubs", "C04", "Meera Iyer", "2025-04-02", "medium", "todo"),
        ("Send reminder SMS to confirmed registrants 48h before event", None, "Dev Malhotra", "2025-04-10", "high", "todo"),
        ("Audit creator spend posted after the event (C03)", "C03", "Nisha Rao", "2025-04-20", "medium", "todo"),
        ("Follow up registrants still in interested status", None, "Dev Malhotra", "2025-04-09", "medium", "todo"),
    ]
    for title, cid, owner, due, pri, status in seed:
        conn.execute(
            "INSERT INTO tasks(title, description, campaign_id, owner_name, due_date, priority, status, source, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (title, "Seed task (example)", cid, owner, due, pri, status, "seed", now_str(), now_str()))


def ensure_db(conn: Conn | None = None) -> Conn:
    conn = conn or connect()
    if "checkins" not in conn.tables():
        load_source(conn)
    init_app_tables(conn)
    seed_tasks(conn)
    return conn


def reset_all(conn: Conn, keep_tasks: bool = False) -> dict:
    report = load_source(conn)
    if not keep_tasks:
        init_app_tables(conn, reset=True)
        seed_tasks(conn)
    log(conn, "system", "dataset", "all", "reset", "Reloaded original source data")
    return report


def log(conn, actor, entity, entity_id, action, detail=""):
    conn.execute(
        "INSERT INTO change_log(at, actor, entity, entity_id, action, detail) VALUES (?,?,?,?,?,?)",
        (now_str(), actor, entity, str(entity_id), action, detail))


def get_settings(conn) -> dict:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}


def set_setting(conn, key, value, actor="user"):
    conn.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, str(value)))
    log(conn, actor, "setting", key, "update", str(value))


def query_df(conn, sql: str, params=()) -> pd.DataFrame:
    return conn.df(sql, params)
