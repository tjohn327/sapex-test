package controller

import (
	"math"
	"sort"
	"sync"
	"time"

	"github.com/tjohn327/go-sapex/pkg/graph"
	"github.com/tjohn327/go-sapex/pkg/v4core"
)

// V4Config configures the production SAPEX-NG v4.0 controller bridge.
type V4Config struct {
	Core   v4core.ControllerConfig
	Policy Policy
}

// DefaultV4Config returns the frozen SAPEX-NG v4.0 production defaults.
func DefaultV4Config() V4Config {
	return V4Config{
		Core: v4core.DefaultControllerConfig(),
		Policy: Policy{
			ExpiryDrain: 1500 * time.Millisecond,
		},
	}
}

// DescriptorToScionPathInfoV4 converts a graph.PathDescriptor into a canonical v4core.ScionPathInfo.
func DescriptorToScionPathInfoV4(pid int, d *graph.PathDescriptor, tOrigin time.Time) v4core.ScionPathInfo {
	edges := make([]v4core.ScionEdge, 0, len(d.DirEdges))
	var dstAS uint32
	for _, de := range d.DirEdges {
		asu, ifu := ParseScionInterface(de.From)
		asv, ifv := ParseScionInterface(de.To)
		edges = append(edges, v4core.ScionEdge{ASU: asu, IFU: ifu, ASV: asv, IFV: ifv})
		dstAS = asv
	}
	expMs := math.Inf(1)
	if !d.Expiry.IsZero() {
		expMs = float64(d.Expiry.Sub(tOrigin).Nanoseconds()) / 1e6
	}
	lat := -1.0
	if d.StaticLatencyMs > 0 {
		lat = d.StaticLatencyMs
	}
	bw := -1.0
	if d.StaticBandwidthMbps > 0 {
		bw = d.StaticBandwidthMbps
	}
	mtu := uint16(1500)
	if d.MTU > 0 && d.MTU <= 65535 {
		mtu = uint16(d.MTU)
	}
	info := v4core.ScionPathInfo{
		PathID:          pid,
		DstAS:           dstAS,
		LocalIfaceID:    d.LocalIfaceID,
		DirEdges:        edges,
		ExpiryMs:        expMs,
		StaticLatencyMs: lat,
		StaticBWMbps:    bw,
		MTU:             mtu,
	}
	info.Finalize()
	return info
}

// V4Controller is a thread-safe production facade binding go-sapex PathDescriptors
// and Policy filters to the canonical v4core.SapexV4Controller engine.
type V4Controller struct {
	mu      sync.Mutex
	cfg     V4Config
	core    *v4core.SapexV4Controller
	tOrigin time.Time
	idToPID map[string]int
	pidToD  map[int]*graph.PathDescriptor
	nextPID int
}

// NewV4Controller constructs a production SAPEX-NG v4.0 controller.
func NewV4Controller(cfg V4Config, tOrigin time.Time) *V4Controller {
	if cfg.Policy.ExpiryDrain > 0 {
		cfg.Core.ExpiryDrainMs = float64(cfg.Policy.ExpiryDrain.Milliseconds())
	}
	if tOrigin.IsZero() {
		tOrigin = time.Now()
	}
	return &V4Controller{
		cfg:     cfg,
		core:    v4core.NewSapexV4Controller(cfg.Core),
		tOrigin: tOrigin,
		idToPID: make(map[string]int, 64),
		pidToD:  make(map[int]*graph.PathDescriptor, 64),
	}
}

// Close releases controller resources cleanly.
func (v *V4Controller) Close() {}

// Core exposes the underlying v4core controller.
func (v *V4Controller) Core() *v4core.SapexV4Controller { return v.core }

// NowMs returns milliseconds elapsed since tOrigin.
func (v *V4Controller) NowMs() float64 {
	return float64(time.Since(v.tOrigin).Nanoseconds()) / 1e6
}

func (v *V4Controller) passStaticPolicy(d *graph.PathDescriptor) bool {
	if d == nil {
		return false
	}
	if v.cfg.Policy.MinMTU > 0 && d.MTU > 0 && d.MTU < v.cfg.Policy.MinMTU {
		return false
	}
	if len(v.cfg.Policy.ExcludedASes) > 0 {
		for _, asID := range d.TransitASes {
			if _, bad := v.cfg.Policy.ExcludedASes[asID]; bad {
				return false
			}
		}
	}
	if len(v.cfg.Policy.AllowedISDs) > 0 {
		for _, asID := range d.TransitASes {
			if _, ok := v.cfg.Policy.AllowedISDs[extractISDPrefix(asID)]; !ok {
				return false
			}
		}
	}
	return true
}

// SetCandidates updates the SCION candidate catalog after applying hard SCION policy filters.
func (v *V4Controller) SetCandidates(descs []*graph.PathDescriptor) {
	v.mu.Lock()
	defer v.mu.Unlock()
	infos := make([]v4core.ScionPathInfo, 0, len(descs))
	for _, d := range descs {
		if !v.passStaticPolicy(d) {
			continue
		}
		pid, ok := v.idToPID[d.ID]
		if !ok {
			pid = v.nextPID
			v.nextPID++
			v.idToPID[d.ID] = pid
		}
		v.pidToD[pid] = d
		infos = append(infos, DescriptorToScionPathInfoV4(pid, d, v.tOrigin))
	}
	v.core.SetPaths(infos)
}

// PathID returns the internal integer path ID for descID, if registered.
func (v *V4Controller) PathID(descID string) (int, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	return pid, ok
}

// Tick runs one SAPEX-NG v4.0 path selection, probing, admission, waterfill, and SBD tick.
func (v *V4Controller) Tick(
	nowMs float64,
	isCBR, hasDeadline bool,
	cbrDemandMbps float64,
	rwndPkts, pktBytes uint32,
	sentPkts, remPkts, shadowBytesSent uint64,
	sfsByDesc map[string]v4core.SubflowRuntime,
) V3TickResult {
	v.mu.Lock()
	defer v.mu.Unlock()
	sfs := make(map[int]v4core.SubflowRuntime, len(sfsByDesc))
	for id, rt := range sfsByDesc {
		if pid, ok := v.idToPID[id]; ok {
			sfs[pid] = rt
		}
	}
	probeOrders := v.core.SelectPathWeights(
		nowMs, isCBR, hasDeadline, cbrDemandMbps, rwndPkts, pktBytes, sentPkts, remPkts, shadowBytesSent, sfs,
	)
	res := V3TickResult{
		WorkingSet: make([]*graph.PathDescriptor, 0, len(v.core.WorkingSet)),
		Admitted:   make([]*graph.PathDescriptor, 0, len(v.core.Weights)),
		Weights:    make(map[string]float64, len(v.core.Weights)),
		Probes:     make([]V3ProbeRequest, 0, len(probeOrders)),
	}
	for _, pid := range v.core.WorkingSet {
		if d, ok := v.pidToD[pid]; ok {
			res.WorkingSet = append(res.WorkingSet, d)
			if w, active := v.core.Weights[pid]; active {
				res.Admitted = append(res.Admitted, d)
				res.Weights[d.ID] = w
			}
		}
	}
	for _, po := range probeOrders {
		if d, ok := v.pidToD[po.PathID]; ok {
			res.Probes = append(res.Probes, V3ProbeRequest{
				Desc:       d,
				PacketPair: po.PacketPair,
				PairSize:   int(po.PairSize),
			})
		}
	}
	return res
}

// OnAck feeds a data or shadow ACK into v4core and returns updated (cwnd, rateBMs).
func (v *V4Controller) OnAck(
	descID string,
	nowMs, rttMs, relOWDMs float64,
	ecnMarked bool,
	pktBytes uint32,
	pairBWMbps, txTimeMs float64,
	isShadow, isCBR, hasDeadline bool,
	rwndPkts uint32,
	sentPkts, remPkts uint64,
	sf v4core.SubflowRuntime,
	allSFsByDesc map[string]v4core.SubflowRuntime,
	ackedPkts uint32,
) (float64, float64) {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return 0, 0
	}
	allSFs := make(map[int]v4core.SubflowRuntime, len(allSFsByDesc))
	for id, rt := range allSFsByDesc {
		if p, ok := v.idToPID[id]; ok {
			allSFs[p] = rt
		}
	}
	v.core.OnAck(pid, nowMs, rttMs, relOWDMs, ecnMarked, pktBytes, pairBWMbps, txTimeMs,
		isShadow, isCBR, hasDeadline, rwndPkts, sentPkts, remPkts, sf, allSFs, ackedPkts)
	if ce, ok := v.core.CCState[pid]; ok {
		return ce.Cwnd, ce.RateBMs
	}
	return 0, 0
}

// OnLoss feeds a loss event into v4core and returns updated (cwnd, rateBMs).
func (v *V4Controller) OnLoss(
	descID string,
	nowMs, txTimeMs float64,
	pktBytes uint32,
	isCBR, hasDeadline bool,
	sentPkts, remPkts uint64,
) (float64, float64) {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return 0, 0
	}
	v.core.OnLoss(pid, nowMs, txTimeMs, pktBytes, isCBR, hasDeadline, sentPkts, remPkts)
	if ce, ok := v.core.CCState[pid]; ok {
		return ce.Cwnd, ce.RateBMs
	}
	return 0, 0
}

// OnPathSilence invokes Plane A zero-trust causal sibling-ACK-aware silence failover.
func (v *V4Controller) OnPathSilence(descID string, nowMs float64, pktBytes uint32) bool {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return false
	}
	return v.core.OnPathSilence(pid, nowMs, pktBytes)
}

// OnShadowProbeTimeout marks a timed-out shadow probe.
func (v *V4Controller) OnShadowProbeTimeout(descID string) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if pid, ok := v.idToPID[descID]; ok {
		v.core.OnShadowProbeTimeout(pid)
	}
}

// OnScmpInterfaceDown handles optional advisory SCMP down messages (ignored when EnableSCMP=false).
func (v *V4Controller) OnScmpInterfaceDown(ia string, ifID uint64, nowMs float64) bool {
	v.mu.Lock()
	defer v.mu.Unlock()
	if !v.core.Cfg.EnableSCMP {
		return false
	}
	asHash, _ := ParseScionInterface(ia)
	matchedSet := make(map[v4core.ScionEdge]struct{}, 4)
	for _, pi := range v.core.PathCatalog {
		for _, ue := range pi.UndirEdges {
			if (ue.ASU == asHash && uint64(ue.IFU) == ifID) || (ue.ASV == asHash && uint64(ue.IFV) == ifID) {
				matchedSet[ue] = struct{}{}
			}
		}
	}
	if len(matchedSet) == 0 {
		return true
	}
	matched := make([]v4core.ScionEdge, 0, len(matchedSet))
	for ue := range matchedSet {
		matched = append(matched, ue)
	}
	sort.Slice(matched, func(i, j int) bool { return matched[i].Less(matched[j]) })
	for _, ue := range matched {
		v.core.OnScmpInterfaceDown(ue, nowMs)
	}
	return true
}

// GetPacingModFactor returns the active Plane B/C pacing multiplier for descID.
func (v *V4Controller) GetPacingModFactor(descID string, nowMs float64) float64 {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return 1.0
	}
	return v.core.GetPacingModFactor(pid, nowMs)
}

// GetCbrRateScale returns the RFC 8084 circuit-breaker rate scale for C5 CBR flows.
func (v *V4Controller) GetCbrRateScale(nowMs float64, isCBR, hasDeadline bool) float64 {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.core.GetCbrRateScale(nowMs, isCBR, hasDeadline)
}

// ChooseCleanReturnPath selects a lower-reverse-queue return path for ACKs.
func (v *V4Controller) ChooseCleanReturnPath(fwdDescID string, nowMs float64) *graph.PathDescriptor {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[fwdDescID]
	if !ok {
		return nil
	}
	retPID := v.core.ChooseCleanReturnPath(pid, nowMs)
	return v.pidToD[retPID]
}

// LockInStats returns (epochsRun, totalConfirmedPairs, sblAvoidances, estimatedMemBytes).
func (v *V4Controller) LockInStats() (int, int, int, int) {
	v.mu.Lock()
	defer v.mu.Unlock()
	totConf := v.core.Graph.LockInConfirmedPairs + v.core.Graph.PassiveConfirmedPairs
	return v.core.Graph.LockInEpochsRun, totConf, v.core.Graph.SBDSBLAvoidances, v.core.EstimateMemoryBytes()
}

// SbdBreakdown returns (activeConfirmed, passiveConfirmed, exoneratedDisjoint).
func (v *V4Controller) SbdBreakdown() (int, int, int) {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.core.Graph.LockInConfirmedPairs, v.core.Graph.PassiveConfirmedPairs, v.core.Graph.ExoneratedDisjointPairs
}

// SoftSbdBreakdown returns v4.1 Tier-A soft exoneration (exonerations, vetoes, revocations).
func (v *V4Controller) SoftSbdBreakdown() (int, int, int) {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.core.Graph.SoftExoneratedPairs, v.core.Graph.SoftExonVetoes, v.core.Graph.SoftExonRevokes
}

// P3Stats returns cumulative Plane B P3 wireless guard (exonerations, revocations) across subflows.
func (v *V4Controller) P3Stats() (int, int) {
	v.mu.Lock()
	defer v.mu.Unlock()
	exons, revokes := 0, 0
	for _, cc := range v.core.CCState {
		exons += cc.P3Guard.ExonCount
		revokes += cc.P3Guard.RevokeCount
	}
	return exons, revokes
}

// CbrHoldbackMs computes the clock-offset-invariant arrival-time equalization holdback in ms
// matching ns3/sapex_v4_shootout.cc ScheduleNextCbr exactly.
func (v *V4Controller) CbrHoldbackMs(chosenDescID string, activeDescIDs []string, allowRxTS bool) float64 {
	if len(activeDescIDs) < 2 {
		return 0.0
	}
	v.mu.Lock()
	defer v.mu.Unlock()
	chosenPID, ok := v.idToPID[chosenDescID]
	if !ok {
		return 0.0
	}
	allOWD := allowRxTS
	pids := make([]int, 0, len(activeDescIDs))
	for _, id := range activeDescIDs {
		pid, ok := v.idToPID[id]
		if !ok {
			continue
		}
		pids = append(pids, pid)
		if allOWD {
			ps, hasPS := v.core.Graph.PathStats[pid]
			if !hasPS || !ps.MinOWDWin.HasVal() {
				allOWD = false
			}
		}
	}
	if len(pids) < 2 {
		return 0.0
	}
	maxD, myD := -1e18, 0.0
	for _, pid := range pids {
		ps, hasPS := v.core.Graph.PathStats[pid]
		de := 0.0
		if allOWD {
			de = ps.MinOWDWin.Value(0.0) + ps.QEWMAms
		} else if hasPS && ps.Verified {
			de = ps.D0Ms + ps.QEWMAms
		} else if pi, okC := v.core.PathCatalog[pid]; okC {
			de = v.core.PriorD0(pi)
		}
		if de > maxD {
			maxD = de
		}
		if pid == chosenPID {
			myD = de
		}
	}
	return math.Min(150.0, math.Max(0.0, maxD-myD))
}

// CCStateSnapshot returns current (cwnd, rateBMs, l4sFallback, p3Exonerated) for descID.
func (v *V4Controller) CCStateSnapshot(descID string, nowMs float64) (float64, float64, bool, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()
	_ = nowMs
	pid, ok := v.idToPID[descID]
	if !ok {
		return 0, 0, false, false
	}
	ce, ok := v.core.CCState[pid]
	if !ok {
		return 0, 0, false, false
	}
	return ce.Cwnd, ce.RateBMs, ce.L4SFallback, ce.P3Guard.Exonerated
}
