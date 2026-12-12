package v3core

import (
	"math"
	"sort"
)

// ---------------------------------------------------------------------------
// 5. Host-Wide Scale-Free Interface Graph & Causal Telemetry State
// ---------------------------------------------------------------------------

// EdgeBelief stores per-directed-edge Diagonal-Kalman beliefs and bandwidth bounds.
type EdgeBelief struct {
	D0Ms        float64
	QMs         float64
	ZMs         float64
	BWLower     float64
	BWLowerTs   float64
	Obs         float64
	ProbeCnt    int
	LastTs      float64
	LastProbeMs float64
	LastAckedMs float64
}

func newEdgeBelief() *EdgeBelief {
	return &EdgeBelief{
		D0Ms:        10.0,
		BWLowerTs:   -1e9,
		LastTs:      -1e9,
		LastProbeMs: -1e9,
		LastAckedMs: -1e9,
	}
}

// QuarantineEntry stores exponential flap hold-down state for an undirected SCION edge.
type QuarantineEntry struct {
	ExpiryMs   float64
	Flaps      int
	LastFailMs float64
}

// PathStats stores per-path scale-free telemetry, delivery rate, and LeoCC handover state.
type PathStats struct {
	D0Ms        float64
	MinRttWin   SlidingMin
	MinOwdWin   SlidingMin
	SRTTMs      float64
	RTTVarMs    float64
	LatestRTTMs float64
	QInstMs     float64
	QEWMAMs     float64
	QStandWin   SlidingMin
	QPeakWin    SlidingMax
	QStandMs    float64
	QRecentMax  float64
	JitterMs    float64
	RevQMs      float64
	LossEWMA    float64
	ECNEWMA     float64
	LastAckECN  bool
	HasRxTS     bool
	HasECNObs   bool

	DelivEst           TimeBucketDeliveryEstimator
	BWMaxFilter        WindowedMaxRate
	PairBWMbps         float64
	PairBWTs           float64
	BWMbps             float64
	BWCurMbps          float64
	BWMeasured         bool
	BWFromData         bool
	CwndCappedFlag     bool
	ConsecShrunkRounds int

	RoundID         int
	RoundStartMs    float64
	RoundMinQ       float64
	RoundMaxQ       float64
	RoundMinRawRTT  float64
	RoundMinRawOWD  float64
	RoundDelivered  int
	RoundLosses     int
	RoundECN        int
	RoundLossEWMA   float64

	LossLoEWMA     float64
	LossLoTs       float64
	LastRoundLossR float64

	ShiftConsecRounds int
	HasShiftPrevFloor bool
	ShiftPrevFloor    float64
	LeoccDrainActive  bool
	LeoccDrainUntilMs float64
	LeoccDrainMinRTT  float64
	LeoccDrainMaxRTT  float64
	LeoccDrainMinOWD  float64
	LeoccOldMinRTT    float64
	LeoccOldMinOWD    float64
	HasLeoccOldOWD    bool
	ShiftDetectedMs   float64
	LastLeoccProbeMs  float64

	Obs          int
	LastTs       float64
	LastAckMs    float64
	LastLossMs   float64
	LastProbeMs  float64
	FailedProbes int
	Verified     bool
}

func newPathStats(priorD0 float64) *PathStats {
	d0 := math.Max(1.0, priorD0)
	inf := math.Inf(1)
	return &PathStats{
		D0Ms:              d0,
		MinRttWin:         NewSlidingMin(10000.0),
		MinOwdWin:         NewSlidingMin(10000.0),
		SRTTMs:            2.0 * d0,
		RTTVarMs:          0.2 * d0,
		LatestRTTMs:       2.0 * d0,
		QStandWin:         NewSlidingMin(math.Max(15.0, d0)),
		QPeakWin:          NewSlidingMax(math.Max(15.0, d0)),
		JitterMs:          0.5,
		DelivEst:          NewTimeBucketDeliveryEstimator(),
		BWMaxFilter:       NewWindowedMaxRate(10),
		PairBWTs:          -1e9,
		RoundStartMs:      -1e9,
		RoundMinQ:         inf,
		RoundMinRawRTT:    inf,
		RoundMinRawOWD:    inf,
		LossLoTs:          -1e9,
		LeoccDrainUntilMs: -1e9,
		LeoccDrainMinRTT:  inf,
		LeoccDrainMinOWD:  inf,
		ShiftDetectedMs:   -1e9,
		LastLeoccProbeMs:  -1e9,
		LastTs:            -1e9,
		LastAckMs:         -1e9,
		LastLossMs:        -1e9,
		LastProbeMs:       -1e9,
	}
}

// LockInEpoch stores an active Walsh-Hadamard Lock-In tomography epoch.
type LockInEpoch struct {
	Stage     int
	L         int
	Eps       float64
	ChipMs    float64
	StartMs   float64
	EndMs     float64
	DrainMs   float64
	Paths     []int
	Codes     map[int][]int
	NullCodes [][]int
	EBridge   map[ScionEdge]struct{}
}

// SbdCacheEntry caches a pairwise shared-bottleneck classification.
type SbdCacheEntry struct {
	Status   int // 0=ambig, 1=shared, -1=disjoint
	ExpiryMs float64
}

// BwObsEntry records one clean uncompressed packet-pair observation for unit propagation.
type BwObsEntry struct {
	TsMs  float64
	Edges []ScionEdge
	PBW   float64
}

// EdgeUpperEntry tracks a TTL-bounded narrow-bottleneck upper bound for a directed edge.
type EdgeUpperEntry struct {
	UBMbps float64
	TsMs   float64
}

// ZHistSample records one symmetric Z-score observation for Stouffer aggregation.
type ZHistSample struct {
	TsMs float64
	ZSym float64
}

// PotentialResult holds PredictPotential outputs.
type PotentialResult struct {
	Pot    float64
	LCB    float64
	Uncert float64
}

// ScaleFreeInterfaceGraph holds host-wide shared SCION interface beliefs,
// causal Lock-In SBD caches, and zero-trust quarantine state.
type ScaleFreeInterfaceGraph struct {
	AllowRxTS     bool
	AllowECN      bool
	AllowPeerCoop bool
	RNG           SplitMix64

	EdgeBeliefs      map[ScionEdge]*EdgeBelief
	PathStats        map[int]*PathStats
	QuarantinedEdges map[ScionEdge]QuarantineEntry
	SBLEdges         map[ScionEdge]float64
	LatentPairs      map[PathPairKey]float64
	SBDCache         map[PathPairKey]SbdCacheEntry
	LockInRings      map[int]*LockInBucketRing
	LockInZHist      map[PathPairKey][]ZHistSample

	HasActiveLockIn     bool
	ActiveLockIn        LockInEpoch
	NextLockInAllowedMs float64
	LastLockInStepMs    float64
	LockInEpochsRun     int
	LockInConfirmed     int
	LockInSBLDetections int
	FirstSBDConfirmMs   float64

	BWObsLog       []BwObsEntry
	EdgeUpperBW    map[ScionEdge]EdgeUpperEntry
	EdgeNarrowProb map[ScionEdge]float64
	RevBadUntil    map[int]float64

	DstShadowProbesSent map[uint32]int
	ShadowProbesSent    int
	LastShadowProbeMs   float64
	NextProbeAllowedMs  float64
	IOProbeCnt          map[EdgePairKey]int
}

// NewScaleFreeInterfaceGraph constructs a host-wide SCION interface belief graph.
func NewScaleFreeInterfaceGraph(seed uint32, rxTS, ecn, coop bool) *ScaleFreeInterfaceGraph {
	return &ScaleFreeInterfaceGraph{
		AllowRxTS:           rxTS,
		AllowECN:            ecn,
		AllowPeerCoop:       coop,
		RNG:                 NewSplitMix64(uint64(seed)),
		EdgeBeliefs:         make(map[ScionEdge]*EdgeBelief, 64),
		PathStats:           make(map[int]*PathStats, 64),
		QuarantinedEdges:    make(map[ScionEdge]QuarantineEntry, 16),
		SBLEdges:            make(map[ScionEdge]float64, 16),
		LatentPairs:         make(map[PathPairKey]float64, 16),
		SBDCache:            make(map[PathPairKey]SbdCacheEntry, 32),
		LockInRings:         make(map[int]*LockInBucketRing, 16),
		LockInZHist:         make(map[PathPairKey][]ZHistSample, 16),
		LastLockInStepMs:    -1e9,
		FirstSBDConfirmMs:   -1.0,
		BWObsLog:            make([]BwObsEntry, 0, 96),
		EdgeUpperBW:         make(map[ScionEdge]EdgeUpperEntry, 32),
		EdgeNarrowProb:      make(map[ScionEdge]float64, 32),
		RevBadUntil:         make(map[int]float64, 8),
		DstShadowProbesSent: make(map[uint32]int, 8),
		LastShadowProbeMs:   -1e9,
		IOProbeCnt:          make(map[EdgePairKey]int, 32),
	}
}

// GetEdge retrieves or initializes the EdgeBelief for directed edge e.
func (g *ScaleFreeInterfaceGraph) GetEdge(e ScionEdge) *EdgeBelief {
	if eb, ok := g.EdgeBeliefs[e]; ok {
		return eb
	}
	eb := newEdgeBelief()
	g.EdgeBeliefs[e] = eb
	return eb
}

// GetPath retrieves or initializes PathStats for pid.
func (g *ScaleFreeInterfaceGraph) GetPath(pid int, priorD0 float64) *PathStats {
	if ps, ok := g.PathStats[pid]; ok {
		return ps
	}
	ps := newPathStats(priorD0)
	g.PathStats[pid] = ps
	return ps
}

func (g *ScaleFreeInterfaceGraph) getLockInRing(pid int) *LockInBucketRing {
	if r, ok := g.LockInRings[pid]; ok {
		return r
	}
	nr := NewLockInBucketRing(10.0, 320)
	g.LockInRings[pid] = &nr
	return &nr
}

// ReferenceBwMbps returns the scale-free reference capacity across recently measured paths.
func (g *ScaleFreeInterfaceGraph) ReferenceBwMbps(nowMs float64, candIDs []int) float64 {
	var bws []float64
	if candIDs != nil {
		capN := len(candIDs)
		if len(g.PathStats) < capN {
			capN = len(g.PathStats)
		}
		bws = make([]float64, 0, capN)
		for _, pid := range candIDs {
			if ps, ok := g.PathStats[pid]; ok && ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	} else {
		bws = make([]float64, 0, len(g.PathStats))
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

// HasBwDifferentiation reports whether measured paths exhibit >= 1.85x capacity heterogeneity.
func (g *ScaleFreeInterfaceGraph) HasBwDifferentiation(nowMs float64, candIDs []int) bool {
	var bws []float64
	if candIDs != nil {
		capN := len(candIDs)
		if len(g.PathStats) < capN {
			capN = len(g.PathStats)
		}
		bws = make([]float64, 0, capN)
		for _, pid := range candIDs {
			if ps, ok := g.PathStats[pid]; ok && ps.BWMeasured && ps.BWMbps > 0.01 && (nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	} else {
		bws = make([]float64, 0, len(g.PathStats))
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
	med := bws[len(bws)/2]
	return bws[len(bws)-1] >= 1.85*math.Max(0.01, med)
}

// IsEdgeQuarantined returns true if undirected edge ue is currently in flap hold-down.
func (g *ScaleFreeInterfaceGraph) IsEdgeQuarantined(ue ScionEdge, nowMs float64) bool {
	if len(g.QuarantinedEdges) == 0 {
		return false
	}
	q, ok := g.QuarantinedEdges[ue]
	return ok && nowMs < q.ExpiryMs
}

// IsPathQuarantined returns true if any undirected edge of p is quarantined.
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

// PathQuarantineExpiry returns the maximum quarantine expiry timestamp across p's edges.
func (g *ScaleFreeInterfaceGraph) PathQuarantineExpiry(p *ScionPathInfo, _ float64) float64 {
	exp := -1e9
	for _, ue := range p.UndirEdges {
		if q, ok := g.QuarantinedEdges[ue]; ok && q.ExpiryMs > exp {
			exp = q.ExpiryMs
		}
	}
	return exp
}

// QuarantineEdge places undirected edge ue into jittered exponential hold-down.
func (g *ScaleFreeInterfaceGraph) QuarantineEdge(ue ScionEdge, nowMs, baseHoldMs float64) {
	if baseHoldMs <= 0 {
		baseHoldMs = 5000.0
	}
	flaps := 1
	if q, ok := g.QuarantinedEdges[ue]; ok && (nowMs-q.LastFailMs) < 60000.0 {
		flaps = q.Flaps + 1
	}
	shift := flaps - 1
	if shift > 4 {
		shift = 4
	}
	hold := math.Min(60000.0, baseHoldMs*math.Pow(2.0, float64(shift))) * g.RNG.Uniform(0.8, 1.2)
	g.QuarantinedEdges[ue] = QuarantineEntry{
		ExpiryMs:   nowMs + hold,
		Flaps:      flaps,
		LastFailMs: nowMs,
	}
}

// RecordEdgeAck records a live ACK timestamp on all edges of p and clears expired quarantines.
func (g *ScaleFreeInterfaceGraph) RecordEdgeAck(p *ScionPathInfo, nowMs float64) {
	for _, de := range p.DirEdges {
		g.GetEdge(de).LastAckedMs = nowMs
	}
	for _, ue := range p.UndirEdges {
		if q, ok := g.QuarantinedEdges[ue]; ok && nowMs >= q.ExpiryMs {
			delete(g.QuarantinedEdges, ue)
		}
	}
}

// RunUnitPropagation performs 2-pass logical unit-propagation narrow-edge elimination.
func (g *ScaleFreeInterfaceGraph) RunUnitPropagation(nowMs float64) {
	drop := 0
	for drop < len(g.BWObsLog) && (nowMs-g.BWObsLog[drop].TsMs) > 12000.0 {
		drop++
	}
	if drop > 0 {
		copy(g.BWObsLog, g.BWObsLog[drop:])
		g.BWObsLog = g.BWObsLog[:len(g.BWObsLog)-drop]
	}
	bwRef := g.ReferenceBwMbps(nowMs, nil)
	if bwRef <= 0.01 || !g.HasBwDifferentiation(nowMs, nil) {
		for k := range g.EdgeNarrowProb {
			delete(g.EdgeNarrowProb, k)
		}
		return
	}
	hiThresh := 0.55 * bwRef
	elimThresh := 0.40 * bwRef

	for e, ub := range g.EdgeUpperBW {
		erase := (nowMs - ub.TsMs) > 10000.0
		if !erase {
			if eb, ok := g.EdgeBeliefs[e]; ok && (nowMs-eb.BWLowerTs) < 10000.0 &&
				eb.BWLower >= math.Max(hiThresh, 1.35*ub.UBMbps) {
				erase = true
			}
		}
		if erase {
			delete(g.EdgeUpperBW, e)
		}
	}

	var newNar map[ScionEdge]float64
	for iter := 0; iter < 2; iter++ {
		newNar = make(map[ScionEdge]float64, len(g.EdgeNarrowProb)+8)
		for _, obs := range g.BWObsLog {
			if obs.PBW >= elimThresh {
				continue
			}
			suspects := make([]ScionEdge, 0, len(obs.Edges))
			explained := false
			for _, e := range obs.Edges {
				if eb, ok := g.EdgeBeliefs[e]; ok && (nowMs-eb.BWLowerTs) < 10000.0 &&
					eb.BWLower >= math.Max(hiThresh, 1.35*obs.PBW) {
					continue
				}
				if ub, ok := g.EdgeUpperBW[e]; ok && ub.UBMbps <= 1.25*obs.PBW {
					explained = true
					break
				}
				suspects = append(suspects, e)
			}
			if explained || len(suspects) == 0 {
				continue
			}
			if len(suspects) == 1 {
				s0 := suspects[0]
				if ub, ok := g.EdgeUpperBW[s0]; !ok || obs.PBW < ub.UBMbps {
					g.EdgeUpperBW[s0] = EdgeUpperEntry{UBMbps: obs.PBW, TsMs: nowMs}
				}
				newNar[s0] = 0.96
			} else {
				pe := 0.50 / float64(len(suspects))
				for _, se := range suspects {
					cur, ok := newNar[se]
					if !ok {
						cur = 0.08
					}
					newNar[se] = math.Min(0.85, 1.0-(1.0-cur)*(1.0-pe))
				}
			}
		}
	}
	g.EdgeNarrowProb = newNar
}

// SblFraction returns the fraction of p's undirected edges currently flagged as shared bottlenecks.
func (g *ScaleFreeInterfaceGraph) SblFraction(p *ScionPathInfo, nowMs float64) float64 {
	if len(p.UndirEdges) == 0 {
		return 0.0
	}
	hits := 0
	for _, ue := range p.UndirEdges {
		if exp, ok := g.SBLEdges[ue]; ok && nowMs < exp {
			hits++
		}
	}
	return float64(hits) / float64(len(p.UndirEdges))
}

// Observe ingests one strictly causal ACK or loss observation into path and edge beliefs.
// Pass math.NaN() for relOWDMs when receiver timestamps are unavailable.
func (g *ScaleFreeInterfaceGraph) Observe(
	pinfo *ScionPathInfo,
	nowMs float64,
	isLoss bool,
	rttMs float64,
	relOWDMs float64,
	ecnMarked bool,
	pktBytes uint32,
	pairBWMbps float64,
	txTimeMs float64,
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
	nEdges := len(pinfo.DirEdges)
	if nEdges < 1 {
		nEdges = 1
	}

	if isLoss {
		ent.LossEWMA = math.Min(1.0, ent.LossEWMA*dec+0.05)
		ent.RoundLosses++
		ent.LastLossMs = nowMs
		ent.LastTs = nowMs
		ring := g.getLockInRing(pinfo.PathID)
		imp := math.Max(12.0, math.Min(40.0, 0.5*ent.SRTTMs))
		ts := nowMs
		if txTimeMs >= 0.0 {
			ts = txTimeMs
		}
		ring.Add(ts, imp)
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
	if ent.MinRttWin.HasVal() {
		minRTTNow = ent.MinRttWin.Value(ent.SRTTMs)
	}
	if ent.RoundStartMs < -1e8 {
		ent.RoundStartMs = nowMs
	} else if (nowMs - ent.RoundStartMs) >= math.Max(10.0, minRTTNow) {
		g.closeRound(ent, nowMs, minRTTNow)
	}

	if rttMs > 0.2 {
		ent.LatestRTTMs = rttMs
		minR := ent.MinRttWin.Update(rttMs, nowMs, -1.0)
		ent.D0Ms = math.Max(0.5, 0.5*minR)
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
		if ent.LeoccDrainActive {
			if rttMs < ent.LeoccDrainMinRTT {
				ent.LeoccDrainMinRTT = rttMs
			}
			if rttMs > ent.LeoccDrainMaxRTT {
				ent.LeoccDrainMaxRTT = rttMs
			}
		}
	}

	qInst := 0.0
	if !math.IsNaN(effOWD) {
		ent.HasRxTS = true
		minRO := ent.MinOwdWin.Update(effOWD, nowMs, -1.0)
		qInst = math.Max(0.0, effOWD-minRO)
		if effOWD < ent.RoundMinRawOWD {
			ent.RoundMinRawOWD = effOWD
		}
		if ent.LeoccDrainActive && effOWD < ent.LeoccDrainMinOWD {
			ent.LeoccDrainMinOWD = effOWD
		}
		rbUntil := g.RevBadUntil[pinfo.PathID]
		if rttMs > 0.2 && ent.MinRttWin.HasVal() && nowMs >= rbUntil {
			revQ := math.Max(0.0, (rttMs-ent.MinRttWin.Value(0.0))-qInst)
			ent.RevQMs = 0.75*(ent.RevQMs*dec) + 0.25*revQ
		}
	} else {
		minR := ent.SRTTMs
		if ent.MinRttWin.HasVal() {
			minR = ent.MinRttWin.Value(ent.SRTTMs)
		}
		qInst = math.Max(0.0, ent.LatestRTTMs-minR)
	}

	if ent.LeoccDrainActive && nowMs >= ent.LeoccDrainUntilMs {
		oldM := ent.LeoccOldMinRTT
		dRTT := 0.0
		if !math.IsInf(ent.LeoccDrainMinRTT, 0) && !math.IsNaN(ent.LeoccDrainMinRTT) {
			dRTT = ent.LeoccDrainMinRTT - oldM
		}
		drainSpread := 1e9
		if !math.IsInf(ent.LeoccDrainMinRTT, 0) && !math.IsNaN(ent.LeoccDrainMinRTT) && ent.LeoccDrainMaxRTT > 0.0 {
			drainSpread = ent.LeoccDrainMaxRTT - ent.LeoccDrainMinRTT
		}
		revShifted := true
		if ent.HasRxTS && ent.HasLeoccOldOWD && !math.IsInf(ent.LeoccDrainMinOWD, 0) && !math.IsNaN(ent.LeoccDrainMinOWD) {
			dOWD := ent.LeoccDrainMinOWD - ent.LeoccOldMinOWD
			dRev := dRTT - dOWD
			revShifted = (dRev >= 5.0)
		} else {
			revShifted = (drainSpread <= 3.0) &&
				(ent.LossLoEWMA >= 0.004 || (nowMs-ent.LastLossMs) >= 3000.0)
		}
		rTotInt := ent.RoundDelivered + ent.RoundLosses
		if rTotInt < 1 {
			rTotInt = 1
		}
		rLR := float64(ent.RoundLosses) / float64(rTotInt)
		lossOK := (ent.RoundLosses == 0) ||
			(rLR <= math.Max(0.005, 2.5*ent.LossLoEWMA+0.015))
		if lossOK && ent.ECNEWMA < 0.005 && revShifted &&
			dRTT >= math.Max(8.0, 0.20*oldM) && drainSpread <= math.Max(6.0, 0.25*dRTT) {
			ent.MinRttWin.Reset(ent.LeoccDrainMinRTT, nowMs)
			ent.D0Ms = math.Max(0.5, 0.5*ent.LeoccDrainMinRTT)
			if !math.IsInf(ent.LeoccDrainMinOWD, 0) && !math.IsNaN(ent.LeoccDrainMinOWD) {
				ent.MinOwdWin.Reset(ent.LeoccDrainMinOWD, nowMs)
			}
			ent.QStandWin.Reset(0.0, nowMs)
			ent.QPeakWin.Reset(0.0, nowMs)
			ent.QStandMs = 0.0
			ent.QRecentMax = 0.0
			ent.QEWMAMs = 0.0
			ent.ShiftDetectedMs = nowMs
			qInst = 0.0
		}
		ent.LastLeoccProbeMs = nowMs
		ent.LeoccDrainActive = false
		ent.ShiftConsecRounds = 0
		ent.HasShiftPrevFloor = false
	}

	ent.QInstMs = qInst
	ent.QEWMAMs = 0.75*(ent.QEWMAMs*dec) + 0.25*qInst
	if qInst < ent.RoundMinQ {
		ent.RoundMinQ = qInst
	}
	if qInst > ent.RoundMaxQ {
		ent.RoundMaxQ = qInst
	}

	standSpan := math.Max(1.0, 0.5*ent.SRTTMs)
	peakSpan := math.Max(4.0, 2.0*ent.SRTTMs)
	qStand := ent.QStandWin.Update(qInst, nowMs, standSpan)
	qPeak := ent.QPeakWin.Update(qInst, nowMs, peakSpan)
	ent.QStandMs = qStand
	ent.QRecentMax = qPeak
	jitS := math.Max(0.0, qInst-qStand)
	if jitS >= ent.JitterMs {
		ent.JitterMs = 0.75*ent.JitterMs + 0.25*jitS
	} else {
		ent.JitterMs = 0.94*ent.JitterMs + 0.06*jitS
	}

	if !isShadow && pktBytes >= 256 && ackedPkts > 0 {
		ent.RoundDelivered += int(ackedPkts)
		instMbps := ent.DelivEst.OnAck(nowMs, pktBytes, minRTTNow, ackedPkts)
		if instMbps > 0.01 {
			ent.BWMaxFilter.Update(instMbps, ent.RoundID)
			if ent.BWCurMbps > 0.0 {
				ent.BWCurMbps = 0.65*ent.BWCurMbps + 0.35*instMbps
			} else {
				ent.BWCurMbps = instMbps
			}
			wmax := ent.BWMaxFilter.MaxVal(instMbps)
			pairFresh := ent.PairBWMbps > 0.0 && (nowMs-ent.PairBWTs) < 10000.0
			congested := ent.QStandMs > math.Max(4.0, 1.5*ent.JitterMs) || ent.LossEWMA > 0.008
			if pairFresh && !congested && ent.PairBWMbps > wmax {
				ent.BWMbps = ent.PairBWMbps
			} else {
				ent.BWMbps = wmax
			}
			ent.BWMeasured = true
			ent.BWFromData = true
			for _, e := range pinfo.DirEdges {
				ee := g.GetEdge(e)
				if (nowMs-ee.BWLowerTs) > 8000.0 || wmax >= ee.BWLower {
					ee.BWLower = wmax
					ee.BWLowerTs = nowMs
				} else if congested && instMbps < 0.55*ee.BWLower {
					ee.BWLower = 0.85*ee.BWLower + 0.15*instMbps
					ee.BWLowerTs = nowMs
				}
			}
		}
	}

	if effPair > 0.05 && qInst < math.Max(4.0, 1.5*ent.JitterMs) {
		pbw := math.Min(100000.0, effPair)
		if ent.PairBWMbps <= 0.0 {
			ent.PairBWMbps = pbw
		} else {
			ent.PairBWMbps = 0.5*ent.PairBWMbps + 0.5*pbw
		}
		ent.PairBWTs = nowMs
		if !ent.BWFromData || pbw > ent.BWMbps {
			if !ent.BWMeasured {
				ent.BWMbps = pbw
			} else {
				ent.BWMbps = math.Max(ent.BWMbps, pbw)
			}
			ent.BWMeasured = true
		}
		for _, e := range pinfo.DirEdges {
			ee := g.GetEdge(e)
			if (nowMs-ee.BWLowerTs) > 8000.0 || pbw >= ee.BWLower {
				ee.BWLower = pbw
				ee.BWLowerTs = nowMs
			}
		}
		if len(g.BWObsLog) >= 96 {
			copy(g.BWObsLog, g.BWObsLog[1:])
			g.BWObsLog = g.BWObsLog[:len(g.BWObsLog)-1]
		}
		g.BWObsLog = append(g.BWObsLog, BwObsEntry{
			TsMs:  nowMs,
			Edges: append([]ScionEdge(nil), pinfo.DirEdges...),
			PBW:   pbw,
		})
		g.RunUnitPropagation(nowMs)
	}

	ring := g.getLockInRing(pinfo.PathID)
	ecnImp := 0.0
	if effECN {
		ecnImp = math.Max(8.0, math.Min(25.0, 0.35*ent.SRTTMs))
	}
	ts := nowMs
	if txTimeMs >= 0.0 {
		ts = txTimeMs
	}
	ring.Add(ts, qInst+ecnImp)

	// O(|E|) Diagonal-Kalman edge belief update
	dScale := math.Max(ent.D0Ms, 15.0)
	zImp := dScale * (math.Min(math.Max(0.0, ent.LossEWMA-0.002)/0.025, 5.0) +
		0.6*math.Min(ent.ECNEWMA/0.05, 4.0))
	sumD0, sumQ, sumZ, vSum := 0.0, 0.0, 0.0, 0.0
	var varsArr [16]float64
	var varsE []float64
	if len(pinfo.DirEdges) <= len(varsArr) {
		varsE = varsArr[:0]
	} else {
		varsE = make([]float64, 0, len(pinfo.DirEdges))
	}
	for _, e := range pinfo.DirEdges {
		ee := g.GetEdge(e)
		edt := 0.0
		edec := 0.0
		ve := 1.0
		if ee.LastTs > -1e8 {
			edt = math.Max(0.0, nowMs-ee.LastTs)
			edec = math.Exp(-edt / 6000.0)
			ve = 1.0 / (ee.Obs*math.Exp(-edt/30000.0) + 1.0)
		}
		sumD0 += ee.D0Ms
		sumQ += ee.QMs * edec
		sumZ += ee.ZMs * edec
		varsE = append(varsE, ve)
		vSum += ve
	}
	vSum = math.Max(vSum, 1e-6)
	kScale := vSum / (vSum + 0.25)
	for i, e := range pinfo.DirEdges {
		ee := g.GetEdge(e)
		wE := kScale * (varsE[i] / vSum)
		edt := 0.0
		if ee.LastTs > -1e8 {
			edt = math.Max(0.0, nowMs-ee.LastTs)
		}
		edec := 1.0
		if edt > 0.0 {
			edec = math.Exp(-edt / 6000.0)
		}
		ee.D0Ms = math.Max(0.5, ee.D0Ms+wE*(ent.D0Ms-sumD0))
		ee.QMs = math.Max(0.0, ee.QMs*edec+wE*(ent.QEWMAMs-sumQ))
		ee.ZMs = math.Max(0.0, ee.ZMs*edec+wE*(zImp-sumZ))
		if edt > 0.0 {
			ee.Obs = ee.Obs*math.Exp(-edt/30000.0) + (1.0 / float64(nEdges))
		} else {
			ee.Obs += 1.0 / float64(nEdges)
		}
		ee.LastTs = nowMs
	}

	g.RecordEdgeAck(pinfo, nowMs)
	return ent
}

// PredictPotential predicts path cost potential, lower confidence bound, and uncertainty.
func (g *ScaleFreeInterfaceGraph) PredictPotential(
	pinfo *ScionPathInfo,
	nowMs float64,
	profile TrafficProfile,
	priorD0 float64,
	bwRef float64,
	hasDiff bool,
) PotentialResult {
	sblF := g.SblFraction(pinfo, nowMs)
	sumD0, sumQ, sumZ, varSum := 0.0, 0.0, 0.0, 0.0
	nE := len(pinfo.DirEdges)
	if nE < 1 {
		nE = 1
	}
	for _, e := range pinfo.DirEdges {
		ee, ok := g.EdgeBeliefs[e]
		if !ok || ee.LastTs < -1e8 {
			sumD0 += math.Max(4.0, priorD0/float64(nE))
			varSum += 1.0
		} else {
			edt := math.Max(0.0, nowMs-ee.LastTs)
			edec := math.Exp(-edt / 6000.0)
			sumD0 += ee.D0Ms
			sumQ += ee.QMs * edec
			sumZ += ee.ZMs * edec
			varSum += 1.0 / (ee.Obs*math.Exp(-edt/30000.0) + 1.0)
		}
	}
	uncert := math.Sqrt(varSum)
	graphPot := profile.WDelay*sumD0 + 3.0*sumQ + sumZ + 60.0*sblF

	bwPen := func(bwVal, dRef float64) float64 {
		if !hasDiff || bwRef <= 0.01 || bwVal <= 0.0 || profile.WDelay >= 2.8 {
			return 0.0
		}
		if bwVal >= 0.85*bwRef {
			return 0.0
		}
		ratio := math.Min(8.0, bwRef/math.Max(0.01, bwVal))
		return 1.8 * math.Max(dRef, 15.0) * (ratio - 1.0)
	}

	pe, ok := g.PathStats[pinfo.PathID]
	if ok && pe.Verified && (nowMs-pe.LastTs) < 15000.0 {
		dt := math.Max(0.0, nowMs-pe.LastTs)
		dec := math.Exp(-dt / 6000.0)
		dSc := math.Max(pe.D0Ms, 15.0)
		zDir := dSc * (math.Min(math.Max(0.0, pe.LossEWMA*dec-0.002)/0.025, 5.0) +
			0.6*math.Min((pe.ECNEWMA*dec)/0.05, 4.0) + 2.5*sblF)
		jitPen := profile.WJitter * pe.JitterMs
		dirPot := profile.WDelay*pe.D0Ms + 3.0*(pe.QEWMAMs*dec) + jitPen + zDir
		alphaDir := math.Min(1.0, float64(pe.Obs)/(float64(pe.Obs)+2.0))
		pot := alphaDir*dirPot + (1.0-alphaDir)*graphPot
		if pe.BWMeasured {
			pot += bwPen(pe.BWMbps, pe.D0Ms)
		} else if g.AllowPeerCoop && hasDiff && (pe.Obs <= 12 || (nowMs-pe.LastAckMs) > 1500.0) {
			pot += bwPen(0.35*bwRef, pe.D0Ms)
		}
		ageS := math.Max(0.0, (nowMs-math.Max(pe.LastAckMs, pe.LastProbeMs))/1000.0)
		lcb := pot - 16.0*uncert*(0.25+0.75*math.Min(1.0, ageS/4.0))
		return PotentialResult{Pot: pot, LCB: lcb, Uncert: uncert}
	}

	failPen := 0.0
	if ok && pe.FailedProbes > 0 {
		failPen = 500.0 * float64(pe.FailedProbes)
	}
	return PotentialResult{
		Pot:    graphPot + failPen,
		LCB:    graphPot + failPen - 16.0*uncert,
		Uncert: uncert,
	}
}

// EstimateMemoryBytes returns an estimate of total graph memory footprint in bytes.
func (g *ScaleFreeInterfaceGraph) EstimateMemoryBytes() int {
	sz := 256
	sz += len(g.EdgeBeliefs) * (16 + 88 + 32)
	for _, ps := range g.PathStats {
		sz += 8 + 384 + ps.DelivEst.MemBytes() + ps.BWMaxFilter.MemBytes() + 32
	}
	for _, r := range g.LockInRings {
		sz += 8 + r.MemBytes() + 32
	}
	sz += len(g.QuarantinedEdges) * (16 + 24 + 32)
	sz += len(g.SBLEdges) * (16 + 8 + 32)
	sz += len(g.LatentPairs) * (16 + 8 + 32)
	sz += len(g.SBDCache) * (16 + 16 + 32)
	for _, zh := range g.LockInZHist {
		sz += 16 + len(zh)*16 + 32
	}
	for _, bo := range g.BWObsLog {
		sz += 32 + cap(bo.Edges)*16
	}
	sz += len(g.EdgeUpperBW) * (16 + 16 + 32)
	sz += len(g.EdgeNarrowProb) * (16 + 8 + 32)
	sz += len(g.RevBadUntil) * (8 + 8 + 32)
	sz += len(g.DstShadowProbesSent) * (8 + 8 + 32)
	sz += len(g.IOProbeCnt) * (32 + 8 + 48)
	return sz
}

func (g *ScaleFreeInterfaceGraph) closeRound(ent *PathStats, nowMs, minRTTNow float64) {
	if ent.BWFromData && ent.BWCurMbps > 0.01 && !ent.CwndCappedFlag {
		wmax := ent.BWMaxFilter.MaxVal(ent.BWCurMbps)
		if ent.QStandMs > math.Max(8.0, math.Max(2.0*ent.JitterMs, 0.25*minRTTNow)) &&
			ent.BWCurMbps < 0.80*wmax {
			ent.ConsecShrunkRounds++
			if ent.ConsecShrunkRounds >= 3 {
				ent.BWMaxFilter.DecayToward(ent.BWCurMbps, 0.40)
				ent.BWMbps = ent.BWMaxFilter.MaxVal(ent.BWCurMbps)
				if ent.PairBWMbps > 0.0 {
					ent.PairBWMbps = math.Min(ent.PairBWMbps, ent.BWMbps)
				}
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
	if totR >= 4 {
		ent.RoundLossEWMA = 0.60*ent.RoundLossEWMA + 0.40*lossR
	}
	jumpThresh := math.Max(10.0, 0.25*minRTTNow)
	spread := 1e9
	if !math.IsInf(rmq, 0) && !math.IsNaN(rmq) {
		spread = math.Max(0.0, ent.RoundMaxQ-rmq)
	}
	rxRevShiftedR := true
	if ent.HasRxTS && ent.MinOwdWin.HasVal() &&
		!math.IsInf(ent.RoundMinRawRTT, 0) && !math.IsNaN(ent.RoundMinRawRTT) &&
		!math.IsInf(ent.RoundMinRawOWD, 0) && !math.IsNaN(ent.RoundMinRawOWD) {
		dRTTR := ent.RoundMinRawRTT - minRTTNow
		dOWDR := ent.RoundMinRawOWD - ent.MinOwdWin.Value(0.0)
		rxRevShiftedR = (dRTTR - dOWDR) >= 5.0
	}
	if !ent.LeoccDrainActive && rxRevShiftedR && !math.IsInf(rmq, 0) && !math.IsNaN(rmq) &&
		rmq >= jumpThresh && spread <= math.Max(4.0, 0.20*rmq) &&
		lossR < 0.08 && ent.RoundECN == 0 && ent.ECNEWMA < 0.005 {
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
			(nowMs-ent.LastLeoccProbeMs) >= 4000.0 {
			ent.LeoccDrainActive = true
			ent.LeoccDrainUntilMs = nowMs + math.Max(40.0, 1.5*ent.SRTTMs)
			ent.LeoccDrainMinRTT = math.Inf(1)
			ent.LeoccDrainMaxRTT = 0.0
			ent.LeoccDrainMinOWD = math.Inf(1)
			ent.LeoccOldMinRTT = minRTTNow
			ent.HasLeoccOldOWD = ent.MinOwdWin.HasVal()
			if ent.HasLeoccOldOWD {
				ent.LeoccOldMinOWD = ent.MinOwdWin.Value(0.0)
			} else {
				ent.LeoccOldMinOWD = 0.0
			}
		}
	} else if !ent.LeoccDrainActive {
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
