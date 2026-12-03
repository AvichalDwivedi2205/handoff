# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Plot the paired ten-reader throughput from the combined-query experiment."""

from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter
from verify import read

HERE = Path(__file__).resolve().parent


def main():
    blocks = read(HERE / "combined-results.json.gz")
    rows = [
        (blocks[i, "before", 10]["reads_s"], blocks[i, "after", 10]["reads_s"])
        for i in range(1, 9)
    ]
    gains = [100 * (b / a - 1) for a, b in rows]
    paper, ink, quiet = "#faf8f2", "#172d35", "#49616a"
    fig, ax = plt.subplots(figsize=(11.8, 6.4), facecolor=paper)
    ax.set_facecolor(paper)
    fig.subplots_adjust(left=0.11, right=0.80, top=0.70, bottom=0.25)
    fig.text(
        0.06,
        0.91,
        "Combining A2A status and reply lookups",
        color=ink,
        size=23,
        weight="bold",
    )
    fig.text(
        0.06,
        0.84,
        f"At 10 concurrent readers, the median throughput gain across eight pairs was {median(gains):.1f}%.",
        color=ink,
        size=15,
    )
    for i, ((before, after), pct) in enumerate(zip(rows, gains, strict=True), start=1):
        ax.plot([before, after], [i, i], color="#9ab4ba", lw=2.6, zorder=1)
        ax.scatter(
            before, i, s=85, facecolor=paper, edgecolor="#476374", lw=1.8, zorder=2
        )
        ax.scatter(after, i, s=85, marker="D", color="#167160", zorder=2)
        ax.text(
            1.045,
            i,
            f"{pct:+.1f}%",
            transform=ax.get_yaxis_transform(),
            va="center",
            color=ink,
            size=12,
            weight="bold",
        )
    ax.set_yticks(range(1, 9), labels=[f"Pair {i}" for i in range(1, 9)])
    ax.invert_yaxis()
    ax.set(xlim=(23_000, 34_000))
    ax.set_xticks([24_000, 26_000, 28_000, 30_000, 32_000, 34_000])
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x / 1000)}k"))
    ax.tick_params(axis="both", which="both", length=0, colors=quiet, labelsize=11)
    ax.grid(axis="x", color="#d9dfdf", lw=0.7)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xlabel("Verified reads per second", fontsize=13, color=ink, labelpad=6)
    ax.text(1.045, 1.07, "Gain", transform=ax.transAxes, color=quiet, size=11)
    fig.legend(
        handles=[
            Line2D(
                [],
                [],
                marker="o",
                markerfacecolor=paper,
                markeredgecolor="#476374",
                markeredgewidth=1.6,
                markersize=8,
                lw=0,
                label="Previous gateway",
            ),
            Line2D(
                [],
                [],
                marker="D",
                color="#167160",
                markersize=7,
                lw=0,
                label="Combined lookup",
            ),
        ],
        loc="upper left",
        bbox_to_anchor=(0.05, 0.805),
        frameon=False,
        ncol=2,
        fontsize=12,
    )
    fig.text(
        0.06,
        0.10,
        "One Apple Silicon Mac. Two hot tasks per profile. Fresh gateway for each build in every pair.",
        color=quiet,
        size=12,
    )
    fig.text(
        0.06,
        0.045,
        "All 114,688 timed HTTP reads returned the expected snapshot across the 1- and 10-reader tests.",
        color=quiet,
        size=12,
    )
    fig.savefig(HERE / "combined-throughput.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    main()
