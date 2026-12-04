# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Compare all scored GetTask servers, showing each process block and its median."""

from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator
from check import verify

here = Path(__file__).resolve().parent
data = verify(here / "results.json.gz", here / "calibration.json.gz")
methods = [
    ("H", "Handoff"),
    ("R", "A2A Rust SDK"),
    ("G", "A2A Go SDK"),
    ("A", "Minimal Axum"),
]
paper, ink, muted = "#fbfaf5", "#192f35", "#435c60"
fig = plt.figure(figsize=(13.2, 6.8), facecolor=paper)
fig.text(
    0.045,
    0.905,
    "How fast do Rust and Go servers read a durable A2A task?",
    size=23.5,
    weight="bold",
    color=ink,
)
fig.text(
    0.045,
    0.827,
    "Ten local HTTP clients, 128 tasks, matched history requests and independently checked responses.",
    size=14,
    color=muted,
)
for pos, metric, title in (
    (0.22, "reads_s", "Verified reads per second"),
    (0.648, "p95_ms", "p95 response time (ms)"),
):
    ax = fig.add_axes([pos, 0.274, 0.30, 0.41], facecolor=paper)
    ax.set_title(title, loc="left", size=14, color=ink, weight="bold", pad=14)
    ax.spines[:].set_visible(False)
    ax.set(ylim=(-0.45, 3.65), yticks=[])
    ax.tick_params(colors=muted, length=0)
    ax.grid(axis="x", color="#dce1df")
    top = max(block[metric] for runs in data["blocks"].values() for block in runs)
    ax.set_xlim(0, top * 1.18)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4))
    if metric == "reads_s":
        ax.xaxis.set_major_formatter(
            FuncFormatter(lambda v, _: f"{v / 1000:g}k" if v else "0")
        )
    for i, (arm, label) in enumerate(methods):
        y = 3 - i
        if metric == "reads_s":
            ax.text(
                -0.58,
                y,
                label,
                transform=ax.get_yaxis_transform(),
                size=13,
                color=ink,
                va="center",
            )
        samples = [block[metric] for block in data["blocks"][arm]]
        if not samples:
            continue
        ax.plot([min(samples), max(samples)], [y, y], color="#99adaf", lw=2)
        ax.scatter(samples, [y] * len(samples), color="#99adaf", s=30, zorder=3)
        if arm in data["summary"]:
            middle = data["summary"][arm][metric]
            color = "#087264" if arm == "H" else "#344e61"
            ax.scatter(middle, y, marker="D", color=color, s=64, zorder=4)
            ax.text(
                middle,
                y + 0.17,
                f"{middle:,.0f}" if metric == "reads_s" else f"{middle:.2f}",
                ha="center",
                size=12,
                color=color,
                weight="bold",
            )
n = sum(data["counts"].values())
fig.text(
    0.045,
    0.15,
    f"{n:,} verified measured reads across the reported blocks. Dots show individual blocks. Diamonds show four-block medians.",
    size=12,
    color=muted,
)
fig.text(
    0.045,
    0.081,
    "One Apple M4 Mac. Each fresh process ran for 20 s after 12 s of warmup. SQLite working sets fit in memory.",
    size=12,
    color=muted,
)
fig.savefig(here / "rust-go-reads.png", dpi=170)
plt.close(fig)
