"""Growth Center — CampusFest attendee-growth command centre.

Run:  streamlit run app.py
"""
import os

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from core import metrics  # noqa: E402
from core.copilot import get_api_key  # noqa: E402
from core.ui import get_conn, phase_badge  # noqa: E402

st.set_page_config(page_title="Growth Center · CampusFest", page_icon="🎪", layout="wide")

conn = get_conn()
ev = metrics.event_info(conn)
h_start = pd.to_datetime(ev["history_start"]).date()
h_end = pd.to_datetime(ev["history_end"]).date()
if "asof" not in st.session_state:
    st.session_state.asof = h_end

with st.sidebar:
    st.markdown("### 🎪 Growth Center")
    st.caption(f"{ev['event_name']} · Bengaluru edition planning · attendee growth")
    st.date_input("Analysis date (as-of, end of day IST)", min_value=h_start, max_value=h_end, key="asof",
                  help="Every metric only counts records at or before the end of this day. "
                       "Move it back to see what the team knew at that point in the campaign.")
    def _jump(d):
        st.session_state.asof = d

    c1, c2, c3 = st.columns(3)
    c1.button("Mar 14", width="stretch", help="Day before the target revision",
              on_click=_jump, args=(pd.Timestamp("2025-03-14").date(),))
    c2.button("Apr 5", width="stretch", help="One week before the event",
              on_click=_jump, args=(pd.Timestamp("2025-04-05").date(),))
    c3.button("Final", width="stretch", help="End of history (post-event)", on_click=_jump, args=(h_end,))
    st.markdown(phase_badge(conn, st.session_state.asof))
    st.divider()
    if not (get_api_key() or st.session_state.get("gemini_key")):
        st.text_input("Gemini API key (for the AI copilot)", type="password", key="gemini_key",
                      help="Free key from Google AI Studio. Kept only in this browser session.")
    else:
        st.caption("🤖 AI copilot: connected")

pages = [
    st.Page("views/overview.py", title="Overview", icon="📊", default=True),
    st.Page("views/diagnose.py", title="Diagnose campaigns", icon="🔍"),
    st.Page("views/decide.py", title="Decide & reallocate", icon="🎯"),
    st.Page("views/execute.py", title="Campaigns & tasks", icon="🗂️"),
    st.Page("views/copilot_page.py", title="AI Growth Copilot", icon="🤖"),
    st.Page("views/data_page.py", title="Data & settings", icon="🧾"),
]
st.navigation(pages).run()
