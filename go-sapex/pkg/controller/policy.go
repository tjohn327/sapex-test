// Package controller implements the SAPEX-NG adaptive multipath path selection,
// traffic splitting, congestion control, causal SBD, and zero-trust failover engine.
package controller

import (
	"time"

	"github.com/tjohn327/go-sapex/pkg/graph"
)

// Intent specifies the application's performance objective.
// Default is IntentAuto (zero-config), which infers the best operating regime
// from transport mode and transfer size.
type Intent int

const (
	IntentAuto Intent = iota
	IntentInteractive
	IntentBulk
	IntentRealTime
)

func (i Intent) String() string {
	switch i {
	case IntentInteractive:
		return "interactive"
	case IntentBulk:
		return "bulk"
	case IntentRealTime:
		return "datagram"
	default:
		return "auto"
	}
}

// ParseIntent converts a CLI/config string into an Intent enum.
func ParseIntent(s string) Intent {
	switch s {
	case "interactive", "rpc":
		return IntentInteractive
	case "bulk":
		return IntentBulk
	case "realtime", "datagram", "cbr":
		return IntentRealTime
	default:
		return IntentAuto
	}
}

// Policy defines hard SCION path pre-filters applied before optimization.
type Policy struct {
	MinMTU        int
	ExpiryDrain   time.Duration       // Preemptive drain window before SCION path expiry (default 1.5s)
	ExcludedASes  map[string]struct{} // Hard-excluded AS IDs (e.g. "1-ff00:0:666")
	AllowedISDs   map[string]struct{} // Optional geofence allowlist of ISD prefixes (e.g. "1")
}

// FilterPaths applies hard SCION policy rules and host-graph quarantine state.
// Returns (healthy, drainingMap).
func (p Policy) FilterPaths(
	cands []*graph.PathDescriptor,
	g *graph.HostInterfaceGraph,
	now time.Time,
	nowMs float64,
) ([]*graph.PathDescriptor, map[string]bool) {
	drainDur := p.ExpiryDrain
	if drainDur <= 0 {
		drainDur = 1500 * time.Millisecond
	}
	drainCutoff := now.Add(drainDur)
	hasMTU := p.MinMTU > 0
	hasExcl := len(p.ExcludedASes) > 0
	hasISDs := len(p.AllowedISDs) > 0
	hasQuar := len(g.PathHealth) > 0 || len(g.EdgeHealth) > 0

	// Zero-allocation fast path when no filters are tripped!
	if !hasMTU && !hasExcl && !hasISDs && !hasQuar {
		allOK := true
		var draining map[string]bool
		for _, desc := range cands {
			if desc == nil {
				allOK = false
				break
			}
			if !desc.Expiry.IsZero() {
				if !desc.Expiry.After(now) {
					allOK = false
					break
				}
				if !desc.Expiry.After(drainCutoff) {
					if draining == nil {
						draining = make(map[string]bool, 8)
					}
					draining[desc.ID] = true
				}
			}
		}
		if allOK {
			return cands, draining
		}
	}

	healthy := make([]*graph.PathDescriptor, 0, len(cands))
	var draining map[string]bool

	for _, desc := range cands {
		if desc == nil {
			continue
		}
		if hasMTU && desc.MTU > 0 && desc.MTU < p.MinMTU {
			continue
		}
		if !desc.Expiry.IsZero() {
			if !desc.Expiry.After(now) {
				continue // Already expired
			}
			if !desc.Expiry.After(drainCutoff) {
				if draining == nil {
					draining = make(map[string]bool, 8)
				}
				draining[desc.ID] = true
			}
		}
		if hasExcl {
			excluded := false
			for _, asID := range desc.TransitASes {
				if _, bad := p.ExcludedASes[asID]; bad {
					excluded = true
					break
				}
			}
			if excluded {
				continue
			}
		}
		if hasISDs {
			okISD := true
			for _, asID := range desc.TransitASes {
				isd := extractISDPrefix(asID)
				if _, ok := p.AllowedISDs[isd]; !ok {
					okISD = false
					break
				}
			}
			if !okISD {
				continue
			}
		}
		if hasQuar && g.IsPathQuarantinedLocked(desc, nowMs) {
			continue
		}
		healthy = append(healthy, desc)
	}
	return healthy, draining
}

func extractISDPrefix(ia string) string {
	for i := 0; i < len(ia); i++ {
		if ia[i] == '-' {
			return ia[:i]
		}
	}
	return ia
}
