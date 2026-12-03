# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Render sustained throughput over time and median block p95 from the archive."""

from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator
from verify import verify

HERE = Path(__file__).resolve().parent
data = verify(HERE / "results.json.gz")
arms = [
    ("H", "Handoff", "#007064", "-"),
    ("S", "Express + SQLite", "#535591", "--"),
    ("J", "A2A JS SDK + SQLite", "#975420", ":"),
]
ink, muted, paper = "#182d34", "#41585c", "#fbfaf5"
fig = plt.figure(figsize=(12.8, 6.9), facecolor=paper)
fig.text(
    0.055,
    0.90,
    "Reading 128 A2A tasks under sustained load",
    size=25,
    color=ink,
    weight="bold",
)
fig.text(
    0.055,
    0.831,
    "Ten concurrent clients on one Mac. Every response checked against the expected task.",
    size=14,
    color=muted,
)

ax = fig.add_axes([0.085, 0.275, 0.465, 0.402], facecolor=paper)
ax.set_title(
    "Verified reads each second", loc="left", pad=15, color=ink, size=15, weight="bold"
)
ax.spines[:].set_visible(False)
ax.tick_params(length=0, pad=6, colors=muted, labelsize=11)
ax.grid(axis="y", color="#dae0db", linewidth=0.8)
ax.set(xlim=(1, 20), xticks=[1, 5, 10, 15, 20])
ax.set_xlabel("Seconds after warmup", size=12, color=muted, labelpad=8)
ax.yaxis.set_major_formatter(FuncFormatter(lambda n, _: f"{n / 1000:g}k" if n else "0"))
ax.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 5, 10]))

fig.text(0.61, 0.71, "Medians across three runs", size=15, color=ink, weight="bold")
fig.text(0.61, 0.636, "Implementation", size=11, color=muted)
fig.text(0.865, 0.636, "Reads/s", ha="right", size=11, color=muted)
fig.text(0.953, 0.636, "p95 (ms)", ha="right", size=11, color=muted)
for i, (key, name, color, style) in enumerate(arms):
    arm = data["arms"][key]
    by_block = [[t["checked"] for t in block["per_second"]] for block in arm["blocks"]]
    for series in by_block:
        ax.plot(range(1, 21), series, color=color, alpha=0.18, lw=1)
    ax.plot(
        range(1, 21),
        [median(points) for points in zip(*by_block, strict=True)],
        color=color,
        ls=style,
        lw=2.8,
        label=name,
    )
    y = 0.552 - 0.109 * i
    fig.text(0.61, y, name, size=12.5, weight="bold", color=color)
    fig.text(0.865, y, f"{arm['reads_s']:,.0f}", ha="right", size=14, color=ink)
    fig.text(0.953, y, f"{arm['p95_ms']:.2f}", ha="right", size=14, color=ink)
ax.set_ylim(bottom=0)

fig.text(
    0.055,
    0.138,
    "Heavy lines show the median for each second. Light lines show individual runs.",
    size=12,
    color=muted,
)
fig.text(
    0.055,
    0.078,
    "12 s warmup and 20 s measured per run. Local HTTP GetTask reads on a warm, read-only workload.",
    size=12,
    color=muted,
)
fig.savefig(HERE / "sustained-reads.png", dpi=170, facecolor=paper)
plt.close(fig)
