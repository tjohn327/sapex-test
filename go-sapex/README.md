# `go-sapex` — SAPEX-NG v4.0 Production Go Library & SCION Multipath Binary

`go-sapex` is the production Go implementation of **SAPEX-NG v4.0**, verified to cross-language numeric parity (`tol <= 1e-6`) against the canonical C++20 `ns-3.49` core (`ns3/sapex_v4_core.h`) across 29 non-vacuous golden-vector snapshots (`tests/parity/test_v4_parity.py`) and tested under `go test -race`.

## Package Layout

- **`pkg/v4core`** — Cross-language numeric parity Go port of the SAPEX-NG v4.0 4-plane state machine (`Plane A > Plane B > Plane C > Plane D`):
  - `N = 1` true $O(1)$ fast path (`0%` probes) and deterministic $O(N + \sum |E|)$ radix stratification (`<= 512` candidates) scaling to $N = 2{,}880+$ SCION paths
  - Single-start tier-pruned SBD/SBL-aware greedy edge-disjoint curation (`CurateWorkingSet`, with `DppV32` retained strictly as an ablation baseline)
  - Synchronous 2-witness directed-edge Min-Plus Peeling (`RecomputeMinPlusPeeling`) with per-path 12 s TTL and uncongested witness protection
  - Pure Ville-exact Anytime-Valid Active SBD: trend-orthogonal Walsh–Hadamard ($\mathcal{W}_{16}$) Active Lock-In $e$-processes (projecting shifted `self` and `nuisance` rows, exact null $\mathbb{E}_{H_0}[E] \equiv 1.000000$, full $\alpha$ budget) + fail-closed two-sided power-parity & Boxcar-4 OOG skew exoneration + fail-closed `UnderpoweredUnknown` coupling + directed fractional edge suspicion
  - Two-tier Cluster-Unified CC (`P3 -> P4 -> P5`): fail-closed finite-lease `MinimalWirelessGuard` (quartz-detrended ANOVA + Lindley + Nyquist guard), unmodified RFC 9438 Cluster CUBIC (`CE-7` 3-zone shallow/deep-queue separation) + stateless RFC 6356/9438 $f_c$ coupling for `UnderpoweredUnknown` peers, RFC 9331 `L4S_PRAGUE` (`prague_alpha = 1.0`, fallback to `P5_BBRv3` unless deep queue), full IETF BBRv3 (`inflight_hi`/`inflight_lo`/`bw_lo` + native Classic ECN handling), plus `SapexV4_ExtOlia` external-CC seam and matched published baselines
  - All 5 native traffic classes (`C1 Interactive`, `C2 RealtimeMedia`, `C3 Bulk`, `C4 Scavenger` LEDBAT++ with modified slow start, `C5 ConstantRate` with RFC 8084 circuit breaker) + zero-config `TrafficAuto`
  - Zero-trust default (`EnableSCMP = false`) + proactive expiry draining + sibling-ACK-aware `OnPathSilence` + Plane B `2.5*srtt` drain-confirmed LEO handover resets
- **`pkg/controller`** — Thread-safe `V4Controller` bridge (`v4bridge.go`) connecting `v4core` to SCION `graph.PathDescriptor` catalogs and clock-offset-invariant CBR equalization
- **`pkg/graph`** — SCION path/interface descriptor types (`PathDescriptor`, `DirEdge`)
- **`pkg/snetshim`** — Real SCION UDP/`snet` + `sciond` transport shim (`snet_transport.go`, `window.go`, `wire.go`, `ecn_linux.go`) with exact `2 x 1024B` packet-pair probes, lock-free control ticks, in-order BLEST + Min-RTT scheduling, DRR weighted CBR interleaving + arrival-time equalization, and `IP_TOS`/`IP_RECVTOS` ECN/L4S marking
- **`pkg/mpquic`** — Real `quic-go` binding over SCION `snet.Path` sockets with zero-downtime RFC 9000 connection migration (`AddPath -> Probe -> Switch`)
- **`cmd/sapex-ng`** — Unified real SCION client/server and `quic-go` migration CLI binary
- **`cmd/parity-driver-v4`** — Deterministic trace driver used by `tests/parity/test_v4_parity.py`

## Testing

```bash
go test -race -count=1 ./...
```
