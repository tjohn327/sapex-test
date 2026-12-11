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

// EdgeBelief holds directional Kaczmarz delay, queue, loss, and capacity beliefs for one border edge.
type EdgeBelief struct {
	D0Ms        float64
	QMs         float64
	ZMs         float64
	LossEWMA    float64
	ECNEWMA     float64
	BWMbps      float64
	BWLowerMbps float64
	NarrowHits  float64
	ProbeCnt    int
	Obs         float64
	LastTsMs    float64
	LastAckedMs float64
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
	QMs            float64
	RevQMs         float64
	LossEWMA       float64
	ECNEWMA        float64
	LastAckECN     bool
	BWMbps         float64
	BWMeasured     bool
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
// eliminating redundant math.Exp() calls across 500+ paths sharing ~70 border edges!
type EdgeTickCache struct {
	HasObs     bool
	EffD0      float64
	EffQ       float64
	EffZ       float64
	InvObs     float64
	EdgeNov    float64
	HiBWBonus  float64
	CongPen    float64
}

// HostInterfaceGraph is the shared per-host SCION interface belief graph.
// Safe for concurrent use by multiple flows and goroutines.
type HostInterfaceGraph struct {
	mu     sync.RWMutex
	HostID string
	RNG    *rand.Rand

	EdgeBeliefs map[DirEdge]*EdgeBelief
	EdgeToID    map[DirEdge]int
	EdgeArr     []*EdgeBelief
	EdgeTick    []EdgeTickCache
	PathStats   map[string]*PathStats
	PathIntern  map[*PathDescriptor]*InternedPath
	IOToID      map[IOKey]int
	IOArr       []int
	EdgeHealth  map[UndirEdge]*LinkHealth
	PathHealth  map[string]*LinkHealth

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
		HostID:            hostID,
		RNG:               rand.New(rand.NewSource(seed)),
		EdgeBeliefs:       make(map[DirEdge]*EdgeBelief, 128),
		EdgeToID:          make(map[DirEdge]int, 128),
		EdgeArr:           make([]*EdgeBelief, 0, 128),
		EdgeTick:          make([]EdgeTickCache, 0, 128),
		PathStats:         make(map[string]*PathStats, 128),
		PathIntern:        make(map[*PathDescriptor]*InternedPath, 512),
		IOToID:            make(map[IOKey]int, 64),
		IOArr:             make([]int, 0, 64),
		EdgeHealth:        make(map[UndirEdge]*LinkHealth, 16),
		PathHealth:        make(map[string]*LinkHealth, 16),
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
		LastTsMs:    -1e9,
		LastAckedMs: -1e9,
	}
	id := len(g.EdgeArr)
	g.EdgeToID[e] = id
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
		tc.EdgeNov = 30.0 / (float64(ee.ProbeCnt) + 1.0)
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
			BWMbps:      40.0,
			LastTsMs:    -1e9,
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
			ee.ProbeCnt++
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
	} else if fb.IsShadow {
		nf := math.Max(1.0, float64(nEdges))
		for _, e := range desc.DirEdges {
			g.EnsureEdgeLocked(e, priorD0/nf).ProbeCnt++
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

	// Lock-In transmit-time binned forward queue sample buffer (bounded 4000 ring)
	if !fb.IsShadow && fb.HasTxTime {
		if len(ent.LockInSamples) < 4000 {
			ent.LockInSamples = append(ent.LockInSamples, LockInSample{TxMs: fb.TxTimeMs, QMs: qSample})
		} else {
			ent.LockInSamples[ent.LockInHead] = LockInSample{TxMs: fb.TxTimeMs, QMs: qSample}
			ent.LockInHead = (ent.LockInHead + 1) % 4000
		}
	}

	ent.Obs = ent.Obs*math.Exp(-dt/30000.0) + 1.0
	g.RecordEdgeAckLocked(desc, fb.NowMs)

	// Online Kaczmarz update across directional edges in E(p) (O(|E(p)|))
	if nEdges == 0 {
		return
	}
	nf := float64(nEdges)
	predD0, predQ, predZ := 0.0, 0.0, 0.0
	for _, e := range desc.DirEdges {
		ee := g.EnsureEdgeLocked(e, priorD0/nf)
		edt := 0.0
		if ee.LastTsMs > -1e8 && fb.NowMs > ee.LastTsMs {
			edt = fb.NowMs - ee.LastTsMs
		}
		edec := math.Exp(-edt / 6000.0)
		predD0 += ee.D0Ms
		predQ += ee.QMs * edec
		predZ += ee.ZMs * edec
	}
	dScale := math.Max(ent.D0Ms, 20.0)
	measZ := dScale * (math.Min(math.Max(0.0, ent.LossEWMA-0.001)/0.02, 6.0) + 0.6*math.Min(ent.ECNEWMA/0.05, 4.0))
	step := 0.35 / nf
	errD0 := ent.D0Ms - predD0
	errQ := ent.QMs - predQ
	errZ := measZ - predZ

	for _, e := range desc.DirEdges {
		ee := g.EnsureEdgeLocked(e, priorD0/nf)
		edt := 0.0
		if ee.LastTsMs > -1e8 && fb.NowMs > ee.LastTsMs {
			edt = fb.NowMs - ee.LastTsMs
		}
		edec := math.Exp(-edt / 6000.0)
		ee.D0Ms = math.Max(0.5, ee.D0Ms+step*errD0)
		ee.QMs = math.Max(0.0, ee.QMs*edec+step*errQ)
		ee.ZMs = math.Max(0.0, ee.ZMs*edec+step*errZ)
		ee.LossEWMA = ee.LossEWMA * edec * 0.98
		ecnStep := -0.04 * ee.ECNEWMA * edec
		if fb.ECNMarked {
			ecnStep = 0.10 / nf
		}
		ee.ECNEWMA = math.Max(0.0, math.Min(1.0, ee.ECNEWMA*edec+ecnStep))
		if !fb.IsShadow {
			ee.BWMbps = math.Max(0.95*ee.BWMbps, ent.BWMbps)
		}
		ee.Obs = ee.Obs*math.Exp(-edt/30000.0) + 1.0
		ee.LastTsMs = fb.NowMs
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
