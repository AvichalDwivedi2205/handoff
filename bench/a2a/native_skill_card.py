# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Render the independently audited native requester assignments."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
data = json.loads((HERE / "native_skill_results.json").read_text())
rows = data["assignments"]
assert len(rows) == 12 and all("checks" in row for row in rows)
passed, failed, ink, muted, paper = (
    "#087064",
    "#a5442a",
    "#192e36",
    "#48616b",
    "#faf8f2",
)
fig = plt.figure(figsize=(13, 7.3), dpi=150, facecolor=paper)
ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 13), ylim=(0, 7.3))
ax.axis("off")
ax.text(
    0.55,
    6.65,
    "Did the user get the right ticket?",
    fontsize=31,
    weight="bold",
    color=ink,
)
ax.text(
    0.57,
    6.04,
    "One ordinary-language request on a Mac. A Linux service accepted only a bare record ID.",
    fontsize=15,
    color=muted,
)
ax.text(
    0.57, 5.13, "What the requester could see", fontsize=14, weight="bold", color=ink
)
cols = [
    ("claude", 1, 6.38),
    ("claude", 2, 7.1),
    ("cursor", 1, 8.67),
    ("cursor", 2, 9.39),
]
for x, label in [(6.74, "Claude Code"), (9.03, "Cursor CLI"), (11.48, "Correct")]:
    ax.text(x, 5.13, label, ha="center", fontsize=14, weight="bold", color=ink)
arms = [
    ("generic", "Generic text tool"),
    ("selected", "Input format from the A2A Agent Card"),
    ("static", "Same format copied into the tool"),
]
for idx, (mode, label) in enumerate(arms):
    y = 4.34 - 0.9 * idx
    arm = [r for r in rows if r["mode"] == mode]
    ax.text(0.57, y, label, va="center", fontsize=15, color=ink)
    for host, block, x in cols:
        (row,) = (r for r in arm if r["host"] == host and r["block"] == block)
        assert row["passed"] == all(row["checks"].values())
        if row["passed"]:
            ax.scatter(x, y, s=250, color=passed, marker="o")
        else:
            ax.scatter(x, y, s=215, color=failed, linewidths=3.2, marker="x")
    ax.text(
        11.48,
        y,
        f"{sum(r['passed'] for r in arm)} / {len(arm)}",
        ha="center",
        va="center",
        fontsize=19,
        weight="bold",
        color=ink,
    )
ax.plot([0.56, 12.47], [1.99, 1.99], color="#cbd2cf", lw=1)
ax.scatter(0.70, 1.52, s=120, color=passed)
ax.text(
    0.96,
    1.52,
    "Exact ticket visible and one correct committed choice",
    fontsize=13,
    va="center",
    color=ink,
)
ax.scatter(8.01, 1.52, s=110, color=failed, linewidths=2.4, marker="x")
ax.text(8.27, 1.52, "Completion check failed", fontsize=13, va="center", color=ink)
ax.text(
    0.57,
    0.91,
    "12 fresh sessions on one device pair. The copied and card-derived guides had identical tool descriptions.",
    fontsize=12,
    color=muted,
)
ax.text(
    0.57,
    0.42,
    "Development benchmark  •  Handoff  •  github.com/AvichalDwivedi2205/handoff",
    fontsize=11,
    color=muted,
)
fig.savefig(HERE / "native-skill.png", facecolor=paper)
plt.close(fig)
