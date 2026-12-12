package v3core

import (
	"math"
	"sort"
	"testing"
	"time"
)

func build500Paths() []ScionPathInfo {
	paths := make([]ScionPathInfo, 0, 500)
	pid := 0
	for a := uint32(0); a < 4; a++ {
		for b := uint32(0); b < 5; b++ {
			for c := uint32(0); c < 5; c++ {
				for d := uint32(0); d < 5; d++ {
					edges := []ScionEdge{
						{ASU: 1, IFU: uint16(1 + a), ASV: 110 + a, IFV: 1},
						{ASU: 110 + a, IFU: uint16(2 + b), ASV: 120 + b, IFV: uint16(1 + a)},
						{ASU: 120 + b, IFU: uint16(2 + c), ASV: 130 + c, IFV: uint16(1 + b)},
						{ASU: 130 + c, IFU: uint16(2 + d), ASV: 140 + d, IFV: uint16(1 + c)},
						{ASU: 140 + d, IFU: 2, ASV: 201, IFV: uint16(1 + d)},
					}
					lat := 20.0
					if a >= 2 && b >= 3 && c >= 3 && d >= 3 {
						lat = 60.0 // misleading StaticInfo on hidden gems
					}
					paths = append(paths, ScionPathInfo{
						PathID:          pid,
						DstAS:           201,
						DirEdges:        edges,
						ExpiryMs:        math.Inf(1),
						StaticLatencyMs: lat,
						StaticBWMbps:    -1.0,
						MTU:             1472,
					})
					pid++
				}
			}
		}
	}
	return paths
}

func TestSplitMix64Determinism(t *testing.T) {
	r := NewSplitMix64(42)
	u0 := r.NextU64()
	u1 := r.NextU64()
	if u0 == 0 || u1 == 0 || u0 == u1 {
		t.Fatalf("unexpected SplitMix64 outputs: %x, %x", u0, u1)
	}
	r2 := NewSplitMix64(42)
	if r2.NextU64() != u0 || r2.NextU64() != u1 {
		t.Fatalf("SplitMix64 not reproducible")
	}
}

func TestN1FastPathAndPolicerGuard(t *testing.T) {
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV3Controller(cfg)
	p0 := ScionPathInfo{
		PathID: 0, DstAS: 99,
		DirEdges: []ScionEdge{{1, 1, 20, 1}, {20, 2, 99, 2}},
		ExpiryMs: math.Inf(1), StaticLatencyMs: 22.0, MTU: 1500,
	}
	ctrl.SetPaths([]ScionPathInfo{p0})
	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 45.0, MinRTTMs: 45.0, LatestRTTMs: 45.0}
	sfs := map[int]SubflowRuntime{0: sf}
	probes := ctrl.SelectPathWeights(0.0, false, false, 0, 0, 1400, 0, 0, 0, sfs)
	if len(probes) != 0 || len(ctrl.Weights) != 1 || ctrl.Weights[0] != 1.0 {
		t.Fatalf("N=1 fast path failed: probes=%d weights=%v", len(probes), ctrl.Weights)
	}

	// Round 0 warmup (ts=10..55), then Round 1 policer wall (45 ACKs + 10 drops in empty 2p queue -> 18.2% >= 12% in 55 pkts!)
	for i := 0; i < 90; i++ {
		ts := 10.0 + float64(i)*1.0
		ctrl.OnAck(0, ts, 45.0, 22.5, false, 1400, -1, ts-45.0, false, false, false, 0, uint64(i), 0, sf, sfs, 1)
	}
	for i := 0; i < 10; i++ {
		ts := 100.5 + float64(i)*0.2
		ctrl.OnLoss(0, ts, ts-45.0, 1400, false, false, 90, 0)
	}
	// Close Round 1 at ts=106ms (> 45ms after Round 1 started at ts=55ms)
	ctrl.OnAck(0, 106.0, 45.2, 22.7, false, 1400, -1, 61.0, false, false, false, 0, 100, 0, sf, sfs, 1)
	ce := ctrl.CCState[0]
	if ce.PolicerUntilMs <= 106.0 {
		t.Fatalf("expected token-bucket policer guard to engage, PolicerUntilMs=%.1f hits=%d", ce.PolicerUntilMs, ce.PolicerHits)
	}
}

func TestSiblingAckAwarePathSilenceAndZeroTrustSCMP(t *testing.T) {
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV3Controller(cfg)
	sharedBridge := ScionEdge{1, 1, 10, 1}
	p0 := ScionPathInfo{
		PathID: 0, DstAS: 99,
		DirEdges: []ScionEdge{sharedBridge, {10, 2, 20, 1}, {20, 2, 99, 1}},
		ExpiryMs: math.Inf(1), StaticLatencyMs: 20.0, MTU: 1500,
	}
	p1 := ScionPathInfo{
		PathID: 1, DstAS: 99,
		DirEdges: []ScionEdge{sharedBridge, {10, 3, 21, 1}, {21, 2, 99, 2}},
		ExpiryMs: math.Inf(1), StaticLatencyMs: 20.0, MTU: 1500,
	}
	ctrl.SetPaths([]ScionPathInfo{p0, p1})

	// Zero-trust SCMP-off default MUST ignore forged SCMP!
	ctrl.OnScmpInterfaceDown(UndirectedEdge(p0.DirEdges[1]), 100.0)
	if ctrl.Graph.IsEdgeQuarantined(UndirectedEdge(p0.DirEdges[1]), 100.0) {
		t.Fatalf("Zero-trust SCMP-off should have ignored SCMP alert")
	}

	// Path 1 ACKs live at t=500ms (proving sharedBridge is alive!), while Path 0 goes silent at t=520ms.
	sf := SubflowRuntime{Inflight: 10, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40.0, MinRTTMs: 40.0, LatestRTTMs: 40.0}
	sfs := map[int]SubflowRuntime{0: sf, 1: sf}
	ctrl.OnAck(1, 500.0, 40.0, 20.0, false, 1400, -1, 460.0, false, false, false, 0, 10, 0, sf, sfs, 1)
	if !ctrl.OnPathSilence(0, 520.0, 1400) {
		t.Fatalf("expected OnPathSilence to quarantine dead edges of path 0")
	}
	if ctrl.Graph.IsEdgeQuarantined(UndirectedEdge(sharedBridge), 525.0) {
		t.Fatalf("sibling-ACK-aware OnPathSilence collaterally quarantined live sharedBridge!")
	}
	if !ctrl.Graph.IsEdgeQuarantined(UndirectedEdge(p0.DirEdges[1]), 525.0) {
		t.Fatalf("expected un-ACKed dead edge of path 0 to be quarantined")
	}
}

func TestAsyncCurationDynamicSetPathsRace(t *testing.T) {
	paths := build500Paths()
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV3Controller(cfg)
	ctrl.SetPaths(paths)
	ctrl.EnableAsyncCuration()
	defer ctrl.Close()

	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40.0, MinRTTMs: 40.0, LatestRTTMs: 40.0}
	sfs := map[int]SubflowRuntime{}
	for i := 0; i < 8; i++ {
		pid := i * 25
		sfs[pid] = sf
		ctrl.OnAck(pid, 20.0, 40.0, 20.0, false, 1400, 20.0, 0.0, true, false, false, 1024, 100, 9000, sf, sfs, 1)
	}
	_ = ctrl.SelectPathWeights(50.0, false, false, 0, 1024, 1400, 1000, 8000, 0, sfs)

	// Hammer dynamic SetPaths() (dropping & adding PathIDs), OnAck, OnLoss, OnPathSilence, and forced re-curation
	// while asyncCurationWorker is concurrently reading snapshots! Must have ZERO races & ZERO panics.
	for round := 0; round < 30; round++ {
		tMs := 200.0 + float64(round)*1600.0
		_ = ctrl.SelectPathWeights(tMs, false, false, 0, 1024, 1400, uint64(2000+round*100), 5000, 0, sfs)
		// Immediately mutate catalog while background curation may be in-flight!
		sub := make([]ScionPathInfo, 0, 450)
		dropLo := (round * 13) % 50
		for i := range paths {
			if i >= dropLo && i < dropLo+40 {
				continue
			}
			p := paths[i].Clone()
			p.PathID = paths[i].PathID + (round%2)*1000 // introduce brand new PIDs too!
			sub = append(sub, p)
		}
		ctrl.SetPaths(sub)
		// Exercise stale/dropped PIDs (must safely no-op, never panic!)
		ctrl.OnAck(dropLo, tMs+10.0, 40.0, 20.0, false, 1400, -1, tMs-30.0, false, false, false, 1024, 100, 9000, sf, sfs, 1)
		ctrl.OnLoss(dropLo, tMs+12.0, tMs-30.0, 1400, false, false, 100, 9000)
		ctrl.OnPathSilence(dropLo, tMs+14.0, 1400)
		ctrl.OnShadowProbeTimeout(dropLo)
		_ = ctrl.ChooseCleanReturnPath(dropLo, tMs+15.0)
		// Tick on refreshed catalog
		_ = ctrl.SelectPathWeights(tMs+20.0, false, false, 0, 1024, 1400, uint64(2000+round*100), 5000, 0, sfs)
		if len(ctrl.WorkingSet) == 0 {
			t.Fatalf("round %d: working set became empty after SetPaths", round)
		}
	}
	// Verify Close -> re-EnableAsyncCuration cycle does not wedge asyncInFlight
	ctrl.Close()
	ctrl.EnableAsyncCuration()
	_ = ctrl.SelectPathWeights(60000.0, false, false, 0, 1024, 1400, 9000, 1000, 0, sfs)
}

func TestAsyncSyncCurationParity(t *testing.T) {
	paths := build500Paths()
	cfgSync := DefaultControllerConfig()
	cfgAsync := DefaultControllerConfig()
	syncC := NewSapexV3Controller(cfgSync)
	asyncC := NewSapexV3Controller(cfgAsync)
	syncC.SetPaths(paths)
	asyncC.SetPaths(paths)
	asyncC.EnableAsyncCuration()
	defer asyncC.Close()

	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40.0, MinRTTMs: 40.0, LatestRTTMs: 40.0}
	sfs := map[int]SubflowRuntime{}
	for _, pid := range []int{0, 25, 125, 250, 343, 499} {
		bw := 10.0
		if pid == 343 || pid == 499 {
			bw = 55.0
		}
		sfs[pid] = sf
		syncC.OnAck(pid, 50.0, 50.0, 25.0, false, 1400, bw, 0.0, true, false, false, 1024, 100, 9000, sf, sfs, 1)
		asyncC.OnAck(pid, 50.0, 50.0, 25.0, false, 1400, bw, 0.0, true, false, false, 1024, 100, 9000, sf, sfs, 1)
	}
	// Initial curation (sync on both)
	_ = syncC.SelectPathWeights(100.0, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	_ = asyncC.SelectPathWeights(100.0, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	// Trigger periodic 1.5s refresh at t=1700ms (with no probeDue)
	syncC.Graph.NextProbeAllowedMs = 5000.0
	asyncC.Graph.NextProbeAllowedMs = 5000.0
	_ = syncC.SelectPathWeights(1700.0, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	_ = asyncC.SelectPathWeights(1700.0, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	for asyncC.asyncInFlight.Load() {
		time.Sleep(50 * time.Microsecond)
	}
	// Harvest async snapshot on next tick
	_ = asyncC.SelectPathWeights(1900.0, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	if len(syncC.WorkingSet) != len(asyncC.WorkingSet) {
		t.Fatalf("sync vs async ws len mismatch: %v vs %v", syncC.WorkingSet, asyncC.WorkingSet)
	}
	for i := range syncC.WorkingSet {
		if syncC.WorkingSet[i] != asyncC.WorkingSet[i] {
			t.Fatalf("sync vs async ws mismatch: %v vs %v", syncC.WorkingSet, asyncC.WorkingSet)
		}
	}
}

func TestAsyncCurationRaceAndLatencyN500(t *testing.T) {
	paths := build500Paths()
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV3Controller(cfg)
	ctrl.SetPaths(paths)
	ctrl.EnableAsyncCuration()
	defer ctrl.Close()

	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40.0, MinRTTMs: 40.0, LatestRTTMs: 40.0}
	sfs := map[int]SubflowRuntime{}

	// Phase 1: Genuine cold-start shadow discovery (DstShadowProbesSent starts at 0!)
	coldLatUs := make([]float64, 0, 20)
	tMs := 0.0
	for step := 0; step < 20; step++ {
		tMs += 80.0
		t0 := time.Now()
		probes := ctrl.SelectPathWeights(tMs, false, false, 0, 1024, 1400, uint64(step*500), 50000, uint64(step*512), sfs)
		coldLatUs = append(coldLatUs, float64(time.Since(t0).Nanoseconds())/1e3)
		for _, pr := range probes {
			bw := 10.0
			if pr.PathID == 343 || pr.PathID == 499 {
				bw = 55.0
			}
			ctrl.OnAck(pr.PathID, tMs+30.0, 50.0, 25.0, false, 1400, bw, tMs, true, false, false, 1024, uint64(step*500), 50000, sf, sfs, 1)
		}
	}
	// Ensure both disjoint gems are also discovered before measuring steady-state post-discovery ticks
	ctrl.OnAck(499, tMs+20.0, 50.0, 25.0, false, 1400, 55.0, tMs-30.0, true, false, false, 1024, 10000, 40000, sf, sfs, 1)
	ctrl.OnAck(343, tMs+25.0, 50.0, 25.0, false, 1400, 55.0, tMs-25.0, true, false, false, 1024, 10000, 40000, sf, sfs, 1)
	_ = ctrl.SelectPathWeights(tMs+50.0, false, false, 0, 1024, 1400, 10000, 40000, 16384, sfs)
	// Let probe phase settle naturally via real ticks (NO manual DstShadowProbesSent override!)
	for settle := 0; settle < 12; settle++ {
		tMs += 200.0
		probes := ctrl.SelectPathWeights(tMs, false, false, 0, 1024, 1400, uint64(12000+settle*200), 40000, 32768, sfs)
		for _, pr := range probes {
			ctrl.OnAck(pr.PathID, tMs+20.0, 50.0, 25.0, false, 1400, 10.0, tMs, true, false, false, 1024, uint64(12000+settle*200), 40000, sf, sfs, 1)
		}
	}

	// Phase 2: Steady-state 200ms ticks over 30s (with real interleaved ACKs & 1.5s async COW curations)
	const nTicks = 150
	latUs := make([]float64, 0, nTicks)
	for i := 0; i < nTicks; i++ {
		tMs += 200.0
		for _, wp := range ctrl.WorkingSet {
			ctrl.OnAck(wp, tMs-5.0, 42.0, 21.0, false, 1400, -1, tMs-47.0, false, false, false, 1024, uint64(20000+i*100), 50000, sf, sfs, 1)
		}
		t0 := time.Now()
		_ = ctrl.SelectPathWeights(tMs, false, false, 0, 1024, 1400, uint64(20000+i*100), 50000, 32768, sfs)
		latUs = append(latUs, float64(time.Since(t0).Nanoseconds())/1e3)
		for ctrl.asyncInFlight.Load() {
			time.Sleep(50 * time.Microsecond)
		}
	}
	sort.Float64s(coldLatUs)
	sort.Float64s(latUs)
	sumCold, sumSteady := 0.0, 0.0
	for _, v := range coldLatUs {
		sumCold += v
	}
	for _, v := range latUs {
		sumSteady += v
	}
	meanCold := sumCold / float64(len(coldLatUs))
	p95Cold := coldLatUs[int(0.95*float64(len(coldLatUs)-1))]
	meanUs := sumSteady / float64(len(latUs))
	p95Us := latUs[int(0.95*float64(len(latUs)-1))]
	memKB := float64(ctrl.EstimateMemoryBytes()) / 1024.0
	t.Logf("N=500 Cold Discovery: mean=%.2f us, p95=%.2f us | Steady Async Tick: mean=%.2f us, p95=%.2f us, RAM=%.1f KB",
		meanCold, p95Cold, meanUs, p95Us, memKB)
	if len(ctrl.WorkingSet) == 0 {
		t.Fatalf("working set became empty")
	}
	if memKB > 2048.0 {
		t.Fatalf("RAM %.1f KB exceeded 2 MB budget", memKB)
	}
}

func BenchmarkTickN1(b *testing.B) {
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	ctrl.SetPaths([]ScionPathInfo{{PathID: 0, DstAS: 99, DirEdges: []ScionEdge{{1, 1, 20, 1}, {20, 2, 99, 2}}, ExpiryMs: math.Inf(1), StaticLatencyMs: 20}})
	sfs := map[int]SubflowRuntime{0: {Inflight: 20, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40}}
	_ = ctrl.SelectPathWeights(0, false, false, 0, 1024, 1400, 100, 9000, 0, sfs)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = ctrl.SelectPathWeights(200.0+float64(i)*200.0, false, false, 0, 1024, 1400, 1000, 8000, 0, sfs)
	}
}

func BenchmarkTickN5(b *testing.B) {
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	paths := make([]ScionPathInfo, 5)
	for i := 0; i < 5; i++ {
		paths[i] = ScionPathInfo{PathID: i, DstAS: 99, DirEdges: []ScionEdge{{1, uint16(i + 1), uint32(20 + i), 1}, {uint32(20 + i), 2, 99, uint16(i + 1)}}, ExpiryMs: math.Inf(1), StaticLatencyMs: 20}
	}
	ctrl.SetPaths(paths)
	sf := SubflowRuntime{Inflight: 20, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40}
	sfs := map[int]SubflowRuntime{0: sf, 1: sf, 2: sf, 3: sf, 4: sf}
	for i := 0; i < 5; i++ {
		ctrl.OnAck(i, 50, 40, 20, false, 1400, 40, 10, true, false, false, 1024, 100, 9000, sf, sfs, 1)
	}
	_ = ctrl.SelectPathWeights(100, false, false, 0, 1024, 1400, 1000, 8000, 0, sfs)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		tMs := 200.0 + float64(i)*200.0
		if i%4 == 0 {
			b.StopTimer()
			for _, wp := range ctrl.WorkingSet {
				ctrl.OnAck(wp, tMs-5.0, 40.0, 20.0, false, 1400, 40.0, tMs-45.0, false, false, false, 1024, uint64(1000+i), 8000, sf, sfs, 1)
			}
			b.StartTimer()
		}
		_ = ctrl.SelectPathWeights(tMs, false, false, 0, 1024, 1400, 1000, 8000, 0, sfs)
	}
}

// BenchmarkTickN500AsyncCuration measures honest steady-state 200ms ticks with synchronized
// 1-in-8 (1.5s) COW snapshot dispatches and live ACK freshness (never skipping COW copies!).
func BenchmarkTickN500AsyncCuration(b *testing.B) {
	paths := build500Paths()
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	ctrl.SetPaths(paths)
	ctrl.EnableAsyncCuration()
	defer ctrl.Close()
	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40}
	sfs := map[int]SubflowRuntime{}
	for i := 0; i < 16; i++ {
		pid := i * 25
		sfs[pid] = sf
		ctrl.OnAck(pid, 50, 60, 30, false, 1400, 10, 10, true, false, false, 1024, 100, 9000, sf, sfs, 1)
	}
	ctrl.OnAck(499, 50, 50, 25, false, 1400, 55, 10, true, false, false, 1024, 100, 9000, sf, sfs, 1)
	ctrl.OnAck(343, 50, 50, 25, false, 1400, 55, 10, true, false, false, 1024, 100, 9000, sf, sfs, 1)
	_ = ctrl.SelectPathWeights(100, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		tMs := 300.0 + float64(i)*200.0
		if i%4 == 0 {
			b.StopTimer()
			// Wait for prior async job so every 1.5s cadence genuinely pays the full COW snapshot copy!
			for ctrl.asyncInFlight.Load() {
				time.Sleep(10 * time.Microsecond)
			}
			for _, wp := range ctrl.WorkingSet {
				ctrl.OnAck(wp, tMs-5.0, 45.0, 22.5, false, 1400, 55.0, tMs-50.0, false, false, false, 1024, uint64(40000+i), 5000, sf, sfs, 1)
			}
			b.StartTimer()
		}
		_ = ctrl.SelectPathWeights(tMs, false, false, 0, 1024, 1400, 40000, 5000, 0, sfs)
	}
}

// BenchmarkTickN500ColdDiscovery measures worst-case cold-start discovery ticks (burst=5 over 500 paths).
func BenchmarkTickN500ColdDiscovery(b *testing.B) {
	paths := build500Paths()
	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40}
	sfs := map[int]SubflowRuntime{}
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		b.StopTimer()
		ctrl := NewSapexV3Controller(DefaultControllerConfig())
		ctrl.SetPaths(paths)
		ctrl.OnAck(0, 10.0, 40.0, 20.0, false, 1400, 50.0, 0.0, true, false, false, 1024, 100, 9000, sf, sfs, 1)
		ctrl.OnAck(1, 10.0, 40.0, 20.0, false, 1400, 10.0, 0.0, true, false, false, 1024, 100, 9000, sf, sfs, 1)
		b.StartTimer()
		_ = ctrl.SelectPathWeights(100.0, false, false, 0, 1024, 1400, 4000, 5000, 0, sfs)
	}
}

func BenchmarkOnAckP1(b *testing.B) {
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	ctrl.SetPaths([]ScionPathInfo{{PathID: 0, DstAS: 99, DirEdges: []ScionEdge{{1, 1, 20, 1}, {20, 2, 99, 2}}, ExpiryMs: math.Inf(1), StaticLatencyMs: 20}})
	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40, LatestRTTMs: 40}
	sfs := map[int]SubflowRuntime{0: sf}
	_ = ctrl.SelectPathWeights(0, false, false, 0, 1024, 1400, 100, 9000, 0, sfs)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		tMs := 10.0 + float64(i)*0.5
		ctrl.OnAck(0, tMs, 40.5, 20.2, false, 1400, -1, tMs-40.5, false, false, false, 1024, uint64(i), 0, sf, sfs, 1)
	}
}

func TestB2aAsyncShadowAckDoesNotStarveCuration(t *testing.T) {
	paths := build500Paths()
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	ctrl.SetPaths(paths)
	ctrl.EnableAsyncCuration()
	defer ctrl.Close()

	sf := SubflowRuntime{Inflight: 30, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40}
	sfs := map[int]SubflowRuntime{}
	_ = ctrl.SelectPathWeights(0, false, false, 0, 1024, 1400, 100, 9000, 0, sfs)

	// Trigger periodic async curation, then immediately fire a gem shadow ACK before harvest.
	// With requestReCurate() (B2a fix), curateEpoch must NOT invalidate the in-flight job.
	epochBefore := ctrl.curateEpoch
	ctrl.OnAck(499, 100.0, 40.0, 20.0, false, 1400, 55.0, 60.0, true, false, false, 1024, 200, 9000, sf, sfs, 1)
	if ctrl.curateEpoch != epochBefore {
		t.Fatalf("shadow ACK bumped curateEpoch from %d to %d (would starve async curation)", epochBefore, ctrl.curateEpoch)
	}
	// Dispatch async curation and wait for completion, then confirm harvest succeeds.
	ctrl.dispatchAsyncCuration(ctrl.getStratified(), 200.0, GetTrafficProfile(TrafficBulk))
	deadline := time.Now().Add(2 * time.Second)
	for ctrl.asyncInFlight.Load() && time.Now().Before(deadline) {
		time.Sleep(500 * time.Microsecond)
	}
	// Another shadow ACK arriving right before tick harvest must NOT wipe asyncResult.
	ctrl.OnAck(343, 210.0, 40.0, 20.0, false, 1400, 55.0, 170.0, true, false, false, 1024, 220, 9000, sf, sfs, 1)
	if ctrl.asyncResult.Load() == nil {
		t.Fatalf("shadow ACK wiped ready asyncResult before harvest")
	}
	_ = ctrl.SelectPathWeights(220.0, false, false, 0, 1024, 1400, 240, 9000, 0, sfs)
	foundGem := false
	for _, wp := range ctrl.WorkingSet {
		if wp == 499 || wp == 343 {
			foundGem = true
			break
		}
	}
	if !foundGem {
		t.Fatalf("expected harvested async curation to adopt gem path 499/343, got ws=%v", ctrl.WorkingSet)
	}
}

func TestB2bReferenceBwIgnoresDeadPaths(t *testing.T) {
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	// Seed PathStats with an unlisted dead path (ID 999) having huge BW=1000 Mbps,
	// plus three healthy candidate paths (IDs 0, 1, 2) having BW=10, 10, 30 Mbps.
	p999 := ctrl.Graph.GetPath(999, 20.0)
	p999.BWMeasured = true
	p999.BWMbps = 1000.0
	p999.LastTs = 100.0
	p0 := ctrl.Graph.GetPath(0, 20.0)
	p0.BWMeasured = true
	p0.BWMbps = 10.0
	p0.LastTs = 100.0
	p1 := ctrl.Graph.GetPath(1, 20.0)
	p1.BWMeasured = true
	p1.BWMbps = 10.0
	p1.LastTs = 100.0
	p2 := ctrl.Graph.GetPath(2, 20.0)
	p2.BWMeasured = true
	p2.BWMbps = 30.0
	p2.LastTs = 100.0

	// Even when len(candIDs) > len(PathStats) (padded with unmeasured candidates), dead ID 999 MUST be ignored!
	cands := []int{0, 1, 2, 3, 4, 5}
	ref := ctrl.Graph.ReferenceBwMbps(150.0, cands)
	if math.Abs(ref-30.0) > 1e-9 {
		t.Fatalf("ReferenceBwMbps contaminated by unlisted dead path 999: got %.3f, want 30.0", ref)
	}
	if !ctrl.Graph.HasBwDifferentiation(150.0, cands) {
		t.Fatalf("expected HasBwDifferentiation=true for [10, 10, 30] Mbps")
	}
	// If only identical-BW candidates [0, 1, 3, 4, 5] are passed, dead path 999 must NOT fake differentiation!
	if ctrl.Graph.HasBwDifferentiation(150.0, []int{0, 1, 3, 4, 5}) {
		t.Fatalf("HasBwDifferentiation falsely triggered by unlisted dead path 999")
	}
}

func TestM1SetPathsPrunesRemovedState(t *testing.T) {
	ctrl := NewSapexV3Controller(DefaultControllerConfig())
	p0 := ScionPathInfo{PathID: 0, DstAS: 99, DirEdges: []ScionEdge{{1, 1, 10, 1}, {10, 2, 99, 1}}, ExpiryMs: math.Inf(1)}
	p1 := ScionPathInfo{PathID: 1, DstAS: 99, DirEdges: []ScionEdge{{1, 2, 20, 1}, {20, 2, 99, 2}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0, p1})
	_ = ctrl.SelectPathWeights(0, false, false, 0, 1024, 1400, 0, 5000, 0, nil)
	// Shrink catalog to only p1
	ctrl.SetPaths([]ScionPathInfo{p1})
	if ctrl.AnchorID == 0 {
		t.Fatalf("SetPaths failed to prune removed anchor 0")
	}
	for _, wp := range ctrl.WorkingSet {
		if wp == 0 {
			t.Fatalf("SetPaths failed to prune removed path 0 from WorkingSet")
		}
	}
	if _, ok := ctrl.Weights[0]; ok {
		t.Fatalf("SetPaths failed to prune removed path 0 from Weights")
	}
	// Verify N>=2 -> N=1 fast path re-normalizes surviving single path weight back to 1.0!
	_ = ctrl.SelectPathWeights(200.0, false, false, 0, 1024, 1400, 10, 5000, 0, nil)
	if len(ctrl.Weights) != 1 || math.Abs(ctrl.Weights[1]-1.0) > 1e-12 {
		t.Fatalf("N=1 fast path failed to re-normalize weight to 1.0 after shrink: got %v", ctrl.Weights)
	}
}
