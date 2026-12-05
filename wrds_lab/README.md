# wrds_lab

Research scripts that run on Nick's Mac against WRDS/CRSP, OptionMetrics and other history. Research only, paper only:
nothing here places an order or touches the desk server. Data and credentials never go in git.

## The standard gate for tuned rules: `gate_perm.py`

From 2026-12-05 (Nick's order), **every NEW rule with tuned parameters** must pass this gate on its research
(in-sample) data before its sealed or forward test is opened. Old trials are not re-scored with it.

What it checks (all thresholds are fixed in the module docstring, gate version 1):

1. **Permutation test with re-optimization.** The history is shuffled 1,000 times. For each shuffle, the rule's FULL
   parameter search is run again and its best in-sample score is kept. The real best must beat that distribution at
   p < 1%. This measures how good "the best of the search" looks when there is no real pattern.
2. **Plateau check.** The edge must hold at the neighboring settings: grid points one step away on any ordered
   parameter (categorical ones held fixed). At least 2 neighbors, at least 75% of them above "no edge", and their median
   at least half the best edge. One lucky setting fails.

The gate passes only if both pass with the full 1,000 shuffles. Fewer shuffles (a quick look) is reported as not
standard and never passes.

### How to apply it to a new rule

1. **Pre-register** (in the rule's module docstring and `docs/research/STRATEGY_REGISTRY.md`, before any result):
   the parameter grid (every value you will search), the in-sample statistic (higher = better, 0 = no edge, for
   example mean net return per trade or a t-stat), the shuffle (default: time order of daily returns; say `block` if
   you use blocks, or describe your own `permute`), and that `gate_perm` v1 must pass.
2. **Write the score** so it uses only what the rule could see at each decision (the gate only reorders the data; it
   cannot detect look-ahead, so the rule keeps its own no-look-ahead test). Prefer `score_grid(data, points)` that
   scores the whole grid at once.
3. **Run it on research data only:**

   ```python
   from wrds_lab.gate_perm import gate
   res = gate(research_returns, {"lookback": [5, 10, 20, 40], "z": [0.5, 1.0, 1.5]},
              score_grid=my_score_grid, checkpoint="~/trading/data/tNN/gate.json")
   ```

   Long runs: pass `checkpoint` (restart-safe, same answer as an uninterrupted run). `runtime_s` and `evals` are in the
   result; if it is too slow, vectorize the score or subsample the data, and say so in the result note.
4. **Report** `p_value`, `null_best_p99`, `real_best`, the plateau table (`plateau.neighbor_points` /
   `neighbor_scores`), `runtime_s` and the gate version in the result note and the ledger row. A gate FAIL closes the
   rule: no re-cut of the grid, the score or the shuffle after seeing it.

The gate does not replace the desk's other steps (costs, matched random entries, out-of-sample, 40 forward paper
trades, multiple-testing haircut). It is the first filter for data-mining bias in the parameter search.

Tests: `tests/test_gate_perm.py` (planted edge passes, known null fails, a one-setting spike fails the plateau,
no look-ahead in the reference rule, determinism and restart, refused inputs).
