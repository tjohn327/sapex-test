package controller

import (
	"fmt"
	"math"
	"testing"
	"time"

	"github.com/tjohn327/go-sapex/pkg/graph"
)

func build500SCIONPaths(now time.Time) []*graph.PathDescriptor {
	// Realistic 5-layer SCION DAG exposing 500 distinct valley-free paths (4 x 5 x 5 x 5 = 500)
	cands := make([]*graph.PathDescriptor, 0, 500)
	for a := 0; a < 4; a++ {
		for b := 0; b < 5; b++ {
			for c := 0; c < 5; c++ {
				for d := 0; d < 5; d++ {
					edges := []graph.DirEdge{
						{From: "1-ff00:0:101#1", To: fmt.Sprintf("1-ff00:0:11%d#1", a)},
						{From: fmt.Sprintf("1-ff00:0:11%d#2", a), To: fmt.Sprintf("1-ff00:0:12%d#1", b)},
						{From: fmt.Sprintf("1-ff00:0:12%d#2", b), To: fmt.Sprintf("2-ff00:0:13%d#1", c)},
						{From: fmt.Sprintf("2-ff00:0:13%d#2", c), To: fmt.Sprintf("2-ff00:0:14%d#1", d)},
						{From: fmt.Sprintf("2-ff00:0:14%d#2", d), To: "2-ff00:0:201#1"},
					}
					transit := []string{
						fmt.Sprintf("1-ff00:0:11%d", a),
						fmt.Sprintf("1-ff00:0:12%d", b),
						fmt.Sprintf("2-ff00:0:13%d", c),
						fmt.Sprintf("2-ff00:0:14%d", d),
					}
					id := graph.FormatPathID(edges)
					lat := 35.0
					if a >= 2 && b >= 3 && c >= 3 && d >= 3 {
						lat = 75.0 // Misleading StaticInfo on hidden 55 Mbps gems!
					}
					cands = append(cands, graph.NewPathDescriptor(id, edges, transit, 1472, now.Add(30*time.Minute), lat, 0, nil))
				}
			}
		}
	}
	return cands
}

func TestPolicyFilterAndHypergraphLogDet(t *testing.T) {
	now := time.Now()
	g := graph.NewHostInterfaceGraph("h1", 7)
	cfg := DefaultConfig()
	cfg.KMax = 2
	cfg.Policy = Policy{
		MinMTU:       1400,
		ExpiryDrain:  1500 * time.Millisecond,
		ExcludedASes: map[string]struct{}{"1-ff00:0:666": {}},
	}
	ctrl := NewController(g, cfg)

	mk := func(id string, e1, e2 string, transit []string, mtu int, exp time.Time, lat float64) *graph.PathDescriptor {
		return graph.NewPathDescriptor(id, []graph.DirEdge{
			{From: "1-101#1", To: e1},
			{From: e1, To: e2},
		}, transit, mtu, exp, lat, 0, nil)
	}
	pAnchor := mk("anchor", "1-111#1", "1-120#1", []string{"1-ff00:0:111"}, 1500, now.Add(time.Minute), 20)
	pOverlap := mk("overlap", "1-111#1", "1-120#2", []string{"1-ff00:0:111"}, 1500, now.Add(time.Minute), 21)
	pDisjoint := mk("disjoint", "1-112#1", "1-120#3", []string{"1-ff00:0:112"}, 1500, now.Add(time.Minute), 22)
	pSmallMTU := mk("mtu", "1-113#1", "1-120#4", []string{"1-ff00:0:113"}, 1280, now.Add(time.Minute), 10)
	pBannedAS := mk("ban", "1-666#1", "1-120#5", []string{"1-ff00:0:666"}, 1500, now.Add(time.Minute), 10)
	pExpiring := mk("exp", "1-114#1", "1-120#6", []string{"1-ff00:0:114"}, 1500, now.Add(500*time.Millisecond), 10)

	for _, p := range []*graph.PathDescriptor{pAnchor, pOverlap, pDisjoint} {
		g.ObservePathFeedback(graph.Feedback{Desc: p, NowMs: 100, HasRTT: true, RTTMs: p.StaticLatencyMs * 2, HasRelOWD: true, RelOWDMs: p.StaticLatencyMs})
	}

	cands := []*graph.PathDescriptor{pAnchor, pOverlap, pDisjoint, pSmallMTU, pBannedAS, pExpiring}
	res := ctrl.Tick(FlowContext{FlowID: "f1", TransportMode: "cc", RemainingPackets: 5000}, cands, now, 100)
	if len(res.WorkingSet) != 2 || res.WorkingSet[0].ID != "anchor" || res.WorkingSet[1].ID != "disjoint" {
		t.Fatalf("expected [anchor, disjoint], got %+v", res.WorkingSet)
	}
}

func TestKirchhoffWaterfillAndTVSlewCap(t *testing.T) {
	now := time.Now()
	g := graph.NewHostInterfaceGraph("h2", 9)
	cfg := DefaultConfig()
	cfg.KMax = 3
	cfg.BSlew = 0.22
	ctrl := NewController(g, cfg)

	mk := func(id, mid string) *graph.PathDescriptor {
		return graph.NewPathDescriptor(id, []graph.DirEdge{{From: "S#1", To: mid}, {From: mid, To: "D#1"}}, []string{mid}, 1500, now.Add(time.Minute), 20, 0, nil)
	}
	p1, p2, p3 := mk("p1", "M1"), mk("p2", "M2"), mk("p3", "M3")
	for _, p := range []*graph.PathDescriptor{p1, p2, p3} {
		g.ObservePathFeedback(graph.Feedback{Desc: p, NowMs: 100, HasRTT: true, RTTMs: 40, HasRelOWD: true, RelOWDMs: 20})
	}
	cands := []*graph.PathDescriptor{p1, p2, p3}
	res1 := ctrl.Tick(FlowContext{FlowID: "f1", TransportMode: "cbr", OfferedCBRMbps: 100}, cands, now, 100)
	// Spike heavy congestion on p1
	for ms := 110.0; ms <= 210.0; ms += 10.0 {
		g.ObservePathFeedback(graph.Feedback{Desc: p1, NowMs: ms, IsLoss: true})
		g.ObservePathFeedback(graph.Feedback{Desc: p1, NowMs: ms + 2, HasRTT: true, RTTMs: 180, HasRelOWD: true, RelOWDMs: 130})
	}
	res2 := ctrl.Tick(FlowContext{FlowID: "f1", TransportMode: "cbr", OfferedCBRMbps: 100}, cands, now, 310)
	sumW, tv := 0.0, 0.0
	for _, p := range cands {
		sumW += res2.Weights[p.ID]
		tv += math.Abs(res2.Weights[p.ID] - res1.Weights[p.ID])
	}
	tv *= 0.5
	if math.Abs(sumW-1.0) > 1e-6 {
		t.Fatalf("weights must sum to 1.0, got %.6f", sumW)
	}
	if tv > cfg.BSlew+1e-6 {
		t.Fatalf("TV displacement %.4f exceeded slew cap %.4f", tv, cfg.BSlew)
	}
	if res2.Weights["p1"] >= res1.Weights["p1"] {
		t.Fatalf("congested p1 weight did not decrease: %.4f -> %.4f", res1.Weights["p1"], res2.Weights["p1"])
	}
}

func TestBDPGateAndPluggableOLIAAdapter(t *testing.T) {
	now := time.Now()
	g := graph.NewHostInterfaceGraph("h3", 11)
	cfg := DefaultConfig()
	cfg.KMax = 2
	cfg.CCMode = CCOLIA
	ctrl := NewController(g, cfg)

	pFast := graph.NewPathDescriptor("fast", []graph.DirEdge{{From: "S#1", To: "F#1"}, {From: "F#1", To: "D#1"}}, []string{"F"}, 1500, now.Add(time.Minute), 20, 0, nil)
	pSlow := graph.NewPathDescriptor("slow", []graph.DirEdge{{From: "S#2", To: "L#1"}, {From: "L#1", To: "D#2"}}, []string{"L"}, 1500, now.Add(time.Minute), 65, 0, nil)
	g.ObservePathFeedback(graph.Feedback{Desc: pFast, NowMs: 100, HasRTT: true, RTTMs: 40, HasRelOWD: true, RelOWDMs: 20, PairBWMbps: 40})
	g.ObservePathFeedback(graph.Feedback{Desc: pSlow, NowMs: 100, HasRTT: true, RTTMs: 130, HasRelOWD: true, RelOWDMs: 65, PairBWMbps: 40})

	cands := []*graph.PathDescriptor{pFast, pSlow}
	// Tight rwnd=256: 40 Mbps = 3.57 pkts/ms * 130ms = 464 > 0.8*256=204 -> MUST gate slow path (Invariant I1a)!
	resTight := ctrl.Tick(FlowContext{
		FlowID: "tight", TransportMode: "cc", RemainingPackets: 3000, RwndPackets: 256,
		Subflows: map[string]SubflowView{"fast": {PathID: "fast", Cwnd: 120, SRTTMs: 40, MinRTTMs: 40, DeliveryRateBms: 5000, TotalAcked: 100}},
	}, cands, now, 200)
	if len(resTight.Admitted) != 1 || resTight.Admitted[0].ID != "fast" {
		t.Fatalf("expected BDP gate to block slow path at tight rwnd=256, got %+v", resTight.Admitted)
	}

	// Generous rwnd=1024: 464 <= 0.8*1024=819 -> MUST admit both paths (Invariant I1b)!
	resWide := ctrl.Tick(FlowContext{
		FlowID: "wide", TransportMode: "cc", RemainingPackets: 3000, RwndPackets: 1024,
		Subflows: map[string]SubflowView{"fast": {PathID: "fast", Cwnd: 120, SRTTMs: 40, MinRTTMs: 40, DeliveryRateBms: 5000, TotalAcked: 100}},
	}, cands, now, 200)
	if len(resWide.Admitted) != 2 {
		t.Fatalf("expected BDP gate to admit both paths at rwnd=1024, got %d", len(resWide.Admitted))
	}
}

// TestTick500PathsLatencyUnder100us directly enforces Invariant I2 (<100 us mean control tick at 500 SCION paths!).
func TestTick500PathsLatencyUnder100us(t *testing.T) {
	now := time.Now()
	cands := build500SCIONPaths(now)
	if len(cands) != 500 {
		t.Fatalf("expected 500 SCION paths, got %d", len(cands))
	}
	g := graph.NewHostInterfaceGraph("host-500", 42)
	cfg := DefaultConfig()
	cfg.KMax = 3
	cfg.Intent = IntentBulk
	ctrl := NewController(g, cfg)

	// Warm initial beliefs on first 16 probed paths
	for i := 0; i < 16; i++ {
		g.ObservePathFeedback(graph.Feedback{
			Desc: cands[i*25], NowMs: 50, HasRTT: true, RTTMs: 60, HasRelOWD: true, RelOWDMs: 30, PairBWMbps: 10,
		})
	}
	g.ObservePathFeedback(graph.Feedback{
		Desc: cands[499], NowMs: 50, HasRTT: true, RTTMs: 90, HasRelOWD: true, RelOWDMs: 45, PairBWMbps: 55,
	})

	fctx := FlowContext{
		FlowID: "bench", TransportMode: "cc", RemainingPackets: 9000, RwndPackets: 1024,
		TotalDataBytesSent: 5_000_000,
	}
	// Warmup
	_ = ctrl.Tick(fctx, cands, now, 100)

	// Run 200 realistic steady-state 200ms control ticks (including periodic 1.5s full curations & shadow probes!)
	const nTicks = 200
	start := time.Now()
	for i := 0; i < nTicks; i++ {
		_ = ctrl.Tick(fctx, cands, now, 200.0+float64(i)*200.0)
	}
	meanUs := float64(time.Since(start).Nanoseconds()) / float64(nTicks) / 1e3
	t.Logf("500-path SAPEX-NG steady-state Tick latency: %.2f us/tick (target < 100 us, race=%v)", meanUs, raceDetectorEnabled)
	if !raceDetectorEnabled && meanUs >= 100.0 {
		t.Fatalf("500-path Tick latency %.2f us exceeded 100 us invariant I2!", meanUs)
	}
}

func BenchmarkTick500PathsSteadyState(b *testing.B) {
	now := time.Now()
	cands := build500SCIONPaths(now)
	g := graph.NewHostInterfaceGraph("bench-500", 42)
	ctrl := NewController(g, DefaultConfig())
	for i := 0; i < 16; i++ {
		g.ObservePathFeedback(graph.Feedback{Desc: cands[i*25], NowMs: 50, HasRTT: true, RTTMs: 60, HasRelOWD: true, RelOWDMs: 30, PairBWMbps: 10})
	}
	fctx := FlowContext{FlowID: "b", TransportMode: "cc", RemainingPackets: 9000, RwndPackets: 1024, TotalDataBytesSent: 10_000_000}
	_ = ctrl.Tick(fctx, cands, now, 100)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = ctrl.Tick(fctx, cands, now, 200.0+float64(i)*200.0)
	}
}

func BenchmarkTick500PathsFastOnly(b *testing.B) {
	now := time.Now()
	cands := build500SCIONPaths(now)
	g := graph.NewHostInterfaceGraph("bench-fast", 42)
	cfg := DefaultConfig()
	cfg.TCurateMs = 1e9
	cfg.EnableShadowProbing = false
	ctrl := NewController(g, cfg)
	fctx := FlowContext{FlowID: "b", TransportMode: "cc", RemainingPackets: 9000, RwndPackets: 1024}
	_ = ctrl.Tick(fctx, cands, now, 100)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = ctrl.Tick(fctx, cands, now, 110.0)
	}
}
