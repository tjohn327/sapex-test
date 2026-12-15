# SAPEX-NG Scientific & Engineering Standards

Algorithm soundness comes first; manuscript drafting begins only after every P0 methodological gate is green.

## Context Pointers

- **Algorithm, theorem, parameter, baseline, or experiment changes** -> read `.agents/skills/method-gate/SKILL.md` before editing code or launching sweeps.
- **Phase-boundary freeze review (Phase A / Phase B / Phase C)** -> run `.agents/skills/hostile-ton-review/SKILL.md` (three independent fresh-context subagents; max 2 rounds per milestone — dispatch a dedicated Root-Cause Agent if any High/P0 issue survives Round 2).
- **Mechanical gate verification** -> run `python3 scripts/scientific_gate_check.py --dev` during development, and `python3 scripts/scientific_gate_check.py` (exit 0 required) before any freeze or commit.

## Hard Invariants (Always Active)

1. **First-principles parameters & branch budget:** Derive control/scaling laws analytically across regimes (synchronized vs. independent loss, homogeneous vs. heterogeneous RTTs). Prefer deleting or simplifying over adding a branch; every surviving constant or branch must earn its complexity on held-out metrics and be frozen prior to held-out evaluation.
2. **Falsify before building:** For every theorem, detector, or heuristic, explicitly construct a breaking counterexample against the *actual implemented code* (detrending/masking covariance, cross-path dependence, lifetime $T \ge 300$ error accumulation, opaque intra-AS + healthy visible overlap, min-plus masking, $M \in \{1, 6, 10, 50, 100\}$ flow scale). Maintain `docs/THEORY_ASSUMPTION_LEDGER.md` in lockstep with code edits; close gaps in code or narrow the theorem.
3. **Null-power discipline:** Separate *exonerated negative* from *underpowered unknown*. An unpowered non-rejection under low SNR stays fail-closed coupled.
4. **Strict train / held-out split:** Freeze all parameters and record the git commit hash plus frozen file SHA-256s in `experiments/HELDOUT_MANIFEST.json` before generating or running held-out unseen topologies, randomized bottlenecks, and simultaneous combined impairments. Editing any parameter after inspecting held-out results burns that manifest and requires a fresh unseen seed/suite.
5. **Matched-oracle and single-factor ablations:** Benchmark every headline mechanism against (a) an equal-resource baseline (same path count), (b) the strongest published specialized competitor, (c) an isolated single-factor ablation (never bundled), and (d) an Oracle upper bound. Delete or demote any mechanism that fails to beat its simplest ablation.
6. **Precedence and simultaneous impairments:** Hybrid controllers require an explicit conflict-resolution precedence order and validation under simultaneous combined impairments, not leave-one-out tests alone.
7. **Sim-to-real reconciliation:** Reconcile every $>10\%$ discrepancy between `ns-3` simulation and live Linux/SCION emulation via parameter-matched isolation *before* full DEV sweeps or freeze.
8. **Statistical and scholarly hygiene:** Report eligible-opportunity denominators, operational lifetime error rates, 95% confidence intervals, and Clopper–Pearson upper bounds on zero-event counts. Limit any manuscript to at most three core research questions, use neutral scientific prose, distinguish Linux emulation from WAN deployment, and provide an anonymized reproducibility artifact.

## Execution Hygiene

- **Parallelize read-only work:** Dispatch parallel `research` subagents for independent code, ledger, and harness audits.
- **Single-owner live testbed:** Keep all live Linux/SCION `netns`, `tc`, and `sciond` operations strictly single-owner and sequential; tear down the testbed cleanly once live trials finish.
- **Verify locally first:** Inspect local flags, symbols, and parity tests before launching remote compute jobs.
