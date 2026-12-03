# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Render observation requests from the two physical A2A connector cohorts."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
first, repeat = [
    json.loads((HERE / name).read_text())["cases"]
    for name in ("stream-observation-results.json", "stream-recovery-results.json")
]
conditions = ["deltas", "drop", "timeout"]
arms = [
    ("Polling bridge", repeat, "poll", "#637b89"),
    ("First streaming bridge", first, "auto", "#b65d39"),
    ("Revised bridge", repeat, "auto", "#12756a"),
    ("Direct SDK client", repeat, "sdk", "#304561"),
]


def observations(rows, case, arm):
    selected = [r for r in rows if (r["case"], r["arm"]) == (case, arm)]
    assert {r["block"] for r in selected} == {1, 2} and len(selected) == 2
    counts = set()
    for row in selected:
        methods = row["methods"]
        assert (
            row["passed"]
            and methods.count("SendMessage") == methods.count("AgentCard") == 1
        )
        counts.add(sum(m in {"GetTask", "SubscribeToTask"} for m in methods))
    (count,) = counts
    return count


paper, ink, muted = "#faf8f2", "#192e36", "#46606c"
fig, axes = plt.subplots(1, 3, figsize=(13, 7.3), dpi=150, sharex=True, sharey=True)
fig.set_facecolor(paper)
fig.subplots_adjust(top=0.68, bottom=0.27, left=0.225, right=0.965, wspace=0.18)
fig.text(
    0.048,
    0.91,
    "How many requests to wait for a remote agent?",
    fontsize=26,
    weight="bold",
    color=ink,
)
fig.text(
    0.05,
    0.835,
    "Subscriptions and task reads counted at the Linux endpoint after the Mac submitted each task.",
    fontsize=13,
    color=muted,
)
titles = ["Agent returns an answer", "First subscription drops", "Task stays pending"]
for axis, case, title in zip(axes, conditions, titles, strict=True):
    axis.set_facecolor(paper)
    axis.set_title(title, fontsize=14, color=ink, weight="bold", loc="left", pad=14)
    for i, (_, rows, arm, color) in enumerate(arms):
        count = observations(rows, case, arm)
        axis.barh(i, count, height=0.51, color=color, zorder=3)
        axis.text(
            count + 0.14,
            i,
            str(count),
            ha="left",
            va="center",
            fontsize=13,
            weight="bold",
            color=ink,
        )
    axis.set_xlim(0, 8.9)
    axis.set_xticks([0, 2, 4, 6, 8])
    axis.set_ylim(3.6, -0.6)
    axis.set_yticks(range(len(arms)), labels=[a[0] for a in arms])
    axis.tick_params(axis="y", labelsize=13, colors=ink, length=0, pad=12)
    axis.tick_params(axis="x", colors=muted, length=0, pad=6, labelsize=10)
    axis.grid(axis="x", color="#dce1dd", zorder=0)
    for spine in axis.spines.values():
        spine.set_visible(False)
fig.text(
    0.05,
    0.145,
    "One physical Mac–Linux pair. Each count repeated in both trials. The revised bridge took a final read on a quiet connection.",
    fontsize=11.7,
    color=ink,
)
fig.text(
    0.05,
    0.082,
    "Each route also made one discovery and one send per task.  •  github.com/AvichalDwivedi2205/handoff",
    fontsize=11,
    color=muted,
)
fig.savefig(HERE / "stream-observation.png", facecolor=paper)
plt.close(fig)
