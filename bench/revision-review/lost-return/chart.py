# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Plot each verified interruption using elapsed time on the caller's clock."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

HERE = Path(__file__).resolve().parent


def main():
    rows = json.loads((HERE / "results.json").read_text())["assignments"]
    cuts = [r for r in rows if r["condition"] == "lost"]
    assert len(rows) == 8 and len(cuts) == 4
    assert all(r["dispatch"] == "finished" for r in rows)
    assert all(r["fault_placement"] == "verified" and r["passed"] for r in cuts)
    assert all(r["at_drain_end"]["starts"] == r["at_drain_end"]["exits"] == 1 for r in cuts)
    cuts.sort(key=lambda r: (r["case"] != "pass", r["arm"] != "handoff"))
    paper, ink, muted = "#faf8f2", "#192e36", "#4c626a"
    fig, ax = plt.subplots(figsize=(12, 6.5), dpi=160, facecolor=paper)
    fig.subplots_adjust(left=0.19, right=0.92, bottom=0.28, top=0.73)
    ax.set_facecolor(paper)
    fig.text(0.06, 0.89, "The Linux test finished. Then we cut the connection.",
             fontsize=23, weight="bold", color=ink)
    fig.text(0.06, 0.818, "Mac → Linux  ·  Four interrupted tasks  ·  Each route had access to the original, durable result",
             fontsize=13, color=muted)
    labels = []
    last = 0
    for y, row in enumerate(cuts):
        t = row["clock_ns"]
        start = t["data_master_exited"]
        restore = (t["restoration_ready"] - start) / 1e9
        delivery = (t["first_complete_tool_result"] - start) / 1e9
        visible = (t["native_finished"] - start) / 1e9
        assert 4 <= restore <= delivery <= visible
        last = max(last, visible)
        ax.plot([0, visible], [y, y], color="#aab7b7", linewidth=2, solid_capstyle="round")
        ax.plot([0, restore], [y, y], color="#d3c5ad", linewidth=13, solid_capstyle="butt")
        ax.plot(delivery, y, "D", color="#166c92", markersize=7)
        ax.plot(visible, y, "o", color="#087064", markersize=9)
        ax.annotate(f"{visible:.2f} s", (visible, y), xytext=(9, 0),
                    textcoords="offset points", va="center", color=ink, fontsize=12)
        route = "Handoff" if row["arm"] == "handoff" else "Scoped SSH"
        labels.append(route + "  ·  " + row["case"])
    ax.set(xlim=(0, last + 1.1), ylim=(3.5, -0.5), yticks=list(range(4)), yticklabels=labels)
    ax.grid(axis="x", linewidth=0.6, alpha=0.3)
    ax.tick_params(axis="both", labelsize=11, length=0, colors=ink, pad=7)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xlabel("Seconds since the test connection closed", fontsize=12, color=muted, labelpad=8)
    handles = [
        Line2D([], [], lw=8, color="#d3c5ad", label="Connection unavailable"),
        Line2D([], [], ls="", marker="D", color="#166c92", label="Receipt on caller tool connection"),
        Line2D([], [], ls="", marker="o", color="#087064", label="Claude finished with correct verdict"),
    ]
    fig.legend(handles=handles, loc="lower left", bbox_to_anchor=(0.055, 0.115), ncol=3,
               frameon=False, fontsize=11, labelcolor=ink)
    fig.text(0.06, 0.074, "A passing and a failing checkout per route. All four original receipts returned. Each test ran once through the 15 s audit.",
             fontsize=11, color=muted)
    fig.text(0.06, 0.029, "Handoff development benchmark   ·   github.com/AvichalDwivedi2205/handoff",
             fontsize=10, color=muted)
    fig.savefig(HERE / "recovery-timeline.png", facecolor=paper)
    plt.close(fig)


if __name__ == "__main__":
    main()
