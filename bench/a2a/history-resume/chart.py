# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Render the observed positive-length reads, grouped by task stage."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent


def main():
    assignments = json.loads((HERE / "results.json").read_text())["assignments"]
    paper, ink, muted = "#faf8f2", "#182f36", "#465e63"
    fig = plt.figure(figsize=(11, 5.0), facecolor=paper)
    fig.text(0.055, 0.89, "Recovering an A2A conversation after restart",
             color=ink, size=23, weight="bold")
    fig.text(0.055, 0.805, "Exact message history returned to a fresh client on Mac ↔ Linux",
             color=muted, size=14)

    ax = fig.add_axes([0.055, 0.225, 0.90, 0.435], facecolor=paper)
    ax.set(xlim=(0, 16), ylim=(-0.5, 2.6))
    ax.axis("off")
    stages = [("TASK_STATE_INPUT_REQUIRED", "Waiting for input", 6.25),
              ("TASK_STATE_COMPLETED", "Task completed", 11.5)]
    for _, label, x in stages:
        ax.text(x, 2.55, label, color=muted, weight="bold", size=13)
    arms = [("old", "Handoff before"), ("candidate", "Handoff updated"),
            ("js", "Official JS SDK + SQLite")]
    for index, (arm, label) in enumerate(arms):
        y = 1.85 - index
        ax.text(0, y, label, color=ink, va="center", size=14, weight="medium")
        tasks = [row for row in assignments if row["arm"] == arm]
        assert len(tasks) == 2 and all(row["status"] == "finished" for row in tasks)
        for state, _, x in stages:
            reads = [r for row in tasks for stage in row["stages"] if stage["state"] == state
                     for r in stage["reads"] if (r["limit"] or 0) > 0]
            assert len(reads) == 6
            for i, r in enumerate(reads):
                ax.scatter(x + i * 0.36, y, s=85, linewidths=1.3,
                           edgecolors="#126b66" if r["passed"] else "#808982",
                           facecolors="#126b66" if r["passed"] else paper)
            ax.text(x + 2.2, y, f"{sum(r['passed'] for r in reads)}/{len(reads)}",
                    va="center", size=15, color=ink, weight="bold")
    fig.text(0.055, 0.125, "Two tasks per route. Each dot is one read. Filled dots returned the exact requested history.",
             size=11.5, color=muted)
    fig.text(0.055, 0.06, "Each task committed one choice on Linux. Its final answer remained available separately.",
             size=11.5, color=muted)
    fig.savefig(HERE / "history-reads.png", dpi=180)
    fig.savefig(HERE / "history-reads.pdf", metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)


if __name__ == "__main__":
    main()
