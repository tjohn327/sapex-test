---
name: hostile-ton-review
description: >-
  Adversarial fresh-context IEEE/ACM ToN peer-review panel run strictly at major
  phase-boundary freezes (Phase A prototype freeze, Phase B frozen algorithm &
  held-out/live freeze, Phase C manuscript draft freeze).
---

# Hostile ToN Fresh-Context Review Protocol

Run this panel strictly at **phase-boundary freezes** (Phase A, Phase B, Phase C), never on incremental edits. It enforces adversarial falsification across real context boundaries via three independent fresh-context `research` subagents with a **default verdict of REJECT**.

## Step 1: Deterministic Pre-Check (`red`)
Before spending reviewer tokens, verify ALL deterministic gates pass (`GREEN`):
1. `bash scripts/verify_artifact.sh` (or `python3 scripts/scientific_gate_check.py --tex <path>` for Phase C).
2. Confirm every dataset referenced in the phase freeze is committed and clean.

Fix every mechanical `FAIL` before spawning reviewers.

## Step 2: Spawn Three Independent Adversarial Subagents (In Parallel)

Invoke three separate `research` subagents in parallel so none sees another's output or this conversation's defenses. Give each subagent only exact file paths and its falsification charter below.

### Subagent 1 — `Adversarial Math & Stats Falsifier`
**Charter:** Assume every theorem, complexity bound, and statistical guarantee is broken until you fail to construct a counterexample against the *actual code*.
Attack:
1. **Statistical detectors:** Projections/detrending/imputation/lag-search covariance in code; cross-path or sample dependence under synchronized bursts or shared reverse paths; lifetime error over $T=300$ and $T=1000$ epochs.
2. **Graph & tomographic inference:** 2-path min-plus masking counterexamples; healthy visible shared edge + congested opaque intra-AS bottleneck; exact asymptotic complexity of every stage (including stratification and candidate caps).
3. **Control & scheduling theorems:** Every equilibrium/bound assumption vs. the hybrid state machine (rate-estimation error, pacing, retransmissions, discrete gating, switching dynamics). Verify every formula against code lines.
4. **Assumption Ledger:** Audit `docs/THEORY_ASSUMPTION_LEDGER.md` for omitted hidden assumptions or stale line citations.

### Subagent 2 — `Adversarial Systems & Scale Breaker`
**Charter:** Assume the algorithm fails in realistic deployment and the evaluation is overfit until proven otherwise.
Attack:
1. **Deployment at scale:** Behavior at $M \in \{1, 6, 10, 50, 100\}$ flows; confirm silence/low-SNR never uncouples fail-open.
2. **Drop-correlation & impairment stress:** Fairness across drop-tail, AQM, shallow/deep buffers, heterogeneous RTTs, and *simultaneous combined impairments*. Audit CC conflict precedence.
3. **Train / held-out integrity:** Inspect `experiments/HELDOUT_MANIFEST.json`, git log, and held-out scripts for any parameter tuning or seed overlap after freeze.
4. **Baselines & ablations:** Confirm equal-resource, strongest competitor, unbundled single-factor ablation, and Oracle upper bound for every headline mechanism; flag unjustified complexity.
5. **Sim-to-real & implementation drift:** Flag any $>10\%$ unreconciled `ns-3` vs. Linux/SCION gap, C++/Go transport divergence, or conflation of namespace emulation with WAN deployment or QUIC migration with MPQUIC.

### Subagent 3 — `Code, Statistics & Reproducibility Auditor`
**Charter:** Audit numerical integrity, statistical honesty, scholarly rigor, and artifact reproducibility.
Verify:
1. **Gate script & raw data:** Re-verify `scripts/scientific_gate_check.py` and `scripts/verify_artifact.sh`; spot-check reported numbers directly against raw JSON/CSV artifacts (monotonicity, sums, rounding).
2. **Statistical reporting:** Exact eligible-opportunity denominators (especially zero-FP claims), 95% CIs, Clopper–Pearson upper bounds, and separation of per-epoch vs. lifetime error rates.
3. **Cross-language parity & overhead:** Exact parity tolerances (never label nonzero float error "bit-exact"), probe packet/byte overhead, active-modulation cost, and CPU/memory overhead.
4. **Narrative & standards (Phase C):** At most 3 core research questions, neutral prose, accurate RFC citations (TAPS RFCs 9621/9622, RFC 6356, RFC 8382, RFC 9331, RFC 9438), explicit capability matrix, and anonymized artifact readiness.

## Step 3: Mandatory Subagent Output Format

Require every subagent to return:
1. **Falsification Attempt Log:** At least 5 concrete counterexamples or failure modes tested (file paths, line numbers, math/data checks, survived vs. broke). A review without concrete counterexamples is invalid.
2. **P0 Gate Table:** Binary `PASS` or `BLOCK` on every check in its charter.
3. **Blocking Defects:** Exact file/line/equation and required algorithmic, mathematical, or experimental fix.
4. **Verdict:** `APPROVE` (zero P0 `BLOCK`s) or `REJECT` (any P0 `BLOCK`).

## Step 4: Resolution, 2-Round Cap & Root-Cause Escalation

- **Any `BLOCK` halts progression.** Fix root causes in code, math, or experiments before re-auditing.
- **Targeted Round 2 re-audit:** After fixing Round 1 blocks, run at most ONE Round 2 re-audit covering the blocking charter(s) (or all three if fixes cross-cut multiple planes) once `verify_artifact.sh` is `GREEN`.
- **Hard 2-round cap — Root-Cause Agent instead of Round 3+:** **Never** run a 3rd fresh-context review round at the same milestone. If any High / P0 `BLOCK` still survives after Round 2, immediately spawn a dedicated **Root-Cause Agent** (fresh `research` or `self` subagent fed ONLY the surviving Round 2 High/P0 findings and exact file paths) whose sole mandate is to trace why the issue persisted across rounds—identifying the deeper architectural, mathematical, or experimental root cause rather than surface symptoms—and propose a single minimal structural fix (or escalate fundamental trade-offs to the user). Apply and verify the structural fix mechanically via `verify_artifact.sh` and targeted tests instead of spinning more review rounds.
- **Completion criterion:** Either (a) all required adversarial subagents return `APPROVE` within `<= 2` rounds with complete Falsification Attempt Logs and zero open P0 `BLOCK`s, or (b) any post-Round-2 High/P0 survivors are structurally resolved via a dedicated Root-Cause Agent and verified with `bash scripts/verify_artifact.sh` and `python3 scripts/scientific_gate_check.py` exiting 0 (`GREEN`).
