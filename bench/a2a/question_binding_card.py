"""Render the forced-conflict comparison from the two physical-device cohorts."""

import gzip
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Circle

HERE = Path(__file__).resolve().parent


def records(name):
    with gzip.open(HERE / name, "rt") as fp:
        return json.load(fp)


handoff = records("question-binding-device-results.json.gz")["final"]["assignments"]
sdk = records("question-binding-sdk-results.json.gz")["assignments"]
groups = [
    (handoff, "ordinary", "Handoff", "Task and context IDs"),
    (handoff, "guarded", "Handoff", "Require the question ID"),
    (sdk, "ordinary", "Official JS SDK", "Task and context IDs"),
    (sdk, "application_cas", "Official JS SDK", "App checks question ID in SQLite"),
]
paper, ink, muted = "#faf8f2", "#192e36", "#476169"
wrong, right = "#a44127", "#087464"
fig = plt.figure(figsize=(12, 6.75), dpi=150, facecolor=paper)
ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 12), ylim=(0, 6.75))
ax.set_aspect("equal")
ax.axis("off")
ax.text(
    0.53,
    6.19,
    "HANDOFF    /    CROSS-DEVICE A2A",
    fontsize=12,
    weight="bold",
    color=right,
)
ax.text(
    0.53,
    5.55,
    "Which answer reached the database?",
    fontsize=31,
    weight="bold",
    color=ink,
)
ax.text(
    0.55,
    5.1,
    "Two Mac clients, one Linux worker. The first client's answer arrived one question late.",
    fontsize=15,
    color=muted,
)
ax.text(0.56, 4.46, "Server", weight="bold", fontsize=12, color=muted)
ax.text(
    3.01, 4.46, "How the answer was submitted", weight="bold", fontsize=12, color=muted
)
ax.text(7.7, 4.46, "One circle per trial", weight="bold", fontsize=12, color=muted)
for i, (rows, arm, server, path) in enumerate(groups):
    y = 3.93 - 0.64 * i
    trials = sorted((r for r in rows if r["arm"] == arm), key=lambda r: r["block"])
    assert len(trials) == 4 and all(r["status"] == "finished" for r in trials)
    ax.text(0.56, y, server, fontsize=15, color=ink, va="center")
    ax.text(3.01, y, path, fontsize=14, color=ink, va="center")
    for col, r in enumerate(trials):
        assert r["stale_selection_committed"] != r["current_selection_committed"]
        good = r["current_selection_committed"]
        ax.add_patch(
            Circle((7.85 + 0.44 * col, y), 0.14, color=right if good else wrong)
        )
    count = sum(r["current_selection_committed"] for r in trials)
    ax.text(
        9.78,
        y,
        f"{count}/4 current",
        fontsize=14,
        weight="bold",
        va="center",
        color=ink,
    )
ax.axhline(2.98, xmin=0.047, xmax=0.952, color="#cad2ce", lw=0.9)
ax.add_patch(Circle((0.67, 1.29), 0.10, color=right))
ax.text(0.89, 1.29, "Current choice committed", va="center", fontsize=14, color=ink)
ax.add_patch(Circle((4.58, 1.29), 0.10, color=wrong))
ax.text(4.8, 1.29, "Stale choice committed", va="center", fontsize=14, color=ink)
ax.text(
    0.55,
    0.68,
    "Same machine pair and receiving model. Every trial deliberately forced the conflict.",
    fontsize=12,
    color=muted,
)
ax.text(
    0.55,
    0.31,
    "Development benchmark   ·   Scripted callers   ·   github.com/AvichalDwivedi2205/handoff",
    fontsize=10,
    color=muted,
)
fig.savefig(HERE / "question-binding.png", facecolor=paper)
plt.close(fig)
