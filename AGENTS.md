# SAPEX-NG Scientific & Engineering Standards

Algorithm soundness comes first; manuscript drafting begins only after every P0 methodological gate is green.

## Context Pointers

- **Designing or changing any algorithm, theorem, parameter, baseline matrix, or experiment plan** -> read `.agents/skills/method-gate/SKILL.md` before writing code or running sweeps.
- **Reviewing a completed phase, algorithmic redesign, experimental freeze, or manuscript draft** -> run `.agents/skills/hostile-ton-review/SKILL.md` (three independent adversarial fresh-context subagents; default verdict is REJECT).
- **Verifying mechanical gates before any freeze or commit** -> run `python3 scripts/scientific_gate_check.py` (must exit 0; treat any red output as a hard block).

## Hard Invariants (Always Active)

1. **First-principles parameters:** Derive control/scaling laws analytically across regimes (synchronized vs. independent loss, homogeneous vs. heterogeneous RTTs). Replace empirical curve-fitted exponents with invariant formulations; if a constant remains empirical, document its derivation and freeze it prior to held-out evaluation.
2. **Falsify before building:** For every theorem, detector, or heuristic, explicitly attempt to construct a breaking counterexample against the *actual implemented code* (detrending/masking covariance, cross-path dependence, lifetime $T \ge 300$ error accumulation, opaque intra-AS + healthy visible overlap, min-plus masking, $M \in \{1, 6, 10, 50, 100\}$ flow scale). Maintain `docs/THEORY_ASSUMPTION_LEDGER.md` mapping every theorem assumption to actual code; close gaps in code or narrow the theorem.
3. **Null-power discipline:** Separate *exonerated negative* from *underpowered unknown*. An unpowered non-rejection under low SNR never justifies aggressive or uncoupled behavior.
4. **Strict train / held-out split:** Freeze all parameters and record the git commit hash in `experiments/HELDOUT_MANIFEST.json` before generating or running held-out unseen topologies, randomized bottlenecks, and simultaneous combined impairments. Editing any parameter after inspecting held-out results burns that manifest and requires generating a fresh unseen suite.
5. **Matched-oracle and single-factor ablations:** Benchmark every headline mechanism against (a) an equal-resource baseline (same path count), (b) the strongest published specialized competitor, (c) an isolated single-factor ablation (never bundled), and (d) an Oracle upper bound. Delete or demote any mechanism that fails to beat its simplest ablation.
6. **Precedence and simultaneous impairments:** Hybrid controllers require an explicit conflict-resolution precedence order and validation under simultaneous combined impairments, not leave-one-out tests alone.
7. **Sim-to-real reconciliation:** Any $>10\%$ discrepancy between `ns-3` simulation and Linux/SCION emulation blocks freeze until isolated via a parameter-matched experiment.
8. **Statistical and scholarly hygiene:** Report eligible-opportunity denominators, operational lifetime error rates, 95% confidence intervals, and Clopper–Pearson upper bounds on zero-event counts. Limit any manuscript to at most three core research questions, use neutral scientific prose, distinguish Linux emulation from WAN deployment, and provide an anonymized reproducibility artifact.
