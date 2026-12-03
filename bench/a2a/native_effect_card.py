"""Render the native requester comparison directly from its assignment records."""

import gzip
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

HERE = Path(__file__).resolve().parent
with gzip.open(HERE / "native-effect-results.json.gz", "rt") as f:
    data = json.load(f)

groups = [(host, route) for host in ("codex", "claude") for route in ("handoff", "sdk")]
names = [
    "Codex  /  Handoff",
    "Codex  /  JS SDK",
    "Claude Code  /  Handoff",
    "Claude Code  /  JS SDK",
]
stats = []
for host, route in groups:
    arms = [
        [
            r
            for r in data[host]["assignments"]
            if (r["route"], r["wait"]) == (route, wait)
        ]
        for wait in (False, True)
    ]
    assert all(
        len(a) == 4 and all(r["observed"] and r["passed"] for r in a) for a in arms
    )
    stats.append([sum(r["mcp_calls"] for r in a) for a in arms])
immediate, wait = map(sum, zip(*stats))
bg, ink, muted = "#f8f7f2", "#132e37", "#425c60"
fig = plt.figure(figsize=(12, 6.75), dpi=150, facecolor=bg)
fig.text(
    0.06,
    0.925,
    "HANDOFF   /   CROSS-DEVICE A2A",
    fontsize=12,
    color="#226454",
    weight="bold",
)
fig.text(
    0.06,
    0.815,
    f"{immediate} tool calls fell to {wait}",
    fontsize=37,
    color=ink,
    weight="bold",
)
fig.text(
    0.06,
    0.744,
    "All 16 requests in each group returned the original ticket after a Linux worker crash.",
    fontsize=15,
    color=muted,
)
ax = fig.add_axes([0.335, 0.264, 0.57, 0.39], facecolor=bg)
for index, (before, after) in enumerate(stats):
    y = 3 - index
    for offset, value, color in [(0.19, before, "#71818e"), (-0.19, after, "#007c69")]:
        ax.barh(y + offset, value, height=0.28, color=color)
        ax.text(
            value + 0.14,
            y + offset,
            str(value),
            fontsize=13,
            va="center",
            color=ink,
            weight="bold",
        )
ax.set_yticks(range(3, -1, -1), names, fontsize=13, color=ink)
ax.tick_params(axis="y", length=0, pad=12)
ax.tick_params(axis="x", length=0, labelsize=10, labelcolor=muted, pad=7)
ax.set_xlim(0, max(i for i, j in stats) + 1.1)
ax.xaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
ax.spines[:].set_visible(False)
fig.text(0.335, 0.675, "Immediate return", fontsize=12, color="#586977", weight="bold")
fig.text(
    0.545,
    0.675,
    "Wait inside the MCP tool",
    fontsize=12,
    color="#007563",
    weight="bold",
)
fig.text(
    0.06,
    0.143,
    "Model-issued MCP calls per four requests. Both servers completed all 16 of their assignments.",
    fontsize=13,
    color=ink,
)
fig.text(
    0.06,
    0.064,
    "Mac → Linux   ·   One device pair   ·   Official A2A JavaScript SDK 1.3.0   ·   github.com/AvichalDwivedi2205/handoff",
    fontsize=10,
    color=muted,
)
fig.savefig(HERE / "native-effect.png", facecolor=bg)
plt.close(fig)
