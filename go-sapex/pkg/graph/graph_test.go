package graph

import (
	"fmt"
	"math"
	"sync"
	"testing"
	"time"
)

func makeTestPath(id string, hops ...string) *PathDescriptor {
	var edges []DirEdge
	var transit []string
	for i := 0; i+1 < len(hops); i++ {
		edges = append(edges, DirEdge{From: hops[i], To: hops[i+1]})
	}
	if len(hops) > 2 {
		transit = hops[1 : len(hops)-1]
	}
	return NewPathDescriptor(id, edges, transit, 1472, time.Now().Add(time.Hour), 25.0, 0, nil)
}

func TestKaczmarzAndDovrolisPacketPairFilter(t *testing.T) {
	g := NewHostInterfaceGraph("host-1", 1)
	p1 := makeTestPath("p1", "1-101#1", "1-111#1", "1-120#1")
	p2 := makeTestPath("p2", "1-101#2", "1-112#1", "1-120#2")

	// Clean uncompressed packet-pair updates bw_lower_mbps
	g.ObservePathFeedback(Feedback{
		Desc: p1, NowMs: 100, HasRTT: true, RTTMs: 40, HasRelOWD: true, RelOWDMs: 20,
		PacketSize: 64, IsShadow: true, PairBWMbps: 55.0,
	})
	g.RLock()
	if !g.PathStats["p1"].BWMeasured || g.PathStats["p1"].BWMbps != 55.0 {
		t.Fatalf("expected clean packet-pair 55 Mbps, got %+v", g.PathStats["p1"])
	}
	for _, e := range p1.DirEdges {
		if g.EdgeBeliefs[e].BWLowerMbps != 55.0 {
			t.Fatalf("expected edge %v bw_lower 55.0, got %.2f", e, g.EdgeBeliefs[e].BWLowerMbps)
		}
	}
	g.RUnlock()

	// Compressed packet-pair (queue sample = 12ms >= 4ms) must NOT poison bw_lower_mbps!
	g.ObservePathFeedback(Feedback{
		Desc: p2, NowMs: 100, HasRTT: true, RTTMs: 40, HasRelOWD: true, RelOWDMs: 20,
		PacketSize: 64, IsShadow: true, PairBWMbps: 10.0,
	})
	g.ObservePathFeedback(Feedback{
		Desc: p2, NowMs: 200, HasRTT: true, RTTMs: 52, HasRelOWD: true, RelOWDMs: 32,
		PacketSize: 64, IsShadow: true, PairBWMbps: 95.0,
	})
	g.RLock()
	for _, e := range p2.DirEdges {
		if g.EdgeBeliefs[e].BWLowerMbps >= 20.0 {
			t.Fatalf("compressed pair poisoned edge %v: bw_lower=%.2f", e, g.EdgeBeliefs[e].BWLowerMbps)
		}
	}
	g.RUnlock()
}

func TestGraphBisectionLocalizesExactDeadEdge(t *testing.T) {
	g := NewHostInterfaceGraph("host-bisect", 2)
	pDead := makeTestPath("dead", "A#1", "B#1", "C#1")
	pShare := makeTestPath("share", "A#1", "B#1", "D#1")

	g.Lock()
	g.QuarantinePathLocked(pDead.ID, 1000)
	g.PendingBisections[pDead.ID] = &BisectionState{
		TsMs:     1000,
		DeadDesc: pDead,
		Probes:   map[uint32]*PathDescriptor{1: pShare},
		Acked:    map[string]*PathDescriptor{pShare.ID: pShare},
		TimedOut: map[string]*PathDescriptor{},
	}
	resolved := g.ResolveBisectionLocked(pDead.ID, 1050)
	if !resolved {
		t.Fatalf("expected bisection to resolve")
	}
	if g.IsPathQuarantinedLocked(pShare, 1060) {
		t.Fatalf("healthy shared-hop backup must NOT be quarantined")
	}
	if !g.IsPathQuarantinedLocked(pDead, 1060) {
		t.Fatalf("dead path's unique hop B#1->C#1 must be quarantined")
	}
	g.Unlock()
}

func TestDiagonalKalmanEliminationAndCompositeLockIn(t *testing.T) {
	g := NewHostInterfaceGraph("host-v2", 5)
	pHi := makeTestPath("hi", "101#1", "112#1", "122#1", "201#1")
	pMix := makeTestPath("mix", "101#1", "112#1", "122#1", "130#1")
	eHi1 := DirEdge{From: "101#1", To: "112#1"}
	eBad := DirEdge{From: "122#1", To: "130#1"}

	// Warm pHi heavily so its edges have low variance and proven 55 Mbps lower bound
	for i := 0; i < 20; i++ {
		g.ObservePathFeedback(Feedback{
			Desc: pHi, NowMs: 100 + float64(i)*10, HasRTT: true, RTTMs: 30, HasRelOWD: true, RelOWDMs: 15,
			PacketSize: 64, IsShadow: true, PairBWMbps: 55.0,
		})
	}
	g.RLock()
	d0HiBefore := g.EdgeBeliefs[eHi1].D0Ms
	g.RUnlock()

	// Observe pMix with 45ms OWD and 10 Mbps bottleneck (unique unexplained edge is eBad!)
	g.ObservePathFeedback(Feedback{
		Desc: pMix, NowMs: 320, HasRTT: true, RTTMs: 90, HasRelOWD: true, RelOWDMs: 45,
		PacketSize: 64, IsShadow: true, PairBWMbps: 10.0,
	})

	g.RLock()
	// 1. Diagonal-Kalman keeps well-observed edge crisp and pushes innovation onto unobserved edge
	if math.Abs(g.EdgeBeliefs[eHi1].D0Ms-d0HiBefore) > 2.0 {
		t.Fatalf("Diagonal-Kalman perturbed high-confidence edge too much: %.2f -> %.2f", d0HiBefore, g.EdgeBeliefs[eHi1].D0Ms)
	}
	if g.EdgeBeliefs[eBad].D0Ms <= 20.0 {
		t.Fatalf("Diagonal-Kalman failed to absorb delay onto unobserved edge: %.2f", g.EdgeBeliefs[eBad].D0Ms)
	}
	// 2. Unit-propagation deterministically eliminates eBad
	ub, ok := g.EdgeUpperBW[eBad]
	if !ok || math.Abs(ub.UBMbps-10.0) > 0.1 {
		t.Fatalf("expected eBad upper bound 10.0 Mbps, got ok=%v ub=%+v", ok, ub)
	}
	if g.EdgeBeliefs[eBad].NarrowProb < 0.95 || g.EdgeBeliefs[eHi1].NarrowProb != 0.0 {
		t.Fatalf("unexpected narrow probs: bad=%.2f hi=%.2f", g.EdgeBeliefs[eBad].NarrowProb, g.EdgeBeliefs[eHi1].NarrowProb)
	}
	g.RUnlock()

	// 3. Composite Delay + ECN + Loss Lock-In samples
	g.ObservePathFeedback(Feedback{
		Desc: pHi, NowMs: 400, HasRTT: true, RTTMs: 32, HasRelOWD: true, RelOWDMs: 17,
		ECNMarked: true, PacketSize: 1400, HasTxTime: true, TxTimeMs: 370,
	})
	g.ObservePathFeedback(Feedback{
		Desc: pHi, NowMs: 450, IsLoss: true, PacketSize: 1400, HasTxTime: true, TxTimeMs: 420,
	})
	g.RLock()
	samples := g.PathStats["hi"].LockInSamples
	if len(samples) < 2 {
		t.Fatalf("expected >= 2 LockInSamples, got %d", len(samples))
	}
	if math.Abs(samples[len(samples)-2].QMs-20.0) > 0.2 {
		t.Fatalf("expected ECN composite sample ~20.0 (q=2 + 18), got %.2f", samples[len(samples)-2].QMs)
	}
	if math.Abs(samples[len(samples)-1].QMs-35.0) > 0.1 {
		t.Fatalf("expected Loss composite sample 35.0, got %.2f", samples[len(samples)-1].QMs)
	}
	g.RUnlock()
}

func TestHostInterfaceGraphConcurrentRace(t *testing.T) {
	g := NewHostInterfaceGraph("host-race", 3)
	paths := make([]*PathDescriptor, 20)
	for i := range paths {
		paths[i] = makeTestPath(fmt.Sprintf("p%d", i), "src#1", fmt.Sprintf("mid%d#1", i%5), fmt.Sprintf("dst%d#1", i%4))
	}
	var wg sync.WaitGroup
	for w := 0; w < 8; w++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			for iter := 0; iter < 150; iter++ {
				p := paths[(id+iter)%len(paths)]
				g.ObservePathFeedback(Feedback{
					Desc: p, NowMs: float64(100 + iter), HasRTT: true, RTTMs: 30 + float64(iter%10),
					HasRelOWD: true, RelOWDMs: 15 + float64(iter%5), PacketSize: 1350,
				})
				g.RLock()
				_, _, _ = g.PredictGraphPotentialLocked(p, float64(100+iter), 3.5, 18.0, 50.0)
				g.RUnlock()
			}
		}(w)
	}
	wg.Wait()
}
