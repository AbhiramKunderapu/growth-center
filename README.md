# Growth Center — CampusFest Bengaluru attendee growth

**RISA Labs Growth APM assignment** · **Challenge A: Attendee Growth** · city: **Bengaluru**
Author: **Kunderapu Abhiram** (23CS10036)

| Deliverable | Where |
|---|---|
| 3-slide strategy (PDF) | [`docs/Kunderapu_Abhiram_23CS10036_Growth_Strategy.pdf`](docs/Kunderapu_Abhiram_23CS10036_Growth_Strategy.pdf) |
| Working product (dashboard, campaign and task manager, AI copilot) | **Live app: https://campusfest-growth-center.streamlit.app/** · Streamlit Cloud + Supabase |
| Growth model behind the slides (reproducible) | [`strategy/model.py`](strategy/model.py) → `strategy/model_output.json` |

---

## 1. The problem in one paragraph
Last year's fest (the provided **CampusFest 2025** dataset) reached **2,050 unique verified external visitors** against a
goal of **2,200**, spending **₹2,74,000** of a **₹3,00,000** budget. The data shows why: paid social and creators took
**55% of spend but delivered 25% of visitors**, and only ~59–60% of the people they confirmed actually showed up.
Student referrals, college partnerships and organic search delivered visitors at ₹69–81 each, with 86–92% show-up.
The plan for the Bengaluru edition moves money toward what works, fixes the no-show leak, and installs
leading-indicator guardrails so the same mistake is caught six weeks earlier.

## 2. Why Bengaluru
- **Sourced:** Bengaluru Urban has the **most colleges of any district in India**: 1,009 in AISHE 2019-20, and later
  editions report ~1,058–1,106 ([Deccan Herald](https://www.deccanherald.com/india/karnataka/bengaluru/bengaluru-urban-tops-for-maximum-colleges-in-country-765335.html),
  [Deccan Herald 2023](https://deccanherald.com/india/bangalore-urban-district-tops-list-with-highest-number-of-colleges-1186213.html)).
  Karnataka has the **highest college density** in India, with ~23.2 lakh students in responding colleges and ~29.9 lakh
  across all higher-education institutions (AISHE 2023-24, [Deccan Herald](https://www.deccanherald.com/education/karnataka-continues-to-record-highest-college-density-in-india-past-5-years-aishe-report-4067791)).
- **Assumption:** Bengaluru holds ~30% of Karnataka's enrolment → **~7 lakh students**. The base case needs ~4,170
  identified people, i.e. **~0.6% of the city's students**, which is a realistic reach.
- **Qualitative:** a dense, metro-linked student belt (easier walk-ins and day-2 return visits), and a startup and
  creator economy that makes college clubs, communities and partners easy to activate.

## 3. Slide 1: target and model (sourced facts vs assumptions)

### 2025 facts used (computed by the app from the dataset)
| Metric | Value | Definition |
|---|---|---|
| Identified external people | 3,625 | distinct `person_id`, `person_type = external` |
| Registered external people | 2,800 | distinct external people with a registration |
| Confirmed (latest status) | 2,500 | latest `registration_history` version per registration |
| Verified visitors | 2,050 | distinct external people with **admitted + verified** check-in |
| …of which registered / walk-in | 1,925 / 125 | walk-ins have no campaign |
| Registration rate | 77.2% | 2,800 / 3,625 |
| Confirm rate | 89.3% | 2,500 / 2,800 |
| Show-up rate | 77.0% | 1,925 / 2,500 |
| Cost per visitor (all) | ₹134 | 2,74,000 / 2,050 |
| Day-1 share of unique visitors | 69.8% | unique visitors on 12 Apr / 2,050 |

| Campaign (2025) | Spend | Visitors | ₹ / visitor | Show-up | Opt-out |
|---|---|---|---|---|---|
| Student Referrals | ₹19,000 | 275 | 69 | 86% | 3.4% |
| Organic Search | ₹14,000 | 195 | 72 | 87% | 3.8% |
| College Partnerships | ₹31,000 | 385 | 81 | 92% | 3.2% |
| Community Groups | ₹16,000 | 165 | 97 | 89% | 4.0% |
| Campus Ambassadors | ₹42,000 | 390 | 108 | 81% | 3.0% |
| Paid Social | ₹93,000 | 340 | 274 | 59% | 12.2% |
| Creator Partners | ₹59,000 | 175 | 337 | 60% | 8.8% |

### Assumptions (labelled * on the slides)
| Assumption | Value | Why |
|---|---|---|
| 2026 budget | ₹3,00,000 | same approved budget: the constraint |
| Paid social / creators | ₹93k → ₹40k / ₹59k → ₹20k | keep retargeting and a measurable creator test |
| Marginal efficiency of scaled channels | 60% (base) / 80% (stretch) of 2025 average | diminishing returns |
| Show-up uplift from reminders | +5 pts (base) / +10 pts (stretch) | 23% of confirmed no-showed in 2025 |
| Extra walk-ins from activation | +60 / +150 | 2025 had 125 walk-ins with no targeted spend |
| Venue capacity | 2,500 entries per day | not in the data |
| Partner colleges × students | 40 × 1,500 = 60,000 | squad-pass audience |
| Friends per registrant | 5 → ~14,000 | referral audience |

### Build-up (all numbers from `strategy/model.py`)
```
Money:    freed = (93,000 − 40,000) + (59,000 − 20,000) = 92,000
          + unspent 2025 budget (3,00,000 − 2,74,000)   = 26,000   → 1,18,000 available
          ideas 15k + 26k + 39k + 10k + 18k               = 1,08,000  → 10,000 reserve
Visitors lost from cuts (at AVERAGE cost per visitor, conservative):
          53,000 / 273.5 + 39,000 / 337.1 = 193.8 + 115.7 = −309
Idea gains, base (60%) / stretch (80%):
  #1 Show-up engine     1,925 × (0.82/0.77 − 1) = +125   |  1,925 × (0.87/0.77 − 1) = +250
  #2 Referral loop      26,000 / (69.09/0.6)    = +226   |  26,000 / (69.09/0.8)    = +301
  #3 College squads     39,000 / (80.52/0.6)    = +291   |  39,000 / (80.52/0.8)    = +388
  #4 Walk-in booths                               +60    |                            +150
  #5 Ambassador 2.0     18,000 / (107.69/0.6)   = +100   |  18,000 / (107.69/0.8)   = +134
                                         total   +802    |                   total   +1,223
BASE    = 2,050 − 309 + 802   = 2,543  (+24% vs 2025; cost per visitor 3,00,000/2,543 = ₹118)
STRETCH = 2,050 − 309 + 1,223 = 2,964  (+45% vs 2025; cost per visitor ₹101)
Targets communicated: 2,500 base, 3,000 stretch.
Capacity: 2,500/day ÷ 0.698 day-1 share ≈ 3,580 unique visitors before day 1 is full → not binding.
```

### Reverse funnel for the base case (what must be true)
| Stage | Number | Rate used |
|---|---|---|
| Impressions (anonymous) | ~1.18 M | 2025 ratio: 283.9 impressions per identified person |
| Landing-page sessions | ~28,350 | 2025 ratio: 6.80 sessions per identified person |
| Identified people | 4,170 | ÷ 77.2% registration rate |
| Registered | 3,221 | ÷ 89.3% confirm rate |
| Confirmed | 2,876 | ÷ 82% show-up (77% + 5 pts) |
| Registered visitors | 2,358 | |
| + walk-ins | 185 | 125 + 60 |
| **Verified attendees** | **2,543** | |

## 4. Slide 2: prioritisation framework
**Score = midpoint of incremental visitors × confidence ÷ spend in ₹ thousands** (risk-adjusted visitors per ₹1,000).
Confidence: 0.7 where 2025 data directly backs the channel (referrals, college partnerships), 0.6 for new mechanics
(show-up engine, ambassador pay model), 0.5 for walk-in activation.

| Rank | Idea | Spend | Adds (base–stretch) | Confidence | Score |
|---|---|---|---|---|---|
| 1 | Show-up engine (WhatsApp/SMS T-7/T-2/T-0, QR pass, merch hook) | ₹15k | +125 to +250 | 0.6 | 7.5 |
| 2 | Double-sided referral loop | ₹26k | +226 to +301 | 0.7 | 7.1 |
| 3 | College squad passes (club-led group RSVPs) | ₹39k | +291 to +388 | 0.7 | 6.1 |
| 4 | Day-of walk-in booths (10 nearby colleges + metro QR) | ₹10k | +60 to +150 | 0.5 | 5.3 |
| 5 | Ambassador 2.0 (paid per verified attendee) | ₹18k | +100 to +134 | 0.6 | 3.9 |

- **Double down:** #1–#3 = 74% of new money (₹80k of ₹1.08L) and 80% of base gain (642 of 802).
- **Deprioritise:** paid-social prospecting (34% of 2025 spend, 17% of visitors) and creators (₹337 per visitor),
  kept only as retargeting and a promo-code test.
- **Reject:** celebrity headliner (would consume most of the budget and push day-1 attendance past capacity);
  blanket ticket discounts (no ticket-revenue data to justify them).
- **Dependencies and overlap:** #1 multiplies every channel's output; #2 and #5 draw on the same peer networks, so #5 is
  ranked last and paid per *verified attendee* to avoid double-paying for the same sign-ups.

## 5. Slide 3: leading indicators and thresholds
| Idea | Early signal | Scale if | Change if | Stop if |
|---|---|---|---|---|
| Show-up engine | reconfirm rate at T-7, reminded vs 20% holdout | ≥ +8 pts | +3 to +8 pts | < +3 pts by T-5 |
| Referral loop | invites per registrant, weeks 1–2 | ≥ 0.3 sign-ups per registrant and ≤ ₹100 per visitor | invites ≥ 1 but < 15% convert | < 0.1 after 2 weeks |
| College squads | colleges signed by week 3, group confirm % | ≥ 15 colleges and ≥ 70% confirm | 50–70% confirm | < 8 colleges by week 4 or > ₹150 per confirmed |
| Walk-in booths | scans per booth per hour, day-1 morning | ≥ 25 per hour | 10–25 per hour | < 10 per hour by noon |
| Ambassador 2.0 | active ambassadors, verified sign-ups weekly | top quarter ≥ 15 | median < 5 | 0 in 2 weeks |
| **Guardrail (all paid)** | opt-out rate, cost per visitor vs blended | | | opt-out > 6% or ≥ 1.5× blended |

Evidence for the guardrail: on **28 Feb 2025** Paid Social's opt-out rate was already 6.8% and Creators' 7.0%, against
2.2–5.3% for every other channel, six weeks before their poor show-up became visible at the gate.

## 6. The product (Part 2)
| Page | What it does |
|---|---|
| 📊 Overview | targets vs actuals (dated target versions), person-level funnel, cumulative progress vs goals, spend vs budget, run-rate projection |
| 🔍 Diagnose | campaign leaderboard, spend share vs visitor share, efficiency map, bottleneck per campaign, drill-down, week-over-week drivers |
| 🎯 Decide | SCALE / MAINTAIN / CHANGE / STOP from editable thresholds; budget-reallocation what-if; one-click task |
| 🗂️ Campaigns & tasks | task board (create, edit, delete; owners, deadlines, status), campaign status and budget editor, new campaigns, daily activity logging, AI proposal approvals, change log |
| 🤖 AI Growth Copilot | Gemini with 12 tools over the live database (see below) |
| 🧾 Data & settings | edit targets, **upload a changed workbook**, reset to original data, download current data, edit assumptions |

A global **as-of date** in the sidebar recomputes everything using only records known by the end of that day (IST).

### Architecture
```
Streamlit Community Cloud (app)  ──►  Supabase Postgres (all data, tasks, edits: persistent)
            │                                 ▲
            └── Gemini API (copilot) ── tools ┘   (local runs fall back to a SQLite file)
```
`core/db.py` is a small database layer with one interface for both backends (pure-Python `pg8000` driver for
Postgres). Each source table is cached in memory until that table changes (per-table write counters), so changing
the as-of date or editing tasks never re-downloads the dataset. The copilot's SQL tool runs inside a read-only,
time-limited transaction.

### How the AI copilot works (no training, no hardcoded answers)
Gemini receives a system prompt with grounding rules and **12 functions** that query the live database (Supabase
Postgres in the deployed app, SQLite when run locally):
`get_overview`, `get_campaign_metrics`, `get_funnel`, `get_trend`, `get_recommendations`, `simulate_reallocation`,
`run_sql` (read-only SELECT), `calculate` (exact arithmetic), `get_schema_and_definitions` (incl. **known data gaps**),
`list_tasks`, `propose_task`, `propose_campaign_change`. Every number in an answer comes from a tool call made in that
conversation (shown under each answer as "🔧 Evidence"). Proposed actions are stored as **pending proposals** and only
take effect when a human clicks **Approve**, which is then logged. Because answers are computed at question time,
**changed or uploaded data changes the answers**.

### Data rules applied (from the dataset's Read me / Field guide)
- Deduplicated on stable IDs: 2 daily-marketing rows, 4 registration-history versions, 20 check-ins.
- Targets count **external** people only (internal, staff and test excluded).
- Visitor = distinct person with **admitted + verified** check-in; denied and pending/unverified excluded; repeat
  admissions count once.
- Latest registration status version at or before the as-of date; later outcomes never leak into earlier snapshots.
- Anonymous platform counts (impressions, clicks, sessions, form starts) are never mixed into person-level rates.
- Attribution = recorded registration source (single touch); walk-ins are unattributed (cost unknown, not zero).

### App assumptions (editable in the app)
Per-campaign budget allocation (source only gives the total), 75% show-up for pre-event projections, 70% marginal
efficiency in the what-if simulator, 2,500 venue capacity per day, decision thresholds (scale ≤ 0.8× blended cost per
visitor, stop ≥ 1.5×, minimum show-up 65%).

## 7. Setup
```powershell
git clone https://github.com/AbhiramKunderapu/growth-center.git
cd growth-center
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env   # paste a free Gemini key from https://aistudio.google.com/apikey
.\.venv\Scripts\python -m streamlit run app.py
```
With no `DATABASE_URL`, a local SQLite file (`data/growth.db`) is built from `data/source/attendee_dataset.xlsx` on
first run. With `DATABASE_URL` set to a Supabase **Session pooler** string, the same tables are created in Supabase on
first run (about 2–3 minutes) and every edit persists there.
On Streamlit Community Cloud, set `GEMINI_API_KEY` and `DATABASE_URL` under **App settings → Secrets**.

### Gemini free tier (observed 25 Nov 2026)
| Model | Requests / min | Requests / day |
|---|---|---|
| gemini-3.5-flash-lite (default) | 15 | 500 |
| gemini-3.1-flash-lite | 15 | 500 |
| gemini-3.8-flash / 3.6-flash / 3.5-flash | 5 | 20 |

The copilot tries the Flash Lite models first (~1,000 requests a day combined) and falls back through the others; a
model returning 429/503/504/404 is skipped for the time Google asks (persisted in the `settings` table). One question
typically uses 2–4 requests. `GEMINI_MODEL` in `.env` forces a model.

## 8. Testing
- `tests/copilot_eval.py` runs scripted multi-turn conversations against a **copy** of the database (scenarios
  `core`, `action`, `asof`). Answers were checked against the metrics engine and independent pandas calculations:
  - "Are we going to hit the visitor goal?": 2,050 vs 2,200, 93.18%, short by 150.
  - Follow-up "And how does it compare with the best one?": correctly resolved the reference.
  - "What share of our visitors are female?": correctly said the data cannot answer, offered the closest supported view.
  - "How many registered on 2025-03-15 and how many cancelled?": 56 and 5, matched an independent check campaign by campaign.
  - "As of 2025-04-05, are we on track?": used the as-of snapshot (1,833 projected vs 2,200).
  - "Create a task for the owner of the worst campaign": pending proposal assigned to the right owner.
- Browser checks: a ₹10,000 test spend entry updated spend and cost per visitor on every page; an AI task proposal was
  approved and appeared on the task board and in the change log; metrics replayed correctly across as-of dates
  (pre-event, event days, post-event).
- Live app (Streamlit Cloud + Supabase): every page renders; the as-of date switches targets and projections; the
  copilot answered "worst campaign" correctly (Creator Partners, ₹337 per visitor, 2.37× blended, owner Nisha Rao),
  and the approved task was stored in Supabase with a change-log entry.
- Database layer: results were compared byte-for-byte across 5 as-of dates on SQLite and Postgres (identical).

## 9. Known limitations
- If the app was redeployed or restarted while a browser tab was open, Streamlit can show
  "TypeError: Failed to fetch dynamically imported module". A page refresh (Ctrl+Shift+R) fixes it.
- The first page load after the app wakes up takes ~10–25 s (connecting to Supabase and caching the tables); after
  that pages respond in 1–3 s. "Reset to original data" re-uploads the dataset to Supabase and takes ~2 minutes.
- Single-touch attribution; no incrementality measurement except the planned holdout for the show-up engine.
- The 2026 plan extrapolates 2025 channel efficiency to Bengaluru; city-level audience sizes are assumptions.
- Copilot availability depends on Google's free tier. Flash Lite is slightly weaker than full Flash, and in demand
  spikes answers can slow down or fail; the app then shows a clear error rather than guessing.
- Projections before the event use an assumed show-up rate (editable).

## 10. Tools used
Python 3.13 · Streamlit 1.67 · pandas · Plotly · Supabase Postgres (free tier, `pg8000`) / SQLite locally ·
Google Gemini API via `google-genai` (free tier) ·
Microsoft Edge (headless) to export the PDF · built with Claude Code (Anthropic) as the coding assistant.
All code in this repository was written for this assignment; no templates were reused. Numbers were verified against
independent pandas calculations on the raw dataset.
