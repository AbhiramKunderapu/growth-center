import json

import pandas as pd
import streamlit as st

from core import db
from core.copilot import apply_proposal
from core.ui import asof, get_conn, inr

conn = get_conn()
d = asof()
st.title("🗂️ Campaigns & tasks")
st.caption("Edits are saved to the database immediately on Save and every dashboard and the AI copilot use them.")

camps = db.query_df(conn, "SELECT campaign_id, campaign_name, channel, owner_name, status, allocated_budget_inr, notes,"
                          " planned_start_at, planned_end_at FROM campaigns ORDER BY campaign_id")
owners = sorted(set(camps.owner_name.dropna()) | set(db.query_df(conn, "SELECT DISTINCT owner_name FROM tasks").owner_name.dropna()))

# ---------------- pending AI proposals
props = db.query_df(conn, "SELECT * FROM proposals WHERE status='pending' ORDER BY proposal_id")
if len(props):
    st.subheader(f"🤖 Pending AI proposals ({len(props)})")
    for _, p in props.iterrows():
        with st.container(border=True):
            pl = json.loads(p.payload)
            st.markdown(f"**#{p.proposal_id} · {p.kind.replace('_', ' ')}** — `{pl}`  \n_Why:_ {p.rationale}")
            a, b, _ = st.columns([1, 1, 6])
            if a.button("Approve", key=f"ap{p.proposal_id}", type="primary"):
                st.toast(apply_proposal(conn, int(p.proposal_id), True)); st.rerun()
            if b.button("Reject", key=f"rj{p.proposal_id}"):
                apply_proposal(conn, int(p.proposal_id), False); st.rerun()

tab1, tab2, tab3, tab4 = st.tabs(["✅ Tasks", "📣 Campaigns", "➕ Log daily activity", "🕘 Change log"])

with tab1:
    tasks = db.query_df(conn, "SELECT task_id, title, campaign_id, owner_name, due_date, priority, status, source,"
                              " description FROM tasks ORDER BY CASE status WHEN 'done' THEN 1 ELSE 0 END, due_date")
    tasks["due_date"] = pd.to_datetime(tasks.due_date, errors="coerce").dt.date
    open_ = tasks[tasks.status != "done"]
    overdue = open_[open_.due_date.notna() & (open_.due_date < pd.to_datetime(d).date())]
    k = st.columns(4)
    k[0].metric("Open tasks", len(open_))
    k[1].metric("Overdue (vs as-of date)", len(overdue))
    k[2].metric("High priority open", int((open_.priority == "high").sum()))
    k[3].metric("Created by AI / engine", int(tasks.source.isin(["ai_copilot", "decision_engine"]).sum()))
    fc = st.columns(3)
    f_status = fc[0].multiselect("Status", ["todo", "in_progress", "blocked", "done"], default=[])
    f_camp = fc[1].multiselect("Campaign", camps.campaign_id.tolist())
    f_owner = fc[2].multiselect("Owner", owners)
    view = tasks.copy()
    if f_status: view = view[view.status.isin(f_status)]
    if f_camp: view = view[view.campaign_id.isin(f_camp)]
    if f_owner: view = view[view.owner_name.isin(f_owner)]
    edited = st.data_editor(
        view, key="task_editor", num_rows="dynamic", hide_index=True, width="stretch",
        column_config={
            "task_id": st.column_config.NumberColumn("ID", disabled=True),
            "title": st.column_config.TextColumn("Task", required=True, width="large"),
            "campaign_id": st.column_config.SelectboxColumn("Campaign", options=camps.campaign_id.tolist()),
            "owner_name": st.column_config.SelectboxColumn("Owner", options=owners),
            "due_date": st.column_config.DateColumn("Due"),
            "priority": st.column_config.SelectboxColumn("Priority", options=["low", "medium", "high"], default="medium"),
            "status": st.column_config.SelectboxColumn("Status", options=["todo", "in_progress", "blocked", "done"],
                                                       default="todo"),
            "source": st.column_config.TextColumn("Source", disabled=True),
            "description": st.column_config.TextColumn("Notes", width="medium"),
        })
    if st.button("💾 Save tasks", type="primary"):
        before = set(view.task_id.dropna().astype(int))
        after = set(edited.task_id.dropna().astype(int))
        for tid in before - after:
            conn.execute("DELETE FROM tasks WHERE task_id=?", (tid,))
            db.log(conn, "user", "task", tid, "delete")
        for _, r in edited.iterrows():
            due = None if pd.isna(r.due_date) else str(r.due_date)
            vals = (r.title, r.campaign_id if pd.notna(r.campaign_id) else None,
                    r.owner_name if pd.notna(r.owner_name) else None, due, r.priority or "medium", r.status or "todo",
                    r.description if pd.notna(r.description) else None)
            if pd.isna(r.task_id):
                if not r.title or pd.isna(r.title):
                    continue
                new_id = conn.insert("INSERT INTO tasks(title, campaign_id, owner_name, due_date, priority, status, description,"
                                     " source, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'manual',?,?)",
                                     (*vals, db.now_str(), db.now_str()), "task_id")
                db.log(conn, "user", "task", new_id, "create", r.title)
            else:
                old = view[view.task_id == r.task_id].iloc[0]
                if any(str(old[c]) != str(r[c]) for c in ["title", "campaign_id", "owner_name", "due_date", "priority",
                                                          "status", "description"]):
                    conn.execute("UPDATE tasks SET title=?, campaign_id=?, owner_name=?, due_date=?, priority=?, status=?,"
                                 " description=?, updated_at=? WHERE task_id=?", (*vals, db.now_str(), int(r.task_id)))
                    db.log(conn, "user", "task", int(r.task_id), "update", f"status={r.status}")
        conn.commit()
        st.success("Tasks saved.")
        st.rerun()

with tab2:
    st.caption("Status and allocated budget drive the decision engine and copilot. "
               "Allocations are an assumption (the source only gives the total budget).")
    ce = st.data_editor(
        camps, key="camp_editor", hide_index=True, width="stretch",
        disabled=["campaign_id", "channel", "planned_start_at", "planned_end_at"],
        column_config={
            "status": st.column_config.SelectboxColumn("Status", options=["active", "paused", "stopped", "completed"]),
            "allocated_budget_inr": st.column_config.NumberColumn("Allocated ₹ (assumption)", min_value=0, step=1000),
            "owner_name": st.column_config.TextColumn("Owner"),
        })
    tot_alloc = ce.allocated_budget_inr.fillna(0).sum()
    budget = conn.execute("SELECT marketing_budget_inr FROM targets WHERE effective_at <= ? ORDER BY effective_at DESC LIMIT 1",
                          (f"{d} 23:59:59",)).fetchone()
    st.caption(f"Total allocated {inr(tot_alloc)} vs approved budget {inr(budget[0] if budget else None)}")
    if st.button("💾 Save campaigns", type="primary"):
        for _, r in ce.iterrows():
            old = camps[camps.campaign_id == r.campaign_id].iloc[0]
            changes = {c: r[c] for c in ["campaign_name", "owner_name", "status", "allocated_budget_inr", "notes"]
                       if str(old[c]) != str(r[c])}
            if changes:
                conn.execute("UPDATE campaigns SET campaign_name=?, owner_name=?, status=?, allocated_budget_inr=?, notes=?"
                             " WHERE campaign_id=?", (r.campaign_name, r.owner_name, r.status,
                                                      None if pd.isna(r.allocated_budget_inr) else int(r.allocated_budget_inr),
                                                      r.notes if pd.notna(r.notes) else None, r.campaign_id))
                db.log(conn, "user", "campaign", r.campaign_id, "update", str(changes))
        conn.commit()
        st.success("Campaigns saved.")
        st.rerun()
    with st.expander("➕ Add a new campaign"):
        with st.form("new_campaign"):
            c = st.columns(3)
            nid = c[0].text_input("Campaign ID", value=f"C{len(camps) + 1:02d}")
            nname = c[1].text_input("Name")
            nch = c[2].text_input("Channel", value="new_channel")
            c = st.columns(3)
            nowner = c[0].text_input("Owner")
            nbud = c[1].number_input("Allocated ₹", 0, 500000, 10000, 1000)
            nstart = c[2].date_input("Planned start", value=pd.to_datetime(d).date())
            if st.form_submit_button("Create campaign") and nname:
                conn.execute("INSERT INTO campaigns(campaign_id, campaign_name, channel, owner_name, status, allocated_budget_inr,"
                             " planned_start_at, planned_end_at, created_at, source_listed, target_audience, objective)"
                             " VALUES (?,?,?,?, 'active', ?, ?, '2025-04-13 20:00:00', ?, 0, 'User-defined', 'User-defined')",
                             (nid, nname, nch, nowner, nbud, f"{nstart} 09:00:00", db.now_str()))
                db.log(conn, "user", "campaign", nid, "create", nname)
                conn.commit()
                st.success(f"Campaign {nid} created."); st.rerun()

with tab3:
    st.caption("Post a day's platform numbers and spend for a campaign (one row per campaign per day; re-posting the same "
               "day overwrites it). Dashboards update instantly.")
    with st.form("daily"):
        c = st.columns(4)
        cid = c[0].selectbox("Campaign", camps.campaign_id.tolist(),
                             format_func=lambda x: f"{x} · {camps.set_index('campaign_id').campaign_name[x]}")
        day = c[1].date_input("Activity date", value=pd.to_datetime(d).date())
        spend = c[2].number_input("Net spend ₹ (negative = credit)", -100000, 500000, 0, 100)
        imp = c[3].number_input("Impressions", 0, 10_000_000, 0, 100)
        c = st.columns(4)
        clicks = c[0].number_input("Clicks", 0, 1_000_000, 0, 10)
        reach = c[1].number_input("Reported reach", 0, 10_000_000, 0, 100)
        sess = c[2].number_input("Landing sessions", 0, 1_000_000, 0, 10)
        starts = c[3].number_input("Registration starts", 0, 100_000, 0, 1)
        if st.form_submit_button("Save daily activity", type="primary"):
            aid = f"AD-{cid}-{day.strftime('%m%d')}"
            row = camps.set_index("campaign_id").loc[cid]
            owner_id = conn.execute("SELECT owner_id FROM campaigns WHERE campaign_id=?", (cid,)).fetchone()[0]
            conn.execute("DELETE FROM daily_marketing WHERE activity_id=?", (aid,))
            conn.execute("INSERT INTO daily_marketing(campaign_name, owner_name, activity_date, impressions, clicks, reported_reach,"
                         " landing_page_sessions, registration_starts, marketing_spend_inr, platform, activity_id, campaign_id,"
                         " owner_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (row.campaign_name, row.owner_name, str(day), imp, clicks, reach, sess, starts, spend,
                          "manual entry (Growth Center)", aid, cid, owner_id))
            db.log(conn, "user", "daily_marketing", aid, "upsert", f"spend={spend}")
            conn.commit()
            st.success(f"Saved {aid}.")
    recent = db.query_df(conn, "SELECT activity_id, campaign_name, activity_date, impressions, clicks, landing_page_sessions,"
                               " registration_starts, marketing_spend_inr, platform FROM daily_marketing"
                               " ORDER BY activity_date DESC, campaign_id LIMIT 30")
    st.dataframe(recent, hide_index=True, width="stretch")

with tab4:
    st.dataframe(db.query_df(conn, "SELECT * FROM change_log ORDER BY log_id DESC LIMIT 200"),
                 hide_index=True, width="stretch")
