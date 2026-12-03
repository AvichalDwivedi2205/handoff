# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Show the effect of each observed credential configuration on two remote choices."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
from verify import score

HERE = Path(__file__).resolve().parent
records = json.loads((HERE / "results.json").read_text())
paper, ink, muted = "#faf8f2", "#203036", "#456269"
fig = plt.figure(figsize=(11.0, 5.8), facecolor=paper)
fig.text(
    0.05,
    0.90,
    "Can a second agent watch without answering?",
    color=ink,
    fontsize=23,
    weight="bold",
)
fig.text(
    0.05,
    0.833,
    "Six tasks between a Mac and Linux. Each viewer tried to answer an open question.",
    color=muted,
    fontsize=13,
)
ax = fig.add_axes([0.045, 0.225, 0.91, 0.54])
ax.set(xlim=(0, 12), ylim=(-0.1, 3.9))
ax.axis("off")
columns = [
    ("live_subscription", "Saw the live\nquestion"),
    ("viewer_send_denied_state_preserved", "Viewer’s answer\nwas blocked"),
    ("intended_result", "Owner’s choice\nreached Linux"),
]
for i, (_, label) in enumerate(columns):
    ax.text(
        5.2 + 2.55 * i,
        3.10,
        label,
        va="bottom",
        ha="center",
        color=muted,
        fontsize=12.5,
        weight="bold",
    )
for y, (arm, label) in enumerate(
    [
        ("shared_writer", "Shared writer credential"),
        ("native_reader", "Handoff reader credential"),
        ("proxy_reader", "Separate reader proxy"),
    ]
):
    rows = [score(r) for r in records["assignments"] if r["arm"] == arm]
    assert len(rows) == 2 and all(r["finished"] for r in rows)
    height = 2.54 - y
    ax.text(0.08, height, label, va="center", fontsize=13.8, color=ink)
    for i, (key, _) in enumerate(columns):
        count = sum(row[key] for row in rows)
        x = 5.2 + 2.55 * i
        fill, text_color = (
            ("#d6eae2", "#12564c") if count == len(rows) else ("#f4e3ce", "#6f4629")
        )
        ax.add_patch(
            FancyBboxPatch(
                (x - 0.90, height - 0.32),
                1.80,
                0.64,
                boxstyle="round,pad=0.03,rounding_size=0.10",
                facecolor=fill,
                edgecolor="none",
            )
        )
        ax.text(
            x,
            height,
            f"{count} / {len(rows)}",
            va="center",
            ha="center",
            fontsize=16,
            weight="bold",
            color=text_color,
        )
fig.text(
    0.05,
    0.15,
    "Each route had two tasks. Linux committed one choice per task.",
    fontsize=12,
    color=muted,
)
fig.text(
    0.05,
    0.085,
    "The built-in reader matched the proxy using one fewer service with credentials.",
    fontsize=12,
    color=muted,
)
fig.savefig(HERE / "observer-choices.png", dpi=180)
fig.savefig(
    HERE / "observer-choices.pdf", metadata={"CreationDate": None, "ModDate": None}
)
plt.close(fig)
