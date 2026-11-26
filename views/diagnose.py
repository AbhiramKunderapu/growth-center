import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from core import metrics
from core.ui import asof, get_conn, inr, num, pct

conn = get_conn()
d = asof()
f = metrics.load_frames(conn, d)
df = metrics.campaign_table(conn, d, f)
camp = df[df.campaign_id != metrics.UNATTRIBUTED].copy()

st.title("🔍 Diagnose campaign performance")
st.caption(f"As of **{d}**. Attribution = recorded registration source (single-touch). "
           "Association, not proof of incremental impact.")

# ---------------- leaderboard
show = camp[["campaign_id", "campaign_name", "owner_name", "status", "spend_inr", "identified_people", "registrations",
             "confirmed", "verified_visitors", "registration_rate", "confirm_rate", "show_up_rate", "opt_out_rate",
             "cost_per_registration_inr", "cost_per_visitor_inr", "visitor_share", "spend_share"]].copy()
un = df[df.campaign_id == metrics.UNATTRIBUTED].iloc[0]
st.dataframe(
    show.sort_values("cost_per_visitor_inr", na_position="last"), hide_index=True, width="stretch",
    column_config={
        "campaign_id": "ID", "campaign_name": "Campaign", "owner_name": "Owner",
        "spend_inr": st.column_config.NumberColumn("Spend ₹", format="%d"),
        "identified_people": "Identified", "registrations": "Registered", "confirmed": "Confirmed",
        "verified_visitors": "Visitors",
        "registration_rate": st.column_config.ProgressColumn("Reg. rate", format="percent", min_value=0, max_value=1),
        "confirm_rate": st.column_config.NumberColumn("Confirm %", format="percent"),
        "show_up_rate": st.column_config.ProgressColumn("Show-up", format="percent", min_value=0, max_value=1),
        "opt_out_rate": st.column_config.NumberColumn("Opt-out %", format="percent"),
        "cost_per_registration_inr": st.column_config.NumberColumn("₹ / reg", format="%.0f"),
        "cost_per_visitor_inr": st.column_config.NumberColumn("₹ / visitor", format="%.0f"),
        "visitor_share": st.column_config.NumberColumn("Visitor share", format="percent"),
        "spend_share": st.column_config.NumberColumn("Spend share", format="percent"),
    })
st.caption(f"Plus **{num(un.verified_visitors)} unattributed walk-in visitors** "
           "(no campaign; acquisition cost unknown, not zero).")

c1, c2 = st.columns(2)
with c1:
    st.subheader("Spend share vs visitor share")
    m = camp.melt(id_vars="campaign_name", value_vars=["spend_share", "visitor_share"], var_name="share", value_name="v")
    m["share"] = m["share"].map({"spend_share": "Share of spend", "visitor_share": "Share of visitors"})
    fig = px.bar(m, x="campaign_name", y="v", color="share", barmode="group",
                 color_discrete_map={"Share of spend": "#e8590c", "Share of visitors": "#2b8a3e"})
    fig.update_layout(height=340, yaxis_tickformat=".0%", xaxis_title=None, yaxis_title=None,
                      legend=dict(orientation="h", y=-0.25, title=None), margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, width="stretch")
    st.caption("A campaign whose orange bar is taller than its green bar buys visitors more expensively than average.")
with c2:
    has_vis = camp.verified_visitors.sum() > 0
    st.subheader("Efficiency map" + ("" if has_vis else " (pre-event: cost per confirmed)"))
    y = "cost_per_visitor_inr" if has_vis else "cost_per_confirmed_inr"
    x = "show_up_rate" if has_vis else "registration_rate"
    fig = px.scatter(camp, x=x, y=y, size=("verified_visitors" if has_vis else "confirmed"), text="campaign_name",
                     color="channel", size_max=45)
    fig.update_traces(textposition="top center")
    fig.update_layout(height=340, xaxis_tickformat=".0%", showlegend=False, margin=dict(l=10, r=10, t=10, b=10),
                      yaxis_title="₹ per visitor" if has_vis else "₹ per confirmed reg.",
                      xaxis_title="Show-up rate" if has_vis else "Registration rate")
    st.plotly_chart(fig, width="stretch")
    st.caption("Bottom-right = cheap and reliable (scale). Top-left = expensive and leaky (fix or stop).")

# ---------------- bottlenecks
st.subheader("Bottlenecks — weakest funnel stage per campaign vs portfolio")
bn = metrics.bottlenecks(conn, d, f)
if bn:
    bdf = pd.DataFrame(bn)
    bdf["stage"] = bdf.weakest_stage.str.replace("_", " ")
    bdf["gap"] = bdf.relative_gap.map(lambda v: f"{v:+.0%}")
    bdf["flag"] = bdf.relative_gap.map(lambda v: "🔴" if v < -0.15 else ("🟠" if v < -0.05 else "🟢"))
    st.dataframe(bdf[["flag", "campaign_name", "stage", "campaign_rate", "blended_rate", "gap"]], hide_index=True,
                 width="stretch",
                 column_config={"campaign_rate": st.column_config.NumberColumn("Campaign", format="percent"),
                                "blended_rate": st.column_config.NumberColumn("Portfolio", format="percent")})

# ---------------- drilldown
st.divider()
st.subheader("Campaign drill-down")
opts = dict(zip(camp.campaign_name, camp.campaign_id))
name = st.selectbox("Campaign", list(opts))
cid = opts[name]
row = camp[camp.campaign_id == cid].iloc[0]
k = st.columns(6)
k[0].metric("Spend", inr(row.spend_inr), f"alloc. {inr(row.allocated_budget_inr)} (assumed)", delta_color="off")
k[1].metric("Registered", num(row.registrations))
k[2].metric("Visitors", num(row.verified_visitors))
k[3].metric("₹ / visitor", inr(row.cost_per_visitor_inr))
k[4].metric("Show-up", pct(row.show_up_rate))
k[5].metric("Opt-out rate", pct(row.opt_out_rate, 1), help="Leading indicator of audience fit")
cc1, cc2 = st.columns(2)
with cc1:
    fn = metrics.funnel(conn, d, cid, f)
    p = fn[fn.kind == "person"]
    fig = go.Figure(go.Funnel(y=p.stage, x=p["count"], textinfo="value+percent previous"))
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, width="stretch")
with cc2:
    ts = metrics.timeseries(conn, d, cid)
    ts["new_reg_7d_avg"] = ts.new_registrations.rolling(7, min_periods=1).mean()
    fig = go.Figure()
    fig.add_trace(go.Bar(x=ts.date, y=ts.daily_spend, name="Daily spend ₹", marker_color="#ffd8a8", yaxis="y2"))
    fig.add_trace(go.Scatter(x=ts.date, y=ts.new_reg_7d_avg, name="New registrations (7d avg)", line=dict(color="#4c6ef5")))
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", y=-0.2),
                      yaxis2=dict(overlaying="y", side="right", showgrid=False))
    st.plotly_chart(fig, width="stretch")
eng = [c for c in camp.columns if c.startswith("people_")]
st.caption("Identified engagement (distinct people by action, campaign as action context): " +
           ", ".join(f"{c.replace('people_', '').replace('_', ' ')} {num(row[c])}" for c in eng))
