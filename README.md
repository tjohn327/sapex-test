# SAPEX-NG v3.2 — Path-Count-Agnostic Adaptive Multipath Path Selection, Traffic Splitting & Congestion Control for SCION

**SAPEX-NG v3.2** is a general-purpose, zero-config-by-default multipath path-selection, traffic-splitting, shared-bottleneck-detection, and congestion-control engine designed for **SCION path-aware inter-domain networks** spanning **$N = 1$ to $N = 2{,}880+$ paths per destination**.

It ships with **three bit-exact cross-language implementations** verified to `0.000e+00` (C++20 ↔ Go) and `3.966e-12` (C++20 ↔ Python) across 11 multi-thousand-event golden-vector traces:
1. **Canonical C++20 `ns-3.49` core:** [`ns3/sapex_v3_core.h`](ns3/sapex_v3_core.h) & [`ns3/sapex_v3_shootout.cc`](ns3/sapex_v3_shootout.cc)
2. **Production Go v3.2 library & real SCION binary:** [`go-sapex/`](go-sapex/) (`pkg/v3core`, `pkg/controller`, `pkg/snetshim`, `pkg/mpquic`, `cmd/sapex-ng`)
3. **Clean Python 3 reference implementation:** [`sapex_v3_core.py`](sapex_v3_core.py)

---

## Core Architectural Pillars

- **Path-Count-Agnostic Scaling ($N = 1 \dots 2{,}880+$):** True $O(1)$ fast path at $N=1$ (`0.12 µs/tick`, `0%` probes, `13.7 KB`), stratified $C_{\max}=512$ candidate capping + unit-normalized **Quality-Scaled Hypergraph Log-Det (DPP)** curation (Theorem 2: $\ge 1-(1-1/(K-1))^{K-1}$ submodular guarantee) + **edge-factorized unit-propagation hidden-gem discovery** ($\le |E|$ probes under structural identifiability, strictly independent of $N$) + lock-free async copy-on-write background curation in Go.
- **Causal Walsh–Hadamard Lock-In Shared-Bottleneck Detection (SBD):** Detects both visible inter-AS bottlenecks and **opaque intra-AS bottlenecks** (source, transit, or destination AS) without router modifications, with multi-pair Bonferroni FWER control (`+0.15·ln(C(K,2))`), 5-grid asymmetric pre-bottleneck lag alignment, and SCION Visibility Boundary classification (`E_bridge` vs. avoidable `sbl_edges`).
- **Unified Flagship Transport (`P1+ MP-BBRv3-Q+`) + Clean External-CC Seam (`V3_ExtOliaAdapter`):**
  - SBD-coupled RFC 6356 + RFC 8312 CUBIC envelope for TCP fairness across $n_c = 1 \dots 4$ subflows.
  - Scale-free **Starvation-Ratchet** (`ny_hold`) for non-starvation against BBRv1/BBRv3 on deep FIFOs & AQMs (zero false triggers on CUBIC).
  - Empty-pipe + post-cut **Causal Loss-Elasticity Filter** separating random wireless loss (`3%` i.i.d., Gilbert–Elliott, 802.11ax) from shallow wired drop-tail queues and zero-queue token-bucket ISP policers.
  - **LeoCC** 1-RTT drain-probe handover reset for $\pm 30\text{--}35\text{ ms}$ LEO satellite shifts.
  - Two-clause **RFC 9331 L4S DualPI2 / Classic CoDel fallback** validated on real Linux 7.0 `tc qdisc dualpi2` and `codel`.
- **Five Native Traffic Classes + Zero-Config `Auto` Inference:** `C1 Interactive`, `C2 RealtimeMedia` (SCReAMv2-style cap + PR-SCTP `CumFwdTSN` deadline skipping), `C3 Bulk`, `C4 Scavenger` (LEDBAT++), and `C5 ConstantRate` (exponentiated-gradient splitting + adaptive TV slew bound + RFC 8084 circuit breaker).
- **Zero-Trust Security & Progressive Enhancement:** `EnableSCMP = false` by default (immune to forged unauthenticated SCMP floods; 0%-SCMP causal failover + proactive `ExpiryDrain`), and 4-tier graceful degradation down to unmodified non-cooperative RFC 9000 peers (RTT-only mode retains `97.8%–100.1%` of full performance).

---

## Quick Verification (One Command)

Run Go `-race` tests, the 11-trace C++20 ↔ Go ↔ Python golden-vector parity suite, and frozen dataset integrity checks:

```bash
./scripts/verify_artifact.sh
```

---

## Repository Map

| Path | Description |
| :--- | :--- |
| [`ns3/sapex_v3_core.h`](ns3/sapex_v3_core.h) | Canonical C++20 SAPEX-NG v3.2 core |
| [`ns3/sapex_v3_shootout.cc`](ns3/sapex_v3_shootout.cc) | High-fidelity `ns-3.49` Tier-2 & LOO/Sensitivity/SNR evaluation harness |
| [`go-sapex/`](go-sapex/) | Production Go v3.2 library, `snet`/`sciond` transport, `quic-go` v0.60 migration & CLI |
| [`sapex_v3_core.py`](sapex_v3_core.py) | Reference Python v3.2 implementation (parity-locked to C++20 & Go) |
| [`tests/parity/test_cross_lang_parity.py`](tests/parity/test_cross_lang_parity.py) | 11-trace C++20 ↔ Go ↔ Python golden-vector parity suite |
| [`experiments/v3_shootout/`](experiments/v3_shootout/) | Frozen `ns-3.49` runners & JSON archives (`2,730` Tier-2 + `35` CPU + `1,810` ablation/sensitivity/SNR) |
| [`testbed/`](testbed/) | 19-AS live Linux 7.0 SCION v0.11 testbed provisioner (`77` daemons, `2,880` paths) & `L1–L12` runner |
| [`experiments/phase4_testbed/`](experiments/phase4_testbed/) | Unified single-binary live Linux 7.0 SCION dataset (`testbed_v32_results.json`) |
| [`docs/THEORY_AND_PROOFS.md`](docs/THEORY_AND_PROOFS.md) | Formal proofs of Theorems 1–4 quantitatively validated against frozen data |
| [`docs/PHASE1_RESEARCH_AND_DESIGN.md`](docs/PHASE1_RESEARCH_AND_DESIGN.md) | Phase 1 literature review, design architecture, and Gold Evaluation Matrix |
| [`docs/PHASE2_SHOOTOUT_REPORT.md`](docs/PHASE2_SHOOTOUT_REPORT.md) | Phase 2 frozen `2,730`-run `ns-3.49` shootout + `1,810`-run ablations/sensitivity/SNR |
| [`docs/PHASE3_IMPLEMENTATION_REPORT.md`](docs/PHASE3_IMPLEMENTATION_REPORT.md) | Phase 3 Go/Python/C++ parity, `-race` verification & Go benchmarks |
| [`docs/PHASE4_TESTBED_REPORT.md`](docs/PHASE4_TESTBED_REPORT.md) | Phase 4 live 19-AS Linux 7.0 SCION v0.11 testbed report (`L1–L12`) |

See [`README_REPRODUCE.md`](README_REPRODUCE.md) for full artifact reproduction instructions and [`go-sapex/README.md`](go-sapex/README.md) for Go library usage.
