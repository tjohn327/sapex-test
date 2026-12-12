# `go-sapex` — SAPEX-NG v3.2 Production Go Library & SCION Multipath Binary

`go-sapex` is the production Go implementation of **SAPEX-NG v3.2**, verified bit-exact (`max |diff| = 0.000e+00`) against the canonical C++20 `ns-3.49` core (`ns3/sapex_v3_core.h`) across 11 golden-vector traces and tested under `go test -race`.

## Package Layout

- **`pkg/v3core`** — Bit-exact Go port of the SAPEX-NG v3.2 state machine:
  - `N = 1` true $O(1)$ fast path (`0%` probes) and stratified $C_{\max}=512$ scaling to $N = 2{,}880+$ SCION paths
  - Unit-normalized Hypergraph Log-Det curation + lock-free async copy-on-write background curation goroutine
  - $O(|E|\log|E|)$ edge-factorized unit-propagation hidden-gem discovery (monotonic lower bounds + narrow-edge elimination)
  - Causal Walsh–Hadamard Lock-In SBD with multi-pair Bonferroni FWER (`+0.15·ln(C(K,2))`), 5-grid pre-bottleneck shift alignment, and SCION Visibility Boundary (`E_bridge` vs. `sbl_edges`)
  - Flagship **`P1+ (MP-BBRv3-Q+)`** (SBD-coupled CUBIC envelope, Starvation-Ratchet BBR coexistence, causal wireless loss filter, zero-queue policer guard, LeoCC handover reset, two-clause RFC 9331 L4S fallback) + **`V3_ExtOliaAdapter`** external-CC seam
  - All 5 native traffic classes (`C1 Interactive`, `C2 RealtimeMedia`, `C3 Bulk`, `C4 Scavenger`, `C5 ConstantRate`) + zero-config `TrafficAuto`
  - Zero-trust default (`EnableSCMP = false`) + preemptive `ExpiryDrain` + sibling-ACK-aware `OnPathSilence`
- **`pkg/controller`** — Thread-safe `V3Controller` bridge connecting `v3core` to SCION `graph.PathDescriptor` catalogs and async COW curation
- **`pkg/graph`** — SCION path/interface descriptor types (`PathDescriptor`, `DirEdge`)
- **`pkg/snetshim`** — Real SCION UDP/`snet` + `sciond` transport shim (`TxWindow`/`RxWindow`, 64-bit cumulative/SACK bitmaps, Linux `IP_TOS`/`IP_RECVTOS` ECN & L4S `ECT(1)`/`ECT(0)` marking, `CumFwdTSN` deadline skipping, `AllowRxTS`/`AllowECN`/`AllowPeerCoop` progressive-enhancement gates)
- **`pkg/mpquic`** — Real `quic-go` (`v0.60+`) binding over SCION `snet.Path` sockets with zero-downtime RFC 9000 connection migration (`AddPath -> Probe -> Switch`)
- **`cmd/sapex-ng`** — Unified real SCION client/server and `quic-go` migration CLI binary
- **`cmd/parity-driver`** — Deterministic trace driver used by `tests/parity/test_cross_lang_parity.py`

## Quick Start

```go
cfg := controller.DefaultV3Config() // TrafficAuto, P1+ MP-BBRv3-Q+, Zero-Trust SCMP=off, AsyncCuration=true
ctrl := controller.NewV3Controller(cfg, time.Now())
defer ctrl.Close()

descs := snetshim.ExtractDescriptors(scionPaths) // from sciond snet.Paths
ctrl.SetCandidates(descs)
tickRes := ctrl.Tick(nowMs, isCBR, hasDeadline, cbrMbps, rwndPkts, pktBytes, sentPkts, remPkts, probeBytes, sfs)
```

## Testing & Microbenchmarks

```bash
go test -race -count=1 ./...
go test -bench='BenchmarkTick|BenchmarkOnAck' -benchmem ./pkg/v3core
```
