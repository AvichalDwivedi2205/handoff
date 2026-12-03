"""Render the after-commit comparison from both published development cohorts."""

import gzip
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

HERE = Path(__file__).resolve().parent


def main():
    with gzip.open(HERE / "effect-results.json.gz", "rt") as f:
        cohorts = json.load(f)["cohorts"]
    rows = [
        r for c in cohorts for r in c["assignments"] if r["fault"] == "after_commit"
    ]
    labels = ["Plain retry", "SQLite adapter", "Native unique key"]
    arms = ["retry_only", "adapter", "native"]
    groups = [[r for r in rows if r["arm"] == arm] for arm in arms]
    counts = [sum(r["committed_rows"] for r in group) for group in groups]
    n = len(groups[0])
    assert n > 0 and all(
        len(g) == n and all(r["observation"] == "complete" for r in g) for g in groups
    )
    bg, ink, muted = "#f9f8f3", "#192a30", "#42555b"
    fig = plt.figure(figsize=(12, 6.75), dpi=135, facecolor=bg)
    fig.text(
        0.065,
        0.914,
        "HANDOFF   /   CROSS-DEVICE BENCHMARK",
        fontsize=12,
        weight="bold",
        color="#326658",
    )
    fig.text(
        0.065, 0.792, "One request, two tickets?", fontsize=41, weight="bold", color=ink
    )
    fig.text(
        0.065,
        0.716,
        "We killed each worker after its ticket was saved and before it could reply.",
        fontsize=16,
        color=muted,
    )
    fig.text(
        0.065,
        0.608,
        f"Tickets written for {n} requests per handler",
        fontsize=18,
        weight="bold",
        color=ink,
    )
    ax = fig.add_axes([0.291, 0.264, 0.605, 0.277], facecolor=bg)
    ax.barh([2, 1, 0], counts, color=["#a4482e", "#187663", "#577b8b"], height=0.55)
    ax.set_xlim(0, max(counts) * 1.08)
    ax.axvline(n, linestyle=(0, (2, 3)), color="#31484a", linewidth=1, zorder=0)
    ax.set_yticks([2, 1, 0], labels, color=ink, fontsize=16)
    ax.tick_params(axis="y", length=0, pad=15)
    ax.tick_params(axis="x", length=0, pad=7, labelcolor=muted, labelsize=10)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    ax.spines[:].set_visible(False)
    for y, count in zip([2, 1, 0], counts):
        ax.text(
            count + max(counts) * 0.015,
            y,
            str(count),
            fontsize=17,
            color=ink,
            weight="bold",
            va="center",
        )
    reads = [sum(r["original_answer_at_source"] for r in g) for g in groups]
    fig.text(
        0.065,
        0.149,
        f"Original ticket ID returned   ·   Plain retry {reads[0]}/{n}     Adapter {reads[1]}/{n}     Native {reads[2]}/{n}",
        fontsize=14,
        color=ink,
        weight="bold",
    )
    fig.text(
        0.065,
        0.066,
        "Mac ↔ Linux   ·   Two runs on one pair   ·   Synthetic SQLite workload   ·   github.com/AvichalDwivedi2205/handoff",
        fontsize=10,
        color=muted,
    )
    fig.savefig(HERE / "effect-crash.png", dpi=135, facecolor=bg)
    plt.close(fig)


if __name__ == "__main__":
    main()
