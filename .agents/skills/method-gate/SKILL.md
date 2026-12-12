---
name: method-gate
description: >-
  Algorithmic, mathematical, and experimental design gate for SAPEX-NG. Use before
  designing or modifying any algorithm, theorem, statistical test, control law,
  parameter, baseline suite, or experiment plan, and before freezing any version
  or drafting a paper.
---

# Method Gate (Falsify-First Design Protocol)

Run every gate in order before committing to a full simulator or testbed sweep. Fix methodological flaws in the algorithm or math, never with paper wording.

## Ordered Procedure

### 1. Falsification & Counterexample Log (`falsify`)
Before implementing a mechanism or theorem, write a concrete counterexample attempt against it in `docs/THEORY_ASSUMPTION_LEDGER.md` covering:
- **Statistical tests:** linear/polynomial detrending covariance with basis vectors, missing/imputed samples, nonzero lag leakage, cross-path noise dependence (synchronized bursts, shared reverse ACK path), and cumulative operational error over $T \ge 300$ epochs ($1-(1-\alpha)^T$).
- **Bottleneck/topology inference:** co-occurring healthy visible inter-AS overlap + congested opaque intra-AS bottleneck; multiple simultaneous shared edges; min-plus masking ($p'=\{e_{\mathrm{fast}}, e_{\mathrm{slow}}\}$ hiding a fast edge); candidate-cap truncation behind access bridges.
- **Scale & collective failure:** $M \in \{1, 6, 10, 50, 100\}$ simultaneous flows sharing one bottleneck; distinguish *exonerated negative* (high self-SNR / power) from *underpowered unknown* (low SNR).
- **Congestion control regimes:** synchronized drop-tail vs. independent AQM/random loss; shallow vs. deep buffers; heterogeneous RTTs; simultaneous combined impairments (wireless loss + reverse bloat + handover + competing CUBIC/BBR).

**Completion criterion:** Every proposed mechanism and theorem has a documented counterexample stress test and either (a) a code/math fix that survives it or (b) an explicitly proven impossibility boundary.

### 2. Theorem-to-Code Assumption Ledger (`ledger`)
Update `docs/THEORY_ASSUMPTION_LEDGER.md` with a row for every assumption of every theorem:
`| Theorem | Assumption | Actual Implementation Behavior | Gap Status (CLOSED / NARROWED) |`

- Any `OPEN` gap blocks progression.
- Close gaps by upgrading the implementation (e.g., trend-orthogonal basis, masked QR, anytime-valid $e$-process, cluster-coupled envelope) or explicitly restricting the theorem statement to the exact idealized subsystem it proves.

**Completion criterion:** Zero `OPEN` gaps across all theorems; every claim matches the exact code line executing it.

### 3. First-Principles Parameterization & Precedence
- Derive scaling laws analytically so they hold across both synchronized and independent drop regimes and across $n_c \ge 1$ without curve-fitted exponents.
- When multiple control signals can fire simultaneously (e.g., wireless filter, handover detector, policer, queue envelope, L4S), write a deterministic **Precedence Table / State-Transition Diagram** specifying priority order and mutual exclusion.
- Run a minimal prototype (`tests/` or `scratch/`) testing analytical predictions and simultaneous impairments before integrating into `ns-3` or Go.

**Completion criterion:** Every new constant has a first-principles derivation or explicit frozen-prior justification; conflict precedence is documented and unit-tested under simultaneous triggers.

### 4. Matched-Oracle & Single-Factor Ablation Design (`matched-oracle`)
For every headline component, verify the evaluation plan contains all four comparisons:
1. **Equal-resource naive baseline** (identical path count $K$, e.g., 2-path Uncoupled MP-BBRv3 against 2-path SAPEX-NG).
2. **Strongest specialized published baseline** for that component (e.g., RFC 8382 / MPTCP-SBD & UMCC for SBD; Greedy-Disjoint / Jaccard / Top-$K$ / Exhaustive for curation; BALIA / OLIA / wVegas / Prague / LeoCC for CC; BLEST-alone & ECF for scheduling).
3. **Single-factor unbundled ablation** disabling *only* that component (never bundle two mechanisms under one flag).
4. **Oracle upper bound** (Oracle Path Selector, Oracle SBD) to measure the true gap to optimal.

**Completion criterion:** Every headline component earns its complexity on held-out metrics; any component that ties or loses to a simpler baseline is deleted or demoted to supporting engineering.

### 5. Strict Train / Held-Out Freeze (`held-out`)
1. Tune and debug exclusively on explicitly labeled `dev` scenarios.
2. Once parameters are finalized, commit the frozen code and record the commit SHA, parameter digest, and held-out seed/topology generator spec in `experiments/HELDOUT_MANIFEST.json`.
3. Generate and run the **held-out suite**: independently generated unseen topologies, randomized bottleneck placements (visible + opaque), scale sweeps ($M \in \{1, 6, 10, 50, 100\}$), and simultaneous combined impairments.
4. If any parameter or branch changes after inspecting held-out outputs, mark the previous manifest `BURNED` and generate a brand-new held-out topology/seed suite.

**Completion criterion:** `experiments/HELDOUT_MANIFEST.json` status is `CLEAN`, matches HEAD code hash, and all reported headline generalization numbers come from the clean held-out run.

### 6. Sim-to-Real Reconciliation & Gate Check (`reconcile`)
- Whenever `ns-3` simulation and Linux/SCION emulation diverge by $>10\%$ on any shared metric (e.g., CUBIC share, goodput, FCT), run a parameter-matched isolation experiment (identical MSS, queue packets, RTT, subflow count, CC) varying one factor at a time until the delta is quantitatively accounted for.
- Verify all metrics report exact eligible-opportunity denominators (e.g., disjoint SBD trials only, not total trials), operational lifetime error rates, 95% CIs, and Clopper–Pearson 95% upper bounds for zero-event counts.
- Run `python3 scripts/scientific_gate_check.py`.

**Completion criterion:** All sim-vs-emulation deltas $>10\%$ are quantitatively reconciled and `scripts/scientific_gate_check.py` exits 0 (`GREEN`).
