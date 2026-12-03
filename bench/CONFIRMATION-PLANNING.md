# What would it take to establish a completion lead?

In the healthy revision-check pilot, Handoff and scoped SSH each completed all three assignments. The project gives equal weight to clean and recoverable-fault tasks. If a future clean comparison ties, improving overall completion by five percentage points requires ten extra completions per hundred fault assignments on average. If a comparator already completes more than 95% of its assigned mix, even perfect completion cannot beat it by five points on that mix. Keep the workload weights fixed when a strong baseline reaches this ceiling. [Registered metric](../handoff-metrics-v1.md) · [Healthy pilot](revision-review/README.md)

## Sensitivity to disagreements between systems

The table gives the chance that **one** paired completion comparison both rules out equality and records a gain of at least five percentage points. Each column counts independent matched assignments. The true gains and disagreements below are hypothetical design inputs. No held-out data were used.

| Assumed true gain | Pairs on which outcomes differ | 100 pairs | 200 pairs | 400 pairs | 800 pairs |
| --- | ---: | ---: | ---: | ---: | ---: |
| 5 pp | 20% | 8.7% | 20.9% | 45.8% | 51.5% |
| 8 pp | 10% | 55.9% | 92.2% | 98.2% | 99.8% |
| 8 pp | 20% | 25.1% | 57.2% | 90.3% | 97.6% |
| 8 pp | 40% | 12.9% | 28.9% | 58.7% | 90.3% |
| 10 pp | 20% | 42.5% | 81.0% | 98.9% | >99.9% |

For illustration, allocate a one-sided family error budget of 0.05 across four contrasts, as with overall and clean comparisons against two baselines. One primary comparison therefore uses 0.0125. Given disagreement probability q and gain g, the probabilities of candidate-only and baseline-only success are (q+g)/2 and (q−g)/2. Sum over the binomial number of disagreements and the conditional number of candidate wins. Count the outcomes that pass both a one-sided exact paired sign test and the observed five-point cutoff. The table treats units as independent and identically distributed and covers just the one primary contrast. Actual workloads have balanced strata, multiple comparators and clustering. An actual release also needs the clean and policy gates. At a true five-point advantage the observed gain fluctuates around the cutoff, so even a very large study has only about a one-in-two chance of clearing that part of the rule. [Calculation with pinned dependencies](confirmation_planning.py) · [SciPy binomial test](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.binomtest.html)

Clean noninferiority can also determine the budget. For example, suppose every independent clean pair ties and no candidate-only loss occurs. A conservative one-sided upper bound on the probability of a candidate-only loss is `1 − alpha^(1/n)`. With alpha 0.0125, it first falls below 2% at **217 independent clean pairs**. This is a zero-loss illustration. It is neither a total sample requirement nor a guarantee that this many real runs establish the release gates. Repeated runs against one checkout do not supply independent project clusters.

Before funding a confirmatory run, collect a development panel of independently varied projects, directions and ordinary user workflows. Measure paired gains, losses and their clustering separately for clean and fault cases. If a substantive gap appears, use those distributions and observed task costs to plan a cluster-aware, jointly powered trial under fixed budgets. Freeze its workloads, entrants, cutoffs and analysis before opening the reserved material. If capable controls still tie, prioritize a measured reduction in setup or operator work under its own endpoint. Useful comparisons remain publishable whatever the result.

Run `uv run --python 3.12 --script bench/confirmation_planning.py` to regenerate all table values. The statistical-power skill informed the sensitivity analysis. [Kassis, Agarwal, He, Patel and Brueckner, *Scientific Agent Skills*](https://arxiv.org/abs/2609.00065)
