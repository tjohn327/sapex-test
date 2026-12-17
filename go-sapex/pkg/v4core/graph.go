package v4core

import (
	"math"
	"sort"
)

// ---------------------------------------------------------------------------
// 4. Graph State, Min-Plus Peeling, Edge Suspicion/Exoneration & Telemetry
// ---------------------------------------------------------------------------

// EdgeBelief holds peeled bandwidth bounds and continuous M2 suspicion per inter-AS interface.
type EdgeBelief struct {
	BWLower     float64
	BWLowerTs   float64
	BWUpper     float64
	BWUpperTs   float64
	LastProbeMs float64
	LastAckedMs float64
	ProbeCnt    int
	Suspicion   float64 // M2 continuous per-edge suspicion (replaces blanket blacklisting)
	SuspicionTs float64
}

func newEdgeBelief() *EdgeBelief {
	return &EdgeBelief{
		BWLowerTs:   -1e9,
		BWUpper:     math.Inf(1),
		BWUpperTs:   -1e9,
		LastProbeMs: -1e9,
		LastAckedMs: -1e9,
		SuspicionTs: -1e9,
	}
}

// QuarantineEntry tracks exponential-backoff flap quarantine for a silent/down inter-AS edge.
type QuarantineEntry struct {
	ExpiryMs   float64
	Flaps      int
	LastFailMs float64
}

// PathStats tracks per-path bounded streaming telemetry and Plane B handover state.
type PathStats struct {
	D0Ms         float64
	SRTTMs       float64
	RTTVarMs     float64
	LatestRTTMs  float64
	MinRTTWin    SlidingMin
	MinOWDWin    SlidingMin
	QStandWin    SlidingMin
	QPeakWin     SlidingMax
	OWDTracker   ScaleFreeOwdTracker
	DelivEst     TimeBucketDeliveryEstimator
	BWMaxFilter  WindowedMaxRate

	QInstMs        float64
	QStandMs       float64
	QRecentMaxMs   float64
	QEWMAms        float64
	RevQMs         float64
	JitterMs       float64
	LossEWMA       float64
	ECNEWMA        float64
	BWMbps            float64
	BWCurMbps         float64
	PairBWMbps        float64
	PairBWTs          float64
	PairBWObs         int
	PairConfirmNeeded bool
	BWMeasured        bool
	BWFromData     bool
	HasRxTS        bool
	HasECNObs      bool
	LastAckECN     bool
	Verified       bool

	Obs                 int
	FailedProbes        int
	RoundID             int
	RoundDelivered      int
	RoundLosses         int
	RoundECN            int
	ConsecShrunkRounds  int
	RoundStartMs        float64
	RoundMinQ           float64
	RoundMaxQ           float64
	RoundMinRawRTT      float64
	RoundMinRawOWD      float64
	LastTs              float64
	LastAckMs           float64
	LastLossMs          float64
	LastProbeMs         float64

	// Plane B: Drain-confirmed handover reset state
	ShiftConsecRounds    int
	HasShiftPrevFloor    bool
	ShiftPrevFloor       float64
	HandoverDrainActive  bool
	HandoverDrainStartMs float64
	HandoverDrainUntil   float64
	HandoverDrainMinRTT float64
	HandoverDrainMaxRTT float64
	HandoverDrainMinOWD float64
	HandoverOldMinRTT   float64
	HandoverOldMinOWD   float64
	HasHandoverOldOWD   bool
	LastHandoverProbeMs float64
	ShiftDetectedMs     float64
}

func newPathStats(priorD0 float64) *PathStats {
	d0 := math.Max(0.5, priorD0)
	return &PathStats{
		D0Ms:                d0,
		PairBWTs:            -1e9,
		SRTTMs:              2.0 * d0,
		RTTVarMs:            0.2 * d0,
		LatestRTTMs:         2.0 * d0,
		MinRTTWin:           NewSlidingMin(10000.0),
		MinOWDWin:           NewSlidingMin(10000.0),
		QStandWin:           NewSlidingMin(math.Max(10.0, d0)),
		QPeakWin:            NewSlidingMax(math.Max(15.0, 2.0*d0)),
		OWDTracker:          NewScaleFreeOwdTracker(),
		DelivEst:            NewTimeBucketDeliveryEstimator(20.0, 64),
		BWMaxFilter:         NewWindowedMaxRate(10),
		JitterMs:            0.5,
		RoundStartMs:        -1e9,
		RoundMinQ:           math.Inf(1),
		RoundMinRawRTT:      math.Inf(1),
		RoundMinRawOWD:      math.Inf(1),
		LastTs:              -1e9,
		LastAckMs:           -1e9,
		LastLossMs:          -1e9,
		LastProbeMs:          -1e9,
		HandoverDrainStartMs: -1e9,
		HandoverDrainUntil:   -1e9,
		HandoverDrainMinRTT: math.Inf(1),
		HandoverDrainMinOWD: math.Inf(1),
		LastHandoverProbeMs: -1e9,
		ShiftDetectedMs:     -1e9,
	}
}

// LockInEpoch stores an active W_16 Walsh-Hadamard modulation epoch.
type LockInEpoch struct {
	L                 int
	Eps               float64
	ChipMs            float64
	StartMs           float64
	EndMs             float64
	DrainMs           float64
	Paths             []int
	AssignedRow       map[int]int
	AssignedSign      map[int]float64
	PairBaseHalfChips map[PathPairKey]int // v4.1 F_{e-1}-predictable dest-aligned center
}

// PairSbdTracker maintains active directional W_16 e-processes for a path pair (plus baseline cadence timestamp).
type PairSbdTracker struct {
	MpIJ                LagMixtureEProcess
	MpJI                LagMixtureEProcess
	State               SbdState
	StateExpiryMs       float64
	LastPasEvalMs       float64 // Used strictly by matched RFC 8382 / UMCC SBD baselines
	SoftCleanStreak     int     // v4.1 Tier-A soft exoneration 2-epoch entry hysteresis
	IsSoftExon          bool
	LastSoftRevokeChkMs float64
}

func newPairSbdTracker() *PairSbdTracker {
	return &PairSbdTracker{
		MpIJ:                NewLagMixtureEProcess([]int{-2, -1, 0, 1, 2}),
		MpJI:                NewLagMixtureEProcess([]int{-2, -1, 0, 1, 2}),
		State:               SbdUnderpoweredUnknown,
		StateExpiryMs:       -1e9,
		LastPasEvalMs:       -1e9,
		SoftCleanStreak:     0,
		IsSoftExon:          false,
		LastSoftRevokeChkMs: -1e9,
	}
}

// PathSelfPower tracks directional causal self-power witness wealth per path (Invariant #3).
type PathSelfPower struct {
	MpSelf     StartTimeMixtureEProcess
	RecentLogE []float64 // bounded <= 24 epochs
	RecentRMS  []float64 // bounded <= 12 epochs (symmetric observability parity!)
}

func newPathSelfPower() *PathSelfPower {
	return &PathSelfPower{
		MpSelf: NewStartTimeMixtureEProcess(),
	}
}

// BwObs stores one path bandwidth observation for synchronous Min-Plus Edge Peeling.
type BwObs struct {
	PathID     int
	TsMs       float64
	Edges      []ScionEdge
	PBW        float64
	AllowUpper bool
}

// ScaleFreeInterfaceGraph maintains inter-AS beliefs, peeling bounds, SBD e-processes, and telemetry rings.
type ScaleFreeInterfaceGraph struct {
	AllowRxTS        bool
	AllowECN         bool
	AllowPeerCoop    bool
	EnableP2Handover bool
	EnableEdgeExon   bool
	RNG              SplitMix64

	EdgeBeliefs      map[ScionEdge]*EdgeBelief
	PathStats        map[int]*PathStats
	QuarantinedEdges map[ScionEdge]QuarantineEntry
	EdgeSuspicion    map[ScionEdge]float64 // M2 continuous per-edge suspicion
	PairSBD          map[PathPairKey]*PairSbdTracker
	SelfPower        map[int]*PathSelfPower
	LockInRings      map[int]*LockInBucketRing

	HasActiveLockIn         bool
	ActiveLockIn            LockInEpoch
	NextLockInAllowedMs     float64
	LastLockInEndMs         float64
	LastLockInChipMs        float64
	LockInEpochsRun         int
	PassiveEvals            int
	LockInConfirmedPairs    int
	PassiveConfirmedPairs   int
	ExoneratedDisjointPairs int
	SoftExoneratedPairs     int
	SoftExonVetoes          int
	SoftExonRevokes         int
	SBDSBLAvoidances        int
	FirstSBDConfirmMs       float64

	BWObsByPID     map[int]BwObs
	OpaqueSlowPIDs map[int]struct{}

	DstShadowProbesSent map[uint32]int
	ShadowProbesSent    int
	LastShadowProbeMs   float64
	NextProbeAllowedMs  float64
	HighBWDiscoveryFlag bool
}

// NewScaleFreeInterfaceGraph creates an empty graph seeded with seed.
func NewScaleFreeInterfaceGraph(seed uint32, rxTS, ecn, coop bool) *ScaleFreeInterfaceGraph {
	return &ScaleFreeInterfaceGraph{
		AllowRxTS:           rxTS,
		AllowECN:            ecn,
		AllowPeerCoop:       coop,
		EnableP2Handover:    true,
		EnableEdgeExon:      true,
		RNG:                 NewSplitMix64(uint64(seed)),
		EdgeBeliefs:         make(map[ScionEdge]*EdgeBelief),
		PathStats:           make(map[int]*PathStats),
		QuarantinedEdges:    make(map[ScionEdge]QuarantineEntry),
		EdgeSuspicion:       make(map[ScionEdge]float64),
		PairSBD:             make(map[PathPairKey]*PairSbdTracker),
		SelfPower:           make(map[int]*PathSelfPower),
		LockInRings:         make(map[int]*LockInBucketRing),
		LastLockInEndMs:     -1e9,
		LastLockInChipMs:    40.0,
		FirstSBDConfirmMs:   -1.0,
		BWObsByPID:          make(map[int]BwObs),
		OpaqueSlowPIDs:      make(map[int]struct{}),
		DstShadowProbesSent: make(map[uint32]int),
		LastShadowProbeMs:   -1e9,
	}
}

// GetEdge returns or initializes the EdgeBelief for e.
func (g *ScaleFreeInterfaceGraph) GetEdge(e ScionEdge) *EdgeBelief {
	eb, ok := g.EdgeBeliefs[e]
	if !ok {
		eb = newEdgeBelief()
		g.EdgeBeliefs[e] = eb
	}
	return eb
}

// GetPath returns or initializes the PathStats for pid.
func (g *ScaleFreeInterfaceGraph) GetPath(pid int, priorD0 float64) *PathStats {
	ps, ok := g.PathStats[pid]
	if !ok {
		ps = newPathStats(priorD0)
		g.PathStats[pid] = ps
	}
	return ps
}

func (g *ScaleFreeInterfaceGraph) getRing(pid int) *LockInBucketRing {
	r, ok := g.LockInRings[pid]
	if !ok {
		r = NewLockInBucketRing(10.0, 640)
		g.LockInRings[pid] = r
	}
	return r
}

func (g *ScaleFreeInterfaceGraph) getPairSBD(pk PathPairKey) *PairSbdTracker {
	t, ok := g.PairSBD[pk]
	if !ok {
		t = newPairSbdTracker()
		g.PairSBD[pk] = t
	}
	return t
}

func (g *ScaleFreeInterfaceGraph) getSelfPower(pid int) *PathSelfPower {
	sp, ok := g.SelfPower[pid]
	if !ok {
		sp = newPathSelfPower()
		g.SelfPower[pid] = sp
	}
	return sp
}

// UpdateEdgeSuspicion applies M2 fractional edge suspicion (no blanket blacklisting).
func (g *ScaleFreeInterfaceGraph) UpdateEdgeSuspicion(sharedAvoidable []ScionEdge, nowMs float64) {
	if len(sharedAvoidable) == 0 {
		return
	}
	delta := 2.0
	if g.EnableEdgeExon {
		delta = 1.0 / float64(len(sharedAvoidable))
	}
	for _, ue := range sharedAvoidable {
		eb := g.GetEdge(ue)
		dtS := 0.0
		if eb.SuspicionTs > -1e8 {
			dtS = math.Max(0.0, (nowMs-eb.SuspicionTs)*0.001)
		}
		eb.Suspicion = eb.Suspicion*math.Exp(-dtS/24.0) + delta
		eb.SuspicionTs = nowMs
		g.EdgeSuspicion[ue] = eb.Suspicion
	}
}

// ExonerateEdge decays suspicion on ue when an active sibling path proves it uncongested/disjoint (M2).
func (g *ScaleFreeInterfaceGraph) ExonerateEdge(ue ScionEdge, nowMs, factor float64) {
	if !g.EnableEdgeExon {
		return
	}
	eb, ok := g.EdgeBeliefs[ue]
	if !ok {
		return
	}
	dtS := 0.0
	if eb.SuspicionTs > -1e8 {
		dtS = math.Max(0.0, (nowMs-eb.SuspicionTs)*0.001)
	}
	eb.Suspicion = eb.Suspicion * math.Exp(-dtS/24.0) * factor
	eb.SuspicionTs = nowMs
	if eb.Suspicion < 0.05 {
		eb.Suspicion = 0.0
		delete(g.EdgeSuspicion, ue)
	} else {
		g.EdgeSuspicion[ue] = eb.Suspicion
	}
}

// EdgeSuspicionNow returns the decayed effective suspicion score in [0, 1] for directed edge de.
func (g *ScaleFreeInterfaceGraph) EdgeSuspicionNow(de ScionEdge, nowMs float64) float64 {
	eb, ok := g.EdgeBeliefs[de]
	if !ok || eb.Suspicion <= 0.0 {
		return 0.0
	}
	dtS := math.Max(0.0, (nowMs-eb.SuspicionTs)*0.001)
	v := eb.Suspicion * math.Exp(-dtS/24.0)
	if v >= 1e-3 {
		return math.Min(1.0, v)
	}
	return 0.0
}

// SblFraction returns the mean active edge suspicion across p's directed inter-AS interfaces (CE-5).
func (g *ScaleFreeInterfaceGraph) SblFraction(p *ScionPathInfo, nowMs float64) float64 {
	if len(p.DirEdges) == 0 {
		return 0.0
	}
	sum := 0.0
	for _, de := range p.DirEdges {
		sum += g.EdgeSuspicionNow(de, nowMs)
	}
	return sum / float64(len(p.DirEdges))
}

// IsEdgeQuarantined reports whether ue is currently quarantined.
func (g *ScaleFreeInterfaceGraph) IsEdgeQuarantined(ue ScionEdge, nowMs float64) bool {
	qe, ok := g.QuarantinedEdges[ue]
	return ok && nowMs < qe.ExpiryMs
}

// IsPathQuarantined reports whether any undirected edge of p is quarantined.
func (g *ScaleFreeInterfaceGraph) IsPathQuarantined(p *ScionPathInfo, nowMs float64) bool {
	if len(g.QuarantinedEdges) == 0 {
		return false
	}
	for _, ue := range p.UndirEdges {
		if g.IsEdgeQuarantined(ue, nowMs) {
			return true
		}
	}
	return false
}

// QuarantineEdge places ue under exponential-backoff flap hold-down.
func (g *ScaleFreeInterfaceGraph) QuarantineEdge(ue ScionEdge, nowMs, baseHoldMs float64) {
	if baseHoldMs <= 0 {
		baseHoldMs = 5000.0
	}
	flaps := 1
	if qe, ok := g.QuarantinedEdges[ue]; ok && (nowMs-qe.LastFailMs) < 60000.0 {
		flaps = qe.Flaps + 1
	}
	sh := flaps - 1
	if sh > 4 {
		sh = 4
	}
	hold := math.Min(60000.0, baseHoldMs*float64(uint(1)<<uint(sh))) * g.RNG.Uniform(0.8, 1.2)
	g.QuarantinedEdges[ue] = QuarantineEntry{
		ExpiryMs:   nowMs + hold,
		Flaps:      flaps,
		LastFailMs: nowMs,
	}
}

// RecordEdgeAck refreshes edge liveness timestamps and clears expired quarantines.
func (g *ScaleFreeInterfaceGraph) RecordEdgeAck(p *ScionPathInfo, nowMs float64) {
	for _, de := range p.DirEdges {
		g.GetEdge(de).LastAckedMs = nowMs
	}
	for _, ue := range p.UndirEdges {
		if qe, ok := g.QuarantinedEdges[ue]; ok && nowMs >= qe.ExpiryMs {
			delete(g.QuarantinedEdges, ue)
		}
	}
}

// ReferenceBwMbps returns the top-tier measured path capacity reference in Mbps.
func (g *ScaleFreeInterfaceGraph) ReferenceBwMbps(nowMs float64, candIDs []int) float64 {
	var bws []float64
	if candIDs != nil {
		for _, pid := range candIDs {
			if ps, ok := g.PathStats[pid]; ok && ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	} else {
		for _, ps := range g.PathStats {
			if ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	}
	if len(bws) == 0 {
		return 0.0
	}
	sort.Slice(bws, func(i, j int) bool { return bws[i] > bws[j] })
	if len(bws) >= 2 && bws[1] >= 0.45*bws[0] {
		return bws[1]
	}
	return bws[0]
}

// MedianBwMbps returns the 50%-breakdown-point median measured path bandwidth in Mbps.
func (g *ScaleFreeInterfaceGraph) MedianBwMbps(nowMs float64) float64 {
	var bws []float64
	for _, ps := range g.PathStats {
		if ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
			bws = append(bws, ps.BWMbps)
		}
	}
	if len(bws) == 0 {
		return 0.0
	}
	sort.Float64s(bws)
	return bws[len(bws)/2]
}

// HasBwDifferentiation reports whether measured paths exhibit >= 1.8x bandwidth spread (exact min for n<6, 50%-breakdown median for n>=6).
func (g *ScaleFreeInterfaceGraph) HasBwDifferentiation(nowMs float64, candIDs []int) bool {
	var bws []float64
	if candIDs != nil {
		for _, pid := range candIDs {
			if ps, ok := g.PathStats[pid]; ok && ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	} else {
		for _, ps := range g.PathStats {
			if ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	}
	if len(bws) < 2 {
		return false
	}
	sort.Float64s(bws)
	refLo := bws[len(bws)/2]
	if len(bws) < 6 {
		refLo = bws[0]
	}
	return bws[len(bws)-1] >= 1.80*math.Max(0.01, refLo)
}

// RecordBwObs updates the latest bandwidth observation per path_id in O(1) without per-ACK FIFO eviction.
func (g *ScaleFreeInterfaceGraph) RecordBwObs(pathID int, nowMs float64, edges []ScionEdge, pbw float64, allowUpper bool) {
	if prev, ok := g.BWObsByPID[pathID]; ok {
		if !allowUpper && prev.AllowUpper && pbw < prev.PBW {
			prev.TsMs = nowMs
			g.BWObsByPID[pathID] = prev
			return
		}
		prev.TsMs = nowMs
		prev.PBW = pbw
		prev.AllowUpper = allowUpper
		g.BWObsByPID[pathID] = prev
	} else {
		g.BWObsByPID[pathID] = BwObs{
			PathID: pathID, TsMs: nowMs, Edges: edges, PBW: pbw, AllowUpper: allowUpper,
		}
	}
}

// RecomputeMinPlusPeeling executes cycle-free synchronous order-invariant fixed-point min-plus edge peeling (A3).
func (g *ScaleFreeInterfaceGraph) RecomputeMinPlusPeeling(nowMs float64) {
	for pid, o := range g.BWObsByPID {
		if (nowMs - o.TsMs) > 12000.0 {
			delete(g.BWObsByPID, pid)
		}
	}
	for len(g.BWObsByPID) > 512 {
		oldestPID := -1
		oldestTs := math.Inf(1)
		for pid, o := range g.BWObsByPID {
			if o.TsMs < oldestTs || (o.TsMs == oldestTs && pid < oldestPID) {
				oldestTs = o.TsMs
				oldestPID = pid
			}
		}
		if oldestPID < 0 {
			break
		}
		delete(g.BWObsByPID, oldestPID)
	}

	pids := make([]int, 0, len(g.BWObsByPID))
	for pid := range g.BWObsByPID {
		pids = append(pids, pid)
	}
	sort.Ints(pids)

	for _, eb := range g.EdgeBeliefs {
		eb.BWLower = 0.0
		eb.BWLowerTs = -1e9
		eb.BWUpper = math.Inf(1)
		eb.BWUpperTs = -1e9
	}
	clear(g.OpaqueSlowPIDs)

	bwRef := g.ReferenceBwMbps(nowMs, nil)
	for _, pid := range pids {
		o := g.BWObsByPID[pid]
		for _, e := range o.Edges {
			eb := g.GetEdge(e)
			if o.PBW > eb.BWLower {
				eb.BWLower = o.PBW
				eb.BWLowerTs = o.TsMs
			}
		}
	}
	if bwRef <= 0.01 || !g.HasBwDifferentiation(nowMs, nil) {
		return
	}

	elimThresh := 0.45 * bwRef
	strikes := make(map[ScionEdge][]float64)
	for iter := 0; iter < 6; iter++ {
		changed := false
		clear(strikes)
		for _, pid := range pids {
			o := g.BWObsByPID[pid]
			if !o.AllowUpper || o.PBW >= elimThresh {
				continue
			}
			var suspects []ScionEdge
			alreadyExplained := false
			for _, e := range o.Edges {
				eb := g.GetEdge(e)
				if eb.BWLower >= 1.35*o.PBW {
					continue
				}
				if eb.BWUpper <= 1.25*o.PBW {
					alreadyExplained = true
					break
				}
				suspects = append(suspects, e)
			}
			if alreadyExplained {
				continue
			}
			if len(suspects) == 0 {
				g.OpaqueSlowPIDs[o.PathID] = struct{}{}
			} else if len(suspects) == 1 {
				strikes[suspects[0]] = append(strikes[suspects[0]], o.PBW)
			}
		}
		for e, vec := range strikes {
			if len(vec) < 2 {
				continue // CE-6: multi-witness (>= 2) prevents single-strike opaque poisoning!
			}
			sort.Float64s(vec)
			medU := vec[len(vec)/2]
			eb := g.GetEdge(e)
			if medU < eb.BWUpper-1e-6 {
				eb.BWUpper = medU
				eb.BWUpperTs = nowMs
				changed = true
			}
		}
		if !changed {
			break
		}
	}
}

// Observe updates per-path streaming telemetry, Plane B handover probe, bandwidth peeling log, and SBD rings.
func (g *ScaleFreeInterfaceGraph) Observe(
	pinfo *ScionPathInfo,
	nowMs float64,
	isLoss bool,
	rttMs, relOWDMs float64,
	ecnMarked bool,
	pktBytes uint32,
	pairBWMbps, txTimeMs float64,
	isShadow bool,
	priorD0 float64,
	ackedPkts uint32,
) *PathStats {
	effOWD := math.NaN()
	if g.AllowRxTS {
		effOWD = relOWDMs
	}
	effECN := g.AllowECN && ecnMarked
	effPair := -1.0
	if g.AllowPeerCoop {
		effPair = pairBWMbps
	}

	ent := g.GetPath(pinfo.PathID, priorD0)
	dt := 0.0
	if ent.LastTs > -1e8 {
		dt = math.Max(0.0, nowMs-ent.LastTs)
	}
	dec := 1.0
	if dt > 0.0 {
		dec = math.Exp(-dt / 6000.0)
	}

	if isLoss {
		ent.LossEWMA = math.Min(1.0, ent.LossEWMA*dec+0.05)
		ent.RoundLosses++
		ent.LastLossMs = nowMs
		ent.LastTs = nowMs
		imp := math.Max(10.0, math.Min(40.0, 0.5*ent.SRTTMs))
		ts := nowMs
		if txTimeMs >= 0.0 {
			ts = txTimeMs
		}
		g.getRing(pinfo.PathID).Add(ts, imp, false, false)
		return ent
	}

	ent.Verified = true
	ent.FailedProbes = 0
	ent.Obs++
	ent.LastAckMs = nowMs
	ent.LastTs = nowMs
	ent.LossEWMA *= 0.96 * dec
	ent.LastAckECN = effECN
	if effECN {
		ent.HasECNObs = true
		ent.ECNEWMA = math.Min(1.0, 0.88*(ent.ECNEWMA*dec)+0.12)
		ent.RoundECN++
	} else {
		ent.ECNEWMA = 0.95 * (ent.ECNEWMA * dec)
	}

	minRTTNow := ent.SRTTMs
	if ent.MinRTTWin.HasVal() {
		minRTTNow = ent.MinRTTWin.Value(ent.SRTTMs)
	}
	if ent.RoundStartMs < -1e8 {
		ent.RoundStartMs = nowMs
	} else if (nowMs - ent.RoundStartMs) >= math.Max(4.0, minRTTNow) {
		g.closeRound(ent, nowMs, minRTTNow)
	}

	if rttMs > 0.1 {
		ent.LatestRTTMs = rttMs
		minR := ent.MinRTTWin.Update(rttMs, nowMs, -1.0)
		ent.D0Ms = math.Max(0.1, 0.5*minR)
		if ent.Obs <= 1 {
			ent.SRTTMs = rttMs
			ent.RTTVarMs = 0.15 * rttMs
		} else {
			ent.RTTVarMs = 0.75*ent.RTTVarMs + 0.25*math.Abs(ent.SRTTMs-rttMs)
			ent.SRTTMs = 0.875*ent.SRTTMs + 0.125*rttMs
		}
		if rttMs < ent.RoundMinRawRTT {
			ent.RoundMinRawRTT = rttMs
		}
		if ent.HandoverDrainActive && (txTimeMs < 0.0 || txTimeMs >= ent.HandoverDrainStartMs) {
			if rttMs < ent.HandoverDrainMinRTT {
				ent.HandoverDrainMinRTT = rttMs
			}
			if rttMs > ent.HandoverDrainMaxRTT {
				ent.HandoverDrainMaxRTT = rttMs
			}
		}
	}

	qInst := 0.0
	if !math.IsNaN(effOWD) {
		ent.HasRxTS = true
		minRO := ent.MinOWDWin.Update(effOWD, nowMs, -1.0)
		qInst = math.Max(0.0, effOWD-minRO)
		ent.OWDTracker.OnSample(nowMs, effOWD)
		if effOWD < ent.RoundMinRawOWD {
			ent.RoundMinRawOWD = effOWD
		}
		if ent.HandoverDrainActive && (txTimeMs < 0.0 || txTimeMs >= ent.HandoverDrainStartMs) &&
			effOWD < ent.HandoverDrainMinOWD {
			ent.HandoverDrainMinOWD = effOWD
		}
		if rttMs > 0.1 && ent.MinRTTWin.HasVal() {
			revQ := math.Max(0.0, (rttMs-ent.MinRTTWin.Value(rttMs))-qInst)
			ent.RevQMs = 0.75*(ent.RevQMs*dec) + 0.25*revQ
		}
	} else {
		minR := ent.SRTTMs
		if ent.MinRTTWin.HasVal() {
			minR = ent.MinRTTWin.Value(ent.SRTTMs)
		}
		qInst = math.Max(0.0, ent.LatestRTTMs-minR)
		ent.OWDTracker.OnSample(nowMs, ent.LatestRTTMs)
	}

	// Plane B: Complete 2.5-RTT handover drain probe
	if ent.HandoverDrainActive && nowMs >= ent.HandoverDrainUntil {
		oldM := ent.HandoverOldMinRTT
		dRTT := 0.0
		if !math.IsInf(ent.HandoverDrainMinRTT, 0) {
			dRTT = ent.HandoverDrainMinRTT - oldM
		}
		drainSpread := 1e9
		if !math.IsInf(ent.HandoverDrainMinRTT, 0) && ent.HandoverDrainMaxRTT > 0.0 {
			drainSpread = ent.HandoverDrainMaxRTT - ent.HandoverDrainMinRTT
		}
		revShifted := true
		if ent.HasRxTS && ent.HasHandoverOldOWD && !math.IsInf(ent.HandoverDrainMinOWD, 0) {
			dOWD := ent.HandoverDrainMinOWD - ent.HandoverOldMinOWD
			dRev := dRTT - dOWD
			revShifted = dRev >= 5.0
		} else {
			revShifted = (drainSpread <= 3.0) && ((nowMs - ent.LastLossMs) >= 2000.0)
		}
		rTot := ent.RoundDelivered + ent.RoundLosses
		if rTot < 1 {
			rTot = 1
		}
		rLR := float64(ent.RoundLosses) / float64(rTot)
		if rLR <= 0.06 && ent.ECNEWMA < 0.005 && revShifted &&
			dRTT >= math.Max(8.0, 0.20*oldM) && drainSpread <= math.Max(6.0, 0.25*dRTT) {
			ent.MinRTTWin.Reset(ent.HandoverDrainMinRTT, nowMs)
			ent.D0Ms = math.Max(0.1, 0.5*ent.HandoverDrainMinRTT)
			if !math.IsInf(ent.HandoverDrainMinOWD, 0) {
				ent.MinOWDWin.Reset(ent.HandoverDrainMinOWD, nowMs)
				ent.OWDTracker.ResetBaseline(ent.HandoverDrainMinOWD, nowMs)
			} else {
				ent.OWDTracker.ResetBaseline(ent.HandoverDrainMinRTT, nowMs)
			}
			ent.QStandWin.Reset(0.0, nowMs)
			ent.QPeakWin.Reset(0.0, nowMs)
			ent.QStandMs = 0.0
			ent.QRecentMaxMs = 0.0
			ent.QEWMAms = 0.0
			ent.ShiftDetectedMs = nowMs
			qInst = 0.0
		}
		ent.LastHandoverProbeMs = nowMs
		ent.HandoverDrainActive = false
		ent.ShiftConsecRounds = 0
		ent.HasShiftPrevFloor = false
	}

	ent.QInstMs = qInst
	ent.QEWMAms = 0.75*(ent.QEWMAms*dec) + 0.25*qInst
	if qInst < ent.RoundMinQ {
		ent.RoundMinQ = qInst
	}
	if qInst > ent.RoundMaxQ {
		ent.RoundMaxQ = qInst
	}

	standSpan := math.Max(1.0, 0.5*ent.SRTTMs)
	peakSpan := math.Max(4.0, 2.0*ent.SRTTMs)
	ent.QStandMs = ent.QStandWin.Update(qInst, nowMs, standSpan)
	ent.QRecentMaxMs = ent.QPeakWin.Update(qInst, nowMs, peakSpan)
	jitS := math.Max(0.0, qInst-ent.QStandMs)
	if jitS >= ent.JitterMs {
		ent.JitterMs = 0.75*ent.JitterMs + 0.25*jitS
	} else {
		ent.JitterMs = 0.94*ent.JitterMs + 0.06*jitS
	}

	if !isShadow {
		ap := ackedPkts
		if ap < 1 {
			ap = 1
		}
		ent.RoundDelivered += int(ap)
		rxMs := math.NaN()
		if txTimeMs > 0.0 && !math.IsNaN(relOWDMs) && !math.IsInf(relOWDMs, 0) {
			rxMs = txTimeMs + relOWDMs
		}
		dMbps := ent.DelivEst.OnAckWithRx(nowMs, pktBytes, minRTTNow, ap, rxMs)
		if dMbps > 0.01 {
			ent.BWCurMbps = dMbps
			ent.BWFromData = true
			ent.BWMeasured = true
			ent.BWMbps = ent.BWMaxFilter.Update(ent.RoundID, dMbps)
			tpE := PktSerMs(math.Max(0.1, ent.BWMbps), pktBytes)
			dataCong := (ent.QStandMs > math.Max(4.0*tpE, 2.0*ent.JitterMs)) ||
				(ent.ECNEWMA > 0.01) || ((nowMs - ent.LastLossMs) < 1200.0)
			g.RecordBwObs(pinfo.PathID, nowMs, pinfo.DirEdges, ent.BWMbps, !dataCong)
		}
	}
	if effPair > 0.05 {
		bwMedNow := g.MedianBwMbps(nowMs)
		bwRefNow := g.ReferenceBwMbps(nowMs, nil)
		if ent.PairBWObs == 0 {
			ent.PairBWMbps = effPair
			ent.PairBWTs = nowMs
			ent.PairBWObs = 1
			if !ent.BWFromData && bwMedNow > 0.01 && effPair > 1.50*bwMedNow {
				// Anti-compression 2-probe min-filter (M3): confirm any dispersion spike
				// > 1.5x median (50% breakdown point) with a 2nd independent probe before certifying.
				ent.PairConfirmNeeded = true
			} else {
				ent.PairConfirmNeeded = false
				if !ent.BWFromData {
					ent.BWMbps = ent.PairBWMbps
					ent.BWMeasured = true
				}
				g.RecordBwObs(pinfo.PathID, nowMs, pinfo.DirEdges, ent.PairBWMbps, true)
			}
		} else {
			if ent.PairConfirmNeeded {
				if effPair < ent.PairBWMbps {
					ent.PairBWMbps = effPair
				}
				ent.PairConfirmNeeded = false
			} else {
				ent.PairBWMbps = 0.65*ent.PairBWMbps + 0.35*effPair
			}
			ent.PairBWTs = nowMs
			ent.PairBWObs++
			if !ent.BWFromData {
				ent.BWMbps = ent.PairBWMbps
				ent.BWMeasured = true
				if bwRefNow > 0.01 && ent.PairBWMbps >= 1.80*bwRefNow {
					g.HighBWDiscoveryFlag = true
				}
			}
			g.RecordBwObs(pinfo.PathID, nowMs, pinfo.DirEdges, ent.PairBWMbps, true)
		}
	}

	if !isShadow {
		ts := nowMs
		if txTimeMs >= 0.0 {
			ts = txTimeMs
		}
		g.getRing(pinfo.PathID).Add(ts, qInst, effECN, g.AllowECN)
	}
	g.RecordEdgeAck(pinfo, nowMs)
	return ent
}

func (g *ScaleFreeInterfaceGraph) closeRound(ent *PathStats, nowMs, minRTTNow float64) {
	if ent.BWFromData && ent.BWCurMbps > 0.01 {
		wmax := ent.BWMaxFilter.MaxVal(ent.BWCurMbps)
		if ent.QStandMs > math.Max(8.0, math.Max(2.0*ent.JitterMs, 0.25*minRTTNow)) &&
			ent.BWCurMbps < 0.80*wmax {
			ent.ConsecShrunkRounds++
			if ent.ConsecShrunkRounds >= 3 {
				ent.BWMaxFilter.DecayToward(ent.BWCurMbps, 0.40)
				ent.BWMbps = ent.BWMaxFilter.MaxVal(ent.BWCurMbps)
			}
		} else {
			ent.ConsecShrunkRounds = 0
		}
	}

	rmq := ent.RoundMinQ
	totR := ent.RoundDelivered + ent.RoundLosses
	if totR < 1 {
		totR = 1
	}
	lossR := float64(ent.RoundLosses) / float64(totR)
	jumpThresh := math.Max(10.0, 0.25*minRTTNow)
	spread := 1e9
	if !math.IsInf(rmq, 0) {
		spread = math.Max(0.0, ent.RoundMaxQ-rmq)
	}
	rxRevShiftedR := true
	if ent.HasRxTS && ent.MinOWDWin.HasVal() &&
		!math.IsInf(ent.RoundMinRawRTT, 0) && !math.IsInf(ent.RoundMinRawOWD, 0) {
		dRTTR := ent.RoundMinRawRTT - minRTTNow
		dOWDR := ent.RoundMinRawOWD - ent.MinOWDWin.Value(0.0)
		rxRevShiftedR = (dRTTR - dOWDR) >= 5.0
	}
	if g.EnableP2Handover && !ent.HandoverDrainActive && rxRevShiftedR && !math.IsInf(rmq, 0) &&
		rmq >= jumpThresh && spread <= math.Max(4.0, 0.20*rmq) && lossR < 0.08 &&
		ent.RoundECN == 0 && ent.ECNEWMA < 0.005 {
		if !ent.HasShiftPrevFloor || math.Abs(rmq-ent.ShiftPrevFloor) <= math.Max(4.0, 0.20*rmq) {
			ent.ShiftConsecRounds++
			if ent.HasShiftPrevFloor {
				ent.ShiftPrevFloor = 0.5*ent.ShiftPrevFloor + 0.5*rmq
			} else {
				ent.ShiftPrevFloor = rmq
			}
			ent.HasShiftPrevFloor = true
		} else {
			ent.ShiftConsecRounds = 1
			ent.ShiftPrevFloor = rmq
			ent.HasShiftPrevFloor = true
		}
		if ent.ShiftConsecRounds >= 3 && (nowMs-ent.ShiftDetectedMs) >= 3000.0 &&
			(nowMs-ent.LastHandoverProbeMs) >= 4000.0 {
			ent.HandoverDrainActive = true
			ent.HandoverDrainStartMs = nowMs
			ent.HandoverDrainUntil = nowMs + math.Max(60.0, 2.5*ent.SRTTMs)
			ent.HandoverDrainMinRTT = math.Inf(1)
			ent.HandoverDrainMaxRTT = 0.0
			ent.HandoverDrainMinOWD = math.Inf(1)
			ent.HandoverOldMinRTT = minRTTNow
			ent.HasHandoverOldOWD = ent.MinOWDWin.HasVal()
			if ent.HasHandoverOldOWD {
				ent.HandoverOldMinOWD = ent.MinOWDWin.Value(0.0)
			} else {
				ent.HandoverOldMinOWD = 0.0
			}
		}
	} else if !ent.HandoverDrainActive {
		ent.ShiftConsecRounds = 0
		ent.HasShiftPrevFloor = false
	}

	ent.RoundID++
	ent.RoundStartMs = nowMs
	ent.RoundMinQ = math.Inf(1)
	ent.RoundMaxQ = 0.0
	ent.RoundMinRawRTT = math.Inf(1)
	ent.RoundMinRawOWD = math.Inf(1)
	ent.RoundDelivered = 0
	ent.RoundLosses = 0
	ent.RoundECN = 0
}

// EstimateMemoryBytes returns an upper-bound estimate of graph memory usage in bytes.
func (g *ScaleFreeInterfaceGraph) EstimateMemoryBytes() int {
	sz := 512
	sz += len(g.EdgeBeliefs) * 128
	for _, ps := range g.PathStats {
		sz += 512 + ps.DelivEst.MemBytes() + ps.BWMaxFilter.MemBytes() + len(ps.OWDTracker.BlockHist)*16
	}
	for _, r := range g.LockInRings {
		sz += 64 + r.MemBytes()
	}
	sz += len(g.PairSBD) * 512
	sz += len(g.BWObsByPID) * 128
	return sz
}
