# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Chart the six aged native sessions from the two public evidence files."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
matched = json.loads((HERE / "native-aged.json").read_text())["assignments"]
peek = json.loads((HERE / "native-target-peek.json").read_text())["assignments"]
groups = [
    ("Handoff", "Blocking ask", [r for r in matched if r["product"] == "handoff"]),
    ("Agent Bridge", "Wait + targeted reply lookup", peek),
    (
        "Agent Bridge",
        "Ordinary tools-only wait",
        [r for r in matched if r["product"] == "agent_bridge"],
    ),
]
fig = plt.figure(figsize=(12.8, 7.2), dpi=150, facecolor="#faf8f2")
ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 12.8), ylim=(0, 7.2))
ax.axis("off")
ink, muted, line = "#192e36", "#48616b", "#cbd2cf"
ax.text(
    0.5,
    6.58,
    "Can Claude get a receipt back from Codex?",
    size=28,
    weight="bold",
    color=ink,
)
ax.text(
    0.52,
    6.02,
    "Six Claude-to-Codex tasks on one Mac. Each receiver ran the lookup and committed one row.",
    size=14,
    color=muted,
)
for x, label, alignment in [
    (0.52, "Source route", "left"),
    (5.57, "Correct first replies", "center"),
    (7.91, "Caller tool calls", "center"),
    (10.8, "Time to first final reply", "center"),
]:
    ax.text(x, 5.15, label, ha=alignment, size=13, color=ink, weight="bold")
for i, (label, route, rows) in enumerate(groups):
    assert len(rows) == 2 and all(
        r["business_calls"] == r["commit_rows"] == 1 for r in rows
    )
    assert all(r["receiver_saw_receipt"] and r["source_session_matches"] for r in rows)
    (calls,) = {len(r["source_tool_calls"]) for r in rows}
    correct = sum(r["passed"] for r in rows)
    y = 4.33 - i
    ax.text(0.52, y, label, fontsize=17, weight="bold", color=ink)
    ax.text(0.52, y - 0.33, route, fontsize=12, color=muted)
    ax.text(
        5.57,
        y - 0.09,
        f"{correct} / {len(rows)}",
        ha="center",
        fontsize=22,
        weight="bold",
        color="#087064" if correct else "#a5442a",
    )
    ax.text(7.91, y - 0.09, str(calls), ha="center", fontsize=20, color=ink)
    times = "  /  ".join(f"{r['seconds']:.2f} s" for r in rows)
    ax.text(10.8, y - 0.09, times, ha="center", fontsize=16, color=ink)
ax.plot([0.52, 12.26], [1.6, 1.6], lw=1, color=line)
ax.text(
    0.52,
    1.16,
    "A pass required the exact receipt in Claude’s original turn. Receiving sessions were idle for at least 125 seconds before launch.",
    fontsize=12,
    color=muted,
)
ax.text(
    0.52,
    0.79,
    "The targeted lookup used two additional assignments. Timings show individual sessions, including unsuccessful replies.",
    fontsize=12,
    color=muted,
)
ax.text(
    0.52,
    0.32,
    "Handoff  •  Development benchmark  •  github.com/AvichalDwivedi2205/handoff",
    fontsize=10.5,
    color=muted,
)
fig.savefig(HERE / "native-receipts.png", facecolor=fig.get_facecolor())
plt.close(fig)
