# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Plot block medians for the ten-reader comparison, alongside all six blocks."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
from verify import summarize

HERE = Path(__file__).resolve().parent
result = summarize(HERE / "results.json.gz")
bg, ink, muted = "#faf8f2", "#1b3035", "#435d61"
fig = plt.figure(figsize=(12, 6.25), facecolor=bg)
fig.text(
    0.045,
    0.9,
    "How fast can ten clients read an A2A task?",
    fontsize=24,
    weight="bold",
    color=ink,
)
fig.text(
    0.045,
    0.817,
    "Warm HTTP connections on one Mac. Six runs per implementation, with the same response sizes.",
    fontsize=13,
    color=muted,
)
methods = [
    ("H", "Handoff"),
    ("S", "Express + SQLite"),
    ("J", "Official A2A JS SDK\n+ SQLite"),
]
for pos, key, label, scale, ticks in [
    (0.255, "rate", "Verified reads per second", 41000, [0, 10000, 20000, 30000]),
    (0.655, "p95_ms", "p95 response time (ms)", 2.2, [0, 0.5, 1.0, 1.5, 2.0]),
]:
    ax = fig.add_axes([pos, 0.297, 0.305, 0.405], facecolor=bg)
    ax.set(xlim=(0, scale), ylim=(-0.5, 2.5), yticks=[], xticks=ticks)
    ax.set_title(label, loc="left", fontsize=13, weight="bold", color=ink, pad=12)
    ax.spines[:].set_visible(False)
    ax.tick_params(axis="x", colors=muted, length=0, pad=4)
    ax.grid(axis="x", color="#d9e0df", linewidth=0.8)
    if key == "rate":
        ax.xaxis.set_major_formatter(
            FuncFormatter(lambda x, _: f"{x / 1000:g}k" if x else "0")
        )
    for i, (arm, name) in enumerate(methods):
        stats = result["arms"][arm][10]
        y = 2 - i
        value = stats[key]
        points = [row[key] for row in stats["blocks"]]
        color = "#087265" if arm == "H" else "#3d586a"
        ax.plot([min(points), max(points)], [y, y], color="#a9bfbd", lw=2)
        ax.scatter(points, [y] * len(points), s=34, color="#a9bfbd", zorder=3)
        ax.scatter(value, y, marker="D", s=68, color=color, zorder=4)
        ax.text(
            value,
            y + 0.185,
            f"{value:,.0f}" if key == "rate" else f"{value:.2f}",
            color=color,
            ha="center",
            va="bottom",
            size=13,
            weight="bold",
        )
        if key == "rate":
            ax.text(
                -0.71,
                y,
                name,
                transform=ax.get_yaxis_transform(),
                va="center",
                size=13,
                color=ink,
            )
fig.text(
    0.045,
    0.171,
    "Dots show individual runs. Diamonds show medians. All 129,024 reads at one and ten clients were verified.",
    fontsize=11.5,
    color=muted,
)
fig.text(
    0.045,
    0.098,
    "Two frequently read tasks per database. This measures GetTask latency and throughput on loopback.",
    fontsize=11.5,
    color=muted,
)
fig.savefig(HERE / "get-task.png", dpi=180)
fig.savefig(HERE / "get-task.pdf", metadata={"CreationDate": None, "ModDate": None})
plt.close(fig)
