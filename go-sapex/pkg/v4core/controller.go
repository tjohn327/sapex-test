package v4core

import (
	"math"
	"sort"
)

// ---------------------------------------------------------------------------
// 7. Unified 4-Plane SAPEX-NG v4.0 Controller (Precedence: A > B > C > D)
// ---------------------------------------------------------------------------

// OraclePathTruth stores optional ground-truth (BW, RTT) strictly for Oracle baseline evaluation.
type OraclePathTruth struct {
	BWMbps float64
	RTTMs  float64
}

// SapexV4Controller implements the complete 4-Plane SAPEX-NG v4.0 controller.
type SapexV4Controller struct {
	Cfg   ControllerConfig
	Graph *ScaleFreeInterfaceGraph

	PathCatalog     map[int]*ScionPathInfo
	AllCandidateIDs []int
	StratifiedIDs   []int
	CachedAllEdges  []ScionEdge
	CachedEBridge   map[ScionEdge]struct{}
	StratifiedValid bool

	WorkingSet   []int
	AnchorID     int
	Weights      map[int]float64
	Rates        map[int]float64
	CCState      map[int]*SubflowCcState
	Clusters     map[int]*ClusterCcState
	PIDToCluster map[int]int
	EBridge      map[ScionEdge]struct{}

	// Strictly unused unless Cfg.SbdAlgo == SbdOracle / Cfg.UseOraclePath == true
	OracleSharedPairs map[PathPairKey]struct{}
	OraclePathTruth   map[int]OraclePathTruth

	LastCurateMs       float64
	LastWfMs           float64
	NCands             int
	CBScale            float64
	CBOverloadSinceMs  float64
	CBLastStepMs       float64

	H16 [][]int
	W16 []int // 11 trend-orthogonal Walsh rows (popcount >= 2)
}

// NewSapexV4Controller constructs a SAPEX-NG v4.0 controller with the given configuration.
func NewSapexV4Controller(c ControllerConfig) *SapexV4Controller {
	g := NewScaleFreeInterfaceGraph(c.Seed, c.AllowRxTS, c.AllowECN, c.AllowPeerCoop)
	g.EnableP2Handover = c.RK.EnableP2Handover
	g.EnableEdgeExon = c.RK.EnableEdgeExon
	return &SapexV4Controller{
		Cfg:               c,
		Graph:             g,
		PathCatalog:       make(map[int]*ScionPathInfo),
		CachedEBridge:     make(map[ScionEdge]struct{}),
		AnchorID:          -1,
		Weights:           make(map[int]float64),
		Rates:             make(map[int]float64),
		CCState:           make(map[int]*SubflowCcState),
		Clusters:          make(map[int]*ClusterCcState),
		PIDToCluster:      make(map[int]int),
		EBridge:           make(map[ScionEdge]struct{}),
		OracleSharedPairs: make(map[PathPairKey]struct{}),
		OraclePathTruth:   make(map[int]OraclePathTruth),
		LastCurateMs:      -1e9,
		LastWfMs:          -1e9,
		NCands:            1,
		CBScale:           1.0,
		CBOverloadSinceMs: -1.0,
		CBLastStepMs:      -1e9,
		H16:               SylvesterHadamard(16),
		W16:               TrendOrthogonalIndices(16),
	}
}

// SetPaths replaces the SCION candidate path catalog and refreshes cached universal bridges.
func (c *SapexV4Controller) SetPaths(paths []ScionPathInfo) {
	clear(c.PathCatalog)
	c.AllCandidateIDs = c.AllCandidateIDs[:0]
	edgeSet := make(map[ScionEdge]struct{})
	c.CachedAllEdges = c.CachedAllEdges[:0]
	for i := range paths {
		p := paths[i]
		p.Finalize()
		for _, de := range p.DirEdges {
			if _, ok := edgeSet[de]; !ok {
				edgeSet[de] = struct{}{}
				c.CachedAllEdges = append(c.CachedAllEdges, de)
			}
		}
		c.AllCandidateIDs = append(c.AllCandidateIDs, p.PathID)
		pc := p
		c.PathCatalog[p.PathID] = &pc
	}

	clear(c.CachedEBridge)
	if len(c.AllCandidateIDs) > 0 {
		for _, ue := range c.PathCatalog[c.AllCandidateIDs[0]].UndirEdges {
			c.CachedEBridge[ue] = struct{}{}
		}
		for i := 1; i < len(c.AllCandidateIDs) && len(c.CachedEBridge) > 0; i++ {
			nxt := make(map[ScionEdge]struct{})
			for _, ue := range c.PathCatalog[c.AllCandidateIDs[i]].UndirEdges {
				if _, ok := c.CachedEBridge[ue]; ok {
					nxt[ue] = struct{}{}
				}
			}
			c.CachedEBridge = nxt
		}
	}
	c.EBridge = make(map[ScionEdge]struct{}, len(c.CachedEBridge))
	for ue := range c.CachedEBridge {
		c.EBridge[ue] = struct{}{}
	}
	c.StratifiedValid = false
	c.NCands = len(c.AllCandidateIDs)

	pruned := make([]int, 0, len(c.WorkingSet))
	for _, wp := range c.WorkingSet {
		if _, ok := c.PathCatalog[wp]; ok {
			pruned = append(pruned, wp)
		}
	}
	c.WorkingSet = pruned
	if _, ok := c.PathCatalog[c.AnchorID]; !ok {
		if len(c.WorkingSet) > 0 {
			c.AnchorID = c.WorkingSet[0]
		} else {
			c.AnchorID = -1
		}
	}
	for pid := range c.Weights {
		if _, ok := c.PathCatalog[pid]; !ok {
			delete(c.Weights, pid)
		}
	}
	for pid := range c.Rates {
		if _, ok := c.PathCatalog[pid]; !ok {
			delete(c.Rates, pid)
		}
	}
	if c.Graph.HasActiveLockIn {
		for _, lp := range c.Graph.ActiveLockIn.Paths {
			if _, ok := c.PathCatalog[lp]; !ok {
				c.Graph.HasActiveLockIn = false
				break
			}
		}
	}
}

// PriorD0 returns a soft cold-start OWD prior in ms (zero topology oracle).
func (c *SapexV4Controller) PriorD0(p *ScionPathInfo) float64 {
	if p.StaticLatencyMs > 0.0 {
		return math.Max(0.5, p.StaticLatencyMs)
	}
	hops := len(p.DirEdges)
	if hops < 1 {
		hops = 1
	}
	return math.Max(5.0, 8.0*float64(hops))
}

// ResolveProfile selects the active TrafficProfile (explicit or automatic BDP-based inference).
func (c *SapexV4Controller) ResolveProfile(isCBR, hasDeadline bool, remPkts, sentPkts uint64, pktBytes uint32) TrafficProfile {
	if c.Cfg.TrafficClass != TrafficAuto {
		return GetTrafficProfile(c.Cfg.TrafficClass)
	}
	if isCBR {
		return GetTrafficProfile(TrafficConstantRate)
	}
	if hasDeadline {
		return GetTrafficProfile(TrafficRealtimeMedia)
	}
	bdpEst := 60.0
	if c.AnchorID >= 0 {
		if ps, ok := c.Graph.PathStats[c.AnchorID]; ok && ps.BWMeasured {
			rttE := ps.SRTTMs
			if ps.MinRTTWin.HasVal() {
				rttE = ps.MinRTTWin.Value(ps.SRTTMs)
			}
			pb := float64(pktBytes)
			if pb < 1.0 {
				pb = 1.0
			}
			bdpEst = math.Max(20.0, (ps.BWMbps*125.0*rttE)/pb)
		}
	}
	if remPkts > 0 && remPkts <= uint64(math.Max(80.0, 1.5*bdpEst)) && sentPkts < uint64(2.0*bdpEst) {
		return GetTrafficProfile(TrafficInteractive)
	}
	return GetTrafficProfile(TrafficBulk)
}

// GetPacingModFactor returns the active pacing multiplier under strict Plane B > Plane C precedence.
func (c *SapexV4Controller) GetPacingModFactor(pid int, nowMs float64) float64 {
	if ps, ok := c.Graph.PathStats[pid]; ok && ps.HandoverDrainActive {
		return 0.60 // Plane B preempts everything below
	}
	if ce, ok := c.CCState[pid]; ok && ce.P3Guard.ProbeActive {
		return ce.P3Guard.PacingFactor()
	}
	if !c.Graph.HasActiveLockIn {
		return 1.0
	}
	ep := &c.Graph.ActiveLockIn
	if nowMs < ep.StartMs || nowMs >= ep.EndMs {
		return 1.0
	}
	row, ok := ep.AssignedRow[pid]
	if !ok {
		return 1.0
	}
	n := int((nowMs - ep.StartMs) / ep.ChipMs)
	if n < 0 || n >= ep.L {
		return 1.0
	}
	chip := ep.AssignedSign[pid] * float64(c.H16[row][n])
	return 1.0 + ep.Eps*chip
}

// ChooseCleanReturnPath selects a lower-reverse-queue return path for ACKs when reverse congestion is detected.
func (c *SapexV4Controller) ChooseCleanReturnPath(fwdPID int, nowMs float64) int {
	if !c.Cfg.AllowRxTS || len(c.WorkingSet) <= 1 {
		return fwdPID
	}
	psF, ok := c.Graph.PathStats[fwdPID]
	if !ok || psF.RevQMs < 12.0 {
		return fwdPID
	}
	bestP := fwdPID
	bestRQ := psF.RevQMs
	for _, wp := range c.WorkingSet {
		pi := c.PathCatalog[wp]
		if pi == nil || nowMs >= pi.ExpiryMs || c.Graph.IsPathQuarantined(pi, nowMs) {
			continue
		}
		if ps, ok := c.Graph.PathStats[wp]; ok && ps.Verified && ps.RevQMs+4.0 < bestRQ {
			bestRQ = ps.RevQMs
			bestP = wp
		}
	}
	return bestP
}

// GetCbrRateScale implements the RFC 8084 circuit-breaker rate scale for C5 Constant-Rate flows.
func (c *SapexV4Controller) GetCbrRateScale(nowMs float64, isCBR, hasDeadline bool) float64 {
	if !isCBR || hasDeadline {
		return 1.0
	}
	if (nowMs - c.CBLastStepMs) < 250.0 {
		return c.CBScale
	}
	c.CBLastStepMs = nowMs
	wLoss, wSum := 0.0, 0.0
	for pid, w := range c.Weights {
		if ps, ok := c.Graph.PathStats[pid]; ok && ps.Verified {
			wLoss += w * ps.LossEWMA
			wSum += w
		}
	}
	avgLoss := 0.0
	if wSum > 0.0 {
		avgLoss = wLoss / wSum
	}
	if avgLoss >= 0.05 {
		if c.CBOverloadSinceMs < 0.0 {
			c.CBOverloadSinceMs = nowMs
		}
		if (nowMs - c.CBOverloadSinceMs) >= 500.0 {
			c.CBScale = math.Max(0.25, c.CBScale*0.85)
		}
	} else if avgLoss < 0.015 {
		c.CBOverloadSinceMs = -1.0
		c.CBScale = math.Min(1.0, c.CBScale+0.04)
	}
	return c.CBScale
}

// OnScmpInterfaceDown handles optional advisory SCMP down notifications (ignored under zero-trust default).
func (c *SapexV4Controller) OnScmpInterfaceDown(ue ScionEdge, nowMs float64) {
	if !c.Cfg.EnableSCMP {
		return
	}
	c.Graph.QuarantineEdge(UndirectedEdge(ue), nowMs, 5000.0)
	c.LastCurateMs = -1e9
}

// EnsureCcState initializes SubflowCcState for pid if absent.
func (c *SapexV4Controller) EnsureCcState(pid int, sf SubflowRuntime) {
	if _, ok := c.CCState[pid]; ok {
		return
	}
	rtt := sf.SRTTMs
	if rtt <= 1.0 {
		if pi, ok := c.PathCatalog[pid]; ok {
			rtt = 2.0 * c.PriorD0(pi)
		} else {
			rtt = 40.0
		}
	}
	pb := sf.PktBytes
	if pb == 0 {
		pb = 1200
	}
	c.CCState[pid] = newSubflowCcState(rtt, pb, c.Cfg.L4SCapable)
}

// OnPathSilence implements Plane A zero-trust causal sibling-ACK-aware path silence failover.
func (c *SapexV4Controller) OnPathSilence(pid int, nowMs float64, pktBytes uint32) bool {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return false
	}
	if len(c.AllCandidateIDs) <= 1 || c.Cfg.CcEngine == EngineDraftBBRv3SP || c.Cfg.CcEngine == EngineLeoCCSP {
		if ce, ok := c.CCState[pid]; ok {
			ce.Cwnd = math.Max(4.0, 0.5*ce.Cwnd)
			ce.SSThresh = ce.Cwnd
			rtt := 40.0
			if ps, ok := c.Graph.PathStats[pid]; ok {
				rtt = math.Max(2.0, ps.SRTTMs)
			}
			ce.RateBMs = math.Max((2.0*float64(pktBytes))/rtt, (ce.Cwnd*float64(pktBytes))/rtt)
		}
		return false
	}
	var suspects []ScionEdge
	for _, de := range pi.DirEdges {
		if (nowMs - c.Graph.GetEdge(de).LastAckedMs) >= 50.0 {
			suspects = append(suspects, UndirectedEdge(de))
		}
	}
	toQ := suspects
	if len(toQ) == 0 {
		toQ = pi.UndirEdges
	}
	for _, ue := range toQ {
		c.Graph.QuarantineEdge(ue, nowMs, 5000.0)
	}
	c.LastCurateMs = -1e9
	return true
}

// OnShadowProbeTimeout increments failed probe count for pid.
func (c *SapexV4Controller) OnShadowProbeTimeout(pid int) {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return
	}
	c.Graph.GetPath(pid, c.PriorD0(pi)).FailedProbes++
}

// AreConfirmedShared reports whether subflows p and q are confirmed to share a bottleneck.
func (c *SapexV4Controller) AreConfirmedShared(p, q int, nowMs float64) bool {
	if p == q {
		return true
	}
	switch c.Cfg.CcEngine {
	case EngineMPBBRv3Uncoupled, EngineDraftBBRv3SP, EngineLeoCCSP:
		return false
	case EngineMPQUICOLIA, EngineMPBALIA, EngineMPWVegas:
		return true
	}
	pk := MakePathPairKey(p, q)
	if c.Cfg.SbdAlgo == SbdOracle {
		_, ok := c.OracleSharedPairs[pk]
		return ok
	}
	if c.Cfg.SbdAlgo == SbdDisabled {
		return false
	}
	trk, ok := c.Graph.PairSBD[pk]
	return ok && trk.State == SbdShared && nowMs < trk.StateExpiryMs
}

// AreCoupled reports whether subflows p and q are coupled (confirmed Shared OR fail-closed UnderpoweredUnknown congested).
func (c *SapexV4Controller) AreCoupled(p, q int, nowMs float64) bool {
	if c.AreConfirmedShared(p, q, nowMs) {
		return true
	}
	switch c.Cfg.CcEngine {
	case EngineMPBBRv3Uncoupled, EngineDraftBBRv3SP, EngineLeoCCSP:
		return false
	}
	if c.Cfg.SbdAlgo == SbdOracle || c.Cfg.SbdAlgo == SbdDisabled {
		return false
	}
	pk := MakePathPairKey(p, q)
	if trk, ok := c.Graph.PairSBD[pk]; ok && trk.State == SbdExoneratedDisjoint && nowMs < trk.StateExpiryMs {
		return false
	}
	// Invariant #3 Null-Power Discipline: UnderpoweredUnknown congested pairs couple fail-closed.
	if !c.Cfg.RK.EnableNullPowerCoupling {
		return false
	}
	psP, okP := c.Graph.PathStats[p]
	psQ, okQ := c.Graph.PathStats[q]
	if !okP || !okQ {
		return false
	}
	return c.isPathCongested(p, psP, nowMs) && c.isPathCongested(q, psQ, nowMs)
}

// NCoupled returns the count of active subflows coupled with pid.
func (c *SapexV4Controller) NCoupled(pid int, nowMs float64) int {
	n := 1
	for q := range c.Weights {
		if q != pid && c.AreCoupled(pid, q, nowMs) {
			n++
		}
	}
	return n
}

// GetClusterMembers returns the sorted connected component of active subflows coupled with pid.
func (c *SapexV4Controller) GetClusterMembers(pid int, nowMs float64) []int {
	if _, ok := c.Weights[pid]; !ok {
		return []int{pid}
	}
	act := make([]int, 0, len(c.Weights))
	for q := range c.Weights {
		act = append(act, q)
	}
	sort.Ints(act)
	comp := []int{pid}
	vis := map[int]struct{}{pid: {}}
	for i := 0; i < len(comp); i++ {
		u := comp[i]
		for _, v := range act {
			if _, seen := vis[v]; !seen && c.AreCoupled(u, v, nowMs) {
				vis[v] = struct{}{}
				comp = append(comp, v)
			}
		}
	}
	sort.Ints(comp)
	return comp
}

// GetConfirmedClusterMembers returns the sorted connected component of strictly confirmed Shared subflows.
func (c *SapexV4Controller) GetConfirmedClusterMembers(pid int, nowMs float64) []int {
	if _, ok := c.Weights[pid]; !ok {
		return []int{pid}
	}
	act := make([]int, 0, len(c.Weights))
	for q := range c.Weights {
		act = append(act, q)
	}
	sort.Ints(act)
	comp := []int{pid}
	vis := map[int]struct{}{pid: {}}
	for i := 0; i < len(comp); i++ {
		u := comp[i]
		for _, v := range act {
			if _, seen := vis[v]; !seen && c.AreConfirmedShared(u, v, nowMs) {
				vis[v] = struct{}{}
				comp = append(comp, v)
			}
		}
	}
	sort.Ints(comp)
	return comp
}

// ComputeUnknownCouplingFactor computes stateless RFC 6356 LIA / RFC 9438 coupled growth factor f_c
// across peer P4_CUBIC clusters that are not ExoneratedDisjoint.
func (c *SapexV4Controller) ComputeUnknownCouplingFactor(
	cid int,
	members []int,
	cl *ClusterCcState,
	clCurRTTMs, nowMs float64,
) float64 {
	if !c.Cfg.RK.EnableNullPowerCoupling || c.Cfg.SbdAlgo == SbdOracle ||
		c.Cfg.SbdAlgo == SbdDisabled || len(c.Weights) <= 1 {
		return 1.0
	}
	wSelf := math.Max(1.0, cl.Cwnd)
	tauSelf := math.Max(0.001, clCurRTTMs*0.001)
	sumWTau := wSelf / tauSelf
	maxWTau2 := wSelf / (tauSelf * tauSelf)
	nPeers := 1
	seenCIDs := map[int]struct{}{cid: {}}

	act := make([]int, 0, len(c.Weights))
	for q := range c.Weights {
		act = append(act, q)
	}
	sort.Ints(act)

	for _, q := range act {
		qcid, ok := c.PIDToCluster[q]
		if !ok {
			qcid = q
		}
		if _, seen := seenCIDs[qcid]; seen {
			continue
		}
		qcl, ok := c.Clusters[qcid]
		if !ok || qcl.Mode != ClusterP4Cubic {
			continue
		}
		allEx := true
		for _, m := range members {
			trk, okS := c.Graph.PairSBD[MakePathPairKey(m, q)]
			if !okS || trk.State != SbdExoneratedDisjoint || nowMs >= trk.StateExpiryMs {
				allEx = false
				break
			}
		}
		if allEx {
			continue
		}
		wQ := math.Max(1.0, qcl.Cwnd)
		rttQ := 40.0
		if ps, okP := c.Graph.PathStats[q]; okP {
			rttQ = math.Max(1.0, ps.SRTTMs)
		}
		tauQ := math.Max(0.001, rttQ*0.001)
		sumWTau += wQ / tauQ
		if v := wQ / (tauQ * tauQ); v > maxWTau2 {
			maxWTau2 = v
		}
		seenCIDs[qcid] = struct{}{}
		nPeers++
	}
	if nPeers <= 1 {
		return 1.0
	}
	return clampFloat(wSelf*maxWTau2/math.Max(1e-12, sumWTau*sumWTau), 1e-4, 1.0)
}

// SelectPathWeights executes one Plane A + Plane D control tick (true O(1) fast path for N=1).
func (c *SapexV4Controller) SelectPathWeights(
	nowMs float64,
	isCBR, hasDeadline bool,
	cbrDemandMbps float64,
	rwndPkts, pktBytes uint32,
	sentPkts, remPkts, shadowBytesSent uint64,
	sfs map[int]SubflowRuntime,
) []ProbeOrder {
	var probes []ProbeOrder
	if len(c.AllCandidateIDs) == 0 {
		clear(c.Weights)
		return probes
	}

	// Single-path modes & N=1 TRUE O(1) FAST PATH
	spOnly := c.Cfg.CcEngine == EngineDraftBBRv3SP || c.Cfg.CcEngine == EngineLeoCCSP
	if len(c.AllCandidateIDs) == 1 || spOnly {
		p0 := c.AllCandidateIDs[0]
		if nowMs >= c.PathCatalog[p0].ExpiryMs {
			clear(c.Weights)
			return probes
		}
		if _, ok := c.Weights[p0]; c.AnchorID != p0 || len(c.Weights) != 1 || !ok {
			c.AnchorID = p0
			c.WorkingSet = []int{p0}
			clear(c.Weights)
			c.Weights[p0] = 1.0
			c.NCands = 1
		}
		return probes
	}

	// Static diverse multipath baselines
	staticMP := c.Cfg.CcEngine == EngineMPQUICOLIA || c.Cfg.CcEngine == EngineMPBALIA ||
		c.Cfg.CcEngine == EngineMPWVegas || c.Cfg.CcEngine == EngineMPBBRv3Uncoupled ||
		c.Cfg.CcEngine == EnginePragueMP
	if staticMP && !c.Cfg.UseOraclePath {
		if len(c.WorkingSet) == 0 {
			k := c.Cfg.KMax
			if len(c.AllCandidateIDs) < k {
				k = len(c.AllCandidateIDs)
			}
			c.WorkingSet = c.selectStaticEdgeDisjoint(k)
			if len(c.WorkingSet) > 0 {
				c.AnchorID = c.WorkingSet[0]
			} else {
				c.AnchorID = -1
			}
		}
		clear(c.Weights)
		live := 0
		for _, pid := range c.WorkingSet {
			pi := c.PathCatalog[pid]
			if nowMs < pi.ExpiryMs && !c.Graph.IsPathQuarantined(pi, nowMs) {
				live++
			}
		}
		if live < 1 {
			live = 1
		}
		for _, pid := range c.WorkingSet {
			pi := c.PathCatalog[pid]
			if nowMs < pi.ExpiryMs && !c.Graph.IsPathQuarantined(pi, nowMs) {
				c.Weights[pid] = 1.0 / float64(live)
			}
		}
		return probes
	}

	cands := c.getStratifiedRadix()
	c.NCands = len(cands)
	profile := c.ResolveProfile(isCBR, hasDeadline, remPkts, sentPkts, pktBytes)

	if c.Cfg.UseOraclePath && len(c.OraclePathTruth) > 0 {
		kEff := c.Cfg.KMax
		if profile.MaxKCap < kEff {
			kEff = profile.MaxKCap
		}
		c.WorkingSet = c.selectOracleWorkingSet(nowMs, kEff)
		if len(c.WorkingSet) > 0 {
			c.AnchorID = c.WorkingSet[0]
		}
		admitted := c.admitWorkingSet(nowMs, isCBR, rwndPkts, pktBytes, profile, sfs)
		fl := 0.01
		if isCBR {
			fl = 0.003
		}
		c.solveWaterfill(admitted, nowMs, c.computeDemand(isCBR, cbrDemandMbps, admitted), fl, profile)
		c.stepHybridSbd(admitted, nowMs)
		return probes
	}

	wsHealthy := len(c.WorkingSet) > 0
	if wsHealthy {
		for _, wp := range c.WorkingSet {
			pi := c.PathCatalog[wp]
			if nowMs >= pi.ExpiryMs || (pi.ExpiryMs-nowMs) <= c.Cfg.ExpiryDrainMs ||
				c.Graph.IsPathQuarantined(pi, nowMs) {
				wsHealthy = false
				break
			}
		}
	}
	curateDue := !wsHealthy || c.Graph.HighBWDiscoveryFlag || ((nowMs - c.LastCurateMs) >= c.Cfg.TCurateMs)
	wsNeedsVerify := false
	if rwndPkts > 0 && c.Cfg.RK.EnableWrxGate && c.Cfg.SchedAlgo == SchedSapexWrx && !isCBR {
		for i := 1; i < len(c.WorkingSet); i++ {
			if ps, ok := c.Graph.PathStats[c.WorkingSet[i]]; !ok || !ps.Verified {
				wsNeedsVerify = true
				break
			}
		}
	}
	probeDue := (len(cands) > len(c.WorkingSet) || wsNeedsVerify) && nowMs >= c.Graph.NextProbeAllowedMs

	fl := 0.01
	if isCBR {
		fl = 0.003
	}
	if !curateDue && !probeDue {
		admitted := c.admitWorkingSet(nowMs, isCBR, rwndPkts, pktBytes, profile, sfs)
		c.solveWaterfill(admitted, nowMs, c.computeDemand(isCBR, cbrDemandMbps, admitted), fl, profile)
		c.stepHybridSbd(admitted, nowMs)
		return probes
	}

	if c.Cfg.RK.EnablePeeling {
		c.Graph.RecomputeMinPlusPeeling(nowMs)
	}

	nonExpired := make([]int, 0, len(cands))
	healthy := make([]int, 0, len(cands))
	draining := make(map[int]struct{})
	for _, pid := range cands {
		pi := c.PathCatalog[pid]
		if nowMs >= pi.ExpiryMs {
			continue
		}
		if (pi.ExpiryMs - nowMs) <= c.Cfg.ExpiryDrainMs {
			draining[pid] = struct{}{}
		}
		nonExpired = append(nonExpired, pid)
		if !c.Graph.IsPathQuarantined(pi, nowMs) {
			healthy = append(healthy, pid)
		}
	}
	if len(healthy) == 0 {
		if len(nonExpired) == 0 {
			clear(c.Weights)
			return probes
		}
		healthy = nonExpired
	}

	if curateDue {
		c.Graph.HighBWDiscoveryFlag = false
		c.WorkingSet = c.curateWorkingSet(healthy, draining, nowMs, profile)
		if len(c.WorkingSet) > 0 {
			c.AnchorID = c.WorkingSet[0]
		}
		c.LastCurateMs = nowMs
		if !wsNeedsVerify && rwndPkts > 0 && c.Cfg.RK.EnableWrxGate && c.Cfg.SchedAlgo == SchedSapexWrx && !isCBR {
			for i := 1; i < len(c.WorkingSet); i++ {
				if ps, ok := c.Graph.PathStats[c.WorkingSet[i]]; !ok || !ps.Verified {
					wsNeedsVerify = true
					break
				}
			}
		}
	}

	if probeDue || (wsNeedsVerify && nowMs >= c.Graph.NextProbeAllowedMs) {
		dstAS := c.PathCatalog[healthy[0]].DstAS
		dataBytes := sentPkts * uint64(pktBytes)
		probes = c.maybeProbe(healthy, draining, c.WorkingSet, nowMs, profile, dstAS, dataBytes, shadowBytesSent, wsNeedsVerify)
	}

	admitted := c.admitWorkingSet(nowMs, isCBR, rwndPkts, pktBytes, profile, sfs)
	c.solveWaterfill(admitted, nowMs, c.computeDemand(isCBR, cbrDemandMbps, admitted), fl, profile)
	c.stepHybridSbd(admitted, nowMs)
	return probes
}

// OnAck processes a data or shadow ACK across Graph telemetry, P3 Wireless Guard, and Cluster/Baseline CC.
func (c *SapexV4Controller) OnAck(
	pid int,
	nowMs, rttMs, relOWDMs float64,
	ecnMarked bool,
	pktBytes uint32,
	pairBWMbps, txTimeMs float64,
	isShadow, isCBR, hasDeadline bool,
	rwndPkts uint32,
	sentPkts, remPkts uint64,
	sf SubflowRuntime,
	allSFs map[int]SubflowRuntime,
	ackedPkts uint32,
) {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return
	}
	pe := c.Graph.Observe(pi, nowMs, false, rttMs, relOWDMs, ecnMarked,
		pktBytes, pairBWMbps, txTimeMs, isShadow, c.PriorD0(pi), ackedPkts)
	if isShadow || isCBR {
		return
	}

	c.EnsureCcState(pid, sf)
	ce := c.CCState[pid]
	profile := c.ResolveProfile(isCBR, hasDeadline, remPkts, sentPkts, pktBytes)

	// C4 Scavenger profile -> LEDBAT++ (runs directly without P3 wireless probing)
	if profile.LedbatSlowdown && c.Cfg.CcEngine == EngineSapexV4Cluster {
		LedbatOnAck(ce, sf, pe, nowMs, pktBytes, ecnMarked && c.Cfg.AllowECN, profile.YieldTargetMs, ackedPkts)
		return
	}

	// Update minimal P3 wireless guard (strictly preempted by Plane B handover drain)
	if c.Cfg.RK.EnableP3Wireless && c.Cfg.CcEngine == EngineSapexV4Cluster {
		bwEst := 50.0
		if pe.BWMeasured {
			bwEst = pe.BWMbps
		}
		pser := PktSerMs(bwEst, pktBytes)
		wasEx := ce.P3Guard.Exonerated
		ce.P3Guard.OnAck(nowMs, txTimeMs, ackedPkts, pe.OWDTracker.LastMedOwd, ecnMarked && c.Cfg.AllowECN)
		ce.P3Guard.StepProbe(nowMs, pe.SRTTMs, &pe.OWDTracker, pser, pe.ECNEWMA > 0.01, pe.HandoverDrainActive)
		if !wasEx && ce.P3Guard.Exonerated {
			// Rising edge of affirmative wireless exoneration: release any pre-exoneration loss caps/P4 lock-in
			if cid, ok := c.PIDToCluster[pid]; ok {
				if cl, exists := c.Clusters[cid]; exists {
					cl.Mode = ClusterP5BBRv3
					cl.BbrMode = BbrProbeBWUp
					cl.BbrBWCycle++
					cl.BbrPhaseStartMs = nowMs
					cl.BbrInflightHi = math.Inf(1)
					cl.BbrInflightLo = math.Inf(1)
					cl.BbrBWLo = math.Inf(1)
				}
			}
		}
	}

	rwndCap := 200000.0
	if rwndPkts > 0 {
		rwndCap = float64(rwndPkts)
	}
	effECN := ecnMarked && c.Cfg.AllowECN

	switch c.Cfg.CcEngine {
	case EngineDraftBBRv3SP, EngineMPBBRv3Uncoupled:
		DraftBBRv3OnAck(ce, sf, pe, nowMs, pktBytes, effECN, rwndCap, ackedPkts, &c.Graph.RNG, false)
	case EngineLeoCCSP:
		DraftBBRv3OnAck(ce, sf, pe, nowMs, pktBytes, effECN, rwndCap, ackedPkts, &c.Graph.RNG, true)
	case EngineMPQUICOLIA, EngineSapexV4ExtOlia:
		coupled := c.GetClusterMembers(pid, nowMs)
		OliaOnAck(pid, c.CCState, allSFs, coupled, nowMs, pktBytes, effECN, ackedPkts)
	case EngineMPBALIA:
		coupled := c.GetClusterMembers(pid, nowMs)
		BaliaOnAck(pid, c.CCState, allSFs, coupled, nowMs, pktBytes, effECN, ackedPkts)
	case EngineMPWVegas:
		coupled := c.GetClusterMembers(pid, nowMs)
		WVegasOnAck(pid, c.CCState, allSFs, coupled, pe, pktBytes, ackedPkts)
	case EnginePragueMP:
		nc := c.NCoupled(pid, nowMs)
		PragueOnAck(ce, sf, nowMs, pktBytes, effECN, nc, ackedPkts)
	case EngineSapexV4Cluster:
		fallthrough
	default:
		rxMs := math.NaN()
		if txTimeMs > 0.0 && !math.IsNaN(relOWDMs) && !math.IsInf(relOWDMs, 0) {
			rxMs = txTimeMs + relOWDMs
		}
		c.clusterOnAck(pid, nowMs, rxMs, pktBytes, effECN, rwndCap, allSFs, ackedPkts, profile)
	}
}

// OnLoss processes a detected packet loss through P3 Wireless Guard and Cluster/Baseline CC.
func (c *SapexV4Controller) OnLoss(
	pid int,
	nowMs, txTimeMs float64,
	pktBytes uint32,
	isCBR, hasDeadline bool,
	sentPkts, remPkts uint64,
) {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return
	}
	pe := c.Graph.Observe(pi, nowMs, true, 0.0, math.NaN(), false, pktBytes, -1.0, txTimeMs, false, c.PriorD0(pi), 1)
	if isCBR {
		return
	}
	ce, ok := c.CCState[pid]
	if !ok {
		return
	}
	sfDummy := SubflowRuntime{SRTTMs: pe.SRTTMs, PktBytes: pktBytes}

	profile := c.ResolveProfile(isCBR, hasDeadline, remPkts, sentPkts, pktBytes)
	if profile.LedbatSlowdown && c.Cfg.CcEngine == EngineSapexV4Cluster {
		LedbatOnLoss(ce, sfDummy, nowMs, pktBytes)
		return
	}

	switch c.Cfg.CcEngine {
	case EngineDraftBBRv3SP, EngineMPBBRv3Uncoupled, EngineLeoCCSP:
		DraftBBRv3OnLoss(ce)
	case EngineMPQUICOLIA, EngineSapexV4ExtOlia:
		OliaOnLoss(ce, sfDummy, nowMs, pktBytes)
	case EngineMPBALIA:
		coupled := c.GetClusterMembers(pid, nowMs)
		tmpSFs := make(map[int]SubflowRuntime, len(coupled))
		for _, q := range coupled {
			srtt := 50.0
			if qps, ok := c.Graph.PathStats[q]; ok {
				srtt = qps.SRTTMs
			}
			tmpSFs[q] = SubflowRuntime{SRTTMs: srtt, PktBytes: pktBytes}
		}
		BaliaOnLoss(pid, c.CCState, tmpSFs, coupled, nowMs, pktBytes)
	case EngineMPWVegas:
		WVegasOnLoss(ce, sfDummy, nowMs, pktBytes)
	case EnginePragueMP:
		PragueOnLoss(ce, sfDummy, nowMs, pktBytes)
	case EngineSapexV4Cluster:
		fallthrough
	default:
		isCong := true
		if c.Cfg.RK.EnableP3Wireless {
			bwEst := 50.0
			if pe.BWMeasured {
				bwEst = pe.BWMbps
			}
			inProbe := false
			if cid, ok := c.PIDToCluster[pid]; ok {
				if cl, ok2 := c.Clusters[cid]; ok2 {
					inProbe = cl.Mode == ClusterP5BBRv3 &&
						(cl.BbrMode == BbrStartup || cl.BbrMode == BbrDrain ||
							cl.BbrMode == BbrProbeBWRefill || cl.BbrMode == BbrProbeBWUp ||
							cl.BbrMode == BbrProbeBWDown ||
							(cl.BbrMode == BbrProbeBWCruise && (nowMs-cl.BbrPhaseStartMs) < 2.0*pe.SRTTMs))
				}
			}
			isCong = ce.P3Guard.ClassifyLoss(nowMs, txTimeMs, &pe.OWDTracker, PktSerMs(bwEst, pktBytes), inProbe, pe.SRTTMs, pe.QStandMs)
		}
		if isCong {
			c.clusterOnLoss(pid, nowMs, pktBytes)
		}
	}
}

// EstimateMemoryBytes returns an approximate memory footprint in bytes.
func (c *SapexV4Controller) EstimateMemoryBytes() int {
	sz := 512 + c.Graph.EstimateMemoryBytes()
	sz += len(c.PathCatalog) * 256
	sz += len(c.CCState) * 256
	sz += len(c.Clusters) * 384
	return sz
}

func (c *SapexV4Controller) isPathCongested(pid int, pe *PathStats, nowMs float64) bool {
	if !pe.Verified {
		return false
	}
	dec := math.Exp(-math.Max(0.0, nowMs-pe.LastTs) / 6000.0)
	bw := 50.0
	if pe.BWMeasured {
		bw = pe.BWMbps
	}
	tp := PktSerMs(bw, 1400)
	qTrig := math.Max(4.0*tp, 2.0*pe.JitterMs)
	if (pe.QStandMs*dec > qTrig) || (pe.ECNEWMA*dec > 0.01) {
		return true
	}
	if ce, ok := c.CCState[pid]; ok && ce.P3Guard.Exonerated {
		return false
	}
	return (pe.LossEWMA*dec > 0.004) || ((nowMs - pe.LastLossMs) < 1200.0)
}

func (c *SapexV4Controller) computeDemand(isCBR bool, cbrDemandMbps float64, admitted []int) float64 {
	if isCBR {
		return cbrDemandMbps
	}
	totBMs := 0.0
	for _, pid := range admitted {
		if ce, ok := c.CCState[pid]; ok {
			totBMs += ce.RateBMs
		}
	}
	return math.Max(0.5, totBMs*8.0/1000.0)
}

// --- Unified Cluster CC Implementation (P5 IETF BBRv3 <-> P4 Exact RFC 9438 CUBIC) ---

func (c *SapexV4Controller) isClusterHandoverSuspect(members []int, clMinRTT float64) bool {
	for _, m := range members {
		ps, ok := c.Graph.PathStats[m]
		if !ok {
			continue
		}
		if ps.HandoverDrainActive || ps.ShiftConsecRounds > 0 {
			return true
		}
		if ps.HasRxTS {
			revInst := 0.0
			if ps.MinRTTWin.HasVal() {
				revInst = math.Max(0.0, (ps.LatestRTTMs-ps.MinRTTWin.Value(ps.LatestRTTMs))-ps.QInstMs)
			}
			if math.Max(ps.RevQMs, revInst) >= 0.40*clMinRTT {
				return true
			}
		}
	}
	return false
}

func intSlicesEqual(a, b []int) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func (c *SapexV4Controller) syncClusterFor(members []int, nowMs float64, pktB uint32) *ClusterCcState {
	cid := members[0]
	nc := len(members)
	cl, ok := c.Clusters[cid]
	if !ok {
		anyRunning := false
		sumBW := 0.0
		sumW, sumR := 0.0, 0.0
		cnt := 0
		initMode := ClusterP5BBRv3
		initL4SFallback := false
		initPragueAlpha := 1.0
		for _, m := range members {
			if prevCID, okPC := c.PIDToCluster[m]; okPC {
				if prevCl, okPrev := c.Clusters[prevCID]; okPrev {
					if prevCl.Mode == ClusterP4Cubic {
						initMode = ClusterP4Cubic
					}
					if prevCl.L4SFallback {
						initL4SFallback = true
					}
					initPragueAlpha = prevCl.PragueAlpha
					if prevCl.BbrMode != BbrStartup {
						anyRunning = true
					}
				}
			}
			if ps, okP := c.Graph.PathStats[m]; okP && ps.BWFromData && ps.BWMbps > 0.02 {
				anyRunning = true
				if ps.BWCurMbps > 0.02 {
					sumBW += ps.BWCurMbps
				} else {
					sumBW += ps.BWMbps
				}
			}
			if ce, exists := c.CCState[m]; exists {
				sumW += ce.Cwnd
				sumR += ce.RateBMs
				cnt++
			}
		}
		cwnd := 10.0
		rateBMs := 10.0 * float64(pktB) / 40.0
		if cnt > 0 {
			cwnd = math.Max(2.0*float64(nc), sumW/float64(cnt))
			rateBMs = math.Max(10.0, sumR/float64(cnt))
		}
		cl = newClusterCcState(nc, members, cwnd, rateBMs, nowMs, c.Cfg.L4SCapable, &c.Graph.RNG)
		cl.Mode = initMode
		cl.L4SFallback = initL4SFallback
		cl.PragueAlpha = initPragueAlpha
		cl.CubicEpochMs = nowMs
		if cl.Mode == ClusterP4Cubic {
			cl.LastP4EventMs = nowMs
		}
		if anyRunning {
			cl.BbrMode = BbrProbeBWCruise
			cl.BbrPhaseStartMs = nowMs
			if sumBW > 0.02 {
				cl.BbrBWMax.Update(0, sumBW)
			}
		}
		c.Clusters[cid] = cl
	} else if !intSlicesEqual(cl.MemberIDs, members) {
		for _, m := range members {
			if m == cid {
				continue
			}
			if mcl, okM := c.Clusters[m]; okM {
				if mcl.Mode == ClusterP4Cubic && cl.Mode != ClusterP4Cubic {
					cl.Mode = ClusterP4Cubic
					cl.CubicEpochMs = nowMs
					cl.LastP4EventMs = nowMs
				}
				if mcl.L4SFallback {
					cl.L4SFallback = true
				}
			}
		}
		oldCwnd := math.Max(1.0, cl.Cwnd)
		cl.BbrBWMax.Reset()
		cl.DelivEst.Reset()
		sumBW := 0.0
		for _, m := range members {
			if ps, okP := c.Graph.PathStats[m]; okP && ps.BWFromData && ps.BWMbps > 0.02 {
				if ps.BWCurMbps > 0.02 {
					sumBW += ps.BWCurMbps
				} else {
					sumBW += ps.BWMbps
				}
			}
		}
		if sumBW > 0.02 {
			cl.BbrBWMax.Update(cl.BbrBWCycle, sumBW)
		}
		if nc > cl.NC {
			sumEq := cl.Cwnd
			eqCnt := 1
			for _, m := range members {
				if containsInt(cl.MemberIDs, m) {
					continue
				}
				if ce, exists := c.CCState[m]; exists {
					sumEq += ce.Cwnd
					eqCnt++
				}
			}
			meanW := sumEq / float64(eqCnt)
			cl.Cwnd = math.Max(math.Max(2.0, 2.0*float64(nc)), meanW)
			if !math.IsInf(cl.BbrInflightHi, 0) {
				cl.BbrInflightHi = math.Max(cl.Cwnd, math.Min(cl.BbrInflightHi, cl.Cwnd*1.25))
			}
			if cl.Mode == ClusterP4Cubic {
				cl.CubicWMax = math.Max(cl.Cwnd, meanW)
				cl.CubicWTcp = cl.Cwnd
				cl.CubicK = math.Cbrt(math.Max(0.0, cl.CubicWMax-cl.Cwnd) / 0.4)
				cl.CubicEpochMs = nowMs
			}
		} else if nc < cl.NC {
			sumW, sumR := 0.0, 0.0
			for _, m := range members {
				if ce, exists := c.CCState[m]; exists {
					sumW += ce.Cwnd
					sumR += ce.RateBMs
				}
			}
			if sumW > 0.0 {
				frac := clampFloat(sumW/oldCwnd, 0.25, 1.0)
				cl.Cwnd = math.Max(2.0*float64(nc), math.Min(cl.Cwnd, sumW))
				if !math.IsInf(cl.BbrInflightHi, 0) {
					cl.BbrInflightHi = math.Max(cl.Cwnd, cl.BbrInflightHi*frac)
				}
				if !math.IsInf(cl.BbrInflightLo, 0) {
					cl.BbrInflightLo = math.Max(cl.Cwnd, cl.BbrInflightLo*frac)
				}
			}
			if sumR > 0.0 {
				cl.RateBMs = math.Max(10.0, math.Min(cl.RateBMs, sumR))
			}
		}
		cl.NC = nc
		cl.MemberIDs = append(cl.MemberIDs[:0], members...)
	}
	for _, m := range members {
		if m != cid {
			delete(c.Clusters, m)
		}
		c.PIDToCluster[m] = cid
	}
	return cl
}

func (c *SapexV4Controller) distributeClusterToSubflows(cl *ClusterCcState, members []int, pktB uint32, allSFs map[int]SubflowRuntime) {
	nc := len(members)
	if nc == 0 {
		return
	}
	if nc == 1 {
		ce, ok := c.CCState[members[0]]
		if !ok {
			ce = newSubflowCcState(40.0, pktB, c.Cfg.L4SCapable)
			c.CCState[members[0]] = ce
		}
		ce.Cwnd = cl.Cwnd
		ce.RateBMs = cl.RateBMs
		ce.L4SFallback = cl.L4SFallback
		return
	}
	bws := make([]float64, nc)
	rtts := make([]float64, nc)
	sumBW := 0.0
	for i, m := range members {
		if ps, ok := c.Graph.PathStats[m]; ok {
			if ps.BWMeasured {
				bws[i] = math.Max(0.1, ps.BWMbps)
			} else {
				bws[i] = 1.0
			}
			rtts[i] = math.Max(0.5, ps.SRTTMs)
		} else if sf, ok := allSFs[m]; ok {
			bws[i] = 1.0
			rtts[i] = math.Max(0.5, sf.SRTTMs)
		} else {
			bws[i] = 1.0
			rtts[i] = 40.0
		}
		sumBW += bws[i]
	}
	invNC := 1.0 / float64(nc)
	u := make([]float64, nc)
	sumUR := 0.0
	for i := 0; i < nc; i++ {
		share := invNC
		if sumBW > 0.0 {
			share = bws[i] / sumBW
		}
		u[i] = 0.85*share + 0.15*invNC
		sumUR += u[i] * rtts[i]
	}
	const floorEach = 2.0
	slack := math.Max(0.0, cl.Cwnd-floorEach*float64(nc))
	for i, m := range members {
		ce, ok := c.CCState[m]
		if !ok {
			ce = newSubflowCcState(rtts[i], pktB, c.Cfg.L4SCapable)
			c.CCState[m] = ce
		}
		wFrac := invNC
		if sumUR > 1e-9 {
			wFrac = (u[i] * rtts[i]) / sumUR
		}
		ce.Cwnd = floorEach + slack*wFrac
		ce.RateBMs = math.Max((2.0*float64(pktB))/rtts[i], cl.RateBMs*u[i])
		ce.L4SFallback = cl.L4SFallback
	}
}

func (c *SapexV4Controller) applyExactClusterCubicCut(cl *ClusterCcState, nowMs, clCurRTTMs float64, pktB uint32, refreshP4Timer bool) {
	// Exact unmodified RFC 9438 CUBIC (C = 0.4, beta = 0.7 — zero n_c power-law exponents)
	if (nowMs - cl.LastLossCutMs) < math.Max(5.0, clCurRTTMs) {
		return
	}
	entering := cl.Mode != ClusterP4Cubic
	curW := cl.Cwnd
	if curW < cl.CubicWMax {
		cl.CubicWMax = curW * 0.85
	} else {
		cl.CubicWMax = curW
	}
	minW := math.Max(2.0, 2.0*float64(cl.NC))
	cl.Cwnd = math.Max(minW, curW*0.70)
	cl.CubicK = math.Cbrt(math.Max(0.0, cl.CubicWMax-cl.Cwnd) / 0.4)
	cl.CubicWTcp = cl.Cwnd
	cl.CubicEpochMs = nowMs
	cl.LastLossCutMs = nowMs
	if entering || refreshP4Timer {
		cl.LastP4EventMs = nowMs
	}
	cl.Mode = ClusterP4Cubic
	if cl.BbrMode == BbrStartup {
		cl.BbrMode = BbrProbeBWCruise
		cl.BbrPhaseStartMs = nowMs
	}
	cl.RateBMs = 1.20 * (cl.Cwnd * float64(pktB)) / math.Max(0.5, clCurRTTMs)
}

func (c *SapexV4Controller) clusterOnAck(
	pid int,
	nowMs, rxMs float64,
	pktB uint32,
	ecnMarked bool,
	rwndCap float64,
	allSFs map[int]SubflowRuntime,
	ackedPkts uint32,
	_ TrafficProfile,
) {
	members := c.GetConfirmedClusterMembers(pid, nowMs)
	cid := members[0]
	cl := c.syncClusterFor(members, nowMs, pktB)

	pitSelf := c.Graph.PathStats[pid]
	ceSelf := c.CCState[pid]
	if pitSelf != nil && pitSelf.HandoverDrainActive {
		if !ceSelf.HasHandoverSavedCwnd {
			ceSelf.HandoverSavedCwnd = ceSelf.Cwnd
			ceSelf.HasHandoverSavedCwnd = true
		}
		srtt := math.Max(1.0, pitSelf.SRTTMs)
		ceSelf.Cwnd = math.Max(4.0, 0.60*ceSelf.HandoverSavedCwnd)
		ceSelf.RateBMs = math.Max((2.0*float64(pktB))/srtt, 0.60*(ceSelf.HandoverSavedCwnd*float64(pktB))/srtt)
		return
	} else if ceSelf.HasHandoverSavedCwnd {
		ceSelf.HasHandoverSavedCwnd = false
		if pitSelf != nil && (nowMs-pitSelf.ShiftDetectedMs) < 200.0 {
			cl.Mode = ClusterP5BBRv3
			cl.BbrInflightHi = math.Inf(1)
			cl.BbrInflightLo = math.Inf(1)
			cl.BbrBWLo = math.Inf(1)
			cl.BbrMode = BbrProbeBWRefill
			cl.BbrPhaseStartMs = nowMs
		}
	}

	clInflight := 0.0
	wMinRTTNum, wCurRTTNum, wDen := 0.0, 0.0, 0.0
	clQStand, clQPeak := 0.0, 0.0
	anyP3Ex := false
	anyP3Probe := false
	maxP3LR := 0.0
	for _, m := range members {
		rMin, rCur, bwM := 40.0, 40.0, 0.0
		if ps, ok := c.Graph.PathStats[m]; ok {
			if ps.MinRTTWin.HasVal() {
				rMin = math.Max(0.5, ps.MinRTTWin.Value(ps.SRTTMs))
			} else {
				rMin = math.Max(0.5, ps.SRTTMs)
			}
			rCur = math.Max(0.5, ps.SRTTMs)
			if ps.BWFromData {
				bwM = ps.BWCurMbps
			}
			if ps.QStandMs > clQStand {
				clQStand = ps.QStandMs
			}
			if ps.QRecentMaxMs > clQPeak {
				clQPeak = ps.QRecentMaxMs
			}
		} else if sf, ok := allSFs[m]; ok {
			rMin = math.Max(0.5, sf.MinRTTMs)
			rCur = math.Max(0.5, sf.SRTTMs)
		}
		if sf, ok := allSFs[m]; ok {
			clInflight += float64(sf.Inflight)
		}
		wt := math.Max(0.1, bwM)
		wMinRTTNum += wt * rMin
		wCurRTTNum += wt * rCur
		wDen += wt
		if ceM, ok := c.CCState[m]; ok {
			if ceM.P3Guard.Exonerated {
				anyP3Ex = true
				if ceM.P3Guard.ExLossRate > maxP3LR {
					maxP3LR = ceM.P3Guard.ExLossRate
				}
			}
			if ceM.P3Guard.ProbeActive {
				anyP3Probe = true
			}
		}
	}
	clMinRTT := 40.0
	clCurRTT := 40.0
	if wDen > 0.0 {
		clMinRTT = math.Max(0.5, wMinRTTNum/wDen)
		clCurRTT = math.Max(clMinRTT, wCurRTTNum/wDen)
	}
	if anyP3Ex && !cl.P3ExActive {
		cl.BbrInflightHi = math.Inf(1)
		cl.BbrInflightLo = math.Inf(1)
		cl.BbrBWLo = math.Inf(1)
		exQThr := math.Max(2.0, 0.08*clMinRTT)
		if cl.Mode == ClusterP4Cubic && clQStand < exQThr {
			cl.Mode = ClusterP5BBRv3
		}
		if cl.Mode == ClusterP5BBRv3 && cl.BbrMode != BbrStartup && clQStand < exQThr {
			cl.BbrMode = BbrProbeBWUp
			cl.BbrPhaseStartMs = nowMs
		}
	}
	cl.P3ExActive = anyP3Ex
	clBWCurMbps := cl.DelivEst.OnAckWithRx(nowMs, pktB, clMinRTT, ackedPkts, rxMs)
	clBWMaxMbps := cl.BbrBWMax.MaxVal(0.0)
	if clBWCurMbps > 0.01 {
		clBWMaxMbps = cl.BbrBWMax.Update(cl.BbrBWCycle, clBWCurMbps)
	}
	seedMbps := 0.0
	if clBWMaxMbps <= 0.02 {
		for _, m := range members {
			if ps, ok := c.Graph.PathStats[m]; ok && ps.BWFromData && ps.BWMbps > 0.02 {
				if ps.BWCurMbps > 0.02 {
					seedMbps += ps.BWCurMbps
				} else {
					seedMbps += ps.BWMbps
				}
			}
		}
	}
	hasBWModel := clBWMaxMbps > 0.02 || seedMbps > 0.02
	estMbps := math.Max(0.02, seedMbps)
	if clBWMaxMbps > 0.02 {
		estMbps = clBWMaxMbps
	}
	bwEff := math.Max(0.02, math.Min(estMbps, cl.BbrBWLo))
	bwBMs := bwEff * 125.0
	pb := math.Max(float64(pktB), 1.0)
	bdpPkts := cl.Cwnd
	if hasBWModel {
		bdpPkts = math.Max(4.0, (bwBMs*clMinRTT)/pb)
	}
	cwndMax := math.Min(200000.0, math.Max(32.0, 1.25*rwndCap))
	minW := math.Max(2.0, 2.0*float64(cl.NC))

	if clQStand >= 0.20*clMinRTT {
		if cl.NondrainQSinceMs < 0.0 {
			cl.NondrainQSinceMs = nowMs
		}
	} else {
		cl.NondrainQSinceMs = -1e9
		cl.NondrainLossCnt = 0
	}

	ap := ackedPkts
	if ap < 1 {
		ap = 1
	}
	cl.RoundAcked += float64(ap)
	if ecnMarked {
		cl.RoundECN += 1.0
	}
	if cl.RoundStartMs < -1e8 {
		cl.RoundStartMs = nowMs
	}
	newRound := (nowMs - cl.RoundStartMs) >= math.Max(4.0, clCurRTT)

	// RFC 3168 Classic ECN & RFC 9331 L4S Prague per-RTT response (ZERO ECN-ignoring latches!)
	if ecnMarked && (nowMs-cl.LastECNCutMs) >= math.Max(5.0, clCurRTT) {
		if cl.L4SCapable && !cl.L4SFallback {
			betaECN := math.Max(0.50, 1.0-0.50*cl.PragueAlpha)
			cl.Cwnd = math.Max(minW, cl.Cwnd*betaECN)
			cl.BbrInflightHi = cl.Cwnd
			cl.Mode = ClusterL4SPrague
			if cl.BbrMode == BbrStartup {
				cl.BbrMode = BbrProbeBWCruise
				cl.BbrPhaseStartMs = nowMs
			}
			cl.LastECNCutMs = nowMs
			cl.LastL4SCeMs = nowMs
			cl.LastP4EventMs = nowMs
		} else if cl.Mode == ClusterP4Cubic && c.Cfg.RK.EnableClusterCubicP4 {
			c.applyExactClusterCubicCut(cl, nowMs, clCurRTT, pktB, true)
			cl.LastECNCutMs = nowMs
		} else {
			// RFC 3168 §5: treat Classic CE equivalently to congestion signal in native IETF BBRv3 (P5)
			if cl.BbrMode == BbrStartup {
				hiSample := math.Max(clInflight, bdpPkts)
				cl.BbrInflightHi = math.Max(minW, math.Min(cl.BbrInflightHi, hiSample*0.85))
				cl.Cwnd = math.Max(minW, 0.70*cl.Cwnd)
				cl.BbrMode = BbrDrain
				cl.BbrPhaseStartMs = nowMs
			} else {
				bwLoBase := estMbps
				if !math.IsInf(cl.BbrBWLo, 0) {
					bwLoBase = cl.BbrBWLo
				}
				cl.BbrBWLo = math.Max(0.02, math.Max(clBWCurMbps, 0.70*bwLoBase))
				if cl.BbrMode == BbrProbeBWUp {
					hiSample := math.Max(clInflight, bdpPkts)
					cl.BbrInflightHi = math.Max(minW, math.Min(cl.BbrInflightHi, hiSample*0.85))
					cl.BbrMode = BbrProbeBWDown
					cl.BbrPhaseStartMs = nowMs
				} else {
					ifLoBase := math.Max(clInflight, cl.Cwnd)
					if !math.IsInf(cl.BbrInflightLo, 0) {
						ifLoBase = cl.BbrInflightLo
					}
					cl.BbrInflightLo = math.Max(minW, math.Max(cl.RoundAcked, 0.70*ifLoBase))
				}
				if c.Cfg.RK.EnableClusterCubicP4 && !c.isClusterHandoverSuspect(members, clMinRTT) &&
					clQStand >= c.Cfg.RK.P4DeepQRatio*clMinRTT {
					c.applyExactClusterCubicCut(cl, nowMs, clCurRTT, pktB, true)
				}
			}
			cl.LastECNCutMs = nowMs
		}
	}

	if newRound {
		totR := cl.RoundAcked + cl.RoundLost
		lossTh := 0.02
		if anyP3Ex {
			lossTh = math.Min(0.10, 2.5*maxP3LR+0.02)
		}
		roundEcnF := cl.RoundECN / math.Max(1.0, cl.RoundAcked)

		// RFC 9331 §4.1 & §4.3: per-RTT Prague alpha update + post-warmup Classic-Queue fallback
		if cl.L4SCapable && !cl.L4SFallback {
			if cl.Mode == ClusterL4SPrague || cl.RoundECN > 0.0 {
				cl.PragueAlpha = (1.0-0.0625)*cl.PragueAlpha + 0.0625*roundEcnF
			}
			if c.Cfg.RK.EnableL4sFallback && cl.RoundID >= 4 &&
				cl.BbrMode != BbrStartup && cl.BbrMode != BbrDrain {
				deepClassic := cl.RoundECN > 0.0 && clQStand >= math.Max(5.0, 0.15*clMinRTT)
				singleQCeSat := cl.RoundAcked >= 2.0 && roundEcnF >= 0.75 && clQStand >= 1.5
				if deepClassic || singleQCeSat {
					cl.L4SClassicRounds++
					if cl.L4SClassicRounds >= 3 {
						cl.L4SFallback = true
						if cl.Mode == ClusterL4SPrague {
							if c.Cfg.RK.EnableClusterCubicP4 && clQStand >= c.Cfg.RK.P4DeepQRatio*clMinRTT {
								cl.Mode = ClusterP4Cubic
								cl.CubicWMax = math.Max(cl.Cwnd, bdpPkts)
								cl.CubicK = 0.0
								cl.CubicWTcp = cl.Cwnd
								cl.CubicEpochMs = nowMs
								cl.LastP4EventMs = nowMs
							} else {
								cl.Mode = ClusterP5BBRv3
								cl.BbrMode = BbrProbeBWCruise
								cl.BbrPhaseStartMs = nowMs
								cl.BbrInflightHi = math.Inf(1)
								cl.BbrInflightLo = math.Inf(1)
								cl.BbrBWLo = math.Inf(1)
							}
						}
					}
				} else if clQStand < 1.5 {
					cl.L4SClassicRounds = 0
				}
			}
		}

		if totR >= 8.0 && !anyP3Probe {
			lr := cl.RoundLost / totR
			startupLoss := cl.Mode == ClusterP5BBRv3 && cl.BbrMode == BbrStartup && cl.RoundLost >= 6.0 && lr > lossTh
			steadyLoss := cl.Mode == ClusterP5BBRv3 && cl.BbrMode != BbrStartup && lr > lossTh
			if startupLoss || steadyLoss {
				if cl.BbrMode == BbrStartup {
					hiSample := math.Max(clInflight, bdpPkts)
					cl.BbrInflightHi = math.Max(minW, math.Min(cl.BbrInflightHi, hiSample*0.85))
					cl.Cwnd = math.Max(minW, 0.70*cl.Cwnd)
					cl.BbrMode = BbrDrain
					cl.BbrPhaseStartMs = nowMs
				} else if !anyP3Ex {
					bwLoBase := estMbps
					if !math.IsInf(cl.BbrBWLo, 0) {
						bwLoBase = cl.BbrBWLo
					}
					cl.BbrBWLo = math.Max(0.02, math.Max(clBWCurMbps, 0.70*bwLoBase))
					if cl.BbrMode == BbrProbeBWUp {
						hiSample := math.Max(clInflight, bdpPkts)
						cl.BbrInflightHi = math.Max(minW, math.Min(cl.BbrInflightHi, hiSample*0.85))
					} else {
						ifLoBase := math.Max(clInflight, cl.Cwnd)
						if !math.IsInf(cl.BbrInflightLo, 0) {
							ifLoBase = cl.BbrInflightLo
						}
						cl.BbrInflightLo = math.Max(minW, math.Max(cl.RoundAcked, 0.70*ifLoBase))
					}
					inPBW := cl.BbrMode == BbrProbeBWUp ||
						cl.BbrMode == BbrProbeBWRefill ||
						(cl.BbrMode == BbrProbeBWCruise && (nowMs-cl.BbrPhaseStartMs) >= 2.0*clCurRTT)
					if cl.BbrMode == BbrProbeBWUp {
						cl.BbrMode = BbrProbeBWDown
						cl.BbrPhaseStartMs = nowMs
					}
					if c.Cfg.RK.EnableClusterCubicP4 && inPBW &&
						!c.isClusterHandoverSuspect(members, clMinRTT) {
						qEval := math.Max(clQStand, clQPeak)
						qNonemptyMin := math.Max(2.0, 4.0*PktSerMs(estMbps, pktB))
						shallowFifo := qEval >= qNonemptyMin && qEval < c.Cfg.RK.P4DeepQRatio*clMinRTT
						extremeBloat := qEval >= 3.50*clMinRTT
						deepSustained := cl.NondrainQSinceMs > 0.0 &&
							clQStand >= c.Cfg.RK.P4DeepQRatio*0.85*clMinRTT &&
							(nowMs-cl.NondrainQSinceMs) >= math.Max(150.0, 15.0*clMinRTT)
						nondrainQ := cl.NondrainQSinceMs > 0.0 &&
							clQStand >= c.Cfg.RK.P4DeepQRatio*0.60*clMinRTT &&
							(nowMs-cl.NondrainQSinceMs) >= math.Max(3000.0, 30.0*clMinRTT) &&
							cl.NondrainLossCnt >= 1
						if shallowFifo || extremeBloat || deepSustained || nondrainQ {
							c.applyExactClusterCubicCut(cl, nowMs, clCurRTT, pktB, true)
						}
						if cl.NondrainQSinceMs > 0.0 {
							cl.NondrainLossCnt++
						}
					}
				}
			}
		}
		if cl.Mode == ClusterP5BBRv3 && cl.BbrMode == BbrStartup {
			if estMbps >= 1.25*cl.BbrFullBW {
				cl.BbrFullBW = estMbps
				cl.BbrFullBWCnt = 0
			} else {
				cl.BbrFullBWCnt++
				if cl.BbrFullBWCnt >= 3 {
					cl.BbrMode = BbrDrain
					cl.BbrPhaseStartMs = nowMs
				}
			}
		}
		if c.Cfg.RK.EnableClusterCubicP4 && cl.Mode == ClusterP5BBRv3 &&
			cl.BbrMode != BbrStartup && cl.BbrMode != BbrDrain &&
			cl.BbrMode != BbrProbeRTT && !anyP3Ex &&
			!c.isClusterHandoverSuspect(members, clMinRTT) &&
			clQStand >= 1.0*clMinRTT &&
			clBWCurMbps > 0.01 && clBWCurMbps < 0.70*estMbps &&
			cl.NondrainQSinceMs > 0.0 &&
			(nowMs-cl.NondrainQSinceMs) >= math.Max(2500.0, 25.0*clMinRTT) {
			cl.Mode = ClusterP4Cubic
			cl.CubicWMax = math.Max(cl.Cwnd, bdpPkts)
			cl.CubicK = 0.0
			cl.CubicWTcp = cl.Cwnd
			cl.CubicEpochMs = nowMs
			cl.LastP4EventMs = nowMs
		}
		cl.RoundID++
		cl.RoundStartMs = nowMs
		cl.RoundAcked = 0.0
		cl.RoundLost = 0.0
		cl.RoundECN = 0.0
	}

	// Execute active Cluster CC mode
	switch cl.Mode {
	case ClusterP4Cubic:
		fC := c.ComputeUnknownCouplingFactor(cid, members, cl, clCurRTT, nowMs)
		if clInflight+4.0 >= 0.70*cl.Cwnd || cl.Cwnd <= math.Min(20.0, 0.5*bdpPkts) {
			tS := math.Max(0.0, (nowMs-cl.CubicEpochMs)*0.001)
			rttS := math.Max(0.001, clCurRTT*0.001)
			cEff := 0.4 * fC * fC
			kEff := cl.CubicK / math.Cbrt(math.Max(1e-8, fC*fC))
			dt := tS + rttS - kEff
			wCub := cEff*(dt*dt*dt) + cl.CubicWMax
			const kAlphaReno = 3.0 * (1.0 - 0.70) / (1.0 + 0.70)
			cl.CubicWTcp += float64(ap) * (kAlphaReno * fC) / math.Max(1.0, cl.Cwnd)
			target := math.Max(wCub, cl.CubicWTcp)
			if target > cl.Cwnd {
				inc := float64(ap) * (target - cl.Cwnd) / math.Max(1.0, cl.Cwnd)
				cl.Cwnd = math.Min(cwndMax, cl.Cwnd+math.Min(float64(ap), inc))
			}
		}
		cl.Cwnd = math.Max(minW, math.Min(cwndMax, cl.Cwnd))
		cl.RateBMs = 1.20 * (cl.Cwnd * float64(pktB)) / math.Max(0.5, clCurRTT)

		quietNeedMs := math.Max(10000.0, math.Max(80.0*clMinRTT, 2000.0*cl.CubicK))
		if (nowMs-cl.LastP4EventMs) >= quietNeedMs && clQStand < 0.25*clMinRTT && cl.Cwnd >= cl.CubicWMax {
			handoffMbps := (cl.Cwnd * float64(pktB) * 8.0) / (math.Max(0.5, clCurRTT) * 1000.0)
			cl.BbrBWMax.Reset()
			cl.BbrBWCycle++
			cl.BbrBWMax.Update(cl.BbrBWCycle, math.Max(0.05, handoffMbps))
			cl.Mode = ClusterP5BBRv3
			cl.BbrMode = BbrProbeBWCruise
			cl.BbrPhaseStartMs = nowMs
			cl.BbrInflightHi = math.Inf(1)
			cl.BbrInflightLo = math.Inf(1)
			cl.BbrBWLo = math.Inf(1)
		}
	case ClusterL4SPrague:
		if !ecnMarked {
			cl.Cwnd = math.Min(cwndMax, cl.Cwnd+float64(ap)/math.Max(1.0, cl.Cwnd))
		}
		cl.RateBMs = 1.20 * (cl.Cwnd * float64(pktB)) / math.Max(0.5, clCurRTT)
		if (nowMs-cl.LastL4SCeMs) >= 5000.0 && clQStand < 0.20*clMinRTT {
			cl.Mode = ClusterP5BBRv3
			cl.BbrMode = BbrProbeBWCruise
			cl.BbrPhaseStartMs = nowMs
			cl.BbrInflightHi = math.Inf(1)
			cl.BbrInflightLo = math.Inf(1)
			cl.BbrBWLo = math.Inf(1)
		}
	default:
		if cl.BbrNextProbeRTT < 0.0 {
			cl.BbrNextProbeRTT = nowMs + c.Graph.RNG.Uniform(8000.0, 12000.0)
		}
		pg, cg := 1.0, 2.0
		switch cl.BbrMode {
		case BbrStartup:
			pg, cg = 2.0, 2.0
		case BbrDrain:
			pg, cg = 0.75, 2.0
			if clInflight <= bdpPkts || (nowMs-cl.BbrPhaseStartMs) >= 2.0*clCurRTT {
				cl.BbrBWLo = math.Inf(1)
				cl.BbrInflightLo = math.Inf(1)
				cl.BbrMode = BbrProbeBWCruise
				cl.BbrPhaseStartMs = nowMs
			}
		case BbrProbeRTT:
			cl.Cwnd = math.Min(cwndMax, math.Max(minW, 0.5*bdpPkts))
			cl.RateBMs = math.Max((2.0*float64(pktB))/clCurRTT, bwBMs)
			if (nowMs - cl.BbrPhaseStartMs) >= math.Max(200.0, clCurRTT) {
				cl.BbrMode = BbrProbeBWCruise
				cl.BbrBWCycle++
				cl.BbrPhaseStartMs = nowMs
				cl.BbrNextProbeRTT = nowMs + c.Graph.RNG.Uniform(8000.0, 12000.0)
			}
			c.distributeClusterToSubflows(cl, members, pktB, allSFs)
			return
		default:
			if nowMs >= cl.BbrNextProbeRTT {
				cl.BbrMode = BbrProbeRTT
				cl.BbrPhaseStartMs = nowMs
				c.distributeClusterToSubflows(cl, members, pktB, allSFs)
				return
			}
			el := nowMs - cl.BbrPhaseStartMs
			switch cl.BbrMode {
			case BbrProbeBWDown:
				pg = 0.75
				if (clInflight <= bdpPkts && clQStand <= 1.0) || el >= 1.5*clCurRTT {
					cl.BbrBWLo = math.Inf(1)
					cl.BbrInflightLo = math.Inf(1)
					cl.BbrMode = BbrProbeBWCruise
					cl.BbrPhaseStartMs = nowMs
				}
			case BbrProbeBWCruise:
				pg = 0.99
				if el >= math.Max(1800.0, 14.0*clCurRTT) {
					cl.BbrMode = BbrProbeBWRefill
					cl.BbrPhaseStartMs = nowMs
				}
			case BbrProbeBWRefill:
				pg = 1.0
				if el >= clCurRTT {
					cl.BbrInflightHi = math.Inf(1)
					cl.BbrInflightLo = math.Inf(1)
					cl.BbrBWLo = math.Inf(1)
					cl.BbrMode = BbrProbeBWUp
					cl.BbrBWCycle++
					cl.BbrPhaseStartMs = nowMs
				}
			default:
				pg = 1.25
				upCap := math.Max(120.0, 3.0*clCurRTT)
				qBuilt := clQStand >= math.Max(1.5, 0.05*clMinRTT)
				if anyP3Ex {
					upCap = math.Max(600.0, 15.0*clCurRTT)
					qBuilt = clQStand >= math.Max(2.0, 0.06*clMinRTT)
				}
				ifSat := !anyP3Ex && clInflight >= 1.40*bdpPkts
				if (el >= clCurRTT && (qBuilt || ifSat)) || (el >= upCap) {
					cl.BbrMode = BbrProbeBWDown
					cl.BbrPhaseStartMs = nowMs
				}
			}
		}
		if !hasBWModel {
			if cl.BbrMode == BbrStartup {
				cl.Cwnd = math.Min(cwndMax, cl.Cwnd+float64(ap))
			}
			cl.RateBMs = math.Max((2.0*float64(pktB))/clCurRTT, pg*(cl.Cwnd*float64(pktB))/clCurRTT)
		} else {
			targetCw := math.Min(cwndMax, math.Max(minW, cg*bdpPkts))
			if cl.BbrMode != BbrProbeBWUp && cl.BbrMode != BbrProbeBWRefill {
				if !math.IsInf(cl.BbrInflightHi, 0) {
					targetCw = math.Min(targetCw, cl.BbrInflightHi)
				}
				if !math.IsInf(cl.BbrInflightLo, 0) {
					targetCw = math.Min(targetCw, cl.BbrInflightLo)
				}
			}
			cl.Cwnd = math.Max(minW, targetCw)
			cl.RateBMs = math.Max((2.0*float64(pktB))/clCurRTT, pg*bwBMs)
		}
	}

	c.distributeClusterToSubflows(cl, members, pktB, allSFs)
}

func (c *SapexV4Controller) clusterOnLoss(pid int, nowMs float64, pktB uint32) {
	members := c.GetConfirmedClusterMembers(pid, nowMs)
	cl := c.syncClusterFor(members, nowMs, pktB)
	cl.RoundLost += 1.0

	wMinRTTNum, wCurRTTNum, wDen, clQStand, clQPeak := 0.0, 0.0, 0.0, 0.0, 0.0
	estMbps := 0.0
	anyP3Ex := false
	for _, m := range members {
		if ps, ok := c.Graph.PathStats[m]; ok {
			mr := ps.SRTTMs
			if ps.MinRTTWin.HasVal() {
				mr = ps.MinRTTWin.Value(ps.SRTTMs)
			}
			rMin := math.Max(0.5, mr)
			rCur := math.Max(0.5, ps.SRTTMs)
			bwM := 0.0
			if ps.BWFromData {
				bwM = ps.BWCurMbps
			}
			wt := math.Max(0.1, bwM)
			wMinRTTNum += wt * rMin
			wCurRTTNum += wt * rCur
			wDen += wt
			if ps.QStandMs > clQStand {
				clQStand = ps.QStandMs
			}
			if ps.QRecentMaxMs > clQPeak {
				clQPeak = ps.QRecentMaxMs
			}
			if ps.BWMeasured {
				estMbps += ps.BWMbps
			}
		}
		if ceM, ok := c.CCState[m]; ok && ceM.P3Guard.Exonerated {
			anyP3Ex = true
		}
	}
	clMinRTT := 40.0
	if wDen > 0.0 {
		clMinRTT = math.Max(0.5, wMinRTTNum/wDen)
	}
	clCurRTT := clMinRTT
	if wDen > 0.0 {
		clCurRTT = math.Max(clMinRTT, wCurRTTNum/wDen)
	}
	estMbps = math.Max(1.0, math.Max(estMbps, cl.BbrBWMax.MaxVal(0.0)))

	switch cl.Mode {
	case ClusterP4Cubic:
		hasQ := clQStand >= math.Max(4.0, 0.15*clMinRTT)
		c.applyExactClusterCubicCut(cl, nowMs, clCurRTT, pktB, hasQ)
	case ClusterP5BBRv3:
		inPBW := cl.BbrMode == BbrProbeBWUp ||
			cl.BbrMode == BbrProbeBWRefill ||
			(cl.BbrMode == BbrProbeBWCruise && (nowMs-cl.BbrPhaseStartMs) >= 2.0*clCurRTT)
		if c.Cfg.RK.EnableClusterCubicP4 && !anyP3Ex && !c.isClusterHandoverSuspect(members, clMinRTT) && inPBW {
			qEval := math.Max(clQStand, clQPeak)
			qNonemptyMin := math.Max(2.0, 4.0*PktSerMs(estMbps, pktB))
			shallowFifo := qEval >= qNonemptyMin && qEval < c.Cfg.RK.P4DeepQRatio*clMinRTT
			extremeBloat := qEval >= 3.50*clMinRTT
			deepSustained := cl.NondrainQSinceMs > 0.0 &&
				clQStand >= c.Cfg.RK.P4DeepQRatio*0.85*clMinRTT &&
				(nowMs-cl.NondrainQSinceMs) >= math.Max(150.0, 15.0*clMinRTT)
			shallowConfirmed := false
			if shallowFifo {
				win := math.Max(4000.0, 20.0*clMinRTT)
				if cl.LastP4ShallowLosMs > 0.0 &&
					(nowMs-cl.LastP4ShallowLosMs) >= math.Max(5.0, clCurRTT) &&
					(nowMs-cl.LastP4ShallowLosMs) <= win {
					shallowConfirmed = true
				}
				if (nowMs - cl.LastP4ShallowLosMs) >= math.Max(5.0, clCurRTT) {
					cl.LastP4ShallowLosMs = nowMs
				}
			}
			if shallowConfirmed || extremeBloat || deepSustained {
				c.applyExactClusterCubicCut(cl, nowMs, clCurRTT, pktB, true)
			}
		}
	case ClusterL4SPrague:
		if (nowMs - cl.LastLossCutMs) >= clCurRTT {
			minW := math.Max(2.0, 2.0*float64(cl.NC))
			cl.Cwnd = math.Max(minW, 0.70*cl.Cwnd)
			cl.LastLossCutMs = nowMs
		}
	}
	c.distributeClusterToSubflows(cl, members, pktB, nil)
}

// --- A3: True O(N + sum|E(p)|) Quasi-Bridge Hop- & Rarity-Diverse Radix Stratification ---

type pairU64 struct {
	a, b uint64
}

type radixItem struct {
	pid     int
	rBucket int
	rarestK uint64
}

func (c *SapexV4Controller) getStratifiedRadix() []int {
	if c.StratifiedValid {
		return c.StratifiedIDs
	}
	c.StratifiedIDs = c.StratifiedIDs[:0]
	nTot := len(c.AllCandidateIDs)
	if nTot <= c.Cfg.CandidateCap {
		c.StratifiedIDs = append(c.StratifiedIDs, c.AllCandidateIDs...)
		c.StratifiedValid = true
		return c.StratifiedIDs
	}

	edgeCnt := make(map[ScionEdge]int, len(c.CachedAllEdges)*2+16)
	for _, pid := range c.AllCandidateIDs {
		for _, ue := range c.PathCatalog[pid].UndirEdges {
			edgeCnt[ue]++
		}
	}
	qThr := int(math.Ceil(0.85 * float64(nTot)))
	if qThr < 1 {
		qThr = 1
	}

	const kDirectKey = ^uint64(0)
	byPair := make(map[pairU64]map[int][]radixItem)
	byFirst := make(map[uint64][]pairU64)
	var firstOrder []uint64
	seenFirst := make(map[uint64]struct{})

	for _, pid := range c.AllCandidateIDs {
		pi := c.PathCatalog[pid]
		firstK, lastK, rarestK := kDirectKey, kDirectKey, kDirectKey
		rarestC := nTot
		hasNB := false
		for _, de := range pi.DirEdges {
			ue := UndirectedEdge(de)
			ec := edgeCnt[ue]
			if ec >= qThr {
				continue
			}
			ek := EdgeKey64(ue)
			if !hasNB {
				firstK = ek
				hasNB = true
			}
			lastK = ek
			if ec < rarestC {
				rarestC = ec
				rarestK = ek
			}
		}
		key := pairU64{a: firstK, b: lastK}
		if _, ok := byPair[key]; !ok {
			byPair[key] = make(map[int][]radixItem)
			if _, okF := seenFirst[firstK]; !okF {
				seenFirst[firstK] = struct{}{}
				firstOrder = append(firstOrder, firstK)
			}
			byFirst[firstK] = append(byFirst[firstK], key)
		}
		rb := rarestC
		if rb < 1 {
			rb = 1
		} else if rb > 16 {
			rb = 16
		}
		hlen := len(pi.DirEdges)
		byPair[key][hlen] = append(byPair[key][hlen], radixItem{pid: pid, rBucket: rb, rarestK: rarestK})
	}

	type pairQueueItem struct {
		vec []pairU64
		ptr int
	}
	var fq []pairQueueItem
	if vec, ok := byFirst[kDirectKey]; ok && len(vec) > 0 {
		fq = append(fq, pairQueueItem{vec: vec, ptr: 0})
	}
	for _, fk := range firstOrder {
		if fk != kDirectKey && len(byFirst[fk]) > 0 {
			fq = append(fq, pairQueueItem{vec: byFirst[fk], ptr: 0})
		}
	}
	var orderedKeys []pairU64
	for len(fq) > 0 && len(orderedKeys) < c.Cfg.CandidateCap {
		cur := fq[0]
		fq = fq[1:]
		orderedKeys = append(orderedKeys, cur.vec[cur.ptr])
		if cur.ptr+1 < len(cur.vec) {
			cur.ptr++
			fq = append(fq, cur)
		}
	}

	type intQueueItem struct {
		vec []int
		ptr int
	}
	flatStrata := make([][]int, 0, len(orderedKeys))
	for _, key := range orderedKeys {
		hmap := byPair[key]
		hs := make([]int, 0, len(hmap))
		for h := range hmap {
			hs = append(hs, h)
		}
		sort.Ints(hs)
		interleaved := make([]int, 0, len(hs))
		for lo, hi := 0, len(hs)-1; lo <= hi; lo, hi = lo+1, hi-1 {
			interleaved = append(interleaved, hs[lo])
			if hi != lo {
				interleaved = append(interleaved, hs[hi])
			}
		}
		var hFlats [][]int
		for _, h := range interleaved {
			var rbuckets [17]map[uint64][]int
			var rOrders [17][]uint64
			for _, it := range hmap[h] {
				if rbuckets[it.rBucket] == nil {
					rbuckets[it.rBucket] = make(map[uint64][]int)
				}
				if _, exists := rbuckets[it.rBucket][it.rarestK]; !exists {
					rOrders[it.rBucket] = append(rOrders[it.rBucket], it.rarestK)
				}
				rbuckets[it.rBucket][it.rarestK] = append(rbuckets[it.rBucket][it.rarestK], it.pid)
			}
			var hf []int
			for r := 1; r <= 16; r++ {
				if len(rOrders[r]) == 0 {
					continue
				}
				var eq []intQueueItem
				for _, rk := range rOrders[r] {
					eq = append(eq, intQueueItem{vec: rbuckets[r][rk], ptr: 0})
				}
				for len(eq) > 0 {
					cur := eq[0]
					eq = eq[1:]
					hf = append(hf, cur.vec[cur.ptr])
					if cur.ptr+1 < len(cur.vec) {
						cur.ptr++
						eq = append(eq, cur)
					}
				}
			}
			if len(hf) > 0 {
				hFlats = append(hFlats, hf)
			}
		}
		var st []int
		var hq []intQueueItem
		for _, hf := range hFlats {
			hq = append(hq, intQueueItem{vec: hf, ptr: 0})
		}
		for len(hq) > 0 {
			cur := hq[0]
			hq = hq[1:]
			st = append(st, cur.vec[cur.ptr])
			if cur.ptr+1 < len(cur.vec) {
				cur.ptr++
				hq = append(hq, cur)
			}
		}
		if len(st) > 0 {
			flatStrata = append(flatStrata, st)
		}
	}

	var sq []intQueueItem
	for _, st := range flatStrata {
		sq = append(sq, intQueueItem{vec: st, ptr: 0})
	}
	for len(sq) > 0 && len(c.StratifiedIDs) < c.Cfg.CandidateCap {
		cur := sq[0]
		sq = sq[1:]
		c.StratifiedIDs = append(c.StratifiedIDs, cur.vec[cur.ptr])
		if cur.ptr+1 < len(cur.vec) {
			cur.ptr++
			sq = append(sq, cur)
		}
	}
	c.StratifiedValid = true
	return c.StratifiedIDs
}

// --- A3: SBD-/SBL-Aware BW-Prioritized Greedy Disjoint Curation (+ DPP/Naive Baselines) ---

func (c *SapexV4Controller) pathEstBW(p int, bwRef float64) float64 {
	if ps, ok := c.Graph.PathStats[p]; ok && ps.BWMeasured && ps.BWMbps > 0.01 {
		return ps.BWMbps
	}
	ub := 25.0
	if bwRef > 0.01 {
		ub = 0.85 * bwRef
	}
	for _, de := range c.PathCatalog[p].DirEdges {
		if eb, ok := c.Graph.EdgeBeliefs[de]; ok && !math.IsInf(eb.BWUpper, 0) {
			if eb.BWUpper < ub {
				ub = eb.BWUpper
			}
		}
	}
	return ub
}

func (c *SapexV4Controller) pathEstRTT(p int) float64 {
	if ps, ok := c.Graph.PathStats[p]; ok && ps.Verified {
		if ps.MinRTTWin.HasVal() {
			return ps.MinRTTWin.Value(ps.SRTTMs)
		}
		return ps.SRTTMs
	}
	return 2.0 * c.PriorD0(c.PathCatalog[p])
}

func containsInt(s []int, x int) bool {
	for _, v := range s {
		if v == x {
			return true
		}
	}
	return false
}

func (c *SapexV4Controller) hasMultipleLocalIfaces(ids []int) bool {
	var firstIf uint32
	for _, pid := range ids {
		pi, ok := c.PathCatalog[pid]
		if !ok || pi.LocalIfaceID == 0 {
			continue
		}
		if firstIf == 0 {
			firstIf = pi.LocalIfaceID
		} else if pi.LocalIfaceID != firstIf {
			return true
		}
	}
	return false
}

func (c *SapexV4Controller) selectStaticEdgeDisjoint(k int) []int {
	if len(c.AllCandidateIDs) == 0 || k <= 0 {
		return nil
	}
	multiIf := c.hasMultipleLocalIfaces(c.AllCandidateIDs)
	sel := []int{c.AllCandidateIDs[0]}
	used := make(map[ScionEdge]struct{})
	usedIf := make(map[uint32]struct{})
	if multiIf && c.PathCatalog[sel[0]].LocalIfaceID > 0 {
		usedIf[c.PathCatalog[sel[0]].LocalIfaceID] = struct{}{}
	}
	for _, ue := range c.PathCatalog[sel[0]].UndirEdges {
		if _, br := c.CachedEBridge[ue]; !br {
			used[ue] = struct{}{}
		}
	}
	for len(sel) < k {
		bestP := -1
		bestOv := int(1e9)
		for _, pid := range c.AllCandidateIDs {
			if containsInt(sel, pid) {
				continue
			}
			ov := 0
			pi := c.PathCatalog[pid]
			if multiIf && pi.LocalIfaceID > 0 {
				if _, u := usedIf[pi.LocalIfaceID]; u {
					ov++
				}
			}
			for _, ue := range pi.UndirEdges {
				if _, br := c.CachedEBridge[ue]; !br {
					if _, u := used[ue]; u {
						ov++
					}
				}
			}
			if ov < bestOv {
				bestOv = ov
				bestP = pid
				if ov == 0 {
					break
				}
			}
		}
		if bestP < 0 {
			break
		}
		sel = append(sel, bestP)
		if multiIf && c.PathCatalog[bestP].LocalIfaceID > 0 {
			usedIf[c.PathCatalog[bestP].LocalIfaceID] = struct{}{}
		}
		for _, ue := range c.PathCatalog[bestP].UndirEdges {
			if _, br := c.CachedEBridge[ue]; !br {
				used[ue] = struct{}{}
			}
		}
	}
	return sel
}

func (c *SapexV4Controller) selectOracleWorkingSet(nowMs float64, kEff int) []int {
	avail := make([]int, 0, len(c.AllCandidateIDs))
	for _, pid := range c.AllCandidateIDs {
		pi := c.PathCatalog[pid]
		if nowMs < pi.ExpiryMs && !c.Graph.IsPathQuarantined(pi, nowMs) {
			avail = append(avail, pid)
		}
	}
	sort.Slice(avail, func(i, j int) bool {
		ta, okA := c.OraclePathTruth[avail[i]]
		tb, okB := c.OraclePathTruth[avail[j]]
		ba, bb := 10.0, 10.0
		ra, rb := 50.0, 50.0
		if okA {
			ba, ra = ta.BWMbps, ta.RTTMs
		}
		if okB {
			bb, rb = tb.BWMbps, tb.RTTMs
		}
		if math.Abs(ba-bb) > 1e-3 {
			return ba > bb
		}
		return ra < rb
	})
	var sel []int
	used := make(map[ScionEdge]struct{})
	for pass := 0; pass < 2 && len(sel) < kEff; pass++ {
		if pass == 1 && len(sel) > 0 {
			break
		}
		for _, pid := range avail {
			if len(sel) >= kEff {
				break
			}
			if containsInt(sel, pid) {
				continue
			}
			ov := false
			if pass == 0 {
				for _, ue := range c.PathCatalog[pid].UndirEdges {
					if _, br := c.CachedEBridge[ue]; !br {
						if _, u := used[ue]; u {
							ov = true
							break
						}
					}
				}
				for _, s := range sel {
					if _, sh := c.OracleSharedPairs[MakePathPairKey(pid, s)]; sh {
						ov = true
						break
					}
				}
			}
			if !ov {
				sel = append(sel, pid)
				for _, ue := range c.PathCatalog[pid].UndirEdges {
					if _, br := c.CachedEBridge[ue]; !br {
						used[ue] = struct{}{}
					}
				}
			}
		}
	}
	return sel
}

func (c *SapexV4Controller) curateWorkingSet(healthy []int, draining map[int]struct{}, nowMs float64, profile TrafficProfile) []int {
	kEff := c.Cfg.KMax
	if profile.MaxKCap < kEff {
		kEff = profile.MaxKCap
	}
	pool := make([]int, 0, len(healthy))
	for _, p := range healthy {
		if _, dr := draining[p]; !dr {
			pool = append(pool, p)
		}
	}
	if len(pool) == 0 {
		pool = append(pool, healthy...)
	}

	if len(healthy) == len(c.AllCandidateIDs) {
		c.EBridge = make(map[ScionEdge]struct{}, len(c.CachedEBridge))
		for ue := range c.CachedEBridge {
			c.EBridge[ue] = struct{}{}
		}
	} else {
		c.EBridge = make(map[ScionEdge]struct{})
		for _, ue := range c.PathCatalog[healthy[0]].UndirEdges {
			c.EBridge[ue] = struct{}{}
		}
		for i := 1; i < len(healthy) && len(c.EBridge) > 0; i++ {
			nxt := make(map[ScionEdge]struct{})
			for _, ue := range c.PathCatalog[healthy[i]].UndirEdges {
				if _, ok := c.EBridge[ue]; ok {
					nxt[ue] = struct{}{}
				}
			}
			c.EBridge = nxt
		}
	}

	bwRef := c.Graph.ReferenceBwMbps(nowMs, pool)
	hasDiff := c.Graph.HasBwDifferentiation(nowMs, pool)

	sumBridgeWSBW := 0.0
	wsSet := make(map[int]struct{}, len(c.WorkingSet))
	for _, wp := range c.WorkingSet {
		wsSet[wp] = struct{}{}
	}
	bridgeCoupledWS := make(map[int]struct{})
	if len(c.EBridge) > 0 && len(c.WorkingSet) >= 2 {
		for i := 0; i < len(c.WorkingSet); i++ {
			for j := i + 1; j < len(c.WorkingSet); j++ {
				if c.AreCoupled(c.WorkingSet[i], c.WorkingSet[j], nowMs) {
					bridgeCoupledWS[c.WorkingSet[i]] = struct{}{}
					bridgeCoupledWS[c.WorkingSet[j]] = struct{}{}
				}
			}
		}
		for wp := range bridgeCoupledWS {
			if ps, ok := c.Graph.PathStats[wp]; ok && ps.BWFromData && ps.BWMbps > 0.01 {
				sumBridgeWSBW += ps.BWMbps
			}
		}
	}
	multiIf := c.hasMultipleLocalIfaces(pool)
	effRankBW := func(p int) float64 {
		b := c.pathEstBW(p, bwRef)
		ps, hasPS := c.Graph.PathStats[p]
		// Multi-NIC active-incumbent capacity alignment (100% bypassed on single-NIC -> bit-identical v4.0):
		if multiIf && hasPS && ps.BWFromData && ps.PairBWObs > 0 && !ps.PairConfirmNeeded &&
			ps.PairBWMbps > b && (nowMs-ps.PairBWTs) <= 12000.0 {
			b = ps.PairBWMbps
		}
		if len(c.EBridge) > 0 && sumBridgeWSBW > b {
			if _, coupled := bridgeCoupledWS[p]; coupled {
				if hasPS && ps.BWFromData {
					b = sumBridgeWSBW
				}
			}
		}
		return b
	}
	effRankRTT := func(p int) float64 {
		r := c.pathEstRTT(p)
		if _, inWS := wsSet[p]; inWS && c.Graph.SblFraction(c.PathCatalog[p], nowMs) <= 0.0 {
			if ps, ok := c.Graph.PathStats[p]; ok && ps.Verified {
				r *= 0.85
			}
		}
		return r
	}
	bwTier := func(s, maxS float64) int {
		if maxS <= 1e-9 {
			return 0
		}
		r := s / maxS
		if r >= 0.70 {
			return 0
		}
		if r >= 0.45 {
			return 1
		}
		if r >= 0.25 {
			return 2
		}
		return 3
	}

	if len(pool) <= kEff {
		out := append([]int(nil), pool...)
		maxB := 0.0
		for _, p := range out {
			if b := effRankBW(p); b > maxB {
				maxB = b
			}
		}
		sort.SliceStable(out, func(i, j int) bool {
			a, b := out[i], out[j]
			if hasDiff {
				ta, tb := bwTier(effRankBW(a), maxB), bwTier(effRankBW(b), maxB)
				if ta != tb {
					return ta < tb
				}
			}
			ra, rb := c.pathEstRTT(a), c.pathEstRTT(b)
			if ra != rb {
				return ra < rb
			}
			ha, hb := len(c.PathCatalog[a].DirEdges), len(c.PathCatalog[b].DirEdges)
			if ha != hb {
				return ha < hb
			}
			return a < b
		})
		return out
	}

	var verified []int
	for _, p := range pool {
		if ps, ok := c.Graph.PathStats[p]; ok && ps.Verified {
			verified = append(verified, p)
		}
	}
	ranked := append([]int(nil), verified...)
	if len(ranked) == 0 {
		ranked = append([]int(nil), pool...)
	}
	rankScore := make(map[int]float64, len(ranked))
	maxS := 0.0
	for _, p := range ranked {
		sc := effRankBW(p) / (1.0 + 3.0*c.Graph.SblFraction(c.PathCatalog[p], nowMs))
		rankScore[p] = sc
		if sc > maxS {
			maxS = sc
		}
	}
	useBWTier := hasDiff && profile.WDelay < 2.8
	sort.SliceStable(ranked, func(i, j int) bool {
		a, b := ranked[i], ranked[j]
		if useBWTier {
			ta, tb := bwTier(rankScore[a], maxS), bwTier(rankScore[b], maxS)
			if ta != tb {
				return ta < tb
			}
		}
		ra, rb := effRankRTT(a), effRankRTT(b)
		if ra != rb {
			return ra < rb
		}
		ha, hb := len(c.PathCatalog[a].DirEdges), len(c.PathCatalog[b].DirEdges)
		if ha != hb {
			return ha < hb
		}
		return a < b
	})

	if c.Cfg.CurationAlgo == CurationNaiveTopK {
		if len(ranked) > kEff {
			ranked = ranked[:kEff]
		}
		return ranked
	}

	candM := make([]int, 0, 24)
	byIf := make(map[uint32][]int)
	if multiIf {
		var ifOrder []uint32
		for _, p := range ranked {
			ifID := c.PathCatalog[p].LocalIfaceID
			if _, ok := byIf[ifID]; !ok {
				ifOrder = append(ifOrder, ifID)
			}
			byIf[ifID] = append(byIf[ifID], p)
		}
		ptr := make(map[uint32]int, len(ifOrder))
		progressed := true
		for len(candM) < 20 && progressed {
			progressed = false
			for _, ifID := range ifOrder {
				if len(candM) >= 20 {
					break
				}
				vec := byIf[ifID]
				if ptr[ifID] < len(vec) {
					candM = append(candM, vec[ptr[ifID]])
					ptr[ifID]++
					progressed = true
				}
			}
		}
	} else {
		for _, p := range ranked {
			if len(candM) < 20 {
				candM = append(candM, p)
			}
		}
	}
	for _, wp := range c.WorkingSet {
		if len(candM) < 24 && containsInt(pool, wp) && !containsInt(candM, wp) {
			candM = append(candM, wp)
		}
	}

	isPairShared := func(a, b int) bool {
		if trk, ok := c.Graph.PairSBD[MakePathPairKey(a, b)]; ok && trk.State == SbdShared && nowMs < trk.StateExpiryMs {
			return true
		}
		return false
	}
	dstIngressIf := func(pi *ScionPathInfo) uint64 {
		if pi == nil || len(pi.DirEdges) == 0 {
			return 0
		}
		e := pi.DirEdges[len(pi.DirEdges)-1]
		return (uint64(e.ASV) << 16) | uint64(e.IFV)
	}
	type tierASharedInfo struct {
		count        int
		egressIfaces map[uint64]struct{}
		transitASes  map[uint32]struct{}
	}
	collectTierAShared := func(s int, targetIf uint32) tierASharedInfo {
		info := tierASharedInfo{
			egressIfaces: make(map[uint64]struct{}),
			transitASes:  make(map[uint32]struct{}),
		}
		if !multiIf || targetIf == 0 {
			return info
		}
		for pk, trk := range c.Graph.PairSBD {
			if trk.State != SbdShared || nowMs >= trk.StateExpiryMs {
				continue
			}
			other := -1
			if pk.A == s {
				other = pk.B
			} else if pk.B == s {
				other = pk.A
			}
			if other < 0 {
				continue
			}
			opi, okO := c.PathCatalog[other]
			if !okO || opi.LocalIfaceID != targetIf || !c.isTierADisjoint(other, s) {
				continue
			}
			info.count++
			if dif := dstIngressIf(opi); dif != 0 {
				info.egressIfaces[dif] = struct{}{}
			}
			oSrc, oDst := opi.SrcAS(), opi.DstAS
			for _, a := range opi.ASes {
				if a != oSrc && a != oDst {
					info.transitASes[a] = struct{}{}
				}
			}
		}
		return info
	}
	if multiIf && c.Cfg.CurationAlgo != CurationGreedyDisjoint {
		for _, wp := range c.WorkingSet {
			if len(candM) >= 24 {
				break
			}
			wpi, okW := c.PathCatalog[wp]
			if !okW || wpi.LocalIfaceID == 0 {
				continue
			}
			wpIf := wpi.LocalIfaceID
			vec, okV := byIf[wpIf]
			if !okV {
				continue
			}
			wpDif := dstIngressIf(wpi)
			for _, s := range c.WorkingSet {
				if s == wp || len(candM) >= 24 {
					continue
				}
				if !c.isTierADisjoint(wp, s) || !isPairShared(wp, s) {
					continue
				}
				if collectTierAShared(s, wpIf).count >= 2 {
					continue
				}
				altDiffEg, altAny := -1, -1
				for _, alt := range vec {
					if containsInt(candM, alt) || isPairShared(alt, s) {
						continue
					}
					if altAny < 0 {
						altAny = alt
					}
					aDif := dstIngressIf(c.PathCatalog[alt])
					if wpDif != 0 && aDif != 0 && aDif != wpDif {
						altDiffEg = alt
						break
					}
				}
				pick := altDiffEg
				if pick < 0 {
					pick = altAny
				}
				if pick >= 0 && len(candM) < 24 {
					candM = append(candM, pick)
				}
			}
		}
	}

	if c.Cfg.CurationAlgo == CurationDppV32 {
		return c.curateDppBaseline(candM, kEff, nowMs, bwRef)
	}

	// Headline v4.0 (Occam's Razor pruned): SBD- & SBL-aware BW-Prioritized Greedy Disjoint
	maxCandBW := 0.0
	for _, p := range candM {
		sblPen := 1.0
		if c.Cfg.CurationAlgo != CurationGreedyDisjoint {
			sblPen = 1.0 / (1.0 + 3.0*c.Graph.SblFraction(c.PathCatalog[p], nowMs))
		}
		if v := effRankBW(p) * sblPen; v > maxCandBW {
			maxCandBW = v
		}
	}
	sel := []int{candM[0]}
	used := make(map[ScionEdge]struct{})
	usedIf := make(map[uint32]struct{})
	usedTransitAS := make(map[uint32]struct{})
	recordSelResources := func(pid int) {
		pi := c.PathCatalog[pid]
		if multiIf && pi.LocalIfaceID > 0 {
			usedIf[pi.LocalIfaceID] = struct{}{}
		}
		for _, ue := range pi.UndirEdges {
			if _, br := c.EBridge[ue]; !br {
				used[ue] = struct{}{}
			}
		}
		if multiIf {
			dstAS := pi.DstAS
			for _, a := range pi.ASes {
				if a != dstAS {
					usedTransitAS[a] = struct{}{}
				}
			}
		}
	}
	recordSelResources(sel[0])
	for len(sel) < kEff {
		bestP := -1
		bestOv := int(1e9)
		bestShEg := int(1e9)
		bestTier := int(1e9)
		bestASOv := int(1e9)
		bestRTT := 1e18
		bestHops := int(1e9)
		for _, p := range candM {
			if containsInt(sel, p) {
				continue
			}
			ov := 0
			shEgressOv := 0
			piP := c.PathCatalog[p]
			pIf := piP.LocalIfaceID
			if multiIf && pIf > 0 {
				if _, u := usedIf[pIf]; u {
					ov++
				}
			}
			for _, ue := range piP.UndirEdges {
				if _, br := c.EBridge[ue]; !br {
					if _, u := used[ue]; u {
						ov++
					}
				}
			}
			asOv := 0
			if multiIf {
				dstAS := piP.DstAS
				for _, a := range piP.ASes {
					if a != dstAS {
						if _, u := usedTransitAS[a]; u {
							asOv++
						}
					}
				}
			}
			if c.Cfg.CurationAlgo != CurationGreedyDisjoint {
				hasAltTierA := false
				if multiIf && pIf > 0 {
					for _, q := range candM {
						if containsInt(sel, q) || c.PathCatalog[q].LocalIfaceID != pIf {
							continue
						}
						shAny := false
						for _, s := range sel {
							if isPairShared(q, s) {
								shAny = true
								break
							}
						}
						if !shAny {
							hasAltTierA = true
							break
						}
					}
				}
				for _, s := range sel {
					if multiIf && c.isTierADisjoint(p, s) {
						info := collectTierAShared(s, pIf)
						if info.count > 0 && info.count < 2 && hasAltTierA {
							if isPairShared(p, s) {
								ov += 2
							} else {
								if dif := dstIngressIf(piP); dif != 0 {
									if _, okE := info.egressIfaces[dif]; okE {
										shEgressOv++
									}
								}
								pSrc, pDst := piP.SrcAS(), piP.DstAS
								for _, a := range piP.ASes {
									if a != pSrc && a != pDst {
										if _, okA := info.transitASes[a]; okA {
											asOv++
										}
									}
								}
							}
						}
					} else if isPairShared(p, s) {
						ov += 2
					}
				}
			}
			sblPen := 1.0
			if c.Cfg.CurationAlgo != CurationGreedyDisjoint {
				sblPen = 1.0 / (1.0 + 3.0*c.Graph.SblFraction(piP, nowMs))
			}
			tier := 0
			if useBWTier {
				tier = bwTier(effRankBW(p)*sblPen, maxCandBW)
			}
			rtt := effRankRTT(p)
			hops := len(piP.DirEdges)
			better := false
			if bestP < 0 {
				better = true
			} else if ov != bestOv {
				better = ov < bestOv
			} else if shEgressOv != bestShEg {
				better = shEgressOv < bestShEg
			} else if tier != bestTier {
				better = tier < bestTier
			} else if asOv != bestASOv {
				better = asOv < bestASOv
			} else if rtt != bestRTT {
				better = rtt < bestRTT
			} else if hops != bestHops {
				better = hops < bestHops
			} else {
				better = p < bestP
			}
			if better {
				bestOv = ov
				bestShEg = shEgressOv
				bestTier = tier
				bestASOv = asOv
				bestRTT = rtt
				bestHops = hops
				bestP = p
			}
		}
		if bestP < 0 {
			break
		}
		sel = append(sel, bestP)
		recordSelResources(bestP)
	}
	if multiIf && c.Cfg.CurationAlgo != CurationGreedyDisjoint && len(sel) >= 2 {
		s0 := sel[0]
		if0 := c.PathCatalog[s0].LocalIfaceID
		if if0 > 0 {
			shPeer := -1
			for j := 1; j < len(sel); j++ {
				sj := sel[j]
				if c.isTierADisjoint(s0, sj) && isPairShared(s0, sj) {
					if collectTierAShared(s0, c.PathCatalog[sj].LocalIfaceID).count < 2 {
						shPeer = sj
						break
					}
				}
			}
			if shPeer >= 0 {
				info0 := collectTierAShared(shPeer, if0)
				if info0.count < 2 {
					restEdges := make(map[ScionEdge]struct{})
					restASes := make(map[uint32]struct{})
					for j := 1; j < len(sel); j++ {
						pj := c.PathCatalog[sel[j]]
						for _, ue := range pj.UndirEdges {
							if _, br := c.EBridge[ue]; !br {
								restEdges[ue] = struct{}{}
							}
						}
						for _, a := range pj.ASes {
							if a != pj.DstAS {
								restASes[a] = struct{}{}
							}
						}
					}
					bestAlt, bestEg, bestT, bestAS := -1, int(1e9), int(1e9), int(1e9)
					bestR := 1e18
					bestH := int(1e9)
					for _, alt := range candM {
						if containsInt(sel, alt) {
							continue
						}
						pa := c.PathCatalog[alt]
						if pa.LocalIfaceID != if0 {
							continue
						}
						bad := false
						for j := 1; j < len(sel); j++ {
							if isPairShared(alt, sel[j]) {
								bad = true
								break
							}
						}
						if !bad {
							for _, ue := range pa.UndirEdges {
								if _, br := c.EBridge[ue]; !br {
									if _, okE := restEdges[ue]; okE {
										bad = true
										break
									}
								}
							}
						}
						if bad {
							continue
						}
						eg := 0
						if aDif := dstIngressIf(pa); aDif != 0 {
							if _, okE := info0.egressIfaces[aDif]; okE {
								eg = 1
							}
						}
						aso := 0
						aSrc, aDst := pa.SrcAS(), pa.DstAS
						for _, a := range pa.ASes {
							if a != aDst {
								if _, okA := restASes[a]; okA {
									aso++
								}
							}
							if a != aSrc && a != aDst {
								if _, okA := info0.transitASes[a]; okA {
									aso++
								}
							}
						}
						sp := 1.0 / (1.0 + 3.0*c.Graph.SblFraction(pa, nowMs))
						tr := 0
						if useBWTier {
							tr = bwTier(effRankBW(alt)*sp, maxCandBW)
						}
						rt := effRankRTT(alt)
						hp := len(pa.DirEdges)
						bet := false
						if bestAlt < 0 {
							bet = true
						} else if eg != bestEg {
							bet = eg < bestEg
						} else if tr != bestT {
							bet = tr < bestT
						} else if aso != bestAS {
							bet = aso < bestAS
						} else if rt != bestR {
							bet = rt < bestR
						} else if hp != bestH {
							bet = hp < bestH
						} else {
							bet = alt < bestAlt
						}
						if bet {
							bestAlt, bestEg, bestT, bestAS, bestR, bestH = alt, eg, tr, aso, rt, hp
						}
					}
					if bestAlt >= 0 {
						sel[0] = bestAlt
					}
				}
			}
		}
	}
	maxSelBW := 0.0
	for _, p := range sel {
		if b := effRankBW(p); b > maxSelBW {
			maxSelBW = b
		}
	}
	sort.SliceStable(sel, func(i, j int) bool {
		a, b := sel[i], sel[j]
		if hasDiff {
			ta, tb := bwTier(effRankBW(a), maxSelBW), bwTier(effRankBW(b), maxSelBW)
			if ta != tb {
				return ta < tb
			}
		}
		ra, rb := c.pathEstRTT(a), c.pathEstRTT(b)
		if ra != rb {
			return ra < rb
		}
		ha, hb := len(c.PathCatalog[a].DirEdges), len(c.PathCatalog[b].DirEdges)
		if ha != hb {
			return ha < hb
		}
		return a < b
	})
	return sel
}

type dppFeatKey struct {
	kind int
	id   uint64
}

func (c *SapexV4Controller) curateDppBaseline(candM []int, kEff int, nowMs, bwRef float64) []int {
	feats := make(map[int]map[dppFeatKey]float64, len(candM))
	for _, p := range candM {
		pi := c.PathCatalog[p]
		phi := math.Sqrt(math.Max(0.05, c.pathEstBW(p, bwRef)/math.Max(1.0, bwRef))) /
			(1.0 + 4.0*c.Graph.SblFraction(pi, nowMs))
		fv := make(map[dppFeatKey]float64)
		sq := 0.0
		for _, ue := range pi.UndirEdges {
			if _, br := c.EBridge[ue]; br {
				continue
			}
			fv[dppFeatKey{0, EdgeKey64(ue)}] = 1.0
			sq += 1.0
		}
		for _, a := range pi.ASes {
			fv[dppFeatKey{1, uint64(a)}] = 0.5
			sq += 0.25
		}
		fv[dppFeatKey{2, uint64(p)}] = 0.25
		sq += 0.0625
		nrm := math.Max(1e-9, math.Sqrt(sq))
		for k, v := range fv {
			fv[k] = phi * v / nrm
		}
		feats[p] = fv
	}
	logdet := func(sub []int) float64 {
		m := len(sub)
		L := make([][]float64, m)
		for i := range L {
			L[i] = make([]float64, m)
		}
		ld := 0.0
		for i := 0; i < m; i++ {
			for j := 0; j <= i; j++ {
				s := 0.0
				if i == j {
					s = 0.15
				}
				fa := feats[sub[i]]
				fb := feats[sub[j]]
				for k, va := range fa {
					if vb, ok := fb[k]; ok {
						s += va * vb
					}
				}
				for k := 0; k < j; k++ {
					s -= L[i][k] * L[j][k]
				}
				if i == j {
					L[i][i] = math.Sqrt(math.Max(1e-12, s))
					ld += 2.0 * math.Log(L[i][i])
				} else {
					L[i][j] = s / L[j][j]
				}
			}
		}
		return ld
	}
	sel := []int{candM[0]}
	for len(sel) < kEff {
		base := logdet(sel)
		bp := -1
		bg := -1e18
		for _, p := range candM {
			if containsInt(sel, p) {
				continue
			}
			tr := append(append([]int(nil), sel...), p)
			g := logdet(tr) - base
			if g > bg {
				bg = g
				bp = p
			}
		}
		if bp < 0 {
			break
		}
		sel = append(sel, bp)
	}
	return sel
}

// --- A3: Synchronous Min-Plus Peeling Discovery Prober ---

func (c *SapexV4Controller) maybeProbe(
	healthy []int,
	draining map[int]struct{},
	active []int,
	nowMs float64,
	profile TrafficProfile,
	dstAS uint32,
	dataBytesSent, shadowBytesSent uint64,
	wsNeedsVerify bool,
) []ProbeOrder {
	if len(healthy) <= 1 || (nowMs-c.Graph.LastShadowProbeMs) < 60.0 {
		return nil
	}
	var outProbes []ProbeOrder
	if wsNeedsVerify {
		for i := 1; i < len(active); i++ {
			wp := active[i]
			pe := c.Graph.GetPath(wp, c.PriorD0(c.PathCatalog[wp]))
			if !pe.Verified && (nowMs-pe.LastProbeMs) >= 250.0 {
				pe.LastProbeMs = nowMs
				outProbes = append(outProbes, ProbeOrder{PathID: wp, PacketPair: false, PairSize: 64})
				c.Graph.ShadowProbesSent++
				c.Graph.DstShadowProbesSent[dstAS]++
				c.Graph.LastShadowProbeMs = nowMs
				c.Graph.NextProbeAllowedMs = nowMs + 250.0
			}
		}
	}
	actSet := make(map[int]struct{}, len(active))
	for _, p := range active {
		actSet[p] = struct{}{}
	}
	var explore []int
	for _, p := range healthy {
		if _, dr := draining[p]; !dr {
			if _, act := actSet[p]; !act {
				explore = append(explore, p)
			}
		}
	}
	if len(explore) == 0 {
		return outProbes
	}

	multiIf := c.hasMultipleLocalIfaces(healthy)
	dstSent := c.Graph.DstShadowProbesSent[dstAS]
	edgeCap := len(c.CachedAllEdges)
	if edgeCap < 28 {
		edgeCap = 28
	}
	if edgeCap > 96 {
		edgeCap = 96
	}
	usePair := c.Cfg.AllowPeerCoop &&
		(profile.Name == "bulk" || profile.Name == "scavenger" || profile.Name == "constant_rate") &&
		len(healthy) > 2
	const pairSz uint32 = 1024
	bytesEach := uint64(64)
	if usePair {
		bytesEach = 4 * uint64(pairSz)
	}
	coldCap := edgeCap
	if coldCap < 48 {
		coldCap = 48
	}
	if 2*len(explore) < coldCap {
		coldCap = 2 * len(explore)
	}
	db := dataBytesSent
	if db < 1 {
		db = 1
	}

	// Multi-NIC active-incumbent self-capacity calibration (100% bypassed on single-NIC -> bit-identical v4.0):
	if multiIf && usePair {
		emittedCal := false
		addedBytes := uint64(0)
		for _, wp := range active {
			if _, dr := draining[wp]; dr {
				continue
			}
			budgetOK := (dstSent < coldCap) || (float64(shadowBytesSent+addedBytes+bytesEach) <= 0.01*float64(db))
			if !budgetOK {
				break
			}
			pe := c.Graph.GetPath(wp, c.PriorD0(c.PathCatalog[wp]))
			needInit := (pe.PairBWObs == 0) && ((nowMs - pe.LastProbeMs) >= 400.0)
			needConfirm := pe.PairConfirmNeeded && ((nowMs - pe.LastProbeMs) >= 120.0)
			needRefresh := (pe.PairBWObs > 0) && !pe.PairConfirmNeeded &&
				(((nowMs - pe.PairBWTs) >= 4000.0) || (pe.ConsecShrunkRounds >= 3 && (nowMs-pe.PairBWTs) >= 1000.0)) &&
				((nowMs - pe.LastProbeMs) >= 1000.0)
			if needInit || needConfirm || needRefresh {
				pe.LastProbeMs = nowMs
				outProbes = append(outProbes, ProbeOrder{PathID: wp, PacketPair: true, PairSize: pairSz})
				c.Graph.ShadowProbesSent++
				c.Graph.DstShadowProbesSent[dstAS]++
				dstSent++
				addedBytes += bytesEach
				c.Graph.LastShadowProbeMs = nowMs
				c.Graph.NextProbeAllowedMs = nowMs + 60.0
				emittedCal = true
			}
		}
		if emittedCal {
			return outProbes
		}
	}

	bwRef := c.Graph.ReferenceBwMbps(nowMs, nil)
	bwDiff := c.Graph.HasBwDifferentiation(nowMs, nil)
	hiThr, elimThr := 0.0, 0.0
	if bwRef > 0.01 && bwDiff {
		hiThr = 0.55 * bwRef
		elimThr = 0.45 * bwRef
	}

	hiEdges := make(map[ScionEdge]struct{})
	hiDisj := 0
	if hiThr > 0.0 {
		for _, ap := range active {
			if ps, ok := c.Graph.PathStats[ap]; ok && ps.BWMeasured {
				apBW := ps.BWMbps
				if multiIf && ps.BWFromData && ps.PairBWObs > 0 && !ps.PairConfirmNeeded &&
					(nowMs-ps.PairBWTs) <= 12000.0 && ps.PairBWMbps > apBW {
					apBW = ps.PairBWMbps
				}
				if apBW >= hiThr {
					ov := false
					for _, ue := range c.PathCatalog[ap].UndirEdges {
						if _, br := c.EBridge[ue]; !br {
							if _, used := hiEdges[ue]; used {
								ov = true
								break
							}
						}
					}
					if !ov {
						hiDisj++
						for _, ue := range c.PathCatalog[ap].UndirEdges {
							if _, br := c.EBridge[ue]; !br {
								hiEdges[ue] = struct{}{}
							}
						}
					}
				}
			}
		}
	}

	anyConfirm := false
	for _, p := range explore {
		if ps, ok := c.Graph.PathStats[p]; ok && ps.PairConfirmNeeded && (nowMs-ps.LastProbeMs) >= 120.0 {
			anyConfirm = true
			break
		}
	}

	verifiedIfaces := make(map[uint32]struct{})
	anyUnseenIface := false
	if multiIf {
		for _, p := range healthy {
			ifID := c.PathCatalog[p].LocalIfaceID
			if ifID == 0 {
				continue
			}
			if ps, ok := c.Graph.PathStats[p]; ok && ps.Verified {
				verifiedIfaces[ifID] = struct{}{}
			}
		}
		for _, p := range explore {
			ifID := c.PathCatalog[p].LocalIfaceID
			if ifID > 0 {
				if _, ok := verifiedIfaces[ifID]; !ok {
					anyUnseenIface = true
					break
				}
			}
		}
	}

	targetDisj := c.Cfg.KMax
	if profile.MaxKCap < targetDisj {
		targetDisj = profile.MaxKCap
	}
	if 2 < targetDisj {
		targetDisj = 2
	}
	needMore := anyConfirm || ((dstSent < edgeCap) && (anyUnseenIface || (!bwDiff && len(explore) >= 4) || (bwDiff && hiDisj < targetDisj)))
	interval := 300.0
	if needMore && dstSent < 96 {
		interval = 60.0
	}
	if (nowMs - c.Graph.LastShadowProbeMs) < interval {
		return outProbes
	}
	if !needMore && hiDisj >= targetDisj {
		c.Graph.NextProbeAllowedMs = nowMs + 1200.0
		return outProbes
	}
	c.Graph.NextProbeAllowedMs = nowMs + interval

	if dstSent >= coldCap && float64(shadowBytesSent+bytesEach) > 0.01*float64(db) {
		return outProbes
	}

	burst := 1
	if needMore && len(explore) >= 6 && dstSent < 80 {
		burst = 4
	}
	testedTick := make(map[ScionEdge]struct{})
	probedIfTick := make(map[uint32]struct{})
	for b := 0; b < burst; b++ {
		bestP := -1
		bestSc := -1e18
		for _, p := range explore {
			ps, hasPS := c.Graph.PathStats[p]
			if hasPS && ps.PairConfirmNeeded {
				if b == 0 && (nowMs-ps.LastProbeMs) >= 120.0 {
					sc := 20000.0 + ps.PairBWMbps
					if sc > bestSc {
						bestSc = sc
						bestP = p
					}
				}
				continue
			}
			if hasPS && (nowMs-ps.LastProbeMs) < 2000.0 {
				continue
			}
			pi := c.PathCatalog[p]
			if len(pi.DirEdges) == 0 {
				continue
			}
			if c.Cfg.UseRandomProbe || !c.Cfg.RK.EnablePeeling {
				sc := c.Graph.RNG.Uniform(0.0, 1.0)
				if !hasPS || !ps.Verified {
					sc += 10.0
				}
				if sc > bestSc {
					bestSc = sc
					bestP = p
				}
				continue
			}
			if _, opq := c.Graph.OpaqueSlowPIDs[p]; opq {
				continue
			}
			hasNar := false
			unkCnt, unseenCnt, disjUnk := 0, 0, 0
			for _, de := range pi.DirEdges {
				eb, hasEB := c.Graph.EdgeBeliefs[de]
				if elimThr > 0.0 && hasEB && !math.IsInf(eb.BWUpper, 0) && eb.BWUpper < elimThr {
					hasNar = true
					break
				}
				isHiE := hiThr > 0.0 && hasEB && eb.BWLower >= hiThr
				if !isHiE {
					unkCnt++
					_, tested := testedTick[de]
					_, inHi := hiEdges[UndirectedEdge(de)]
					if !tested && !inHi {
						disjUnk++
					}
				}
				if !hasEB || eb.ProbeCnt == 0 {
					unseenCnt++
				}
			}
			if hasNar {
				continue
			}
			isDisj := true
			for _, ue := range pi.UndirEdges {
				if _, br := c.EBridge[ue]; !br {
					if _, inHi := hiEdges[ue]; inHi {
						isDisj = false
						break
					}
				}
			}
			var sc float64
			if hiThr > 0.0 && unkCnt == 0 && isDisj {
				sc = 10000.0
				if !hasPS || !ps.BWMeasured {
					sc += 500.0
				}
			} else {
				// Min-plus peeling optimality: prefer FEWEST unknown/total edges first (minimizes min-plus
				// masking & multi-hop dispersion compression), with indicator bonuses for unseen & disjoint edges!
				sc = 2000.0/(float64(unkCnt)+0.5) + 500.0/(float64(len(pi.DirEdges))+1.0)
				if unseenCnt > 0 {
					sc += 400.0
				}
				if disjUnk > 0 {
					sc += 200.0
				}
				if isDisj {
					sc += 400.0
				}
			}
			if multiIf && pi.LocalIfaceID > 0 {
				_, verIf := verifiedIfaces[pi.LocalIfaceID]
				_, prbIf := probedIfTick[pi.LocalIfaceID]
				if !verIf && !prbIf {
					sc += 3000.0
				}
			}
			if sc > bestSc {
				bestSc = sc
				bestP = p
			}
		}
		if bestP < 0 {
			break
		}
		pe := c.Graph.GetPath(bestP, c.PriorD0(c.PathCatalog[bestP]))
		pe.LastProbeMs = nowMs
		outProbes = append(outProbes, ProbeOrder{PathID: bestP, PacketPair: usePair, PairSize: pairSz})
		c.Graph.ShadowProbesSent++
		c.Graph.DstShadowProbesSent[dstAS]++
		if multiIf && c.PathCatalog[bestP].LocalIfaceID > 0 {
			probedIfTick[c.PathCatalog[bestP].LocalIfaceID] = struct{}{}
		}
		for _, e := range c.PathCatalog[bestP].DirEdges {
			ee := c.Graph.GetEdge(e)
			ee.LastProbeMs = nowMs
			ee.ProbeCnt++
			testedTick[e] = struct{}{}
		}
		c.Graph.LastShadowProbeMs = nowMs
	}
	return outProbes
}

// --- Plane D: W_rx Admission Gate & Slew-Limited Waterfill ---

func (c *SapexV4Controller) passesRwndGate(pb int, admitted []int, isCBR bool, rwndPkts, pktB uint32, sfs map[int]SubflowRuntime) bool {
	if !c.Cfg.RK.EnableWrxGate || c.Cfg.SchedAlgo != SchedSapexWrx || isCBR || rwndPkts == 0 || len(admitted) == 0 {
		return true
	}
	psB, okB := c.Graph.PathStats[pb]
	if !okB || !psB.Verified {
		return false
	}
	tauBMin := 2.0 * c.PriorD0(c.PathCatalog[pb])
	if psB.MinRTTWin.HasVal() {
		tauBMin = psB.MinRTTWin.Value(tauBMin)
	}
	tauB := math.Max(tauBMin, psB.SRTTMs)
	pbF := float64(pktB)
	if pbF < 1.0 {
		pbF = 1.0
	}
	minTauAdm := 1e18
	sumFastRate := 0.0
	for _, a := range admitted {
		psA, okA := c.Graph.PathStats[a]
		tauAMin := 2.0 * c.PriorD0(c.PathCatalog[a])
		if okA && psA.MinRTTWin.HasVal() {
			tauAMin = psA.MinRTTWin.Value(tauAMin)
		}
		tauA := tauAMin
		if okA && psA.SRTTMs > tauA {
			tauA = psA.SRTTMs
		}
		if tauA < minTauAdm {
			minTauAdm = tauA
		}
		if tauA < tauB {
			bwA := 0.0
			if okA && psA.BWMeasured {
				bwA = psA.BWMbps
			}
			if sfA, ok := sfs[a]; ok && sfA.TotalAcked >= 8 {
				bwA = math.Max(bwA, sfA.DeliveryRateBMs*8.0/1000.0)
			}
			rA := 10.0 / math.Max(2.0, tauA)
			if bwA > 0.01 {
				rA = (bwA * 125.0) / pbF
			}
			sumFastRate += rA
		}
	}
	if tauB > 1.15*minTauAdm {
		return (sumFastRate * tauB) <= c.Cfg.RK.WrxSafety*float64(rwndPkts)
	}
	return true
}

func (c *SapexV4Controller) admitWorkingSet(nowMs float64, isCBR bool, rwndPkts, pktBytes uint32, profile TrafficProfile, sfs map[int]SubflowRuntime) []int {
	if len(c.WorkingSet) == 0 {
		return nil
	}
	anc := c.WorkingSet[0]
	admitted := []int{anc}
	if profile.Name == "interactive" {
		if psA, ok := c.Graph.PathStats[anc]; ok && psA.Verified &&
			(psA.QStandMs > 15.0 || psA.LossEWMA > 0.01) {
			for i := 1; i < len(c.WorkingSet); i++ {
				pid := c.WorkingSet[i]
				if c.AreCoupled(anc, pid, nowMs) {
					continue
				}
				if c.passesRwndGate(pid, admitted, isCBR, rwndPkts, pktBytes, sfs) {
					admitted = append(admitted, pid)
					break
				}
			}
		}
		return admitted
	}
	for i := 1; i < len(c.WorkingSet); i++ {
		pid := c.WorkingSet[i]
		if c.passesRwndGate(pid, admitted, isCBR, rwndPkts, pktBytes, sfs) {
			admitted = append(admitted, pid)
		}
	}
	return admitted
}

func (c *SapexV4Controller) solveWaterfill(active []int, nowMs, demandMbps, floorFrac float64, profile TrafficProfile) {
	k := len(active)
	if k == 0 {
		clear(c.Weights)
		return
	}
	if k == 1 {
		clear(c.Weights)
		c.Weights[active[0]] = 1.0
		clear(c.Rates)
		c.Rates[active[0]] = demandMbps
		return
	}
	pots := make(map[int]float64, k)
	minPot, minD0, srttMax := 1e18, 1e18, 10.0
	for _, p := range active {
		pi := c.PathCatalog[p]
		ps := c.Graph.PathStats[p]
		d0 := c.PriorD0(pi)
		q, jit, loss := 0.0, 0.5, 0.0
		srtt := 2.0 * d0
		cHat := math.Max(1.0, demandMbps/float64(k))
		if ps != nil {
			d0 = ps.D0Ms
			q = ps.QEWMAms
			jit = ps.JitterMs
			loss = ps.LossEWMA
			srtt = ps.SRTTMs
			if ps.BWMeasured {
				cHat = math.Max(0.05, ps.BWMbps)
			}
		}
		prevR, hasPrev := c.Rates[p]
		if !hasPrev {
			prevR = demandMbps / float64(k)
		}
		pot := profile.WDelay*(d0+q) + profile.WJitter*jit + 200.0*loss +
			40.0*c.Graph.SblFraction(pi, nowMs) + prevR/cHat
		if profile.Name == "constant_rate" && ps != nil && ps.BWMeasured && (prevR/cHat) > 0.78 {
			exc := (prevR / cHat) - 0.78
			pot += 80.0 * (exc * exc) / 0.04
		}
		pots[p] = pot
		if pot < minPot {
			minPot = pot
		}
		if d0 < minD0 {
			minD0 = d0
		}
		if srtt > srttMax {
			srttMax = srtt
		}
	}

	xOld := make(map[int]float64, k)
	sOld := 0.0
	for _, p := range active {
		v, ok := c.Weights[p]
		if !ok {
			v = 1.0 / float64(k)
		}
		xOld[p] = v
		sOld += v
	}
	if sOld <= 0.0 {
		sOld = 1.0
	}
	for _, p := range active {
		xOld[p] /= sOld
	}

	dtMs := 200.0
	if c.LastWfMs > -1e8 {
		dtMs = math.Max(10.0, nowMs-c.LastWfMs)
	}
	eta := c.Cfg.Kappa * math.Min(1.0, dtMs/math.Max(srttMax, 10.0))
	dSc := math.Max(15.0, minD0)

	y := make(map[int]float64, k)
	sy := 0.0
	for _, p := range active {
		arg := clampFloat(eta*(pots[p]-minPot)/dSc, -4.0, 4.0)
		v := xOld[p] * math.Exp(-arg)
		y[p] = v
		sy += v
	}
	if sy <= 0.0 {
		sy = 1.0
	}
	tv := 0.0
	for _, p := range active {
		y[p] /= sy
		tv += 0.5 * math.Abs(y[p]-xOld[p])
	}
	gam := 1.0
	if tv > 1e-12 {
		gam = math.Min(1.0, c.Cfg.BSlew/tv)
	}
	rem := math.Max(0.0, 1.0-float64(k)*floorFrac)
	clear(c.Weights)
	clear(c.Rates)
	sx := 0.0
	x := make(map[int]float64, k)
	for _, p := range active {
		v := rem*(xOld[p]+gam*(y[p]-xOld[p])) + floorFrac
		x[p] = v
		sx += v
	}
	if sx <= 0.0 {
		sx = 1.0
	}
	for _, p := range active {
		c.Weights[p] = x[p] / sx
		c.Rates[p] = demandMbps * c.Weights[p]
	}
	c.LastWfMs = nowMs
}

// --- A1 + A2: Anytime-Valid Hybrid SBD ---

type chipSeriesRaw struct {
	valid bool
	lvl   []float64
	slp   []float64
	mask  []bool
}

func (c *SapexV4Controller) extractChipsNonCircular(p int, t0Shifted float64, L int, chipMs float64) chipSeriesRaw {
	var cs chipSeriesRaw
	ring, ok := c.Graph.LockInRings[p]
	if !ok || len(ring.Buckets()) == 0 {
		return cs
	}
	bMs := ring.BucketMs()
	se := make([]float64, L)
	sl := make([]float64, L)
	ce := make([]int, L)
	cl := make([]int, L)
	for _, bk := range ring.Buckets() {
		ts := (float64(bk.BID) + 0.5) * bMs
		rel := (ts - t0Shifted) / chipMs
		if rel >= 0.0 && rel < float64(L) {
			n := int(rel)
			frac := rel - float64(n)
			if frac < 0.50 {
				se[n] += bk.SumQ
				ce[n] += bk.CntQ
			} else {
				sl[n] += bk.SumQ
				cl[n] += bk.CntQ
			}
		}
	}
	filled := 0
	cs.lvl = make([]float64, L)
	cs.slp = make([]float64, L)
	cs.mask = make([]bool, L)
	for n := 0; n < L; n++ {
		tc := ce[n] + cl[n]
		if tc > 0 {
			filled++
			cs.mask[n] = true
			cs.lvl[n] = (se[n] + sl[n]) / float64(tc)
			if ce[n] > 0 && cl[n] > 0 {
				cs.slp[n] = (sl[n] / float64(cl[n])) - (se[n] / float64(ce[n]))
			}
		}
	}
	cs.valid = filled >= 8
	return cs
}

type ringTrace struct {
	owd     []float64
	ecn     []float64
	obsCov  []uint8
	obsFrac float64
}

func (c *SapexV4Controller) extractPassiveRing(p int, nowMs float64, maxTicks int) ringTrace {
	var rt ringTrace
	ring, ok := c.Graph.LockInRings[p]
	if !ok || len(ring.Buckets()) == 0 {
		return rt
	}
	bks := ring.Buckets()
	bMs := ring.BucketMs()
	endBID := int64(math.Floor(nowMs / bMs))
	startBID := endBID - int64(maxTicks) + 1
	if bks[0].BID > startBID {
		startBID = bks[0].BID
	}
	length := int(endBID - startBID + 1)
	if length < 80 {
		return rt
	}
	rt.owd = make([]float64, length)
	rt.ecn = make([]float64, length)
	rt.obsCov = make([]uint8, length)
	obsCnt := 0
	for _, bk := range bks {
		if bk.BID >= startBID && bk.BID <= endBID && bk.CntQ > 0 {
			idx := int(bk.BID - startBID)
			rt.owd[idx] = bk.SumQ / float64(bk.CntQ)
			if bk.CntECN > 0 {
				rt.ecn[idx] = bk.SumECN / float64(bk.CntECN)
			}
			rt.obsCov[idx] = 1
			obsCnt++
		}
	}
	rt.obsFrac = float64(obsCnt) / float64(length)
	lastQ, lastE := 0.0, 0.0
	seen := false
	for i := 0; i < length; i++ {
		if rt.obsCov[i] != 0 {
			lastQ = rt.owd[i]
			lastE = rt.ecn[i]
			seen = true
		} else if seen {
			rt.owd[i] = lastQ
			rt.ecn[i] = lastE
		}
	}
	return rt
}

func (c *SapexV4Controller) computeSelfPower(ep *LockInEpoch, pid int, cs chipSeriesRaw) {
	if !cs.valid {
		return
	}
	myRow := ep.AssignedRow[pid]
	mySign := ep.AssignedSign[pid]
	var nuis, pool []int
	for _, op := range ep.Paths {
		if op != pid {
			nuis = append(nuis, ep.AssignedRow[op])
		}
	}
	for _, wr := range c.W16 {
		if !containsInt(nuis, wr) {
			pool = append(pool, wr)
		}
	}
	eLvl := ComputeV4EValue(cs.lvl, cs.mask, c.H16, myRow, mySign, pool, nuis, 0.08)
	eSlp, rmsSlp := ComputeV4EValueShiftedWithRMS(cs.slp, cs.mask, c.H16, myRow, mySign, pool, nuis, 0.08, -1, 0)
	eSelf := 0.15*eLvl + 0.85*eSlp
	sp := c.Graph.getSelfPower(pid)
	sp.MpSelf.Update(eSelf)
	sp.RecentLogE = append(sp.RecentLogE, math.Log(math.Max(1e-6, eSelf)))
	if len(sp.RecentLogE) > 24 {
		sp.RecentLogE = sp.RecentLogE[1:]
	}
	sp.RecentRMS = append(sp.RecentRMS, rmsSlp)
	if len(sp.RecentRMS) > 12 {
		sp.RecentRMS = sp.RecentRMS[1:]
	}
}

func hasDirEdge(edges []ScionEdge, target ScionEdge) bool {
	for _, e := range edges {
		if e == target {
			return true
		}
	}
	return false
}

func (c *SapexV4Controller) applySharedLocalization(pi, pj int, nowMs float64) bool {
	pI := c.PathCatalog[pi]
	pJ := c.PathCatalog[pj]
	var sharedD []ScionEdge
	for _, de := range pI.DirEdges {
		if _, br := c.EBridge[UndirectedEdge(de)]; !br && hasDirEdge(pJ.DirEdges, de) {
			sharedD = append(sharedD, de)
		}
	}
	if len(sharedD) > 0 {
		c.Graph.UpdateEdgeSuspicion(sharedD, nowMs)
		c.Graph.SBDSBLAvoidances++
		return true
	}
	return false
}

func (c *SapexV4Controller) applyDisjointExoneration(pi, pj int, nowMs float64) {
	pI := c.PathCatalog[pi]
	pJ := c.PathCatalog[pj]
	for _, de := range pI.DirEdges {
		if _, br := c.EBridge[UndirectedEdge(de)]; !br && hasDirEdge(pJ.DirEdges, de) {
			c.Graph.ExonerateEdge(de, nowMs, 0.30)
		}
	}
}

// isTierADisjoint checks Layer-0 strict Tier-A topological disjointness (distinct OS NIC +
// distinct SrcAS + zero shared border edges + zero shared transit ASes). Fails closed when LocalIfaceID == 0.
func (c *SapexV4Controller) isTierADisjoint(pi, pj int) bool {
	p1, ok1 := c.PathCatalog[pi]
	p2, ok2 := c.PathCatalog[pj]
	if !ok1 || !ok2 {
		return false
	}
	if p1.DstAS != p2.DstAS {
		return false
	}
	if p1.LocalIfaceID == 0 || p2.LocalIfaceID == 0 || p1.LocalIfaceID == p2.LocalIfaceID {
		return false
	}
	s1, s2 := p1.SrcAS(), p2.SrcAS()
	if s1 == 0 || s2 == 0 || s1 == s2 {
		return false
	}
	a, b := 0, 0
	for a < len(p1.UndirEdges) && b < len(p2.UndirEdges) {
		if p1.UndirEdges[a] == p2.UndirEdges[b] {
			return false
		}
		if p1.UndirEdges[a].Less(p2.UndirEdges[b]) {
			a++
		} else {
			b++
		}
	}
	// Exact non-destination AS disjointness (s1 != s2 already checked above; also rejects
	// Path B transiting through Path A's SrcAS and vice versa!).
	for _, as1 := range p1.ASes {
		if as1 == p1.DstAS {
			continue
		}
		for _, as2 := range p2.ASes {
			if as2 == p2.DstAS {
				continue
			}
			if as1 == as2 {
				return false
			}
		}
	}
	return true
}

func (c *SapexV4Controller) pathMinRttMs(pid int) float64 {
	ps, ok := c.Graph.PathStats[pid]
	if !ok {
		return 40.0
	}
	if ps.MinRTTWin.HasVal() {
		return ps.MinRTTWin.Value(ps.SRTTMs)
	}
	return ps.SRTTMs
}

type slowVetoEval struct {
	valid  bool
	vetoed bool
	owdR   float64
	ecnR   float64
}

func tailObsFrac(tr ringTrace, nO int) float64 {
	if nO <= 0 || len(tr.obsCov) < nO {
		return 0.0
	}
	off := len(tr.obsCov) - nO
	cnt := 0
	for i := off; i < len(tr.obsCov); i++ {
		if tr.obsCov[i] != 0 {
			cnt++
		}
	}
	return float64(cnt) / float64(nO)
}

func (c *SapexV4Controller) evalSlowPassiveVeto(pi, pj int, nowMs, dRTT, thresh float64) slowVetoEval {
	var ev slowVetoEval
	if dRTT > 350.0 {
		return ev
	}
	tiO := c.extractPassiveRing(pi, nowMs, 600)
	tjO := c.extractPassiveRing(pj, nowMs, 600)
	nO := len(tiO.owd)
	if len(tjO.owd) < nO {
		nO = len(tjO.owd)
	}
	if nO < 450 || tailObsFrac(tiO, nO) < 0.75 || tailObsFrac(tjO, nO) < 0.75 {
		return ev
	}
	maxLagT := int(math.Round((dRTT + 120.0) / 10.0))
	if maxLagT < 18 {
		maxLagT = 18
	}
	if maxLagT > 35 {
		maxLagT = 35
	}
	r100Owd := MaxAllLagSlowCorr(tiO.owd, tjO.owd, maxLagT, 10, 0.02)
	r200Owd := MaxAllLagSlowCorr(tiO.owd, tjO.owd, maxLagT, 20, 0.02)
	f100Owd := !math.IsNaN(r100Owd) && !math.IsInf(r100Owd, 0)
	f200Owd := !math.IsNaN(r200Owd) && !math.IsInf(r200Owd, 0)
	owdPow := f100Owd || f200Owd
	if owdPow {
		mx := -1.0
		if f100Owd && r100Owd > mx {
			mx = r100Owd
		}
		if f200Owd && r200Owd > mx {
			mx = r200Owd
		}
		ev.owdR = mx
	}
	ecnPow := false
	ecnOog := false
	if c.Cfg.AllowECN {
		mei, mej := 0.0, 0.0
		offI := len(tiO.ecn) - nO
		offJ := len(tjO.ecn) - nO
		for k := 0; k < nO; k++ {
			mei += tiO.ecn[offI+k]
			mej += tjO.ecn[offJ+k]
		}
		mei /= float64(nO)
		mej /= float64(nO)
		if mei >= 0.01 && mej >= 0.01 {
			r100E := MaxAllLagSlowCorr(tiO.ecn, tjO.ecn, maxLagT, 10, 0.0025)
			r200E := MaxAllLagSlowCorr(tiO.ecn, tjO.ecn, maxLagT, 20, 0.0025)
			f100E := !math.IsNaN(r100E) && !math.IsInf(r100E, 0)
			f200E := !math.IsNaN(r200E) && !math.IsInf(r200E, 0)
			ecnPow = f100E || f200E
			if ecnPow {
				mx := -1.0
				if f100E && r100E > mx {
					mx = r100E
				}
				if f200E && r200E > mx {
					mx = r200E
				}
				ev.ecnR = mx
			}
			ecnOog = HasOogSkewPeak(tiO.ecn, tjO.ecn, 0.005, 0.0025)
		}
	}
	oogHit := HasOogSkewPeak(tiO.owd, tjO.owd, 0.04, 0.02) || ecnOog
	if oogHit {
		ev.valid = true
		ev.vetoed = true
		return ev
	}
	if !owdPow && !ecnPow {
		return ev
	}
	ev.valid = true
	ev.vetoed = (owdPow && ev.owdR >= thresh) || (ecnPow && ev.ecnR >= thresh)
	return ev
}

func (c *SapexV4Controller) stepHybridSbd(active []int, nowMs float64) {
	if c.Cfg.SbdAlgo == SbdDisabled || c.Cfg.SbdAlgo == SbdOracle || len(active) < 2 {
		return
	}

	// v4.1 (CE-10): Continuous 1-second passive revocation guard on active Tier-A soft exoneration leases!
	if c.Cfg.RK.EnableIfaceAwareSbd {
		for i := 0; i < len(active); i++ {
			for j := i + 1; j < len(active); j++ {
				pi, pj := active[i], active[j]
				trk, ok := c.Graph.PairSBD[MakePathPairKey(pi, pj)]
				if !ok {
					continue
				}
				if trk.State == SbdExoneratedDisjoint && trk.IsSoftExon &&
					nowMs < trk.StateExpiryMs && (nowMs-trk.LastSoftRevokeChkMs) >= 1000.0 {
					trk.LastSoftRevokeChkMs = nowMs
					dRTT := math.Abs(c.pathEstRTT(pi) - c.pathEstRTT(pj))
					ev := c.evalSlowPassiveVeto(pi, pj, nowMs, dRTT, c.Cfg.RK.SlowVetoThresh)
					if ev.valid && ev.vetoed {
						trk.State = SbdUnderpoweredUnknown
						trk.StateExpiryMs = nowMs
						trk.IsSoftExon = false
						trk.SoftCleanStreak = 0
						c.Graph.SoftExonRevokes++
						c.Graph.SoftExonVetoes++
						if nowMs < c.Graph.NextLockInAllowedMs {
							c.Graph.NextLockInAllowedMs = nowMs
						}
					}
				}
			}
		}
	}
	var cong []int
	for _, p := range active {
		if ps, ok := c.Graph.PathStats[p]; ok && c.isPathCongested(p, ps, nowMs) {
			cong = append(cong, p)
		}
	}

	// M2: Exonerate shared edges traversed by an ACTIVELY sending UNCONGESTED sibling path (CE-5b)
	if c.Cfg.RK.EnableEdgeExon && len(cong) > 0 {
		bwRefSbd := c.Graph.ReferenceBwMbps(nowMs, active)
		minActiveBW := 2.0
		if bwRefSbd > 0.01 {
			minActiveBW = math.Max(0.5, 0.15*bwRefSbd)
		}
		for _, p := range active {
			if containsInt(cong, p) {
				continue
			}
			if ps, ok := c.Graph.PathStats[p]; ok && ps.Verified && ps.Obs >= 10 &&
				ps.BWFromData && ps.BWCurMbps >= minActiveBW &&
				(nowMs-ps.LastAckMs) <= math.Max(500.0, 4.0*ps.SRTTMs) {
				for _, de := range c.PathCatalog[p].DirEdges {
					if _, br := c.EBridge[UndirectedEdge(de)]; !br {
						c.Graph.ExonerateEdge(de, nowMs, 0.50)
					}
				}
			}
		}
	}

	// Matched SBD baselines: RFC 8382 or UMCC
	if c.Cfg.SbdAlgo == SbdRfc8382 || c.Cfg.SbdAlgo == SbdUmcc {
		if len(cong) < 2 {
			return
		}
		reCur := false
		for i := 0; i < len(cong); i++ {
			for j := i + 1; j < len(cong); j++ {
				pi, pj := cong[i], cong[j]
				trk := c.Graph.getPairSBD(MakePathPairKey(pi, pj))
				if (nowMs - trk.LastPasEvalMs) < 800.0 {
					continue
				}
				trk.LastPasEvalMs = nowMs
				c.Graph.PassiveEvals++
				ti := c.extractPassiveRing(pi, nowMs, 350)
				tj := c.extractPassiveRing(pj, nowMs, 350)
				hit := false
				if c.Cfg.SbdAlgo == SbdRfc8382 {
					hit = Rfc8382Grouped(ti.owd, tj.owd, 10.0)
				} else {
					li := c.Graph.PathStats[pi].LastLossMs
					lj := c.Graph.PathStats[pj].LastLossMs
					hit = li > 0.0 && lj > 0.0 && math.Abs(li-lj) <= 150.0 && (nowMs-math.Max(li, lj)) <= 1200.0
				}
				if hit {
					trk.State = SbdShared
					trk.StateExpiryMs = nowMs + 24000.0
					c.Graph.PassiveConfirmedPairs++
					if c.Graph.FirstSBDConfirmMs < 0.0 {
						c.Graph.FirstSBDConfirmMs = nowMs
					}
					if c.applySharedLocalization(pi, pj, nowMs) {
						reCur = true
					}
				} else {
					trk.State = SbdExoneratedDisjoint
					trk.StateExpiryMs = nowMs + 8000.0
				}
			}
		}
		if reCur {
			c.LastCurateMs = -1e9
		}
		return
	}

	// Headline v4.0 Pure Ville-Exact Anytime-Valid Active Trend-Orthogonal W_16 Lock-In SBD
	// (Passive Z_17 deleted per Invariant #5 DEV kill-switch; UnderpoweredUnknown pairs couple fail-closed via f_c!)
	if !c.Cfg.RK.EnableActiveSbd {
		return
	}
	if c.Graph.HasActiveLockIn {
		if nowMs >= c.Graph.ActiveLockIn.EndMs+c.Graph.ActiveLockIn.DrainMs {
			c.evalActiveLockIn(nowMs)
		}
		return
	}
	if len(cong) < 2 || nowMs < c.Graph.NextLockInAllowedMs {
		return
	}

	anyNeeded := false
	for i := 0; i < len(cong) && !anyNeeded; i++ {
		for j := i + 1; j < len(cong); j++ {
			trk, ok := c.Graph.PairSBD[MakePathPairKey(cong[i], cong[j])]
			if !ok || trk.State == SbdUnderpoweredUnknown || nowMs >= trk.StateExpiryMs {
				anyNeeded = true
				break
			}
		}
	}
	if !anyNeeded {
		return
	}

	maxSRTT, maxD0 := 20.0, 10.0
	for _, p := range cong {
		ps := c.Graph.PathStats[p]
		if ps.SRTTMs > maxSRTT {
			maxSRTT = ps.SRTTMs
		}
		if ps.D0Ms > maxD0 {
			maxD0 = ps.D0Ms
		}
	}
	chipMs := clampFloat(math.Round(1.5*maxD0), 40.0, 60.0)
	c.Graph.LastLockInChipMs = chipMs
	ep := LockInEpoch{
		L:                 16,
		Eps:               c.Cfg.RK.LockInEps,
		ChipMs:            chipMs,
		StartMs:           nowMs,
		EndMs:             nowMs + 16.0*chipMs,
		DrainMs:           math.Max(80.0, 1.3*maxSRTT),
		AssignedRow:       make(map[int]int, 4),
		AssignedSign:      make(map[int]float64, 4),
		PairBaseHalfChips: make(map[PathPairKey]int, 6),
	}
	kUse := len(cong)
	if kUse > 4 {
		kUse = 4
	}
	for idx := 0; idx < kUse; idx++ {
		ep.Paths = append(ep.Paths, cong[idx])
	}

	// v4.1 (CE-10): Strictly F_{e-1}-predictable destination-aligned lag centering for Tier-A pairs!
	// Snapshotted BEFORE drawing random Walsh rows or Rademacher signs -> exact E_{H0}[E] == 1.0!
	if c.Cfg.RK.EnableIfaceAwareSbd {
		maxExtraShiftMs := 0.0
		for i := 0; i < len(ep.Paths); i++ {
			for j := i + 1; j < len(ep.Paths); j++ {
				pa, pb := ep.Paths[i], ep.Paths[j]
				if pa > pb {
					pa, pb = pb, pa
				}
				if c.isTierADisjoint(pa, pb) {
					fwdDiffMs := clampFloat(0.5*(c.pathMinRttMs(pb)-c.pathMinRttMs(pa)), -240.0, 240.0)
					baseHC := int(math.Round(fwdDiffMs / (0.5 * ep.ChipMs)))
					if baseHC < -8 {
						baseHC = -8
					}
					if baseHC > 8 {
						baseHC = 8
					}
					ep.PairBaseHalfChips[PathPairKey{A: pa, B: pb}] = baseHC
					absHC := baseHC
					if absHC < 0 {
						absHC = -absHC
					}
					shiftSpanMs := 0.5 * float64(absHC+2) * ep.ChipMs
					if shiftSpanMs > maxExtraShiftMs {
						maxExtraShiftMs = shiftSpanMs
					}
				}
			}
		}
		if maxExtraShiftMs > 0.0 && maxExtraShiftMs+1.3*maxSRTT > ep.DrainMs {
			ep.DrainMs = maxExtraShiftMs + 1.3*maxSRTT
		}
	}

	rows := append([]int(nil), c.W16...)
	c.Graph.RNG.Shuffle(rows)
	for idx := 0; idx < kUse; idx++ {
		p := ep.Paths[idx]
		ep.AssignedRow[p] = rows[idx]
		ep.AssignedSign[p] = float64(c.Graph.RNG.CoinSign())
	}
	c.Graph.ActiveLockIn = ep
	c.Graph.HasActiveLockIn = true
	c.Graph.LockInEpochsRun++
}

func (c *SapexV4Controller) evalActiveLockIn(nowMs float64) {
	if !c.Graph.HasActiveLockIn {
		return
	}
	ep := c.Graph.ActiveLockIn
	c.Graph.HasActiveLockIn = false

	ser0 := make(map[int]chipSeriesRaw, len(ep.Paths))
	for _, p := range ep.Paths {
		cs := c.extractChipsNonCircular(p, ep.StartMs, ep.L, ep.ChipMs)
		ser0[p] = cs
		c.computeSelfPower(&ep, p, cs)
	}

	np := len(ep.Paths)
	kBonf := c.Cfg.KMax
	if kBonf < 2 {
		kBonf = 2
	}
	if kBonf > 4 {
		kBonf = 4
	}
	nPairsFixed := float64((kBonf * (kBonf - 1)) / 2)
	activeThresh := math.Max(1.0, nPairsFixed) / math.Max(1e-4, c.Cfg.RK.SbdAlpha)
	reCurate := false
	anyUnk := false

	for i := 0; i < np; i++ {
		for j := i + 1; j < np; j++ {
			pi, pj := ep.Paths[i], ep.Paths[j]
			if !ser0[pi].valid || !ser0[pj].valid {
				anyUnk = true
				continue
			}
			trk := c.Graph.getPairSBD(MakePathPairKey(pi, pj))
			ri, rj := ep.AssignedRow[pi], ep.AssignedRow[pj]
			si, sj := ep.AssignedSign[pi], ep.AssignedSign[pj]
			var nuisIJ, poolIJ, nuisJI, poolJI []int
			for _, op := range ep.Paths {
				if op != pj {
					nuisIJ = append(nuisIJ, ep.AssignedRow[op])
				}
				if op != pi {
					nuisJI = append(nuisJI, ep.AssignedRow[op])
				}
			}
			for _, wr := range c.W16 {
				if !containsInt(nuisIJ, wr) {
					poolIJ = append(poolIJ, wr)
				}
				if !containsInt(nuisJI, wr) {
					poolJI = append(poolJI, wr)
				}
			}

			pk := MakePathPairKey(pi, pj)
			baseHC := 0
			if bh, ok := ep.PairBaseHalfChips[pk]; ok {
				if pi < pj {
					baseHC = bh
				} else {
					baseHC = -bh
				}
			}
			lags := trk.MpIJ.Lags()
			eIJ := make([]float64, len(lags))
			eJI := make([]float64, len(lags))
			for li, lag := range lags {
				eIJ[li], eJI[li] = 1.0, 1.0
				effLag := baseHC + lag
				shMs := 0.5 * float64(effLag) * ep.ChipMs
				var ci, cj chipSeriesRaw
				if effLag == 0 {
					ci, cj = ser0[pi], ser0[pj]
				} else {
					ci = c.extractChipsNonCircular(pi, ep.StartMs+shMs, ep.L, ep.ChipMs)
					cj = c.extractChipsNonCircular(pj, ep.StartMs-shMs, ep.L, ep.ChipMs)
				}
				if ci.valid {
					el := ComputeV4EValueShifted(ci.lvl, ci.mask, c.H16, rj, sj, poolIJ, nuisIJ, 0.08, ri, effLag)
					es := ComputeV4EValueShifted(ci.slp, ci.mask, c.H16, rj, sj, poolIJ, nuisIJ, 0.08, ri, effLag)
					eIJ[li] = 0.15*el + 0.85*es
				}
				if cj.valid {
					el := ComputeV4EValueShifted(cj.lvl, cj.mask, c.H16, ri, si, poolJI, nuisJI, 0.08, rj, -effLag)
					es := ComputeV4EValueShifted(cj.slp, cj.mask, c.H16, ri, si, poolJI, nuisJI, 0.08, rj, -effLag)
					eJI[li] = 0.15*el + 0.85*es
				}
			}
			wIJ := trk.MpIJ.Update(eIJ)
			wJI := trk.MpJI.Update(eJI)
			xPair := 0.5 * (wIJ + wJI)

			if xPair >= activeThresh {
				wasNotShared := trk.State != SbdShared
				if wasNotShared {
					c.Graph.LockInConfirmedPairs++
					if c.Graph.FirstSBDConfirmMs < 0.0 {
						c.Graph.FirstSBDConfirmMs = nowMs
					}
				}
				trk.State = SbdShared
				trk.StateExpiryMs = nowMs + 24000.0
				trk.IsSoftExon = false
				trk.SoftCleanStreak = 0
				if c.applySharedLocalization(pi, pj, nowMs) {
					reCurate = true
				}
				if wasNotShared && c.isTierADisjoint(pi, pj) {
					reCurate = true
				}
			} else {
				if trk.State == SbdExoneratedDisjoint && trk.IsSoftExon && nowMs >= trk.StateExpiryMs {
					trk.IsSoftExon = false
					trk.SoftCleanStreak = 0
				}
				spi := c.Graph.getSelfPower(pi)
				spj := c.Graph.getSelfPower(pj)
				recentMeanLogE := func(dq []float64) float64 {
					if len(dq) < 2 {
						return -1.0
					}
					n := len(dq)
					if n > 4 {
						n = 4
					}
					s := 0.0
					for k := len(dq) - n; k < len(dq); k++ {
						s += dq[k]
					}
					return s / float64(n)
				}
				medianSlice := func(src []float64) float64 {
					if len(src) == 0 {
						return 0.25
					}
					v := make([]float64, len(src))
					copy(v, src)
					sort.Float64s(v)
					n := len(v)
					if n%2 == 1 {
						return v[n/2]
					}
					return 0.5 * (v[n/2-1] + v[n/2])
				}
				maskCov := func(m []bool) float64 {
					if len(m) == 0 {
						return 0.0
					}
					cnt := 0
					for _, b := range m {
						if b {
							cnt++
						}
					}
					return float64(cnt) / float64(len(m))
				}
				spIOk := spi.MpSelf.Wealth() >= 80.0 && recentMeanLogE(spi.RecentLogE) >= 0.45 && maskCov(ser0[pi].mask) >= 0.70
				spJOk := spj.MpSelf.Wealth() >= 80.0 && recentMeanLogE(spj.RecentLogE) >= 0.45 && maskCov(ser0[pj].mask) >= 0.70
				rmsI := medianSlice(spi.RecentRMS)
				rmsJ := medianSlice(spj.RecentRMS)
				rmsParity := (rmsJ <= 1.7*math.Max(rmsI, 0.25)) && (rmsI <= 1.7*math.Max(rmsJ, 0.25))
				dRTT := math.Abs(c.pathEstRTT(pi) - c.pathEstRTT(pj))
				isTierA := c.Cfg.RK.EnableIfaceAwareSbd && c.isTierADisjoint(pi, pj)
				maxCoveredSkew := 1.0 * ep.ChipMs
				if isTierA {
					absHC := baseHC
					if absHC < 0 {
						absHC = -absHC
					}
					maxCoveredSkew = 0.5 * float64(absHC+2) * ep.ChipMs
				}
				activeQuiet := wIJ < 4.0 && wJI < 4.0 &&
					trk.MpIJ.MaxLagWealth() < 40.0 && trk.MpJI.MaxLagWealth() < 40.0
				noContradict := activeQuiet && (dRTT <= maxCoveredSkew)
				oogOk := false
				if spIOk && spJOk && rmsParity && noContradict && trk.MpIJ.Steps() >= 2 {
					tiO := c.extractPassiveRing(pi, nowMs, 600)
					tjO := c.extractPassiveRing(pj, nowMs, 600)
					nO := len(tiO.owd)
					if len(tjO.owd) < nO {
						nO = len(tjO.owd)
					}
					if nO >= 244 && tailObsFrac(tiO, nO) >= 0.85 && tailObsFrac(tjO, nO) >= 0.85 &&
						!HasOogSkewPeak(tiO.owd, tjO.owd, 0.04, 0.02) {
						ecnOog := false
						if c.Cfg.AllowECN {
							mei, mej := 0.0, 0.0
							offI := len(tiO.ecn) - nO
							offJ := len(tjO.ecn) - nO
							for k := 0; k < nO; k++ {
								mei += tiO.ecn[offI+k]
								mej += tjO.ecn[offJ+k]
							}
							mei /= float64(nO)
							mej /= float64(nO)
							if mei >= 0.01 && mej >= 0.01 && HasOogSkewPeak(tiO.ecn, tjO.ecn, 0.005, 0.0025) {
								ecnOog = true
							}
						}
						if !ecnOog {
							if baseHC != 0 {
								evH := c.evalSlowPassiveVeto(pi, pj, nowMs, dRTT, c.Cfg.RK.SlowVetoThresh)
								oogOk = evH.valid && !evH.vetoed
							} else {
								oogOk = true
							}
						}
					}
				}

				// v4.1 (CE-10): Layer 2 Tier-A soft exoneration (veto-only multi-scale 100/200ms OWD/ECN + 2-epoch hysteresis)
				softExonOk := false
				if !oogOk && isTierA && trk.MpIJ.Steps() >= 2 && activeQuiet {
					ev := c.evalSlowPassiveVeto(pi, pj, nowMs, dRTT, c.Cfg.RK.SlowVetoThresh)
					if ev.valid {
						if !ev.vetoed {
							trk.SoftCleanStreak++
							if trk.SoftCleanStreak >= 2 {
								softExonOk = true
							}
						} else {
							trk.SoftCleanStreak = 0
							c.Graph.SoftExonVetoes++
						}
					} else {
						trk.SoftCleanStreak = 0
					}
				} else if !oogOk {
					trk.SoftCleanStreak = 0
				}

				if oogOk || softExonOk {
					if trk.State != SbdExoneratedDisjoint {
						c.Graph.ExoneratedDisjointPairs++
					}
					if softExonOk {
						c.Graph.SoftExoneratedPairs++
					}
					trk.State = SbdExoneratedDisjoint
					trk.IsSoftExon = !oogOk && softExonOk
					trk.LastSoftRevokeChkMs = nowMs
					if oogOk {
						trk.SoftCleanStreak = 0
						trk.StateExpiryMs = nowMs + 20000.0
					} else {
						trk.StateExpiryMs = nowMs + 10000.0
					}
					c.applyDisjointExoneration(pi, pj, nowMs)
				} else {
					anyUnk = true
				}
			}
		}
	}
	if reCurate {
		c.LastCurateMs = -1e9
	}
	c.Graph.LastLockInEndMs = ep.EndMs + ep.DrainMs
	gapMs := c.Graph.RNG.Uniform(300.0, 700.0)
	if anyUnk {
		if c.Graph.LockInEpochsRun < 4 {
			gapMs = 100.0
		} else {
			gapMs = 1200.0
		}
	}
	c.Graph.NextLockInAllowedMs = nowMs + gapMs
}
