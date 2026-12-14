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
	res := PasSubgroupEValues(&rng, si, sj, []int{-8, -4, 0, 4, 8}, true)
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
	ctrl.Graph.RecomputeMinPlusPeeling(130.0)

	ebSlow := ctrl.Graph.GetEdge(eSlow)
	if ebSlow.BWUpper > 15.0 {
		t.Fatalf("expected eSlow uniquely peeled <= 15 Mbps, got %.2f", ebSlow.BWUpper)
	}
	ebCommon := ctrl.Graph.GetEdge(eCommon)
	if ebCommon.BWLower < 90.0 {
		t.Fatalf("expected eCommon lower bound >= 90 Mbps, got %.2f", ebCommon.BWLower)
	}

	// M2 fractional suspicion + exoneration
	ue := UndirectedEdge(eFast)
	ctrl.Graph.UpdateEdgeSuspicion([]ScionEdge{ue}, 200.0)
	if ctrl.Graph.EdgeSuspicionNow(ue, 200.0) < 0.65 {
		t.Fatalf("expected active suspicion >= 0.65")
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
