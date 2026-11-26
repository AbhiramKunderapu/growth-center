import streamlit as st

from core import db, decisions
from core.ui import DECISION_COLORS, asof, get_conn, inr, num, pct

conn = get_conn()
d = asof()
s = db.get_settings(conn)

st.title("🎯 Decide: scale, change or stop")
st.caption(f"As of **{d}**. Recommendations are rule-based and recompute from live data and the thresholds below.")

with st.expander("Decision thresholds (editable)", expanded=False):
    c = st.columns(4)
    scale = c[0].number_input("SCALE if CPV ≤ × blended", 0.1, 2.0, float(s["scale_cpv_ratio"]), 0.05)
    stop = c[1].number_input("STOP if CPV ≥ × blended", 1.0, 5.0, float(s["stop_cpv_ratio"]), 0.1)
    msu = c[2].number_input("Min show-up rate", 0.0, 1.0, float(s["min_show_up_rate"]), 0.05)
    asu = c[3].number_input("Assumed show-up (pre-event)", 0.1, 1.0, float(s["assumed_show_up_rate"]), 0.05)
    if st.button("Save thresholds"):
        for k, v in [("scale_cpv_ratio", scale), ("stop_cpv_ratio", stop), ("min_show_up_rate", msu),
                     ("assumed_show_up_rate", asu)]:
            db.set_setting(conn, k, v)
        st.success("Saved. Recommendations updated.")
        st.rerun()

rec = decisions.recommendations(conn, d)
st.markdown(f"**Efficiency basis:** {rec.eff_basis.iloc[0]} · blended **{inr(rec.blended_cpv.iloc[0])}** per visitor")

for _, r in rec.sort_values("cpv_vs_blended").iterrows():
    color = DECISION_COLORS.get(r.recommendation, "#6e7781")
    with st.container(border=True):
        a, b, c, e = st.columns([2.2, 1.2, 4, 1.4])
        a.markdown(f"**{r.campaign_name}** `{r.campaign_id}`  \nstatus: {r.status}")
        b.markdown(f"<span style='background:{color};color:white;padding:3px 10px;border-radius:12px;"
                   f"font-weight:600'>{r.recommendation}</span>", unsafe_allow_html=True)
        c.markdown(f"{r.reasoning}  \nSpend {inr(r.spend_inr)} · {num(r.verified_visitors)} visitors · "
                   f"reg. rate {pct(r.registration_rate)}")
        if r.recommendation in ("SCALE", "CHANGE", "STOP / REWORK") and e.button("➕ Task", key=f"t_{r.campaign_id}"):
            verb = {"SCALE": "Scale", "CHANGE": "Fix funnel for", "STOP / REWORK": "Pause / rework"}[r.recommendation]
            owner = conn.execute("SELECT owner_name FROM campaigns WHERE campaign_id=?", (r.campaign_id,)).fetchone()[0]
            conn.execute(
                "INSERT INTO tasks(title, description, campaign_id, owner_name, due_date, priority, status, source,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (f"{verb} {r.campaign_name}", f"From decision engine on {d}: {r.reasoning}", r.campaign_id, owner, None,
                 "high", "todo", "decision_engine", db.now_str(), db.now_str()))
            conn.commit()
            db.log(conn, "user", "task", r.campaign_id, "create_from_recommendation", r.recommendation)
            st.toast(f"Task created for {r.campaign_name}")

st.divider()
st.subheader("💸 Budget reallocation what-if")
names = dict(zip(rec.campaign_name, rec.campaign_id))
c1, c2, c3 = st.columns([1, 2, 2])
amt = c1.number_input("Amount to move (₹)", 0, 300000, 30000, 5000)
default_from = [n for n, r in zip(rec.campaign_name, rec.recommendation) if r == "STOP / REWORK"]
default_to = [n for n, r in zip(rec.campaign_name, rec.recommendation) if r == "SCALE"]
frm = c2.multiselect("From", list(names), default=default_from)
to = c3.multiselect("To", list(names), default=default_to)
if amt and frm and to:
    sc = decisions.reallocation_scenario(conn, d, amt, [names[x] for x in frm], [names[x] for x in to])
    k = st.columns(3)
    k[0].metric("Visitors lost at source", f"-{num(sc['visitors_lost_from_sources'])}")
    k[1].metric("Visitors gained at target", f"+{num(sc['visitors_gained_in_targets'])}")
    k[2].metric("Net change", f"{sc['net_visitor_change']:+,}")
    for a_ in sc["assumptions"]:
        st.caption("• " + a_)
