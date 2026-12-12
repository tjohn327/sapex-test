---
name: hostile-ton-review
description: >-
  Adversarial fresh-context peer-review protocol modeled on a strict IEEE/ACM
  Transactions on Networking panel. Use after every major algorithmic redesign,
  theory/proof update, experimental freeze, or manuscript draft before proceeding
  to the next phase or declaring readiness.
---

# Hostile ToN Fresh-Context Review Protocol

Consistency checks miss fundamental methodological bugs. This protocol enforces **adversarial falsification** across real context boundaries: spawn three independent fresh-context `research` subagents that start cold (zero author rationalization) with a **default verdict of REJECT**.

## Step 1: Run Deterministic Pre-Check (`red`)
Execute `python3 scripts/scientific_gate_check.py` (passing `--tex <path>` if reviewing a manuscript). Fix every mechanical `FAIL` before spending reviewer tokens.

## Step 2: Spawn Three Independent Adversarial Subagents (In Parallel)

Invoke three separate `research` subagents in parallel so none sees another's output or this conversation's defenses. Give each subagent only the exact file paths to inspect and its specific falsification charter below.

### Subagent 1 — `Adversarial Math & Stats Falsifier`
**Charter:** Assume every theorem, complexity bound, and statistical guarantee is broken until you fail to construct a counterexample against the *actual code*.
Must actively attempt to break:
1. **Statistical detectors:** Check projections/detrending/imputation/lag-search covariance in code; check whether independence between paths or samples can fail under synchronized bursts or shared reverse paths; compute connection-lifetime error over $T=300$ and $T=1000$ epochs.
2. **Graph & tomographic inference:** Attempt a 2-path counterexample where an edge is covered without certifying capacity (min-plus masking), and a counterexample combining a healthy visible shared edge with a congested opaque intra-AS bottleneck. Verify asymptotic complexity of every stage (including catalog sorting/stratification and candidate caps).
3. **Control & scheduling theorems:** Compare every equilibrium/bound assumption against the actual hybrid state machine (rate-estimation error, pacing, retransmissions, discrete gating, switching dynamics). Verify every formula against code lines.
4. **Assumption Ledger:** Audit `docs/THEORY_ASSUMPTION_LEDGER.md` for hidden assumptions omitted from the ledger.

### Subagent 2 — `Adversarial Systems & Scale Breaker`
**Charter:** Assume the algorithm fails in realistic deployment and the evaluation is overfit until proven otherwise.
Must actively attack:
1. **Deployment at scale:** Check behavior at $M \in \{1, 6, 10, 50, 100\}$ flows sharing a bottleneck. Verify whether silence/low-SNR is ever misread as independence.
2. **Drop-correlation & impairment stress:** Check fairness across synchronized drop-tail, independent AQM, shallow/deep buffers, heterogeneous RTTs, and *simultaneous combined impairments*. Audit the CC precedence spec for conflicting triggers.
3. **Train / held-out integrity:** Inspect `experiments/HELDOUT_MANIFEST.json`, git log, and scripts for parameter tuning after held-out exposure (overfitting / smoke-test leakage).
4. **Baselines & ablations:** Verify every headline claim has an equal-resource baseline (matched path count), strongest published competitor, isolated single-factor ablation (unbundled), and Oracle upper bound. Flag any mechanism whose complexity is not justified by empirical gain.
5. **Sim-to-real & implementation drift:** Flag any $>10\%$ unreconciled gap between `ns-3` and Linux/SCION emulation, any unstated divergence across C++/Go/Python transports, or any conflation of namespace emulation with WAN deployment or QUIC migration with MPQUIC.

### Subagent 3 — `Code, Statistics & Reproducibility Auditor`
**Charter:** Audit numerical integrity, statistical honesty, scholarly rigor, and artifact reproducibility.
Must verify:
1. **Gate script & raw data:** Re-verify `scripts/scientific_gate_check.py` output and spot-check reported numbers directly against raw JSON/CSV artifacts (including monotonicity claims, table sums, rounding).
2. **Statistical reporting:** Check exact eligible-opportunity denominators (especially on zero-FP claims), 95% CIs, Clopper–Pearson upper bounds, and separation of per-epoch vs. per-connection-hour error rates.
3. **Cross-language parity & overhead:** Check exact parity tolerances (never label nonzero float error "bit-exact"), probe packet/byte overhead, active-modulation latency/goodput cost, and end-to-end CPU/throughput overhead.
4. **Narrative & standards (when manuscript is present):** Verify focus on at most 3 core research questions, neutral non-promotional prose, accurate RFC/standards citations (e.g., TAPS RFCs 9621/9622, RFC 6356, RFC 8382), explicit capability matrix, and anonymized artifact readiness.

## Step 3: Mandatory Subagent Output Format

Require every subagent to return:
1. **Falsification Attempt Log:** At least 5 concrete counterexamples or failure modes tested (with file paths, line numbers, math/data checks, and whether the system survived or broke). A review without concrete attempted counterexamples is invalid and must be re-run.
2. **P0 Gate Table:** Binary `PASS` or `BLOCK` on every check in its charter.
3. **Blocking Defects:** Exact file/line/equation and required algorithmic, mathematical, or experimental fix.
4. **Verdict:** `APPROVE` (zero P0 `BLOCK`s) or `REJECT` (any P0 `BLOCK`).

## Step 4: Resolution & Re-Audit Loop

- **Any `BLOCK` halts progression.** Fix the root cause in code, math, or experiments—never mask a methodological flaw with prose caveats alone.
- After fixes, run a fresh round of subagents covering every previously blocked area plus `scripts/scientific_gate_check.py`.
- **Completion criterion:** All three independent adversarial subagents return `APPROVE` with complete Falsification Attempt Logs, zero open P0 `BLOCK`s, and `scripts/scientific_gate_check.py` exits 0 (`GREEN`).
