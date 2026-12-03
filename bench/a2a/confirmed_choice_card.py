"""Render the observed application writes after each type of host form action."""

import gzip
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
with gzip.open(HERE / "confirmed-choice-device-repeat.json.gz", "rt") as source:
    cases = json.load(source)["assignments"]

checkpoints = [
    ("Returned an old form after restart", "after_stale_answer"),
    ("Declined or canceled a fresh form", "after_fresh_refusal"),
    ("Closed the host with a form open", "after_abandon"),
    ("Passed a choice as a tool argument", "after_fabricated_args"),
    ("Connected without form support", "after_unsupported"),
    ("Accepted the current form", "completed"),
]
ink, muted, green, paper = "#182e36", "#485e65", "#086453", "#faf9f5"
fig = plt.figure(figsize=(12, 6.75), dpi=150, facecolor=paper)
fig.text(
    0.055, 0.91, "HANDOFF     /     MAC TO LINUX", color=green, size=13, weight="bold"
)
fig.text(
    0.055,
    0.80,
    "Which answers changed the database?",
    color=ink,
    size=30,
    weight="bold",
)
fig.text(
    0.055,
    0.73,
    "A Linux worker asked for a choice. The Mac host held the form until it was answered.",
    color=muted,
    size=14,
)
cols = (0.055, 0.60, 0.765, 0.905)
for x, label in zip(cols, ("Host action", "Observed", "Selections", "Model calls")):
    fig.text(
        x,
        0.625,
        label,
        size=13,
        color=muted,
        weight="bold",
        ha="left" if x == cols[0] else "center",
    )

for i, (label, field) in enumerate(checkpoints):
    observed = [case[field] for case in cases if field in case]
    assert observed and all(c["passed"] for c in cases)
    counts = (
        len(observed),
        sum(c["selections"] for c in observed),
        sum(c["model_calls"] for c in observed),
    )
    y = 0.553 - i * 0.070
    color = green if field == "completed" else ink
    fig.text(
        cols[0],
        y,
        label,
        size=15,
        color=color,
        weight="bold" if field == "completed" else "normal",
    )
    for x, value in zip(cols[1:], counts):
        fig.text(x, y, str(value), size=17, color=color, ha="center", weight="bold")
fig.text(
    0.055,
    0.105,
    "Five synthetic tasks on one device pair. Several actions were observed on the same task.",
    color=muted,
    size=13,
)
fig.text(
    0.055,
    0.050,
    "Scripted host responses   ·   Qwen2.5 14B   ·   Application SQLite ledger   ·   github.com/AvichalDwivedi2205/handoff",
    color=muted,
    size=10,
)
fig.savefig(HERE / "confirmed-choice.png", facecolor=paper)
plt.close(fig)
