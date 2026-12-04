# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4"]
# ///
"""Plot every registered assignment and its same-checkout follow-up."""

from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from check import verify

here = Path(__file__).resolve().parent
ink, muted, paper = "#183134", "#445b60", "#faf9f4"
fig = plt.figure(figsize=(12.8, 6.5), facecolor=paper)
fig.text(
    0.05,
    0.90,
    "Recovering a test result across two cloud zones",
    size=24,
    weight="bold",
    color=ink,
)
fig.text(
    0.05,
    0.825,
    "Same Git checkout for both routes. Each assignment calls for a link cut and receiver restart after commit.",
    size=13,
    color=muted,
)
for x, t in (
    (0.05, "Direction and checkout"),
    (0.37, "Route"),
    (0.54, "Free-text test name"),
    (0.79, "Registered name"),
):
    fig.text(x, 0.685, t, size=14, color=ink, weight="bold")

for i, direction in enumerate(("a-b", "b-a")):
    first = verify(here / f"{direction}.json")
    second = verify(here / f"scoped-{direction}.json")
    assert (
        first["fixture"] == second["fixture"]
        and first["bundle_sha256"] == second["bundle_sha256"]
    )
    for j, arm in enumerate(("handoff", "ssh")):
        y = 0.588 - 0.203 * i - 0.085 * j
        if j == 0:
            state = "passing" if first["case"] == "pass" else "failing"
            fig.text(
                0.05,
                y,
                f"{direction[0].upper()} → {direction[-1].upper()}  ·  {state}",
                size=15,
                color=ink,
            )
        fig.text(
            0.37,
            y,
            "Handoff" if arm == "handoff" else "Durable SSH",
            size=14,
            color=ink,
        )
        for x, rec in ((0.54, first), (0.79, second)):
            r = next(v for v in rec["rows"] if v["arm"] == arm)
            label = "Verified" if r["passed"] else "Incomplete"
            color = "#087062" if r["passed"] else "#983d23"
            fig.text(x, y, label, weight="bold", size=15, color=color)
fig.text(
    0.05,
    0.175,
    "Verified requires the original verdict, commit and receipt in the requester session, with one destination test execution.",
    size=11.4,
    color=muted,
)
fig.text(
    0.05,
    0.105,
    "One assignment per cell. Both VM agents used Qwen2.5 14B. The follow-up reused the original fixtures.",
    size=11.4,
    color=muted,
)
fig.savefig(here / "cross-zone-recovery.png", dpi=170)
plt.close(fig)
