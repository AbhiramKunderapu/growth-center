import io
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from core import db
from core.copilot import KNOWN_GAPS
from core.ui import get_conn

conn = get_conn()
st.title("🧾 Data & settings")

t1, t2, t3, t4 = st.tabs(["Targets", "Load / reset data", "Data quality & definitions", "Browse tables"])

with t1:
    st.caption("Dated target versions. The version in force on the as-of date drives every attainment figure.")
    tg = db.query_df(conn, "SELECT * FROM targets ORDER BY effective_at")
    te = st.data_editor(tg, num_rows="dynamic", hide_index=True, width="stretch", key="tg_editor")
    if st.button("💾 Save targets", type="primary"):
        te = te.dropna(subset=["effective_at"])
        conn.write_df("targets", te)
        db.log(conn, "user", "targets", "all", "update", te.to_json(orient="records"))
        st.success("Targets saved."); st.rerun()

with t2:
    st.markdown("**Replace the source data** with an edited workbook in the same format as the provided "
                "*Attendee Dataset.xlsx* (same sheet names and columns). Tasks and settings are kept.")
    up = st.file_uploader("Upload .xlsx", type=["xlsx"])
    if up and st.button("Load uploaded workbook", type="primary"):
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            tmp.write(up.getvalue())
        try:
            rep = db.load_source(conn, Path(tmp.name))
            db.log(conn, "user", "dataset", up.name, "upload", str(rep))
            st.success("Loaded. Cleaning report below."); st.json(rep)
        except Exception as e:  # noqa: BLE001
            st.error(f"Could not load workbook: {e}. Reloading original data to keep the app consistent.")
            db.load_source(conn)
    st.divider()
    c1, c2 = st.columns(2)
    if c1.button("↩️ Reset to ORIGINAL provided data (keep tasks)"):
        st.json(db.reset_all(conn, keep_tasks=True)); st.success("Original data restored.")
    if c2.button("🧨 Full reset (data + tasks + proposals + settings)"):
        st.json(db.reset_all(conn, keep_tasks=False)); st.success("Everything reset.")
    st.divider()
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for t in ["event", "targets", "campaigns", "daily_marketing", "people", "interactions", "registrations",
                  "registration_history", "checkins", "tasks", "change_log"]:
            db.query_df(conn, f"SELECT * FROM {t}").to_excel(xw, sheet_name=t[:31], index=False)
    st.download_button("⬇️ Download current data (.xlsx)", buf.getvalue(), "growth_center_current_data.xlsx")

with t3:
    st.subheader("Cleaning applied to the source")
    st.markdown("""
- Import-retry duplicates removed on stable IDs: **2** daily-marketing rows, **4** registration-history versions,
  **20** check-in records (original data).
- Only **external** people count toward targets (internal / staff / test excluded).
- A visitor = distinct person with an **admitted + verified** check-in; denied and pending/unverified records are excluded;
  multiple admissions (both days, re-entry) count once.
- Registration status = latest history version at or before the as-of date.
- Anonymous platform counts are kept separate from person-level conversions.
- Spend is net of vendor credits (negative rows).
""")
    st.subheader("What the data cannot tell you")
    for g in KNOWN_GAPS:
        st.markdown(f"- {g}")
    st.subheader("Assumptions in the app (editable)")
    s = db.get_settings(conn)
    c = st.columns(2)
    cap = c[0].number_input("Venue capacity per day (assumption)", 0, 100000, int(float(s["venue_capacity_per_day"])), 100)
    asu = c[1].number_input("Assumed show-up rate for pre-event projections", 0.1, 1.0,
                            float(s["assumed_show_up_rate"]), 0.01)
    if st.button("Save assumptions"):
        db.set_setting(conn, "venue_capacity_per_day", cap)
        db.set_setting(conn, "assumed_show_up_rate", asu)
        st.success("Saved.")
    st.caption("Per-campaign budget allocations are also an assumption. Edit them in Campaigns & tasks.")

with t4:
    tbl = st.selectbox("Table", ["campaigns", "daily_marketing", "people", "interactions", "registrations",
                                 "registration_history", "checkins", "targets", "event", "proposals", "settings"])
    df = db.query_df(conn, f"SELECT * FROM {tbl}")
    st.caption(f"{len(df):,} rows")
    st.dataframe(df, hide_index=True, width="stretch", height=480)
