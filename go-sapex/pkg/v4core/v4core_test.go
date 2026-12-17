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

	// M2 fractional suspicion + exoneration on directed edges (CE-5, including m=10 corridor with no 0.25 cliff!)
	ctrl.Graph.UpdateEdgeSuspicion([]ScionEdge{eFast, eDst2}, 200.0)
	if ctrl.Graph.EdgeSuspicionNow(eFast, 200.0) < 0.45 {
		t.Fatalf("expected 2-edge corridor suspicion >= 0.45, got %.2f", ctrl.Graph.EdgeSuspicionNow(eFast, 200.0))
	}
	ctrl.Graph.ExonerateEdge(eFast, 210.0, 0.30)
	if ctrl.Graph.EdgeSuspicionNow(eFast, 210.0) >= 0.20 {
		t.Fatalf("expected first exoneration step to decay suspicion < 0.20, got %.2f", ctrl.Graph.EdgeSuspicionNow(eFast, 210.0))
	}
	ctrl.Graph.ExonerateEdge(eFast, 220.0, 0.30)
	if ctrl.Graph.EdgeSuspicionNow(eFast, 220.0) > 0.0 {
		t.Fatalf("expected second exoneration step to clear suspicion to 0.0, got %.3f", ctrl.Graph.EdgeSuspicionNow(eFast, 220.0))
	}
	// Verify m=10 directed corridor retains non-zero fractional suspicion (0.10)
	longCorr := make([]ScionEdge, 10)
	for i := 0; i < 10; i++ {
		longCorr[i] = ScionEdge{ASU: uint32(10 + i), IFU: 1, ASV: uint32(11 + i), IFV: 1}
	}
	ctrl.Graph.UpdateEdgeSuspicion(longCorr, 250.0)
	if s := ctrl.Graph.EdgeSuspicionNow(longCorr[0], 250.0); math.Abs(s-0.10) > 1e-6 {
		t.Fatalf("expected 10-edge corridor suspicion=0.10 (no 0.25 cliff), got %.4f", s)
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

	// 3. MpIJ/MpJI lag grid must match C++ {-2,-1,0,1,2} (half-chip shifts with exact adjacent-chip self projection).
	trk := newPairSbdTracker()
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

	// 6. P3 affirmative exoneration preserves BbrStartup (protects 1 Gbps slow start) and promotes Cruise -> ProbeBWUp
	wCtrl := NewSapexV4Controller(DefaultControllerConfig())
	wCtrl.SetPaths([]ScionPathInfo{p0})
	sfW := SubflowRuntime{SRTTMs: 30.0, MinRTTMs: 30.0, LatestRTTMs: 30.0, PktBytes: 1200, MaxCwnd: 200000}
	wCtrl.OnAck(0, 100.0, 30.0, 15.0, false, 1200, -1, 70.0, false, false, false, 1024, 1, 1000, sfW, map[int]SubflowRuntime{0: sfW}, 1)
	wCtrl.CCState[0].P3Guard.Exonerated = true
	wCtrl.CCState[0].P3Guard.LeaseEndMs = 20000.0
	wCtrl.CCState[0].P3Guard.LeaseHardCapMs = 22500.0
	wCtrl.OnAck(0, 130.0, 30.0, 15.0, false, 1200, -1, 100.0, false, false, false, 1024, 2, 999, sfW, map[int]SubflowRuntime{0: sfW}, 1)
	if wCtrl.Clusters[0].BbrMode != BbrStartup {
		t.Fatalf("expected P3 exoneration during STARTUP to preserve BbrStartup, got %d", wCtrl.Clusters[0].BbrMode)
	}
	wCtrl.Clusters[0].P3ExActive = false
	wCtrl.Clusters[0].BbrMode = BbrProbeBWCruise
	wCtrl.OnAck(0, 160.0, 30.0, 15.0, false, 1200, -1, 130.0, false, false, false, 1024, 3, 998, sfW, map[int]SubflowRuntime{0: sfW}, 1)
	if wCtrl.Clusters[0].BbrMode != BbrProbeBWUp {
		t.Fatalf("expected P3 exoneration during CRUISE to enter BbrProbeBWUp, got %d", wCtrl.Clusters[0].BbrMode)
	}
}

func TestPhaseBRootCauseStructuralFixes(t *testing.T) {
	// 1. K=3 shifted nuisance projection: exact E_H0[E] == 1.0 & strong power under 3rd-path 10x interference
	H := SylvesterHadamard(16)
	W := TrendOrthogonalIndices(16)
	mask := make([]bool, 16)
	for i := range mask {
		mask[i] = true
	}
	selfRow, thirdRow := W[0], W[1]
	nuis := []int{selfRow, thirdRow}
	pool := W[2:]
	yNull := make([]float64, 16)
	for k := 0; k < 16; k++ {
		s1, s3 := 0.0, 0.0
		if k+1 < 16 {
			s1 = float64(H[selfRow][k+1])
			s3 = float64(H[thirdRow][k+1])
		}
		yNull[k] = 8.0*s1 + 12.0*s3 + 0.3*float64(k)
	}
	sumE := 0.0
	for _, r := range pool {
		sumE += ComputeV4EValueShifted(yNull, mask, H, r, 1.0, pool, nuis, 0.08, selfRow, 2)
		sumE += ComputeV4EValueShifted(yNull, mask, H, r, -1.0, pool, nuis, 0.08, selfRow, 2)
	}
	if meanE := sumE / float64(2*len(pool)); math.Abs(meanE-1.0) > 1e-12 {
		t.Fatalf("K=3 shifted nuisance null E_H0[E] drifted: %.15f", meanE)
	}
	tgtRow := pool[2]
	ySig := make([]float64, 16)
	for k := 0; k < 16; k++ {
		ySig[k] = yNull[k] + 1.5*float64(H[tgtRow][k])
	}
	if ev := ComputeV4EValueShifted(ySig, mask, H, tgtRow, 1.0, pool, nuis, 0.08, selfRow, 2); ev < 5.0 {
		t.Fatalf("K=3 shifted nuisance power too low: %.3f", ev)
	}

	// 2. HasOogSkewPeak catches 160 ms (16-tick) OOG shared burst and passes white noise
	rng := NewSplitMix64(777)
	nOog := 400
	base := make([]float64, nOog)
	for i := 1; i < nOog; i++ {
		base[i] = 0.85*base[i-1] + rng.Uniform(-2.0, 2.0)
	}
	siOog := make([]float64, nOog)
	sjOog := make([]float64, nOog)
	sjDisj := make([]float64, nOog)
	for i := 0; i < nOog; i++ {
		siOog[i] = base[i] + 0.15*rng.Uniform(-1, 1)
		if i >= 16 {
			sjOog[i] = base[i-16] + 0.15*rng.Uniform(-1, 1)
		}
		sjDisj[i] = 2.0 * rng.Uniform(-1, 1)
	}
	if !HasOogSkewPeak(siOog, sjOog, 0.04, 0.02) {
		t.Fatalf("HasOogSkewPeak missed 160 ms OOG shared signal")
	}
	if HasOogSkewPeak(siOog, sjDisj, 0.04, 0.02) {
		t.Fatalf("HasOogSkewPeak false-triggered on independent noise")
	}

	// 3. Two-tier coupling: ComputeUnknownCouplingFactor yields exact 1/n^2 scaling & 1.0 when ExoneratedDisjoint
	cfg := DefaultControllerConfig()
	ctrl := NewSapexV4Controller(cfg)
	p0 := ScionPathInfo{PathID: 0, DstAS: 9, DirEdges: []ScionEdge{{1, 1, 9, 1}}, ExpiryMs: math.Inf(1)}
	p1 := ScionPathInfo{PathID: 1, DstAS: 9, DirEdges: []ScionEdge{{1, 2, 9, 2}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0, p1})
	ctrl.Weights = map[int]float64{0: 0.5, 1: 0.5}
	cl0 := ctrl.syncClusterFor([]int{0}, 100.0, 1400)
	cl1 := ctrl.syncClusterFor([]int{1}, 100.0, 1400)
	cl0.Mode, cl0.Cwnd = ClusterP4Cubic, 40.0
	cl1.Mode, cl1.Cwnd = ClusterP4Cubic, 40.0
	if fc := ctrl.ComputeUnknownCouplingFactor(0, []int{0}, cl0, 40.0, 200.0); math.Abs(fc-0.25) > 1e-6 {
		t.Fatalf("expected 2-peer unknown f_c=0.25, got %.6f", fc)
	}
	trk01 := ctrl.Graph.getPairSBD(MakePathPairKey(0, 1))
	trk01.State = SbdExoneratedDisjoint
	trk01.StateExpiryMs = 20000.0
	if fc := ctrl.ComputeUnknownCouplingFactor(0, []int{0}, cl0, 40.0, 200.0); math.Abs(fc-1.0) > 1e-6 {
		t.Fatalf("expected exonerated peer f_c=1.0, got %.6f", fc)
	}

	// 4. Split/merge preserves P4_CUBIC & never respawns BbrStartup on running subflows
	cl0.BbrMode = BbrProbeBWCruise
	cl1.Mode = ClusterP4Cubic
	merged := ctrl.syncClusterFor([]int{0, 1}, 300.0, 1400)
	if merged.Mode != ClusterP4Cubic {
		t.Fatalf("merge lost P4_CUBIC mode from member cluster")
	}
	split1 := ctrl.syncClusterFor([]int{1}, 400.0, 1400)
	if split1.Mode != ClusterP4Cubic || split1.BbrMode == BbrStartup {
		t.Fatalf("split failed to preserve P4_CUBIC or respawned STARTUP: mode=%d bbr=%d", split1.Mode, split1.BbrMode)
	}

	// 5. HasBwDifferentiation triggers even when 3/4 paths are fast (max/min >= 1.8x)
	gBw := NewScaleFreeInterfaceGraph(42, true, true, true)
	for pid, bw := range []float64{100.0, 100.0, 100.0, 10.0} {
		ps := gBw.GetPath(pid, 10.0)
		ps.BWMeasured = true
		ps.BWMbps = bw
		ps.LastTs = 100.0
	}
	if !gBw.HasBwDifferentiation(150.0, nil) {
		t.Fatalf("HasBwDifferentiation missed 3-fast/1-slow spread")
	}

	// 6. PassesRwndGate sums rates over ALL faster admitted paths (a0 + a1)
	rCtrl := NewSapexV4Controller(DefaultControllerConfig())
	rp0 := ScionPathInfo{PathID: 0, DstAS: 9, DirEdges: []ScionEdge{{1, 1, 9, 1}}, ExpiryMs: math.Inf(1)}
	rp1 := ScionPathInfo{PathID: 1, DstAS: 9, DirEdges: []ScionEdge{{1, 2, 9, 2}}, ExpiryMs: math.Inf(1)}
	rp2 := ScionPathInfo{PathID: 2, DstAS: 9, DirEdges: []ScionEdge{{1, 3, 9, 3}}, ExpiryMs: math.Inf(1)}
	rCtrl.SetPaths([]ScionPathInfo{rp0, rp1, rp2})
	rCtrl.Graph.Observe(&rp0, 50.0, false, 20.0, 10.0, false, 1400, 10.0, 40.0, false, 10.0, 1)
	rCtrl.Graph.Observe(&rp1, 50.0, false, 20.0, 10.0, false, 1400, 10.0, 40.0, false, 10.0, 1)
	rCtrl.Graph.Observe(&rp2, 50.0, false, 200.0, 100.0, false, 1400, 10.0, 40.0, false, 100.0, 1)
	// Each fast path: 10 Mbps -> 0.893 pkt/ms * 200 ms = 178.6 pkts. Two fast paths -> 357.1 pkts.
	// With rwnd=300 (0.8*300 = 240): single fast path passes (178.6 <= 240), aggregate two fast paths MUST block (357.1 > 240)!
	if !rCtrl.passesRwndGate(2, []int{0}, false, 300, 1400, nil) {
		t.Fatalf("expected single fast path to pass rwnd=300")
	}
	if rCtrl.passesRwndGate(2, []int{0, 1}, false, 300, 1400, nil) {
		t.Fatalf("expected aggregate 2 fast paths to block slow path at rwnd=300")
	}

	// 7. LEDBAT++ modified slow start recovers quickly after periodic slowdown
	ceL := newSubflowCcState(20.0, 1400, false)
	ceL.Cwnd = 80.0
	sfL := SubflowRuntime{SRTTMs: 20.0, MinRTTMs: 20.0, LatestRTTMs: 20.0, PktBytes: 1400, MaxCwnd: 200000}
	ceL.LedbatNextSlowdown = 100.0
	LedbatOnAck(ceL, sfL, nil, 100.0, 1400, false, 25.0, 1)
	if ceL.Cwnd != 2.0 || math.Abs(ceL.SSThresh-60.0) > 1e-6 {
		t.Fatalf("LEDBAT++ slowdown did not save ssthresh=60: cwnd=%.2f ssthresh=%.2f", ceL.Cwnd, ceL.SSThresh)
	}
	LedbatOnAck(ceL, sfL, nil, 200.0, 1400, false, 25.0, 5)
	if math.Abs(ceL.Cwnd-7.0) > 1e-6 {
		t.Fatalf("LEDBAT++ modified slow start failed: cwnd=%.2f want 7.0", ceL.Cwnd)
	}

	// 8. RFC 9331 L4S Prague initializes alpha=1.0
	clL4 := newClusterCcState(1, []int{0}, 20.0, 1000.0, 0.0, true, &rng)
	if clL4.PragueAlpha != 1.0 {
		t.Fatalf("expected RFC 9331 initial PragueAlpha=1.0, got %.3f", clL4.PragueAlpha)
	}
}

func TestV41InterfaceAwareDisjointEvidenceAndExactNullShifts(t *testing.T) {
	// 1. Exact zero-MC null expectation E_{H0}[E] == 1.000000 across arbitrary half-chip shifts (|lag| <= 8) for K=2,3,4!
	H := SylvesterHadamard(16)
	W := TrendOrthogonalIndices(16)
	rng := NewSplitMix64(4141)
	y := make([]float64, 16)
	mask := make([]bool, 16)
	for i := 0; i < 16; i++ {
		y[i] = 12.0 + 1.5*float64(i) + 2.5*rng.Uniform(-1, 1)
		mask[i] = (i != 2 && i != 9 && i != 13) // 3 missing chips + strong linear drift
	}
	for lag := -10; lag <= 10; lag++ {
		for _, kNuis := range []int{1, 2, 3} {
			nuis := append([]int(nil), W[:kNuis]...)
			pool := append([]int(nil), W[kNuis:]...)
			selfRow := nuis[0]
			sumE := 0.0
			cnt := 0
			for _, tr := range pool {
				for _, sgn := range []float64{-1.0, 1.0} {
					sumE += ComputeV4EValueShifted(y, mask, H, tr, sgn, pool, nuis, 0.08, selfRow, lag)
					cnt++
				}
			}
			meanE := sumE / float64(cnt)
			if math.Abs(meanE-1.0) > 1e-12 {
				t.Fatalf("E_H0[E] violated at lag=%d kNuis=%d: got %.15f (want 1.0)", lag, kNuis, meanE)
			}
		}
	}

	// 2. IsTierADisjoint truth table (must fail closed on LocalIfaceID==0, same NIC, same SrcAS,
	//    SrcAS-as-transit bypass 101->102->201 vs 102->120->201, shared edge, shared transit AS)
	ctrl := NewSapexV4Controller(DefaultControllerConfig())
	pWifi := ScionPathInfo{PathID: 0, DstAS: 201, LocalIfaceID: 1, DirEdges: []ScionEdge{{101, 1, 110, 1}, {110, 2, 201, 1}}, ExpiryMs: math.Inf(1)}
	p5G := ScionPathInfo{PathID: 1, DstAS: 201, LocalIfaceID: 2, DirEdges: []ScionEdge{{102, 1, 120, 1}, {120, 2, 201, 2}}, ExpiryMs: math.Inf(1)}
	pNoIf := ScionPathInfo{PathID: 2, DstAS: 201, LocalIfaceID: 0, DirEdges: []ScionEdge{{103, 1, 130, 1}, {130, 2, 201, 3}}, ExpiryMs: math.Inf(1)}
	pSameSrc := ScionPathInfo{PathID: 3, DstAS: 201, LocalIfaceID: 3, DirEdges: []ScionEdge{{101, 2, 140, 1}, {140, 2, 201, 4}}, ExpiryMs: math.Inf(1)}
	pShTr := ScionPathInfo{PathID: 4, DstAS: 201, LocalIfaceID: 4, DirEdges: []ScionEdge{{104, 1, 110, 3}, {110, 4, 201, 5}}, ExpiryMs: math.Inf(1)}
	pSrcAsTransit := ScionPathInfo{PathID: 5, DstAS: 201, LocalIfaceID: 1, DirEdges: []ScionEdge{{101, 3, 102, 9}, {102, 8, 201, 6}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{pWifi, p5G, pNoIf, pSameSrc, pShTr, pSrcAsTransit})
	if !ctrl.isTierADisjoint(0, 1) {
		t.Fatalf("expected Tier-A disjoint Wi-Fi(101->110->201) + 5G(102->120->201) to be true")
	}
	if ctrl.isTierADisjoint(0, 2) {
		t.Fatalf("expected LocalIfaceID==0 to fail closed (false)")
	}
	if ctrl.isTierADisjoint(0, 3) {
		t.Fatalf("expected same SrcAS (101) to fail closed (false)")
	}
	if ctrl.isTierADisjoint(0, 4) {
		t.Fatalf("expected shared transit AS (110) to fail closed (false)")
	}
	if ctrl.isTierADisjoint(5, 1) {
		t.Fatalf("expected SrcAS-as-transit overlap (101->102->201 vs 102->120->201) to fail closed (false)")
	}

	// 3. MaxAllLagSlowCorr separates shared 200 ms sawtooth under 50 ms RLC spikes from independent noise
	n := 500
	si := make([]float64, n)
	sjShared := make([]float64, n)
	sjDisj := make([]float64, n)
	for i := 0; i < n; i++ {
		saw0 := 25.0 * float64(i%100) / 100.0
		saw1 := 25.0 * float64((i+12)%100) / 100.0
		rlc := 0.0
		if i%23 == 0 || i%23 == 1 {
			rlc = 40.0
		}
		si[i] = saw0 + 1.5*rng.Uniform(-1, 1)
		sjShared[i] = saw1 + rlc + 3.0*rng.Uniform(-1, 1)
		sjDisj[i] = rlc + 4.0*rng.Uniform(-1, 1)
	}
	rShared := MaxAllLagSlowCorr(si, sjShared, 25, 20, 0.02)
	rDisj := MaxAllLagSlowCorr(si, sjDisj, 25, 20, 0.02)
	if rShared < 0.45 {
		t.Fatalf("expected shared slow sawtooth corr >= 0.45 under RLC bursts, got %.3f", rShared)
	}
	if rDisj >= 0.36 {
		t.Fatalf("expected disjoint noise slow corr < 0.36, got %.3f", rDisj)
	}

	// 4. R1-1/R1-2 regressions: staggered-join tail alignment, boxTicks<1 NaN guard, zero-variance policer fail-closed, d_rtt>350ms fail-closed, ECN OOG veto
	if !math.IsNaN(MaxAllLagSlowCorr(si, sjShared, 25, 0, 0.02)) {
		t.Fatalf("expected boxTicks=0 to return NaN")
	}
	flat := make([]float64, n)
	if !math.IsNaN(MaxAllLagSlowCorr(flat, flat, 25, 10, 0.02)) {
		t.Fatalf("expected zero-variance policer series to return NaN (fail-closed)")
	}
	// Staggered join: si spans 600 ticks [0..599], sj spans last 450 ticks [150..599] with identical shared sawtooth at the overlapping tail!
	siLong := make([]float64, 600)
	sjLate := make([]float64, 450)
	for i := 0; i < 600; i++ {
		if i < 150 {
			siLong[i] = 5.0 * rng.Uniform(-1, 1)
		} else {
			siLong[i] = 24.0 * float64((i-150)%100) / 100.0
		}
	}
	for i := 0; i < 450; i++ {
		sjLate[i] = 24.0 * float64(i%100) / 100.0
	}
	if rStag := MaxAllLagSlowCorr(siLong, sjLate, 25, 10, 0.02); math.IsNaN(rStag) || rStag < 0.90 {
		t.Fatalf("staggered-join tail alignment failed: got r=%.4f want >= 0.90", rStag)
	}
	// EvalSlowPassiveVeto fail-closed on flat policer & dRTT > 350 ms; veto on ECN OOG peak!
	vCtrl := NewSapexV4Controller(DefaultControllerConfig())
	vCtrl.SetPaths([]ScionPathInfo{pWifi, p5G})
	for k := 0; k < 550; k++ {
		tMs := float64(k+1) * 10.0
		vCtrl.Graph.Observe(&pWifi, tMs, false, 20.0, 10.0, false, 1400, -1, tMs-20.0, false, 10.0, 1)
		vCtrl.Graph.Observe(&p5G, tMs, false, 60.0, 30.0, false, 1400, -1, tMs-60.0, false, 30.0, 1)
	}
	if evFlat := vCtrl.evalSlowPassiveVeto(0, 1, 5510.0, 40.0, 0.36); evFlat.valid {
		t.Fatalf("zero-variance flat policer failed open: %+v", evFlat)
	}
	if evHuge := vCtrl.evalSlowPassiveVeto(0, 1, 5510.0, 400.0, 0.36); evHuge.valid {
		t.Fatalf("dRTT=400ms > 350ms lag-grid horizon failed open: %+v", evHuge)
	}
	// Shared flat-OWD ECN sawtooth on a shared ECN bottleneck MUST be powered and vetoed!
	eCtrl := NewSapexV4Controller(DefaultControllerConfig())
	eCtrl.SetPaths([]ScionPathInfo{pWifi, p5G})
	for k := 0; k < 550; k++ {
		tMs := float64(k+1) * 10.0
		ecn0 := (k % 60) >= 40
		ecn1 := ((k + 4) % 60) >= 40
		eCtrl.Graph.Observe(&pWifi, tMs, false, 20.0, 10.0, ecn0, 1400, -1, tMs-20.0, false, 10.0, 1)
		eCtrl.Graph.Observe(&p5G, tMs, false, 60.0, 30.0, ecn1, 1400, -1, tMs-60.0, false, 30.0, 1)
	}
	if evEcn := eCtrl.evalSlowPassiveVeto(0, 1, 5510.0, 40.0, 0.36); !evEcn.valid || !evEcn.vetoed {
		t.Fatalf("shared flat-OWD ECN sawtooth failed to veto: %+v", evEcn)
	}
}

func TestV41RootCauseMultiNicCurationStructuralFixes(t *testing.T) {
	// 1. Attack 6 (Downstream gem & regime-shift lockout): 15M incumbent p0 on 100M fe1 MUST promote 100M (and 30M) shadow gem p1!
	cfg := DefaultControllerConfig()
	cfg.KMax = 2
	ctrl := NewSapexV4Controller(cfg)
	p0 := ScionPathInfo{PathID: 0, DstAS: 201, LocalIfaceID: 1, DirEdges: []ScionEdge{{101, 1, 110, 1}, {110, 2, 111, 1}, {111, 2, 201, 1}}, ExpiryMs: math.Inf(1)}
	p1 := ScionPathInfo{PathID: 1, DstAS: 201, LocalIfaceID: 1, DirEdges: []ScionEdge{{101, 1, 110, 1}, {110, 3, 112, 1}, {112, 2, 201, 2}}, ExpiryMs: math.Inf(1)}
	p2 := ScionPathInfo{PathID: 2, DstAS: 201, LocalIfaceID: 2, DirEdges: []ScionEdge{{102, 1, 120, 1}, {120, 2, 201, 3}}, ExpiryMs: math.Inf(1)}
	p3 := ScionPathInfo{PathID: 3, DstAS: 201, LocalIfaceID: 2, DirEdges: []ScionEdge{{102, 1, 121, 1}, {121, 2, 201, 4}}, ExpiryMs: math.Inf(1)}
	ctrl.SetPaths([]ScionPathInfo{p0, p1, p2, p3})
	ctrl.WorkingSet = []int{0, 2}
	// Cold-start MaybeProbe emits active self-capacity calibration probes for active incumbents first!
	probes0 := ctrl.SelectPathWeights(0.0, false, false, 0, 0, 1400, 0, 10000, 0, nil)
	gotCal0, gotCal2 := false, false
	for _, pr := range probes0 {
		if pr.PacketPair && pr.PathID == 0 {
			gotCal0 = true
		}
		if pr.PacketPair && pr.PathID == 2 {
			gotCal2 = true
		}
	}
	if !gotCal0 || !gotCal2 {
		t.Fatalf("expected cold-start multi-NIC self-calibration probes on active [0,2], got %+v", probes0)
	}
	// p0 has own capacity 15M & data 15M; p1 has shadow capacity 100M; p2/p3 have 20M
	ctrl.Graph.Observe(&p0, 100.0, false, 20.0, 10.0, false, 1400, 15.0, 80.0, true, 10.0, 1)
	ps0 := ctrl.Graph.GetPath(0, 10.0)
	ps0.BWFromData, ps0.BWMbps, ps0.BWMeasured, ps0.Verified = true, 15.0, true, true
	ctrl.Graph.Observe(&p1, 110.0, false, 20.0, 10.0, false, 1400, 100.0, 90.0, true, 10.0, 1)
	ctrl.Graph.Observe(&p1, 250.0, false, 20.0, 10.0, false, 1400, 100.0, 230.0, true, 10.0, 1)
	ctrl.Graph.Observe(&p2, 120.0, false, 40.0, 20.0, false, 1400, 20.0, 80.0, true, 20.0, 1)
	ctrl.Graph.Observe(&p3, 130.0, false, 45.0, 22.5, false, 1400, 20.0, 85.0, true, 22.5, 1)
	ctrl.SelectPathWeights(2000.0, false, false, 0, 1024, 1400, 200, 10000, 0, nil)
	if !containsInt(ctrl.WorkingSet, 1) || !containsInt(ctrl.WorkingSet, 2) {
		t.Fatalf("Attack 6 FAILED: 100M downstream gem p1 locked out by 15M incumbent p0: ws=%v", ctrl.WorkingSet)
	}

	// 2. L13/L14 self-capacity stability: congested incumbent (data=12M, fresh pair=30M) stays rock-solid vs 20 shadow paths at 30M!
	stCtrl := NewSapexV4Controller(cfg)
	var stPaths []ScionPathInfo
	for i := 0; i < 20; i++ {
		stPaths = append(stPaths, ScionPathInfo{
			PathID: i, DstAS: 201, LocalIfaceID: 1,
			DirEdges: []ScionEdge{{101, 1, 110, 1}, {110, uint16(2 + i), uint32(130 + i), 1}, {uint32(130 + i), 2, 201, uint16(1 + i)}},
			ExpiryMs: math.Inf(1),
		})
	}
	stPaths = append(stPaths, ScionPathInfo{
		PathID: 20, DstAS: 201, LocalIfaceID: 2,
		DirEdges: []ScionEdge{{102, 1, 120, 1}, {120, 2, 201, 30}},
		ExpiryMs: math.Inf(1),
	})
	stCtrl.SetPaths(stPaths)
	stCtrl.WorkingSet = []int{0, 20}
	for i := range stPaths {
		rtt := 32.0
		bw := 30.0
		if stPaths[i].PathID == 20 {
			rtt, bw = 70.0, 25.0
		}
		stCtrl.Graph.Observe(&stPaths[i], 200.0, false, rtt, rtt*0.5, false, 1400, bw, 200.0-rtt, true, rtt*0.5, 1)
	}
	psSt0 := stCtrl.Graph.GetPath(0, 16.0)
	psSt0.BWFromData, psSt0.BWMbps = true, 12.0 // congested fair-share vs CUBIC, fresh PairBWMbps == 30.0!
	stCtrl.SelectPathWeights(2500.0, false, false, 0, 1024, 1400, 500, 10000, 0, nil)
	if !containsInt(stCtrl.WorkingSet, 0) || !containsInt(stCtrl.WorkingSet, 20) {
		t.Fatalf("L13 self-capacity stability FAILED: incumbent 0 evicted by identical-capacity shadow path: ws=%v", stCtrl.WorkingSet)
	}

	// 3. Attack 7 (Avoidable L2 / dual-homed DstAS escape + clones + lower-tier clean alt) AND L14 2-witness lock!
	a7Ctrl := NewSapexV4Controller(cfg)
	var a7Paths []ScionPathInfo
	a7Paths = append(a7Paths, ScionPathInfo{PathID: 0, DstAS: 201, LocalIfaceID: 1, DirEdges: []ScionEdge{{101, 1, 110, 1}, {110, 2, 201, 1}}, ExpiryMs: math.Inf(1)})
	// 15 bad clones on NIC 2 all entering bad DstAS border router 201#2 (40M, 30..31.4ms)
	for i := 0; i < 15; i++ {
		a7Paths = append(a7Paths, ScionPathInfo{
			PathID: 1 + i, DstAS: 201, LocalIfaceID: 2,
			DirEdges: []ScionEdge{{102, 1, uint32(120 + i), 1}, {uint32(120 + i), 2, 201, 2}},
			ExpiryMs: math.Inf(1),
		})
	}
	// Clean path 20 on NIC 2 entering uncongested border router 201#3 (lower tier 25M, 32ms)
	a7Paths = append(a7Paths, ScionPathInfo{
		PathID: 20, DstAS: 201, LocalIfaceID: 2,
		DirEdges: []ScionEdge{{102, 2, 160, 1}, {160, 2, 201, 3}},
		ExpiryMs: math.Inf(1),
	})
	a7Ctrl.SetPaths(a7Paths)
	for i := range a7Paths {
		pid := a7Paths[i].PathID
		bw, rtt := 40.0, 30.0+0.1*float64(pid)
		if pid == 0 {
			bw, rtt = 40.0, 20.0
		} else if pid == 20 {
			bw, rtt = 25.0, 32.0
		}
		a7Ctrl.Graph.Observe(&a7Paths[i], 200.0, false, rtt, rtt*0.5, false, 1400, bw, 200.0-rtt, true, rtt*0.5, 1)
	}
	a7Ctrl.WorkingSet = []int{0, 1}
	trk01 := a7Ctrl.Graph.getPairSBD(MakePathPairKey(0, 1))
	trk01.State = SbdShared
	trk01.StateExpiryMs = 30000.0
	a7Ctrl.LastCurateMs = -1e9
	a7Ctrl.SelectPathWeights(3000.0, false, false, 0, 1024, 1400, 500, 10000, 0, nil)
	if !containsInt(a7Ctrl.WorkingSet, 0) || !containsInt(a7Ctrl.WorkingSet, 20) {
		t.Fatalf("Attack 7 FAILED: expected escape to clean egress path 20 despite 15 clones & lower tier, got ws=%v", a7Ctrl.WorkingSet)
	}
	// Now confirm 2nd Tier-A witness (0, 20) Shared too -> unavoidable L14 lock (MUST stay on [0, 20], zero 3rd rotation!)
	trk020 := a7Ctrl.Graph.getPairSBD(MakePathPairKey(0, 20))
	trk020.State = SbdShared
	trk020.StateExpiryMs = 30000.0
	a7Ctrl.LastCurateMs = -1e9
	a7Ctrl.SelectPathWeights(5000.0, false, false, 0, 1024, 1400, 800, 10000, 0, nil)
	if !containsInt(a7Ctrl.WorkingSet, 0) || !containsInt(a7Ctrl.WorkingSet, 20) {
		t.Fatalf("L14 2-witness unavoidable lock FAILED: expected [0, 20] retained, got ws=%v", a7Ctrl.WorkingSet)
	}

	// 4. Attack 7 Mirrored Anchor-Side Escape: p1 (20ms) + p2 (22ms, clean) on NIC 2, sole p0 (35ms) on NIC 1!
	mCtrl := NewSapexV4Controller(cfg)
	mp0 := ScionPathInfo{PathID: 0, DstAS: 201, LocalIfaceID: 1, DirEdges: []ScionEdge{{101, 1, 110, 1}, {110, 2, 201, 1}}, ExpiryMs: math.Inf(1)}
	mp1 := ScionPathInfo{PathID: 1, DstAS: 201, LocalIfaceID: 2, DirEdges: []ScionEdge{{102, 1, 120, 1}, {120, 2, 201, 2}}, ExpiryMs: math.Inf(1)}
	mp2 := ScionPathInfo{PathID: 2, DstAS: 201, LocalIfaceID: 2, DirEdges: []ScionEdge{{102, 2, 125, 1}, {125, 2, 201, 3}}, ExpiryMs: math.Inf(1)}
	mCtrl.SetPaths([]ScionPathInfo{mp0, mp1, mp2})
	mCtrl.Graph.Observe(&mp0, 200.0, false, 35.0, 17.5, false, 1400, 40.0, 165.0, true, 17.5, 1)
	mCtrl.Graph.Observe(&mp1, 200.0, false, 20.0, 10.0, false, 1400, 40.0, 180.0, true, 10.0, 1)
	mCtrl.Graph.Observe(&mp2, 200.0, false, 22.0, 11.0, false, 1400, 40.0, 178.0, true, 11.0, 1)
	mCtrl.WorkingSet = []int{1, 0}
	mtrk := mCtrl.Graph.getPairSBD(MakePathPairKey(0, 1))
	mtrk.State = SbdShared
	mtrk.StateExpiryMs = 30000.0
	mCtrl.LastCurateMs = -1e9
	mCtrl.SelectPathWeights(3000.0, false, false, 0, 1024, 1400, 500, 10000, 0, nil)
	if !containsInt(mCtrl.WorkingSet, 0) || !containsInt(mCtrl.WorkingSet, 2) {
		t.Fatalf("Attack 7 mirrored anchor-side escape FAILED: expected [2, 0], got ws=%v", mCtrl.WorkingSet)
	}
}
