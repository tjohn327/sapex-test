package v3core

import (
	"math"
	"sort"
	"sync"
	"sync/atomic"
)

// ---------------------------------------------------------------------------
// 7. Unified SAPEX-NG v3.2 Controller (Path-Count Agnostic, N=1..2880+)
//    With Double-Buffered Copy-On-Write Async Background 1.5s Curation
// ---------------------------------------------------------------------------

// ProbeOrder requests a shadow or packet-pair probe on PathID.
type ProbeOrder struct {
	PathID     int
	PacketPair bool
	PairSize   uint32
}

// ControllerConfig configures a SapexV3Controller instance.
type ControllerConfig struct {
	CcEngine      CcEngineType
	TrafficClass  TrafficClass
	CoexProfile   CoexistenceProfile
	KMax          int
	CandidateCap  int
	AllowRxTS     bool
	AllowECN      bool
	AllowPeerCoop bool
	L4SCapable    bool
	EnableLockIn  bool
	EnableSCMP    bool // Zero-trust default: false!
	TCurateMs     float64
	ExpiryDrainMs float64
	Kappa         float64
	BSlew         float64
	Seed          uint32
}

// DefaultControllerConfig returns the canonical v3.2 production defaults.
func DefaultControllerConfig() ControllerConfig {
	return ControllerConfig{
		CcEngine:      EngineP1MPBBRv3Q,
		TrafficClass:  TrafficAuto,
		CoexProfile:   CoexAuto,
		KMax:          4,
		CandidateCap:  512,
		AllowRxTS:     true,
		AllowECN:      true,
		AllowPeerCoop: true,
		L4SCapable:    false,
		EnableLockIn:  true,
		EnableSCMP:    false,
		TCurateMs:     1500.0,
		ExpiryDrainMs: 1500.0,
		Kappa:         0.22,
		BSlew:         0.22,
		Seed:          42,
	}
}

type asyncCurationJob struct {
	catalogGen  uint64
	curateEpoch uint64
	nowMs       float64
	profile     TrafficProfile
	kMax        int
	anchorID    int
	prevWS      []int
	cands       []int // defensive copy immutable for job
	expiryDrain float64
	catalog     map[int]*ScionPathInfo // immutable snapshot for catalogGen
	cachedBr    map[ScionEdge]struct{}
	allCount    int
	allowCoop   bool
	edges       map[ScionEdge]EdgeBelief
	stats       map[int]PathStatsSnap
	sblEdges    map[ScionEdge]float64
	quarantined map[ScionEdge]QuarantineEntry
}

// PathStatsSnap is a compact, value-copied snapshot of PathStats for lock-free async curation.
type PathStatsSnap struct {
	D0Ms         float64
	QEWMAMs      float64
	JitterMs     float64
	LossEWMA     float64
	ECNEWMA      float64
	BWMbps       float64
	BWMeasured   bool
	Obs          int
	LastTs       float64
	LastAckMs    float64
	LastProbeMs  float64
	FailedProbes int
	Verified     bool
}

type asyncCurationResult struct {
	catalogGen  uint64
	curateEpoch uint64
	curatedAtMs float64
	workingSet  []int
	eBridge     map[ScionEdge]struct{}
}

// SapexV3Controller implements the unified SAPEX-NG v3.2 control plane.
// Safe for single-threaded deterministic execution (default) or with
// double-buffered COW async background curation via EnableAsyncCuration().
type SapexV3Controller struct {
	Cfg   ControllerConfig
	Graph *ScaleFreeInterfaceGraph

	PathCatalog     map[int]*ScionPathInfo
	AllCandidateIDs []int
	StratifiedIDs   []int
	stratifiedPtrs  []*ScionPathInfo
	CachedAllEdges  []ScionEdge
	CachedEBridge   map[ScionEdge]struct{}
	StratifiedValid bool

	WorkingSet []int
	AnchorID   int
	Weights    map[int]float64
	Rates      map[int]float64
	CCState    map[int]*SubflowCcState
	EBridge    map[ScionEdge]struct{}

	LastCurateMs      float64
	LastWfMs          float64
	NCands            int
	CBScale           float64
	CBOverloadSinceMs float64
	CBLastStepMs      float64

	H8  [][]int
	H16 [][]int

	// Double-buffered COW async background curation state
	catalogGen    uint64
	curateEpoch   uint64
	catalogSnap   map[int]*ScionPathInfo
	asyncMu       sync.Mutex
	asyncEnabled  atomic.Bool
	asyncJobCh    chan asyncCurationJob
	asyncStopCh   chan struct{}
	asyncWG       sync.WaitGroup
	asyncInFlight atomic.Bool
	asyncResult   atomic.Pointer[asyncCurationResult]
}

// NewSapexV3Controller constructs a SAPEX-NG v3.2 controller with the given configuration.
func NewSapexV3Controller(c ControllerConfig) *SapexV3Controller {
	if c.KMax <= 0 {
		c.KMax = 4
	}
	if c.CandidateCap <= 0 {
		c.CandidateCap = 512
	}
	if c.TCurateMs <= 0 {
		c.TCurateMs = 1500.0
	}
	if c.ExpiryDrainMs <= 0 {
		c.ExpiryDrainMs = 1500.0
	}
	if c.Kappa <= 0 {
		c.Kappa = 0.22
	}
	if c.BSlew <= 0 {
		c.BSlew = 0.22
	}
	return &SapexV3Controller{
		Cfg:               c,
		Graph:             NewScaleFreeInterfaceGraph(c.Seed, c.AllowRxTS, c.AllowECN, c.AllowPeerCoop),
		PathCatalog:       make(map[int]*ScionPathInfo, 64),
		CachedEBridge:     make(map[ScionEdge]struct{}),
		AnchorID:          -1,
		Weights:           make(map[int]float64, 8),
		Rates:             make(map[int]float64, 8),
		CCState:           make(map[int]*SubflowCcState, 8),
		EBridge:           make(map[ScionEdge]struct{}),
		LastCurateMs:      -1e9,
		LastWfMs:          -1e9,
		NCands:            1,
		CBScale:           1.0,
		CBOverloadSinceMs: -1.0,
		CBLastStepMs:      -1e9,
		H8:                SylvesterHadamard(8),
		H16:               SylvesterHadamard(16),
	}
}

// EnableAsyncCuration launches the dedicated background 1.5s curation goroutine
// using double-buffered copy-on-write snapshots so periodic N=500 curations never
// stall the packet-loop thread (keeping both mean and p95 < 100 us).
// Call Close() when finished to cleanly join the goroutine.
func (c *SapexV3Controller) EnableAsyncCuration() {
	c.asyncMu.Lock()
	defer c.asyncMu.Unlock()
	if c.asyncEnabled.Load() {
		return
	}
	c.asyncJobCh = make(chan asyncCurationJob, 1)
	c.asyncStopCh = make(chan struct{})
	c.asyncInFlight.Store(false)
	c.asyncEnabled.Store(true)
	c.asyncWG.Add(1)
	go c.asyncCurationWorker()
}

// Close stops the background async curation goroutine if active. Safe to call multiple times.
func (c *SapexV3Controller) Close() {
	c.asyncMu.Lock()
	defer c.asyncMu.Unlock()
	if !c.asyncEnabled.Load() {
		return
	}
	c.asyncEnabled.Store(false)
	close(c.asyncStopCh)
	c.asyncWG.Wait()
	c.asyncInFlight.Store(false)
}

func (c *SapexV3Controller) asyncCurationWorker() {
	defer c.asyncWG.Done()
	for {
		select {
		case <-c.asyncStopCh:
			return
		case job := <-c.asyncJobCh:
			ws, eb := runSnapshotCurate(&job)
			c.asyncResult.Store(&asyncCurationResult{
				catalogGen:  job.catalogGen,
				curateEpoch: job.curateEpoch,
				curatedAtMs: job.nowMs,
				workingSet:  ws,
				eBridge:     eb,
			})
			c.asyncInFlight.Store(false)
		}
	}
}

// SetPaths registers the SCION candidate path catalog.
func (c *SapexV3Controller) SetPaths(paths []ScionPathInfo) {
	c.PathCatalog = make(map[int]*ScionPathInfo, len(paths))
	c.AllCandidateIDs = make([]int, 0, len(paths))
	edgeSet := make(map[ScionEdge]struct{}, len(paths)*2)
	for i := range paths {
		cp := paths[i].Clone()
		cp.Finalize()
		for _, de := range cp.DirEdges {
			edgeSet[de] = struct{}{}
		}
		c.AllCandidateIDs = append(c.AllCandidateIDs, cp.PathID)
		c.PathCatalog[cp.PathID] = &cp
	}
	c.CachedAllEdges = make([]ScionEdge, 0, len(edgeSet))
	for e := range edgeSet {
		c.CachedAllEdges = append(c.CachedAllEdges, e)
	}
	c.CachedEBridge = make(map[ScionEdge]struct{})
	if len(c.AllCandidateIDs) > 0 {
		for _, ue := range c.PathCatalog[c.AllCandidateIDs[0]].UndirEdges {
			c.CachedEBridge[ue] = struct{}{}
		}
		for i := 1; i < len(c.AllCandidateIDs) && len(c.CachedEBridge) > 0; i++ {
			nxt := make(map[ScionEdge]struct{}, len(c.CachedEBridge))
			for _, ue := range c.PathCatalog[c.AllCandidateIDs[i]].UndirEdges {
				if _, ok := c.CachedEBridge[ue]; ok {
					nxt[ue] = struct{}{}
				}
			}
			c.CachedEBridge = nxt
		}
	}
	c.EBridge = make(map[ScionEdge]struct{}, len(c.CachedEBridge))
	for k := range c.CachedEBridge {
		c.EBridge[k] = struct{}{}
	}
	c.StratifiedIDs = nil
	c.stratifiedPtrs = nil
	c.StratifiedValid = false
	c.NCands = len(c.AllCandidateIDs)

	// Prune removed PathIDs from active state so dynamic sciond refreshes never leave dangling IDs.
	if len(c.WorkingSet) > 0 {
		pruned := make([]int, 0, len(c.WorkingSet))
		for _, wp := range c.WorkingSet {
			if _, ok := c.PathCatalog[wp]; ok {
				pruned = append(pruned, wp)
			}
		}
		c.WorkingSet = pruned
	}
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

	c.catalogGen++
	c.curateEpoch++
	// Freeze immutable reference snapshot of the catalog for lock-free async curation reads
	c.catalogSnap = c.PathCatalog
	c.asyncResult.Swap(nil)
}

func (c *SapexV3Controller) forceReCurate() {
	c.LastCurateMs = -1e9
	c.curateEpoch++
	c.asyncResult.Swap(nil)
}

// requestReCurate schedules a re-curation without discarding already-completed valid async
// gem-adoption snapshots (eliminates async epoch-starvation during cold-start shadow bursts).
func (c *SapexV3Controller) requestReCurate() {
	c.LastCurateMs = -1e9
}

// PriorD0 returns the cold-start one-way propagation prior in ms.
func (c *SapexV3Controller) PriorD0(p *ScionPathInfo) float64 {
	if p.StaticLatencyMs > 0.0 {
		return math.Max(1.0, p.StaticLatencyMs)
	}
	n := len(p.DirEdges)
	if n < 1 {
		n = 1
	}
	return math.Max(5.0, 8.0*float64(n))
}

// ResolveProfile resolves the effective TrafficProfile (handling TrafficAuto inference).
func (c *SapexV3Controller) ResolveProfile(isCBR, hasDeadline bool, remPkts, sentPkts uint64, pktBytes uint32) TrafficProfile {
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
			if ps.MinRttWin.HasVal() {
				rttE = ps.MinRttWin.Value(ps.SRTTMs)
			}
			pb := float64(pktBytes)
			if pb < 1.0 {
				pb = 1.0
			}
			bdpEst = math.Max(20.0, (ps.BWMbps*125.0*rttE)/pb)
		}
	}
	if remPkts > 0 && remPkts <= uint64(math.Max(80.0, 1.5*bdpEst)) &&
		sentPkts < uint64(2.0*bdpEst) {
		return GetTrafficProfile(TrafficInteractive)
	}
	return GetTrafficProfile(TrafficBulk)
}

// SelectPathWeights executes one control tick across N=1..2880+ candidate paths.
// Returns any requested shadow / packet-pair ProbeOrders.
func (c *SapexV3Controller) SelectPathWeights(
	nowMs float64,
	isCBR bool,
	hasDeadline bool,
	cbrDemandMbps float64,
	rwndPkts uint32,
	pktBytes uint32,
	sentPkts uint64,
	remPkts uint64,
	shadowBytesSent uint64,
	sfs map[int]SubflowRuntime,
) []ProbeOrder {
	var probes []ProbeOrder
	if len(c.AllCandidateIDs) == 0 {
		for k := range c.Weights {
			delete(c.Weights, k)
		}
		return probes
	}

	// N=1 TRUE O(1) FAST PATH!
	if len(c.AllCandidateIDs) == 1 {
		p0 := c.AllCandidateIDs[0]
		pi := c.PathCatalog[p0]
		if nowMs >= pi.ExpiryMs {
			for k := range c.Weights {
				delete(c.Weights, k)
			}
			return probes
		}
		if c.AnchorID != p0 || len(c.Weights) != 1 || c.Weights[p0] != 1.0 {
			c.AnchorID = p0
			c.WorkingSet = []int{p0}
			c.Weights = map[int]float64{p0: 1.0}
			c.NCands = 1
		}
		return probes
	}

	// Static diverse multipath baseline (MPQUIC-OLIA)
	if c.Cfg.CcEngine == EngineMPQUIC_OLIA {
		if len(c.WorkingSet) == 0 {
			k := c.Cfg.KMax
			if len(c.AllCandidateIDs) < k {
				k = len(c.AllCandidateIDs)
			}
			c.WorkingSet = append(c.WorkingSet, c.AllCandidateIDs[0])
			usedE := make(map[ScionEdge]struct{}, 16)
			for _, ue := range c.PathCatalog[c.AllCandidateIDs[0]].UndirEdges {
				if _, isBr := c.CachedEBridge[ue]; !isBr {
					usedE[ue] = struct{}{}
				}
			}
			for len(c.WorkingSet) < k {
				bestP := -1
				bestOv := 1_000_000_000
				for _, pid := range c.AllCandidateIDs {
					if containsInt(c.WorkingSet, pid) {
						continue
					}
					ov := 0
					for _, ue := range c.PathCatalog[pid].UndirEdges {
						if _, isBr := c.CachedEBridge[ue]; !isBr {
							if _, used := usedE[ue]; used {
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
				c.WorkingSet = append(c.WorkingSet, bestP)
				for _, ue := range c.PathCatalog[bestP].UndirEdges {
					if _, isBr := c.CachedEBridge[ue]; !isBr {
						usedE[ue] = struct{}{}
					}
				}
			}
			c.AnchorID = c.WorkingSet[0]
		}
		c.Weights = make(map[int]float64, len(c.WorkingSet))
		liveCnt := 0
		for _, pid := range c.WorkingSet {
			pi, ok := c.PathCatalog[pid]
			if ok && nowMs < pi.ExpiryMs && !c.Graph.IsPathQuarantined(pi, nowMs) {
				liveCnt++
			}
		}
		if liveCnt < 1 {
			liveCnt = 1
		}
		for _, pid := range c.WorkingSet {
			pi, ok := c.PathCatalog[pid]
			if ok && nowMs < pi.ExpiryMs && !c.Graph.IsPathQuarantined(pi, nowMs) {
				c.Weights[pid] = 1.0 / float64(liveCnt)
			}
		}
		return probes
	}

	cands := c.getStratified()
	c.NCands = len(cands)
	profile := c.ResolveProfile(isCBR, hasDeadline, remPkts, sentPkts, pktBytes)

	// Harvest completed async COW curation snapshot in O(K) if epoch & catalog generation match
	if c.asyncEnabled.Load() {
		if snap := c.asyncResult.Swap(nil); snap != nil &&
			snap.catalogGen == c.catalogGen &&
			snap.curateEpoch == c.curateEpoch &&
			snap.curatedAtMs > c.LastCurateMs {
			if len(snap.workingSet) > 0 {
				snapOK := true
				for _, wp := range snap.workingSet {
					pi, ok := c.PathCatalog[wp]
					if !ok || nowMs >= pi.ExpiryMs || (pi.ExpiryMs-nowMs) <= c.Cfg.ExpiryDrainMs ||
						c.Graph.IsPathQuarantined(pi, nowMs) {
						snapOK = false
						break
					}
				}
				if snapOK {
					c.WorkingSet = append(c.WorkingSet[:0], snap.workingSet...)
					c.AnchorID = c.WorkingSet[0]
					c.EBridge = snap.eBridge
					c.LastCurateMs = snap.curatedAtMs
				}
			}
		}
	}

	// O(K) fast-path validity check on current working set
	wsHealthy := len(c.WorkingSet) > 0
	if wsHealthy {
		for _, wp := range c.WorkingSet {
			pi, ok := c.PathCatalog[wp]
			if !ok || nowMs >= pi.ExpiryMs || (pi.ExpiryMs-nowMs) <= c.Cfg.ExpiryDrainMs ||
				c.Graph.IsPathQuarantined(pi, nowMs) {
				wsHealthy = false
				break
			}
		}
	}
	curateDue := (!wsHealthy) || ((nowMs - c.LastCurateMs) >= c.Cfg.TCurateMs)
	probeDue := (len(cands) > len(c.WorkingSet)) && (nowMs >= c.Graph.NextProbeAllowedMs)

	// In async mode: when working_set is healthy and only a periodic 1.5s refresh is due,
	// dispatch a COW snapshot job to the background goroutine and stay on the O(K) fast path!
	if c.asyncEnabled.Load() && wsHealthy && curateDue && !probeDue {
		c.dispatchAsyncCuration(cands, nowMs, profile)
		curateDue = false
	}

	if !curateDue && !probeDue {
		bwRefWS := c.Graph.ReferenceBwMbps(nowMs, c.WorkingSet)
		hasDiffWS := c.Graph.HasBwDifferentiation(nowMs, c.WorkingSet)
		anc := c.WorkingSet[0]
		admitted := make([]int, 0, len(c.WorkingSet))
		admitted = append(admitted, anc)
		if profile.Name == "interactive" {
			if psA, ok := c.Graph.PathStats[anc]; ok && psA.Verified &&
				(psA.QStandMs > 15.0 || psA.LossEWMA > 0.01) {
				for i := 1; i < len(c.WorkingSet); i++ {
					pid := c.WorkingSet[i]
					if exp, ok := c.Graph.LatentPairs[MakePathPairKey(anc, pid)]; ok && nowMs < exp {
						continue
					}
					if c.PassesRwndGate(pid, anc, isCBR, rwndPkts, pktBytes, sfs) {
						admitted = append(admitted, pid)
						break
					}
				}
			}
		} else {
			for i := 1; i < len(c.WorkingSet); i++ {
				pid := c.WorkingSet[i]
				ps, ok := c.Graph.PathStats[pid]
				if !isCBR && rwndPkts > 0 && (!ok || !ps.Verified) {
					continue
				}
				if c.PassesRwndGate(pid, anc, isCBR, rwndPkts, pktBytes, sfs) {
					admitted = append(admitted, pid)
				}
			}
		}
		demand := cbrDemandMbps
		floorF := 0.003
		if !isCBR {
			totBms := 0.0
			for _, pid := range admitted {
				if ce, ok := c.CCState[pid]; ok {
					totBms += ce.RateBMs
				}
			}
			demand = math.Max(0.5, totBms*8.0/1000.0)
			floorF = 0.01
		}
		c.solveWaterfill(admitted, nowMs, demand, floorF, profile, bwRefWS, hasDiffWS)
		c.stepLockIn(admitted, nowMs)
		return probes
	}

	nonExpired := make([]int, 0, len(cands))
	healthy := make([]int, 0, len(cands))
	draining := make(map[int]struct{}, 8)
	hasQuar := len(c.Graph.QuarantinedEdges) > 0
	for i, pid := range cands {
		pi := c.stratifiedPtrs[i]
		if nowMs >= pi.ExpiryMs {
			continue
		}
		if (pi.ExpiryMs - nowMs) <= c.Cfg.ExpiryDrainMs {
			draining[pid] = struct{}{}
		}
		nonExpired = append(nonExpired, pid)
		if !hasQuar || !c.Graph.IsPathQuarantined(pi, nowMs) {
			healthy = append(healthy, pid)
		}
	}
	if len(healthy) == 0 {
		if len(nonExpired) == 0 {
			for k := range c.Weights {
				delete(c.Weights, k)
			}
			return probes
		}
		bestP := nonExpired[0]
		bestExp := c.Graph.PathQuarantineExpiry(c.PathCatalog[bestP], nowMs)
		for i := 1; i < len(nonExpired); i++ {
			ex := c.Graph.PathQuarantineExpiry(c.PathCatalog[nonExpired[i]], nowMs)
			if ex < bestExp {
				bestExp = ex
				bestP = nonExpired[i]
			}
		}
		healthy = append(healthy, bestP)
	}

	bwRef := c.Graph.ReferenceBwMbps(nowMs, healthy)
	hasDiff := c.Graph.HasBwDifferentiation(nowMs, healthy)

	scored := make(map[int]PotentialResult)
	needsCurate := curateDue
	if !needsCurate {
		for _, wp := range c.WorkingSet {
			if _, ok := draining[wp]; ok {
				needsCurate = true
				break
			}
		}
	}
	if needsCurate {
		if c.asyncEnabled.Load() && wsHealthy && len(c.WorkingSet) > 0 {
			// Periodic refresh alongside probe tick: offload to background worker!
			c.dispatchAsyncCuration(cands, nowMs, profile)
		} else {
			kEffChk := c.Cfg.KMax
			if profile.MaxKCap < kEffChk {
				kEffChk = profile.MaxKCap
			}
			nonDrainCnt := 0
			anyVerND := false
			for _, pid := range healthy {
				if _, dr := draining[pid]; !dr {
					nonDrainCnt++
					if ps, ok := c.Graph.PathStats[pid]; ok && ps.Verified {
						anyVerND = true
					}
				}
			}
			skipUnver := anyVerND && (nonDrainCnt > kEffChk)
			if skipUnver {
				scored = make(map[int]PotentialResult, 64)
			} else {
				scored = make(map[int]PotentialResult, len(healthy))
			}
			for _, pid := range healthy {
				if skipUnver {
					if ps, ok := c.Graph.PathStats[pid]; !ok || !ps.Verified {
						continue
					}
				}
				pi := c.PathCatalog[pid]
				scored[pid] = c.Graph.PredictPotential(pi, nowMs, profile, c.PriorD0(pi), bwRef, hasDiff)
			}
			c.WorkingSet = c.curate(healthy, draining, nowMs, scored, profile, bwRef, hasDiff)
			if len(c.WorkingSet) == 0 {
				c.AnchorID = -1
			} else {
				c.AnchorID = c.WorkingSet[0]
			}
			c.LastCurateMs = nowMs
		}
	}

	anc := c.WorkingSet[0]
	admitted := make([]int, 0, len(c.WorkingSet))
	admitted = append(admitted, anc)
	if profile.Name == "interactive" {
		if psA, ok := c.Graph.PathStats[anc]; ok && psA.Verified &&
			(psA.QStandMs > 15.0 || psA.LossEWMA > 0.01) {
			for i := 1; i < len(c.WorkingSet); i++ {
				pid := c.WorkingSet[i]
				if exp, ok := c.Graph.LatentPairs[MakePathPairKey(anc, pid)]; ok && nowMs < exp {
					continue
				}
				if c.PassesRwndGate(pid, anc, isCBR, rwndPkts, pktBytes, sfs) {
					admitted = append(admitted, pid)
					break
				}
			}
		}
	} else {
		for i := 1; i < len(c.WorkingSet); i++ {
			pid := c.WorkingSet[i]
			ps, ok := c.Graph.PathStats[pid]
			if !isCBR && rwndPkts > 0 && (!ok || !ps.Verified) {
				if !ok || (nowMs-ps.LastProbeMs) >= 500.0 {
					peN := c.Graph.GetPath(pid, c.PriorD0(c.PathCatalog[pid]))
					peN.LastProbeMs = nowMs
					probes = append(probes, ProbeOrder{PathID: pid, PacketPair: c.Cfg.AllowPeerCoop, PairSize: 512})
					c.Graph.ShadowProbesSent++
				}
				continue
			}
			if c.PassesRwndGate(pid, anc, isCBR, rwndPkts, pktBytes, sfs) {
				admitted = append(admitted, pid)
			}
		}
	}

	demand := cbrDemandMbps
	floorF := 0.003
	if !isCBR {
		totBms := 0.0
		for _, pid := range admitted {
			if ce, ok := c.CCState[pid]; ok {
				totBms += ce.RateBMs
			}
		}
		demand = math.Max(0.5, totBms*8.0/1000.0)
		floorF = 0.01
	}
	c.solveWaterfill(admitted, nowMs, demand, floorF, profile, bwRef, hasDiff)

	dstAS := c.PathCatalog[anc].DstAS
	probes = c.maybeProbe(healthy, draining, admitted, nowMs, scored, profile, dstAS,
		sentPkts*uint64(pktBytes), shadowBytesSent, bwRef, hasDiff, probes)
	c.stepLockIn(admitted, nowMs)
	return probes
}

func (c *SapexV3Controller) dispatchAsyncCuration(cands []int, nowMs float64, profile TrafficProfile) {
	if !c.asyncInFlight.CompareAndSwap(false, true) {
		return
	}
	edges := make(map[ScionEdge]EdgeBelief, len(c.Graph.EdgeBeliefs))
	for k, v := range c.Graph.EdgeBeliefs {
		edges[k] = *v
	}
	stats := make(map[int]PathStatsSnap, len(c.Graph.PathStats))
	for k, ps := range c.Graph.PathStats {
		stats[k] = PathStatsSnap{
			D0Ms:         ps.D0Ms,
			QEWMAMs:      ps.QEWMAMs,
			JitterMs:     ps.JitterMs,
			LossEWMA:     ps.LossEWMA,
			ECNEWMA:      ps.ECNEWMA,
			BWMbps:       ps.BWMbps,
			BWMeasured:   ps.BWMeasured,
			Obs:          ps.Obs,
			LastTs:       ps.LastTs,
			LastAckMs:    ps.LastAckMs,
			LastProbeMs:  ps.LastProbeMs,
			FailedProbes: ps.FailedProbes,
			Verified:     ps.Verified,
		}
	}
	sbls := make(map[ScionEdge]float64, len(c.Graph.SBLEdges))
	for k, v := range c.Graph.SBLEdges {
		sbls[k] = v
	}
	quar := make(map[ScionEdge]QuarantineEntry, len(c.Graph.QuarantinedEdges))
	for k, v := range c.Graph.QuarantinedEdges {
		quar[k] = v
	}
	brCopy := make(map[ScionEdge]struct{}, len(c.CachedEBridge))
	for k := range c.CachedEBridge {
		brCopy[k] = struct{}{}
	}
	job := asyncCurationJob{
		catalogGen:  c.catalogGen,
		curateEpoch: c.curateEpoch,
		nowMs:       nowMs,
		profile:     profile,
		kMax:        c.Cfg.KMax,
		anchorID:    c.AnchorID,
		prevWS:      append([]int(nil), c.WorkingSet...),
		cands:       append([]int(nil), cands...),
		expiryDrain: c.Cfg.ExpiryDrainMs,
		catalog:     c.catalogSnap,
		cachedBr:    brCopy,
		allCount:    len(c.AllCandidateIDs),
		allowCoop:   c.Cfg.AllowPeerCoop,
		edges:       edges,
		stats:       stats,
		sblEdges:    sbls,
		quarantined: quar,
	}
	select {
	case c.asyncJobCh <- job:
	default:
		c.asyncInFlight.Store(false)
	}
}

// GetPacingModFactor returns the active Walsh-Hadamard Lock-In pacing modulation multiplier.
func (c *SapexV3Controller) GetPacingModFactor(pid int, nowMs float64) float64 {
	if !c.Graph.HasActiveLockIn {
		return 1.0
	}
	ep := &c.Graph.ActiveLockIn
	if nowMs < ep.StartMs || nowMs >= ep.EndMs {
		return 1.0
	}
	code, ok := ep.Codes[pid]
	if !ok {
		return 1.0
	}
	idx := int((nowMs - ep.StartMs) / ep.ChipMs)
	if idx >= ep.L {
		idx = ep.L - 1
	}
	if idx < 0 {
		idx = 0
	}
	return 1.0 + ep.Eps*float64(code[idx])
}

// GetCbrRateScale evaluates the RFC 8084 circuit breaker rate scale for C5 Constant-Rate datagrams.
func (c *SapexV3Controller) GetCbrRateScale(nowMs float64, isCBR, hasDeadline bool) float64 {
	if !isCBR || len(c.Weights) == 0 {
		return 1.0
	}
	profile := c.ResolveProfile(true, hasDeadline, 0, 0, 1400)
	if !profile.CircuitBreaker {
		return 1.0
	}
	pids := make([]int, 0, len(c.Weights))
	for pid := range c.Weights {
		pids = append(pids, pid)
	}
	sort.Ints(pids)
	wSum, lSum := 0.0, 0.0
	for _, pid := range pids {
		w := c.Weights[pid]
		if ps, ok := c.Graph.PathStats[pid]; ok && w > 0.0 {
			wSum += w
			lSum += w * math.Max(ps.LossEWMA, ps.RoundLossEWMA)
		}
	}
	if wSum <= 0.0 {
		return c.CBScale
	}
	aggLoss := lSum / wSum
	if aggLoss > 0.05 {
		if c.CBOverloadSinceMs < 0.0 {
			c.CBOverloadSinceMs = nowMs
		} else if (nowMs-c.CBOverloadSinceMs) >= 500.0 && (nowMs-c.CBLastStepMs) >= 500.0 {
			c.CBScale = math.Max(0.25, c.CBScale*0.80)
			c.CBLastStepMs = nowMs
		}
	} else {
		c.CBOverloadSinceMs = -1.0
		if c.CBScale < 1.0 && aggLoss < 0.01 && (nowMs-c.CBLastStepMs) >= 1000.0 {
			c.CBScale = math.Min(1.0, c.CBScale*1.08)
			c.CBLastStepMs = nowMs
		}
	}
	return c.CBScale
}

// ChooseCleanReturnPath selects a clean return path when reverse-path queuing exceeds threshold.
func (c *SapexV3Controller) ChooseCleanReturnPath(fwdPID int, nowMs float64) int {
	if !c.Cfg.AllowRxTS || !c.Cfg.AllowPeerCoop {
		return fwdPID
	}
	ps, ok := c.Graph.PathStats[fwdPID]
	if !ok || !ps.Verified {
		return fwdPID
	}
	minR := ps.SRTTMs
	if ps.MinRttWin.HasVal() {
		minR = ps.MinRttWin.Value(ps.SRTTMs)
	}
	revTh := math.Max(10.0, 0.28*minR)
	rbUntil, hasHold := c.Graph.RevBadUntil[fwdPID]
	inHold := hasHold && nowMs < rbUntil
	if !inHold {
		if hasHold {
			ps.RevQMs *= 0.25
			delete(c.Graph.RevBadUntil, fwdPID)
		}
		if ps.RevQMs < revTh {
			return fwdPID
		}
		c.Graph.RevBadUntil[fwdPID] = nowMs + 15000.0
	}
	fwdPI, okFwd := c.PathCatalog[fwdPID]
	if !okFwd {
		return fwdPID
	}
	dstAS := fwdPI.DstAS
	bestAlt := fwdPID
	bestSc := math.Inf(1)
	for p, pps := range c.Graph.PathStats {
		if p == fwdPID || !pps.Verified {
			continue
		}
		pi, ok := c.PathCatalog[p]
		if !ok || pi.DstAS != dstAS {
			continue
		}
		if c.Graph.IsPathQuarantined(pi, nowMs) {
			continue
		}
		sc := pps.SRTTMs + 3.0*pps.RevQMs
		if sc < bestSc || (sc == bestSc && p < bestAlt) {
			bestSc = sc
			bestAlt = p
		}
	}
	return bestAlt
}

// EnsureCcState retrieves or initializes per-subflow CC state (with safe disjoint warm-start IW).
func (c *SapexV3Controller) EnsureCcState(
	pid int, sf SubflowRuntime, rwndPkts uint32, allSFs map[int]SubflowRuntime,
) *SubflowCcState {
	if ce, ok := c.CCState[pid]; ok {
		return ce
	}
	ce := NewSubflowCcState(sf.MinRTTMs, sf.PktBytes, c.Cfg.L4SCapable)
	if pit, ok := c.Graph.PathStats[pid]; ok && pit.Verified && pit.BWMeasured &&
		pit.QStandMs < math.Max(3.5, 1.5*pit.JitterMs) && pit.LossEWMA < 0.005 {
		if candPI, okCand := c.PathCatalog[pid]; okCand {
			disjOK := true
			candUE := candPI.UndirEdges
			for opid, osf := range allSFs {
				if opid == pid || osf.Inflight <= 4 {
					continue
				}
				oPI, okO := c.PathCatalog[opid]
				if !okO {
					continue
				}
				if hasIntersectionSorted(candUE, oPI.UndirEdges) {
					disjOK = false
					break
				}
			}
			if disjOK {
				minR := sf.MinRTTMs
				if pit.MinRttWin.HasVal() {
					minR = pit.MinRttWin.Value(sf.MinRTTMs)
				}
				pb := float64(sf.PktBytes)
				if pb < 1.0 {
					pb = 1.0
				}
				bdpP := (pit.BWMbps * 125.0 * math.Max(4.0, minR)) / pb
				rwLim := 64.0
				if rwndPkts > 0 {
					rwLim = 0.25 * float64(rwndPkts)
				}
				iw := math.Max(10.0, math.Min(64.0, math.Min(0.35*bdpP, rwLim)))
				ce.Cwnd = iw
				ce.WMax = iw
				denom := math.Max(4.0, minR)
				ce.RateBMs = math.Max((2.0*float64(sf.PktBytes))/denom, (iw*float64(sf.PktBytes))/denom)
			}
		}
	}
	c.CCState[pid] = ce
	return ce
}

// OnAck ingests an ACK event into the shared graph, Lock-In SBD, and active CC engine.
func (c *SapexV3Controller) OnAck(
	pid int,
	nowMs float64,
	rttMs float64,
	relOWDMs float64,
	ecnMarked bool,
	pktBytes uint32,
	pairBWMbps float64,
	txTimeMs float64,
	isShadow bool,
	isCBR bool,
	hasDeadline bool,
	rwndPkts uint32,
	sentPkts uint64,
	remPkts uint64,
	sf SubflowRuntime,
	allSFs map[int]SubflowRuntime,
	ackedPkts uint32,
) {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return
	}
	pe := c.Graph.Observe(pi, nowMs, false, rttMs, relOWDMs, ecnMarked, pktBytes,
		pairBWMbps, txTimeMs, isShadow, c.PriorD0(pi), ackedPkts)
	if isShadow {
		bwRef := c.Graph.ReferenceBwMbps(nowMs, nil)
		hasDiff := c.Graph.HasBwDifferentiation(nowMs, nil)
		inWS := containsInt(c.WorkingSet, pid)
		kMin := c.Cfg.KMax
		if kMin > 2 {
			kMin = 2
		}
		if inWS || len(c.WorkingSet) < kMin {
			c.requestReCurate()
		} else if hasDiff && c.Cfg.AllowPeerCoop && pairBWMbps > 0.0 && bwRef > 0.01 &&
			pairBWMbps >= 0.55*bwRef {
			hiWS := 0
			for _, wp := range c.WorkingSet {
				if ps, ok := c.Graph.PathStats[wp]; ok && ps.BWMeasured && ps.BWMbps >= 0.45*bwRef {
					hiWS++
				}
			}
			if hiWS < kMin {
				c.requestReCurate()
			}
		}
		return
	}
	if isCBR {
		return
	}

	ce := c.EnsureCcState(pid, sf, rwndPkts, allSFs)
	if ackedPkts > 1 {
		ce.BbrRoundAcked += int(ackedPkts - 1)
	}
	profile := c.ResolveProfile(false, hasDeadline, remPkts, sentPkts, pktBytes)

	if len(c.Weights) >= 2 && (nowMs-c.Graph.LastLockInStepMs) >= 30.0 &&
		c.Cfg.CcEngine != EngineMPQUIC_OLIA {
		c.Graph.LastLockInStepMs = nowMs
		act := make([]int, 0, len(c.Weights))
		for k := range c.Weights {
			act = append(act, k)
		}
		sort.Ints(act)
		c.stepLockIn(act, nowMs)
	}

	nC := c.NCoupled(pid, nowMs)
	rwCap := float64(sf.MaxCwnd)
	if rwndPkts > 0 {
		rwCap = float64(rwndPkts)
	}
	ecnNow := pe.LastAckECN

	if profile.LedbatSlowdown {
		ApplyLedbatAck(ce, sf, pe, nowMs, pktBytes, nC, rwCap, profile)
		return
	}

	switch c.Cfg.CcEngine {
	case EngineP1MPBBRv3Q:
		MPBBRv3QOnAck(ce, sf, pe, nowMs, pktBytes, ecnNow, nC, rwCap, profile, c.Cfg.CoexProfile)
	case EngineMPQUIC_OLIA, EngineV3ExtOliaAdapter:
		grp := make([]int, 0, len(c.Weights))
		grp = append(grp, pid)
		rtts := make(map[int]float64, len(c.Weights))
		for q := range c.Weights {
			if osf, ok := allSFs[q]; ok {
				rtts[q] = osf.SRTTMs
			} else {
				rtts[q] = sf.SRTTMs
			}
			if q == pid {
				continue
			}
			if c.Cfg.CcEngine == EngineMPQUIC_OLIA {
				grp = append(grp, q)
			} else if exp, ok := c.Graph.LatentPairs[MakePathPairKey(pid, q)]; ok && nowMs < exp {
				grp = append(grp, q)
			}
		}
		sort.Ints(grp)
		OliaOnAck(pid, ce, sf, grp, c.CCState, rtts, nowMs, pktBytes, ecnNow, rwCap)
	}

	// C2 Real-Time Media SCReAMv2 smooth ref_wnd cap
	if profile.MediaSmoothAlpha > 0.0 {
		if nowMs < ce.BbrNYHoldUntilMs {
			ce.MediaCwndCap = math.Inf(1)
		} else {
			baseR := sf.MinRTTMs
			if pe.MinRttWin.HasVal() {
				baseR = pe.MinRttWin.Value(sf.MinRTTMs)
			}
			bwM := 10.0
			if pe.BWMeasured {
				bwM = math.Max(0.5, pe.BWMbps)
			}
			pb := float64(pktBytes)
			if pb < 1.0 {
				pb = 1.0
			}
			bdpM := math.Max(16.0, (bwM*125.0*baseR)/pb)
			floorM := math.Max(20.0, 0.75*bdpM)
			mTarget := profile.YieldTargetMs
			qRisingOrECN := (pe.QEWMAMs > pe.QStandMs+2.0) || ecnNow
			if pe.QStandMs >= mTarget && qRisingOrECN && (nowMs-ce.LastMediaRedMs) >= math.Max(10.0, sf.SRTTMs) {
				fac := 1.0 - profile.MediaSmoothAlpha
				curCap := math.Min(ce.Cwnd, ce.MediaCwndCap)
				ce.MediaCwndCap = math.Max(floorM, curCap*fac)
				ce.Cwnd = math.Min(ce.Cwnd, ce.MediaCwndCap)
				ce.LastMediaRedMs = nowMs
			} else if pe.QStandMs < mTarget && isFinite(ce.MediaCwndCap) {
				ce.MediaCwndCap = math.Min(rwCap, ce.MediaCwndCap+1.0/math.Max(ce.MediaCwndCap, 4.0))
				if ce.MediaCwndCap >= 1.5*bdpM {
					ce.MediaCwndCap = math.Inf(1)
				}
			}
			if isFinite(ce.MediaCwndCap) {
				ce.Cwnd = math.Min(ce.Cwnd, ce.MediaCwndCap)
				denom := math.Max(4.0, sf.SRTTMs)
				ce.RateBMs = math.Min(ce.RateBMs,
					math.Max((2.0*float64(pktBytes))/denom, (ce.MediaCwndCap*float64(pktBytes))/denom))
			}
		}
	}
}

// OnLoss ingests a packet loss event into the shared graph and active CC engine.
func (c *SapexV3Controller) OnLoss(
	pid int,
	nowMs float64,
	txTimeMs float64,
	pktBytes uint32,
	isCBR bool,
	hasDeadline bool,
	sentPkts uint64,
	remPkts uint64,
) {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return
	}
	pe := c.Graph.Observe(pi, nowMs, true, -1.0, math.NaN(), false, pktBytes, -1.0, txTimeMs, false, c.PriorD0(pi), 1)
	if isCBR {
		return
	}
	ce, ok := c.CCState[pid]
	if !ok {
		return
	}
	profile := c.ResolveProfile(false, hasDeadline, remPkts, sentPkts, pktBytes)
	if profile.LedbatSlowdown {
		ApplyLedbatLoss(ce, pe, nowMs, txTimeMs, pktBytes)
		return
	}
	nC := c.NCoupled(pid, nowMs)
	switch c.Cfg.CcEngine {
	case EngineP1MPBBRv3Q:
		MPBBRv3QOnLoss(ce, pe, nowMs, txTimeMs, pktBytes, nC, c.Cfg.CoexProfile)
	case EngineMPQUIC_OLIA, EngineV3ExtOliaAdapter:
		OliaOnLoss(ce, pe.SRTTMs, nowMs, txTimeMs, pktBytes)
	}
}

// OnScmpInterfaceDown handles SCMP ExternalInterfaceDown (ignored under zero-trust default!).
func (c *SapexV3Controller) OnScmpInterfaceDown(ue ScionEdge, nowMs float64) {
	if !c.Cfg.EnableSCMP {
		return
	}
	c.Graph.QuarantineEdge(ue, nowMs, 5000.0)
	c.forceReCurate()
}

// OnPathSilence handles causal consecutive-PTO failover with sibling-ACK-aware edge exclusion.
func (c *SapexV3Controller) OnPathSilence(pid int, nowMs float64, pktBytes uint32) bool {
	if c.NCands <= 1 {
		if ce, ok := c.CCState[pid]; ok {
			ce.Cwnd = math.Max(4.0, 0.5*ce.Cwnd)
			ce.SSThresh = ce.Cwnd
			rtt := 40.0
			if ps, ok := c.Graph.PathStats[pid]; ok {
				rtt = math.Max(4.0, ps.SRTTMs)
			}
			ce.RateBMs = math.Max((2.0*float64(pktBytes))/rtt, (ce.Cwnd*float64(pktBytes))/rtt)
		}
		return false
	}
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return false
	}
	suspects := make([]ScionEdge, 0, len(pi.DirEdges))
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
	c.forceReCurate()
	return true
}

// OnShadowProbeTimeout increments failed probe count for pid.
func (c *SapexV3Controller) OnShadowProbeTimeout(pid int) {
	pi, ok := c.PathCatalog[pid]
	if !ok {
		return
	}
	pe := c.Graph.GetPath(pid, c.PriorD0(pi))
	pe.FailedProbes++
}

// NCoupled returns the number of active subflows currently coupled with pid.
func (c *SapexV3Controller) NCoupled(pid int, nowMs float64) int {
	if c.Cfg.CcEngine == EngineMPQUIC_OLIA {
		if len(c.Weights) < 1 {
			return 1
		}
		return len(c.Weights)
	}
	n := 1
	for q := range c.Weights {
		if q == pid {
			continue
		}
		if exp, ok := c.Graph.LatentPairs[MakePathPairKey(pid, q)]; ok && nowMs < exp {
			n++
		}
	}
	return n
}

// EstimateMemoryBytes returns an estimate of controller + shared graph RAM usage in bytes.
func (c *SapexV3Controller) EstimateMemoryBytes() int {
	sz := 512 + c.Graph.EstimateMemoryBytes()
	sz += len(c.PathCatalog) * (8 + 160 + 128)
	sz += len(c.CCState) * (8 + 384 + 32)
	sz += (cap(c.AllCandidateIDs) + cap(c.StratifiedIDs) + cap(c.WorkingSet)) * 8
	sz += (len(c.Weights) + len(c.Rates)) * (8 + 8 + 32)
	sz += (len(c.CachedAllEdges) + len(c.CachedEBridge) + len(c.EBridge)) * (16 + 48)
	return sz
}

// PassesRwndGate enforces the unified physical receive-window saturation gate.
func (c *SapexV3Controller) PassesRwndGate(
	pb, anc int, isCBR bool, rwndPkts, pktB uint32, sfs map[int]SubflowRuntime,
) bool {
	if isCBR || rwndPkts == 0 {
		return true
	}
	psB, okB := c.Graph.PathStats[pb]
	if !okB || !psB.Verified {
		return false
	}
	psA, okA := c.Graph.PathStats[anc]
	sfA, hasSFA := sfs[anc]
	ceA, hasCEA := c.CCState[anc]

	piA, okPA := c.PathCatalog[anc]
	piB, okPB := c.PathCatalog[pb]
	if !okPA || !okPB {
		return false
	}
	tauA := 2.0 * c.PriorD0(piA)
	if okA && psA.MinRttWin.HasVal() {
		tauA = psA.MinRttWin.Value(tauA)
	}
	tauB := 2.0 * c.PriorD0(piB)
	if psB.MinRttWin.HasVal() {
		tauB = psB.MinRttWin.Value(tauB)
	}
	bwA := 0.0
	if okA && psA.BWMeasured {
		bwA = math.Max(bwA, psA.BWMbps)
	}
	if hasSFA && sfA.TotalAcked >= 8 {
		bwA = math.Max(bwA, sfA.DeliveryRateBMs*8.0/1000.0)
	}
	rAPktsMs := 10.0 / math.Max(4.0, tauA)
	pbF := float64(pktB)
	if pbF < 1.0 {
		pbF = 1.0
	}
	if bwA > 0.01 {
		rAPktsMs = (bwA * 125.0) / pbF
	} else if hasCEA {
		rAPktsMs = math.Max(0.05, ceA.Cwnd/math.Max(4.0, tauA))
	}

	if tauB > tauA+15.0 {
		return (rAPktsMs * tauB) <= 0.80*float64(rwndPkts)
	}
	ancUncong := !okA || (psA.QStandMs < 15.0 && psA.LossEWMA < 0.015)
	ancSat := hasCEA && ceA.Cwnd >= 0.70*float64(rwndPkts)
	if bwA > 0.01 && (rAPktsMs*tauA) > 1.20*float64(rwndPkts) && (ancUncong || ancSat) {
		bwB := 0.0
		if psB.BWMeasured {
			bwB = psB.BWMbps
		}
		if !(tauB < 0.85*tauA && bwB >= 0.70*bwA) {
			return false
		}
	}
	return true
}

func (c *SapexV3Controller) getStratified() []int {
	if c.StratifiedValid {
		return c.StratifiedIDs
	}
	if len(c.AllCandidateIDs) <= c.Cfg.CandidateCap {
		fresh := make([]int, len(c.AllCandidateIDs))
		copy(fresh, c.AllCandidateIDs)
		c.StratifiedIDs = fresh
		c.stratifiedPtrs = make([]*ScionPathInfo, len(c.StratifiedIDs))
		for i, pid := range c.StratifiedIDs {
			c.stratifiedPtrs[i] = c.PathCatalog[pid]
		}
		c.StratifiedValid = true
		return c.StratifiedIDs
	}
	byIn := make(map[ScionEdge]map[ScionEdge][]int, 16)
	inKeys := make([]ScionEdge, 0, 16)
	for _, pid := range c.AllCandidateIDs {
		de := c.PathCatalog[pid].DirEdges
		var ein, eout ScionEdge
		if len(de) > 0 {
			ein = de[0]
			eout = de[len(de)-1]
		}
		mOut, ok := byIn[ein]
		if !ok {
			mOut = make(map[ScionEdge][]int, 16)
			byIn[ein] = mOut
			inKeys = append(inKeys, ein)
		}
		mOut[eout] = append(mOut[eout], pid)
	}
	sort.Slice(inKeys, func(i, j int) bool { return inKeys[i].Less(inKeys[j]) })

	inStreams := make([][]int, 0, len(inKeys))
	for _, ik := range inKeys {
		mOut := byIn[ik]
		outKeys := make([]ScionEdge, 0, len(mOut))
		for ok := range mOut {
			outKeys = append(outKeys, ok)
		}
		sort.Slice(outKeys, func(i, j int) bool { return outKeys[i].Less(outKeys[j]) })
		outB := make([][]int, 0, len(outKeys))
		for _, ok := range outKeys {
			v := mOut[ok]
			sort.Slice(v, func(i, j int) bool {
				sa := len(c.PathCatalog[v[i]].DirEdges)
				sb := len(c.PathCatalog[v[j]].DirEdges)
				if sa != sb {
					return sa < sb
				}
				return v[i] < v[j]
			})
			outB = append(outB, v)
		}
		st := make([]int, 0)
		for idx := 0; ; idx++ {
			added := false
			for _, b := range outB {
				if idx < len(b) {
					st = append(st, b[idx])
					added = true
				}
			}
			if !added {
				break
			}
		}
		inStreams = append(inStreams, st)
	}

	c.StratifiedIDs = make([]int, 0, c.Cfg.CandidateCap)
	for idx := 0; len(c.StratifiedIDs) < c.Cfg.CandidateCap; idx++ {
		added := false
		for _, st := range inStreams {
			if idx < len(st) {
				c.StratifiedIDs = append(c.StratifiedIDs, st[idx])
				added = true
				if len(c.StratifiedIDs) >= c.Cfg.CandidateCap {
					break
				}
			}
		}
		if !added {
			break
		}
	}
	c.stratifiedPtrs = make([]*ScionPathInfo, len(c.StratifiedIDs))
	for i, pid := range c.StratifiedIDs {
		c.stratifiedPtrs[i] = c.PathCatalog[pid]
	}
	c.StratifiedValid = true
	return c.StratifiedIDs
}

type featKey struct {
	kind int
	id   uint64
}

type featEntry struct {
	k featKey
	v float64
}

func featKeyLess(a, b featKey) bool {
	if a.kind != b.kind {
		return a.kind < b.kind
	}
	return a.id < b.id
}

func buildSortedFeatVec(pi *ScionPathInfo, eBridge map[ScionEdge]struct{}, pid int, phi float64) []featEntry {
	fv := make(map[featKey]float64, len(pi.UndirEdges)+len(pi.ASes)+1)
	sq := 0.0
	for _, ue := range pi.UndirEdges {
		if _, isBr := eBridge[ue]; isBr {
			continue
		}
		fv[featKey{0, EdgeKey64(ue)}] = 1.0
		sq += 1.0
	}
	for _, a := range pi.ASes {
		fv[featKey{1, uint64(a)}] = 0.5
		sq += 0.25
	}
	fv[featKey{2, uint64(pid)}] = 0.25
	sq += 0.0625
	nrm := math.Max(1e-9, math.Sqrt(sq))
	out := make([]featEntry, 0, len(fv))
	for k, v := range fv {
		out = append(out, featEntry{k: k, v: phi * v / nrm})
	}
	sort.Slice(out, func(i, j int) bool { return featKeyLess(out[i].k, out[j].k) })
	return out
}

func dotSortedFeat(a, b []featEntry) float64 {
	i, j := 0, 0
	s := 0.0
	for i < len(a) && j < len(b) {
		if a[i].k == b[j].k {
			s += a[i].v * b[j].v
			i++
			j++
		} else if featKeyLess(a[i].k, b[j].k) {
			i++
		} else {
			j++
		}
	}
	return s
}

func (c *SapexV3Controller) curate(
	healthy []int,
	draining map[int]struct{},
	nowMs float64,
	scored map[int]PotentialResult,
	profile TrafficProfile,
	bwRef float64,
	hasDiff bool,
) []int {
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
	safePot := func(p int) float64 {
		if pr, ok := scored[p]; ok {
			return pr.Pot
		}
		pi := c.PathCatalog[p]
		return c.Graph.PredictPotential(pi, nowMs, profile, c.PriorD0(pi), bwRef, hasDiff).Pot
	}
	safeLCB := func(p int) float64 {
		if pr, ok := scored[p]; ok {
			return pr.LCB
		}
		pi := c.PathCatalog[p]
		return c.Graph.PredictPotential(pi, nowMs, profile, c.PriorD0(pi), bwRef, hasDiff).LCB
	}
	// Universal bridge edges computed before early return so N <= K_max never leaks access bridges into SBLEdges
	if len(healthy) == len(c.AllCandidateIDs) {
		c.EBridge = make(map[ScionEdge]struct{}, len(c.CachedEBridge))
		for k := range c.CachedEBridge {
			c.EBridge[k] = struct{}{}
		}
	} else {
		c.EBridge = make(map[ScionEdge]struct{})
		for _, ue := range c.PathCatalog[healthy[0]].UndirEdges {
			c.EBridge[ue] = struct{}{}
		}
		for i := 1; i < len(healthy) && len(c.EBridge) > 0; i++ {
			nxt := make(map[ScionEdge]struct{}, len(c.EBridge))
			for _, ue := range c.PathCatalog[healthy[i]].UndirEdges {
				if _, ok := c.EBridge[ue]; ok {
					nxt[ue] = struct{}{}
				}
			}
			c.EBridge = nxt
		}
	}
	if len(pool) <= kEff {
		sort.Slice(pool, func(i, j int) bool {
			pa, pb := safePot(pool[i]), safePot(pool[j])
			if pa != pb {
				return pa < pb
			}
			return pool[i] < pool[j]
		})
		return pool
	}

	prevWS := make(map[int]struct{}, len(c.WorkingSet))
	for _, wp := range c.WorkingSet {
		prevWS[wp] = struct{}{}
	}
	verified := make([]int, 0, 32)
	for _, p := range pool {
		if ps, ok := c.Graph.PathStats[p]; ok && ps.Verified {
			verified = append(verified, p)
		}
	}
	scorePool := verified
	if len(scorePool) == 0 {
		scorePool = pool
	}
	bestPot := 1e18
	for _, p := range scorePool {
		if pr, ok := scored[p]; ok && pr.Pot < bestPot {
			bestPot = pr.Pot
		}
	}
	if bestPot > 1e17 {
		bestPot = 25.0
	}
	hyst := math.Max(18.0, 0.45*bestPot)

	effPot := func(p int) float64 {
		pot := 1e6
		if pr, ok := scored[p]; ok {
			pot = pr.Pot
		}
		if _, inPrev := prevWS[p]; inPrev {
			if ps, ok := c.Graph.PathStats[p]; ok && ps.LossEWMA < 0.06 &&
				c.Graph.SblFraction(c.PathCatalog[p], nowMs) == 0.0 {
				capOK := (!hasDiff) || (ps.BWMeasured && ps.BWMbps >= 0.45*bwRef)
				if capOK {
					qDisc := 3.0 * math.Min(20.0, ps.QEWMAMs)
					return math.Max(1.0, pot-qDisc-hyst)
				}
			}
		}
		return pot
	}

	candM := make([]int, 0, 16)
	if len(verified) > 0 {
		sort.Slice(verified, func(i, j int) bool {
			pa, pb := effPot(verified[i]), effPot(verified[j])
			if pa != pb {
				return pa < pb
			}
			return verified[i] < verified[j]
		})
		if hasDiff && bwRef > 0.01 && profile.WDelay < 2.8 {
			var hiV, loV []int
			for _, p := range verified {
				ps := c.Graph.PathStats[p]
				if ps.BWMeasured && ps.BWMbps >= 0.45*bwRef {
					hiV = append(hiV, p)
				} else {
					loV = append(loV, p)
				}
			}
			for _, p := range hiV {
				if len(candM) < 16 {
					candM = append(candM, p)
				}
			}
			for _, p := range loV {
				if len(candM) < 16 {
					candM = append(candM, p)
				}
			}
		} else {
			for _, p := range verified {
				if len(candM) < 16 {
					candM = append(candM, p)
				}
			}
		}
	} else {
		tmp := append([]int(nil), pool...)
		sort.Slice(tmp, func(i, j int) bool {
			pa, pb := safeLCB(tmp[i]), safeLCB(tmp[j])
			if pa != pb {
				return pa < pb
			}
			return tmp[i] < tmp[j]
		})
		for _, p := range tmp {
			if len(candM) < 16 {
				candM = append(candM, p)
			}
		}
	}

	anc := candM[0]
	if c.AnchorID >= 0 && c.AnchorID != anc && containsInt(candM, c.AnchorID) {
		ito, okO := c.Graph.PathStats[c.AnchorID]
		itn, okN := c.Graph.PathStats[anc]
		if okO && ito.LossEWMA < 0.06 && c.Graph.SblFraction(c.PathCatalog[c.AnchorID], nowMs) == 0.0 {
			if effPot(c.AnchorID) <= effPot(anc)+math.Max(12.0, 0.15*bestPot) {
				newMuchFaster := okN && itn.BWMeasured && ito.BWMeasured && itn.BWMbps >= 1.8*ito.BWMbps
				if !newMuchFaster {
					anc = c.AnchorID
				}
			}
		}
	}

	// Hypergraph Log-Det features (c.EBridge already updated above)
	minEP := 1e18
	epMap := make(map[int]float64, len(candM))
	for _, p := range candM {
		v := effPot(p)
		epMap[p] = v
		if v < minEP {
			minEP = v
		}
	}
	minEP = math.Max(1.0, minEP)

	feats := make(map[int][]featEntry, len(candM))
	for _, p := range candM {
		pi := c.PathCatalog[p]
		relD := math.Max(0.0, (epMap[p]-minEP)/minEP)
		phi := 1.0 / (1.0 + 1.2*relD + 4.0*c.Graph.SblFraction(pi, nowMs))
		feats[p] = buildSortedFeatVec(pi, c.EBridge, p, phi)
	}

	dot := func(pa, pb int) float64 {
		return dotSortedFeat(feats[pa], feats[pb])
	}
	logdet := func(sub []int) float64 {
		m := len(sub)
		G := make([][]float64, m)
		for i := range G {
			G[i] = make([]float64, m)
		}
		for i := 0; i < m; i++ {
			for j := i; j < m; j++ {
				v := dot(sub[i], sub[j])
				if i == j {
					v += 0.15
				}
				G[i][j] = v
				G[j][i] = v
			}
		}
		return CholeskyLogDet(G)
	}
	isHi := func(p int) bool {
		ps, ok := c.Graph.PathStats[p]
		return hasDiff && ok && ps.BWMeasured && ps.BWMbps >= 0.45*bwRef
	}

	selected := []int{anc}
	usedNonB := make(map[ScionEdge]struct{}, 16)
	for _, ue := range c.PathCatalog[anc].UndirEdges {
		if _, isBr := c.EBridge[ue]; !isBr {
			usedNonB[ue] = struct{}{}
		}
	}
	hiCount := 0
	if isHi(anc) {
		hiCount = 1
	}

	for len(selected) < kEff {
		rem := make([]int, 0, len(candM))
		for _, p := range candM {
			if !containsInt(selected, p) {
				rem = append(rem, p)
			}
		}
		if len(rem) == 0 {
			break
		}
		if hasDiff && hiCount >= 2 {
			var hiRem, secRem []int
			for _, p := range rem {
				if isHi(p) {
					hiRem = append(hiRem, p)
				} else if ps, ok := c.Graph.PathStats[p]; ok && ps.BWMeasured && ps.BWMbps >= 0.25*bwRef {
					secRem = append(secRem, p)
				}
			}
			if len(hiRem) > 0 {
				rem = hiRem
			} else {
				rem = secRem
			}
			if len(rem) == 0 {
				break
			}
		} else if hasDiff && hiCount >= 1 {
			var hiR []int
			for _, p := range rem {
				if isHi(p) {
					hiR = append(hiR, p)
				}
			}
			if len(hiR) > 0 {
				rem = hiR
			}
		}

		var evalCands []int
		if hasDiff && hiCount >= 2 {
			for _, p := range rem {
				ov := false
				for _, ue := range c.PathCatalog[p].UndirEdges {
					if _, isBr := c.EBridge[ue]; !isBr {
						if _, u := usedNonB[ue]; u {
							ov = true
							break
						}
					}
				}
				if !ov {
					evalCands = append(evalCands, p)
				}
			}
			if len(evalCands) == 0 {
				break
			}
		} else {
			evalCands = rem
		}

		baseLD := logdet(selected)
		bestP := -1
		bestGain := -1e18
		trial := make([]int, len(selected)+1)
		copy(trial, selected)
		for _, p := range evalCands {
			trial[len(selected)] = p
			g := logdet(trial) - baseLD
			if g > bestGain {
				bestGain = g
				bestP = p
			}
		}
		if bestP < 0 {
			break
		}
		selected = append(selected, bestP)
		for _, ue := range c.PathCatalog[bestP].UndirEdges {
			if _, isBr := c.EBridge[ue]; !isBr {
				usedNonB[ue] = struct{}{}
			}
		}
		if isHi(bestP) {
			hiCount++
		}
	}
	return selected
}

// runSnapshotCurate executes the exact Curate() algorithm off the packet thread on an immutable COW snapshot.
func runSnapshotCurate(job *asyncCurationJob) ([]int, map[ScionEdge]struct{}) {
	isQuar := func(pi *ScionPathInfo) bool {
		if len(job.quarantined) == 0 {
			return false
		}
		for _, ue := range pi.UndirEdges {
			if q, ok := job.quarantined[ue]; ok && job.nowMs < q.ExpiryMs {
				return true
			}
		}
		return false
	}
	healthy := make([]int, 0, len(job.cands))
	draining := make(map[int]struct{}, 8)
	for _, pid := range job.cands {
		pi := job.catalog[pid]
		if job.nowMs >= pi.ExpiryMs {
			continue
		}
		if (pi.ExpiryMs - job.nowMs) <= job.expiryDrain {
			draining[pid] = struct{}{}
		}
		if !isQuar(pi) {
			healthy = append(healthy, pid)
		}
	}
	if len(healthy) == 0 {
		return job.prevWS, job.cachedBr
	}
	bws := make([]float64, 0, len(job.stats))
	if len(healthy) <= len(job.stats) {
		for _, pid := range healthy {
			if ps, ok := job.stats[pid]; ok && ps.BWMeasured && ps.BWMbps > 0.01 && (job.nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	} else {
		healthySet := make(map[int]struct{}, len(healthy))
		for _, pid := range healthy {
			healthySet[pid] = struct{}{}
		}
		for pid, ps := range job.stats {
			if _, ok := healthySet[pid]; ok && ps.BWMeasured && ps.BWMbps > 0.01 && (job.nowMs-ps.LastTs) < 20000.0 {
				bws = append(bws, ps.BWMbps)
			}
		}
	}
	bwRef := 0.0
	hasDiff := false
	if len(bws) > 0 {
		sort.Float64s(bws)
		if len(bws) >= 2 {
			med := bws[len(bws)/2]
			hasDiff = bws[len(bws)-1] >= 1.85*math.Max(0.01, med)
			if bws[len(bws)-2] >= 0.45*bws[len(bws)-1] {
				bwRef = bws[len(bws)-2]
			} else {
				bwRef = bws[len(bws)-1]
			}
		} else {
			bwRef = bws[0]
		}
	}

	priorD0 := func(p *ScionPathInfo) float64 {
		if p.StaticLatencyMs > 0.0 {
			return math.Max(1.0, p.StaticLatencyMs)
		}
		n := len(p.DirEdges)
		if n < 1 {
			n = 1
		}
		return math.Max(5.0, 8.0*float64(n))
	}
	sblFrac := func(p *ScionPathInfo) float64 {
		if len(p.UndirEdges) == 0 {
			return 0.0
		}
		hits := 0
		for _, ue := range p.UndirEdges {
			if exp, ok := job.sblEdges[ue]; ok && job.nowMs < exp {
				hits++
			}
		}
		return float64(hits) / float64(len(p.UndirEdges))
	}
	predict := func(pi *ScionPathInfo) PotentialResult {
		sblF := sblFrac(pi)
		sumD0, sumQ, sumZ, varSum := 0.0, 0.0, 0.0, 0.0
		nE := len(pi.DirEdges)
		if nE < 1 {
			nE = 1
		}
		pD0 := priorD0(pi)
		for _, e := range pi.DirEdges {
			ee, ok := job.edges[e]
			if !ok || ee.LastTs < -1e8 {
				sumD0 += math.Max(4.0, pD0/float64(nE))
				varSum += 1.0
			} else {
				edt := math.Max(0.0, job.nowMs-ee.LastTs)
				edec := math.Exp(-edt / 6000.0)
				sumD0 += ee.D0Ms
				sumQ += ee.QMs * edec
				sumZ += ee.ZMs * edec
				varSum += 1.0 / (ee.Obs*math.Exp(-edt/30000.0) + 1.0)
			}
		}
		uncert := math.Sqrt(varSum)
		graphPot := job.profile.WDelay*sumD0 + 3.0*sumQ + sumZ + 60.0*sblF
		bwPen := func(bwVal, dRef float64) float64 {
			if !hasDiff || bwRef <= 0.01 || bwVal <= 0.0 || job.profile.WDelay >= 2.8 {
				return 0.0
			}
			if bwVal >= 0.85*bwRef {
				return 0.0
			}
			ratio := math.Min(8.0, bwRef/math.Max(0.01, bwVal))
			return 1.8 * math.Max(dRef, 15.0) * (ratio - 1.0)
		}
		pe, ok := job.stats[pi.PathID]
		if ok && pe.Verified && (job.nowMs-pe.LastTs) < 15000.0 {
			dt := math.Max(0.0, job.nowMs-pe.LastTs)
			dec := math.Exp(-dt / 6000.0)
			dSc := math.Max(pe.D0Ms, 15.0)
			zDir := dSc * (math.Min(math.Max(0.0, pe.LossEWMA*dec-0.002)/0.025, 5.0) +
				0.6*math.Min((pe.ECNEWMA*dec)/0.05, 4.0) + 2.5*sblF)
			dirPot := job.profile.WDelay*pe.D0Ms + 3.0*(pe.QEWMAMs*dec) + job.profile.WJitter*pe.JitterMs + zDir
			alphaDir := math.Min(1.0, float64(pe.Obs)/(float64(pe.Obs)+2.0))
			pot := alphaDir*dirPot + (1.0-alphaDir)*graphPot
			if pe.BWMeasured {
				pot += bwPen(pe.BWMbps, pe.D0Ms)
			} else if job.allowCoop && hasDiff && (pe.Obs <= 12 || (job.nowMs-pe.LastAckMs) > 1500.0) {
				pot += bwPen(0.35*bwRef, pe.D0Ms)
			}
			ageS := math.Max(0.0, (job.nowMs-math.Max(pe.LastAckMs, pe.LastProbeMs))/1000.0)
			lcb := pot - 16.0*uncert*(0.25+0.75*math.Min(1.0, ageS/4.0))
			return PotentialResult{Pot: pot, LCB: lcb, Uncert: uncert}
		}
		failPen := 0.0
		if ok && pe.FailedProbes > 0 {
			failPen = 500.0 * float64(pe.FailedProbes)
		}
		return PotentialResult{Pot: graphPot + failPen, LCB: graphPot + failPen - 16.0*uncert, Uncert: uncert}
	}

	kEff := job.kMax
	if job.profile.MaxKCap < kEff {
		kEff = job.profile.MaxKCap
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

	anyVerND := false
	for _, pid := range pool {
		if ps, ok := job.stats[pid]; ok && ps.Verified {
			anyVerND = true
			break
		}
	}
	skipUnver := anyVerND && (len(pool) > kEff)
	scored := make(map[int]PotentialResult, 64)
	for _, pid := range healthy {
		if skipUnver {
			if ps, ok := job.stats[pid]; !ok || !ps.Verified {
				continue
			}
		}
		scored[pid] = predict(job.catalog[pid])
	}

	eBridge := job.cachedBr
	if len(healthy) != job.allCount {
		eBridge = make(map[ScionEdge]struct{})
		for _, ue := range job.catalog[healthy[0]].UndirEdges {
			eBridge[ue] = struct{}{}
		}
		for i := 1; i < len(healthy) && len(eBridge) > 0; i++ {
			nxt := make(map[ScionEdge]struct{}, len(eBridge))
			for _, ue := range job.catalog[healthy[i]].UndirEdges {
				if _, ok := eBridge[ue]; ok {
					nxt[ue] = struct{}{}
				}
			}
			eBridge = nxt
		}
	}

	safePot := func(p int) float64 {
		if pr, ok := scored[p]; ok {
			return pr.Pot
		}
		return predict(job.catalog[p]).Pot
	}
	safeLCB := func(p int) float64 {
		if pr, ok := scored[p]; ok {
			return pr.LCB
		}
		return predict(job.catalog[p]).LCB
	}
	if len(pool) <= kEff {
		sort.Slice(pool, func(i, j int) bool {
			pa, pb := safePot(pool[i]), safePot(pool[j])
			if pa != pb {
				return pa < pb
			}
			return pool[i] < pool[j]
		})
		return pool, eBridge
	}

	prevWS := make(map[int]struct{}, len(job.prevWS))
	for _, wp := range job.prevWS {
		prevWS[wp] = struct{}{}
	}
	verified := make([]int, 0, 32)
	for _, p := range pool {
		if ps, ok := job.stats[p]; ok && ps.Verified {
			verified = append(verified, p)
		}
	}
	scorePool := verified
	if len(scorePool) == 0 {
		scorePool = pool
	}
	bestPot := 1e18
	for _, p := range scorePool {
		if pr, ok := scored[p]; ok && pr.Pot < bestPot {
			bestPot = pr.Pot
		}
	}
	if bestPot > 1e17 {
		bestPot = 25.0
	}
	hyst := math.Max(18.0, 0.45*bestPot)
	effPot := func(p int) float64 {
		pot := 1e6
		if pr, ok := scored[p]; ok {
			pot = pr.Pot
		}
		if _, inPrev := prevWS[p]; inPrev {
			if ps, ok := job.stats[p]; ok && ps.LossEWMA < 0.06 && sblFrac(job.catalog[p]) == 0.0 {
				capOK := (!hasDiff) || (ps.BWMeasured && ps.BWMbps >= 0.45*bwRef)
				if capOK {
					return math.Max(1.0, pot-3.0*math.Min(20.0, ps.QEWMAMs)-hyst)
				}
			}
		}
		return pot
	}

	candM := make([]int, 0, 16)
	if len(verified) > 0 {
		sort.Slice(verified, func(i, j int) bool {
			pa, pb := effPot(verified[i]), effPot(verified[j])
			if pa != pb {
				return pa < pb
			}
			return verified[i] < verified[j]
		})
		if hasDiff && bwRef > 0.01 && job.profile.WDelay < 2.8 {
			var hiV, loV []int
			for _, p := range verified {
				ps := job.stats[p]
				if ps.BWMeasured && ps.BWMbps >= 0.45*bwRef {
					hiV = append(hiV, p)
				} else {
					loV = append(loV, p)
				}
			}
			for _, p := range hiV {
				if len(candM) < 16 {
					candM = append(candM, p)
				}
			}
			for _, p := range loV {
				if len(candM) < 16 {
					candM = append(candM, p)
				}
			}
		} else {
			for _, p := range verified {
				if len(candM) < 16 {
					candM = append(candM, p)
				}
			}
		}
	} else {
		tmp := append([]int(nil), pool...)
		sort.Slice(tmp, func(i, j int) bool {
			pa, pb := safeLCB(tmp[i]), safeLCB(tmp[j])
			if pa != pb {
				return pa < pb
			}
			return tmp[i] < tmp[j]
		})
		for _, p := range tmp {
			if len(candM) < 16 {
				candM = append(candM, p)
			}
		}
	}

	anc := candM[0]
	if job.anchorID >= 0 && job.anchorID != anc && containsInt(candM, job.anchorID) {
		ito, okO := job.stats[job.anchorID]
		itn, okN := job.stats[anc]
		if okO && ito.LossEWMA < 0.06 && sblFrac(job.catalog[job.anchorID]) == 0.0 {
			if effPot(job.anchorID) <= effPot(anc)+math.Max(12.0, 0.15*bestPot) {
				newMuchFaster := okN && itn.BWMeasured && ito.BWMeasured && itn.BWMbps >= 1.8*ito.BWMbps
				if !newMuchFaster {
					anc = job.anchorID
				}
			}
		}
	}

	minEP := 1e18
	epMap := make(map[int]float64, len(candM))
	for _, p := range candM {
		v := effPot(p)
		epMap[p] = v
		if v < minEP {
			minEP = v
		}
	}
	minEP = math.Max(1.0, minEP)
	feats := make(map[int][]featEntry, len(candM))
	for _, p := range candM {
		pi := job.catalog[p]
		relD := math.Max(0.0, (epMap[p]-minEP)/minEP)
		phi := 1.0 / (1.0 + 1.2*relD + 4.0*sblFrac(pi))
		feats[p] = buildSortedFeatVec(pi, eBridge, p, phi)
	}
	dot := func(pa, pb int) float64 {
		return dotSortedFeat(feats[pa], feats[pb])
	}
	logdet := func(sub []int) float64 {
		m := len(sub)
		G := make([][]float64, m)
		for i := range G {
			G[i] = make([]float64, m)
		}
		for i := 0; i < m; i++ {
			for j := i; j < m; j++ {
				v := dot(sub[i], sub[j])
				if i == j {
					v += 0.15
				}
				G[i][j] = v
				G[j][i] = v
			}
		}
		return CholeskyLogDet(G)
	}
	isHi := func(p int) bool {
		ps, ok := job.stats[p]
		return hasDiff && ok && ps.BWMeasured && ps.BWMbps >= 0.45*bwRef
	}

	selected := []int{anc}
	usedNonB := make(map[ScionEdge]struct{}, 16)
	for _, ue := range job.catalog[anc].UndirEdges {
		if _, isBr := eBridge[ue]; !isBr {
			usedNonB[ue] = struct{}{}
		}
	}
	hiCount := 0
	if isHi(anc) {
		hiCount = 1
	}
	for len(selected) < kEff {
		rem := make([]int, 0, len(candM))
		for _, p := range candM {
			if !containsInt(selected, p) {
				rem = append(rem, p)
			}
		}
		if len(rem) == 0 {
			break
		}
		if hasDiff && hiCount >= 2 {
			var hiRem, secRem []int
			for _, p := range rem {
				if isHi(p) {
					hiRem = append(hiRem, p)
				} else if ps, ok := job.stats[p]; ok && ps.BWMeasured && ps.BWMbps >= 0.25*bwRef {
					secRem = append(secRem, p)
				}
			}
			if len(hiRem) > 0 {
				rem = hiRem
			} else {
				rem = secRem
			}
			if len(rem) == 0 {
				break
			}
		} else if hasDiff && hiCount >= 1 {
			var hiR []int
			for _, p := range rem {
				if isHi(p) {
					hiR = append(hiR, p)
				}
			}
			if len(hiR) > 0 {
				rem = hiR
			}
		}
		var evalCands []int
		if hasDiff && hiCount >= 2 {
			for _, p := range rem {
				ov := false
				for _, ue := range job.catalog[p].UndirEdges {
					if _, isBr := eBridge[ue]; !isBr {
						if _, u := usedNonB[ue]; u {
							ov = true
							break
						}
					}
				}
				if !ov {
					evalCands = append(evalCands, p)
				}
			}
			if len(evalCands) == 0 {
				break
			}
		} else {
			evalCands = rem
		}
		baseLD := logdet(selected)
		bestP := -1
		bestGain := -1e18
		trial := make([]int, len(selected)+1)
		copy(trial, selected)
		for _, p := range evalCands {
			trial[len(selected)] = p
			g := logdet(trial) - baseLD
			if g > bestGain {
				bestGain = g
				bestP = p
			}
		}
		if bestP < 0 {
			break
		}
		selected = append(selected, bestP)
		for _, ue := range job.catalog[bestP].UndirEdges {
			if _, isBr := eBridge[ue]; !isBr {
				usedNonB[ue] = struct{}{}
			}
		}
		if isHi(bestP) {
			hiCount++
		}
	}
	return selected, eBridge
}

func (c *SapexV3Controller) maybeProbe(
	healthy []int,
	draining map[int]struct{},
	active []int,
	nowMs float64,
	scored map[int]PotentialResult,
	profile TrafficProfile,
	dstAS uint32,
	dataBytesSent uint64,
	shadowBytesSent uint64,
	bwRef float64,
	bwDiff bool,
	outProbes []ProbeOrder,
) []ProbeOrder {
	if len(healthy) <= 1 || (nowMs-c.Graph.LastShadowProbeMs) < 60.0 {
		return outProbes
	}
	actSet := make(map[int]struct{}, len(active))
	for _, p := range active {
		actSet[p] = struct{}{}
	}
	explore := make([]int, 0, len(healthy))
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

	hiThresh, elimThresh := 0.0, 0.0
	if bwRef > 0.01 && bwDiff {
		hiThresh = 0.55 * bwRef
		elimThresh = 0.40 * bwRef
	}
	dstSent := c.Graph.DstShadowProbesSent[dstAS]

	unseenEdges := make(map[ScionEdge]struct{}, len(c.CachedAllEdges))
	for _, e := range c.CachedAllEdges {
		if eb, ok := c.Graph.EdgeBeliefs[e]; !ok || (eb.ProbeCnt == 0 && eb.Obs < 0.5) {
			unseenEdges[e] = struct{}{}
		}
	}
	denomEdges := len(c.CachedAllEdges)
	if denomEdges < 1 {
		denomEdges = 1
	}
	unseenFrac := float64(len(unseenEdges)) / float64(denomEdges)

	hiEdges := make(map[ScionEdge]struct{}, 16)
	hiDisj := 0
	if hiThresh > 0.0 {
		for _, ap := range active {
			if ps, ok := c.Graph.PathStats[ap]; ok && ps.BWMeasured && ps.BWMbps >= hiThresh {
				ov := false
				for _, ue := range c.PathCatalog[ap].UndirEdges {
					if _, isBr := c.EBridge[ue]; !isBr {
						if _, u := hiEdges[ue]; u {
							ov = true
							break
						}
					}
				}
				if !ov {
					hiDisj++
					for _, ue := range c.PathCatalog[ap].UndirEdges {
						if _, isBr := c.EBridge[ue]; !isBr {
							hiEdges[ue] = struct{}{}
						}
					}
				}
			}
		}
	}

	edgeCap := len(c.CachedAllEdges)
	if edgeCap < 28 {
		edgeCap = 28
	}
	if edgeCap > 96 {
		edgeCap = 96
	}
	anyUnseenSmall := false
	if len(explore) <= 4 {
		for _, p := range explore {
			if _, ok := c.Graph.PathStats[p]; !ok {
				anyUnseenSmall = true
				break
			}
		}
	}
	kLim := c.Cfg.KMax
	if profile.MaxKCap < kLim {
		kLim = profile.MaxKCap
	}
	if kLim > 2 {
		kLim = 2
	}
	ecMin24 := edgeCap
	if ecMin24 < 24 {
		ecMin24 = 24
	}
	needMore := (!bwDiff && len(explore) >= 6 && dstSent < edgeCap) ||
		(unseenFrac > 0.10 && dstSent < ecMin24) ||
		(bwDiff && hiDisj < kLim) ||
		anyUnseenSmall
	interval := 250.0
	if needMore && dstSent < 96 {
		interval = 60.0
	}
	if (nowMs - c.Graph.LastShadowProbeMs) < interval {
		return outProbes
	}

	if hiThresh > 0.0 && !needMore && hiDisj >= kLim {
		c.Graph.LastShadowProbeMs = nowMs
		c.Graph.NextProbeAllowedMs = nowMs + 1200.0
		return outProbes
	}
	if dstSent >= 96 && !needMore {
		c.Graph.LastShadowProbeMs = nowMs
		c.Graph.NextProbeAllowedMs = nowMs + 1200.0
		return outProbes
	}
	c.Graph.NextProbeAllowedMs = nowMs + interval

	usePair := c.Cfg.AllowPeerCoop && (profile.Name == "bulk" || profile.Name == "scavenger" || profile.Name == "constant_rate") && (len(healthy) > 2)
	pairSz := uint32(512)
	bytesEach := uint64(64)
	if usePair {
		bytesEach = 2 * uint64(pairSz)
	}
	budgetFrac := 0.012
	if len(healthy) <= 5 {
		budgetFrac = 0.005
	}
	ecClamped := len(c.CachedAllEdges)
	if ecClamped > 96 {
		ecClamped = 96
	}
	if ecClamped < 56 {
		ecClamped = 56
	}
	coldCap := len(explore) * 2
	if ecClamped < coldCap {
		coldCap = ecClamped
	}
	if dstSent >= coldCap {
		db := dataBytesSent
		if db < 1 {
			db = 1
		}
		if float64(shadowBytesSent+bytesEach) > budgetFrac*float64(db) {
			usePair = false
			bytesEach = 64
			if float64(shadowBytesSent+bytesEach) > budgetFrac*float64(db) {
				return outProbes
			}
		}
	}

	eHi := make(map[ScionEdge]struct{}, 32)
	eNar := make(map[ScionEdge]struct{}, 32)
	if hiThresh > 0.0 {
		for e, eb := range c.Graph.EdgeBeliefs {
			if (nowMs-eb.BWLowerTs) < 10000.0 && eb.BWLower >= hiThresh {
				eHi[e] = struct{}{}
			}
		}
	}
	if elimThresh > 0.0 {
		for e, ub := range c.Graph.EdgeUpperBW {
			if (nowMs-ub.TsMs) < 10000.0 && ub.UBMbps < elimThresh {
				eNar[e] = struct{}{}
			}
		}
	}

	burst := 1
	if needMore && len(explore) >= 6 && dstSent < 85 {
		burst = 5
	}
	type exploreCand struct {
		pid       int
		pi        *ScionPathInfo
		isDisj    bool
		cachedLCB float64
		cachedPot float64
		ps        *PathStats
	}
	elig := make([]exploreCand, 0, len(explore))
	for _, p := range explore {
		ps := c.Graph.PathStats[p]
		if ps != nil && (nowMs-ps.LastProbeMs) < 2000.0 {
			continue
		}
		pi := c.PathCatalog[p]
		if len(pi.DirEdges) == 0 {
			continue
		}
		hasNar := false
		if len(eNar) > 0 {
			for _, de := range pi.DirEdges {
				if _, ok := eNar[de]; ok {
					hasNar = true
					break
				}
			}
		}
		if hasNar {
			continue
		}
		anyNonB, ovHi := false, false
		for _, ue := range pi.UndirEdges {
			if _, isBr := c.EBridge[ue]; isBr {
				continue
			}
			anyNonB = true
			if _, ok := hiEdges[ue]; ok {
				ovHi = true
				break
			}
		}
		lcbV, potV := 25.0, 25.0
		if pr, ok := scored[p]; ok {
			lcbV = pr.LCB
			potV = pr.Pot
		} else if ps != nil {
			estD := ps.D0Ms + ps.QEWMAMs
			lcbV = estD
			potV = estD
		} else {
			pd0 := c.PriorD0(pi)
			lcbV = pd0
			potV = pd0
		}
		elig = append(elig, exploreCand{
			pid:       p,
			pi:        pi,
			isDisj:    anyNonB && !ovHi,
			cachedLCB: lcbV,
			cachedPot: potV,
			ps:        ps,
		})
	}

	// Pre-index per-edge probe state ONCE before the burst loop (1 map lookup per edge instead of 4!)
	type edgeProbeMeta struct {
		isHi         bool
		unseen       bool
		freshBase    bool
		disjFromHi   bool
		probeCnt     int
		narProb      float64
		testedInTick bool
	}
	edgeMeta := make(map[ScionEdge]*edgeProbeMeta, len(c.CachedAllEdges)+16)
	for _, e := range c.CachedAllEdges {
		_, isHi := eHi[e]
		_, isUnseen := unseenEdges[e]
		eb := c.Graph.EdgeBeliefs[e]
		pc := 0
		freshBase := true
		if eb != nil {
			pc = eb.ProbeCnt
			freshBase = (nowMs - eb.LastProbeMs) >= 250.0
		}
		_, inHiU := hiEdges[UndirectedEdge(e)]
		edgeMeta[e] = &edgeProbeMeta{
			isHi:       isHi,
			unseen:     isUnseen,
			freshBase:  freshBase,
			disjFromHi: !inHiU,
			probeCnt:   pc,
			narProb:    c.Graph.EdgeNarrowProb[e],
		}
	}

	hasEHi := len(eHi) > 0
	sent := 0
	for b := 0; b < burst; b++ {
		bestP := -1
		bestSc := -1e18
		for i := range elig {
			ec := &elig[i]
			if ec.ps != nil && (nowMs-ec.ps.LastProbeMs) < 2000.0 {
				continue
			}
			pi := ec.pi
			isDisj := ec.isDisj

			sc := -1e18
			if hasEHi {
				unkCnt := 0
				freshCnt := 0
				disjUnk := 0
				disjEnds := 0
				narRisk := 0.0
				sumPC := 0.0
				nDe := len(pi.DirEdges)
				for idx, de := range pi.DirEdges {
					em := edgeMeta[de]
					if em != nil && em.isHi {
						continue
					}
					unkCnt++
					if em != nil {
						narRisk += em.narProb
						if !em.testedInTick && em.freshBase {
							freshCnt++
							if em.disjFromHi {
								disjUnk++
								if (idx == 0 || idx == nDe-1) && em.probeCnt == 0 {
									disjEnds++
									if nDe == 1 {
										// Match C++ {front(), back()} when path has 1 edge
										disjEnds++
									}
								}
							}
							sumPC += float64(em.probeCnt)
						}
					} else {
						freshCnt++
						if _, inHi := hiEdges[UndirectedEdge(de)]; !inHi {
							disjUnk++
							if idx == 0 || idx == nDe-1 {
								disjEnds++
								if nDe == 1 {
									disjEnds++
								}
							}
						}
					}
				}
				if unkCnt == 0 && isDisj {
					unver := 100.0
					if ec.ps == nil || !ec.ps.BWMeasured {
						unver = 900.0
					}
					sc = 25000.0 + unver - 0.2*ec.cachedPot
				} else if unkCnt > 0 && needMore && freshCnt > 0 {
					if disjUnk == 0 {
						continue
					}
					avgPC := sumPC / float64(freshCnt)
					disjBonus := 0.0
					if isDisj {
						disjBonus = 700.0
					}
					sc = 3000.0/(float64(unkCnt)+0.35) + 450.0*float64(disjUnk) + 600.0*float64(disjEnds) -
						700.0*narRisk - 240.0*avgPC + disjBonus
				} else {
					continue
				}
			} else {
				unseenNow := 0
				edgeNov := 0.0
				for _, de := range pi.DirEdges {
					em := edgeMeta[de]
					pc := 0
					if em != nil {
						if em.unseen && !em.testedInTick {
							unseenNow++
						}
						pc = em.probeCnt
					}
					edgeNov += 30.0 / (float64(pc) + 1.0)
				}
				iok := EdgePairKey{In: pi.DirEdges[0], Out: pi.DirEdges[len(pi.DirEdges)-1]}
				ioCnt := c.Graph.IOProbeCnt[iok]
				unverB := 0.0
				if ec.ps == nil || !ec.ps.Verified {
					unverB = 60.0
				}
				disjB := 0.0
				if isDisj {
					disjB = 60.0
				}
				sc = 220.0*float64(unseenNow) + edgeNov + unverB - 90.0*float64(ioCnt) + disjB - 0.10*ec.cachedLCB
			}
			if sc > bestSc {
				bestSc = sc
				bestP = ec.pid
			}
		}
		if bestP < 0 {
			break
		}
		pe := c.Graph.GetPath(bestP, c.PriorD0(c.PathCatalog[bestP]))
		pe.LastProbeMs = nowMs
		for i := range elig {
			if elig[i].pid == bestP {
				elig[i].ps = pe
				break
			}
		}
		outProbes = append(outProbes, ProbeOrder{PathID: bestP, PacketPair: usePair, PairSize: pairSz})
		c.Graph.ShadowProbesSent++
		c.Graph.DstShadowProbesSent[dstAS]++
		des := c.PathCatalog[bestP].DirEdges
		if len(des) > 0 {
			c.Graph.IOProbeCnt[EdgePairKey{In: des[0], Out: des[len(des)-1]}]++
		}
		for _, e := range des {
			ee := c.Graph.GetEdge(e)
			ee.LastProbeMs = nowMs
			ee.ProbeCnt++
			if em := edgeMeta[e]; em != nil {
				em.probeCnt++
				em.unseen = false
				em.freshBase = false
				if !em.isHi {
					em.testedInTick = true
				}
			}
		}
		sent++
	}
	if sent == 0 {
		c.Graph.NextProbeAllowedMs = nowMs + 1200.0
	}
	if sent > 0 {
		c.Graph.LastShadowProbeMs = nowMs
	}
	return outProbes
}

func (c *SapexV3Controller) solveWaterfill(
	active []int,
	nowMs float64,
	demandMbps float64,
	floorFrac float64,
	profile TrafficProfile,
	bwRef float64,
	hasDiff bool,
) {
	k := len(active)
	if k == 0 {
		for p := range c.Weights {
			delete(c.Weights, p)
		}
		return
	}
	if k == 1 {
		c.Weights = map[int]float64{active[0]: 1.0}
		c.Rates = map[int]float64{active[0]: demandMbps}
		return
	}
	pots := make(map[int]float64, k)
	minPot, minD0, srttMax := 1e18, 1e18, 10.0
	for _, p := range active {
		pi := c.PathCatalog[p]
		pot := c.Graph.PredictPotential(pi, nowMs, profile, c.PriorD0(pi), bwRef, hasDiff).Pot
		ps, hasPS := c.Graph.PathStats[p]
		cHat := math.Max(1.0, demandMbps/float64(k))
		if hasPS && ps.BWMeasured {
			cHat = math.Max(0.05, ps.BWMbps)
		}
		prevR, okR := c.Rates[p]
		if !okR {
			prevR = demandMbps / float64(k)
		}
		util := prevR / cHat
		cbrBarrier := 0.0
		if profile.Name == "constant_rate" && hasPS && ps.BWMeasured &&
			(ps.PairBWMbps > 0.0 || ps.QEWMAMs > 0.4) && util > 0.78 {
			exc := util - 0.78
			cbrBarrier = 80.0 * (exc * exc) / 0.04
		}
		pots[p] = pot + prevR/cHat + cbrBarrier
		d0 := c.PriorD0(pi)
		srtt := 2.0 * d0
		if hasPS {
			d0 = ps.D0Ms
			srtt = ps.SRTTMs
		}
		if pots[p] < minPot {
			minPot = pots[p]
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
		arg := math.Max(-4.0, math.Min(4.0, eta*(pots[p]-minPot)/dSc))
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
	x := make(map[int]float64, k)
	sx := 0.0
	for _, p := range active {
		v := rem*(xOld[p]+gam*(y[p]-xOld[p])) + floorFrac
		x[p] = v
		sx += v
	}
	if sx <= 0.0 {
		sx = 1.0
	}
	c.Weights = make(map[int]float64, k)
	c.Rates = make(map[int]float64, k)
	for _, p := range active {
		c.Weights[p] = x[p] / sx
		c.Rates[p] = demandMbps * c.Weights[p]
	}
	c.LastWfMs = nowMs
}

// --- Causal Walsh-Hadamard Lock-In SBD (With Asymmetric Pre-Bottleneck Half-Chip Alignment) ---

func (c *SapexV3Controller) stepLockIn(active []int, nowMs float64) {
	if !c.Cfg.EnableLockIn || len(active) < 2 {
		return
	}
	if c.Graph.HasActiveLockIn {
		if nowMs >= c.Graph.ActiveLockIn.EndMs+c.Graph.ActiveLockIn.DrainMs {
			c.evalLockIn(nowMs)
		}
		return
	}
	if nowMs < c.Graph.NextLockInAllowedMs {
		return
	}

	cong := make([]int, 0, len(active))
	for _, p := range active {
		pe, ok := c.Graph.PathStats[p]
		if !ok || !pe.Verified {
			continue
		}
		dec := math.Exp(-math.Max(0.0, nowMs-pe.LastTs) / 6000.0)
		bw := 50.0
		if pe.BWMeasured {
			bw = pe.BWMbps
		}
		tp := PktSerMs(bw, 1500)
		qTrig := math.Max(3.0*tp, 1.2*pe.JitterMs)
		if pe.QStandMs*dec > qTrig || pe.LossEWMA*dec > 0.003 ||
			pe.ECNEWMA*dec > 0.01 || (nowMs-pe.LastLossMs) < 1200.0 {
			cong = append(cong, p)
		}
	}
	if len(cong) < 2 {
		return
	}

	anyUnclass, anyAmbigPrev := false, false
	for i := 0; i < len(cong); i++ {
		for j := i + 1; j < len(cong); j++ {
			pk := MakePathPairKey(cong[i], cong[j])
			ce, ok := c.Graph.SBDCache[pk]
			if !ok || nowMs >= ce.ExpiryMs {
				anyUnclass = true
				if ok && ce.Status == 0 {
					anyAmbigPrev = true
				}
			}
		}
	}
	if !anyUnclass {
		return
	}

	stage := 1
	if len(cong) >= 3 || anyAmbigPrev {
		stage = 2
	}
	L := 8
	eps := 0.16
	H := c.H8
	if stage != 1 {
		L = 16
		eps = 0.18
		H = c.H16
	}
	maxSRTT, maxD0 := 20.0, 10.0
	for _, p := range cong {
		pe := c.Graph.PathStats[p]
		if pe.SRTTMs > maxSRTT {
			maxSRTT = pe.SRTTMs
		}
		if pe.D0Ms > maxD0 {
			maxD0 = pe.D0Ms
		}
	}
	chipMs := math.Max(45.0, math.Min(85.0, math.Round(1.5*maxD0)))

	perm := make([]int, L)
	for i := 0; i < L; i++ {
		perm[i] = i
	}
	c.Graph.RNG.Shuffle(perm)

	brCopy := make(map[ScionEdge]struct{}, len(c.EBridge))
	for k := range c.EBridge {
		brCopy[k] = struct{}{}
	}
	ep := LockInEpoch{
		Stage:     stage,
		L:         L,
		Eps:       eps,
		ChipMs:    chipMs,
		StartMs:   nowMs,
		EndMs:     nowMs + float64(L)*chipMs,
		DrainMs:   math.Max(80.0, 1.3*maxSRTT),
		Paths:     make([]int, 0, len(cong)),
		Codes:     make(map[int][]int, len(cong)),
		NullCodes: make([][]int, 0, L),
		EBridge:   brCopy,
	}

	used := map[int]struct{}{0: {}}
	maxP := len(cong)
	if L-4 < maxP {
		maxP = L - 4
	}
	for idx := 0; idx < maxP; idx++ {
		p := cong[idx]
		r := idx + 1
		used[r] = struct{}{}
		sgn := c.Graph.RNG.CoinSign()
		code := make([]int, L)
		for n := 0; n < L; n++ {
			code[n] = sgn * H[r][perm[n]]
		}
		ep.Paths = append(ep.Paths, p)
		ep.Codes[p] = code
	}
	for r := 1; r < L; r++ {
		if _, ok := used[r]; !ok {
			nc := make([]int, L)
			for n := 0; n < L; n++ {
				nc[n] = H[r][perm[n]]
			}
			ep.NullCodes = append(ep.NullCodes, nc)
		}
	}
	c.Graph.ActiveLockIn = ep
	c.Graph.HasActiveLockIn = true
	c.Graph.LockInEpochsRun++
}

type chipSeries struct {
	valid bool
	lvl   []float64
	slp   []float64
}

func (c *SapexV3Controller) extractSeries(p int, t0Shifted float64, L int, chipMs float64) chipSeries {
	var cs chipSeries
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
				se[n] += bk.SumVal
				ce[n] += bk.Cnt
			} else {
				sl[n] += bk.SumVal
				cl[n] += bk.Cnt
			}
		}
	}
	filled, totCnt := 0, 0
	totSum := 0.0
	for n := 0; n < L; n++ {
		tc := ce[n] + cl[n]
		if tc > 0 {
			filled++
		}
		totCnt += tc
		totSum += se[n] + sl[n]
	}
	minFill := int(0.60 * float64(L))
	if minFill < 4 {
		minFill = 4
	}
	if filled < minFill {
		return cs
	}
	if totCnt < 1 {
		totCnt = 1
	}
	mAll := totSum / float64(totCnt)
	lvl := make([]float64, L)
	slp := make([]float64, L)
	for n := 0; n < L; n++ {
		tc := ce[n] + cl[n]
		if tc > 0 {
			lvl[n] = (se[n] + sl[n]) / float64(tc)
		} else {
			lvl[n] = mAll
		}
		if ce[n] > 0 && cl[n] > 0 {
			slp[n] = (sl[n] / float64(cl[n])) - (se[n] / float64(ce[n]))
		}
	}
	cs.lvl = LinearDetrend(lvl)
	cs.slp = LinearDetrend(slp)
	cs.valid = true
	return cs
}

func computeDirZ(cs chipSeries, cMod []int, nulls [][]int, L int, sigFloor float64) float64 {
	if !cs.valid {
		return 0.0
	}
	bestZ := -1e9
	for _, ser := range [2][]float64{cs.lvl, cs.slp} {
		sObs := 0.0
		for n := 0; n < L; n++ {
			sObs += ser[n] * float64(cMod[n])
		}
		sObs /= float64(L)
		ns2 := 0.0
		for _, nc := range nulls {
			nv := 0.0
			for n := 0; n < L; n++ {
				nv += ser[n] * float64(nc[n])
			}
			nv /= float64(L)
			ns2 += nv * nv
		}
		nNull := len(nulls)
		if nNull < 1 {
			nNull = 1
		}
		sig := math.Max(sigFloor, math.Sqrt(ns2/float64(nNull)))
		if z := sObs / sig; z > bestZ {
			bestZ = z
		}
	}
	if bestZ > -1e8 {
		return bestZ
	}
	return 0.0
}

func (c *SapexV3Controller) evalLockIn(nowMs float64) {
	if !c.Graph.HasActiveLockIn {
		return
	}
	ep := c.Graph.ActiveLockIn
	c.Graph.HasActiveLockIn = false
	L := ep.L
	chipMs := ep.ChipMs
	t0 := ep.StartMs

	ser0 := make(map[int]chipSeries, len(ep.Paths))
	for _, p := range ep.Paths {
		ser0[p] = c.extractSeries(p, t0, L, chipMs)
	}

	nP := len(ep.Paths)
	mPairs := 1.0
	if nP >= 2 {
		mPairs = float64((nP * (nP - 1)) / 2)
	}
	baseZTh := 2.25
	if ep.Stage == 1 {
		baseZTh = 2.75
	}
	if mPairs > 1.0 {
		baseZTh += 0.15 * math.Log(mPairs)
	}
	anyAmbig := false
	reCurate := false

	for i := 0; i < len(ep.Paths); i++ {
		for j := i + 1; j < len(ep.Paths); j++ {
			pi, pj := ep.Paths[i], ep.Paths[j]
			pk := MakePathPairKey(pi, pj)
			if ce, ok := c.Graph.SBDCache[pk]; ok && ce.Status != 0 && nowMs < ce.ExpiryMs {
				continue
			}
			if !ser0[pi].valid || !ser0[pj].valid {
				c.Graph.SBDCache[pk] = SbdCacheEntry{Status: 0, ExpiryMs: nowMs + 40.0}
				anyAmbig = true
				continue
			}

			d0I, d0J := 20.0, 20.0
			bwI, bwJ := 40.0, 40.0
			if ps, ok := c.Graph.PathStats[pi]; ok {
				d0I = ps.D0Ms
				if ps.BWMeasured {
					bwI = ps.BWMbps
				}
			}
			if ps, ok := c.Graph.PathStats[pj]; ok {
				d0J = ps.D0Ms
				if ps.BWMeasured {
					bwJ = ps.BWMbps
				}
			}
			dDiff := math.Abs(d0I - d0J)
			sigFI := math.Max(0.05, 0.25*PktSerMs(bwI, 1400))
			sigFJ := math.Max(0.05, 0.25*PktSerMs(bwJ, 1400))

			zij := computeDirZ(ser0[pi], ep.Codes[pj], ep.NullCodes, L, sigFI)
			zji := computeDirZ(ser0[pj], ep.Codes[pi], ep.NullCodes, L, sigFJ)
			zTh := baseZTh

			if dDiff >= 15.0 {
				maxSh := math.Min(0.65*chipMs, dDiff)
				bestPairMin := math.Min(zij, zji)
				bestIJ, bestJI := zij, zji
				for _, sh := range [4]float64{-maxSh, -0.5 * maxSh, 0.5 * maxSh, maxSh} {
					siS := c.extractSeries(pi, t0+sh, L, chipMs)
					sjS := c.extractSeries(pj, t0-sh, L, chipMs)
					if !siS.valid || !sjS.valid {
						continue
					}
					a := computeDirZ(siS, ep.Codes[pj], ep.NullCodes, L, sigFI)
					b := computeDirZ(sjS, ep.Codes[pi], ep.NullCodes, L, sigFJ)
					if math.Min(a, b) > bestPairMin {
						bestPairMin = math.Min(a, b)
						bestIJ = a
						bestJI = b
					}
				}
				zij = bestIJ
				zji = bestJI
				zTh = baseZTh + 0.30
			}

			zSym := math.Min(0.0, (zij+zji)/math.Sqrt(2.0))
			if zij >= 0.5 && zji >= 0.5 {
				zSym = (zij + zji) / math.Sqrt(2.0)
			}
			hist := c.Graph.LockInZHist[pk]
			if len(hist) >= 4 {
				copy(hist, hist[1:])
				hist = hist[:len(hist)-1]
			}
			hist = append(hist, ZHistSample{TsMs: nowMs, ZSym: zSym})
			c.Graph.LockInZHist[pk] = hist

			sumV := 0.0
			cntV := 0
			for _, hv := range hist {
				if (nowMs - hv.TsMs) <= 20000.0 {
					sumV += hv.ZSym
					cntV++
				}
			}
			zSt := 0.0
			if cntV > 0 {
				zSt = sumV / math.Sqrt(float64(cntV))
			}
			confirmed := (zij >= zTh && zji >= zTh) ||
				(cntV >= 2 && math.Min(zij, zji) >= 0.72*zTh && zSt >= 1.65*zTh)
			if confirmed {
				c.Graph.LockInConfirmed++
				if c.Graph.FirstSBDConfirmMs < 0.0 {
					c.Graph.FirstSBDConfirmMs = nowMs
				}
				c.Graph.SBDCache[pk] = SbdCacheEntry{Status: 1, ExpiryMs: nowMs + 24000.0}
				piInfo, okPI := c.PathCatalog[pi]
				pjInfo, okPJ := c.PathCatalog[pj]
				if okPI && okPJ {
					ui := piInfo.UndirEdges
					uj := pjInfo.UndirEdges
					var sharedU []ScionEdge
					for _, ue := range ui {
						if _, isBr := ep.EBridge[ue]; !isBr && containsEdgeSorted(uj, ue) {
							sharedU = append(sharedU, ue)
						}
					}
					if len(sharedU) > 0 {
						for _, ue := range sharedU {
							c.Graph.SBLEdges[ue] = nowMs + 24000.0
						}
						c.Graph.LockInSBLDetections++
						reCurate = true
					}
				}
				c.Graph.LatentPairs[pk] = nowMs + 24000.0
			} else if math.Max(zij, zji) <= 0.90 && (ep.Stage == 2 || cntV >= 2) {
				c.Graph.SBDCache[pk] = SbdCacheEntry{Status: -1, ExpiryMs: nowMs + 22000.0}
				delete(c.Graph.LatentPairs, pk)
			} else {
				c.Graph.SBDCache[pk] = SbdCacheEntry{Status: 0, ExpiryMs: nowMs + 40.0}
				anyAmbig = true
			}
		}
	}
	if reCurate {
		c.forceReCurate()
	}
	if anyAmbig {
		c.Graph.NextLockInAllowedMs = nowMs + 40.0
	} else {
		c.Graph.NextLockInAllowedMs = nowMs + c.Graph.RNG.Uniform(250.0, 750.0)
	}
}

func containsInt(s []int, v int) bool {
	for _, x := range s {
		if x == v {
			return true
		}
	}
	return false
}

func containsEdgeSorted(s []ScionEdge, target ScionEdge) bool {
	lo, hi := 0, len(s)
	for lo < hi {
		mid := int(uint(lo+hi) >> 1)
		if s[mid] == target {
			return true
		}
		if s[mid].Less(target) {
			lo = mid + 1
		} else {
			hi = mid
		}
	}
	return false
}

func hasIntersectionSorted(a, b []ScionEdge) bool {
	i, j := 0, 0
	for i < len(a) && j < len(b) {
		if a[i] == b[j] {
			return true
		}
		if a[i].Less(b[j]) {
			i++
		} else {
			j++
		}
	}
	return false
}
