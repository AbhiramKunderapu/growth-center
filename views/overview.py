import plotly.graph_objects as go
import streamlit as st

from core import metrics
from core.ui import asof, get_conn, inr, num, pct

conn = get_conn()
d = asof()
f = metrics.load_frames(conn, d)
ov = metrics.overview(conn, d, f)
proj = metrics.projection(conn, d)
a, t, at, r = ov["actuals"], ov["targets"], ov["attainment"], ov["rates"]

st.title("📊 Performance overview")
st.caption(f"As of **{d}** (end of day IST) · targets in force: **{ov['target_version']}** · phase: **{ov['phase']}**")

k = st.columns(5)
k[0].metric("Unique verified external visitors", num(a["unique_verified_external_visitors"]),
            f"{pct(at['visitors_pct'])} of {num(t['unique_external_visitors_goal'])} goal", delta_color="off",
            help="Distinct external people with an admitted + verified check-in. Walk-ins included.")
k[1].metric("Registered external people", num(a["registered_external_people"]),
            f"{pct(at['registration_pct'])} of {num(t['registration_goal'])} goal", delta_color="off")
k[2].metric("Identified external people", num(a["identified_external_people"]),
            f"{pct(at['identified_pct'])} of {num(t['identified_external_people_goal'])} goal", delta_color="off")
k[3].metric("Marketing spend", inr(a["marketing_spend_inr"]),
            f"{pct(at['budget_used_pct'])} of {inr(t['marketing_budget_inr'])} budget", delta_color="off")
k[4].metric("Cost per verified visitor", inr(r["cost_per_verified_visitor_inr"]) if r["cost_per_verified_visitor_inr"]
            else "—", f"cost / registration {inr(r['cost_per_registration_inr'])}", delta_color="off")

# ---------------- projection
with st.container(border=True):
    if proj["phase"] == "post-event":
        gap = proj["projected_visitors"] - proj["visitor_goal"]
        st.markdown(f"**Outcome:** {num(proj['projected_visitors'])} verified visitors vs goal "
                    f"{num(proj['visitor_goal'])} → **{'+' if gap >= 0 else ''}{num(gap)}**. "
                    f"Observed show-up (registered visitors ÷ confirmed): **{pct(proj['observed_show_up_rate'], 1)}**. "
                    f"Spend {inr(proj['projected_spend_inr'])} of {inr(proj['budget_inr'])}.")
    else:
        gap = proj["projected_visitors_excl_walkins"] - proj["visitor_goal"]
        status = "🟢 on track" if gap >= 0 else ("🟠 at risk" if gap > -0.1 * proj["visitor_goal"] else "🔴 off track")
        st.markdown(
            f"**Projection to event day ({status})** — at the last {proj['lookback_days']}-day run-rate of "
            f"{proj['recent_registrations_per_day']} registrations/day: **{num(proj['projected_registrations'])}** "
            f"registrations (goal {num(proj['registration_goal'])}) → **{num(proj['projected_visitors_excl_walkins'])}** "
            f"visitors excl. walk-ins (goal {num(proj['visitor_goal'])}, gap {num(gap)}). Spend projected "
            f"{inr(proj['projected_spend_inr'])} vs budget {inr(proj['budget_inr'])}.")
        st.caption("Model, not data: " + proj["method"] + " Show-up assumption editable in Data & settings.")

c1, c2 = st.columns([1, 1])
# ---------------- funnel
with c1:
    st.subheader("Growth funnel")
    fn = metrics.funnel(conn, d, f=f)
    person = fn[fn.kind == "person"]
    fig = go.Figure(go.Funnel(y=person.stage, x=person["count"], textinfo="value+percent previous",
                              marker={"color": ["#4c6ef5", "#5c7cfa", "#748ffc", "#91a7ff", "#40c057", "#2b8a3e"]}))
    fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, width="stretch")
    anon = fn[fn.kind == "anonymous"]
    st.caption("Top of funnel (anonymous platform events, not people): " +
               " → ".join(f"{s.split(' (')[0]} {num(c)}" for s, c in zip(anon.stage, anon["count"])) +
               f" · CTR {pct(r['ctr_anonymous'], 1)}")

# ---------------- trend vs goals
with c2:
    st.subheader("Cumulative progress vs goals")
    ts = metrics.timeseries(conn, d)
    fig = go.Figure()
    for col, name, color in [("identified", "Identified", "#748ffc"), ("registered", "Registered", "#4c6ef5"),
                             ("visitors", "Verified visitors", "#2b8a3e")]:
        fig.add_trace(go.Scatter(x=ts.date, y=ts[col], name=name, line=dict(color=color, width=2)))
    for val, name, color in [(t["registration_goal"], "Registration goal", "#4c6ef5"),
                             (t["unique_external_visitors_goal"], "Visitor goal", "#2b8a3e")]:
        fig.add_hline(y=val, line_dash="dot", line_color=color, annotation_text=name, annotation_position="top left")
    fig.add_vline(x="2025-03-15", line_dash="dash", line_color="#adb5bd")
    ymax = max(ts.identified.max(), t["identified_external_people_goal"], t["registration_goal"]) * 1.08
    fig.update_layout(yaxis_range=[0, ymax])
    fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", y=-0.15))
    st.plotly_chart(fig, width="stretch")
    st.caption("Grey dashed line = target revision (15 Mar). Goal lines show the target version in force on the as-of date.")

c3, c4 = st.columns([1, 1])
with c3:
    st.subheader("Spend vs budget")
    fig = go.Figure()
    fig.add_trace(go.Bar(x=ts.date, y=ts.daily_spend, name="Daily spend", marker_color="#ced4da", yaxis="y2"))
    fig.add_trace(go.Scatter(x=ts.date, y=ts.spend, name="Cumulative spend", line=dict(color="#e8590c", width=2)))
    fig.add_hline(y=t["marketing_budget_inr"], line_dash="dot", line_color="#e8590c", annotation_text="Budget")
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", y=-0.2),
                      yaxis2=dict(overlaying="y", side="right", showgrid=False))
    st.plotly_chart(fig, width="stretch")
with c4:
    st.subheader("Registration status & admissions")
    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Confirmed", num(a["confirmed_registrations"]))
    s2.metric("Cancelled", num(a["cancelled_registrations"]))
    s3.metric("Waitlisted", num(a["waitlisted_registrations"]))
    s4.metric("Still 'interested'", num(a["interested_registrations"]))
    s5, s6, s7, s8 = st.columns(4)
    s5.metric("Show-up rate", pct(r["show_up_rate_confirmed_to_visitor"]),
              help="Registered verified visitors ÷ confirmed registrations")
    s6.metric("Walk-in visitors", num(a["walk_in_visitors_unattributed"]))
    s7.metric("Denied admissions", num(a["denied_admissions_external"]))
    s8.metric("Pending / unverified", num(a["pending_unverified_admissions_external"]))
    wow = metrics.week_over_week(conn, d)
    if "note" not in wow:
        st.markdown("**Last 7 days vs prior 7 days**")
        st.dataframe(
            [{"metric": k.replace("_", " "), "last 7d": v["last_7d"], "prior 7d": v["prior_7d"],
              "change": pct(v["change_pct"])} for k, v in wow.items()], hide_index=True, width="stretch")
