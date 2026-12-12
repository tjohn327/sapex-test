# Phase 1 Research Synthesis, v2.1 Audit & SAPEX-NG v3 Design Blueprint

**Branch:** `sapex-ng-v3` (branched cleanly from verified `sapex-ng` v2.1 @ `e0908d5`; `sapex-v3-transactions` preserved at `3d7c8fc`).  
**Scope:** Research foundation, v2.1 simplification audit, candidate prototype shortlist, and the Gold Evaluation Matrix for building a general-purpose, path-count-agnostic, wireless- and BBR-ready, multi-class SCION multipath controller — strictly before paper writing.

---

## 1. Locked Design Contract (Summary)

1. **User-Space App-Embeddable Library First:** Runs cleanly inside SCION applications (Go `go-sapex` + Python reference + ns-3 C++ module; zero kernel or router changes), providing a **flagship unified controller** plus a **thin adapter seam** for external transports (`quic-go`/OLIA/CUBIC) or raw SCION UDP apps.
2. **Inter-Domain SCION Realism as First-Class Default:** SCION exposes AS-level border interfaces, *not* physical links. Every traversed AS hides **multiple invisible intra-AS hops, mixed router queues (deep/shallow FIFO, CoDel, `fq_codel`, PIE), competing internal cross-traffic, and opaque internal shared bottlenecks**. Zero-trust `scmp=off` is default; **progressive enhancement** uses standard QUIC receive timestamps (`PATH_ACK_RECEIVE_TIMESTAMPS`) and optional ECN when supported, and cleanly degrades to unilateral sender-only RTT otherwise.
3. **Path-Count Agnostic (`N = 1`, `2–5`, `500–2,880+`) & Resource-Lean:** In-process shared path-belief graph by default (zero daemon required) + optional local host IPC cache. Hard efficiency budgets:
   - `N = 1`: **0%** probe overhead, `< 5 µs/tick`, `>= 98%` of single-path optimum.
   - `N = 2–5`: `< 0.5%` probe overhead, `< 15 µs/tick`, convergence `<= 3` RTTs.
   - `N = 500–2,880+`: `< 1.0%` probe overhead, `< 100 µs/tick` steady-state in Go, `< 2 MB`/destination.
4. **3-Tier Scientific Funnel (Heavy Compute on `gpuserver:/home/tony/sapex-scratch`):**
   - *Tier 1:* Rapid Python/Go mechanism prototypes & shootouts.
   - *Tier 2:* High-fidelity **multi-hop opaque intra-AS ns-3** (`ns-3.46+`, real TCP CUBIC/BBR, mixed AQM/shallow-FIFO, Wi-Fi 802.11ax / LTE / bursty fading / LEO traces).
   - *Tier 3:* **Upgraded live multi-AS SCION Linux testbed** (multi-hop internal router chains inside transit ASes, real Linux kernel CUBIC/BBR cross-traffic, `sciond`, `quic-go`, `5–10` trials per scenario).

---

## 2. Primary Peer-Reviewed & IETF Research Synthesis (2018–2026)

### 2.1 BBRv3, CUBIC Coexistence & Fundamental Starvation Laws
- **IETF CCWG BBRv3 (`draft-ietf-ccwg-bbr`):** Models bottleneck bandwidth (`bw_hi`/`bw_lo`) and propagation delay (`min_rtt`), cycles through `ProbeBW` (`DOWN` / `CRUISE` / `REFILL` / `UP`), caps inflight via `inflight_hi`, tolerates per-round packet loss up to **`LossThresh = 2%`** before multiplying bounds by **`Beta = 0.7`**, and responds to ECN via proportional marking thresholds.
- **Persistent BBRv3–CUBIC Friction (2024–2026 Empirical Studies):**
  - *Zeynali et al., ACM ANRW 2024 ("BBRv3 in the public Internet: a boon or a bane?")*: Demonstrated that with ECN enabled, a single BBRv3 flow can still capture **up to 99%** of bottleneck bandwidth against competing CUBIC flows.
  - *PAM 2024 ("Promises and Potential of BBRv3")* & *FABRIC Testbed Evaluations (IFIP/arXiv 2025–2026, "BBR's Sharing Behavior with CUBIC and Reno")*: Confirmed BBRv3 remains aggressive against CUBIC in shallow buffers (`< 1 BDP`) and multi-RTT regimes, and exhibits **startup lock-in** (*ICNC 2025, "BBRv3 Startup Behavior"*).
  - *FQ-CoDel Rescue:* Flow-queuing AQMs (`fq_codel`, CAKE) isolate flows structurally and rescue fairness, whereas shared drop-tail FIFOs and single-queue AQMs expose raw inter-CC asymmetry.
- **The Delay-Convergence Starvation Theorem (*Arun, Alizadeh & Balakrishnan, ACM SIGCOMM 2022, "Starvation in End-to-End Congestion Control"*):**
  - Proved mathematically that **any** delay-convergent CC (Vegas, Copa, BBR, Vivace) whose equilibrium queuing delay oscillation band $\delta$ is narrower than half the network's non-congestive jitter $J$ ($J > 2\delta$) is **structurally vulnerable to starvation** under realistic ACK aggregation, OS scheduling jitter, or wireless variation.
  - *Copa (Arun & Balakrishnan, USENIX NSDI 2018)* uses $\text{rate} = 1 / (\delta \cdot d_q)$ with a sliding standing-RTT filter and a **TCP-Competitive Mode** (AIMD adaptation on $\delta$ when queues fail to drain over 5 RTTs), yet without explicit jitter-floor scaling ($\delta_{\text{band}} \ge J/2$), strict delay-bounding still risks starvation under high non-congestive jitter.
- **Implication for SAPEX-NG v3:** Neither pure loss-based CUBIC (starved by BBR, crushed by 1–5% wireless loss) nor unmodified BBRv3 (bullies CUBIC in shallow/ECN queues, compounds $K\times$ in uncoupled multipath) nor strict fixed-$\delta$ delay-based CC (starves when $J > 2\delta$) is a silver bullet alone. The controller must **explicitly measure non-congestive jitter $J$**, use **delivery-rate + BDP pacing**, apply **queue-aware loss/ECN bounds** (preventing both wireless collapse *and* shallow-buffer/ECN CUBIC bullying), and **couple across SBD-confirmed bottleneck peers**.

### 2.2 Wireless, Cellular, Wi-Fi & LEO Satellite Resilience
- **LeoCC (*Tsinghua et al., ACM SIGCOMM 2025*):** Showed that CUBIC, Copa, and BBRv1–v3 all degrade on LEO satellite links (Starlink: `10–70 Mbps` swings, shifting base RTTs, `0.5–6%` random loss). LeoCC's key transport-only insight is **endpoint reconfiguration detection**: separating structural propagation-delay shifts / handovers from true queue buildup, flushing stale `min_rtt`/model state on structural shifts, and re-entering controlled pacing at `~0.5 × BDP` rather than riding stale lifetime `min_rtt` forever.
- **Cellular & Wi-Fi CC (*Verus*, *PBE-CC*, *Copa*, *L4S/Prague*):**
  - *Verus* tracks short-epoch empirical `(window -> delay)` curves to react quickly to cellular rate drops without relying on static link models.
  - *PBE-CC* demonstrates the theoretical ceiling when physical radio grants are visible — establishing why end-to-end transport over opaque wireless/inter-AS links needs **fast downward delivery-rate tracking** (never freezing `BWMbps` high!) and **smooth pacing** to avoid micro-burst drops in shallow 802.11ax/5G buffers.
  - *L4S / TCP Prague (RFC 9330/9331/9332)* proves scalable proportional ECN backoff (`ECT(1)` when available, classic `ECT(0)` fallback) keeps queuing sub-millisecond across variable wireless/access links.

### 2.3 Researched Traffic-Class Taxonomy (Grounded in IETF Standards, Not Assumed)
Instead of hard-coding three ad-hoc modes (`interactive / bulk / datagram`), primary IETF standards converge on **five canonical Internet/SCION transport classes** — anchored directly in **IETF TAPS (RFC 9621, RFC 9622, RFC 9623 — published 2025)** (`connCapacityProfile`), **RFC 4594** (DiffServ 14 service classes), **RFC 8837** (WebRTC), **MoQ (`draft-ietf-moq-transport`)**, **SCReAMv2 (`draft-ietf-ccwg-rfc8298bis-screamv2`)**, **LEDBAT++ (`draft-irtf-iccrg-ledbat-plus-plus`)**, and **RFC 8084** (UDP Circuit Breakers):

| # | Canonical Class | Primary Standard Mapping | Target SCION Applications | Key Transport Mechanics Required |
| :-: | :--- | :--- | :--- | :--- |
| **C1** | **Interactive / Transactional** | RFC 9622 `Low Latency/Interactive` (reliable); RFC 4594 `AF2x`/`CS2` | RPCs, DNS/API, financial orders, web objects, AI inference requests | Lowest base-RTT anchor, zero startup bloat, strict HoL-free gate, optional tail-loss hedging |
| **C2** | **Real-Time Conversational / Media** | RFC 8837; MoQ (`draft-ietf-moq-transport`); SCReAMv2 (`rfc8298bis`); RFC 9622 `Low Latency/Interactive` (inelastic) | WebRTC audio/video, MoQ live streaming, AR/VR, teleoperation, cloud gaming | Smooth `ref_wnd` pacing + encoder target-bitrate callback (`R_media`), jitter-bounded path subset (rejects high-skew/jitter paths), **deadline/partial-reliability skip** (no HoL stalls), L4S proportional ECN |
| **C3** | **Elastic Bulk / High-Throughput** | RFC 9622 `Default`; RFC 4594 `DF` | Scientific/CERN SCION bulk sync, CDN origin fill, ML checkpoints, file transfers | Full multi-corridor capacity aggregation across `1..2,880+` paths, hidden-gem discovery, coupled SBD fairness vs. CUBIC & BBR |
| **C4** | **Scavenger / Background** | RFC 9622 `Scavenger`; RFC 8622 `LBE`; LEDBAT++ (`draft-irtf-iccrg-ledbat-plus-plus`) | Backups, software updates, asynchronous telemetry replication | Delay-target yielding (`QD >= TARGET` -> multiplicative backoff), modified low-gain slow start, **periodic 2-RTT slowdowns every `9×` cycle** (fixes base-delay drift & latecomer advantage!) while scavenging idle capacity across diverse paths |
| **C5** | **Constant-Rate / Unreliable Datagram** | RFC 9622 `Constant-Rate Streaming`; RFC 8084 Circuit Breakers | Sensor/telemetry streams, fixed-rate broadcast UDP, non-elastic CBR | Kirchhoff water-filling + **propagation-equalized flowlet pacing** (cuts reordering depth >60% at 0% loss) + RFC 8084 circuit-breaker rate cap under persistent overload |

- **Unified Parameterization (4 Orthogonal Axes + `Auto`):** Rather than 5 separate codebases, one single controller consumes a compact 4-tuple **Traffic Policy Vector** `(w_delay, w_jitter, yield_target_ms, delivery_mode)`:
  - `w_delay` (latency vs. throughput weighting in path potential & curation),
  - `w_jitter` (jitter & RTT-skew rejection weight + pacing smoothness),
  - `yield_target_ms` (`∞` for standard C1/C3, bounded `target_q` for C2 SCReAMv2, strict low-target + periodic slowdown for C4 LEDBAT++),
  - `delivery_mode` (`reliable_ordered` | `deadline_partial` | `unreliable_equalized`).
- When an application sets no class (`Auto`), the controller cleanly infers C1 (short/app-limited RPCs) vs. C3 (sustained reliable bulk) vs. C5 (datagram) from wire behavior without brittle packet-count cliffs.

### 2.4 SCION Path Selection, Opaque Multi-Hop Intra-AS Bottlenecks & SBD
- **`draft-irtf-panrg-scion-quic-multipath` (2025/2026) & `draft-ietf-quic-multipath` + `draft-ietf-quic-receive-ts`:** Formalizes MPQUIC over SCION, path validation (`PATH_ACK`), fine-grained receive timestamps (`PATH_ACK_RECEIVE_TIMESTAMPS`), and asymmetric forward/reverse path handling (sending ACKs over fast, clean return paths).
- **Critical Gap in Existing SCION Literature (Including PANRG Draft & Path Oracle / ScionPathML):**
  - Existing guidance recommends grouping bottlenecks via **SCION AS/interface overlap** or relying on **StaticInfo metadata**.
  - Under realistic **multi-hop opaque intra-AS networks**, static AS/interface overlap fails in **both** directions:
    1. *False Coupling (Over-throttling):* Two paths sharing a transit AS or uncongested access border router often traverse completely independent internal queues/trunks downstream.
    2. *Missed Coupling (Unfairness):* Two paths using disjoint border interfaces inside a source, transit, or destination AS frequently collide on a **hidden internal router, MPLS tunnel, IXP switch, or wireless access queue** invisible to SCION interface IDs.
- **SBD Beyond RFC 8382 (2020–2026):** Modern SBD shifts from absolute delay correlation (broken by hetero RTTs) to **transient delay-slope alignment**, **spectral/band-pass filtering** of multi-hop noise, and **active orthogonal perturbation (our Walsh-Hadamard Lock-In tomography)** — which remains distribution-free across opaque multi-hop queues *provided* it runs on **unsmoothed instantaneous delay/ECN/loss residuals** (not doubly-smoothed `SRTT - MinRTT`) and handles both src/dst/transit internal bottlenecks cleanly!
- **Multipath Schedulers:** **BLEST** (receive-window blocking estimation), **ECF** (earliest completion first across heterogeneous RTTs), and **TX-Deskew** (arrival-time equalization) directly reinforce our physical BDP-`W_rx` admission gate without needing ad-hoc skew cliffs.

### 2.5 High-Fidelity Simulation Tooling (`ns-3.46+`)
- Latest stable **`ns-3.46.1` (Dec 2025) / `ns-3.47+`** ships natively with:
  - Transport: `TcpCubic` (default), `TcpBbr` (v1), `TcpLinuxReno`, `TcpVegas`, `TcpWestwoodPlus` (and we will add a clean **RFC/draft-exact `TcpBbr3`** competitor class in ns-3 so we test against **both** BBRv1 and BBRv3!).
  - Queues (`src/traffic-control`): `FqCoDelQueueDisc`, `CodelQueueDisc`, `PieQueueDisc`, `FqPieQueueDisc`, `CobaltQueueDisc`, `RedQueueDisc`, `PfifoFastQueueDisc` (including shallow 15–16 pkt drop-tail configurations and ECN/L4S marking).
  - Wireless: Native `src/wifi` (**IEEE 802.11ax / 802.11be** full PHY/MAC with OFDMA, contention jitter, rate adaptation), native `src/lte`, plus custom Gilbert-Elliott bursty fading & Starlink LEO handover/capacity-swing channel models.

---

## 3. Brutal Codebase Audit of SAPEX-NG v2.1 (Simplification Agenda)

Our fresh-context audit of `sapex_ng.py` (2,973 LOC), `go-sapex/pkg/controller/controller.go` (3,432 LOC), `go-sapex/pkg/graph/graph.go` (1,335 LOC), and `go-sapex/pkg/snetshim/snet_transport.go` (1,482 LOC) uncovered **six concrete structural weaknesses** that v3 must fix at the root:

1. **Hardcoded 10-vs-50 Mbps Scale Constants:** Over a dozen thresholds (`11 / 15 / 18 / 20 / 22 / 24 / 25 / 35 / 70 / 100 Mbps`) are baked into `graph.go`, `controller.go`, and `sapex_ng.py`. On a 5 Mbps cellular link or a 1 Gbps SCION research trunk, capacity classification and regime-shift detection break. **v3 fix:** 100% scale-free dimensionless ratios relative to observed path rates!
2. **Path-Count Cliffs (`N = 1`, `N <= 8`, `N <= 12`, `N > 20`):**
   - At `N = 1` (and whenever `N <= KMax`), `probeDue` never advances `LastShadowProbeMs` because `explorePool` is empty, forcing full slow-path ticks and allocations every 200 ms!
   - At `N = 1`, quarantining the sole path on 2 PTOs returns an **empty `res.Commands` map**, freezing cwnd/pacing updates!
   - At `N = 2–5`, `len <= 8` disables packet-pair discovery, `len <= 12` disables disjointness/hi-BW curation, and Go still runs string-keyed Cholesky Log-Det even when all `N` paths are kept.
   - **v3 fix:** Dedicated `O(1)` **`N = 1` bypass** (zero probes, zero SBD, never empties commands), smooth scale-agnostic curation (no `8/12/20` cliffs!), and fast `N <= KMax` bypass.
3. **Lifetime Monotonic `MinRTT` / `MinRelOWD` (No Sliding Window or Reconfiguration Reset):** Neither Go nor Python ever expires `MinRTTMs` or `MinRelOWDMs`. Any upward routing shift, LEO handover, or positive clock drift creates **permanent phantom queuing forever**. **v3 fix:** Sliding-window `MinRTT`/`MinRelOWD` (10s window + LeoCC-style step-shift reset when delay baseline jumps persistently without queue oscillation).
4. **Unilateral Sender-Only RTT-Only Mode Breakage:**
   - Without `rel_owd_ms`, `FwdQueueMs` falls back to doubly-smoothed `SRTT - MinRTT` (attenuating Lock-In chips and absorbing reverse-path queuing).
   - `rev_loss_sig` still triggers on forward wireless loss and **falsely undoes forward `cwnd` backoff** even when the peer ignores `ReplyHint`.
   - `sameFIFO` fallback (`shareTransitAS`) misses source/destination intra-AS bottlenecks AND false-positives on shared reverse paths in RTT-only mode.
   - Without cooperative `PairDispNs`, shadow-probed paths stay `BWMeasured = false` and get permanently penalized!
   - **v3 fix:** Explicit capability flags (`HasRxTimestamps`, `HasECN`, `HasPeerCoop`); instantaneous `RTT - WindowedMinRTT` residuals in RTT-only mode; disable `rev_loss_sig` & `sameFIFO` unless `HasRxTimestamps` is true; unilateral micro-burst delivery-rate probing without penalizing unmeasured candidates.
5. **Brittle Layered CC Hacks & Two-Phase Probe Bloat:**
   - The `QMs < 1.8/3.8 ms` wireless threshold + Retroactive Shallow-Burst Upgrade + 40+ Phase-1/Phase-2/Regime-Shift magic weights + `65..600 ms` hysteresis bonuses are fragile patches over a loss-based CUBIC core.
   - `graph.go:997` blocks downward `BWMbps` updates once `>= 25 Mbps`, leaving variable-capacity 5G/Wi-Fi estimates stale on mid-range drops (e.g., 80 → 25 Mbps).
   - **v3 fix:** Replace with a **single unified, jitter-aware CC engine** (chosen via Phase 2 shootout), online decayed capacity beliefs, and a **single unified Edge-Information-Gain prober** (one scoring rule across all scales and regime shifts!).
6. **Python ↔ Go Specification Drift:** v2.1 drifted in 10+ places (loss EWMA 6× slower in Go, HyStart++ CSS dead in Python, CUBIC coupling `1/n^4` vs `1/n`, Lock-In settling/lags, hysteresis `85ms` vs `600ms`). **v3 fix:** Single compact mathematical spec + automated **cross-language golden-vector parity test suite** (Python, Go, and ns-3 C++ must match within `1e-6` on identical event traces!).

### What We KEEP vs. What We REPLACE

| Keep & Refine (Mathematically Fundamental) | Replace / Simplify (Brittle v2.1 Workarounds) |
| :--- | :--- |
| `O(\|E\|)` Host-Shared Interface Graph + Dense Edge Interning | Hardcoded 10-vs-50 Mbps thresholds (`11..100 Mbps`) |
| Exact `O(K log K)` Kirchhoff Water-Filling + Adaptive TV Slew Cap | Pool-size step cliffs (`N <= 8`, `N <= 12`, `N > 20`) |
| Unit-Normalized Hypergraph Log-Det Curation w/ Bridge Removal | 40+ Phase-1 / Phase-2 / Regime-Shift magic weights |
| Physical BDP-`W_rx` HoL Gate + Arrival-Horizon TX-Deskew / BLEST | `QMs < 1.8/3.8 ms` wireless hack + Retroactive Burst Upgrade |
| Zero-Trust `scmp=off` Causal Failover + 1-RTT Graph Bisection | `sameFIFO` (`r_det >= 0.88`, `shareTransitAS`) fallback |
| Orthogonal Walsh-Hadamard Lock-In SBD (using instantaneous residuals) | Lifetime unexpiring `MinRTT`/`MinRelOWD` & frozen downward BW |
| Preemptive SCION Expiry Drain & Stratified `(ingress, egress)` Filter | Coarse 3-enum `Intent` (`remaining <= 150`) & ad-hoc `65..600 ms` hysteresis |

---

## 4. Phase 2 Prototype Shortlist (Head-to-Head Scientific Shootout)

Rather than guessing which congestion-control core best solves **Linux BBR coexistence + CUBIC fairness + wireless/LEO loss & jitter + shallow wired buffers** simultaneously, Phase 2 will implement and pit **3 clean, scale-free CC prototypes** (all sharing the same simplified v3 graph/telemetry/SBD/scheduler core) head-to-head against **v2.1**, **single-path CUBIC**, **single-path BBRv1/v3**, **Copa**, and **MPQUIC-OLIA**:

### Prototype P1 — `MP-BBRv3-Q` (Coupled Queue-Aware Multipath BBRv3)
- **Core Idea:** Model-based bottleneck delivery rate (`bw_hi`/`bw_lo` windowed max-filter with LeoCC-style shift reset) + windowed `min_rtt` + smooth `ProbeBW` pacing (`DOWN/CRUISE/REFILL/UP`), upgraded with **three principled fixes** for the known BBRv3 flaws found in literature:
  1. **Jitter- & Queue-Adaptive `LossThresh`:** When forward queue $q \le \max(2\text{ms}, 0.75 J)$ (empty pipe / wireless regime), tolerate random/bursty loss up to `LossThresh = 5%` before capping `inflight_hi` — thriving on Wi-Fi, 5G, and Starlink. When real queuing builds ($q > \max(4\text{ms}, 1.5 J)$ — shallow or deep wired congestion), tighten `LossThresh` smoothly down to `0.5–1.0%` with `Beta = 0.70` so it **never bullies CUBIC** in shallow buffers!
  2. **Proportional ECN Ceiling (Fixes Zeynali ANRW 2024 99% Capture):** Respond to classic ECN and L4S ECN with proportional `inflight_hi` reduction (`1 - 0.5 * ecn_alpha`) coupled by `1 / n_coupled`, preventing BBRv3's ECN starvation of CUBIC.
  3. **SBD-Coupled Probe Cadence & Inflight Cap:** Across $n_c$ Lock-In-confirmed bottleneck peers, scale `ProbeBW_UP` frequency and `inflight_hi` headroom by $1 / n_c$ (matching single-path BBRv3/CUBIC aggregate pressure on shared opaque bottlenecks, while aggregating 100% independently on disjoint corridors!).
- **Traffic-Class Integration:** C2 (Real-Time Media) clamps `pacing_gain <= 1.05` and exports `R_media = bw_lo`; C4 (Scavenger) adds LEDBAT++ `QD >= TARGET` backoff + periodic 2-RTT slowdowns every `9×` cycle.

### Prototype P2 — `MP-Copa-SF` (Starvation-Free Jitter-Scaled Delay-Gradient + Competitive Mode)
- **Core Idea:** Built directly on Arun et al. (SIGCOMM 2022) + Copa (NSDI 2018) + LeoCC (SIGCOMM 2025):
  1. **Explicit Non-Congestive Jitter Floor ($J$):** Continuously estimates $J$ from short-window standing-delay spread (`P90 - P10` over clean intervals). Sets minimum target queuing band $\delta_{\text{band}} = \max(3\text{ms}, 0.65 J)$ — directly satisfying Arun et al.'s no-starvation condition ($2\delta > J$)!
  2. **Delay-Gradient & Velocity Pacing:** Tracks standing delay gradient rather than rigid lifetime min-RTT (naturally resilient to random wireless drops and LEO baseline drifts).
  3. **Unified Competitive Mode (Against *Both* CUBIC and BBR):** Whenever standing delay fails to drain toward `min_rtt` over 4 RTTs (indicating a buffer-filling CUBIC *or* pacing-floor BBR competitor), AIMD-decreases $\delta$ (increasing aggression) bounded by SBD coupling $n_c$, smoothly matching competitor throughput — then relaxes back to ultra-low delay when alone!

### Prototype P3 — `MP-Hybrid-RateFloor` (Simplified Delay-Confirmed CUBIC-Prague + Automatic BBR-Competitor Rate Floor)
- **Core Idea:** Cleanly strips v2.1's ad-hoc patches down to jitter-normalized RFC 8312 Coupled CUBIC + L4S Prague ECN + windowed `min_rtt`, and adds **one clean BBR-coexistence mechanism**:
  - Measures sustained bottleneck delivery rate $\hat{B}$ and competitor persistence: if the path experiences steady drops/ECN while RTT remains bounded (`fq_codel` or BBR standing queue) and loss rate indicates a non-yielding rate-paced competitor, smoothly enforces a **rate-paced floor** (`min_cwnd_floor` proportional to $\hat{B} \cdot \text{RTT}_{\min} / n_c$), with an optional explicit coexistence profile (`auto | friendly | bbr-competitive`) benchmarked alongside to test whether automatic detection matches an explicit mode!

### Unified Supporting Subsystems Shared by All 3 Prototypes
1. **Single-Rule Scale-Free Path Discovery & Curation:** `N = 1` zero-overhead fast path; `N = 2..5` instant 1-RTT full verification; `N = 6..2,880+` unified Edge-Information-Gain + Unit-Propagation (using **dimensionless ratio** `bw / median_hi_bw` instead of `25 Mbps`) + smooth Hypergraph Log-Det curation (no `8/12/20` cliffs!).
2. **Windowed Telemetry + Progressive Enhancement:** Explicit `HasRxTimestamps` / `HasECN` / `HasPeerCoop` capability flags; 10s sliding `MinRTT`/`MinRelOWD` + LeoCC step-shift detector; instantaneous delay residuals for Lock-In SBD (works in both full and RTT-only modes without `sameFIFO` false positives!).
3. **Class-Aware Multipath Scheduler:** Unified Kirchhoff water-filling + BLEST/ECF arrival-horizon TX-Deskew + C2 deadline skip + C5 propagation-equalized flowlets + C4 LEDBAT++ scavenger yield.

---

## 5. The "Gold Evaluation Matrix" (Pass/Fail Scientific Bar for Phases 2–4)

Before moving to paper writing, the winning v3 controller must pass **every cell** across both **Multi-Hop Opaque Intra-AS ns-3** (Phase 3, `>=10` seeds/cell) and the **Upgraded Multi-Hop Live SCION Linux Testbed** (Phase 4, `5–10` trials/cell):

| Axis | Scenarios / Cells Tested | Quantitative Pass Criteria |
| :--- | :--- | :--- |
| **A. Path-Count Agnostic** | `N = 1`, `N = 3`, `N = 5`, `N = 500` (ns-3), `N = 2,880` (live SCION) | `N=1`: **0%** probe, `<5 µs/tick`, `>=98%` of SP optimum; `N=3–5`: `<0.5%` probe, `<15 µs/tick`, `<=3 RTT` convergence; `N=500+`: `<1%` probe, `<100 µs/tick` Go, `>=3×` SP on hidden-gem DAGs |
| **B. Multi-Hop Opaque Intra-AS** | Every traversed AS contains **2–4 hidden internal hops**, mixed queues (`FIFO`, shallow `15p`, `CoDel`, `fq_codel`, `PIE`), competing internal cross-traffic, and **invisible src/transit/dst internal shared bottlenecks** | Zero false SBD coupling on uncongested shared ASes (`FPR <= 2%`); `>=90%` recall on opaque internal bottlenecks (incl. src/dst AS!) |
| **C. BBR & CUBIC Coexistence** | Competing on shared multi-hop bottlenecks (deep FIFO, shallow 0.25-BDP FIFO, `CoDel`, `fq_codel`, `PIE`, ECN/L4S): alone, vs. **CUBIC**, vs. **Linux BBRv1 & BBRv3**, vs. **Mixed CUBIC+BBR**, `6–20` concurrent hosts | Against CUBIC: RFC 6356 parity (`<=1.15×` single-path share, never starves CUBIC even with ECN/shallow buffer); Against BBR: **30–65% share** (never starved by BBR on FIFO or `fq_codel`!) |
| **D. Wireless & Dynamic Links** | i.i.d. `1%` & `3%` loss; Gilbert-Elliott bursty fading; **ns-3 Wi-Fi 802.11ax** contention+jitter; **ns-3 LTE/5G** variable-capacity trace; **LEO Starlink** RTT/capacity step shifts; mid-flow corridor collapse + uncork | `>=3×–10×` SP CUBIC on wireless/fading without regressing shallow wired FIFO (`loss <= 5%`, RFC 6356 parity); adapts within `<=2s` to LEO handovers & mid-flow corridor flips |
| **E. All 5 Researched Traffic Classes + Mixed** | C1 Interactive RPC, C2 Real-Time Media (MoQ/WebRTC), C3 Elastic Bulk, C4 Scavenger (LEDBAT++), C5 Constant-Rate Datagram, `Auto`, plus **Simultaneous Mixed Classes** (e.g., C1+C2+C3+C4 sharing an opaque bottleneck!) | C1: p99 FCT `<= SP`; C2: p99 latency & jitter within budget, smooth rate, `>95%` on-time frames; C3: high aggregation; C4: `<10%` latency inflation on C1/C2/C3 while utilizing `>85%` idle link; C5: `>60%` reordering reduction, circuit breaker safe |
| **F. Telemetry, Security & Failure** | **Full** (`RxTS + ECN`) vs. **Unilateral RTT-only** (`no RxTS, no ECN`); Reverse ACK storm; `0%`-SCMP single & double cuts; Forged SCMP flood; SCION path expiry; Tight `W_rx` (`128–256`) & `10:1` RTT skew | RTT-only retains `>=85%` of Full goodput & safe SBD (`FPR <= 5%`); `0` expiry drops; `0` spoof impact; `<=300ms` silent cut recovery; tight `W_rx` `>= SP` (Do-No-Harm) |
| **G. Real Systems & Cross-Language Parity** | Python ↔ Go ↔ ns-3 C++ golden-vector unit tests; Go `-race`; live 19-AS SCION (`sciond` + multi-hop internal routers + `quic-go` migration) | `<1e-6` state-machine parity across languages; `0` races; `0` lost packets during live `quic-go` path migration |

---

## 6. Mandatory Engineering Workflow: Fresh-Context Review Gates

After **every major implementation milestone or architectural change** (end of Phase 2 prototypes/harness, end of Phase 3 unified Go/Python/ns-3 implementation, end of Phase 4 live multi-hop SCION testbed — and before any major commit), we run a **Fresh-Context Review Panel** consisting of at least two independent subagents spawned with clean context windows (zero sunk-cost bias from the implementation session):
1. **Fresh-Context Code, Math & Scale-Free Auditor:** Inspects actual code/diffs for hidden magic constants, `N=1`/`N<5`/`N=500+` bugs, unilateral RTT-only regressions, concurrency/memory/CPU violations, and Python↔Go↔ns-3 formula parity.
2. **Fresh-Context Adversarial Networking & Experimental Rigor Reviewer:** Audits simulation/testbed realism (multi-hop opaque intra-AS integrity, baseline fairness, zero oracle leakage, shallow-buffer/BBR/wireless/multi-class loopholes, and statistical rigor).

All blocking findings must be resolved and re-verified before advancing to the next phase or presenting the milestone check-in.

---

## 7. Concrete Phase 2 Plan (In Progress)

1. **Provision & Verify `ns-3.46+` on `gpuserver:/home/tony/sapex-scratch`:** Install/build `ns-3` with `internet`, `traffic-control`, `wifi`, `lte`, and `point-to-point` modules (zero load on this shared dev box), plus verify `TcpCubic`, `TcpBbr`, `FqCoDelQueueDisc`, `PieQueueDisc`, and `802.11ax`.
2. **Build the Multi-Hop Opaque Intra-AS Prototype Harness:**
   - Implement a fast, clean Tier-1 shootout runner (for 10-second iterations across `N ∈ {1, 3, 500}`, CUBIC/BBR, shallow FIFO, wireless/LEO, and all 5 traffic classes) AND the initial **ns-3 Multi-Hop Opaque Intra-AS Benchmark** (3 internal hops per AS, real `TcpCubic` + `TcpBbr`/`BBRv3`, `fq_codel` + shallow FIFO + `802.11ax` wireless).
3. **Run the Head-to-Head Shootout (`P1` vs. `P2` vs. `P3` vs. `v2.1` vs. SOTA Baselines):**
   - Measure every candidate on both full telemetry and unilateral RTT-only mode, plus measure parameter count and CPU/tick.
   - Check in with a brutal, transparent comparison table so we pick the **cleanest winning unified architecture** (and verify whether one automatic default suffices or an explicit BBR coexistence knob is justified by physics) before Phase 3 full implementation!
