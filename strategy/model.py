"""Growth model behind the 3-slide strategy (Challenge A — attendee growth, Bengaluru).

Every input is either DATA (computed from the provided CampusFest 2025 dataset through the app's metrics engine)
or an explicit ASSUMPTION (listed in ASSUMPTIONS). Run:  .venv\\Scripts\\python strategy\\model.py
Writes strategy/model_output.json and prints a summary.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core import db, metrics  # noqa: E402

conn = db.connect()
db.ensure_db(conn)
ASOF = "2025-04-20"
f = metrics.load_frames(conn, ASOF)
ov = metrics.overview(conn, ASOF, f)
ct = metrics.campaign_table(conn, ASOF, f).set_index("campaign_id")

# ------------------------------------------------------------------ DATA (2025 actuals)
a = ov["actuals"]
D = {
    "visitors": a["unique_verified_external_visitors"],                       # 2,050
    "visitors_registered": a["visitors_with_registration"],                   # 1,925
    "walk_ins": a["walk_in_visitors_unattributed"],                           # 125
    "identified": a["identified_external_people"],                            # 3,625
    "registered": a["registered_external_people"],                            # 2,800
    "confirmed": a["confirmed_registrations"],                                # 2,500
    "spend": a["marketing_spend_inr"],                                        # 2,74,000
    "budget": ov["targets"]["marketing_budget_inr"],                          # 3,00,000
    "goal": ov["targets"]["unique_external_visitors_goal"],                   # 2,200
    "reg_rate": a["registered_external_people"] / a["identified_external_people"],
    "confirm_rate": a["confirmed_registrations"] / a["registered_external_people"],
    "show_up": a["visitors_with_registration"] / a["confirmed_registrations"],
    "impressions": ov["anonymous_platform_counts"]["impressions"],
    "sessions": ov["anonymous_platform_counts"]["landing_page_sessions"],
}
chk = f["chk_ext"]
ver = chk[(chk.result == "admitted") & (chk.verification == "verified")]
day = ver.groupby(ver.occurred_at.str.slice(0, 10)).person_id.nunique()
D["day1_share"] = day.get("2025-04-12", 0) / D["visitors"]                  # 1,905 / 2,050
D["day2_share"] = day.get("2025-04-13", 0) / D["visitors"]
CPV = {cid: float(ct.loc[cid, "cost_per_visitor_inr"]) for cid in ["C01", "C02", "C03", "C04", "C05", "C06", "C07"]}
SPEND = {cid: float(ct.loc[cid, "spend_inr"]) for cid in CPV}
SHOW = {cid: float(ct.loc[cid, "show_up_rate"]) for cid in CPV}
OPT = {cid: float(ct.loc[cid, "opt_out_rate"]) for cid in CPV}

# ------------------------------------------------------------------ ASSUMPTIONS (not in the data)
A = {
    "budget_2026": 300000,              # same approved budget as the 2025 revised plan (constraint)
    "paid_social_new": 40000,           # cut from 93k: keep only retargeting of engaged leads
    "creators_new": 20000,              # cut from 59k: 2-3 creators with tracked promo codes (test, not scale)
    "marginal_eff_low": 0.6,            # scaled channels buy visitors at 60% (base) / 80% (stretch)
    "marginal_eff_high": 0.8,           #   of their 2025 average efficiency (diminishing returns)
    "showup_uplift_low": 0.05,          # reminder engine lifts confirmed->visitor by +5 pts (base) / +10 (stretch)
    "showup_uplift_high": 0.10,
    "walkin_low": 60,                   # extra walk-ins from day-of campus/metro activation
    "walkin_high": 150,
    "venue_capacity_per_day": 2500,     # assumed venue capacity (unique entries per day; same as app setting)
    "bengaluru_students": 700000,       # ~30% of Karnataka's ~23-30 lakh HE enrolment (AISHE 2023-24)
    "partner_colleges_2026": 40,        # college clubs signed for squad passes
    "students_per_partner_college": 1500,
}

# ------------------------------------------------------------------ IDEAS (incremental spend in INR)
IDEAS = [
    {"id": 1, "name": "Show-up engine (WhatsApp/SMS reminders T-7/T-2/T-0, calendar QR pass, 'first 500 get merch')",
     "spend": 15000, "kind": "showup"},
    {"id": 2, "name": "Double-sided referral loop (bring 3 friends -> fast-lane entry + merch)",
     "spend": 26000, "kind": "channel", "base": "C05"},
    {"id": 3, "name": "College squad passes (club leads RSVP groups of 5+)",
     "spend": 39000, "kind": "channel", "base": "C04"},
    {"id": 4, "name": "Ambassador 2.0 (paid per VERIFIED attendee, tiered leaderboard)",
     "spend": 18000, "kind": "channel", "base": "C01"},
    {"id": 5, "name": "Day-of walk-in activation (booths at 10 nearby colleges + metro QR)",
     "spend": 10000, "kind": "walkin"},
]

freed = (SPEND["C02"] - A["paid_social_new"]) + (SPEND["C03"] - A["creators_new"])
unspent = A["budget_2026"] - D["spend"]
available = freed + unspent
loss_from_cuts = (SPEND["C02"] - A["paid_social_new"]) / CPV["C02"] + (SPEND["C03"] - A["creators_new"]) / CPV["C03"]

for i in IDEAS:
    if i["kind"] == "channel":
        i["low"] = i["spend"] / (CPV[i["base"]] / A["marginal_eff_low"])
        i["high"] = i["spend"] / (CPV[i["base"]] / A["marginal_eff_high"])
        i["basis"] = f"{i['base']} 2025 CPV Rs {CPV[i['base']]:.0f} / marginal efficiency 60-80%"
    elif i["kind"] == "showup":
        i["low"] = D["visitors_registered"] * ((D["show_up"] + A["showup_uplift_low"]) / D["show_up"] - 1)
        i["high"] = D["visitors_registered"] * ((D["show_up"] + A["showup_uplift_high"]) / D["show_up"] - 1)
        i["basis"] = f"show-up {D['show_up']:.1%} -> +5 / +10 pts on {D['visitors_registered']} registered visitors"
    else:
        i["low"], i["high"] = A["walkin_low"], A["walkin_high"]
        i["basis"] = f"2025 had {D['walk_ins']} walk-ins with zero targeted spend"
    i["cost_per_incremental_low"] = i["spend"] / i["low"]
    i["confidence"] = {1: 0.6, 2: 0.7, 3: 0.7, 4: 0.6, 5: 0.5}[i["id"]]
    mid = (i["low"] + i["high"]) / 2
    i["score"] = mid * i["confidence"] / (i["spend"] / 1000)   # expected visitors per Rs 1,000, risk-adjusted

idea_spend = sum(i["spend"] for i in IDEAS)
reserve = available - idea_spend
base = D["visitors"] - loss_from_cuts + sum(i["low"] for i in IDEAS)
stretch = D["visitors"] - loss_from_cuts + sum(i["high"] for i in IDEAS)

# Capacity: day-1 peak if the 2025 day mix holds
cap_day1_base = base * D["day1_share"]
cap_day1_stretch = stretch * D["day1_share"]
max_uniques_at_capacity = A["venue_capacity_per_day"] / D["day1_share"]

# Reverse funnel for the base target (what must be true)
walk_base = D["walk_ins"] + A["walkin_low"]
reg_visitors_needed = base - walk_base
show_base = D["show_up"] + A["showup_uplift_low"]
confirmed_needed = reg_visitors_needed / show_base
registered_needed = confirmed_needed / D["confirm_rate"]
identified_needed = registered_needed / D["reg_rate"]
sessions_needed = identified_needed * D["sessions"] / D["identified"]
impressions_needed = identified_needed * D["impressions"] / D["identified"]

out = {
    "data_2025": D, "cpv_2025": CPV, "spend_2025": SPEND, "show_up_2025": SHOW, "opt_out_2025": OPT,
    "assumptions": A,
    "reallocation": {"freed_from_cuts": freed, "unspent_2025_budget": unspent, "available": available,
                     "visitors_lost_from_cuts": loss_from_cuts, "idea_spend": idea_spend, "reserve": reserve},
    "ideas": sorted(IDEAS, key=lambda x: -x["score"]),
    "targets": {"base": base, "stretch": stretch, "base_cpv": A["budget_2026"] / base,
                "stretch_cpv": A["budget_2026"] / stretch, "vs_2025_base_pct": base / D["visitors"] - 1,
                "vs_2025_stretch_pct": stretch / D["visitors"] - 1, "vs_2025_goal_base_pct": base / D["goal"] - 1},
    "capacity": {"day1_base": cap_day1_base, "day1_stretch": cap_day1_stretch,
                 "max_uniques_with_2025_day_mix": max_uniques_at_capacity},
    "reverse_funnel_base": {"registered_visitors": reg_visitors_needed, "walk_ins": walk_base,
                            "confirmed": confirmed_needed, "registered": registered_needed,
                            "identified": identified_needed, "landing_sessions": sessions_needed,
                            "impressions": impressions_needed, "show_up_assumed": show_base},
    "audience": {"bengaluru_students": A["bengaluru_students"],
                 "partner_college_reach": A["partner_colleges_2026"] * A["students_per_partner_college"],
                 "referral_network": D["registered"] * 5},
}
(ROOT / "strategy" / "model_output.json").write_text(json.dumps(out, indent=2, default=float))

r = lambda v: f"{v:,.0f}"  # noqa: E731
print("2025:", D["visitors"], "visitors | show-up", f"{D['show_up']:.1%}", "| day1 share", f"{D['day1_share']:.1%}")
print("freed", r(freed), "+ unspent", r(unspent), "= available", r(available), "| lost from cuts", r(loss_from_cuts))
for i in out["ideas"]:
    print(f"#{i['id']} score {i['score']:.2f}  Rs {r(i['spend'])}  +{r(i['low'])}..+{r(i['high'])}  "
          f"Rs/incr {i['cost_per_incremental_low']:.0f}  conf {i['confidence']}  {i['name'][:50]}")
print("reserve", r(reserve))
print("BASE", r(base), f"({out['targets']['vs_2025_base_pct']:+.1%} vs 2025)", "CPV", r(out['targets']['base_cpv']),
      "| STRETCH", r(stretch), f"({out['targets']['vs_2025_stretch_pct']:+.1%})", "CPV", r(out['targets']['stretch_cpv']))
print("capacity: day1 base", r(cap_day1_base), "stretch", r(cap_day1_stretch), "| max uniques @ 2025 mix",
      r(max_uniques_at_capacity))
print("reverse funnel:", {k: r(v) if v > 1 else f"{v:.1%}" for k, v in out["reverse_funnel_base"].items()})
