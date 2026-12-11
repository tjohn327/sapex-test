package graph

import (
	"fmt"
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
