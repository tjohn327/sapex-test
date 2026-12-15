package v4core

import (
	"math"
	"testing"
)

func TestSplitMix64Parity(t *testing.T) {
	rng := NewSplitMix64(42)
	u1 := rng.NextU64()
	u2 := rng.NextU64()
	if u1 == u2 || u1 == 0 {
		t.Fatalf("unexpected SplitMix64 outputs: %x, %x", u1, u2)
	}
	v := []int{1, 2, 3, 4, 5, 6, 7, 8}
	rng.Shuffle(v)
	sum := 0
	for _, x := range v {
		sum += x
	}
	if sum != 36 {
		t.Fatalf("shuffle broke permutation: %v", v)
	}
}

func TestTrendOrthogonalHadamardAndNullEValue(t *testing.T) {
	H := SylvesterHadamard(16)
	W := TrendOrthogonalIndices(16)
	if len(W) != 11 {
		t.Fatalf("expected 11 trend-orthogonal W_16 rows, got %d", len(W))
	}
	// Every row in W_16 must be strictly orthogonal to 1 and linear ramp t = 0..15!
	for _, r := range W {
		s1, st := 0, 0
		for n := 0; n < 16; n++ {
			s1 += H[r][n]
			st += n * H[r][n]
		}
		if s1 != 0 || st != 0 {
			t.Fatalf("row %d not orthogonal to [1,t]: sum1=%d sumt=%d", r, s1, st)
		}
	}

	// Exact randomization expectation under H_0: average over all (row, sign) in pool == 1.000000!
	y := make([]float64, 16)
	mask := make([]bool, 16)
	for i := 0; i < 16; i++ {
		y[i] = 3.5 + 0.7*float64(i) + math.Sin(float64(i)*1.3)
		mask[i] = (i != 5 && i != 12) // sparse missing chips!
	}
	nuis := []int{W[0]}
	pool := W[1:]
	sumE := 0.0
	for _, r := range pool {
		sumE += ComputeV4EValue(y, mask, H, r, 1.0, pool, nuis, 0.08)
		sumE += ComputeV4EValue(y, mask, H, r, -1.0, pool, nuis, 0.08)
	}
	meanE := sumE / float64(2*len(pool))
	if math.Abs(meanE-1.0) > 1e-12 {
		t.Fatalf("null randomization expectation must be exactly 1.0, got %.15f", meanE)
	}
}

func TestStartTimeMixtureVilleBound(t *testing.T) {
	rng := NewSplitMix64(12345)
	crossings := 0
	const trials = 400
	for tr := 0; tr < trials; tr++ {
		mp := NewStartTimeMixtureEProcess()
		hit := false
		for step := 0; step < 300; step++ {
			// Exact null e-value: 2 with prob 0.5, 0 with prob 0.5 -> E[e] == 1
			ev := 0.0
			if rng.CoinSign() > 0 {
				ev = 2.0
			}
			if mp.Update(ev) >= 100.0 {
				hit = true
				break
			}
		}
		if hit {
			crossings++
		}
	}
	// Under Ville's inequality P(sup M_t >= 100) <= 0.01 (expect ~4/400)
	if crossings > 15 {
		t.Fatalf("excessive Ville crossings: %d/%d", crossings, trials)
	}
}

func TestPassivePeriodicCombVeto(t *testing.T) {
	rng := NewSplitMix64(99)
	n := 400
	si := make([]float64, n)
	sj := make([]float64, n)
	// Synchronized periodic square wave (period 100 ticks = 1 s) on two disjoint paths
	for i := 0; i < n; i++ {
		phase := i % 100
		v := 0.0
		if phase < 50 {
			v = 20.0
		}
		si[i] = v + 0.1*rng.Uniform(-1, 1)
		sj[i] = v + 0.1*rng.Uniform(-1, 1)
	}
	res := PasSubgroupEValues(&rng, si, sj, []int{-10, -5, 0, 5, 10}, true)
	if !res.Valid {
		t.Fatalf("expected valid passive evaluation")
	}
	for li, ev := range res.EVals {
		if ev > 0.801 {
			t.Fatalf("periodic comb veto failed at lag idx %d: e=%.3f > 0.80", li, ev)
		}
	}
}

func TestMinPlusPeelingAndEdgeExoneration(t *testing.T) {
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV4Controller(cfg)
	eCommon := ScionEdge{1, 1, 2, 1}
	eSlow := ScionEdge{2, 2, 3, 1}
	eFast := ScionEdge{2, 3, 4, 1}
	eDst1 := ScionEdge{3, 2, 9, 1}
	eDst2 := ScionEdge{4, 2, 9, 2}

	pFast := ScionPathInfo{PathID: 0, DstAS: 9, DirEdges: []ScionEdge{eCommon, eFast, eDst2}, ExpiryMs: math.Inf(1)}
	pSlow := ScionPathInfo{PathID: 1, DstAS: 9, DirEdges: []ScionEdge{eCommon, eSlow, eDst1}, ExpiryMs: math.Inf(1)}
	pFast.Finalize()
	pSlow.Finalize()
	ctrl.SetPaths([]ScionPathInfo{pFast, pSlow})

	// Feed high-BW observation on pFast (100 Mbps) and low-BW on pSlow (10 Mbps)
	ctrl.Graph.Observe(&pFast, 100.0, false, 20.0, 10.0, false, 1400, 100.0, 90.0, true, 10.0, 1)
	ctrl.Graph.Observe(&pSlow, 110.0, false, 20.0, 10.0, false, 1400, 10.0, 100.0, true, 10.0, 1)
	// Also add a second slow path so max/median >= 1.8x differentiation holds, and certify eDst1 as high!
	eAlt := ScionEdge{1, 2, 3, 3}
	pAlt := ScionPathInfo{PathID: 2, DstAS: 9, DirEdges: []ScionEdge{eAlt, eDst1}, ExpiryMs: math.Inf(1)}
	pSlow2 := ScionPathInfo{PathID: 3, DstAS: 9, DirEdges: []ScionEdge{eCommon, {2, 4, 5, 1}, {5, 2, 9, 3}}, ExpiryMs: math.Inf(1)}
	pSlow3 := ScionPathInfo{PathID: 4, DstAS: 9, DirEdges: []ScionEdge{eCommon, {2, 5, 6, 1}, {6, 2, 9, 4}}, ExpiryMs: math.Inf(1)}
	pAlt.Finalize()
	pSlow2.Finalize()
	pSlow3.Finalize()
	ctrl.Graph.Observe(&pAlt, 120.0, false, 20.0, 10.0, false, 1400, 95.0, 110.0, true, 10.0, 1)
	ctrl.Graph.Observe(&pSlow2, 125.0, false, 20.0, 10.0, false, 1400, 12.0, 115.0, true, 10.0, 1)
	ctrl.Graph.Observe(&pSlow3, 128.0, false, 20.0, 10.0, false, 1400, 11.0, 118.0, true, 10.0, 1)
	// CE-6: Single strike on eSlow MUST NOT certify bw_upper (prevents single opaque-path poisoning!)
	ctrl.Graph.RecomputeMinPlusPeeling(130.0)
	if !math.IsInf(ctrl.Graph.GetEdge(eSlow).BWUpper, 1) {
		t.Fatalf("CE-6 violated: single strike poisoned eSlow bw_upper=%.2f", ctrl.Graph.GetEdge(eSlow).BWUpper)
	}
	// Adding a 2nd independent path witness traversing eSlow certifies bw_upper <= 15 Mbps!
	pSlowW2 := ScionPathInfo{PathID: 5, DstAS: 9, DirEdges: []ScionEdge{eCommon, eSlow, eDst2}, ExpiryMs: math.Inf(1)}
	pSlowW2.Finalize()
	ctrl.Graph.Observe(&pSlowW2, 129.0, false, 20.0, 10.0, false, 1400, 11.5, 119.0, true, 10.0, 1)
	ctrl.Graph.RecomputeMinPlusPeeling(130.0)

	ebSlow := ctrl.Graph.GetEdge(eSlow)
	if ebSlow.BWUpper > 15.0 {
		t.Fatalf("expected eSlow uniquely peeled <= 15 Mbps with 2 witnesses, got %.2f", ebSlow.BWUpper)
	}
	ebCommon := ctrl.Graph.GetEdge(eCommon)
	if ebCommon.BWLower < 90.0 {
		t.Fatalf("expected eCommon lower bound >= 90 Mbps, got %.2f", ebCommon.BWLower)
	}

	// M2 fractional suspicion + exoneration (including 2-edge corridor delta=0.50 >= 0.25)
	ue := UndirectedEdge(eFast)
	ue2 := UndirectedEdge(eDst2)
	ctrl.Graph.UpdateEdgeSuspicion([]ScionEdge{ue, ue2}, 200.0)
	if ctrl.Graph.EdgeSuspicionNow(ue, 200.0) < 0.45 {
		t.Fatalf("expected 2-edge corridor suspicion >= 0.45, got %.2f", ctrl.Graph.EdgeSuspicionNow(ue, 200.0))
	}
	ctrl.Graph.ExonerateEdge(ue, 210.0, 0.30)
	if ctrl.Graph.EdgeSuspicionNow(ue, 210.0) > 0.0 {
		t.Fatalf("expected edge exonerated below threshold, got %.2f", ctrl.Graph.EdgeSuspicionNow(ue, 210.0))
	}
}

func TestSinglePathFastPathAndWrxGate(t *testing.T) {
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV4Controller(cfg)
	p0 := ScionPathInfo{PathID: 0, DstAS: 9, DirEdges: []ScionEdge{{1, 1, 9, 1}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0})
	probes := ctrl.SelectPathWeights(10.0, false, false, 0, 128, 1400, 0, 1000, 0, nil)
	if len(probes) != 0 || ctrl.Weights[0] != 1.0 {
		t.Fatalf("N=1 fast path failed: probes=%d w=%.2f", len(probes), ctrl.Weights[0])
	}

	// Verify W_rx gate blocks 200ms slow path when rwnd=128 and fast path runs 40 Mbps (20ms RTT)
	p1 := ScionPathInfo{PathID: 1, DstAS: 9, DirEdges: []ScionEdge{{1, 2, 9, 2}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0, p1})
	ctrl.Graph.Observe(&p0, 50.0, false, 20.0, 10.0, false, 1400, 40.0, 40.0, false, 10.0, 1)
	ctrl.Graph.Observe(&p1, 50.0, false, 200.0, 100.0, false, 1400, 40.0, 40.0, false, 100.0, 1)
	sfs := map[int]SubflowRuntime{
		0: {SRTTMs: 20.0, MinRTTMs: 20.0, PktBytes: 1400, TotalAcked: 50, DeliveryRateBMs: 5000.0},
		1: {SRTTMs: 200.0, MinRTTMs: 200.0, PktBytes: 1400, TotalAcked: 10, DeliveryRateBMs: 1000.0},
	}
	ctrl.SelectPathWeights(2000.0, false, false, 0, 128, 1400, 50, 5000, 0, sfs)
	if len(ctrl.Weights) != 1 || ctrl.Weights[0] != 1.0 {
		t.Fatalf("expected W_rx gate to block high-skew path 1, got weights=%v", ctrl.Weights)
	}
}

func TestShiftedSelfNuisanceExactNullAndPower(t *testing.T) {
	H := SylvesterHadamard(16)
	W := TrendOrthogonalIndices(16)
	mask := make([]bool, 16)
	for i := range mask {
		mask[i] = true
	}
	selfRow := W[0]
	nuis := []int{selfRow}
	pool := W[1:]

	// 1. Exact null E_H0[E] == 1.000000 at nonzero half-chip shifts {-2, -1, +1, +2}
	yNull := make([]float64, 16)
	for k := 0; k < 16; k++ {
		sh := 0.0
		if k+1 < 16 {
			sh = float64(H[selfRow][k+1])
		}
		yNull[k] = 10.0*sh + 0.5*float64(k) + math.Cos(float64(k))
	}
	for _, lag := range []int{-2, -1, 1, 2} {
		sumE := 0.0
		for _, r := range pool {
			sumE += ComputeV4EValueShifted(yNull, mask, H, r, 1.0, pool, nuis, 0.08, selfRow, lag)
			sumE += ComputeV4EValueShifted(yNull, mask, H, r, -1.0, pool, nuis, 0.08, selfRow, lag)
		}
		meanE := sumE / float64(2*len(pool))
		if math.Abs(meanE-1.0) > 1e-12 {
			t.Fatalf("shifted null E_H0[E] drifted at lag=%d: %.15f", lag, meanE)
		}
	}

	// 2. Under 10x self-modulation asymmetry at lag=+2, shifted projection recovers high power (E >> 1)
	tgtRow := pool[3]
	ySig := make([]float64, 16)
	for k := 0; k < 16; k++ {
		sh := 0.0
		if k+1 < 16 {
			sh = float64(H[selfRow][k+1])
		}
		ySig[k] = 10.0*sh + 1.0*float64(H[tgtRow][k])
	}
	eFixed := ComputeV4EValueShifted(ySig, mask, H, tgtRow, 1.0, pool, nuis, 0.08, selfRow, 2)
	if eFixed < 5.0 {
		t.Fatalf("expected strong shifted-lag power E >= 5.0 under 10x asymmetry, got %.3f", eFixed)
	}
}

func TestWrxSecondaryVerificationAndWirelessNonEmptyCut(t *testing.T) {
	// 1. N=2 equal-RTT paths with finite rwnd=100000 MUST probe unverified Path 1 (no permanent deadlock!)
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV4Controller(cfg)
	p0 := ScionPathInfo{PathID: 0, DstAS: 9, DirEdges: []ScionEdge{{1, 1, 9, 1}}, ExpiryMs: math.Inf(1)}
	p1 := ScionPathInfo{PathID: 1, DstAS: 9, DirEdges: []ScionEdge{{1, 2, 9, 2}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0, p1})
	probes := ctrl.SelectPathWeights(100.0, false, false, 0, 100000, 1400, 0, 1000, 0, nil)
	if len(probes) == 0 || probes[0].PathID != 1 {
		t.Fatalf("expected verification shadow probe on unverified Path 1 under rwnd>0, got %+v", probes)
	}
	ctrl.Graph.Observe(&p0, 120.0, false, 20.0, 10.0, false, 1400, 40.0, 100.0, false, 10.0, 1)
	ctrl.Graph.Observe(&p1, 120.0, false, 20.0, 10.0, false, 1400, 40.0, 100.0, true, 10.0, 1)
	ctrl.SelectPathWeights(400.0, false, false, 0, 100000, 1400, 20, 1000, 64, nil)
	if len(ctrl.Weights) != 2 {
		t.Fatalf("expected both equal-RTT paths admitted after probe verification, got weights=%v", ctrl.Weights)
	}

	// 2. Exonerated MinimalWirelessGuard MUST return true (congestion cut) whenever fq > thr (non-empty queue!)
	tr := NewScaleFreeOwdTracker()
	for i := 0; i < 20; i++ {
		tr.OnSample(float64(i*10), 10.0)
	}
	// Inject 1.5 ms shallow wired queue on 100 Mbps link (pktSerMs=0.112 -> thr=0.25 ms < 1.5 ms!)
	for i := 0; i < 10; i++ {
		tr.OnSample(float64(200+i*10), 11.5)
	}
	g := NewMinimalWirelessGuard()
	g.Exonerated = true
	g.LeaseEndMs = 20000.0
	g.LeaseHardCapMs = 22500.0
	if !g.ClassifyLoss(350.0, 340.0, &tr, 0.112, false, 20.0, 1.5) {
		t.Fatalf("MinimalWirelessGuard suppressed congestion loss on non-empty 1.5 ms shallow wired queue!")
	}

	// 3. MpPas lag grid must match C++ {-10,-5,0,5,10} (exact kHalfW=2 partition of [-120,+120] ms)
	//    and MpIJ/MpJI must match C++ {-2,-1,0,1,2} (half-chip shifts with exact adjacent-chip self projection).
	trk := newPairSbdTracker()
	wantPas := []int{-10, -5, 0, 5, 10}
	gotPas := trk.MpPas.Lags()
	if len(gotPas) != len(wantPas) {
		t.Fatalf("MpPas lag grid mismatch: got %v want %v", gotPas, wantPas)
	}
	for i := range wantPas {
		if gotPas[i] != wantPas[i] {
			t.Fatalf("MpPas lag grid mismatch: got %v want %v", gotPas, wantPas)
		}
	}
	wantAct := []int{-2, -1, 0, 1, 2}
	gotAct := trk.MpIJ.Lags()
	if len(gotAct) != len(wantAct) {
		t.Fatalf("MpIJ lag grid mismatch: got %v want %v", gotAct, wantAct)
	}
	for i := range wantAct {
		if gotAct[i] != wantAct[i] {
			t.Fatalf("MpIJ lag grid mismatch: got %v want %v", gotAct, wantAct)
		}
	}
}

func TestAuditBugFixesRegressions(t *testing.T) {
	// 1. A9: ScaleFreeOwdTracker.ResetBaseline clears ring5_ so stale pre-handover samples cannot bleed through
	tr := NewScaleFreeOwdTracker()
	for i := 0; i < 5; i++ {
		tr.OnSample(float64(i*10), 100.0)
	}
	tr.ResetBaseline(20.0, 100.0)
	med := tr.OnSample(110.0, 20.0)
	if math.Abs(med-20.0) > 1e-9 {
		t.Fatalf("ResetBaseline leaked stale ring5 sample: got median=%.2f want 20.0", med)
	}

	// 2. A3: Zombie cluster resurrection prevented on merge -> split
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV4Controller(cfg)
	p0 := ScionPathInfo{PathID: 0, DstAS: 9, DirEdges: []ScionEdge{{1, 1, 9, 1}}, ExpiryMs: math.Inf(1)}
	p1 := ScionPathInfo{PathID: 1, DstAS: 9, DirEdges: []ScionEdge{{1, 2, 9, 2}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0, p1})
	ctrl.Weights = map[int]float64{0: 0.5, 1: 0.5}
	ctrl.syncClusterFor([]int{1}, 100.0, 1400)
	if _, ok := ctrl.Clusters[1]; !ok {
		t.Fatalf("expected cluster 1 to exist prior to merge")
	}
	ctrl.syncClusterFor([]int{0, 1}, 200.0, 1400)
	if _, ok := ctrl.Clusters[1]; ok {
		t.Fatalf("merge into cluster 0 left zombie cluster 1 behind")
	}

	// 3. A4: C4 Scavenger LEDBAT++ OnLoss reduces ce.Cwnd via LedbatOnLoss without clobbering from ClusterOnLoss
	scCfg := DefaultControllerConfig()
	scCfg.TrafficClass = TrafficScavenger
	sc := NewSapexV4Controller(scCfg)
	sc.SetPaths([]ScionPathInfo{p0})
	sf := SubflowRuntime{SRTTMs: 20.0, MinRTTMs: 20.0, LatestRTTMs: 20.0, PktBytes: 1400, MaxCwnd: 200000}
	sc.OnAck(0, 100.0, 20.0, 10.0, false, 1400, -1, 80.0, false, false, false, 1024, 1, 1000, sf, map[int]SubflowRuntime{0: sf}, 1)
	sc.CCState[0].Cwnd = 40.0
	sc.OnLoss(0, 200.0, 180.0, 1400, false, false, 2, 999)
	if math.Abs(sc.CCState[0].Cwnd-20.0) > 1e-6 {
		t.Fatalf("LEDBAT++ OnLoss failed: got cwnd=%.2f want 20.0", sc.CCState[0].Cwnd)
	}

	// 4. A2: Entering P4_CUBIC from STARTUP clears BbrStartup so subsequent loss rounds do not double-cut
	cl := newClusterCcState(1, []int{0}, 100.0, 1000.0, 0.0, false, &ctrl.Graph.RNG)
	ctrl.applyExactClusterCubicCut(cl, 50.0, 20.0, 1400, true)
	if cl.BbrMode == BbrStartup {
		t.Fatalf("applyExactClusterCubicCut left BbrMode in BbrStartup")
	}

	// 5. P3 StepProbe resets ConsecNonemptyDrops once queue physically drains to empty, while standing queue still revokes in 3 RTTs
	trP3 := NewScaleFreeOwdTracker()
	for i := 0; i < 15; i++ {
		trP3.OnSample(float64(i*10), 15.0)
	}
	for i := 0; i < 6; i++ {
		trP3.OnSample(float64(200+i*10), 18.0) // +3 ms queue > jitCap (1.71 ms at 45 Mbps)
	}
	gP3 := NewMinimalWirelessGuard()
	gP3.Exonerated = true
	gP3.LeaseEndMs = 20000.0
	gP3.LeaseHardCapMs = 22500.0
	gP3.ClassifyLoss(300.0, 270.0, &trP3, 0.213, false, 30.0, 3.0)
	gP3.ClassifyLoss(340.0, 310.0, &trP3, 0.213, false, 30.0, 3.0)
	if gP3.ConsecNonemptyDrops != 2 || !gP3.Exonerated {
		t.Fatalf("expected 2 nonempty drops before drain, got consec=%d ex=%v", gP3.ConsecNonemptyDrops, gP3.Exonerated)
	}
	// Drain pipe back to empty (15.0 ms -> fq == 0 <= thr) and step probe on ACK
	for i := 0; i < 6; i++ {
		trP3.OnSample(float64(360+i*10), 15.0)
	}
	gP3.StepProbe(430.0, 30.0, &trP3, 0.213, false, false)
	if gP3.ConsecNonemptyDrops != 0 {
		t.Fatalf("StepProbe failed to reset ConsecNonemptyDrops on empty pipe: got %d", gP3.ConsecNonemptyDrops)
	}
	// Standing queue across 3 consecutive RTTs without drain MUST still revoke
	for i := 0; i < 6; i++ {
		trP3.OnSample(float64(500+i*10), 18.0)
	}
	gP3.ClassifyLoss(600.0, 570.0, &trP3, 0.213, false, 30.0, 3.0)
	gP3.ClassifyLoss(640.0, 610.0, &trP3, 0.213, false, 30.0, 3.0)
	gP3.ClassifyLoss(680.0, 650.0, &trP3, 0.213, false, 30.0, 3.0)
	if gP3.Exonerated || gP3.RevokeCount != 1 {
		t.Fatalf("expected standing queue across 3 RTTs to revoke lease, got ex=%v revokes=%d", gP3.Exonerated, gP3.RevokeCount)
	}

	// 6. P3 affirmative exoneration during BbrStartup transitions cluster cleanly to BbrProbeBWUp when queue is empty
	wCtrl := NewSapexV4Controller(DefaultControllerConfig())
	wCtrl.SetPaths([]ScionPathInfo{p0})
	sfW := SubflowRuntime{SRTTMs: 30.0, MinRTTMs: 30.0, LatestRTTMs: 30.0, PktBytes: 1200, MaxCwnd: 200000}
	wCtrl.OnAck(0, 100.0, 30.0, 15.0, false, 1200, -1, 70.0, false, false, false, 1024, 1, 1000, sfW, map[int]SubflowRuntime{0: sfW}, 1)
	wCtrl.CCState[0].P3Guard.Exonerated = true
	wCtrl.CCState[0].P3Guard.LeaseEndMs = 20000.0
	wCtrl.CCState[0].P3Guard.LeaseHardCapMs = 22500.0
	wCtrl.OnAck(0, 130.0, 30.0, 15.0, false, 1200, -1, 100.0, false, false, false, 1024, 2, 999, sfW, map[int]SubflowRuntime{0: sfW}, 1)
	if wCtrl.Clusters[0].BbrMode != BbrProbeBWUp {
		t.Fatalf("expected P3 exoneration during STARTUP to enter BbrProbeBWUp, got %d", wCtrl.Clusters[0].BbrMode)
	}
}
