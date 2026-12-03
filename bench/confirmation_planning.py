# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy==2.5.3", "scipy==1.18.1"]
# ///
"""Operating characteristics of one completion contrast in a simplified paired design."""

import math

import numpy as np
from scipy.stats import binom


def gate_probability(n, gain, discordance, contrasts=4):
    if not 0 <= abs(gain) <= discordance <= 1 or discordance == 0:
        raise ValueError("Invalid paired probabilities")
    # Conditional on d disagreements, W have only the candidate pass.
    d = np.arange(n + 1)
    alpha = 0.05 / contrasts
    # With W wins and d-W losses, the deployed rule needs (2W-d)/n >= .05.
    net_min = (n + 19) // 20
    count_cutoff = (d + net_min + 1) // 2
    sig_cutoff = binom.isf(alpha, d, 0.5).astype(int) + 1
    cutoff = np.maximum(count_cutoff, sig_cutoff)
    probability_win = (discordance + gain) / (2 * discordance)
    return float(
        np.dot(binom.pmf(d, n, discordance), binom.sf(cutoff - 1, d, probability_win))
    )


def zero_loss_clean_pairs(contrasts):
    # P(no candidate-only loss) = (1-p)^n. Strictly exclude a 2% loss rate.
    return math.floor(math.log(0.05 / contrasts) / math.log1p(-0.02)) + 1


if __name__ == "__main__":
    print(
        "True gain, total disagreement, probability of clearing one contrast at n=100/200/400/800"
    )
    for gain, disagreement in (
        (0.05, 0.2),
        (0.08, 0.1),
        (0.08, 0.2),
        (0.08, 0.4),
        (0.10, 0.2),
    ):
        values = [gate_probability(n, gain, disagreement) for n in (100, 200, 400, 800)]
        print(f"{gain:.0%}, {disagreement:.0%}:", " ".join(f"{p:.1%}" for p in values))
    for contrasts in (1, 2, 4, 6):
        print(
            f"Zero-loss clean scenario, {contrasts} contrasts: {zero_loss_clean_pairs(contrasts)} pairs"
        )
