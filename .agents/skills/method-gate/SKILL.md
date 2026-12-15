---
name: method-gate
description: >-
  Falsify-first design and verification ladder for SAPEX-NG. Use before changing
  any algorithm, theorem, statistical test, control law, parameter, baseline, or
  evaluation plan, and before freezing a release.
---

# Method Gate (Falsify-First Design & Verification Ladder)

Run every stage in order. Fix methodological flaws in the algorithm or math, never with paper wording.

## Ordered Procedure

### 1. Falsification & Ledger (`falsify`, `ledger`)
Before implementing or changing a mechanism, record a concrete counterexample attempt in `docs/THEORY_ASSUMPTION_LEDGER.md` covering:
- **Statistical tests:** detrending/masking covariance, lag leakage, cross-path dependence (synchronized bursts, shared reverse ACK paths), and lifetime error over $T \ge 300$ epochs.
- **Bottleneck/topology inference:** healthy visible overlap + congested opaque intra-AS bottleneck; multiple shared edges; min-plus masking; candidate-cap truncation behind bridges.
- **Scale & null power:** $M \in \{1, 6, 10, 50, 100\}$ flows sharing one bottleneck; separate *exonerated negative* from *underpowered unknown*.
- **Congestion control & simultaneous impairments:** synchronized drop-tail vs. independent AQM/random loss; shallow vs. deep buffers; heterogeneous RTTs; simultaneous combined triggers under an explicit precedence table.

Map every theorem assumption in `docs/THEORY_ASSUMPTION_LEDGER.md` (`| Theorem | Assumption | Actual Implementation Behavior | Gap Status (CLOSED / NARROWED) |`) to the exact code lines executing it, in the same edit as code changes.

**Completion criterion:** Zero `OPEN` gaps across all theorems; every surviving mechanism has a documented counterexample test and exact `file:line` mapping.

### 2. Trace-First Single-Factor Discipline & Branch Budget
When diagnosing a failure or tuning a mechanism:
1. **Trace first:** Capture one targeted trial trace to isolate the physical root cause before modifying code.
2. **One factor at a time:** Apply one isolated change per iteration and verify against the canary suite.
3. **Branch budget (Occam's razor):** Replace or simplify existing logic rather than stacking new thresholds. Every added parameter requires a first-principles derivation or frozen-prior justification.
4. **Same-edit parity:** Apply every core edit identically to C++20 (`ns3/sapex_v4_core.h`) and Go (`go-sapex/pkg/v4core/`), then run `g++ -Wall -Wextra -Werror`, `go -C go-sapex test -race ./...`, `python3 tests/parity/test_v4_parity.py`, and `python3 scripts/scientific_gate_check.py --dev`.

**Completion criterion:** Local C++20 compile, Go `-race`, 22-snapshot parity (`<= 1e-6`), and `--dev` gate check all pass with zero warnings.

### 3. Matched-Oracle & Single-Factor Ablation Design (`matched-oracle`)
Verify every headline component is benchmarked against all four comparisons:
1. **Equal-resource baseline** (matched path count $K$, e.g., Uncoupled MP-BBRv3).
2. **Strongest specialized competitor** (RFC 8382 & UMCC for SBD; Greedy-Disjoint & DPP for curation; OLIA, BALIA, wVegas, Prague, LeoCC for CC; BLEST & ECF for scheduling).
3. **Unbundled single-factor ablation** disabling only that component.
4. **Oracle upper bound** (Oracle Path Selector, Oracle SBD).

**Completion criterion:** Every headline mechanism beats its simplest ablation; any component that ties or loses is deleted or demoted.

### 4. Strict Verification Ladder (`smoke -> reconcile -> dev -> freeze -> held-out`)
Execute evaluations strictly in this order so compute is never wasted on unaligned binaries:
1. **10-second `fast-smoke` canary:** Run `run_dev_ablation_suite.py --mode fast-smoke` (covers all 7 `RECONCILE` subcases + core DEV scenarios) to catch regressions immediately.
2. **Live 7-pair `RECONCILE` (`<= 10%`):** Run parameter-matched `ns-3` vs. live Linux/SCION emulation (`--only RECONCILE --fresh`). Isolate any $>10\%$ delta one factor at a time (identical MSS, queue packets, RTT, pacing, overlap window; preserve authentic arrival order) before running full DEV sweeps.
3. **Full DEV + Sensitivity (`±25%`):** Run `--mode dev` and `--mode sensitivity` on labeled DEV scenarios only to verify ablations and robustness against overfitting.
4. **Cryptographic Freeze (`held-out`):** Commit all frozen code/harnesses/bridges, record `git_commit`, fresh `heldout_seed`, and SHA-256 digests in `experiments/HELDOUT_MANIFEST.json` (`status: "CLEAN"`), commit the manifest, and verify `python3 scripts/scientific_gate_check.py` exits 0 (`GREEN`).
5. **Unseen Held-Out & Live `L1–L12`:** Run the unseen post-freeze `ns-3` held-out suite (`S-HELDOUT`, `S-SCALE`, `S-COMB`, `S-SBD-LIFE`, `T2`) and live `L1–L12` with zero post-freeze code edits. Report eligible-opportunity denominators, lifetime error rates, 95% CIs, and Clopper–Pearson 95% upper bounds. Any edit after inspecting held-out outputs burns the manifest (`BURNED`) and requires a fresh unseen seed.

**Completion criterion:** All 7 `RECONCILE` pairs are `<= 10%`, `HELDOUT_MANIFEST.json` is `CLEAN` and matches `heldout_v4.json`, `scripts/verify_artifact.sh` and `scripts/scientific_gate_check.py` exit 0 (`GREEN`).
