// Package graph implements the host-wide shared SCION interface belief graph
// (HostInterfaceGraph) for SAPEX-NG.
//
// All flows originating from the same host share directional Kaczmarz edge
// beliefs, Dovrolis-filtered packet-pair capacity lower bounds, cached SBD
// verdicts, and 0%-SCMP graph-bisection quarantine state in O(|E|) memory.
package graph

import (
	"fmt"
	"math"
	"math/rand"
	"strings"
	"sync"
	"time"
)

// DirEdge identifies a directed inter-AS border hop in SCION.
type DirEdge struct {
	From string
	To   string
}

// UndirEdge identifies an unordered inter-AS link (canonical A <= B).
type UndirEdge struct {
	A string
	B string
}

// MakeUndirEdge returns the canonical unordered edge key.
func MakeUndirEdge(e DirEdge) UndirEdge {
	if e.From <= e.To {
		return UndirEdge{A: e.From, B: e.To}
	}
	return UndirEdge{A: e.To, B: e.From}
}

// PairKey identifies an unordered pair of paths (canonical P1 <= P2).
type PairKey struct {
	P1 string
	P2 string
}

// MakePairKey returns a canonical PairKey for two path IDs.
func MakePairKey(a, b string) PairKey {
	if a <= b {
		return PairKey{P1: a, P2: b}
	}
	return PairKey{P1: b, P2: a}
}

// DirPairKey identifies an ordered pair of paths (obs, mod) for directional Stouffer scores.
type DirPairKey struct {
	Obs string
	Mod string
}

// IOKey identifies an (ingress, egress) corridor for strict water-level shadow probing.
type IOKey struct {
	In  DirEdge
	Out DirEdge
}

// PathDescriptor holds pre-extracted SCION path topology & metadata for O(1) hot-path lookups.
type PathDescriptor struct {
	ID                  string
	LocalIfaceID        uint32 // v4.1: local OS physical NIC index (0 = unknown/single -> fail-closed v4.0)
	DirEdges            []DirEdge
	UndirEdges          []UndirEdge
	UndirEdgeSet        map[UndirEdge]struct{}
	TransitASes         []string
	MTU                 int
	Expiry              time.Time // Zero value means no expiry
	StaticLatencyMs     float64   // <= 0 means absent; soft cold-start prior only
	StaticBandwidthMbps float64   // <= 0 means absent; soft cold-start prior only
	UserData            any       // Opaque attachment (e.g., snet.Path)
}

// NewPathDescriptor constructs a PathDescriptor with precomputed edge sets.
func NewPathDescriptor(
	id string,
	dirEdges []DirEdge,
	transitASes []string,
	mtu int,
	expiry time.Time,
	staticLatMs float64,
	staticBWMbps float64,
	userData any,
) *PathDescriptor {
	undir := make([]UndirEdge, 0, len(dirEdges))
	uset := make(map[UndirEdge]struct{}, len(dirEdges))
	for _, e := range dirEdges {
		ue := MakeUndirEdge(e)
		if _, ok := uset[ue]; !ok {
			uset[ue] = struct{}{}
			undir = append(undir, ue)
		}
	}
	return &PathDescriptor{
		ID:                  id,
		DirEdges:            dirEdges,
		UndirEdges:          undir,
		UndirEdgeSet:        uset,
		TransitASes:         transitASes,
		MTU:                 mtu,
		Expiry:              expiry,
		StaticLatencyMs:     staticLatMs,
		StaticBandwidthMbps: staticBWMbps,
		UserData:            userData,
	}
}

// EdgeBelief holds directional Diagonal-Kalman delay, queue, loss, and capacity beliefs for one border edge.
type EdgeBelief struct {
	D0Ms        float64
	QMs         float64
	ZMs         float64
	LossEWMA    float64
	ECNEWMA     float64
	BWMbps      float64
	BWLowerMbps float64
	UpperBWMbps float64 // Unit-propagated narrow-bottleneck upper bound (0 = none)
	UpperBWTsMs float64
	NarrowProb  float64 // Noisy-OR / unit-propagated narrow-edge probability in [0, 1]
	NarrowHits  float64
	ProbeCnt    int
	LastProbeMs float64
	Obs         float64
	LastTsMs    float64
	LastAckedMs float64
}

// BWObsEntry records one clean uncompressed packet-pair bandwidth observation for unit-propagation elimination.
type BWObsEntry struct {
	TsMs     float64
	DirEdges []DirEdge
	PBW      float64
}

// EdgeUpperBound tracks a TTL-bounded narrow-bottleneck upper bound for a directed edge.
type EdgeUpperBound struct {
	UBMbps float64
	TsMs   float64
}

// AckWindowSample is one data ACK timestamp and byte count for delivery-rate estimation.
type AckWindowSample struct {
	TsMs  float64
	Bytes int
}

// LockInSample is one transmit-time binned forward queue sample for causal SBD.
type LockInSample struct {
	TxMs float64
	QMs  float64
}

// PathStats holds per-path verified telemetry on the host.
type PathStats struct {
	D0Ms           float64
	MinRTTMs       float64
	SRTTMs         float64
	RTTVarMs       float64
	HasMinRelOWD   bool
	MinRelOWDMs    float64
	QMs             float64
	RecentMaxQMs    float64
	RevQMs          float64
	LossEWMA        float64
	ECNEWMA         float64
	LastAckECN      bool
	BWMbps          float64
	PeakBWMbps      float64
	CollapseSinceMs float64
	BWMeasured      bool
	Obs            float64
	LastTsMs       float64
	LastAckMs      float64
	LastLossMs     float64
	LastProbeMs    float64
	Verified       bool
	FailedProbes   int
	AckWin         []AckWindowSample
	AckWinBytes    int
	LockInSamples  []LockInSample
	LockInHead     int
}

// LinkHealth tracks exponential flap hold-down for a quarantined edge or path.
type LinkHealth struct {
	Flaps       int
	HoldUntilMs float64
	LastFailMs  float64
}

// SBDEntry caches a host-wide shared-bottleneck detection verdict.
type SBDEntry struct {
	Status   string // "shared", "disjoint", "ambiguous"
	ExpiryMs float64
	ZScore   float64
}

// LatentEntry tracks a confirmed shared opaque/bridge bottleneck between two paths.
type LatentEntry struct {
	ExpiryMs float64
	Weight   float64
}

// StoufferSample stores one directional Z-score observation.
type StoufferSample struct {
	TsMs float64
	Z    float64
}

// ShadowNonceMeta describes an outstanding shadow or bisection probe.
type ShadowNonceMeta struct {
	PathID   string
	Kind     string // "explore" or "bisect"
	DeadPath string
}

// BisectionState tracks an active 1-RTT 0%-SCMP graph-bisection localization.
type BisectionState struct {
	TsMs     float64
	DeadDesc *PathDescriptor
	Probes   map[uint32]*PathDescriptor
	Acked    map[string]*PathDescriptor
	TimedOut map[string]*PathDescriptor
}

// LockInEpoch holds an active host-wide two-stage Walsh-Hadamard tomography epoch.
type LockInEpoch struct {
	Stage   int
	L       int
	StartMs float64
	EndMs   float64
	ChipMs  float64
	Eps     float64
	Paths   []string
	Descs   map[string]*PathDescriptor
	Codes   map[string][]float64
	Nulls   [][]float64
}

// InternedPath caches dense integer edge/IO indices and direct PathStats pointer
// for O(1) zero-allocation 500-path graph scoring inside a HostInterfaceGraph.
type InternedPath struct {
	DirEdgeIDs []int
	IOID       int
	PE         *PathStats
}

// EdgeTickCache holds pre-decayed per-edge values computed ONCE per tick in O(|E|),
// eliminating redundant math.Exp() and map lookups across 500+ paths sharing ~70 border edges!
type EdgeTickCache struct {
	HasObs         bool
	EffD0          float64
	EffQ           float64
	EffZ           float64
	InvObs         float64
	EdgeNov        float64
	HiBWBonus      float64
	CongPen        float64
	IsProvenHi     bool
	IsProvenNarrow bool
	RecentlyProbed bool
	NarrowProb     float64
	ProbeCnt       int
}

// HostInterfaceGraph is the shared per-host SCION interface belief graph.
// Safe for concurrent use by multiple flows and goroutines.
type HostInterfaceGraph struct {
	mu     sync.RWMutex
	HostID string
	RNG    *rand.Rand

	EdgeBeliefs     map[DirEdge]*EdgeBelief
	EdgeToID        map[DirEdge]int
	EdgeDirArr      []DirEdge
	EdgeArr         []*EdgeBelief
	EdgeTick        []EdgeTickCache
	PathStats       map[string]*PathStats
	PathIntern      map[*PathDescriptor]*InternedPath
	IOToID          map[IOKey]int
	IOArr           []int
	EdgeHealth      map[UndirEdge]*LinkHealth
	PathHealth      map[string]*LinkHealth
	BWObsLog        []BWObsEntry
	EdgeUpperBW     map[DirEdge]EdgeUpperBound
	EdgeNarrowProb  map[DirEdge]float64
	HostBestBWMbps     float64
	HasProvenHiEdge    bool
	HasUniversalBridge bool
	RegimeShiftUntilMs float64

	SBLEdges      map[UndirEdge]float64
	LatentPairs   map[PairKey]*LatentEntry
	SBDCache      map[PairKey]*SBDEntry
	StoufferBuf   map[DirPairKey][]StoufferSample
	ActiveLockIn  *LockInEpoch
	NextLockInMs  float64
	LockInRuns    int
	LockInConfirm int

	// Shadow prober & bisection coordination
	LastShadowProbeMs float64
	ShadowProbesSent  int
	ShadowProbesAcked int
	ShadowProbesTO    int
	IOProbeCnt        map[IOKey]int
	ActiveNonces      map[uint32]ShadowNonceMeta
	PendingBisections map[string]*BisectionState

	// Fault-isolated multipath clean-path ACK offload state
	RevBadUntil  map[string]float64
	RevOffloadTo map[string]string
}

// NewHostInterfaceGraph creates a new host-wide shared interface belief graph.
func NewHostInterfaceGraph(hostID string, seed int64) *HostInterfaceGraph {
	return &HostInterfaceGraph{
		HostID:             hostID,
		RNG:                rand.New(rand.NewSource(seed)),
		RegimeShiftUntilMs: -1e9,
		EdgeBeliefs:       make(map[DirEdge]*EdgeBelief, 128),
		EdgeToID:          make(map[DirEdge]int, 128),
		EdgeDirArr:        make([]DirEdge, 0, 128),
		EdgeArr:           make([]*EdgeBelief, 0, 128),
		EdgeTick:          make([]EdgeTickCache, 0, 128),
		PathStats:         make(map[string]*PathStats, 128),
		PathIntern:        make(map[*PathDescriptor]*InternedPath, 512),
		IOToID:            make(map[IOKey]int, 64),
		IOArr:             make([]int, 0, 64),
		EdgeHealth:        make(map[UndirEdge]*LinkHealth, 16),
		PathHealth:        make(map[string]*LinkHealth, 16),
		BWObsLog:          make([]BWObsEntry, 0, 96),
		EdgeUpperBW:       make(map[DirEdge]EdgeUpperBound, 64),
		EdgeNarrowProb:    make(map[DirEdge]float64, 64),
		SBLEdges:          make(map[UndirEdge]float64, 32),
		LatentPairs:       make(map[PairKey]*LatentEntry, 32),
		SBDCache:          make(map[PairKey]*SBDEntry, 64),
		StoufferBuf:       make(map[DirPairKey][]StoufferSample, 64),
		IOProbeCnt:        make(map[IOKey]int, 64),
		ActiveNonces:      make(map[uint32]ShadowNonceMeta, 64),
		PendingBisections: make(map[string]*BisectionState, 8),
		RevBadUntil:       make(map[string]float64, 32),
		RevOffloadTo:      make(map[string]string, 32),
	}
}

// Lock acquires write access for coordinated multi-step controller operations.
func (g *HostInterfaceGraph) Lock()    { g.mu.Lock() }
func (g *HostInterfaceGraph) Unlock()  { g.mu.Unlock() }
func (g *HostInterfaceGraph) RLock()   { g.mu.RLock() }
func (g *HostInterfaceGraph) RUnlock() { g.mu.RUnlock() }

// EnsureEdgeLocked returns or initializes the directional EdgeBelief entry (caller holds Lock).
func (g *HostInterfaceGraph) EnsureEdgeLocked(e DirEdge, priorD0 float64) *EdgeBelief {
	if id, ok := g.EdgeToID[e]; ok {
		return g.EdgeArr[id]
	}
	ee := &EdgeBelief{
		D0Ms:        math.Max(0.5, priorD0),
		BWMbps:      40.0,
		LastProbeMs: -1e9,
		LastTsMs:    -1e9,
		LastAckedMs: -1e9,
	}
	id := len(g.EdgeArr)
	g.EdgeToID[e] = id
	g.EdgeDirArr = append(g.EdgeDirArr, e)
	g.EdgeArr = append(g.EdgeArr, ee)
	g.EdgeTick = append(g.EdgeTick, EdgeTickCache{})
	g.EdgeBeliefs[e] = ee
	return ee
}

// InternPathLocked binds a PathDescriptor to dense integer edge/IO IDs in O(1) amortized time.
func (g *HostInterfaceGraph) InternPathLocked(desc *PathDescriptor) *InternedPath {
	if ip, ok := g.PathIntern[desc]; ok {
		if ip.PE == nil {
			ip.PE = g.PathStats[desc.ID]
		}
		return ip
	}
	ids := make([]int, len(desc.DirEdges))
	for i, de := range desc.DirEdges {
		if id, ok := g.EdgeToID[de]; ok {
			ids[i] = id
		} else {
			ids[i] = -1
		}
	}
	ioID := -1
	if len(desc.DirEdges) > 0 {
		ik := IOKey{In: desc.DirEdges[0], Out: desc.DirEdges[len(desc.DirEdges)-1]}
		if id, ok := g.IOToID[ik]; ok {
			ioID = id
		} else {
			ioID = len(g.IOArr)
			g.IOToID[ik] = ioID
			g.IOArr = append(g.IOArr, g.IOProbeCnt[ik])
		}
	}
	ip := &InternedPath{
		DirEdgeIDs: ids,
		IOID:       ioID,
		PE:         g.PathStats[desc.ID],
	}
	g.PathIntern[desc] = ip
	return ip
}

// PrepareEdgeTickCacheLocked computes decayed beliefs ONCE per unique edge in O(|E|).
func (g *HostInterfaceGraph) PrepareEdgeTickCacheLocked(nowMs float64) {
	if len(g.EdgeTick) < len(g.EdgeArr) {
		g.EdgeTick = make([]EdgeTickCache, len(g.EdgeArr))
	}
	// Robust host capacity reference: use capped 2nd-highest verified BW (or max if <=1 path)
	// so a single compressed dispersion outlier (e.g. 110 Mbps kernel softirq coalescing)
	// NEVER pushes hiThresh above real 55 Mbps fiber corridors or falsely bans valid edges!
	best1, best2 := 0.0, 0.0
	for _, ps := range g.PathStats {
		if ps.BWMeasured {
			if ps.BWMbps > best1 {
				best2 = best1
				best1 = ps.BWMbps
			} else if ps.BWMbps > best2 {
				best2 = ps.BWMbps
			}
		}
	}
	robustBest := math.Min(best1, 70.0)
	if best2 >= 25.0 {
		robustBest = math.Min(best2, 100.0)
	}
	g.HostBestBWMbps = robustBest
	hiThresh := math.Max(24.0, math.Min(35.0, 0.50*robustBest))
	elimThresh := math.Min(20.0, 0.40*math.Max(25.0, robustBest))
	hasHi := false

	for i, ee := range g.EdgeArr {
		var tc EdgeTickCache
		if ee.Obs >= 0.25 {
			tc.HasObs = true
			edt := math.Max(0.0, nowMs-ee.LastTsMs)
			edec := 1.0
			obsDec := 1.0
			if edt > 1.0 {
				edec = math.Exp(-edt / 6000.0)
				obsDec = math.Exp(-edt / 30000.0)
			}
			obsEff := ee.Obs * obsDec
			tc.EffD0 = ee.D0Ms
			tc.EffQ = ee.QMs * edec
			tc.EffZ = ee.ZMs * edec
			tc.InvObs = 1.0 / (obsEff + 1.0)
		}
		tc.ProbeCnt = ee.ProbeCnt
		tc.NarrowProb = ee.NarrowProb
		tc.RecentlyProbed = ee.LastProbeMs > -1e8 && (nowMs-ee.LastProbeMs) < 350.0
		tc.EdgeNov = 30.0 / (float64(ee.ProbeCnt) + 1.0)
		if robustBest >= 24.0 {
			if ee.BWLowerMbps >= hiThresh {
				tc.IsProvenHi = true
				hasHi = true
			}
			if ee.UpperBWMbps > 0 && (nowMs-ee.UpperBWTsMs) <= 12000.0 && ee.UpperBWMbps < elimThresh {
				tc.IsProvenNarrow = true
			}
		}
		if ee.BWLowerMbps >= 25.0 {
			tc.HiBWBonus = 25.0
		} else if ee.NarrowHits >= 0.85 && ee.BWLowerMbps < 22.0 {
			tc.CongPen += 45.0 * math.Min(2.0, ee.NarrowHits)
		}
		if ee.QMs > 10.0 || ee.LossEWMA > 0.01 {
			tc.CongPen += 80.0
		}
		g.EdgeTick[i] = tc
	}
	g.HasProvenHiEdge = hasHi
}

// PredictFastLocked performs O(|E(p)|) zero-allocation graph inference using PrepareEdgeTickCacheLocked!
func (g *HostInterfaceGraph) PredictFastLocked(
	desc *PathDescriptor,
	ip *InternedPath,
	nowMs float64,
	wQ float64,
	betaLCB float64,
	bulkBWRefMbps float64,
) (pot float64, lcb float64, uncert float64) {
	nEdges := len(desc.DirEdges)
	prior := 20.0
	if desc.StaticLatencyMs > 0 {
		prior = desc.StaticLatencyMs
	} else if nEdges > 0 {
		prior = math.Max(5.0, 10.0*float64(nEdges))
	}
	if nEdges == 0 {
		return prior, prior, 0.0
	}

	nf := float64(nEdges)
	priorHop := prior / nf
	sumD0, sumQ, sumZ, varSum := 0.0, 0.0, 0.0, 0.0
	for i, eid := range ip.DirEdgeIDs {
		if eid < 0 {
			if newID, ok := g.EdgeToID[desc.DirEdges[i]]; ok {
				eid = newID
				ip.DirEdgeIDs[i] = newID
			}
		}
		if eid < 0 || !g.EdgeTick[eid].HasObs {
			varSum += 1.0
			sumD0 += priorHop
		} else {
			tc := &g.EdgeTick[eid]
			sumD0 += tc.EffD0
			sumQ += tc.EffQ
			sumZ += tc.EffZ
			varSum += tc.InvObs
		}
	}

	sblF := 0.0
	if len(g.SBLEdges) > 0 {
		sblF = g.SBLFractionLocked(desc, nowMs)
	}
	graphPot := sumD0 + wQ*sumQ + sumZ + 40.0*sblF
	uncert = math.Sqrt(varSum)

	pe := ip.PE
	if pe != nil && pe.Verified && (nowMs-pe.LastTsMs) < 15000.0 {
		dt := math.Max(0.0, nowMs-pe.LastTsMs)
		dec := 1.0
		if dt > 1.0 {
			dec = math.Exp(-dt / 6000.0)
		}
		dScale := math.Max(pe.D0Ms, 20.0)
		zDirect := dScale * (math.Min(math.Max(0.0, pe.LossEWMA*dec-0.001)/0.02, 6.0) +
			0.6*math.Min((pe.ECNEWMA*dec)/0.05, 4.0) +
			2.0*sblF)
		directPot := pe.D0Ms + wQ*(pe.QMs*dec) + zDirect
		alphaDir := math.Min(1.0, pe.Obs/(pe.Obs+2.0))
		pot = alphaDir*directPot + (1.0-alphaDir)*graphPot
		if bulkBWRefMbps > 1.0 {
			if pe.BWMeasured {
				if pe.BWMbps < bulkBWRefMbps*0.90 {
					ratio := math.Min(8.0, bulkBWRefMbps/math.Max(1.0, pe.BWMbps))
					pot += 2.0 * dScale * math.Max(0.0, ratio-1.0)
				}
			} else if bulkBWRefMbps >= 25.0 && (pe.Obs <= 15.0 || (nowMs-pe.LastAckMs) > 1000.0) {
				bwEst := math.Min(15.0, bulkBWRefMbps*0.35)
				ratio := math.Min(8.0, bulkBWRefMbps/math.Max(1.0, bwEst))
				pot += 2.0 * dScale * math.Max(0.0, ratio-1.0)
			}
		}
		ageS := math.Max(0.0, (nowMs-math.Max(pe.LastAckMs, pe.LastProbeMs))/1000.0)
		recency := math.Min(1.0, ageS/4.0)
		lcb = pot - betaLCB*uncert*(0.25+0.75*recency)
		return pot, lcb, uncert
	}

	failPen := 0.0
	if pe != nil && pe.FailedProbes > 0 {
		failPen = 500.0 * float64(pe.FailedProbes)
	}
	lcb = graphPot + failPen - betaLCB*uncert
	return graphPot + failPen, lcb, uncert
}

// EnsurePathLocked returns or initializes PathStats for pid (caller holds Lock).
func (g *HostInterfaceGraph) EnsurePathLocked(pid string, priorD0 float64) *PathStats {
	pe, ok := g.PathStats[pid]
	if !ok {
		d0 := math.Max(1.0, priorD0)
		pe = &PathStats{
			D0Ms:        d0,
			MinRTTMs:    2.0 * d0,
			SRTTMs:      2.0 * d0,
			RTTVarMs:    0.25 * d0,
			BWMbps:          40.0,
			CollapseSinceMs: -1e9,
			LastTsMs:        -1e9,
			LastAckMs:   -1e9,
			LastLossMs:  -1e9,
			LastProbeMs: -1e9,
		}
		g.PathStats[pid] = pe
	}
	return pe
}

// RecordEdgeAckLocked marks all directed edges of desc alive at nowMs.
func (g *HostInterfaceGraph) RecordEdgeAckLocked(desc *PathDescriptor, nowMs float64) {
	n := math.Max(1.0, float64(len(desc.DirEdges)))
	prior := 10.0
	if desc.StaticLatencyMs > 0 {
		prior = desc.StaticLatencyMs / n
	}
	for _, e := range desc.DirEdges {
		ee := g.EnsureEdgeLocked(e, prior)
		ee.LastAckedMs = nowMs
	}
}

// IsPathQuarantinedLocked returns true if the path or any of its undirected edges is quarantined.
func (g *HostInterfaceGraph) IsPathQuarantinedLocked(desc *PathDescriptor, nowMs float64) bool {
	if len(g.PathHealth) == 0 && len(g.EdgeHealth) == 0 {
		return false
	}
	if len(g.PathHealth) > 0 {
		if lh, ok := g.PathHealth[desc.ID]; ok && nowMs < lh.HoldUntilMs {
			return true
		}
	}
	if len(g.EdgeHealth) > 0 {
		for _, ue := range desc.UndirEdges {
			if lh, ok := g.EdgeHealth[ue]; ok && nowMs < lh.HoldUntilMs {
				return true
			}
		}
	}
	return false
}

// HoldExpiryLocked returns the maximum quarantine expiry timestamp affecting desc.
func (g *HostInterfaceGraph) HoldExpiryLocked(desc *PathDescriptor) float64 {
	tMax := 0.0
	if lh, ok := g.PathHealth[desc.ID]; ok && lh.HoldUntilMs > tMax {
		tMax = lh.HoldUntilMs
	}
	for _, ue := range desc.UndirEdges {
		if lh, ok := g.EdgeHealth[ue]; ok && lh.HoldUntilMs > tMax {
			tMax = lh.HoldUntilMs
		}
	}
	return tMax
}

// QuarantineEdgeLocked puts an undirected edge into exponential flap hold-down (10s..60s).
func (g *HostInterfaceGraph) QuarantineEdgeLocked(ue UndirEdge, nowMs float64) {
	lh, ok := g.EdgeHealth[ue]
	if !ok {
		lh = &LinkHealth{LastFailMs: -1e9}
		g.EdgeHealth[ue] = lh
	}
	applyFlapHold(lh, nowMs)
}

// QuarantinePathLocked puts a specific path into exponential flap hold-down (zero collateral quarantine).
func (g *HostInterfaceGraph) QuarantinePathLocked(pid string, nowMs float64) {
	lh, ok := g.PathHealth[pid]
	if !ok {
		lh = &LinkHealth{LastFailMs: -1e9}
		g.PathHealth[pid] = lh
	}
	applyFlapHold(lh, nowMs)
}

func applyFlapHold(lh *LinkHealth, nowMs float64) {
	if (nowMs - lh.LastFailMs) > 90000.0 {
		lh.Flaps = 0
	}
	hold := 10000.0 * math.Pow(2.0, float64(minInt(lh.Flaps, 3)))
	if hold > 60000.0 {
		hold = 60000.0
	}
	lh.Flaps++
	lh.LastFailMs = nowMs
	lh.HoldUntilMs = math.Max(lh.HoldUntilMs, nowMs+hold)
}

// ReleaseEdgeIfHealthyLocked immediately clears quarantine on a verified-healthy edge.
func (g *HostInterfaceGraph) ReleaseEdgeIfHealthyLocked(ue UndirEdge) {
	if lh, ok := g.EdgeHealth[ue]; ok {
		lh.HoldUntilMs = 0.0
	}
}

// ReleasePathIfHealthyLocked immediately clears path-level fallback quarantine.
func (g *HostInterfaceGraph) ReleasePathIfHealthyLocked(pid string) {
	if lh, ok := g.PathHealth[pid]; ok {
		lh.HoldUntilMs = 0.0
	}
}

// Feedback carries one causal ACK, loss, or shadow-probe observation for a path.
type Feedback struct {
	Desc        *PathDescriptor
	NowMs       float64
	IsLoss      bool
	HasRTT      bool
	RTTMs       float64
	HasRelOWD   bool
	RelOWDMs    float64
	ECNMarked   bool
	PacketSize  int
	HasTxTime   bool
	TxTimeMs    float64
	IsShadow    bool
	PairBWMbps  float64 // > 0 when derived from causal packet-pair dispersion
	WQ          float64 // default 3.5 if <= 0
}

// ObservePathFeedback updates path telemetry and projects innovations onto directed edges via Kaczmarz.
func (g *HostInterfaceGraph) ObservePathFeedback(fb Feedback) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.ObservePathFeedbackLocked(fb)
}

func appendLockInSample(ent *PathStats, txMs, val float64) {
	if len(ent.LockInSamples) < 4000 {
		ent.LockInSamples = append(ent.LockInSamples, LockInSample{TxMs: txMs, QMs: val})
	} else {
		ent.LockInSamples[ent.LockInHead] = LockInSample{TxMs: txMs, QMs: val}
		ent.LockInHead = (ent.LockInHead + 1) % 4000
	}
}

// RunBottleneckEliminationLocked runs 2-pass exact Unit-Propagation Bottleneck Elimination
// plus a Noisy-OR narrow-edge posterior over recent uncompressed packet-pair observations.
func (g *HostInterfaceGraph) RunBottleneckEliminationLocked(nowMs float64) {
	drop := 0
	for drop < len(g.BWObsLog) && (nowMs-g.BWObsLog[drop].TsMs) > 15000.0 {
		drop++
	}
	if drop > 0 {
		g.BWObsLog = append(g.BWObsLog[:0], g.BWObsLog[drop:]...)
	}

	best1, best2 := 25.0, 0.0
	for _, ps := range g.PathStats {
		if ps.BWMeasured {
			if ps.BWMbps > best1 {
				best2 = best1
				best1 = ps.BWMbps
			} else if ps.BWMbps > best2 {
				best2 = ps.BWMbps
			}
		}
	}
	hostBest := best1
	if best2 > 25.0 {
		hostBest = best2
	}
	if hostBest > 100.0 {
		hostBest = 100.0
	}
	hiThresh := math.Max(22.0, math.Min(35.0, 0.50*hostBest))
	elimThresh := math.Min(20.0, 0.40*hostBest)

	for e, ub := range g.EdgeUpperBW {
		if (nowMs - ub.TsMs) > 12000.0 {
			delete(g.EdgeUpperBW, e)
		} else if ee, ok := g.EdgeBeliefs[e]; ok && ee.BWLowerMbps >= 1.35*ub.UBMbps {
			delete(g.EdgeUpperBW, e)
		}
	}

	newNarrow := make(map[DirEdge]float64, len(g.EdgeBeliefs))
	suspects := make([]DirEdge, 0, 16)
	for pass := 0; pass < 2; pass++ {
		for _, obs := range g.BWObsLog {
			if obs.PBW >= elimThresh {
				continue
			}
			suspects = suspects[:0]
			explained := false
			clearThresh := math.Max(22.0, 1.35*obs.PBW)
			for _, e := range obs.DirEdges {
				lb := 0.0
				if ee, ok := g.EdgeBeliefs[e]; ok {
					lb = ee.BWLowerMbps
				}
				if lb >= clearThresh {
					continue
				}
				if ub, ok := g.EdgeUpperBW[e]; ok && ub.UBMbps <= 1.25*obs.PBW {
					explained = true
				}
				suspects = append(suspects, e)
			}
			if len(suspects) == 1 {
				eStar := suspects[0]
				ubVal := obs.PBW
				if prev, ok := g.EdgeUpperBW[eStar]; ok && prev.UBMbps < ubVal {
					ubVal = prev.UBMbps
				}
				g.EdgeUpperBW[eStar] = EdgeUpperBound{UBMbps: ubVal, TsMs: nowMs}
				newNarrow[eStar] = 0.96
			} else if len(suspects) > 0 && !explained {
				inc := 1.0 / float64(len(suspects))
				for _, e := range suspects {
					pOld, ok := newNarrow[e]
					if !ok {
						pOld = 0.08
					}
					newNarrow[e] = 1.0 - (1.0-pOld)*(1.0-0.50*inc)
				}
			}
		}
	}

	for e, ee := range g.EdgeBeliefs {
		if ee.BWLowerMbps >= hiThresh {
			newNarrow[e] = 0.0
			delete(g.EdgeUpperBW, e)
		}
		if ub, ok := g.EdgeUpperBW[e]; ok {
			ee.UpperBWMbps = ub.UBMbps
			ee.UpperBWTsMs = ub.TsMs
		} else {
			ee.UpperBWMbps = 0.0
			ee.UpperBWTsMs = 0.0
		}
		ee.NarrowProb = newNarrow[e]
	}
	g.EdgeNarrowProb = newNarrow
}

// ObservePathFeedbackLocked updates path and edge beliefs (caller holds Lock).
func (g *HostInterfaceGraph) ObservePathFeedbackLocked(fb Feedback) {
	desc := fb.Desc
	if desc == nil {
		return
	}
	nEdges := len(desc.DirEdges)
	priorD0 := 15.0
	if desc.StaticLatencyMs > 0 {
		priorD0 = desc.StaticLatencyMs
	} else if nEdges > 0 {
		priorD0 = 10.0 * float64(nEdges)
	}
	ent := g.EnsurePathLocked(desc.ID, priorD0)
	dt := 0.0
	if ent.LastTsMs > -1e8 && fb.NowMs > ent.LastTsMs {
		dt = fb.NowMs - ent.LastTsMs
	}
	decay := 1.0
	if dt > 0 {
		decay = math.Exp(-dt / 6000.0)
	}

	if fb.IsLoss {
		ent.LossEWMA = 0.98*(ent.LossEWMA*decay) + 0.02
		ent.LastLossMs = fb.NowMs
		ent.LastTsMs = fb.NowMs
		// Composite Delay+ECN+Loss Lock-In SBD: inject causal loss impulse for CoDel/AQM SNR
		if !fb.IsShadow {
			estTx := fb.TxTimeMs
			if !fb.HasTxTime {
				estTx = fb.NowMs - math.Max(5.0, ent.SRTTMs)
			}
			appendLockInSample(ent, estTx, 35.0)
		}
		if nEdges > 0 {
			nf := float64(nEdges)
			dScale := math.Max(ent.D0Ms, 20.0)
			for _, e := range desc.DirEdges {
				ee := g.EnsureEdgeLocked(e, priorD0/nf)
				edt := 0.0
				if ee.LastTsMs > -1e8 && fb.NowMs > ee.LastTsMs {
					edt = fb.NowMs - ee.LastTsMs
				}
				edec := math.Exp(-edt / 6000.0)
				ee.LossEWMA = 0.98*(ee.LossEWMA*edec) + 0.02/nf
				ee.ZMs = math.Min(6.0*dScale, ee.ZMs*edec+0.08*dScale/nf)
				ee.LastTsMs = fb.NowMs
			}
		}
		return
	}

	// Positive causal ACK or shadow probe reply!
	ent.Verified = true
	ent.FailedProbes = 0
	ent.LastAckMs = fb.NowMs
	ent.LastTsMs = fb.NowMs
	ent.LossEWMA = (ent.LossEWMA * decay) * 0.98
	ecnVal := 0.0
	if fb.ECNMarked {
		ecnVal = 1.0
	}
	ent.ECNEWMA = 0.90*(ent.ECNEWMA*decay) + 0.10*ecnVal
	ent.LastAckECN = fb.ECNMarked

	if fb.HasRTT && fb.RTTMs > 0 {
		rtt := math.Max(0.5, fb.RTTMs)
		if ent.Obs < 1.0 {
			ent.MinRTTMs = rtt
			ent.SRTTMs = rtt
			ent.RTTVarMs = 0.25 * rtt
			ent.D0Ms = math.Max(0.5, 0.5*rtt)
		} else {
			if rtt < ent.MinRTTMs {
				ent.MinRTTMs = rtt
			}
			errR := math.Abs(rtt - ent.SRTTMs)
			ent.RTTVarMs = 0.75*ent.RTTVarMs + 0.25*errR
			ent.SRTTMs = 0.875*ent.SRTTMs + 0.125*rtt
			ent.D0Ms = math.Max(0.5, 0.5*ent.MinRTTMs)
		}
	}

	qSample := 0.0
	if fb.HasRelOWD {
		if !ent.HasMinRelOWD || fb.RelOWDMs < ent.MinRelOWDMs {
			ent.MinRelOWDMs = fb.RelOWDMs
			ent.HasMinRelOWD = true
		}
		qSample = math.Max(0.0, fb.RelOWDMs-ent.MinRelOWDMs)
		ent.QMs = 0.75*(ent.QMs*decay) + 0.25*qSample
		if fb.HasRTT && fb.RTTMs > 0 {
			revQ := math.Max(0.0, (fb.RTTMs-ent.MinRTTMs)-qSample)
			ent.RevQMs = 0.70*(ent.RevQMs*decay) + 0.30*revQ
		}
	} else {
		qSample = math.Max(0.0, ent.SRTTMs-ent.MinRTTMs)
		ent.QMs = 0.75*(ent.QMs*decay) + 0.25*qSample
	}
	qPeakDec := 1.0
	if dt > 0 {
		qPeakDec = math.Exp(-dt / 60.0)
	}
	ent.RecentMaxQMs = math.Max(ent.RecentMaxQMs*qPeakDec, qSample)

	// Dovrolis (2001) uncompressed packet-pair filter:
	// Reject compressed pairs (qSample >= 4.0 ms) so downstream queuing never falsely
	// inflates bw_lower_mbps on an upstream narrow link!
	if fb.PairBWMbps > 0.5 && qSample < 4.0 {
		pbw := math.Min(2000.0, fb.PairBWMbps)
		if !ent.BWMeasured {
			ent.BWMbps = pbw
			ent.BWMeasured = true
		} else {
			ent.BWMbps = 0.5*ent.BWMbps + 0.5*pbw
		}
		hostBest := 25.0
		for _, ps := range g.PathStats {
			if ps.BWMeasured && ps.BWMbps > hostBest {
				hostBest = ps.BWMbps
			}
		}
		lowThresh := math.Min(22.0, 0.55*hostBest)
		nf := math.Max(1.0, float64(nEdges))
		for _, e := range desc.DirEdges {
			ee := g.EnsureEdgeLocked(e, priorD0/nf)
			if !fb.IsShadow {
				ee.ProbeCnt++
			}
			if pbw > ee.BWLowerMbps {
				ee.BWLowerMbps = pbw
			}
			if ee.BWLowerMbps >= 25.0 {
				ee.NarrowHits = 0.0
			} else if pbw < lowThresh {
				ee.NarrowHits += 1.0 / nf
			}
			if ee.BWLowerMbps > 0.0 {
				ee.BWMbps = math.Max(ee.BWLowerMbps, 0.6*ee.BWMbps+0.4*pbw)
			} else {
				ee.BWMbps = 0.5*ee.BWMbps + 0.5*pbw
			}
		}
	}

	// Windowed delivery-rate estimator for data ACKs (never overwrites high capacity downward when uncongested).
	if !fb.IsShadow && fb.PacketSize >= 256 {
		ent.AckWin = append(ent.AckWin, AckWindowSample{TsMs: fb.NowMs, Bytes: fb.PacketSize})
		ent.AckWinBytes += fb.PacketSize
		winMs := math.Max(2.0*ent.MinRTTMs, 200.0)
		cutoff := fb.NowMs - winMs
		dropIdx := 0
		for len(ent.AckWin)-dropIdx > 1 && ent.AckWin[dropIdx].TsMs < cutoff {
			ent.AckWinBytes -= ent.AckWin[dropIdx].Bytes
			dropIdx++
		}
		if dropIdx > 0 {
			ent.AckWin = append(ent.AckWin[:0], ent.AckWin[dropIdx:]...)
		}
		if len(ent.AckWin) >= 4 {
			span := math.Max(1.0, fb.NowMs-ent.AckWin[0].TsMs)
			if span >= 0.4*ent.MinRTTMs {
				instMbps := (float64(ent.AckWinBytes) * 8.0) / (span * 1000.0)
				congested := ent.QMs > 10.0 || ent.LossEWMA > 0.015 || (fb.NowMs-ent.LastLossMs) < 500.0
				if !ent.BWMeasured {
					if congested || instMbps >= 15.0 || ent.Obs >= 40.0 {
						ent.BWMbps = instMbps
						ent.BWMeasured = true
					}
				} else if instMbps > ent.BWMbps {
					ent.BWMbps = 0.5*ent.BWMbps + 0.5*instMbps
				} else if congested && ent.BWMbps < 25.0 {
					// Only revise non-high-capacity estimates downward under congestion;
					// never let competing cross-traffic (e.g. CUBIC/BBR on a shared bridge)
					// poison a Dovrolis-verified 55 Mbps corridor down to its fair-share rate!
					ent.BWMbps = 0.85*ent.BWMbps + 0.15*instMbps
				}
				if ent.BWMeasured {
					if ent.BWMbps > ent.PeakBWMbps {
						ent.PeakBWMbps = ent.BWMbps
					}
					// Active Trunk Collapse Detection (mid-flow regime shift):
					// Only trigger when disjoint non-bridge corridors exist (!g.HasUniversalBridge) AND a
					// previously >=25 Mbps trunk collapses below min(11 Mbps, 0.32*Peak) for >=350 ms!
					if !g.HasUniversalBridge && ent.PeakBWMbps >= 25.0 && instMbps < math.Min(11.0, 0.32*ent.PeakBWMbps) && (ent.QMs > 18.0 || ent.LossEWMA > 0.025) {
						if ent.CollapseSinceMs < -1e8 {
							ent.CollapseSinceMs = fb.NowMs
						}
						if (fb.NowMs - ent.CollapseSinceMs) >= 350.0 {
							ent.BWMbps = 0.85*ent.BWMbps + 0.15*instMbps
							if fb.NowMs > g.RegimeShiftUntilMs-1000.0 {
								g.RegimeShiftUntilMs = fb.NowMs + 3500.0
								for ek, ub := range g.EdgeUpperBW {
									if (fb.NowMs - ub.TsMs) > 1200.0 {
										delete(g.EdgeUpperBW, ek)
										if eeU, ok := g.EdgeBeliefs[ek]; ok {
											eeU.UpperBWMbps = 0.0
											eeU.UpperBWTsMs = 0.0
											eeU.NarrowProb = 0.0
										}
									}
								}
								// Reset stale IO water-level counts & edge probe counts so Phase-1
								// fresh sweep explores previously-narrow corridors (e.g. 110->140) immediately!
								for k := range g.IOProbeCnt {
									g.IOProbeCnt[k] = 0
								}
								for i := range g.IOArr {
									g.IOArr[i] = 0
								}
								for _, eeR := range g.EdgeArr {
									if eeR.ProbeCnt > 0 {
										eeR.ProbeCnt = 0
									}
									eeR.NarrowHits = 0.0
								}
								dropB := 0
								for dropB < len(g.BWObsLog) && (fb.NowMs-g.BWObsLog[dropB].TsMs) > 1200.0 {
									dropB++
								}
								if dropB > 0 {
									g.BWObsLog = append(g.BWObsLog[:0], g.BWObsLog[dropB:]...)
								}
								g.EdgeNarrowProb = make(map[DirEdge]float64, 32)
							}
						}
					} else if instMbps >= 0.45*ent.PeakBWMbps {
						ent.CollapseSinceMs = -1e9
					}
				}
				if ent.BWMeasured && ent.BWMbps >= 25.0 {
					nf := math.Max(1.0, float64(nEdges))
					for _, e := range desc.DirEdges {
						ee := g.EnsureEdgeLocked(e, priorD0/nf)
						if ent.BWMbps > ee.BWLowerMbps {
							ee.BWLowerMbps = ent.BWMbps
						}
						ee.NarrowHits = 0.0
					}
				}
			}
		}
	}

	// Lock-In transmit-time binned composite congestion sample (forward queue + ECN impulse)
	if !fb.IsShadow && fb.HasTxTime {
		compQ := qSample
		if fb.ECNMarked {
			compQ += 18.0
		}
		appendLockInSample(ent, fb.TxTimeMs, compQ)
	}

	ent.Obs = ent.Obs*math.Exp(-dt/30000.0) + 1.0
	g.RecordEdgeAckLocked(desc, fb.NowMs)

	// O(|E(p)|) Diagonal-Kalman variance-weighted additive edge update:
	// well-observed edges stay crisp while unobserved edges absorb path innovations immediately.
	if nEdges == 0 {
		return
	}
	nf := float64(nEdges)
	type edgePre struct {
		ee     *EdgeBelief
		edec   float64
		obsDec float64
		pD0    float64
		pQ     float64
		pZ     float64
		varE   float64
	}
	var stackPre [16]edgePre
	pre := stackPre[:0]
	if nEdges > len(stackPre) {
		pre = make([]edgePre, 0, nEdges)
	}
	predD0, predQ, predZ, vSum := 0.0, 0.0, 0.0, 0.0
	for _, e := range desc.DirEdges {
		ee := g.EnsureEdgeLocked(e, priorD0/nf)
		edt := 0.0
		if ee.LastTsMs > -1e8 && fb.NowMs > ee.LastTsMs {
			edt = fb.NowMs - ee.LastTsMs
		}
		edec := 1.0
		obsDec := ee.Obs
		if edt > 0 {
			edec = math.Exp(-edt / 6000.0)
			obsDec = ee.Obs * math.Exp(-edt/30000.0)
		}
		pD0 := ee.D0Ms
		pQ := ee.QMs * edec
		pZ := ee.ZMs * edec
		varE := 1.0 / (obsDec + 1.0)
		predD0 += pD0
		predQ += pQ
		predZ += pZ
		vSum += varE
		pre = append(pre, edgePre{ee: ee, edec: edec, obsDec: obsDec, pD0: pD0, pQ: pQ, pZ: pZ, varE: varE})
	}
	dScale := math.Max(ent.D0Ms, 20.0)
	measZ := dScale * (math.Min(math.Max(0.0, ent.LossEWMA-0.001)/0.02, 6.0) + 0.6*math.Min(ent.ECNEWMA/0.05, 4.0))
	errD0 := ent.D0Ms - predD0
	errQ := ent.QMs - predQ
	errZ := measZ - predZ
	vSum = math.Max(1e-9, vSum)
	kScale := vSum / (vSum + 0.25)

	for _, pr := range pre {
		ee := pr.ee
		ke := kScale * (pr.varE / vSum)
		ee.D0Ms = math.Max(0.5, pr.pD0+ke*errD0)
		ee.QMs = math.Max(0.0, pr.pQ+ke*errQ)
		ee.ZMs = math.Max(0.0, pr.pZ+ke*errZ)
		ee.LossEWMA = ee.LossEWMA * pr.edec * 0.98
		ecnStep := -0.04 * ee.ECNEWMA * pr.edec
		if fb.ECNMarked {
			ecnStep = 0.10 / nf
		}
		ee.ECNEWMA = math.Max(0.0, math.Min(1.0, ee.ECNEWMA*pr.edec+ecnStep))
		if !fb.IsShadow {
			ee.BWMbps = math.Max(0.95*ee.BWMbps, ent.BWMbps)
		}
		ee.Obs = pr.obsDec + 1.0
		ee.LastTsMs = fb.NowMs
	}

	// Exact 2-pass Unit-Propagation Bottleneck Elimination + Genuine Capacity-Collapse Decay
	if fb.PairBWMbps > 0.5 && qSample < 4.0 && ent.QMs < 4.0 {
		pbw := math.Min(2000.0, fb.PairBWMbps)
		if len(g.BWObsLog) >= 96 {
			g.BWObsLog = append(g.BWObsLog[:0], g.BWObsLog[1:]...)
		}
		g.BWObsLog = append(g.BWObsLog, BWObsEntry{TsMs: fb.NowMs, DirEdges: desc.DirEdges, PBW: pbw})
		g.RunBottleneckEliminationLocked(fb.NowMs)
	} else if !fb.IsShadow && ent.BWMeasured && ent.Obs >= 20.0 && ent.BWMbps < math.Max(16.0, 0.42*ent.PeakBWMbps) && (ent.QMs > 18.0 || ent.LossEWMA > 0.025) {
		for _, pr := range pre {
			if pr.ee.BWLowerMbps > 18.0 {
				pr.ee.BWLowerMbps = 0.85*pr.ee.BWLowerMbps + 0.15*ent.BWMbps
			}
		}
	}
}

// SBLFractionLocked returns the fraction of undirected edges in desc currently marked as avoidable SBLs.
func (g *HostInterfaceGraph) SBLFractionLocked(desc *PathDescriptor, nowMs float64) float64 {
	if len(g.SBLEdges) == 0 || len(desc.UndirEdges) == 0 {
		return 0.0
	}
	bad := 0
	for _, ue := range desc.UndirEdges {
		if exp, ok := g.SBLEdges[ue]; ok {
			if nowMs < exp {
				bad++
			} else {
				delete(g.SBLEdges, ue)
			}
		}
	}
	return float64(bad) / float64(len(desc.UndirEdges))
}

// PredictGraphPotentialLocked performs O(|E(p)|) interface-graph inference of path potential & LCB.
func (g *HostInterfaceGraph) PredictGraphPotentialLocked(
	desc *PathDescriptor,
	nowMs float64,
	wQ float64,
	betaLCB float64,
	bulkBWRefMbps float64,
) (pot float64, lcb float64, uncert float64) {
	nEdges := len(desc.DirEdges)
	prior := 20.0
	if desc.StaticLatencyMs > 0 {
		prior = desc.StaticLatencyMs
	} else if nEdges > 0 {
		prior = math.Max(5.0, 10.0*float64(nEdges))
	}
	if nEdges == 0 {
		return prior, prior, 0.0
	}

	nf := float64(nEdges)
	sumD0, sumQ, sumZ, varSum := 0.0, 0.0, 0.0, 0.0
	for _, e := range desc.DirEdges {
		ee, ok := g.EdgeBeliefs[e]
		if !ok || ee.Obs < 0.25 {
			varSum += 1.0
			sumD0 += prior / nf
		} else {
			edt := math.Max(0.0, nowMs-ee.LastTsMs)
			edec := 1.0
			if edt > 0 {
				edec = math.Exp(-edt / 6000.0)
			}
			obsEff := ee.Obs * math.Exp(-edt/30000.0)
			sumD0 += ee.D0Ms
			sumQ += ee.QMs * edec
			sumZ += ee.ZMs * edec
			varSum += 1.0 / (obsEff + 1.0)
		}
	}

	sblPen := 40.0 * g.SBLFractionLocked(desc, nowMs)
	graphPot := sumD0 + wQ*sumQ + sumZ + sblPen
	uncert = math.Sqrt(varSum)

	bwPen := func(bwEst, dRef float64) float64 {
		if bulkBWRefMbps <= 1.0 || bwEst >= bulkBWRefMbps*0.90 {
			return 0.0
		}
		ratio := math.Min(8.0, bulkBWRefMbps/math.Max(1.0, bwEst))
		return 2.0 * math.Max(dRef, 20.0) * math.Max(0.0, ratio-1.0)
	}

	pe, hasPE := g.PathStats[desc.ID]
	if hasPE && pe.Verified && (nowMs-pe.LastTsMs) < 15000.0 {
		dt := math.Max(0.0, nowMs-pe.LastTsMs)
		dec := math.Exp(-dt / 6000.0)
		dScale := math.Max(pe.D0Ms, 20.0)
		zDirect := dScale * (math.Min(math.Max(0.0, pe.LossEWMA*dec-0.001)/0.02, 6.0) +
			0.6*math.Min((pe.ECNEWMA*dec)/0.05, 4.0) +
			2.0*g.SBLFractionLocked(desc, nowMs))
		directPot := pe.D0Ms + wQ*(pe.QMs*dec) + zDirect
		alphaDir := math.Min(1.0, pe.Obs/(pe.Obs+2.0))
		pot = alphaDir*directPot + (1.0-alphaDir)*graphPot
		if pe.BWMeasured {
			pot += bwPen(pe.BWMbps, pe.D0Ms)
		} else if bulkBWRefMbps >= 25.0 && (pe.Obs <= 15.0 || (nowMs-pe.LastAckMs) > 1000.0) {
			pot += bwPen(math.Min(15.0, bulkBWRefMbps*0.35), pe.D0Ms)
		}
		ageS := math.Max(0.0, (nowMs-math.Max(pe.LastAckMs, pe.LastProbeMs))/1000.0)
		recency := math.Min(1.0, ageS/4.0)
		lcb = pot - betaLCB*uncert*(0.25+0.75*recency)
		return pot, lcb, uncert
	}

	failPen := 0.0
	if hasPE && pe.FailedProbes > 0 {
		failPen = 500.0 * float64(pe.FailedProbes)
	}
	lcb = graphPot + failPen - betaLCB*uncert
	return graphPot + failPen, lcb, uncert
}

// ResolveBisectionLocked narrows down a silent 0%-SCMP cut to the exact dead border edge(s)
// using 1-RTT bisect probe outcomes and immediately releases every proven-healthy edge!
func (g *HostInterfaceGraph) ResolveBisectionLocked(deadPathID string, nowMs float64) bool {
	bstate, ok := g.PendingBisections[deadPathID]
	if !ok || bstate.DeadDesc == nil {
		return false
	}
	healthyEdges := make(map[UndirEdge]struct{}, 16)
	for _, pOK := range bstate.Acked {
		for _, ue := range pOK.UndirEdges {
			healthyEdges[ue] = struct{}{}
			g.ReleaseEdgeIfHealthyLocked(ue)
		}
	}

	suspect := make(map[UndirEdge]struct{}, len(bstate.DeadDesc.UndirEdges))
	for _, ue := range bstate.DeadDesc.UndirEdges {
		if _, isOK := healthyEdges[ue]; !isOK {
			suspect[ue] = struct{}{}
		}
	}
	for _, pFail := range bstate.TimedOut {
		inter := make(map[UndirEdge]struct{})
		for _, ue := range pFail.UndirEdges {
			if _, isOK := healthyEdges[ue]; !isOK {
				if _, inS := suspect[ue]; inS {
					inter[ue] = struct{}{}
				}
			}
		}
		if len(inter) > 0 {
			suspect = inter
		}
	}

	if len(suspect) > 0 && (len(bstate.Acked)+len(bstate.TimedOut) >= len(bstate.Probes)) {
		for ue := range suspect {
			g.QuarantineEdgeLocked(ue, nowMs)
		}
		for ue := range healthyEdges {
			g.ReleaseEdgeIfHealthyLocked(ue)
		}
		g.ReleasePathIfHealthyLocked(deadPathID)
		delete(g.PendingBisections, deadPathID)
		return true
	}
	return false
}

// FormatPathID builds a stable canonical path identifier from ordered directed edges.
func FormatPathID(edges []DirEdge) string {
	var sb strings.Builder
	for i, e := range edges {
		if i > 0 {
			sb.WriteByte(';')
		}
		sb.WriteString(fmt.Sprintf("%s>%s", e.From, e.To))
	}
	return sb.String()
}

func minInt(a, b int) int {
	if a < b {
		return a
	}
	return b
}
