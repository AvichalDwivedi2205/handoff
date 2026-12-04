# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Render block-to-block variation for status reads and completed handoffs."""

from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator
import check
import workflow


def panel(ax, title, readings, label_format):
    readings.sort(key=lambda row: -median(row[1]))
    ax.set_title(title, loc="left", fontsize=16, weight="bold", pad=26, color="#172f3c")
    ax.set_yticks(range(len(readings)), [row[0] for row in readings], fontsize=12)
    ax.set_ylim(len(readings) - 0.40, -0.55)
    ax.set_xlim(0, 1.29 * max(max(row[1]) for row in readings))
    ax.xaxis.set_major_locator(MaxNLocator(4))
    ax.xaxis.set_major_formatter(FuncFormatter(label_format))
    ax.spines[:].set_visible(False)
    ax.grid(axis="x", color="#dbe0dc", linewidth=0.9)
    ax.tick_params(length=0, colors="#405461", pad=7)
    for y, (label, points) in enumerate(readings):
        center = median(points)
        color = "#086956" if label == "Handoff" else "#3b5369"
        ax.plot([min(points), max(points)], [y, y], color="#9badae", lw=3, zorder=2)
        ax.scatter(points, [y] * len(points), s=28, color="#a2b1b2", zorder=3)
        ax.scatter(center, y, s=63, marker="D", color=color, zorder=4)
        ax.annotate(
            f"{center:,.0f}",
            (max(points), y),
            xytext=(10, 0),
            textcoords="offset points",
            va="center",
            size=11,
            color=color,
            weight="bold",
        )


def main():
    folder = Path(__file__).resolve().parent
    reads = check.verify(folder / "results.json.gz")
    tasks = workflow.verify(folder / "workflow.json.gz")
    rlabels = {
        "B": "Previous Handoff",
        "H": "Handoff",
        "R": "Rust SDK",
        "A": "Minimal Axum",
        "G": "Go SDK",
        "C": "Cached Axum",
    }
    tlabels = {
        "before": "Previous Handoff",
        "candidate": "Handoff",
        "SDK leased": "JS SDK + queue",
    }
    paper = "#fbfaf5"
    fig = plt.figure(figsize=(12.5, 6.6), facecolor=paper)
    fig.text(
        0.04,
        0.91,
        "How many reads or completed handoffs fit in a second?",
        fontsize=22,
        weight="bold",
        color="#172f3c",
    )
    fig.text(
        0.04,
        0.84,
        "One Apple M4 · SQLite-backed services · verified outcomes · December 2026",
        fontsize=13,
        color="#405461",
    )
    a = fig.add_axes([0.18, 0.24, 0.30, 0.42], facecolor=paper)
    b = fig.add_axes([0.67, 0.24, 0.30, 0.42], facecolor=paper)
    panel(
        a,
        "Verified status reads / second",
        [(rlabels[k], [r["reads_s"] for r in v]) for k, v in reads["blocks"].items()],
        lambda v, _: f"{v / 1000:g}k" if v else "0",
    )
    panel(
        b,
        "Completed handoffs / active second",
        [(tlabels[k], [r["tasks_s"] for r in v]) for k, v in tasks["blocks"].items()],
        lambda v, _: f"{v:,.0f}",
    )
    fig.text(
        0.04,
        0.125,
        "Ten clients read 128 tasks on the left. On the right, eight requests at a time go to a separate digest worker.",
        size=12,
        color="#405461",
    )
    fig.text(
        0.04,
        0.067,
        "Grey dots show fresh process blocks. Diamonds and labels show medians across three read blocks or five handoff blocks.",
        size=11,
        color="#405461",
    )
    fig.savefig(folder / "throughput.png", dpi=165)
    plt.close(fig)


if __name__ == "__main__":
    main()
