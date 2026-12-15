# SAPEX-NG v4.0 — Path-Count-Agnostic Multipath Selection, Anytime-Valid Causal SBD, and Cluster-Unified Congestion Control for SCION

**SAPEX-NG v4.0** is an endpoint-only, zero-config-by-default multipath path-selection, shared-bottleneck detection, and cluster-unified congestion-control framework for **SCION path-aware inter-domain networks** spanning **$N = 1$ to $N = 2{,}880+$ candidate paths per destination**.

It ships with **two cross-language production cores** verified to `tol <= 1e-6` numeric parity across 29 non-vacuous multi-regime golden-vector snapshots (`tests/parity/test_v4_parity.py`):
1. **Canonical C++20 `ns-3.49` core & shootout harness:** [`ns3/sapex_v4_core.h`](ns3/sapex_v4_core.h) & [`ns3/sapex_v4_shootout.cc`](ns3/sapex_v4_shootout.cc)
2. **Production Go v4.0 library & live SCION binary:** [`go-sapex/`](go-sapex/) (`pkg/v4core`, `pkg/controller`, `pkg/snetshim`, `pkg/mpquic`, `cmd/sapex-ng`)

---

## Core 4-Plane Architecture (`Plane A > Plane B > Plane C > Plane D`)

- **Plane A — Scheduling & Safety (`P1`):** Scale-free receive-window HoL admission gate ($\tau_b > 1.15\,\tau_a$) with 64-byte verification probes for unverified secondary working-set members, in-order BLEST + Min-RTT scheduling (`ns-3` & Go parity), and RFC 8084 sustained-loss circuit breaking for `C5` constant-rate streams.
- **Plane B — Zero-Trust Physical Failover & Handover (`P2`):** `EnableSCMP = false` by default (immune to forged unauthenticated SCMP floods), causal sibling-ACK-aware silence failover (`OnPathSilence`), proactive path-expiry draining, and bidirectional drain-confirmed LEO handover baseline resets (`2.5 * srtt_ms` post-drain filtering) strictly preempting Plane C probes.
- **Plane C — Two-Tier Cluster-Unified Congestion Control (`P3 -> P4 -> P5`):**
  - **P3 (`MinimalWirelessGuard`):** Fail-closed, finite-lease (`15 s` lease, `17.5 s` hard cap) scale-free empty-pipe causal wireless loss exoneration (`EmptyPipeThreshMs = max(0.25, 2*pkt_ser, 5*sigma_med)`, quartz-detrended ANOVA + Lindley `rho1/z_rho` + Nyquist aliasing guard), unconditionally cutting on non-empty standing-queue drops and preserving `STARTUP` or entering `PROBE_BW_UP` (`1.25x`) on affirmative empty-pipe exoneration.
  - **P4 (Exact RFC 9438 Cluster CUBIC & RFC 9331 L4S Prague):** Zero empirical $n_c$ exponents ($C_0 = 0.4, \beta_0 = 0.7$ per confirmed `Shared` cluster under `CE-7` 3-zone shallow/deep-queue separation), stateless RFC 6356/9438 $f_c$ coupling across `UnderpoweredUnknown` peer `P4_CUBIC` clusters, state-preserving cluster splits/merges, and DualPI2 / Classic CoDel ECN fallback (`prague_alpha = 1.0` init, updated once/round, falling back to `P5_BBRv3` unless deep queue).
  - **P5 (IETF Draft BBRv3 Cluster CC):** Single shared cluster pacer/estimator per confirmed `Shared` cluster with full `inflight_hi`/`inflight_lo`/`bw_lo`, native RFC 3168 Classic ECN handling, and `1%` Cruise margin.
- **Plane D — Scalable Path Discovery, Peeling & Anytime-Valid Active SBD:**
  - $O(1)$ fast path at $N = 1$ (`0%` probe overhead); deterministic $O(N + \sum |E|)$ radix stratification (`<= 512` candidates) at large $N$.
  - Synchronous fixed-point 2-witness directed-edge **Min-Plus Peeling** over a per-path 12 s TTL observation map with uncongested witness protection (`allow_upper`) and `max/min >= 1.80` differentiation.
  - Single-start tier-pruned SBD/SBL-aware greedy edge-disjoint curation (`CurateWorkingSet`, with `0.85x` same-tier RTT hysteresis; DPP deleted per Occam's razor and retained strictly as the `DppV32` ablation baseline).
  - **Anytime-Valid Active SBD:** Pure Ville-exact trend-orthogonal Walsh–Hadamard ($\mathcal{W}_{16}$) Active Lock-In $e$-processes (projecting shifted `self` and all `nuisance` rows, exact null $\mathbb{E}_{H_0}[E] \equiv 1.000000$, full $\alpha$ budget + fixed-$K_{\max}$ Bonferroni; Passive $\mathbb{Z}_{17}$ deleted per DEV kill-switch) + fail-closed two-sided power-parity + 600-tick Boxcar-4 OOG skew exoneration + fail-closed `UnderpoweredUnknown` RFC 6356/9438 $f_c$ coupling + **directed** fractional edge suspicion with concurrent-throughput-gated sibling exoneration.

---

## Quick Verification (One Command)

Run strict C++20 header checks, Go `-race` tests, the 29-snapshot C++20 <-> Go numeric parity suite, automated scientific gate checks (`scripts/scientific_gate_check.py`), and frozen v4.0 dataset integrity checks:

```bash
./scripts/verify_artifact.sh
```

---

## Repository Map

| Path | Description |
| :--- | :--- |
| [`ns3/sapex_v4_core.h`](ns3/sapex_v4_core.h) | Canonical C++20 SAPEX-NG v4.0 4-plane core |
| [`ns3/sapex_v4_shootout.cc`](ns3/sapex_v4_shootout.cc) | Packet-level `ns-3.49` DEV, Held-Out, Scale (`M=1..100`), Combined-Impairment, Lifetime SBD & Reconciliation harness |
| [`go-sapex/`](go-sapex/) | Production Go v4.0 library (`pkg/v4core`), `snet`/`sciond` transport, `quic-go` migration & `cmd/sapex-ng` |
| [`tests/parity/test_v4_parity.py`](tests/parity/test_v4_parity.py) | 29-snapshot C++20 <-> Go cross-language numeric parity suite (`tol <= 1e-6`) |
| [`scripts/scientific_gate_check.py`](scripts/scientific_gate_check.py) | Automated ledger, cryptographic freeze manifest, core-guard & sim-to-live reconciliation checker |
| [`docs/THEORY_ASSUMPTION_LEDGER.md`](docs/THEORY_ASSUMPTION_LEDGER.md) | Formal adversarial falsification log & 1-to-1 theory-to-code assumption ledger |
| [`experiments/HELDOUT_MANIFEST.json`](experiments/HELDOUT_MANIFEST.json) | Cryptographic pre-freeze manifest (`git_commit`, `heldout_seed`, SHA-256 hashes of frozen cores & harnesses) |
| [`experiments/SIM_LIVE_RECONCILIATION.json`](experiments/SIM_LIVE_RECONCILIATION.json) | Parameter-matched `ns-3.49` vs. live 19-AS Linux/SCION reconciliation manifest (`<= 10%` across all 7 pairs) |
| [`experiments/v4_eval/`](experiments/v4_eval/) | Frozen DEV ablation/sensitivity, strictly unseen post-freeze held-out, live testbed, and raw reconciliation JSON archives |
| [`testbed/`](testbed/) | 19-AS live Linux/SCION testbed provisioner (`setup_scion_100paths.py`) & `RECONCILE` / `L1–L12` runner (`run_v4_testbed_eval.py`) |

See [`README_REPRODUCE.md`](README_REPRODUCE.md) for complete build and artifact reproduction instructions.
