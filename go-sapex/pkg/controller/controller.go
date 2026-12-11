package controller

import (
	"math"
	"sort"
	"sync"
	"time"

	"github.com/tjohn327/go-sapex/pkg/graph"
)

// CCMode selects the congestion control engine ("unified", "olia", "cubic", "aimd").
type CCMode string

const (
	CCUnified CCMode = "unified"
	CCOLIA    CCMode = "olia"
	CCCUBIC   CCMode = "cubic"
	CCAIMD    CCMode = "aimd"
)

// Config configures a SAPEX-NG Controller instance.
// Zero values automatically fill with battle-tested defaults (Zero-Config Auto).
type Config struct {
	KMax                   int
	Kappa                  float64
	BSlew                  float64
	WQ                     float64
	EpsMod                 float64
	Intent                 Intent
	CCMode                 CCMode
	CandidateCap           int
	CuratePoolM            int
	TFastMs                float64
	TCurateMs              float64
	ShadowProbeIntervalMs  float64
	ShadowProbeBudgetFrac  float64
	EnableShadowProbing    bool
	EnableLockIn           bool
	EnableBDPRwndGate      bool
	EnableGraphBisect      bool
	EnableMultipathAck     bool
	EnableSCMPAdvisory     bool // Zero-Trust default: false!
	PacketSizeBytes        int
	Policy                 Policy
}

// DefaultConfig returns the zero-config Auto production SAPEX-NG settings.
func DefaultConfig() Config {
	return Config{
		KMax:                  4,
		Kappa:                 0.22,
		BSlew:                 0.22,
		WQ:                    3.5,
		EpsMod:                0.12,
		Intent:                IntentAuto,
		CCMode:                CCUnified,
		CandidateCap:          512,
		CuratePoolM:           16,
		TFastMs:               200.0,
		TCurateMs:             2000.0,
		ShadowProbeIntervalMs: 180.0,
		ShadowProbeBudgetFrac: 0.01,
		EnableShadowProbing:   true,
		EnableLockIn:          true,
		EnableBDPRwndGate:     true,
		EnableGraphBisect:     true,
		EnableMultipathAck:    true,
		EnableSCMPAdvisory:    false,
		PacketSizeBytes:       1400,
		Policy: Policy{
			ExpiryDrain: 1500 * time.Millisecond,
		},
	}
}

func (c *Config) normalize() {
	def := DefaultConfig()
	if c.KMax <= 0 {
		c.KMax = def.KMax
	}
	if c.Kappa <= 0 {
		c.Kappa = def.Kappa
	}
	if c.BSlew <= 0 {
		c.BSlew = def.BSlew
	}
	if c.WQ <= 0 {
		c.WQ = def.WQ
	}
	if c.EpsMod <= 0 {
		c.EpsMod = def.EpsMod
	}
	if c.CCMode == "" {
		c.CCMode = CCUnified
	}
	if c.CandidateCap <= 0 {
		c.CandidateCap = def.CandidateCap
	}
	if c.CuratePoolM < c.KMax+2 {
		c.CuratePoolM = maxInt(c.KMax+2, def.CuratePoolM)
	}
	if c.TFastMs <= 0 {
		c.TFastMs = def.TFastMs
	}
	if c.TCurateMs <= 0 {
		c.TCurateMs = def.TCurateMs
	}
	if c.ShadowProbeIntervalMs <= 0 {
		c.ShadowProbeIntervalMs = def.ShadowProbeIntervalMs
	}
	if c.ShadowProbeBudgetFrac <= 0 {
		c.ShadowProbeBudgetFrac = def.ShadowProbeBudgetFrac
	}
	if c.PacketSizeBytes <= 0 {
		c.PacketSizeBytes = def.PacketSizeBytes
	}
	if c.Policy.ExpiryDrain <= 0 {
		c.Policy.ExpiryDrain = def.Policy.ExpiryDrain
	}
}

// SubflowView exposes read-only transport telemetry of an active subflow to the controller.
type SubflowView struct {
	PathID            string
	Cwnd              float64
	Inflight          int
	SRTTMs            float64
	MinRTTMs          float64
	LatestRTTMs       float64
	FwdQueueMs        float64
	ECNEWMA           float64
	DeliveryRateBms   float64
	TotalAcked        int64
	TotalLost         int64
	BytesSinceLoss    int64
	PrevBytesBetwLoss int64
}

// SubflowCommand instructs the transport layer how to pace/cap a subflow.
type SubflowCommand struct {
	Cwnd               float64
	HasCwndCap         bool
	CwndCap            float64
	PacingRateBms      float64
	PacingModFactor    float64
	CoupledWeight      float64 // >0 for pluggable OLIA/AIMD pairwise coupling
	IsWarmStandby      bool
}

// ProbeRequest asks the caller/transport to transmit an out-of-band shadow or bisection probe.
type ProbeRequest struct {
	Desc       *graph.PathDescriptor
	PacketPair bool
	PairSize   int
	Kind       string // "explore" or "bisect"
	DeadPathID string
}

// FlowContext carries per-flow parameters into a control tick.
type FlowContext struct {
	FlowID               string
	TransportMode        string // "cc" or "cbr"
	RemainingPackets     int
	RwndPackets          int // <= 0 means unbounded
	OfferedCBRMbps       float64
	TotalDataBytesSent   int64
	ShadowProbeBytesSent int64
	Subflows             map[string]SubflowView
}

// TickResult is returned by Controller.Tick on every control epoch.
type TickResult struct {
	WorkingSet []*graph.PathDescriptor
	Admitted   []*graph.PathDescriptor
	Weights    map[string]float64
	Commands   map[string]SubflowCommand
	Probes     []ProbeRequest
}

// CCState stores per-subflow state for the flagship Unified Paced CC (and pluggable adapters).
type CCState struct {
	Cwnd           float64
	SSThresh       float64
	WMax           float64
	WMaxSaved      float64
	HasCubicEpoch  bool
	CubicEpochMs   float64
	CubicK         float64
	CubicOrigin    float64
	WTCP           float64
	ConsecQAcks    int
	InCSS          bool
	CSSStartMs     float64
	CSSBaselineQ   float64
	RoundStartMs   float64
	RoundSamples   int
	CurrRoundMinQ  float64
	LastRoundMinQ  float64
	HasLastRoundQ  bool
	LastLossRedMs   float64
	LastECNRedMs    float64
	RandEpochActive bool
	RandEpochDrops  int
	RateBms         float64
	BWMaxBms       float64
	Capped         bool
	// OLIA/AIMD adapter fields
	BytesSinceLoss    float64
	PrevBytesBetwLoss float64
}

// CCAdapter is the clean pluggable congestion-control interface supported by SAPEX-NG.
type CCAdapter interface {
	Name() CCMode
	OnAck(ce *CCState, sf SubflowView, nowMs float64, pktBytes int, ecn bool, nCoupled int, rwnd int, peers []SubflowView)
	OnLoss(ce *CCState, nowMs float64, txMs float64, hasTx bool, rttMs float64, pktBytes int, nCoupled int)
}

// UnifiedCUBICAdapter is SAPEX-NG's flagship Pairwise-Coupled Paced RFC 8312 CUBIC + HyStart++.
type UnifiedCUBICAdapter struct{}

func (UnifiedCUBICAdapter) Name() CCMode { return CCUnified }

func (UnifiedCUBICAdapter) OnAck(
	ce *CCState,
	sf SubflowView,
	nowMs float64,
	pktBytes int,
	ecn bool,
	nCoupled int,
	rwnd int,
	_ []SubflowView,
) {
	if sf.DeliveryRateBms > ce.BWMaxBms {
		ce.BWMaxBms = sf.DeliveryRateBms
	}
	if ce.Capped {
		return
	}
	rttMs := math.Max(5.0, sf.SRTTMs)
	minRtt := math.Max(4.0, sf.MinRTTMs)
	if ecn && (nowMs-ce.LastECNRedMs) >= rttMs {
		// Prague proportional ECN backoff (RFC 9330): gentle on light marking, firm on heavy ECN.
		ecnF := sf.ECNEWMA
		if ecnF <= 0 {
			ecnF = 0.15
		}
		beta := math.Max(0.76, 1.0-0.5*math.Min(0.48, math.Max(0.06, ecnF)))
		if nCoupled > 1 {
			beta = math.Min(beta, 0.72)
		}
		if ce.Cwnd > ce.WMaxSaved {
			ce.WMaxSaved = ce.Cwnd
		}
		ce.WMax = math.Max(ce.Cwnd, ce.WMax)
		ce.Cwnd = math.Max(4.0, ce.Cwnd*beta)
		ce.SSThresh = math.Min(ce.SSThresh, ce.Cwnd)
		ce.InCSS = false
		ce.HasCubicEpoch = false
		ce.LastECNRedMs = nowMs
		ce.RateBms = math.Max(15.0, 1.02*(ce.Cwnd*float64(pktBytes))/rttMs)
		return
	}

	// RFC 7661 CWND-limited guard
	cwndLimited := float64(sf.Inflight+2) >= 0.75*ce.Cwnd
	if rwnd > 0 && float64(sf.Inflight) >= 0.90*float64(rwnd) {
		cwndLimited = false
	}
	if !cwndLimited {
		return
	}

	// Slow Start with true RFC 9406 HyStart++ round-delta detection + Conservative Slow Start (CSS):
	// Compares currRoundMinQ - lastRoundMinQ across consecutive RTT rounds so standing queues
	// from competing flows (e.g. Linux Kernel CUBIC/BBR) NEVER falsely trap cwnd at 32, while
	// self-induced queue buildup cleanly enters CSS (0.25/ACK) before overflowing a 1-BDP FIFO!
	if ce.Cwnd < ce.SSThresh {
		qDeltaThresh := math.Max(6.0, 0.12*minRtt)
		if ce.RoundSamples == 0 || ce.RoundStartMs <= 0 {
			ce.RoundStartMs = nowMs
			ce.CurrRoundMinQ = sf.FwdQueueMs
			ce.RoundSamples = 1
		} else {
			if sf.FwdQueueMs < ce.CurrRoundMinQ {
				ce.CurrRoundMinQ = sf.FwdQueueMs
			}
			ce.RoundSamples++
		}
		if (nowMs-ce.RoundStartMs) >= rttMs && ce.RoundSamples >= 8 {
			if !ce.InCSS && ce.HasLastRoundQ && ce.Cwnd >= 32.0 {
				if (ce.CurrRoundMinQ - ce.LastRoundMinQ) >= qDeltaThresh {
					ce.InCSS = true
					ce.CSSStartMs = nowMs
					ce.CSSBaselineQ = ce.CurrRoundMinQ
				}
			} else if ce.InCSS {
				if ce.CurrRoundMinQ < ce.CSSBaselineQ-2.0 {
					// Delay receded -> resume full Slow Start (RFC 9406 Section 4.3)
					ce.InCSS = false
				} else if (nowMs - ce.CSSStartMs) >= 5.0*rttMs {
					ce.InCSS = false
					ce.SSThresh = math.Max(10.0, ce.Cwnd)
					ce.WMax = ce.Cwnd
					ce.HasCubicEpoch = false
				}
			}
			ce.LastRoundMinQ = ce.CurrRoundMinQ
			ce.HasLastRoundQ = true
			ce.RoundStartMs = nowMs
			ce.CurrRoundMinQ = sf.FwdQueueMs
			ce.RoundSamples = 1
		}
		if ce.Cwnd < ce.SSThresh {
			gain := 1.0
			if ce.InCSS {
				gain = 0.25
			}
			if nCoupled > 1 {
				gain /= float64(nCoupled)
			}
			ce.Cwnd = math.Min(2000.0, ce.Cwnd+gain)
		}
	} else {
		// RFC 8312 CUBIC Congestion Avoidance with pairwise coupling
		if !ce.HasCubicEpoch {
			ce.HasCubicEpoch = true
			ce.CubicEpochMs = nowMs
			ce.CubicOrigin = math.Max(ce.Cwnd, ce.WMax)
			ce.WTCP = ce.Cwnd
			if ce.CubicOrigin > ce.Cwnd {
				ce.CubicK = math.Cbrt((ce.CubicOrigin - ce.Cwnd) / 0.4)
			} else {
				ce.CubicK = 0.0
			}
		}
		tSec := math.Max(0.0, (nowMs-ce.CubicEpochMs)/1000.0)
		rttSec := math.Max(0.005, rttMs/1000.0)
		dt := tSec + rttSec - ce.CubicK
		wCubic := 0.4*dt*dt*dt + ce.CubicOrigin
		beta := 0.70
		if nCoupled > 1 {
			beta = 0.56
		}
		alphaTCP := 3.0 * (1.0 - beta) / (1.0 + beta)
		ce.WTCP += alphaTCP / math.Max(ce.Cwnd, 1.0)
		target := math.Max(wCubic, ce.WTCP)
		inc := 0.01 / math.Max(ce.Cwnd, 1.0)
		if target > ce.Cwnd {
			inc = (target - ce.Cwnd) / math.Max(ce.Cwnd, 1.0)
		}
		if nCoupled > 1 {
			inc /= float64(nCoupled)
		}
		ce.Cwnd = math.Min(2000.0, ce.Cwnd+math.Min(inc, 0.5))
	}
	paceGain := 1.05
	cleanRTT := sf.LatestRTTMs <= 0 || (sf.LatestRTTMs-minRtt) < 3.0
	if ce.Cwnd < ce.SSThresh && !ce.InCSS && sf.FwdQueueMs < 2.5 && cleanRTT {
		paceGain = 1.25
	} else if ce.Cwnd < ce.SSThresh && !ce.InCSS && sf.FwdQueueMs < 5.0 {
		paceGain = 1.15
	} else if sf.FwdQueueMs >= 8.0 {
		paceGain = 1.00
	}
	ce.RateBms = math.Max(15.0, paceGain*(ce.Cwnd*float64(pktBytes))/rttMs)
}

func (UnifiedCUBICAdapter) OnLoss(
	ce *CCState,
	nowMs float64,
	txMs float64,
	hasTx bool,
	rttMs float64,
	pktBytes int,
	nCoupled int,
) {
	if hasTx && txMs <= ce.LastLossRedMs {
		return
	}
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, rttMs) {
		return
	}
	beta := 0.70
	if nCoupled > 1 {
		beta = 0.56
	}
	if ce.Cwnd > ce.WMaxSaved {
		ce.WMaxSaved = ce.Cwnd
	}
	if ce.Cwnd < ce.WMax {
		ce.WMax = ce.Cwnd * (1.0 + beta) / 2.0
	} else {
		ce.WMax = ce.Cwnd
	}
	ce.SSThresh = math.Max(4.0, ce.Cwnd*beta)
	ce.Cwnd = ce.SSThresh
	ce.HasCubicEpoch = false
	ce.InCSS = false
	ce.ConsecQAcks = 0
	ce.LastLossRedMs = nowMs
	ce.RateBms = math.Max(15.0, 1.02*(ce.Cwnd*float64(pktBytes))/math.Max(5.0, rttMs))
}

// OLIAAdapter implements pluggable coupled OLIA (Khalili et al., ACM CoNEXT 2012).
type OLIAAdapter struct{}

func (OLIAAdapter) Name() CCMode { return CCOLIA }

func (OLIAAdapter) OnAck(
	ce *CCState,
	sf SubflowView,
	nowMs float64,
	pktBytes int,
	_ bool,
	nCoupled int,
	rwnd int,
	peers []SubflowView,
) {
	if sf.DeliveryRateBms > ce.BWMaxBms {
		ce.BWMaxBms = sf.DeliveryRateBms
	}
	if ce.Capped {
		return
	}
	cwndLimited := float64(sf.Inflight+2) >= 0.75*ce.Cwnd
	if rwnd > 0 && float64(sf.Inflight) >= 0.90*float64(rwnd) {
		cwndLimited = false
	}
	if !cwndLimited {
		return
	}
	ce.BytesSinceLoss += float64(pktBytes)
	if ce.Cwnd < ce.SSThresh {
		ce.Cwnd = math.Min(2000.0, ce.Cwnd+1.0)
	} else if nCoupled <= 1 || len(peers) <= 1 {
		ce.Cwnd = math.Min(2000.0, ce.Cwnd+1.0/math.Max(ce.Cwnd, 1.0))
	} else {
		rtt := math.Max(5.0, sf.SRTTMs)
		sumRate := 0.0
		for _, p := range peers {
			sumRate += math.Max(p.Cwnd, 1.0) / math.Max(p.SRTTMs, 5.0)
		}
		denom := sumRate * sumRate * rtt * rtt
		inc := (ce.Cwnd / math.Max(denom, 1e-6))
		if inc > 1.0/math.Max(ce.Cwnd, 1.0) {
			inc = 1.0 / math.Max(ce.Cwnd, 1.0)
		}
		ce.Cwnd = math.Min(2000.0, ce.Cwnd+math.Max(inc, 0.05/math.Max(ce.Cwnd, 1.0)))
	}
	ce.RateBms = math.Max(15.0, 1.05*(ce.Cwnd*float64(pktBytes))/math.Max(5.0, sf.SRTTMs))
}

func (OLIAAdapter) OnLoss(
	ce *CCState,
	nowMs float64,
	txMs float64,
	hasTx bool,
	rttMs float64,
	pktBytes int,
	_ int,
) {
	if hasTx && txMs <= ce.LastLossRedMs {
		return
	}
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, rttMs) {
		return
	}
	ce.PrevBytesBetwLoss = ce.BytesSinceLoss
	ce.BytesSinceLoss = 0
	ce.SSThresh = math.Max(4.0, ce.Cwnd*0.5)
	ce.Cwnd = ce.SSThresh
	ce.LastLossRedMs = nowMs
	ce.RateBms = math.Max(15.0, 1.02*(ce.Cwnd*float64(pktBytes))/math.Max(5.0, rttMs))
}

// AIMDAdapter implements standard NewReno AIMD.
type AIMDAdapter struct{}

func (AIMDAdapter) Name() CCMode { return CCAIMD }

func (AIMDAdapter) OnAck(ce *CCState, sf SubflowView, _ float64, pktBytes int, _ bool, nCoupled int, rwnd int, _ []SubflowView) {
	if sf.DeliveryRateBms > ce.BWMaxBms {
		ce.BWMaxBms = sf.DeliveryRateBms
	}
	if ce.Capped {
		return
	}
	if rwnd > 0 && float64(sf.Inflight) >= 0.90*float64(rwnd) {
		return
	}
	if ce.Cwnd < ce.SSThresh {
		ce.Cwnd = math.Min(2000.0, ce.Cwnd+1.0)
	} else {
		inc := 1.0 / math.Max(ce.Cwnd, 1.0)
		if nCoupled > 1 {
			inc /= float64(nCoupled)
		}
		ce.Cwnd = math.Min(2000.0, ce.Cwnd+inc)
	}
	ce.RateBms = math.Max(15.0, 1.05*(ce.Cwnd*float64(pktBytes))/math.Max(5.0, sf.SRTTMs))
}

func (AIMDAdapter) OnLoss(ce *CCState, nowMs float64, txMs float64, hasTx bool, rttMs float64, pktBytes int, _ int) {
	if hasTx && txMs <= ce.LastLossRedMs {
		return
	}
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, rttMs) {
		return
	}
	ce.SSThresh = math.Max(4.0, ce.Cwnd*0.5)
	ce.Cwnd = ce.SSThresh
	ce.LastLossRedMs = nowMs
	ce.RateBms = math.Max(15.0, 1.02*(ce.Cwnd*float64(pktBytes))/math.Max(5.0, rttMs))
}

// NewCCAdapter builds the CCAdapter matching mode.
func NewCCAdapter(mode CCMode) CCAdapter {
	switch mode {
	case CCOLIA:
		return OLIAAdapter{}
	case CCAIMD:
		return AIMDAdapter{}
	default:
		return UnifiedCUBICAdapter{}
	}
}

type flowState struct {
	workingSet   []*graph.PathDescriptor
	anchorID     string
	rates        map[string]float64
	weights      map[string]float64
	ccStates     map[string]*CCState
	lastCurateMs float64
	nCands       int
}

// Controller is the core SAPEX-NG multipath decision engine.
// Multiple flows share one HostInterfaceGraph automatically.
type Controller struct {
	mu      sync.Mutex
	cfg     Config
	graph   *graph.HostInterfaceGraph
	adapter CCAdapter
	flows   map[string]*flowState
	h8      [][]float64
	h16     [][]float64

	// Cached hierarchical (ingress -> egress) stratified candidate pool for 1,000-5,000+ paths
	candCacheLen   int
	candCacheFirst string
	candCacheLast  string
	candCache      []*graph.PathDescriptor
}

// NewController constructs a SAPEX-NG Controller attached to a host-wide shared HostInterfaceGraph.
func NewController(g *graph.HostInterfaceGraph, cfg Config) *Controller {
	cfg.normalize()
	if g == nil {
		g = graph.NewHostInterfaceGraph("default-host", 42)
	}
	return &Controller{
		cfg:     cfg,
		graph:   g,
		adapter: NewCCAdapter(cfg.CCMode),
		flows:   make(map[string]*flowState, 8),
		h8:      sylvesterHadamard(8),
		h16:     sylvesterHadamard(16),
	}
}

// Graph returns the shared HostInterfaceGraph.
func (c *Controller) Graph() *graph.HostInterfaceGraph { return c.graph }

// Config returns a copy of the active controller configuration.
func (c *Controller) Config() Config { return c.cfg }

func (c *Controller) getFlowStateLocked(flowID string) *flowState {
	fs, ok := c.flows[flowID]
	if !ok {
		fs = &flowState{
			rates:        make(map[string]float64, 8),
			weights:      make(map[string]float64, 8),
			ccStates:     make(map[string]*CCState, 8),
			lastCurateMs: -1e9,
		}
		c.flows[flowID] = fs
	}
	return fs
}

// stratifyCandidatesLocked performs O(N) cached two-level hierarchical (ingress -> egress)
// round-robin stratification across 1,000-5,000+ SCION paths so a high-fanout ingress never
// starves buried alternate-ingress corridors beyond CandidateCap.
func (c *Controller) stratifyCandidatesLocked(candidates []*graph.PathDescriptor) []*graph.PathDescriptor {
	n := len(candidates)
	if n <= c.cfg.CandidateCap {
		return candidates
	}
	firstID := candidates[0].ID
	lastID := candidates[n-1].ID
	if c.candCacheLen == n && c.candCacheFirst == firstID && c.candCacheLast == lastID && len(c.candCache) > 0 {
		return c.candCache
	}
	type outBucket struct {
		key   graph.DirEdge
		paths []*graph.PathDescriptor
	}
	type inGroup struct {
		key    graph.DirEdge
		byOut  map[graph.DirEdge][]*graph.PathDescriptor
		stream []*graph.PathDescriptor
	}
	inMap := make(map[graph.DirEdge]*inGroup, 16)
	inKeys := make([]graph.DirEdge, 0, 16)
	for _, p := range candidates {
		var eIn, eOut graph.DirEdge
		if len(p.DirEdges) > 0 {
			eIn = p.DirEdges[0]
			eOut = p.DirEdges[len(p.DirEdges)-1]
		}
		ig, ok := inMap[eIn]
		if !ok {
			ig = &inGroup{key: eIn, byOut: make(map[graph.DirEdge][]*graph.PathDescriptor, 16)}
			inMap[eIn] = ig
			inKeys = append(inKeys, eIn)
		}
		ig.byOut[eOut] = append(ig.byOut[eOut], p)
	}
	sort.Slice(inKeys, func(i, j int) bool {
		if inKeys[i].From != inKeys[j].From {
			return inKeys[i].From < inKeys[j].From
		}
		return inKeys[i].To < inKeys[j].To
	})
	for _, ik := range inKeys {
		ig := inMap[ik]
		obs := make([]outBucket, 0, len(ig.byOut))
		for ok, arr := range ig.byOut {
			sort.Slice(arr, func(i, j int) bool { return len(arr[i].DirEdges) < len(arr[j].DirEdges) })
			obs = append(obs, outBucket{key: ok, paths: arr})
		}
		sort.Slice(obs, func(i, j int) bool {
			if obs[i].key.From != obs[j].key.From {
				return obs[i].key.From < obs[j].key.From
			}
			return obs[i].key.To < obs[j].key.To
		})
		for oi := 0; ; oi++ {
			added := false
			for _, ob := range obs {
				if oi < len(ob.paths) {
					ig.stream = append(ig.stream, ob.paths[oi])
					added = true
				}
			}
			if !added {
				break
			}
		}
	}
	out := make([]*graph.PathDescriptor, 0, c.cfg.CandidateCap)
	for idx := 0; len(out) < c.cfg.CandidateCap; idx++ {
		added := false
		for _, ik := range inKeys {
			st := inMap[ik].stream
			if idx < len(st) {
				out = append(out, st[idx])
				added = true
				if len(out) >= c.cfg.CandidateCap {
					break
				}
			}
		}
		if !added {
			break
		}
	}
	c.candCacheLen = n
	c.candCacheFirst = firstID
	c.candCacheLast = lastID
	c.candCache = out
	return out
}

// countDisjointHiBWLocked counts mutually edge-disjoint verified high-BW paths (>= hiThresh)
// with zero heap allocations using a stack buffer for typical K<=4 working sets.
func (c *Controller) countDisjointHiBWLocked(paths []*graph.PathDescriptor, hiThresh float64) int {
	if len(paths) == 0 {
		return 0
	}
	var usedArr [32]graph.UndirEdge
	used := usedArr[:0]
	cnt := 0
	for _, p := range paths {
		pe := c.graph.PathStats[p.ID]
		if pe == nil || !pe.BWMeasured || pe.BWMbps < hiThresh {
			continue
		}
		overlap := false
		for _, ue := range p.UndirEdges {
			for _, u := range used {
				if u == ue {
					overlap = true
					break
				}
			}
			if overlap {
				break
			}
		}
		if !overlap {
			cnt++
			used = append(used, p.UndirEdges...)
		}
	}
	return cnt
}

func (c *Controller) effectiveIntent(fctx FlowContext) Intent {
	if c.cfg.Intent != IntentAuto {
		return c.cfg.Intent
	}
	if fctx.TransportMode == "cbr" {
		return IntentRealTime
	}
	if fctx.RemainingPackets > 0 && fctx.RemainingPackets <= 150 {
		return IntentInteractive
	}
	return IntentBulk
}

type scoredEntry struct {
	desc     *graph.PathDescriptor
	ip       *graph.InternedPath
	pot      float64
	lcb      float64
	verified bool
	uncert   float64
}

// Tick executes one SAPEX-NG control decision over up to 500+ SCION candidate paths.
// Designed for <100 us latency even at 500 paths!
func (c *Controller) Tick(
	fctx FlowContext,
	candidates []*graph.PathDescriptor,
	now time.Time,
	nowMs float64,
) TickResult {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	if len(candidates) > c.cfg.CandidateCap {
		candidates = c.stratifyCandidatesLocked(candidates)
	}
	fs := c.getFlowStateLocked(fctx.FlowID)
	fs.nCands = len(candidates)
	res := TickResult{
		Weights:  make(map[string]float64, c.cfg.KMax),
		Commands: make(map[string]SubflowCommand, c.cfg.KMax),
	}
	if len(candidates) == 0 {
		return res
	}

	intent := c.effectiveIntent(fctx)
	drainDur := c.cfg.Policy.ExpiryDrain
	if drainDur <= 0 {
		drainDur = 1500 * time.Millisecond
	}

	// O(K) fast-path validity check on current working set BEFORE scanning all 500 candidates!
	wsValid := len(fs.workingSet) > 0
	if wsValid {
		for _, p := range fs.workingSet {
			if c.graph.IsPathQuarantinedLocked(p, nowMs) {
				wsValid = false
				break
			}
			if !p.Expiry.IsZero() && p.Expiry.Sub(now) <= drainDur {
				wsValid = false
				break
			}
		}
	}
	needsCurate := !wsValid || (nowMs-fs.lastCurateMs) >= c.cfg.TCurateMs
	if !needsCurate && len(fs.workingSet) < c.cfg.KMax && len(candidates) > len(fs.workingSet) && len(candidates) <= 12 {
		needsCurate = true
	}
	effProbeInt := c.cfg.ShadowProbeIntervalMs
	inRegimeShift := nowMs < c.graph.RegimeShiftUntilMs
	if len(candidates) > 20 {
		hiDisj := c.countDisjointHiBWLocked(fs.workingSet, 25.0)
		needMoreHi := hiDisj < minInt(c.cfg.KMax, 2) || inRegimeShift
		if !needMoreHi || (c.graph.ShadowProbesSent >= 48 && !inRegimeShift) {
			if effProbeInt < c.cfg.TCurateMs {
				effProbeInt = c.cfg.TCurateMs // Align steady-state refresh with slow curation ticks!
			}
		} else if c.graph.HasProvenHiEdge && effProbeInt > 90.0 {
			effProbeInt = 90.0 // Rapid Phase-2 Backbone-Anchored Differential Splice probing!
		} else if (c.graph.ShadowProbesSent < 40 || inRegimeShift) && effProbeInt > 100.0 {
			effProbeInt = 100.0
		}
	}
	probeDue := c.cfg.EnableShadowProbing && (nowMs-c.graph.LastShadowProbeMs) >= effProbeInt

	var healthy []*graph.PathDescriptor
	var draining map[string]bool
	var scoredList []scoredEntry

	if needsCurate || probeDue {
		healthy, draining = c.cfg.Policy.FilterPaths(candidates, c.graph, now, nowMs)
		if len(healthy) == 0 {
			var bestF *graph.PathDescriptor
			bestHold := math.Inf(1)
			for _, p := range candidates {
				if !p.Expiry.IsZero() && !now.Before(p.Expiry) {
					continue
				}
				h := c.graph.HoldExpiryLocked(p)
				if bestF == nil || h < bestHold {
					bestF = p
					bestHold = h
				}
			}
			if bestF != nil {
				fs.workingSet = []*graph.PathDescriptor{bestF}
				fs.anchorID = bestF.ID
				fs.weights = map[string]float64{bestF.ID: 1.0}
				res.WorkingSet = fs.workingSet
				res.Admitted = fs.workingSet
				res.Weights[bestF.ID] = 1.0
			}
			return res
		}
		// Pre-decay all unique edges ONCE in O(|E|) (~70 edges instead of 2,500 lookups!)
		c.graph.PrepareEdgeTickCacheLocked(nowMs)

		bulkBWRef := 0.0
		if intent == IntentBulk {
			for _, pe := range c.graph.PathStats {
				if pe.Verified && pe.BWMeasured && pe.BWMbps > bulkBWRef {
					bulkBWRef = pe.BWMbps
				}
			}
		}
		scoredList = make([]scoredEntry, len(healthy))
		bestVerPot := math.Inf(1)
		wsPots := make(map[string]float64, len(fs.workingSet))
		for _, wp := range fs.workingSet {
			wsPots[wp.ID] = -1e18
		}
		for i, p := range healthy {
			ip := c.graph.InternPathLocked(p)
			pot, lcb, uncert := c.graph.PredictFastLocked(p, ip, nowMs, c.cfg.WQ, 18.0, bulkBWRef)
			pe := ip.PE
			ver := pe != nil && pe.Verified && (nowMs-pe.LastAckMs) < 25000.0
			scoredList[i] = scoredEntry{desc: p, ip: ip, pot: pot, lcb: lcb, verified: ver, uncert: uncert}
			if ver && pot < bestVerPot {
				bestVerPot = pot
			}
			if _, inWS := wsPots[p.ID]; inWS {
				wsPots[p.ID] = pot
			}
		}
		if !needsCurate && wsValid && (nowMs-fs.lastCurateMs) >= 350.0 {
			// Off-cycle fast curation ONLY when a newly verified high-capacity path (>= 25 Mbps)
			// can upgrade a lower-capacity slot in the working set — never thrash active paths
			// due to transient queue/loss spikes on a shared congested bottleneck!
			wsHasLowBW := false
			for _, wp := range fs.workingSet {
				peW := c.graph.PathStats[wp.ID]
				if peW == nil || !peW.BWMeasured || peW.BWMbps < 25.0 {
					wsHasLowBW = true
					break
				}
			}
			if wsHasLowBW && bulkBWRef >= 25.0 {
				needsCurate = true
			} else {
				worstWSPot := -1e18
				for _, v := range wsPots {
					if v > worstWSPot {
						worstWSPot = v
					}
				}
				if bestVerPot+350.0 < worstWSPot {
					needsCurate = true
				}
			}
		}
	}

	if needsCurate {
		fs.workingSet = c.curateWorkingSetLocked(healthy, draining, scoredList, fs, nowMs, intent)
		fs.lastCurateMs = nowMs
	}
	if len(fs.workingSet) == 0 {
		return res
	}

	// Dynamic K admission: Intent + BDP-Aware W_rx Do-No-Harm Gate (anchored to fastest verified path pFast)
	anchor := fs.workingSet[0]
	pFast := anchor
	minFastRTT := c.pathMinRTTLocked(anchor)
	for _, p := range fs.workingSet[1:] {
		r := c.pathMinRTTLocked(p)
		if r < minFastRTT {
			minFastRTT = r
			pFast = p
		}
	}

	admitted := make([]*graph.PathDescriptor, 0, len(fs.workingSet))
	admitted = append(admitted, anchor)

	if intent == IntentInteractive {
		peA, okA := c.graph.PathStats[anchor.ID]
		anchorCong := okA && peA.Verified && (peA.QMs > 15.0 || peA.LossEWMA > 0.01)
		if anchorCong {
			for _, p := range fs.workingSet[1:] {
				if c.passesBDPRwndGateLocked(p, anchor, pFast, fs, fctx) {
					admitted = append(admitted, p)
					break
				}
			}
		}
	} else {
		peA := c.graph.PathStats[anchor.ID]
		anchorBW := 0.0
		if peA != nil && peA.BWMeasured {
			anchorBW = peA.BWMbps
		}
		for _, p := range fs.workingSet[1:] {
			peP := c.graph.PathStats[p.ID]
			if fctx.TransportMode == "cc" && fctx.RwndPackets > 0 && (peP == nil || !peP.Verified) {
				if peP == nil || (nowMs-peP.LastProbeMs) >= 500.0 {
					peNew := c.graph.EnsurePathLocked(p.ID, priorD0(p))
					peNew.LastProbeMs = nowMs
					useWarmPair := intent == IntentBulk && len(healthy) <= 12 && (fctx.RwndPackets <= 0 || fctx.RwndPackets >= 1024)
					res.Probes = append(res.Probes, ProbeRequest{
						Desc:       p,
						PacketPair: useWarmPair,
						PairSize:   512,
						Kind:       "explore",
					})
				}
				continue
			}
			if !c.passesBDPRwndGateLocked(p, anchor, pFast, fs, fctx) {
				continue
			}
			if intent == IntentBulk && anchorBW >= 30.0 && peP != nil && peP.BWMeasured && peP.BWMbps < 0.30*anchorBW && len(admitted) >= 2 {
				continue
			}
			admitted = append(admitted, p)
		}
	}

	// Estimate aggregate demand R(t) and solve O(K log K) Kirchhoff water-filling with TV slew cap
	demandMbps := fctx.OfferedCBRMbps
	floorFrac := 0.003
	if fctx.TransportMode != "cbr" {
		totBms := 0.0
		for _, p := range admitted {
			if ce, ok := fs.ccStates[p.ID]; ok {
				totBms += ce.RateBms
			} else if sf, ok := fctx.Subflows[p.ID]; ok {
				totBms += sf.DeliveryRateBms
			}
		}
		demandMbps = math.Max(10.0, totBms*8.0/1000.0)
		floorFrac = 0.01
	} else if demandMbps <= 0 {
		demandMbps = 12.0
	}

	weights := c.solveKirchhoffWaterfillLocked(admitted, fs, nowMs, demandMbps, floorFrac)

	// Host-shared disjoint-corridor shadow exploration across 100-500+ paths
	if probeDue && len(scoredList) > 0 {
		exploreProbes := c.planShadowProbesLocked(healthy, draining, admitted, scoredList, nowMs, intent, fctx)
		res.Probes = append(res.Probes, exploreProbes...)
	}

	// Host-coordinated two-stage Walsh-Hadamard Lock-In tomography
	if c.cfg.EnableLockIn {
		c.maybeStepLockInLocked(admitted, nowMs)
	}

	// Compute per-subflow CC/pacing/warm-standby commands
	for idx, p := range admitted {
		sf := fctx.Subflows[p.ID]
		cmd := c.buildSubflowCommandLocked(p, idx, anchor, admitted, fs, fctx, sf, weights[p.ID], len(candidates), nowMs, intent)
		res.Commands[p.ID] = cmd
	}

	res.WorkingSet = append([]*graph.PathDescriptor(nil), fs.workingSet...)
	res.Admitted = admitted
	res.Weights = weights
	return res
}

// ---------------------------------------------------------------------------
// Pillar 1: Unit-Normalized Hypergraph Log-Det Curation + Dynamic K
// ---------------------------------------------------------------------------

func (c *Controller) curateWorkingSetLocked(
	healthy []*graph.PathDescriptor,
	draining map[string]bool,
	scoredList []scoredEntry,
	fs *flowState,
	nowMs float64,
	intent Intent,
) []*graph.PathDescriptor {
	poolAll := make([]scoredEntry, 0, len(scoredList))
	for _, se := range scoredList {
		if !draining[se.desc.ID] {
			poolAll = append(poolAll, se)
		}
	}
	if len(poolAll) == 0 {
		poolAll = scoredList
	}
	if len(poolAll) == 0 {
		return nil
	}

	verified := make([]scoredEntry, 0, len(poolAll))
	for _, se := range poolAll {
		if se.verified {
			verified = append(verified, se)
		}
	}

	prevWSSet := make(map[string]bool, len(fs.workingSet))
	for _, p := range fs.workingSet {
		prevWSSet[p.ID] = true
	}

	// Compute true topological bridges over ALL healthy paths ONCE so bridge-sharing
	// active paths never thrash against idle peers when the bridge is congested!
	eBridge := computeBridgeEdges(healthy)
	aUniv := computeUnivASes(healthy)
	hasBridge := len(eBridge) > 0
	c.graph.HasUniversalBridge = hasBridge

	bestVerifiedBW := 0.0
	for _, se := range verified {
		if pe := c.graph.PathStats[se.desc.ID]; pe != nil && pe.BWMeasured && pe.BWMbps > bestVerifiedBW {
			bestVerifiedBW = pe.BWMbps
		}
	}
	bwRef := math.Min(bestVerifiedBW, 100.0)

	curateKey := func(se scoredEntry) float64 {
		bonus := 0.0
		if prevWSSet[se.desc.ID] && !draining[se.desc.ID] {
			pe := c.graph.PathStats[se.desc.ID]
			if pe == nil {
				bonus = 120.0
			} else {
				// Keep active working-set paths stable against idle-path Q=0 illusions and
				// overlapping clones, while ALWAYS letting a genuinely higher-capacity corridor
				// (>= 25 Mbps) replace a narrow (< 0.45 * min(bestBW, 100)) path immediately!
				capOK := bestVerifiedBW < 25.0 || (pe.BWMeasured && pe.BWMbps >= 0.45*bwRef)
				if capOK && pe.LossEWMA < 0.15 {
					if hasBridge {
						bonus = 600.0
					} else {
						bonus = 240.0
					}
				} else if pe.LossEWMA < 0.08 && (bestVerifiedBW < 25.0 || !pe.BWMeasured || pe.BWMbps >= 0.35*bwRef) {
					bonus = 80.0
				}
			}
		}
		return se.pot - bonus
	}

	// On large pools (>12) in Bulk mode, ONLY restrict verified candidates to hiBW once
	// >= 2 MUTUALLY non-bridge edge-disjoint high-BW trunks exist! Never collapse to K=1
	// when two overlapping 55 Mbps paths are found before Backbone Splice discovers gem #2!
	if intent == IntentBulk && len(poolAll) > 12 && len(verified) > 0 && bestVerifiedBW >= 25.0 {
		hiBW := make([]scoredEntry, 0, len(verified))
		for _, se := range verified {
			pe := c.graph.PathStats[se.desc.ID]
			if pe != nil && ((pe.BWMeasured && pe.BWMbps >= 0.45*bwRef) || (se.desc.ID == fs.anchorID && pe.BWMbps >= 0.45*bwRef)) {
				hiBW = append(hiBW, se)
			}
		}
		if len(hiBW) >= 2 {
			sort.Slice(hiBW, func(i, j int) bool { return curateKey(hiBW[i]) < curateKey(hiBW[j]) })
			usedHiE := make(map[graph.UndirEdge]struct{}, 16)
			hiDisjCnt := 0
			for _, se := range hiBW {
				overlap := false
				for _, ue := range se.desc.UndirEdges {
					if _, isB := eBridge[ue]; isB {
						continue
					}
					if _, hit := usedHiE[ue]; hit {
						overlap = true
						break
					}
				}
				if !overlap {
					hiDisjCnt++
					for _, ue := range se.desc.UndirEdges {
						if _, isB := eBridge[ue]; !isB {
							usedHiE[ue] = struct{}{}
						}
					}
					if hiDisjCnt >= 2 {
						break
					}
				}
			}
			if hiDisjCnt >= 2 {
				verified = hiBW
			}
		}
	}

	topPool := make([]*graph.PathDescriptor, 0, c.cfg.CuratePoolM)
	potMap := make(map[string]float64, c.cfg.CuratePoolM)

	if len(verified) > 0 {
		sort.Slice(verified, func(i, j int) bool { return curateKey(verified[i]) < curateKey(verified[j]) })
		lim := minInt(len(verified), c.cfg.CuratePoolM)
		for i := 0; i < lim; i++ {
			se := verified[i]
			topPool = append(topPool, se.desc)
			potMap[se.desc.ID] = curateKey(se)
		}
		if len(topPool) < c.cfg.KMax {
			unver := make([]scoredEntry, 0, len(poolAll)-len(verified))
			for _, se := range poolAll {
				if !se.verified {
					unver = append(unver, se)
				}
			}
			sort.Slice(unver, func(i, j int) bool { return unver[i].lcb < unver[j].lcb })
			need := minInt(c.cfg.KMax-len(topPool), len(unver))
			for i := 0; i < need; i++ {
				topPool = append(topPool, unver[i].desc)
				potMap[unver[i].desc.ID] = unver[i].pot
			}
		}
	} else {
		sorted := append([]scoredEntry(nil), poolAll...)
		sort.Slice(sorted, func(i, j int) bool { return sorted[i].lcb < sorted[j].lcb })
		lim := minInt(len(sorted), c.cfg.CuratePoolM)
		for i := 0; i < lim; i++ {
			topPool = append(topPool, sorted[i].desc)
			potMap[sorted[i].desc.ID] = sorted[i].pot
		}
	}
	if len(topPool) == 0 {
		return nil
	}

	// Sticky anchor with 12 ms hysteresis
	bestCand := topPool[0]
	bestPot := potMap[bestCand.ID]
	for _, p := range topPool[1:] {
		if potMap[p.ID] < bestPot {
			bestPot = potMap[p.ID]
			bestCand = p
		}
	}
	anchor := bestCand
	if prevPot, ok := potMap[fs.anchorID]; ok && !draining[fs.anchorID] && prevPot <= bestPot+12.0 {
		for _, p := range topPool {
			if p.ID == fs.anchorID {
				anchor = p
				break
			}
		}
	}
	fs.anchorID = anchor.ID
	if c.cfg.KMax == 1 || len(topPool) == 1 {
		return []*graph.PathDescriptor{anchor}
	}

	// Build unit-normalized hypergraph features using TRUE topological bridges over all healthy paths!
	feats := c.buildUnitFeaturesLocked(topPool, eBridge, aUniv, nowMs)

	minPot := math.Max(1.0, bestPot)
	phi := make([]float64, len(topPool))
	idxByID := make(map[string]int, len(topPool))
	for i, p := range topPool {
		idxByID[p.ID] = i
		relD := math.Max(0.0, (potMap[p.ID]-minPot)/minPot)
		sblF := c.graph.SBLFractionLocked(p, nowMs)
		phi[i] = 1.0 / (1.0 + 1.2*relD + 3.0*sblF)
	}

	nTop := len(topPool)
	dots := make([]float64, nTop*nTop)
	for i := 0; i < nTop; i++ {
		dots[i*nTop+i] = dotFeat(feats[i], feats[i])
		for j := i + 1; j < nTop; j++ {
			d := dotFeat(feats[i], feats[j])
			dots[i*nTop+j] = d
			dots[j*nTop+i] = d
		}
	}

	lam := 0.25
	if len(poolAll) > 12 {
		lam = 0.08
	}

	selected := []*graph.PathDescriptor{anchor}
	selIdx := []int{idxByID[anchor.ID]}
	selEdges := make(map[graph.UndirEdge]struct{}, len(anchor.UndirEdges)*c.cfg.KMax)
	for _, ue := range anchor.UndirEdges {
		if _, isB := eBridge[ue]; !isB {
			selEdges[ue] = struct{}{}
		}
	}
	used := make([]bool, nTop)
	used[idxByID[anchor.ID]] = true

	logDetSub := func(candIdx int) float64 {
		k := len(selIdx) + 1
		G := make([][]float64, k)
		for i := 0; i < k; i++ {
			G[i] = make([]float64, k)
		}
		for i := 0; i < k; i++ {
			ii := candIdx
			if i < len(selIdx) {
				ii = selIdx[i]
			}
			si := math.Sqrt(phi[ii])
			for j := i; j < k; j++ {
				jj := candIdx
				if j < len(selIdx) {
					jj = selIdx[j]
				}
				sj := math.Sqrt(phi[jj])
				val := (si * sj / lam) * dots[ii*nTop+jj]
				if i == j {
					val += 1.0
				}
				G[i][j] = val
				G[j][i] = val
			}
		}
		return choleskyLogDet(G)
	}

	for len(selected) < c.cfg.KMax {
		var candIndices []int
		if len(poolAll) > 12 {
			// Strict non-bridge edge-disjointness on large DAGs (zero self-collision!)
			for i, p := range topPool {
				if used[i] {
					continue
				}
				overlap := false
				for _, ue := range p.UndirEdges {
					if _, isB := eBridge[ue]; isB {
						continue
					}
					if _, hit := selEdges[ue]; hit {
						overlap = true
						break
					}
				}
				if !overlap {
					candIndices = append(candIndices, i)
				}
			}
			if len(candIndices) == 0 {
				break
			}
		} else {
			for i := 0; i < nTop; i++ {
				if !used[i] {
					candIndices = append(candIndices, i)
				}
			}
			if len(candIndices) == 0 {
				break
			}
		}

		bestI := -1
		bestVal := -1e18
		for _, ci := range candIndices {
			v := logDetSub(ci)
			if v > bestVal {
				bestVal = v
				bestI = ci
			}
		}
		if bestI < 0 {
			break
		}
		used[bestI] = true
		p := topPool[bestI]
		selected = append(selected, p)
		selIdx = append(selIdx, bestI)
		for _, ue := range p.UndirEdges {
			if _, isB := eBridge[ue]; !isB {
				selEdges[ue] = struct{}{}
			}
		}
	}
	return selected
}

func computeBridgeEdges(pool []*graph.PathDescriptor) map[graph.UndirEdge]struct{} {
	res := make(map[graph.UndirEdge]struct{})
	if len(pool) == 0 {
		return res
	}
	for _, ue := range pool[0].UndirEdges {
		allHave := true
		for _, p := range pool[1:] {
			if _, ok := p.UndirEdgeSet[ue]; !ok {
				allHave = false
				break
			}
		}
		if allHave {
			res[ue] = struct{}{}
		}
	}
	return res
}

func computeUnivASes(pool []*graph.PathDescriptor) map[string]struct{} {
	res := make(map[string]struct{})
	if len(pool) == 0 || len(pool[0].TransitASes) == 0 {
		return res
	}
	for _, a := range pool[0].TransitASes {
		ok := true
		for _, p := range pool[1:] {
			found := false
			for _, b := range p.TransitASes {
				if b == a {
					found = true
					break
				}
			}
			if !found {
				ok = false
				break
			}
		}
		if ok {
			res[a] = struct{}{}
		}
	}
	return res
}

type featVec map[string]float64

func (c *Controller) buildUnitFeaturesLocked(
	pool []*graph.PathDescriptor,
	eBridge map[graph.UndirEdge]struct{},
	aUniv map[string]struct{},
	nowMs float64,
) []featVec {
	poolSet := make(map[string]bool, len(pool))
	for _, p := range pool {
		poolSet[p.ID] = true
	}
	latMap := make(map[string][]struct {
		key string
		w   float64
	}, len(pool))
	for pk, info := range c.graph.LatentPairs {
		if nowMs >= info.ExpiryMs {
			delete(c.graph.LatentPairs, pk)
			continue
		}
		if poolSet[pk.P1] && poolSet[pk.P2] {
			w := math.Sqrt(math.Max(0.1, info.Weight))
			k := "l:" + pk.P1 + "|" + pk.P2
			latMap[pk.P1] = append(latMap[pk.P1], struct {
				key string
				w   float64
			}{k, w})
			latMap[pk.P2] = append(latMap[pk.P2], struct {
				key string
				w   float64
			}{k, w})
		}
	}

	feats := make([]featVec, len(pool))
	for i, p := range pool {
		f := make(featVec, len(p.UndirEdges)+len(p.TransitASes)+2)
		var eRes []graph.UndirEdge
		for _, ue := range p.UndirEdges {
			if _, isB := eBridge[ue]; !isB {
				eRes = append(eRes, ue)
			}
		}
		if len(eRes) > 0 {
			inv := 1.0 / math.Sqrt(float64(len(eRes)))
			for _, ue := range eRes {
				f["e:"+ue.A+"|"+ue.B] = inv
			}
		}
		var aRes []string
		for _, a := range p.TransitASes {
			if _, isU := aUniv[a]; !isU {
				aRes = append(aRes, a)
			}
		}
		if len(aRes) > 0 {
			inv := 0.5 / math.Sqrt(float64(len(aRes)))
			for _, a := range aRes {
				f["a:"+a] = inv
			}
		}
		for _, le := range latMap[p.ID] {
			f[le.key] = le.w
		}
		normSq := 0.0
		for _, v := range f {
			normSq += v * v
		}
		if normSq > 1e-12 {
			invN := 1.0 / math.Sqrt(normSq)
			for k, v := range f {
				f[k] = v * invN
			}
		}
		feats[i] = f
	}
	return feats
}

func dotFeat(a, b featVec) float64 {
	if len(a) > len(b) {
		a, b = b, a
	}
	s := 0.0
	for k, v := range a {
		if bv, ok := b[k]; ok {
			s += v * bv
		}
	}
	return s
}

func choleskyLogDet(G [][]float64) float64 {
	k := len(G)
	if k == 0 {
		return 0.0
	}
	if k == 1 {
		return math.Log(math.Max(G[0][0], 1e-12))
	}
	L := make([][]float64, k)
	for i := 0; i < k; i++ {
		L[i] = make([]float64, k)
	}
	logdet := 0.0
	for i := 0; i < k; i++ {
		for j := 0; j <= i; j++ {
			s := G[i][j]
			for m := 0; m < j; m++ {
				s -= L[i][m] * L[j][m]
			}
			if i == j {
				if s <= 1e-12 {
					return -1e9
				}
				v := math.Sqrt(s)
				L[i][j] = v
				logdet += 2.0 * math.Log(v)
			} else {
				L[i][j] = s / L[j][j]
			}
		}
	}
	return logdet
}

// ---------------------------------------------------------------------------
// Dynamic K BDP-Aware W_rx Do-No-Harm Gate (Invariant I1)
// ---------------------------------------------------------------------------

func (c *Controller) pathMinRTTLocked(p *graph.PathDescriptor) float64 {
	if pe, ok := c.graph.PathStats[p.ID]; ok && pe.Verified {
		return pe.MinRTTMs
	}
	return 2.0 * priorD0(p)
}

func (c *Controller) passesBDPRwndGateLocked(
	pBackup *graph.PathDescriptor,
	anchor *graph.PathDescriptor,
	pFast *graph.PathDescriptor,
	fs *flowState,
	fctx FlowContext,
) bool {
	if !c.cfg.EnableBDPRwndGate || fctx.TransportMode != "cc" || fctx.RwndPackets <= 0 {
		return true
	}
	peB := c.graph.PathStats[pBackup.ID]
	if peB == nil || !peB.Verified {
		return false
	}
	pktB := float64(c.cfg.PacketSizeBytes)

	// Check 1: Direct Anchor Receive-Window Saturation Guard.
	// If the anchor itself already saturates > 0.85 * W_rx (e.g. a 55 Mbps / 118 ms gem at W_rx=256),
	// NEVER admit a slower-capacity or equal-RTT backup (e.g. an 8 Mbps / 82 ms path that would poison W_rx!).
	if anchor != nil && anchor.ID != pBackup.ID {
		peA := c.graph.PathStats[anchor.ID]
		sfA, hasSFA := fctx.Subflows[anchor.ID]
		ceA := fs.ccStates[anchor.ID]
		bwABms := 0.0
		if ceA != nil && ceA.BWMaxBms > bwABms {
			bwABms = ceA.BWMaxBms
		}
		if hasSFA && sfA.TotalAcked >= 8 && sfA.DeliveryRateBms > bwABms {
			bwABms = sfA.DeliveryRateBms
		}
		if peA != nil && peA.BWMeasured && peA.BWMbps*125.0 > bwABms {
			bwABms = peA.BWMbps * 125.0
		}
		tauA := c.pathMinRTTLocked(anchor)
		if hasSFA && sfA.TotalAcked > 0 && sfA.MinRTTMs > 0 {
			tauA = sfA.MinRTTMs
		}
		tauBCheck := peB.MinRTTMs
		if sfB0, ok := fctx.Subflows[pBackup.ID]; ok && sfB0.TotalAcked > 0 && sfB0.MinRTTMs > 0 {
			tauBCheck = sfB0.MinRTTMs
		}
		anchorBDP := (bwABms / math.Max(pktB, 1.0)) * tauA
		anchorUncong := peA == nil || (peA.QMs < 15.0 && peA.LossEWMA < 0.015)
		anchorSatWin := ceA != nil && ceA.Cwnd >= 0.70*float64(fctx.RwndPackets)
		if bwABms > 500.0 && anchorBDP > 1.20*float64(fctx.RwndPackets) && (anchorUncong || anchorSatWin) {
			// Only admit pBackup if it is BOTH strictly faster RTT (<0.85*tauA) AND comparable high BW (>=0.70*bwA)
			bwBBms := 0.0
			if peB.BWMeasured {
				bwBBms = peB.BWMbps * 125.0
			}
			if !(tauBCheck < 0.85*tauA && bwBBms >= 0.70*bwABms) {
				return false
			}
		}
	}

	peF := c.graph.PathStats[pFast.ID]
	sfF, hasSFF := fctx.Subflows[pFast.ID]
	sfB, hasSFB := fctx.Subflows[pBackup.ID]

	tauF := c.pathMinRTTLocked(pFast)
	if hasSFF && sfF.TotalAcked > 0 && sfF.MinRTTMs > 0 {
		tauF = sfF.MinRTTMs
	}
	tauB := peB.MinRTTMs
	if hasSFB && sfB.TotalAcked > 0 && sfB.MinRTTMs > 0 {
		tauB = sfB.MinRTTMs
	}
	skewMs := math.Max(0.0, tauB-tauF)
	bwFastBms := 0.0
	ceF := fs.ccStates[pFast.ID]
	if ceF != nil && ceF.BWMaxBms > bwFastBms {
		bwFastBms = ceF.BWMaxBms
	}
	if hasSFF && sfF.TotalAcked >= 8 && sfF.DeliveryRateBms > bwFastBms {
		bwFastBms = sfF.DeliveryRateBms
	}
	if peF != nil && peF.BWMeasured && peF.BWMbps*125.0 > bwFastBms {
		bwFastBms = peF.BWMbps * 125.0
	}
	stillInSS := (ceF != nil && ceF.Cwnd < ceF.SSThresh) && (!hasSFF || sfF.TotalAcked < 80) && (peF == nil || !peF.BWMeasured)
	trueRFastPms := 0.0
	if bwFastBms > 500.0 {
		trueRFastPms = bwFastBms / pktB
	}
	var rFastPms float64
	if bwFastBms > 500.0 && !stillInSS {
		rFastPms = math.Max(0.5, trueRFastPms)
	} else {
		rFastPms = math.Max(3.0, trueRFastPms)
	}
	if hasSFF && sfF.TotalAcked >= 16 {
		winRate := math.Min(sfF.Cwnd, float64(fctx.RwndPackets)) / math.Max(sfF.SRTTMs, 5.0)
		if 0.85*winRate > rFastPms {
			rFastPms = 0.85 * winRate
		}
		if 0.85*winRate > trueRFastPms {
			trueRFastPms = 0.85 * winRate
		}
	}
	// Check 2: Hetero-RTT HoL Skew Bound
	if skewMs > 25.0 {
		return (rFastPms * tauB) <= 0.80*float64(fctx.RwndPackets)
	}
	fastUncong := peF == nil || (peF.QMs < 15.0 && peF.LossEWMA < 0.015)
	fastSatWin := ceF != nil && ceF.Cwnd >= 0.70*float64(fctx.RwndPackets)
	if trueRFastPms > 0.0 &&
		tauB >= 0.90*tauF &&
		(fastUncong || fastSatWin) &&
		(trueRFastPms*math.Max(tauF, tauB)) > 1.20*float64(fctx.RwndPackets) {
		return false
	}
	return true
}

// ---------------------------------------------------------------------------
// Pillar 2: Exact O(K log K) RTT-Clocked Kirchhoff Water-Filling + TV Slew Cap
// ---------------------------------------------------------------------------

func (c *Controller) pathPotentialMsLocked(p *graph.PathDescriptor, rMbps, nowMs, dScale float64) (pot, d0, srtt float64) {
	pe := c.graph.PathStats[p.ID]
	if pe == nil || !pe.Verified {
		gp, _, _ := c.graph.PredictGraphPotentialLocked(p, nowMs, c.cfg.WQ, 18.0, 0.0)
		pr := priorD0(p)
		return gp, pr, 2.0 * pr
	}
	dt := math.Max(0.0, nowMs-pe.LastTsMs)
	dec := 1.0
	if dt > 0 {
		dec = math.Exp(-dt / 6000.0)
	}
	q := pe.QMs * dec
	lossEff := pe.LossEWMA * dec
	ecnEff := pe.ECNEWMA * dec
	sblF := c.graph.SBLFractionLocked(p, nowMs)
	z := dScale * (math.Min(math.Max(0.0, lossEff-0.001)/0.02, 6.0) +
		0.6*math.Min(ecnEff/0.05, 4.0) +
		2.0*sblF)
	cHat := math.Max(5.0, pe.BWMbps)
	return pe.D0Ms + c.cfg.WQ*q + z + (rMbps / cHat), pe.D0Ms, math.Max(2.0, pe.SRTTMs)
}

func (c *Controller) solveKirchhoffWaterfillLocked(
	active []*graph.PathDescriptor,
	fs *flowState,
	nowMs float64,
	totalDemandMbps float64,
	floorFrac float64,
) map[string]float64 {
	k := len(active)
	weights := make(map[string]float64, k)
	if k == 0 {
		return weights
	}
	if k == 1 {
		id := active[0].ID
		fs.rates = map[string]float64{id: totalDemandMbps}
		weights[id] = 1.0
		fs.weights = weights
		return weights
	}

	eBridge := computeBridgeEdges(active)
	edgeMult := make(map[graph.UndirEdge]int, k*6)
	for _, p := range active {
		for _, ue := range p.UndirEdges {
			if _, isB := eBridge[ue]; !isB {
				edgeMult[ue]++
			}
		}
	}

	curR := make([]float64, k)
	sumR := 0.0
	for i, p := range active {
		if r, ok := fs.rates[p.ID]; ok && r > 0 {
			curR[i] = r
		} else {
			curR[i] = totalDemandMbps * floorFrac
		}
		sumR += curR[i]
	}
	if sumR <= 1e-9 {
		for i := range curR {
			curR[i] = totalDemandMbps / float64(k)
		}
	} else {
		scale := totalDemandMbps / sumR
		for i := range curR {
			curR[i] *= scale
		}
	}

	d0Min := math.Inf(1)
	for _, p := range active {
		d0 := priorD0(p)
		if pe := c.graph.PathStats[p.ID]; pe != nil && pe.Verified {
			d0 = pe.D0Ms
		}
		if d0 < d0Min {
			d0Min = d0
		}
	}
	dScale := math.Max(d0Min, 20.0)

	pot := make([]float64, k)
	g := make([]float64, k)
	rMin := make([]float64, k)
	type bp struct {
		v   float64
		idx int
	}
	bps := make([]bp, k)
	sumRMin := 0.0
	for i, p := range active {
		ep, _, tauP := c.pathPotentialMsLocked(p, curR[i], nowMs, dScale)
		pot[i] = ep
		nP := 1
		for _, ue := range p.UndirEdges {
			if _, isB := eBridge[ue]; !isB {
				if edgeMult[ue] > nP {
					nP = edgeMult[ue]
				}
			}
		}
		nyq := math.Min(1.0, c.cfg.TFastMs/math.Max(tauP, 1.0))
		g[i] = math.Max(1e-6, (c.cfg.Kappa*totalDemandMbps/(float64(nP)*dScale))*nyq)
		rMin[i] = floorFrac * totalDemandMbps
		sumRMin += rMin[i]
		bps[i] = bp{v: pot[i] + (rMin[i]-curR[i])/g[i], idx: i}
	}
	sort.Slice(bps, func(i, j int) bool { return bps[i].v < bps[j].v })

	targetExcess := math.Max(0.0, totalDemandMbps-sumRMin)
	gSum, gvSum := 0.0, 0.0
	vStar := bps[k-1].v
	for i, b := range bps {
		gSum += g[b.idx]
		gvSum += g[b.idx] * b.v
		vCand := (targetExcess + gvSum) / gSum
		nextV := math.Inf(1)
		if i+1 < k {
			nextV = bps[i+1].v
		}
		if vCand <= nextV+1e-9 {
			vStar = vCand
			break
		}
	}

	propR := make([]float64, k)
	ps := 0.0
	for i := 0; i < k; i++ {
		propR[i] = math.Max(rMin[i], curR[i]+g[i]*(vStar-pot[i]))
		ps += propR[i]
	}
	if ps > 1e-9 {
		sc := totalDemandMbps / ps
		for i := range propR {
			propR[i] *= sc
		}
	}

	// Exact adaptive Total-Variation slew cap b_slew
	tv := 0.0
	for i := 0; i < k; i++ {
		tv += math.Abs(propR[i]/totalDemandMbps - curR[i]/totalDemandMbps)
	}
	tv *= 0.5
	gamma := 1.0
	if tv > 1e-12 && c.cfg.BSlew/tv < 1.0 {
		gamma = c.cfg.BSlew / tv
	}

	newRates := make(map[string]float64, k)
	fsSum := 0.0
	for i, p := range active {
		r := curR[i] + gamma*(propR[i]-curR[i])
		newRates[p.ID] = r
		fsSum += r
	}
	for _, p := range active {
		if fsSum > 1e-9 {
			weights[p.ID] = newRates[p.ID] / fsSum
		} else {
			weights[p.ID] = 1.0 / float64(k)
		}
	}
	fs.rates = newRates
	fs.weights = weights
	return weights
}

// ---------------------------------------------------------------------------
// Pillar 3: Unified Paced CC & Warm-Standby Parking
// ---------------------------------------------------------------------------

func (c *Controller) ensureCCStateLocked(
	fs *flowState,
	p *graph.PathDescriptor,
	sf SubflowView,
	rwnd int,
	nCands int,
) *CCState {
	if ce, ok := fs.ccStates[p.ID]; ok {
		return ce
	}
	pktB := float64(c.cfg.PacketSizeBytes)
	initCwnd := 10.0
	initSS := 2000.0

	// Safe Paced Careful Resume (draft-ietf-tsvwg-careful-resume) with Overlap Safety:
	// Never launch IW > 10 onto an edge already carrying active in-flight packets on another subflow!
	pe := c.graph.PathStats[p.ID]
	peA := c.graph.PathStats[fs.anchorID]
	anchorClean := peA == nil || (peA.QMs < 6.0 && peA.LossEWMA < 0.005)
	carefulOK := nCands > 12 || (anchorClean && (rwnd <= 0 || rwnd >= 1024))
	if carefulOK {
		for _, wp := range fs.workingSet {
			if wp.ID == p.ID {
				continue
			}
			if oce, ok := fs.ccStates[wp.ID]; ok && !oce.Capped && oce.Cwnd >= 16.0 {
				for _, ue := range p.UndirEdges {
					if _, hit := wp.UndirEdgeSet[ue]; hit {
						carefulOK = false
						break
					}
				}
			}
			if !carefulOK {
				break
			}
		}
	}
	if carefulOK && pe != nil && pe.Verified && pe.BWMeasured && pe.QMs < 3.5 && pe.LossEWMA < 0.005 && pe.BWMbps >= 18.0 {
		bdpPkts := (pe.BWMbps * 125.0 * pe.MinRTTMs) / math.Max(pktB, 1.0)
		rwndLim := 64.0
		if rwnd > 0 {
			rwndLim = 0.25 * float64(rwnd)
		}
		initCwnd = math.Max(10.0, math.Min(64.0, math.Min(0.35*bdpPkts, rwndLim)))
		initSS = math.Min(2000.0, math.Max(initCwnd*1.5, 0.95*bdpPkts))
	}
	baseRTT := math.Max(5.0, sf.SRTTMs)
	if baseRTT <= 5.0 {
		baseRTT = c.pathMinRTTLocked(p)
	}
	ce := &CCState{
		Cwnd:          initCwnd,
		SSThresh:      initSS,
		WMax:          initCwnd,
		WMaxSaved:     initCwnd,
		LastLossRedMs: -1e9,
		LastECNRedMs:  -1e9,
		RateBms:       math.Max(30.0, (initCwnd*pktB)/math.Max(baseRTT, 5.0)),
	}
	fs.ccStates[p.ID] = ce
	return ce
}

func (c *Controller) buildSubflowCommandLocked(
	p *graph.PathDescriptor,
	idx int,
	anchor *graph.PathDescriptor,
	admitted []*graph.PathDescriptor,
	fs *flowState,
	fctx FlowContext,
	sf SubflowView,
	weight float64,
	nCands int,
	nowMs float64,
	intent Intent,
) SubflowCommand {
	shouldCap := false
	isLatentDup := false

	// Avoidable SBL suppression
	if p.ID != anchor.ID && c.graph.SBLFractionLocked(p, nowMs) > 0 {
		shouldCap = true
	}
	// Latent shared-bottleneck warm-standby parking
	if p.ID != anchor.ID {
		for j := 0; j < idx; j++ {
			pk := graph.MakePairKey(p.ID, admitted[j].ID)
			if info, ok := c.graph.LatentPairs[pk]; ok && nowMs < info.ExpiryMs {
				isLatentDup = true
				shouldCap = true
				break
			}
		}
	}
	// Non-Bulk low-load backup gating
	if !shouldCap && p.ID != anchor.ID && intent != IntentBulk {
		d0A := priorD0(anchor)
		if peA := c.graph.PathStats[anchor.ID]; peA != nil {
			d0A = peA.D0Ms
		}
		d0P := priorD0(p)
		if peP := c.graph.PathStats[p.ID]; peP != nil {
			d0P = peP.D0Ms
		}
		if d0P > 1.15*d0A+5.0 {
			eA, _, _ := c.pathPotentialMsLocked(anchor, fs.rates[anchor.ID], nowMs, math.Max(d0A, 20.0))
			sfA := fctx.Subflows[anchor.ID]
			if eA < d0P && sfA.TotalLost == 0 && weight < 0.08 {
				shouldCap = true
			}
		}
	}

	ce := c.ensureCCStateLocked(fs, p, sf, fctx.RwndPackets, nCands)
	ce.Capped = shouldCap
	pktB := float64(c.cfg.PacketSizeBytes)
	srtt := math.Max(5.0, sf.SRTTMs)
	if srtt <= 5.0 {
		srtt = c.pathMinRTTLocked(p)
	}
	cmd := SubflowCommand{
		PacingModFactor: c.getPacingModFactorLocked(p.ID, nowMs),
		IsWarmStandby:   shouldCap,
	}
	if shouldCap {
		sfA := fctx.Subflows[anchor.ID]
		standbyCap := 2.0
		if isLatentDup && sfA.Cwnd > 0 && sfA.Cwnd < 35.0 {
			standbyCap = 0.0 // Zero-data warm standby under heavy multi-host contention!
		}
		cmd.HasCwndCap = true
		cmd.CwndCap = standbyCap
		cmd.Cwnd = math.Max(2.0, standbyCap)
		cmd.PacingRateBms = math.Max(8.0, (math.Max(1.0, standbyCap)*pktB)/srtt)
	} else {
		cmd.Cwnd = math.Max(4.0, ce.Cwnd)
		gain := 1.05
		if ce.Cwnd < ce.SSThresh && !ce.InCSS && sf.FwdQueueMs < 2.5 {
			gain = 1.25
		} else if ce.Cwnd < ce.SSThresh && !ce.InCSS && sf.FwdQueueMs < 5.0 {
			gain = 1.15
		} else if sf.FwdQueueMs >= 8.0 {
			gain = 1.00
		}
		ce.RateBms = math.Max(15.0, gain*(ce.Cwnd*pktB)/srtt)
		cmd.PacingRateBms = ce.RateBms
	}
	// Pairwise coupling weight for external adapters
	if isLatentDup {
		cmd.CoupledWeight = 1.0
	}
	return cmd
}

// OnDataAck drives the pluggable CCAdapter on every causal data ACK and returns
// the updated (cwnd, pacingRateBms) so the transport can react within the same RTT!
func (c *Controller) OnDataAck(flowID string, desc *graph.PathDescriptor, sf SubflowView, nowMs float64, ecn bool, rwnd int, peers []SubflowView) (float64, float64) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	fs := c.getFlowStateLocked(flowID)
	ce := c.ensureCCStateLocked(fs, desc, sf, rwnd, fs.nCands)
	if sf.ECNEWMA <= 0 {
		if pe := c.graph.PathStats[desc.ID]; pe != nil {
			sf.ECNEWMA = pe.ECNEWMA
		}
	}
	nCoupled := c.countUncappedCoupledLocked(fs, desc.ID, nowMs)
	c.adapter.OnAck(ce, sf, nowMs, c.cfg.PacketSizeBytes, ecn, nCoupled, rwnd, peers)
	return ce.Cwnd, ce.RateBms
}

// OnDataLoss drives RFC 9002 recovery-guarded multiplicative decrease on the pluggable CCAdapter
// with Delay-Confirmed Loss Disambiguation for non-congestion random/wireless drops,
// returning the updated (cwnd, pacingRateBms).
func (c *Controller) OnDataLoss(flowID string, desc *graph.PathDescriptor, nowMs, txMs float64, hasTx bool, rttMs float64) (float64, float64) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	fs := c.getFlowStateLocked(flowID)
	ce, ok := fs.ccStates[desc.ID]
	if !ok {
		return 0, 0
	}
	nCoupled := c.countUncappedCoupledLocked(fs, desc.ID, nowMs)
	// Shallow-Buffer-Safe Delay-Confirmed Loss Disambiguation (Copa/BBRv3 insight):
	// Classify as non-congestion random/wireless drop ONLY when forward queue is genuinely empty
	// (QMs < 2.2 ms, RecentMaxQMs < 2.8 ms, ECNEWMA < 0.02, Obs >= 12), ACKs are still arriving,
	// and the path is uncoupled (nCoupled == 1). If >=3 drops arrive within the same recovery epoch
	// while QMs >= 1.0 ms (ultra-shallow wired tail-drop burst!), retroactively upgrade 0.94 -> 0.70!
	effRTT := math.Max(5.0, rttMs)
	if c.cfg.CCMode == CCUnified && nCoupled == 1 {
		pe := c.graph.PathStats[desc.ID]
		if ce.RandEpochActive && (nowMs-ce.LastLossRedMs) < effRTT {
			ce.RandEpochDrops++
			qNow := 0.0
			if pe != nil {
				qNow = pe.QMs
			}
			if (ce.RandEpochDrops >= 3 && qNow >= 1.0) || (ce.RandEpochDrops >= 6 && qNow >= 0.5) {
				ce.Cwnd = math.Max(4.0, ce.Cwnd*(0.70/0.98))
				ce.SSThresh = ce.Cwnd
				if ce.Cwnd > ce.WMax {
					ce.WMax = ce.Cwnd
				}
				ce.RandEpochActive = false
				ce.HasCubicEpoch = false
				ce.RateBms = math.Max(15.0, 1.02*(ce.Cwnd*float64(c.cfg.PacketSizeBytes))/effRTT)
			}
			return ce.Cwnd, ce.RateBms
		}
		if pe != nil &&
			pe.Obs >= 12.0 &&
			pe.QMs < 3.8 &&
			pe.ECNEWMA < 0.02 &&
			(nowMs-pe.LastAckMs) < math.Max(150.0, 2.5*effRTT) {
			if (!hasTx || txMs > ce.LastLossRedMs) && (nowMs-ce.LastLossRedMs) >= effRTT {
				beta := 0.98
				if ce.Cwnd > ce.WMax {
					ce.WMax = ce.Cwnd
				}
				if ce.Cwnd >= ce.SSThresh {
					// Already in CA: trim gently without collapsing WMax or resetting CUBIC epoch
					ce.SSThresh = math.Max(4.0, ce.Cwnd*beta)
					ce.Cwnd = ce.SSThresh
				} else {
					// Still in clean-pipe Slow Start: keep SSThresh intact so 1% wireless drops
					// don't trap the subflow out of Slow Start at 7% of BDP!
					ce.Cwnd = math.Max(4.0, ce.Cwnd*beta)
				}
				ce.RandEpochActive = true
				ce.RandEpochDrops = 1
				ce.InCSS = false
				ce.ConsecQAcks = 0
				ce.LastLossRedMs = nowMs
				ce.RateBms = math.Max(15.0, 1.02*(ce.Cwnd*float64(c.cfg.PacketSizeBytes))/effRTT)
			}
			return ce.Cwnd, ce.RateBms
		}
	}
	ce.RandEpochActive = false
	ce.RandEpochDrops = 0
	c.adapter.OnLoss(ce, nowMs, txMs, hasTx, rttMs, c.cfg.PacketSizeBytes, nCoupled)
	return ce.Cwnd, ce.RateBms
}

func (c *Controller) countUncappedCoupledLocked(fs *flowState, pid string, nowMs float64) int {
	n := 1
	for qid := range fs.weights {
		if qid == pid {
			continue
		}
		if ceQ, ok := fs.ccStates[qid]; ok && ceQ.Capped {
			continue
		}
		pk := graph.MakePairKey(pid, qid)
		if info, ok := c.graph.LatentPairs[pk]; ok && nowMs < info.ExpiryMs {
			n++
		}
	}
	return n
}

// ---------------------------------------------------------------------------
// Pillar 4: Host-Coordinated Two-Stage Walsh-Hadamard Lock-In + Identical-FIFO SBD
// ---------------------------------------------------------------------------

func (c *Controller) getPacingModFactorLocked(pid string, nowMs float64) float64 {
	ep := c.graph.ActiveLockIn
	if ep == nil || nowMs < ep.StartMs || nowMs >= ep.EndMs {
		return 1.0
	}
	code, ok := ep.Codes[pid]
	if !ok || len(code) == 0 {
		return 1.0
	}
	idx := int((nowMs - ep.StartMs) / ep.ChipMs)
	if idx < 0 || idx >= len(code) {
		return 1.0
	}
	return 1.0 + ep.Eps*code[idx]
}

func (c *Controller) maybeStepLockInLocked(admitted []*graph.PathDescriptor, nowMs float64) {
	if ep := c.graph.ActiveLockIn; ep != nil {
		if nowMs >= ep.EndMs+math.Max(100.0, 1.5*ep.ChipMs) {
			c.finalizeLockInLocked(ep, nowMs)
			c.graph.ActiveLockIn = nil
		}
		return
	}
	if len(admitted) < 2 || nowMs < c.graph.NextLockInMs {
		return
	}

	// Only probe pairs that are BOTH experiencing real congestion (queue, ECN, or loss) and lack a fresh SBD verdict!
	needStage := 0
	var activeQ []*graph.PathDescriptor
	for _, p := range admitted {
		pe := c.graph.PathStats[p.ID]
		if pe != nil && pe.Verified && (nowMs-pe.LastAckMs) < 1000.0 {
			isCong := pe.QMs >= 2.0 || pe.ECNEWMA >= 0.02 || pe.LossEWMA >= 0.005 || (nowMs-pe.LastLossMs) < 1200.0
			if isCong {
				activeQ = append(activeQ, p)
			}
		}
	}
	if len(activeQ) < 2 {
		return
	}
	for i := 0; i < len(activeQ); i++ {
		for j := i + 1; j < len(activeQ); j++ {
			pk := graph.MakePairKey(activeQ[i].ID, activeQ[j].ID)
			ce := c.graph.SBDCache[pk]
			if ce == nil || nowMs >= ce.ExpiryMs {
				if ce != nil && ce.Status == "ambiguous" {
					needStage = 2
				} else if needStage == 0 {
					needStage = 1
				}
			}
		}
	}
	if needStage == 0 {
		return
	}

	maxD0 := 20.0
	for _, p := range activeQ {
		if pe := c.graph.PathStats[p.ID]; pe != nil && pe.D0Ms > maxD0 {
			maxD0 = pe.D0Ms
		}
	}
	chipMs := math.Max(55.0, math.Min(95.0, 1.8*maxD0))
	H := c.h8
	L := 8
	eps := c.cfg.EpsMod
	if needStage == 2 {
		H = c.h16
		L = 16
		eps = math.Min(0.18, c.cfg.EpsMod*1.35)
	}
	// Shuffle non-DC Walsh rows for multi-host orthogonality
	rows := make([]int, L-1)
	for i := range rows {
		rows[i] = i + 1
	}
	c.graph.RNG.Shuffle(len(rows), func(i, j int) { rows[i], rows[j] = rows[j], rows[i] })

	codes := make(map[string][]float64, len(activeQ))
	descs := make(map[string]*graph.PathDescriptor, len(activeQ))
	pids := make([]string, len(activeQ))
	for i, p := range activeQ {
		pids[i] = p.ID
		descs[p.ID] = p
		codes[p.ID] = H[rows[i%len(rows)]]
	}
	var nulls [][]float64
	for i := len(activeQ); i < len(rows); i++ {
		nulls = append(nulls, H[rows[i]])
	}

	c.graph.LockInRuns++
	c.graph.ActiveLockIn = &graph.LockInEpoch{
		Stage:   needStage,
		L:       L,
		StartMs: nowMs,
		EndMs:   nowMs + float64(L)*chipMs,
		ChipMs:  chipMs,
		Eps:     eps,
		Paths:   pids,
		Descs:   descs,
		Codes:   codes,
		Nulls:   nulls,
	}
}

func (c *Controller) finalizeLockInLocked(ep *graph.LockInEpoch, nowMs float64) {
	L := ep.L
	lags := []float64{0.0, 0.25 * ep.ChipMs, 0.50 * ep.ChipMs, 0.75 * ep.ChipMs}
	detrended := make(map[string]map[float64][]float64, len(ep.Paths))
	sigmaHat := make(map[string]float64, len(ep.Paths))

	for _, pid := range ep.Paths {
		pe := c.graph.PathStats[pid]
		if pe == nil || len(pe.LockInSamples) < L {
			continue
		}
		byLag := make(map[float64][]float64, len(lags))
		valid := true
		for _, lag := range lags {
			sums := make([]float64, L)
			cnts := make([]int, L)
			for _, s := range pe.LockInSamples {
				if s.TxMs < ep.StartMs-lag || s.TxMs >= ep.EndMs-lag {
					continue
				}
				bi := int((s.TxMs - (ep.StartMs - lag)) / ep.ChipMs)
				if bi >= 0 && bi < L {
					sums[bi] += s.QMs
					cnts[bi]++
				}
			}
			filled := 0
			vec := make([]float64, L)
			for b := 0; b < L; b++ {
				if cnts[b] > 0 {
					vec[b] = sums[b] / float64(cnts[b])
					filled++
				}
			}
			if filled < (L*3)/4 {
				valid = false
				break
			}
			byLag[lag] = linearDetrend(vec)
		}
		if !valid {
			continue
		}
		detrended[pid] = byLag

		nullSq := 0.0
		for _, nc := range ep.Nulls {
			bestAbs := 0.0
			for _, lag := range lags {
				y := byLag[lag]
				v := 0.0
				for n := 0; n < L; n++ {
					v += y[n] * nc[n]
				}
				v = math.Abs(v / float64(L))
				if v > bestAbs {
					bestAbs = v
				}
			}
			nullSq += bestAbs * bestAbs
		}
		rms := 0.20
		if len(ep.Nulls) > 0 {
			rms = math.Sqrt(nullSq / float64(len(ep.Nulls)))
		}
		sigmaHat[pid] = math.Max(0.20, rms)
	}

	// Build bridge edges across epoch paths
	epDescs := make([]*graph.PathDescriptor, 0, len(ep.Paths))
	for _, pid := range ep.Paths {
		epDescs = append(epDescs, ep.Descs[pid])
	}
	eBridge := computeBridgeEdges(epDescs)

	anyAmbig := false
	for i := 0; i < len(ep.Paths); i++ {
		for j := i + 1; j < len(ep.Paths); j++ {
			pi, pj := ep.Paths[i], ep.Paths[j]
			di, okI := detrended[pi]
			dj, okJ := detrended[pj]
			if !okI || !okJ {
				continue
			}
			dirZ := func(obs, mod string, yByLag map[float64][]float64) float64 {
				code := ep.Codes[mod]
				best := -1e18
				for _, lag := range lags {
					y := yByLag[lag]
					v := 0.0
					for n := 0; n < L; n++ {
						v += y[n] * code[n]
					}
					v /= float64(L)
					if v > best {
						best = v
					}
				}
				return best / sigmaHat[obs]
			}
			zij := dirZ(pi, pj, di)
			zji := dirZ(pj, pi, dj)

			pushStouffer := func(obs, mod string, z float64) float64 {
				k := graph.DirPairKey{Obs: obs, Mod: mod}
				buf := append(c.graph.StoufferBuf[k], graph.StoufferSample{TsMs: nowMs, Z: z})
				if len(buf) > 4 {
					buf = buf[len(buf)-4:]
				}
				c.graph.StoufferBuf[k] = buf
				sum, cnt := 0.0, 0
				for _, s := range buf {
					if (nowMs - s.TsMs) <= 20000.0 {
						sum += s.Z
						cnt++
					}
				}
				if cnt == 0 {
					return z
				}
				return sum / math.Sqrt(float64(cnt))
			}
			zMetaIJ := pushStouffer(pi, pj, zij)
			zMetaJI := pushStouffer(pj, pi, zji)
			eCnt := minInt(len(c.graph.StoufferBuf[graph.DirPairKey{Obs: pi, Mod: pj}]), len(c.graph.StoufferBuf[graph.DirPairKey{Obs: pj, Mod: pi}]))

			zTh := 2.15
			if ep.Stage == 2 {
				zTh = 1.85
			}
			confirmed := math.Min(zij, zji) >= zTh ||
				math.Min(zMetaIJ, zMetaJI) >= zTh ||
				(eCnt >= 2 && math.Min(zMetaIJ, zMetaJI) >= 0.72*zTh && (zMetaIJ+zMetaJI)/math.Sqrt2 >= 1.55*zTh)

			// Identical-FIFO Waveform Verification for deep multi-host contention (0% FPR on I3a, ~100% recall on I3c)
			sameFIFO := false
			if !confirmed {
				yi := di[0.0]
				yj := dj[0.0]
				ni, nj, dot, diffSq := 0.0, 0.0, 0.0, 0.0
				for n := 0; n < L; n++ {
					ni += yi[n] * yi[n]
					nj += yj[n] * yj[n]
					dot += yi[n] * yj[n]
					d := yi[n] - yj[n]
					diffSq += d * d
				}
				ni = math.Sqrt(ni)
				nj = math.Sqrt(nj)
				if ni > 1.0 && nj > 1.0 {
					rDet := dot / (ni * nj)
					relDiff := math.Sqrt(diffSq) / math.Max(ni, nj)
					if shareTransitAS(ep.Descs[pi], ep.Descs[pj]) && rDet >= 0.88 && relDiff <= 0.42 {
						sameFIFO = true
					}
				}
			}

			pk := graph.MakePairKey(pi, pj)
			if confirmed || sameFIFO {
				c.graph.LockInConfirm++
				c.graph.SBDCache[pk] = &graph.SBDEntry{
					Status:   "shared",
					ExpiryMs: nowMs + 22000.0,
					ZScore:   math.Min(zMetaIJ, zMetaJI),
				}
				// Visibility-boundary branching: avoidable inter-AS edge vs opaque/bridge bottleneck!
				var avoidable []graph.UndirEdge
				for _, ue := range ep.Descs[pi].UndirEdges {
					if _, isB := eBridge[ue]; isB {
						continue
					}
					if _, ok := ep.Descs[pj].UndirEdgeSet[ue]; ok {
						avoidable = append(avoidable, ue)
					}
				}
				if len(avoidable) > 0 {
					for _, ue := range avoidable {
						if nowMs+18000.0 > c.graph.SBLEdges[ue] {
							c.graph.SBLEdges[ue] = nowMs + 18000.0
						}
					}
				} else {
					c.graph.LatentPairs[pk] = &graph.LatentEntry{ExpiryMs: nowMs + 22000.0, Weight: 1.0}
				}
			} else if math.Max(zMetaIJ, zMetaJI) <= 0.65 && eCnt >= 2 {
				c.graph.SBDCache[pk] = &graph.SBDEntry{
					Status:   "disjoint",
					ExpiryMs: nowMs + 20000.0,
					ZScore:   math.Min(zMetaIJ, zMetaJI),
				}
			} else {
				c.graph.SBDCache[pk] = &graph.SBDEntry{
					Status:   "ambiguous",
					ExpiryMs: nowMs,
					ZScore:   math.Min(zMetaIJ, zMetaJI),
				}
				anyAmbig = true
			}
		}
	}

	epDur := ep.EndMs - ep.StartMs
	var backoff float64
	if ep.Stage == 1 && anyAmbig {
		backoff = 120.0 + c.graph.RNG.Float64()*300.0
	} else {
		backoff = c.graph.RNG.ExpFloat64() * math.Max(500.0, 1.4*epDur)
		backoff = math.Max(200.0, math.Min(4000.0, backoff))
	}
	c.graph.NextLockInMs = nowMs + backoff
}

// ---------------------------------------------------------------------------
// Pillar 5: Disjoint-Corridor Shadow Probing & 0%-SCMP Graph-Bisection Failover
// ---------------------------------------------------------------------------

func (c *Controller) planShadowProbesLocked(
	healthy []*graph.PathDescriptor,
	draining map[string]bool,
	activeSet []*graph.PathDescriptor,
	scoredList []scoredEntry,
	nowMs float64,
	intent Intent,
	fctx FlowContext,
) []ProbeRequest {
	activeLookup := make(map[string]bool, len(activeSet))
	nEdgeIDs := len(c.graph.EdgeArr)
	activeEdgeBit := make([]bool, nEdgeIDs)
	hiActiveEdgeBit := make([]bool, nEdgeIDs)
	activeFirstIDs := make([]bool, nEdgeIDs)
	hiThresh := math.Max(24.0, math.Min(35.0, 0.50*c.graph.HostBestBWMbps))
	hiActive := 0
	hiActiveUndir := make(map[graph.UndirEdge]struct{}, len(activeSet)*6)
	for _, ap := range activeSet {
		activeLookup[ap.ID] = true
		ipA := c.graph.InternPathLocked(ap)
		isHi := ipA.PE != nil && ipA.PE.BWMeasured && ipA.PE.BWMbps >= hiThresh
		if isHi {
			overlap := false
			for _, ue := range ap.UndirEdges {
				if _, hit := hiActiveUndir[ue]; hit {
					overlap = true
					break
				}
			}
			if !overlap {
				hiActive++
			}
			for _, ue := range ap.UndirEdges {
				hiActiveUndir[ue] = struct{}{}
			}
		}
		for i, eid := range ipA.DirEdgeIDs {
			if eid >= 0 && eid < nEdgeIDs {
				activeEdgeBit[eid] = true
				if i == 0 {
					activeFirstIDs[eid] = true
				}
				if isHi {
					hiActiveEdgeBit[eid] = true
				}
			}
		}
	}
	// Mark undirected-equivalent edge IDs ONCE in O(|E|) so 500-path loop does zero map lookups!
	if len(hiActiveUndir) > 0 {
		for eid, de := range c.graph.EdgeDirArr {
			if _, hit := hiActiveUndir[graph.MakeUndirEdge(de)]; hit {
				hiActiveEdgeBit[eid] = true
			}
		}
	}

	usePair := intent == IntentBulk && len(healthy) > 8
	pairSz := 1024
	if c.cfg.PacketSizeBytes > 0 && c.cfg.PacketSizeBytes < pairSz {
		pairSz = c.cfg.PacketSizeBytes
	}
	probeBytesEach := int64(64)
	if usePair {
		probeBytesEach = int64(3 * pairSz)
	}
	inRegimeShift := nowMs < c.graph.RegimeShiftUntilMs
	budgetFrac := c.cfg.ShadowProbeBudgetFrac
	coldAllowance := 18
	if intent == IntentBulk && len(healthy) > 20 {
		budgetFrac = 0.015
		if inRegimeShift {
			budgetFrac = 0.018
		}
		coldAllowance = 56
	}
	if c.graph.ShadowProbesSent >= coldAllowance && !inRegimeShift {
		totData := fctx.TotalDataBytesSent
		if totData < 1 {
			totData = 1
		}
		if float64(fctx.ShadowProbeBytesSent+probeBytesEach) > budgetFrac*float64(totData) {
			if usePair {
				usePair = false
				probeBytesEach = 64
			}
			if float64(fctx.ShadowProbeBytesSent+probeBytesEach) > budgetFrac*float64(totData) {
				return nil
			}
		}
	}

	minHops := 1 << 30
	for _, se := range scoredList {
		if n := len(se.ip.DirEdgeIDs); n > 0 && n < minHops {
			minHops = n
		}
	}
	if minHops == 1<<30 {
		minHops = 1
	}

	// Phase 2: Backbone-Anchored Differential Splice Probing (CPE-B + Unit-Propagation)
	// Bypass Phase 2 during an active mid-flow regime shift so Phase 1's reset stratified
	// (ingress, egress) sweep immediately discovers newly uncorked disjoint corridors!
	if intent == IntentBulk && len(healthy) > 20 && c.graph.HasProvenHiEdge && !inRegimeShift {
		needMore := hiActive < minInt(c.cfg.KMax, 2)
		if !needMore {
			return nil
		}
		hiUndirList := make([]graph.UndirEdge, 0, len(hiActiveUndir))
		for ue := range hiActiveUndir {
			hiUndirList = append(hiUndirList, ue)
		}
		isHiUndir := func(de graph.DirEdge) bool {
			if len(hiUndirList) == 0 {
				return false
			}
			ue := graph.MakeUndirEdge(de)
			for _, h := range hiUndirList {
				if h == ue {
					return true
				}
			}
			return false
		}

		type spliceCand struct {
			se         scoredEntry
			baseSc     float64
			nUnk       int
			isDisj     bool
			excessHops float64
		}
		topCands := make([]spliceCand, 0, 64)
		minTopIdx := -1
		minTopSc := math.Inf(1)

		for _, se := range scoredList {
			p := se.desc
			if (draining != nil && draining[p.ID]) || activeLookup[p.ID] {
				continue
			}
			pe := se.ip.PE
			probeCooldown := 2500.0
			if inRegimeShift {
				probeCooldown = 1200.0
			}
			if pe != nil && (nowMs-pe.LastProbeMs) < probeCooldown {
				continue
			}
			nHops := len(se.ip.DirEdgeIDs)
			if nHops == 0 {
				continue
			}
			hasNarrow := false
			isDisj := true
			nUnk := 0
			nFreshUnk := 0
			disjUnk := 0
			disjUnkEnds := 0
			narRisk := 0.0
			sumPcnt := 0.0
			for idxE, eid := range se.ip.DirEdgeIDs {
				isEnd := idxE == 0 || idxE == nHops-1
				if eid >= 0 && eid < nEdgeIDs {
					tc := &c.graph.EdgeTick[eid]
					if tc.IsProvenNarrow {
						hasNarrow = true
						break
					}
					if hiActiveEdgeBit[eid] {
						isDisj = false
					}
					if !tc.IsProvenHi {
						nUnk++
						narRisk += tc.NarrowProb
						if !tc.RecentlyProbed {
							nFreshUnk++
							sumPcnt += float64(tc.ProbeCnt)
							if !hiActiveEdgeBit[eid] {
								disjUnk++
								if isEnd && tc.ProbeCnt == 0 {
									disjUnkEnds++
								}
							}
						}
					}
				} else {
					nUnk++
					nFreshUnk++
					if isHiUndir(p.DirEdges[idxE]) {
						isDisj = false
					} else {
						disjUnk++
						if isEnd {
							disjUnkEnds++
						}
					}
				}
			}
			if hasNarrow {
				continue
			}
			excessHops := float64(maxInt(0, nHops-minHops))
			sc := -500.0
			if nUnk == 0 && isDisj {
				unverB := 100.0
				if pe == nil || !pe.BWMeasured {
					unverB = 800.0
				}
				sc = 20000.0 + unverB - 0.2*se.pot - 15.0*excessHops
			} else if nUnk > 0 && nFreshUnk > 0 && disjUnk > 0 {
				avgPcnt := sumPcnt / float64(nFreshUnk)
				disjB := 0.0
				disjEndW := 60.0
				if inRegimeShift {
					disjEndW = 750.0
				}
				if isDisj {
					if inRegimeShift {
						disjB = 300.0
					} else {
						disjB = 120.0
					}
				}
				sc = 3000.0/(float64(nUnk)+0.35) +
					350.0*float64(disjUnk) +
					disjEndW*float64(disjUnkEnds) -
					650.0*narRisk -
					220.0*avgPcnt +
					disjB -
					45.0*excessHops
			}
			if sc < 0.0 {
				continue
			}
			cand := spliceCand{se: se, baseSc: sc, nUnk: nUnk, isDisj: isDisj, excessHops: excessHops}
			if len(topCands) < 64 {
				topCands = append(topCands, cand)
				if sc < minTopSc {
					minTopSc = sc
					minTopIdx = len(topCands) - 1
				}
			} else if sc > minTopSc {
				topCands[minTopIdx] = cand
				minTopSc = topCands[0].baseSc
				minTopIdx = 0
				for k := 1; k < len(topCands); k++ {
					if topCands[k].baseSc < minTopSc {
						minTopSc = topCands[k].baseSc
						minTopIdx = k
					}
				}
			}
		}
		if len(topCands) == 0 {
			return nil
		}

		burst := 1
		if c.graph.ShadowProbesSent < 64 || inRegimeShift {
			burst = 4
		}
		if burst > len(topCands) {
			burst = len(topCands)
		}
		testedUnkBit := make([]bool, nEdgeIDs)
		var testedUnkNeg map[graph.DirEdge]bool
		usedCand := make([]bool, len(topCands))
		reqs := make([]ProbeRequest, 0, burst)

		for b := 0; b < burst; b++ {
			bestIdx := -1
			bestSc := -1e18
			for i, tcnd := range topCands {
				if usedCand[i] {
					continue
				}
				sc := tcnd.baseSc
				if b > 0 && tcnd.nUnk > 0 {
					// Re-evaluate fresh untested unknown edges ONLY over the <=64 finalists!
					nFresh := 0
					disjUnk := 0
					disjUnkEnds := 0
					narRisk := 0.0
					sumPcnt := 0.0
					nH := len(tcnd.se.ip.DirEdgeIDs)
					for idxE, eid := range tcnd.se.ip.DirEdgeIDs {
						isEnd := idxE == 0 || idxE == nH-1
						if eid >= 0 && eid < nEdgeIDs {
							tc := &c.graph.EdgeTick[eid]
							if !tc.IsProvenHi {
								narRisk += tc.NarrowProb
								if !tc.RecentlyProbed && !testedUnkBit[eid] {
									nFresh++
									sumPcnt += float64(tc.ProbeCnt)
									if !hiActiveEdgeBit[eid] {
										disjUnk++
										if isEnd && tc.ProbeCnt == 0 {
											disjUnkEnds++
										}
									}
								}
							}
						} else {
							de := tcnd.se.desc.DirEdges[idxE]
							if testedUnkNeg == nil || !testedUnkNeg[de] {
								nFresh++
								if !isHiUndir(de) {
									disjUnk++
									if isEnd {
										disjUnkEnds++
									}
								}
							}
						}
					}
					if nFresh == 0 || disjUnk == 0 {
						continue
					}
					avgPcnt := sumPcnt / float64(nFresh)
					disjB := 0.0
					disjEndW := 60.0
					if inRegimeShift {
						disjEndW = 750.0
					}
					if tcnd.isDisj {
						if inRegimeShift {
							disjB = 300.0
						} else {
							disjB = 120.0
						}
					}
					sc = 3000.0/(float64(tcnd.nUnk)+0.35) +
						350.0*float64(disjUnk) +
						disjEndW*float64(disjUnkEnds) -
						650.0*narRisk -
						220.0*avgPcnt +
						disjB -
						45.0*tcnd.excessHops
				}
				if sc > bestSc {
					bestSc = sc
					bestIdx = i
				}
			}
			if bestIdx < 0 || bestSc < 0.0 {
				break
			}
			usedCand[bestIdx] = true
			se := topCands[bestIdx].se
			pe := c.graph.EnsurePathLocked(se.desc.ID, priorD0(se.desc))
			se.ip.PE = pe
			pe.LastProbeMs = nowMs
			c.graph.ShadowProbesSent++
			nfP := math.Max(1.0, float64(len(se.desc.DirEdges)))
			prHop := priorD0(se.desc) / nfP
			for idxE, de := range se.desc.DirEdges {
				eid := se.ip.DirEdgeIDs[idxE]
				if eid >= 0 && eid < nEdgeIDs {
					if !c.graph.EdgeTick[eid].IsProvenHi {
						testedUnkBit[eid] = true
					}
				} else {
					if testedUnkNeg == nil {
						testedUnkNeg = make(map[graph.DirEdge]bool, 8)
					}
					testedUnkNeg[de] = true
				}
				ee := c.graph.EnsureEdgeLocked(de, prHop)
				ee.LastProbeMs = nowMs
				ee.ProbeCnt++
				if id, ok := c.graph.EdgeToID[de]; ok {
					se.ip.DirEdgeIDs[idxE] = id
				}
			}
			reqs = append(reqs, ProbeRequest{
				Desc:       se.desc,
				PacketPair: usePair,
				PairSize:   pairSz,
				Kind:       "explore",
			})
		}
		if len(reqs) > 0 {
			c.graph.LastShadowProbeMs = nowMs
		}
		return reqs
	}

	// Phase 1 (before any proven E_hi edge exists, or smaller pools / non-Bulk):
	// Single zero-map-lookup pass over scoredList using dense EdgeID bitsets & EdgeTick!
	filterDisj := intent == IntentBulk && len(healthy) > 20 && hiActive >= 1
	hasUnseen := false
	type candScore struct {
		se    scoredEntry
		score float64
	}
	cands := make([]candScore, 0, len(scoredList))
	candsFallback := make([]candScore, 0, 16)
	lcbScale := 1.0
	if intent == IntentBulk && len(healthy) > 20 {
		lcbScale = 0.15
	}

	for _, se := range scoredList {
		p := se.desc
		if (draining != nil && draining[p.ID]) || activeLookup[p.ID] {
			continue
		}
		pe := se.ip.PE
		p1Cool := 2500.0
		if inRegimeShift {
			p1Cool = 1000.0
		}
		if pe != nil && (nowMs-pe.LastProbeMs) < p1Cool {
			continue
		}
		unseen := 0
		edgeNov, hiBWBonus, congPen := 0.0, 0.0, 0.0
		disjActive := true
		disjHi := true
		firstHopDisj := true
		for idxE, eid := range se.ip.DirEdgeIDs {
			if eid < 0 {
				unseen++
				hasUnseen = true
				edgeNov += 30.0
			} else {
				tc := &c.graph.EdgeTick[eid]
				edgeNov += tc.EdgeNov
				hiBWBonus += tc.HiBWBonus
				congPen += tc.CongPen
				if tc.RecentlyProbed {
					congPen += 90.0 // Do not re-probe edges already in-flight!
				}
				if eid < nEdgeIDs {
					if activeEdgeBit[eid] {
						disjActive = false
					}
					if filterDisj && hiActiveEdgeBit[eid] {
						disjHi = false
					}
					if idxE == 0 && activeFirstIDs[eid] {
						firstHopDisj = false
					}
				}
			}
		}
		disjBonus := 0.0
		if disjActive {
			disjBonus = 45.0
		}
		if firstHopDisj && len(se.ip.DirEdgeIDs) > 0 {
			disjBonus += 30.0
		}
		unprobedBonus := 0.0
		if pe == nil || !pe.Verified {
			unprobedBonus = 60.0
		}
		ioPen := 0.0
		if se.ip.IOID >= 0 {
			ioPen = 85.0 * float64(c.graph.IOArr[se.ip.IOID])
		}
		// Normalize unseen-edge exploration by path length and penalize excess core zig-zag hops
		// so clean shortest-hop corridors are ALWAYS explored before loopy 7/9-hop detours!
		nHops := maxInt(1, len(se.ip.DirEdgeIDs))
		unseenFrac := float64(unseen) / float64(nHops)
		excessHops := float64(maxInt(0, nHops-minHops))
		sc := lcbScale*se.lcb - 240.0*unseenFrac - 15.0*float64(unseen) + 45.0*excessHops - disjBonus - unprobedBonus + ioPen - (edgeNov/float64(nHops))*4.0 - (hiBWBonus/float64(nHops))*4.0 + congPen
		if filterDisj && !disjHi {
			if len(candsFallback) < 16 {
				candsFallback = append(candsFallback, candScore{se: se, score: sc})
			}
			continue
		}
		cands = append(cands, candScore{se: se, score: sc})
	}
	if len(cands) == 0 {
		cands = candsFallback
	}
	if len(cands) == 0 {
		return nil
	}

	// Pre-filter duplicate/redundant paths when burst > 0:
	// Once >=1 high-BW trunk exists, focus shadow probes on corridors disjoint from active hi-BW edges
	// AND deprioritize paths traversing proven-narrow edges (tc.CongPen includes NarrowHits)!
	burst := 1
	if hasUnseen || inRegimeShift {
		burst = 6
	} else if len(healthy) > 20 && hiActive < 2 && c.graph.ShadowProbesSent < 40 {
		burst = 4
	}
	if burst > len(cands) {
		burst = len(cands)
	}

	// Pick top-burst diverse candidates in O(burst * |cands|) with BOTH IO water-level
	// diversity AND intra-burst edge-coverage tracking (so a single burst of 6 probes covers
	// up to 30 completely distinct directed edges instead of repeating alphabetical prefixes!).
	reqs := make([]ProbeRequest, 0, burst)
	usedIdx := make([]bool, len(cands))
	var burstEdgeHit map[graph.DirEdge]int
	if burst > 1 {
		burstEdgeHit = make(map[graph.DirEdge]int, burst*6)
	}
	for b := 0; b < burst; b++ {
		bestI := -1
		bestSc := math.Inf(1)
		for i, cs := range cands {
			if usedIdx[i] {
				continue
			}
			adjSc := cs.score + c.graph.RNG.Float64()*14.0
			if cs.se.ip.IOID >= 0 && b > 0 {
				adjSc += 85.0 * float64(c.graph.IOArr[cs.se.ip.IOID])
			}
			if b > 0 && len(burstEdgeHit) > 0 {
				dup := 0
				for _, de := range cs.se.desc.DirEdges {
					if burstEdgeHit[de] > 0 {
						dup++
					}
				}
				adjSc += 65.0 * float64(dup)
			}
			if adjSc < bestSc {
				bestSc = adjSc
				bestI = i
			}
		}
		if bestI < 0 {
			break
		}
		usedIdx[bestI] = true
		se := cands[bestI].se
		if burstEdgeHit != nil {
			for _, de := range se.desc.DirEdges {
				burstEdgeHit[de]++
			}
		}
		pe := c.graph.EnsurePathLocked(se.desc.ID, priorD0(se.desc))
		se.ip.PE = pe
		pe.LastProbeMs = nowMs
		c.graph.ShadowProbesSent++
		nfP := math.Max(1.0, float64(len(se.desc.DirEdges)))
		prHop := priorD0(se.desc) / nfP
		for idxE, de := range se.desc.DirEdges {
			ee := c.graph.EnsureEdgeLocked(de, prHop)
			ee.LastProbeMs = nowMs
			ee.ProbeCnt++
			if id, ok := c.graph.EdgeToID[de]; ok {
				se.ip.DirEdgeIDs[idxE] = id
			}
		}
		if se.ip.IOID >= 0 {
			c.graph.IOArr[se.ip.IOID]++
		}
		if len(se.desc.DirEdges) > 0 {
			ik := graph.IOKey{In: se.desc.DirEdges[0], Out: se.desc.DirEdges[len(se.desc.DirEdges)-1]}
			c.graph.IOProbeCnt[ik]++
		}
		reqs = append(reqs, ProbeRequest{
			Desc:       se.desc,
			PacketPair: usePair,
			PairSize:   pairSz,
			Kind:       "explore",
		})
	}
	if len(reqs) > 0 {
		c.graph.LastShadowProbeMs = nowMs
	}
	return reqs
}

// OnPathSilence handles primary 0%-SCMP causal failover (RFC 9002 PTO silence)
// and emits 1-RTT graph-bisection probes to localize the exact dead border edge.
func (c *Controller) OnPathSilence(
	deadDesc *graph.PathDescriptor,
	candidates []*graph.PathDescriptor,
	nowMs float64,
) []ProbeRequest {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	if deadDesc == nil {
		return nil
	}
	unverSet := make(map[graph.UndirEdge]struct{})
	for _, de := range deadDesc.DirEdges {
		ee := c.graph.EdgeBeliefs[de]
		if ee == nil || (nowMs-ee.LastAckedMs) > 1500.0 {
			unverSet[graph.MakeUndirEdge(de)] = struct{}{}
		}
	}
	if len(unverSet) == 1 {
		for ue := range unverSet {
			c.graph.QuarantineEdgeLocked(ue, nowMs)
		}
		return nil
	}

	// Quarantine ONLY the silent path immediately (zero collateral backup pause!)
	c.graph.QuarantinePathLocked(deadDesc.ID, nowMs)
	if !c.cfg.EnableGraphBisect || len(unverSet) == 0 {
		return nil
	}

	var probes []ProbeRequest
	covered := make(map[graph.UndirEdge]struct{})
	for _, cand := range candidates {
		if cand == nil || cand.ID == deadDesc.ID || c.graph.IsPathQuarantinedLocked(cand, nowMs) {
			continue
		}
		var shared []graph.UndirEdge
		allCovered := true
		for _, ue := range cand.UndirEdges {
			if _, inU := unverSet[ue]; inU {
				shared = append(shared, ue)
				if _, cov := covered[ue]; !cov {
					allCovered = false
				}
			}
		}
		if len(shared) > 0 && len(shared) < len(unverSet) && !allCovered {
			probes = append(probes, ProbeRequest{
				Desc:       cand,
				Kind:       "bisect",
				DeadPathID: deadDesc.ID,
			})
			for _, ue := range shared {
				covered[ue] = struct{}{}
			}
			if len(probes) >= 3 {
				break
			}
		}
	}
	if len(probes) > 0 {
		c.graph.PendingBisections[deadDesc.ID] = &graph.BisectionState{
			TsMs:     nowMs,
			DeadDesc: deadDesc,
			Probes:   make(map[uint32]*graph.PathDescriptor, len(probes)),
			Acked:    make(map[string]*graph.PathDescriptor),
			TimedOut: make(map[string]*graph.PathDescriptor),
		}
	}
	return probes
}

// RegisterBisectNonce records the wire nonce of an emitted bisection probe.
func (c *Controller) RegisterBisectNonce(deadPathID string, nonce uint32, cand *graph.PathDescriptor) {
	c.graph.Lock()
	defer c.graph.Unlock()
	if bs, ok := c.graph.PendingBisections[deadPathID]; ok {
		bs.Probes[nonce] = cand
	}
	c.graph.ActiveNonces[nonce] = graph.ShadowNonceMeta{
		PathID:   cand.ID,
		Kind:     "bisect",
		DeadPath: deadPathID,
	}
}

// OnShadowProbeAck processes a shadow or bisection probe reply and returns true if
// immediate working-set promotion is warranted.
func (c *Controller) OnShadowProbeAck(
	desc *graph.PathDescriptor,
	nonce uint32,
	nowMs float64,
	rttMs float64,
	hasRelOWD bool,
	relOWDMs float64,
	ecn bool,
	pairBWMbps float64,
) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	c.graph.ShadowProbesAcked++
	info, hadNonce := c.graph.ActiveNonces[nonce]
	delete(c.graph.ActiveNonces, nonce)
	prevPE := c.graph.PathStats[desc.ID]
	wasVerified := prevPE != nil && prevPE.Verified

	c.graph.ObservePathFeedbackLocked(graph.Feedback{
		Desc:       desc,
		NowMs:      nowMs,
		IsLoss:     false,
		HasRTT:     rttMs > 0,
		RTTMs:      rttMs,
		HasRelOWD:  hasRelOWD,
		RelOWDMs:   relOWDMs,
		ECNMarked:  ecn,
		PacketSize: 64,
		IsShadow:   true,
		PairBWMbps: pairBWMbps,
		WQ:         c.cfg.WQ,
	})
	if hadNonce && info.Kind == "bisect" {
		if bs, ok := c.graph.PendingBisections[info.DeadPath]; ok {
			bs.Acked[desc.ID] = desc
			c.graph.ResolveBisectionLocked(info.DeadPath, nowMs)
		}
		return true
	}

	promote := false
	for _, fs := range c.flows {
		inWS := false
		for _, p := range fs.workingSet {
			if p.ID == desc.ID {
				inWS = true
				break
			}
		}
		hiDisj := c.countDisjointHiBWLocked(fs.workingSet, 25.0)
		// Check whether desc is edge-disjoint from existing high-BW working-set paths
		disjFromHiWS := true
		for _, p := range fs.workingSet {
			if pe := c.graph.PathStats[p.ID]; pe != nil && pe.BWMeasured && pe.BWMbps >= 25.0 {
				for _, ue := range desc.UndirEdges {
					if _, hit := p.UndirEdgeSet[ue]; hit {
						disjFromHiWS = false
						break
					}
				}
			}
			if !disjFromHiWS {
				break
			}
		}
		if !wasVerified && inWS {
			fs.lastCurateMs = -1e9
			promote = true
		} else if pairBWMbps >= 25.0 && hiDisj < 2 && disjFromHiWS {
			// Immediately promote a newly discovered DISJOINT high-BW corridor;
			// skip redundant re-curations for overlapping high-BW clones!
			fs.lastCurateMs = -1e9
			promote = true
		}
	}
	return promote
}

// OnShadowProbeTimeout handles a timed-out shadow or bisection probe.
func (c *Controller) OnShadowProbeTimeout(desc *graph.PathDescriptor, nonce uint32, nowMs float64) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	c.graph.ShadowProbesTO++
	info, hadNonce := c.graph.ActiveNonces[nonce]
	delete(c.graph.ActiveNonces, nonce)
	pe := c.graph.EnsurePathLocked(desc.ID, priorD0(desc))
	pe.FailedProbes++
	c.graph.ObservePathFeedbackLocked(graph.Feedback{
		Desc:       desc,
		NowMs:      nowMs,
		IsLoss:     true,
		PacketSize: 64,
		IsShadow:   true,
		WQ:         c.cfg.WQ,
	})
	if hadNonce && info.Kind == "bisect" {
		if bs, ok := c.graph.PendingBisections[info.DeadPath]; ok {
			bs.TimedOut[desc.ID] = desc
			c.graph.ResolveBisectionLocked(info.DeadPath, nowMs)
		}
	}
}

// ---------------------------------------------------------------------------
// Fault-Isolated Multipath Clean-Path ACK Offload (Invariant I5a)
// ---------------------------------------------------------------------------

// ChooseReturnPath returns the path ID on which ACKs for forwardPath should return.
// Symmetric by default (100% fault-isolated on silent link cuts), offloading immediately
// upon clock-skew-free reverse-path congestion or reverse ACK drops on a clean forward path!
func (c *Controller) ChooseReturnPath(
	forwardPath *graph.PathDescriptor,
	activePaths []*graph.PathDescriptor,
	nowMs float64,
) *graph.PathDescriptor {
	if !c.cfg.EnableMultipathAck || len(activePaths) <= 1 || forwardPath == nil {
		return forwardPath
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.graph.Lock()
	defer c.graph.Unlock()

	fpID := forwardPath.ID
	newlyBad := false
	isBad := nowMs < c.graph.RevBadUntil[fpID] || c.graph.IsPathQuarantinedLocked(forwardPath, nowMs)
	if !isBad {
		if pe := c.graph.PathStats[fpID]; pe != nil && pe.Verified && pe.Obs >= 15.0 {
			dt := math.Max(0.0, nowMs-pe.LastTsMs)
			dec := math.Exp(-dt / 6000.0)
			fwdQ := pe.QMs * dec
			revQ := pe.RevQMs * dec
			revThresh := math.Max(10.0, 0.28*pe.MinRTTMs)
			revQSpike := revQ >= revThresh && fwdQ < 8.0
			revLossSig := (pe.LossEWMA*dec) > 0.012 && fwdQ < 8.0 && (nowMs-pe.LastLossMs) < 400.0
			if revQSpike || revLossSig {
				c.graph.RevBadUntil[fpID] = nowMs + 15000.0
				isBad = true
				newlyBad = true
			}
		}
	}
	if !isBad {
		return forwardPath
	}

	var bestAlt *graph.PathDescriptor
	bestScore := math.Inf(1)
	for _, p := range activePaths {
		if p.ID == fpID || c.graph.IsPathQuarantinedLocked(p, nowMs) || nowMs < c.graph.RevBadUntil[p.ID] {
			continue
		}
		srtt := 2.0 * priorD0(p)
		rq := 0.0
		if pe := c.graph.PathStats[p.ID]; pe != nil && pe.Verified {
			srtt = pe.SRTTMs
			rq = pe.RevQMs
		}
		sc := srtt + 3.0*rq
		if sc < bestScore {
			bestScore = sc
			bestAlt = p
		}
	}
	if bestAlt == nil {
		return forwardPath
	}
	if newlyBad || c.graph.RevOffloadTo[fpID] != bestAlt.ID {
		c.graph.RevOffloadTo[fpID] = bestAlt.ID
		if newlyBad {
			if peF := c.graph.PathStats[fpID]; peF != nil && peF.QMs < 8.0 {
				for _, fs := range c.flows {
					if ceF, ok := fs.ccStates[fpID]; ok {
						if ceF.WMaxSaved > ceF.Cwnd {
							ceF.Cwnd = ceF.WMaxSaved
						}
						if ceF.Cwnd > ceF.SSThresh {
							ceF.SSThresh = ceF.Cwnd
						}
						ceF.HasCubicEpoch = false
					}
				}
			}
		}
	}
	return bestAlt
}

// ---------------------------------------------------------------------------
// Arrival-Horizon TX-Deskew Scheduler
// ---------------------------------------------------------------------------

// ChooseSubflowAndOffset selects the best ready subflow and lookahead sequence offset
// to minimize receiver-side HoL blocking across heterogeneous-RTT SCION paths.
// Returns (chosenPathID, lookaheadOffset, shouldWait).
func ChooseSubflowAndOffset(
	nowMs float64,
	active []SubflowView,
	readyIDs []string,
	remainingUnsent int,
	rwndAvail int,
	pktBytes int,
) (string, int, bool) {
	if len(readyIDs) == 0 {
		return "", 0, true
	}
	if len(active) <= 1 || len(readyIDs) == 1 && len(active) == 1 {
		return readyIDs[0], 0, false
	}

	viewMap := make(map[string]SubflowView, len(active))
	horizons := make(map[string]float64, len(active))
	minH := math.Inf(1)
	fastestID := active[0].PathID
	for _, sf := range active {
		viewMap[sf.PathID] = sf
		ratePms := math.Max(0.1, math.Max(sf.DeliveryRateBms/float64(maxInt(pktBytes, 1)), sf.Cwnd/math.Max(sf.SRTTMs, 1.0)))
		bdp := ratePms * math.Max(sf.MinRTTMs, 2.0)
		bl := math.Max(0.0, float64(sf.Inflight)-bdp)
		h := nowMs + bl/ratePms + 0.5*math.Max(sf.MinRTTMs, 2.0) + sf.FwdQueueMs
		horizons[sf.PathID] = h
		if h < minH {
			minH = h
			fastestID = sf.PathID
		}
	}

	chosen := readyIDs[0]
	for _, id := range readyIDs[1:] {
		if horizons[id] < horizons[chosen] {
			chosen = id
		}
	}
	if horizons[chosen] <= minH+1.0 {
		return chosen, 0, false
	}

	la := 0.0
	for _, q := range active {
		if q.PathID != chosen && horizons[q.PathID] < horizons[chosen] {
			rq := math.Max(q.DeliveryRateBms/float64(maxInt(pktBytes, 1)), q.Cwnd/math.Max(q.SRTTMs, 1.0))
			la += rq * (horizons[chosen] - horizons[q.PathID])
		}
	}
	offset := int(math.Round(la))
	if remainingUnsent > 0 && offset >= remainingUnsent {
		fsf := viewMap[fastestID]
		fastFinish := (float64(remainingUnsent)/math.Max(fsf.Cwnd, 1.0))*math.Max(fsf.SRTTMs, 5.0) + 0.5*math.Max(fsf.SRTTMs, 5.0)
		if fastFinish < (horizons[chosen] - nowMs) {
			return "", 0, true
		}
		offset = maxInt(0, remainingUnsent-1)
	}
	if rwndAvail > 0 {
		maxOff := int(0.65 * float64(rwndAvail-1))
		if maxOff <= 0 {
			return "", 0, true
		}
		if offset > maxOff {
			offset = maxOff
		}
	}
	return chosen, offset, false
}

// ---------------------------------------------------------------------------
// Math & Topology Helpers
// ---------------------------------------------------------------------------

func sylvesterHadamard(n int) [][]float64 {
	H := [][]float64{{1}}
	for len(H) < n {
		m := len(H)
		next := make([][]float64, 2*m)
		for i := 0; i < m; i++ {
			top := make([]float64, 2*m)
			bot := make([]float64, 2*m)
			for j := 0; j < m; j++ {
				top[j] = H[i][j]
				top[j+m] = H[i][j]
				bot[j] = H[i][j]
				bot[j+m] = -H[i][j]
			}
			next[i] = top
			next[i+m] = bot
		}
		H = next
	}
	return H
}

func linearDetrend(vec []float64) []float64 {
	n := len(vec)
	out := make([]float64, n)
	if n <= 2 {
		copy(out, vec)
		return out
	}
	meanX := 0.5 * float64(n-1)
	meanY := 0.0
	for _, v := range vec {
		meanY += v
	}
	meanY /= float64(n)
	num, den := 0.0, 0.0
	for i, v := range vec {
		dx := float64(i) - meanX
		num += dx * (v - meanY)
		den += dx * dx
	}
	slope := 0.0
	if den > 1e-12 {
		slope = num / den
	}
	for i, v := range vec {
		out[i] = (v - meanY) - slope*(float64(i)-meanX)
	}
	return out
}

func shareTransitAS(a, b *graph.PathDescriptor) bool {
	if a == nil || b == nil {
		return false
	}
	for _, x := range a.TransitASes {
		for _, y := range b.TransitASes {
			if x == y {
				return true
			}
		}
	}
	return false
}

func priorD0(p *graph.PathDescriptor) float64 {
	if p == nil {
		return 20.0
	}
	if p.StaticLatencyMs > 0 {
		return math.Max(1.0, p.StaticLatencyMs)
	}
	return math.Max(5.0, 10.0*float64(maxInt(1, len(p.DirEdges))))
}

func minInt(a, b int) int {
	if a < b {
		return a
	}
	return b
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}
