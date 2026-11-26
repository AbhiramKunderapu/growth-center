import json

import streamlit as st

from core import db
from core.copilot import apply_proposal, chat_turn, get_api_key
from core.ui import asof, get_conn

conn = get_conn()
d = asof()
st.title("🤖 AI Growth Copilot")
st.caption(f"Answers are computed live from the app's data as of **{d}** using tools (SQL, metrics, calculator). "
           "Expand '🔧 Evidence' under any answer to see exactly which data it used. "
           "Actions it suggests appear as proposals you approve.")

key = get_api_key() or st.session_state.get("gemini_key")
if "chat_msgs" not in st.session_state:
    st.session_state.chat_msgs = []      # display: list of dicts(role, text, trace)
    st.session_state.chat_hist = []      # gemini Content history

SUGGESTIONS = [
    "Are we going to hit the visitor goal? Show the math.",
    "Which campaign should we cut, and where should that money go?",
    "Why is Paid Social underperforming? Where is the bottleneck?",
    "Create a task for the owner of the worst campaign to fix it by next week.",
    "What share of our visitors are female?",
    "Compare registrations in the 7 days before and after the target revision.",
]

c1, c2 = st.columns([5, 1])
with c2:
    if st.button("🧹 New chat", width="stretch"):
        st.session_state.chat_msgs, st.session_state.chat_hist = [], []
        st.rerun()

if not st.session_state.chat_msgs:
    st.markdown("**Try:**")
    cols = st.columns(3)
    for i, s in enumerate(SUGGESTIONS):
        if cols[i % 3].button(s, key=f"sg{i}", width="stretch"):
            st.session_state.pending_prompt = s
            st.rerun()

for m in st.session_state.chat_msgs:
    with st.chat_message(m["role"]):
        st.markdown(m["text"])
        if m.get("trace"):
            with st.expander(f"🔧 Evidence — {len(m['trace'])} tool call(s) · model {m.get('model', '')}"):
                for t in m["trace"]:
                    st.markdown(f"**{t['tool']}** `{json.dumps(t['args'], default=str)[:300]}`")
                    st.code(t["result_preview"], language="json")

prompt = st.chat_input("Ask about performance, diagnose a problem, or ask for an action…")
prompt = prompt or st.session_state.pop("pending_prompt", None)
if prompt:
    if not key:
        st.error("Add a Gemini API key in the sidebar (or GEMINI_API_KEY in .env) to use the copilot.")
        st.stop()
    st.session_state.chat_msgs.append({"role": "user", "text": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        with st.spinner("Querying live data…"):
            try:
                notes = st.session_state.pop("chat_notes", [])
                note = "; ".join(notes)
                sent = (f"[App note: since your last reply the user {note}.]\n" if notes else "") + prompt
                text, hist, trace, model = chat_turn(conn, d, st.session_state.chat_hist, sent, key)
                st.session_state.chat_hist = hist
            except Exception as e:  # noqa: BLE001
                text, trace, model = f"⚠️ The AI service returned an error: `{e}`", [], ""
        st.session_state.chat_msgs.append({"role": "assistant", "text": text, "trace": trace, "model": model})
    st.rerun()

# ---------------- proposals created by the copilot
props = db.query_df(conn, "SELECT * FROM proposals WHERE status='pending' ORDER BY proposal_id")
if len(props):
    st.divider()
    st.subheader("Pending actions — need your approval")
    for _, p in props.iterrows():
        pl = json.loads(p.payload)
        with st.container(border=True):
            if p.kind == "task":
                st.markdown(f"**New task:** {pl['title']}  \nCampaign `{pl.get('campaign_id')}` · owner "
                            f"**{pl.get('owner_name') or '—'}** · due {pl.get('due_date') or '—'} · priority {pl.get('priority')}")
            else:
                st.markdown(f"**Campaign change** `{pl['campaign_id']}`: " +
                            ", ".join(f"{k} → {v}" for k, v in pl.items() if k != "campaign_id"))
            st.caption("Why: " + (p.rationale or ""))
            a, b, _ = st.columns([1, 1, 6])
            if a.button("✅ Approve", key=f"cap{p.proposal_id}", type="primary"):
                msg = apply_proposal(conn, int(p.proposal_id), True)
                st.session_state.chat_msgs.append({"role": "assistant", "text": f"✅ {msg} (approved by you)."})
                st.session_state.setdefault("chat_notes", []).append(f"approved proposal #{p.proposal_id} ({msg})")
                st.rerun()
            if b.button("✖ Reject", key=f"crj{p.proposal_id}"):
                apply_proposal(conn, int(p.proposal_id), False)
                st.session_state.setdefault("chat_notes", []).append(f"rejected proposal #{p.proposal_id}")
                st.session_state.chat_msgs.append({"role": "assistant", "text": f"Proposal #{p.proposal_id} rejected."})
                st.rerun()
