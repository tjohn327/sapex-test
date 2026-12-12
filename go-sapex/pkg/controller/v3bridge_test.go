package controller

import (
	"testing"
	"time"

	"github.com/tjohn327/go-sapex/pkg/graph"
	"github.com/tjohn327/go-sapex/pkg/v3core"
)

func TestV3BridgePolicyAsyncAndZeroTrustSCMP(t *testing.T) {
	now := time.Now()
	cfg := DefaultV3Config()
	cfg.Core.KMax = 2
	cfg.Policy = Policy{
		MinMTU:       1400,
		ExpiryDrain:  1500 * time.Millisecond,
		ExcludedASes: map[string]struct{}{"1-ff00:0:666": {}},
	}
	v3 := NewV3Controller(cfg, now)
	defer v3.Close()

	mk := func(id, mid, transit string, mtu int, exp time.Time, lat float64) *graph.PathDescriptor {
		return graph.NewPathDescriptor(id, []graph.DirEdge{
			{From: "1-ff00:0:101#1", To: mid + "#1"},
			{From: mid + "#2", To: "2-ff00:0:201#1"},
		}, []string{transit}, mtu, exp, lat, 0, nil)
	}
	p1 := mk("p1", "1-ff00:0:111", "1-ff00:0:111", 1500, now.Add(time.Minute), 20)
	p2 := mk("p2", "1-ff00:0:112", "1-ff00:0:112", 1500, now.Add(time.Minute), 22)
	pBan := mk("ban", "1-ff00:0:666", "1-ff00:0:666", 1500, now.Add(time.Minute), 5)
	pMTU := mk("mtu", "1-ff00:0:113", "1-ff00:0:113", 1280, now.Add(time.Minute), 5)

	v3.SetCandidates([]*graph.PathDescriptor{p1, p2, pBan, pMTU})

	sf := v3core.SubflowRuntime{Inflight: 10, MaxCwnd: 200000, PktBytes: 1400, SRTTMs: 40, MinRTTMs: 40, LatestRTTMs: 40}
	sfs := map[string]v3core.SubflowRuntime{"p1": sf, "p2": sf}
	v3.OnAck("p1", 50, 40, 20, false, 1400, 50, 10, true, false, false, 1024, 10, 1000, sf, sfs, 1)
	v3.OnAck("p2", 50, 44, 22, false, 1400, 50, 10, true, false, false, 1024, 10, 1000, sf, sfs, 1)

	res := v3.Tick(100, false, false, 0, 1024, 1400, 100, 5000, 0, sfs)
	if len(res.WorkingSet) != 2 {
		t.Fatalf("expected 2 policy-compliant paths, got %d", len(res.WorkingSet))
	}
	for _, d := range res.WorkingSet {
		if d.ID == "ban" || d.ID == "mtu" {
			t.Fatalf("policy-excluded path %s admitted", d.ID)
		}
	}
	if v3.OnScmpInterfaceDown("1-ff00:0:111", 1, 120) {
		t.Fatalf("expected Zero-Trust SCMP-off default to reject unauthenticated SCMP")
	}
	cw, rate, _ := v3.OnAck("p1", 150, 40, 20, false, 1400, -1, 110, false, false, false, 1024, 110, 4900, sf, sfs, 1)
	if cw <= 0 || rate <= 0 {
		t.Fatalf("expected positive P1+ cwnd and pacing rate, got cw=%.2f rate=%.2f", cw, rate)
	}
}
