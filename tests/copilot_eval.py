"""Scripted copilot evaluation: runs a multi-turn conversation against a COPY of the database
and prints answers + tool calls, so grounding can be checked against the metrics engine.

Usage:  .venv\\Scripts\\python tests\\copilot_eval.py [scenario]
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp()) / "eval.db"
shutil.copy(ROOT / "data" / "growth.db", tmp)
os.environ["GROWTH_DB_PATH"] = str(tmp)
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
from core import copilot, db  # noqa: E402

SCENARIOS = {
    "core": [
        "Are we going to hit the visitor goal? Show the math.",
        "Which campaign is the least efficient and why?",
        "And how does it compare with the best one on show-up rate?",  # follow-up (pronoun reference)
        "What share of our visitors are female?",  # unanswerable
        "How many people registered on 2025-03-15 alone, and how many were cancelled at the latest status?",
    ],
    "action": [
        "Which campaign should we cut, and where should that money go? Estimate the impact of moving 30000 rupees.",
        "Okay, create a task for the owner of the worst campaign to pause it, due 2025-04-25.",
    ],
    "asof": [
        "As of 2025-04-05, are we on track for the visitor goal?",
        "What was the cost per registration for Paid Social at that date versus now?",
    ],
}

conn = db.connect(tmp)
name = sys.argv[1] if len(sys.argv) > 1 else "core"
asof = sys.argv[2] if len(sys.argv) > 2 else "2025-04-20"
hist = []
for q in SCENARIOS[name]:
    t0 = time.time()
    text, hist, trace, model = copilot.chat_turn(conn, asof, hist, q, os.environ["GEMINI_API_KEY"])
    print("=" * 100)
    print(f"Q: {q}\n[{model} · {time.time() - t0:.1f}s · tools: " +
          ", ".join(f"{t['tool']}({str(t['args'])[:80]})" for t in trace) + "]")
    print(text)
pend = conn.execute("SELECT proposal_id, kind, payload FROM proposals WHERE status='pending'").fetchall()
print("\nPENDING PROPOSALS:", [dict(p) for p in pend])
