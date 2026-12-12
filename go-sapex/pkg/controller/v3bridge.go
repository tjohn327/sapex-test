package controller

import (
	"hash/fnv"
	"math"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/tjohn327/go-sapex/pkg/graph"
	"github.com/tjohn327/go-sapex/pkg/v3core"
)

// CCExtOLIA selects the validated SAPEX-NG v3.2 External-OLIA Adapter Seam
// (for external congestion controllers such as quic-go / Linux MPTCP OLIA).
const CCExtOLIA CCMode = "ext-olia"

// V3Config configures the production SAPEX-NG v3.2 controller bridge.
type V3Config struct {
	Core          v3core.ControllerConfig
	AsyncCuration bool // Enable double-buffered COW background 1.5s curation (recommended for N>=50)
	Policy        Policy
}

// DefaultV3Config returns the zero-config SAPEX-NG v3.2 production defaults
// (P1+ MP-BBRv3-Q+, TrafficAuto, CoexAuto, Zero-Trust SCMP-off, AsyncCuration on).
func DefaultV3Config() V3Config {
	return V3Config{
		Core:          v3core.DefaultControllerConfig(),
		AsyncCuration: true,
		Policy: Policy{
			ExpiryDrain: 1500 * time.Millisecond,
		},
	}
}

// ParseScionInterface parses "ISD-AS#IFID" into a deterministic (asID uint32, ifID uint16) pair.
func ParseScionInterface(endpoint string) (uint32, uint16) {
	asPart := endpoint
	ifID := uint16(0)
	if idx := strings.LastIndexByte(endpoint, '#'); idx >= 0 {
		asPart = endpoint[:idx]
		if v, err := strconv.ParseUint(endpoint[idx+1:], 10, 16); err == nil {
			ifID = uint16(v)
		}
	}
	h := fnv.New32a()
	_, _ = h.Write([]byte(asPart))
	return h.Sum32(), ifID
}

// DescriptorToScionPathInfo converts a graph.PathDescriptor into a canonical v3core.ScionPathInfo.
// Strictly preserves SCION visibility: only border inter-AS edges, expiry, MTU, and soft StaticInfo priors.
func DescriptorToScionPathInfo(pid int, d *graph.PathDescriptor, tOrigin time.Time) v3core.ScionPathInfo {
	edges := make([]v3core.ScionEdge, 0, len(d.DirEdges))
	var dstAS uint32
	for _, de := range d.DirEdges {
		asu, ifu := ParseScionInterface(de.From)
		asv, ifv := ParseScionInterface(de.To)
		edges = append(edges, v3core.ScionEdge{ASU: asu, IFU: ifu, ASV: asv, IFV: ifv})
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
	info := v3core.ScionPathInfo{
		PathID:          pid,
		DstAS:           dstAS,
		DirEdges:        edges,
		ExpiryMs:        expMs,
		StaticLatencyMs: lat,
		StaticBWMbps:    bw,
		MTU:             mtu,
	}
	info.Finalize()
	return info
}

// V3TickResult summarizes a SAPEX-NG v3.2 control tick in PathDescriptor space.
type V3TickResult struct {
	WorkingSet []*graph.PathDescriptor
	Admitted   []*graph.PathDescriptor
	Weights    map[string]float64
	Probes     []V3ProbeRequest
}

// V3ProbeRequest asks the transport shim to emit a shadow or packet-pair probe.
type V3ProbeRequest struct {
	Desc       *graph.PathDescriptor
	PacketPair bool
	PairSize   int
}

// V3Controller is a thread-safe production facade binding go-sapex PathDescriptors
// and Policy filters to the canonical v3core.SapexV3Controller engine.
type V3Controller struct {
	mu      sync.Mutex
	cfg     V3Config
	core    *v3core.SapexV3Controller
	tOrigin time.Time
	idToPID map[string]int
	pidToD  map[int]*graph.PathDescriptor
	nextPID int
}

// NewV3Controller constructs a production SAPEX-NG v3.2 controller.
func NewV3Controller(cfg V3Config, tOrigin time.Time) *V3Controller {
	if cfg.Policy.ExpiryDrain > 0 {
		cfg.Core.ExpiryDrainMs = float64(cfg.Policy.ExpiryDrain.Milliseconds())
	}
	if tOrigin.IsZero() {
		tOrigin = time.Now()
	}
	core := v3core.NewSapexV3Controller(cfg.Core)
	if cfg.AsyncCuration {
		core.EnableAsyncCuration()
	}
	return &V3Controller{
		cfg:     cfg,
		core:    core,
		tOrigin: tOrigin,
		idToPID: make(map[string]int, 64),
		pidToD:  make(map[int]*graph.PathDescriptor, 64),
	}
}

// Close releases background async curation resources cleanly.
func (v *V3Controller) Close() {
	v.mu.Lock()
	defer v.mu.Unlock()
	v.core.Close()
}

// Core exposes the underlying canonical v3core controller (caller must respect synchronization).
func (v *V3Controller) Core() *v3core.SapexV3Controller { return v.core }

// NowMs returns milliseconds elapsed since this controller's shared tOrigin.
func (v *V3Controller) NowMs() float64 {
	return float64(time.Since(v.tOrigin).Nanoseconds()) / 1e6
}

func (v *V3Controller) passStaticPolicy(d *graph.PathDescriptor) bool {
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
func (v *V3Controller) SetCandidates(descs []*graph.PathDescriptor) {
	v.mu.Lock()
	defer v.mu.Unlock()
	infos := make([]v3core.ScionPathInfo, 0, len(descs))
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
		infos = append(infos, DescriptorToScionPathInfo(pid, d, v.tOrigin))
	}
	v.core.SetPaths(infos)
}

// PathID returns the internal integer path ID for desc, if registered.
func (v *V3Controller) PathID(descID string) (int, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	return pid, ok
}

// Tick runs one SAPEX-NG v3.2 path selection and water-filling epoch.
func (v *V3Controller) Tick(
	nowMs float64,
	isCBR bool,
	hasDeadline bool,
	cbrDemandMbps float64,
	rwndPkts uint32,
	pktBytes uint32,
	sentPkts uint64,
	remPkts uint64,
	shadowBytesSent uint64,
	sfsByDesc map[string]v3core.SubflowRuntime,
) V3TickResult {
	v.mu.Lock()
	defer v.mu.Unlock()

	sfs := make(map[int]v3core.SubflowRuntime, len(sfsByDesc))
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

// OnAck feeds a data or shadow ACK into v3core and returns the updated (cwnd, rateBMs, targetMediaBps).
func (v *V3Controller) OnAck(
	descID string,
	nowMs, rttMs, relOWDMs float64,
	ecnMarked bool,
	pktBytes uint32,
	pairBWMbps, txTimeMs float64,
	isShadow, isCBR, hasDeadline bool,
	rwndPkts uint32,
	sentPkts, remPkts uint64,
	sf v3core.SubflowRuntime,
	allSFsByDesc map[string]v3core.SubflowRuntime,
	ackedPkts uint32,
) (float64, float64, float64) {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return 0, 0, 0
	}
	allSFs := make(map[int]v3core.SubflowRuntime, len(allSFsByDesc))
	for id, rt := range allSFsByDesc {
		if p, ok := v.idToPID[id]; ok {
			allSFs[p] = rt
		}
	}
	v.core.OnAck(pid, nowMs, rttMs, relOWDMs, ecnMarked, pktBytes, pairBWMbps, txTimeMs,
		isShadow, isCBR, hasDeadline, rwndPkts, sentPkts, remPkts, sf, allSFs, ackedPkts)
	if ce, ok := v.core.CCState[pid]; ok {
		return ce.Cwnd, ce.RateBMs, ce.TargetMediaBps
	}
	return 0, 0, 0
}

// OnLoss feeds a loss event into v3core and returns the updated (cwnd, rateBMs).
func (v *V3Controller) OnLoss(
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

// OnPathSilence invokes causal sibling-ACK-aware failover on consecutive PTOs.
func (v *V3Controller) OnPathSilence(descID string, nowMs float64, pktBytes uint32) bool {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return false
	}
	return v.core.OnPathSilence(pid, nowMs, pktBytes)
}

// OnShadowProbeTimeout marks a timed-out shadow probe.
func (v *V3Controller) OnShadowProbeTimeout(descID string) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if pid, ok := v.idToPID[descID]; ok {
		v.core.OnShadowProbeTimeout(pid)
	}
}

// OnScmpInterfaceDown handles SCMP alerts under zero-trust policy (ignored by default).
// Deduplicates and sorts matching edges so a single SCMP alert never triggers multi-flap escalation.
func (v *V3Controller) OnScmpInterfaceDown(ia string, ifID uint64, nowMs float64) bool {
	v.mu.Lock()
	defer v.mu.Unlock()
	if !v.core.Cfg.EnableSCMP {
		return false
	}
	asHash, _ := ParseScionInterface(ia)
	matchedSet := make(map[v3core.ScionEdge]struct{}, 4)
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
	matched := make([]v3core.ScionEdge, 0, len(matchedSet))
	for ue := range matchedSet {
		matched = append(matched, ue)
	}
	sort.Slice(matched, func(i, j int) bool { return matched[i].Less(matched[j]) })
	for _, ue := range matched {
		v.core.OnScmpInterfaceDown(ue, nowMs)
	}
	return true
}

// GetPacingModFactor returns the active Lock-In pacing modulation multiplier for descID.
func (v *V3Controller) GetPacingModFactor(descID string, nowMs float64) float64 {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return 1.0
	}
	return v.core.GetPacingModFactor(pid, nowMs)
}

// GetCbrRateScale returns the RFC 8084 circuit-breaker rate scale for C5 Constant-Rate flows.
func (v *V3Controller) GetCbrRateScale(nowMs float64, isCBR, hasDeadline bool) float64 {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.core.GetCbrRateScale(nowMs, isCBR, hasDeadline)
}

// ChooseCleanReturnPath selects a clean return path descriptor for ACKs.
func (v *V3Controller) ChooseCleanReturnPath(fwdDescID string, nowMs float64) *graph.PathDescriptor {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[fwdDescID]
	if !ok {
		return nil
	}
	retPID := v.core.ChooseCleanReturnPath(pid, nowMs)
	return v.pidToD[retPID]
}

// LockInStats returns (epochsRun, confirmedPairs, sblDetections, estimatedMemBytes).
func (v *V3Controller) LockInStats() (int, int, int, int) {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.core.Graph.LockInEpochsRun, v.core.Graph.LockInConfirmed, v.core.Graph.LockInSBLDetections, v.core.EstimateMemoryBytes()
}

// CCStateSnapshot returns current (cwnd, rateBMs, l4sFallback, policerActive) for descID.
func (v *V3Controller) CCStateSnapshot(descID string, nowMs float64) (float64, float64, bool, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()
	pid, ok := v.idToPID[descID]
	if !ok {
		return 0, 0, false, false
	}
	ce, ok := v.core.CCState[pid]
	if !ok {
		return 0, 0, false, false
	}
	return ce.Cwnd, ce.RateBMs, ce.L4SFallback, nowMs < ce.PolicerUntilMs
}
