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

func TestDelayConfirmedLossAndBackboneSpliceV2(t *testing.T) {
	now := time.Now()
	g := graph.NewHostInterfaceGraph("host-cc-v2", 17)
	cfg := DefaultConfig()
	cfg.KMax = 3
	cfg.Intent = IntentBulk
	ctrl := NewController(g, cfg)

	p := graph.NewPathDescriptor("p1", []graph.DirEdge{
		{From: "S#1", To: "M1#1"}, {From: "M1#1", To: "D#1"},
	}, []string{"M1"}, 1472, now.Add(time.Minute), 20, 0, nil)

	// Warm 20 clean ACKs (QMs == 0, ECNEWMA == 0)
	for i := 0; i < 20; i++ {
		tMs := 100.0 + float64(i)*5.0
		g.ObservePathFeedback(graph.Feedback{
			Desc: p, NowMs: tMs, HasRTT: true, RTTMs: 40, HasRelOWD: true, RelOWDMs: 20,
			PacketSize: 1400, HasTxTime: true, TxTimeMs: tMs - 30.0,
		})
	}
	// Trigger initial Tick & seed cwnd=100
	_ = ctrl.Tick(FlowContext{FlowID: "f1", TransportMode: "cc", RemainingPackets: 5000}, []*graph.PathDescriptor{p}, now, 200)
	ctrl.mu.Lock()
	ctrl.flows["f1"].ccStates["p1"].Cwnd = 100.0
	ctrl.flows["f1"].ccStates["p1"].WMax = 100.0
	ctrl.flows["f1"].ccStates["p1"].SSThresh = 200.0
	ctrl.mu.Unlock()

	// 1. Clean-queue slow-start pacing should apply 1.25x 1-BDP-safe gain
	_, paceClean := ctrl.OnDataAck("f1", p, SubflowView{
		PathID: "p1", Cwnd: 100, Inflight: 90, SRTTMs: 40, MinRTTMs: 40, LatestRTTMs: 40.5, FwdQueueMs: 0.5,
	}, 210, false, 1024, nil)
	expectedBase := (101.0 * 1400.0) / 40.0
	if paceClean < 1.20*expectedBase {
		t.Fatalf("expected 1.25x clean-SS pacing (~%.1f B/ms), got %.1f", 1.25*expectedBase, paceClean)
	}

	// 2. Random wireless drop with empty queue (QMs < 3.8 ms) -> gentle beta=0.98, WMax & SSThresh preserved!
	ctrl.mu.Lock()
	ctrl.flows["f1"].ccStates["p1"].Cwnd = 100.0
	ctrl.flows["f1"].ccStates["p1"].WMax = 100.0
	ctrl.flows["f1"].ccStates["p1"].SSThresh = 200.0
	ctrl.mu.Unlock()
	cwndAfterRand, _ := ctrl.OnDataLoss("f1", p, 220, 200, true, 40)
	if math.Abs(cwndAfterRand-98.0) > 0.5 {
		t.Fatalf("expected delay-confirmed random loss cwnd ~98.0, got %.2f", cwndAfterRand)
	}
	ctrl.mu.Lock()
	ssAfterRand := ctrl.flows["f1"].ccStates["p1"].SSThresh
	ctrl.mu.Unlock()
	if math.Abs(ssAfterRand-200.0) > 0.5 {
		t.Fatalf("expected clean-pipe Slow Start SSThresh=200.0 preserved on random wireless loss, got %.2f", ssAfterRand)
	}

	// 3. Genuine congested FIFO drop (QMs >= 15 ms) -> standard RFC 8312 beta=0.70 and SSThresh collapsed!
	for i := 0; i < 15; i++ {
		tMs := 260.0 + float64(i)*5.0
		g.ObservePathFeedback(graph.Feedback{
			Desc: p, NowMs: tMs, HasRTT: true, RTTMs: 70, HasRelOWD: true, RelOWDMs: 45,
			PacketSize: 1400, HasTxTime: true, TxTimeMs: tMs - 50.0,
		})
	}
	ctrl.mu.Lock()
	ctrl.flows["f1"].ccStates["p1"].Cwnd = 100.0
	ctrl.flows["f1"].ccStates["p1"].WMax = 100.0
	ctrl.flows["f1"].ccStates["p1"].SSThresh = 200.0
	ctrl.flows["f1"].ccStates["p1"].LastLossRedMs = -1e9
	ctrl.mu.Unlock()
	cwndAfterCong, _ := ctrl.OnDataLoss("f1", p, 350, 320, true, 70)
	if math.Abs(cwndAfterCong-70.0) > 0.5 {
		t.Fatalf("expected congested FIFO loss cwnd ~70.0, got %.2f", cwndAfterCong)
	}
	ctrl.mu.Lock()
	ssAfterCong := ctrl.flows["f1"].ccStates["p1"].SSThresh
	ctrl.mu.Unlock()
	if math.Abs(ssAfterCong-70.0) > 0.5 {
		t.Fatalf("expected congested FIFO loss SSThresh ~70.0, got %.2f", ssAfterCong)
	}

	// 4. Backbone-Anchored Differential Splice on 500-path DAG:
	// Once gem A (a=2,b=3,c=3,d=3) is active and gem B's edges are proven E_hi, Priority 1 MUST probe gem B!
	cands := build500SCIONPaths(now)
	g5 := graph.NewHostInterfaceGraph("host-splice", 42)
	ctrl5 := NewController(g5, cfg)
	// Find gem A (a=2,b=3,c=3,d=3) and completely disjoint gem B (a=3,b=4,c=4,d=4)
	gemA := cands[2*125+3*25+3*5+3]
	gemB := cands[3*125+4*25+4*5+4]
	g5.ObservePathFeedback(graph.Feedback{Desc: gemA, NowMs: 100, HasRTT: true, RTTMs: 60, HasRelOWD: true, RelOWDMs: 30, PairBWMbps: 55.0})
	// Prove all edges of gemB individually via spliced high-BW observations, without measuring gemB itself!
	g5.Lock()
	for _, de := range gemB.DirEdges {
		ee := g5.EnsureEdgeLocked(de, 10.0)
		ee.BWLowerMbps = 55.0
		ee.Obs = 5.0
	}
	g5.Unlock()
	tr := ctrl5.Tick(FlowContext{FlowID: "sp", TransportMode: "cc", RemainingPackets: 9000, RwndPackets: 1024}, cands, now, 300)
	foundGemB := false
	for _, pr := range tr.Probes {
		if pr.Desc.ID == gemB.ID {
			foundGemB = true
			break
		}
	}
	if !foundGemB {
		t.Fatalf("expected Backbone-Anchored Splice Priority 1 to probe fully-proven disjoint gemB immediately, got %d probes", len(tr.Probes))
	}
}

func TestHardenedStratifiedFilterRwndSatAndShallowBurstGuard(t *testing.T) {
	now := time.Now()

	// 1. Hierarchical 2,000-path stratified pre-filter MUST preserve a buried alternate-ingress gem at index 1999!
	gStrat := graph.NewHostInterfaceGraph("host-strat", 31)
	cfg := DefaultConfig()
	cfg.CandidateCap = 512
	ctrl := NewController(gStrat, cfg)
	cands2000 := make([]*graph.PathDescriptor, 0, 2000)
	for i := 0; i < 1999; i++ {
		mid := fmt.Sprintf("M%d", i)
		cands2000 = append(cands2000, graph.NewPathDescriptor(
			fmt.Sprintf("p-%d", i),
			[]graph.DirEdge{{From: "S#1", To: "A0#1"}, {From: "A0#2", To: mid + "#1"}, {From: mid + "#2", To: "D#1"}},
			[]string{"A0", mid}, 1400, now.Add(time.Minute), 20, 0, nil,
		))
	}
	buriedGem := graph.NewPathDescriptor(
		"buried-gem",
		[]graph.DirEdge{{From: "S#4", To: "A3#1"}, {From: "A3#2", To: "D#4"}},
		[]string{"A3"}, 1400, now.Add(time.Minute), 30, 0, nil,
	)
	cands2000 = append(cands2000, buriedGem)
	ctrl.mu.Lock()
	filtered := ctrl.stratifyCandidatesLocked(cands2000)
	ctrl.mu.Unlock()
	if len(filtered) != 512 {
		t.Fatalf("expected stratified cap=512, got %d", len(filtered))
	}
	foundBuried := false
	for _, p := range filtered {
		if p.ID == "buried-gem" {
			foundBuried = true
			break
		}
	}
	if !foundBuried {
		t.Fatalf("expected hierarchical ingress-first stratification to preserve buried-gem at index 1999")
	}

	// 2. Unified Physical Receive-Window Saturation Gate (homogeneous high-BDP paths at tight rwnd=256 vs wide rwnd=1024):
	// Two equal-RTT 118ms, 55 Mbps paths (BDP=580 pkts EACH!):
	//   - At rwnd=256: BDP_fast(580) > 0.85*256(217) -> MUST block redundant 2nd path (K=1)!
	//   - At rwnd=1024: BDP_fast(580) <= 0.85*1024(870) -> MUST admit BOTH paths (K=2)!
	gSat := graph.NewHostInterfaceGraph("host-sat", 32)
	cfgSat := DefaultConfig()
	cfgSat.KMax = 3
	cfgSat.Intent = IntentBulk
	ctrlSat := NewController(gSat, cfgSat)
	g1 := graph.NewPathDescriptor("gem1", []graph.DirEdge{{From: "S#3", To: "A2#1"}, {From: "A2#2", To: "D#3"}}, []string{"A2"}, 1400, now.Add(time.Minute), 59, 0, nil)
	g2 := graph.NewPathDescriptor("gem2", []graph.DirEdge{{From: "S#4", To: "A3#1"}, {From: "A3#2", To: "D#4"}}, []string{"A3"}, 1400, now.Add(time.Minute), 59, 0, nil)
	for i := 0; i < 10; i++ {
		gSat.ObservePathFeedback(graph.Feedback{Desc: g1, NowMs: 100 + float64(i)*10, HasRTT: true, RTTMs: 118, HasRelOWD: true, RelOWDMs: 59, PairBWMbps: 55.0})
		gSat.ObservePathFeedback(graph.Feedback{Desc: g2, NowMs: 100 + float64(i)*10, HasRTT: true, RTTMs: 118, HasRelOWD: true, RelOWDMs: 59, PairBWMbps: 55.0})
	}
	resTightSat := ctrlSat.Tick(FlowContext{FlowID: "sat-tight", TransportMode: "cc", RemainingPackets: 4000, RwndPackets: 256}, []*graph.PathDescriptor{g1, g2}, now, 250)
	if len(resTightSat.Admitted) != 1 {
		t.Fatalf("expected unified rwnd saturation gate to hold K=1 at rwnd=256 when 1 path BDP=580, got K=%d", len(resTightSat.Admitted))
	}
	resWideSat := ctrlSat.Tick(FlowContext{FlowID: "sat-wide", TransportMode: "cc", RemainingPackets: 4000, RwndPackets: 1024}, []*graph.PathDescriptor{g1, g2}, now, 250)
	if len(resWideSat.Admitted) != 2 {
		t.Fatalf("expected unified rwnd saturation gate to admit K=2 at rwnd=1024 (580<=870), got K=%d", len(resWideSat.Admitted))
	}

	// 3. Retroactive Shallow-Buffer Burst Upgrade:
	// 3 drops in the same recovery epoch at QMs=1.4ms MUST retroactively upgrade beta from 0.94 -> 0.70!
	gSh := graph.NewHostInterfaceGraph("host-sh", 33)
	ctrlSh := NewController(gSh, cfgSat)
	for i := 0; i < 16; i++ {
		q := 0.0
		if i >= 10 {
			q = 1.4
		}
		gSh.ObservePathFeedback(graph.Feedback{Desc: g1, NowMs: 100 + float64(i)*2, HasRTT: true, RTTMs: 40 + q, HasRelOWD: true, RelOWDMs: 20 + q, PacketSize: 1400, HasTxTime: true, TxTimeMs: 70 + float64(i)*2})
	}
	_ = ctrlSh.Tick(FlowContext{FlowID: "sh", TransportMode: "cc", RemainingPackets: 4000}, []*graph.PathDescriptor{g1}, now, 150)
	ctrlSh.mu.Lock()
	ctrlSh.flows["sh"].ccStates["gem1"].Cwnd = 100.0
	ctrlSh.flows["sh"].ccStates["gem1"].WMax = 100.0
	ctrlSh.flows["sh"].ccStates["gem1"].SSThresh = 200.0
	ctrlSh.mu.Unlock()
	c1, _ := ctrlSh.OnDataLoss("sh", g1, 160, 140, true, 40)
	if math.Abs(c1-98.0) > 0.5 {
		t.Fatalf("expected drop #1 at q=1.4ms to tentatively apply 0.98 (~98.0), got %.2f", c1)
	}
	_, _ = ctrlSh.OnDataLoss("sh", g1, 162, 142, true, 40)
	c3, _ := ctrlSh.OnDataLoss("sh", g1, 164, 144, true, 40)
	if math.Abs(c3-70.0) > 1.0 {
		t.Fatalf("expected drop #3 in same epoch at q>=1.0ms to retroactively upgrade to RFC 8312 0.70 (~70.0), got %.2f", c3)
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
