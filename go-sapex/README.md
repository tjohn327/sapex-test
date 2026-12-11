# `go-sapex` — SAPEX-NG Adaptive Multipath Library for SCION

`go-sapex` is a standalone, zero-config-by-default Go library for robust multipath path selection, traffic splitting, congestion control, causal shared-bottleneck detection, and zero-trust failover on SCION networks with **100–500+ paths per destination**.

## Architecture

- **`pkg/graph`** — Thread-safe host-wide `HostInterfaceGraph`:
  - $O(|E|)$ directional Kaczmarz edge beliefs shared across all flows on a host
  - Dovrolis-filtered packet-pair capacity lower bounds (`q_sample < 4 ms`)
  - Host-wide SBD cache, exponential flap hold-down, and 0%-SCMP 1-RTT graph-bisection failover localization
- **`pkg/controller`** — Core SAPEX-NG decision engine (`< 100 µs` tick at 500 SCION paths):
  - Hard SCION policy pre-filters (`MinMTU`, preemptive `ExpiryDrain`, `ExcludedASes`, `AllowedISDs` geofence)
  - Unit-normalized Hypergraph Log-Det curation + Dynamic $K \in [1, K_{\max}]$ + edge-disjoint preference on large DAGs
  - BDP-aware receive-window (`W_rx`) Do-No-Harm admission gate
  - Exact $O(K\log K)$ RTT-clocked Kirchhoff latency-potential water-filling with exact adaptive TV slew cap
  - Flagship Pairwise-Coupled Paced RFC 8312 CUBIC + HyStart++ + Safe Careful Resume + clean `CCAdapter` interface (`unified`, `olia`, `aimd`)
  - Host-coordinated two-stage Walsh-Hadamard Lock-In + Identical-FIFO waveform SBD + warm-standby duplicate parking
  - Disjoint-corridor out-of-band shadow probing (`<= 2%` byte cap) + fault-isolated multipath clean-path ACK return
  - Arrival-Horizon TX-Deskew scheduler
- **`pkg/snetshim`** — Real SCION UDP/`snet` + `sciond` cooperative transport shim (with RTT-only fallback for unmodified peers)
- **`pkg/mpquic`** — Real `quic-go` (`v0.60+`) binding with `SCIONPacketConn` and zero-downtime RFC 9000 path migration (`AddPath -> Probe -> Switch`)
- **`cmd/sapex-ng`** — Real SCION client/server CLI binary

## Quick Start (Zero-Config `Auto` Default)

```go
g := graph.NewHostInterfaceGraph("1-ff00:0:110,10.110.0.1", 42)
ctrl := controller.NewController(g, controller.DefaultConfig()) // IntentAuto, CCUnified, Zero-Trust SCMP=off

// Extract SCION PathDescriptors directly from sciond snet.Paths:
descs := snetshim.ExtractDescriptors(scionPaths)
res := ctrl.Tick(controller.FlowContext{
    FlowID:        "my-flow",
    TransportMode: "cc",
    RwndPackets:   1024,
}, descs, time.Now(), nowMs)
```

## Testing & 500-Path Microbenchmark

```bash
go test -v -race ./...
go test -bench=BenchmarkTick500Paths -benchmem ./pkg/controller
```
