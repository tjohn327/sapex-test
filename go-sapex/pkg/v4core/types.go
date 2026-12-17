// Package v4core implements the canonical SAPEX-NG v4.0 clean-sheet 4-Plane
// multipath path selection, anytime-valid hybrid SBD, unified cluster CC
// (IETF BBRv3 <-> unmodified RFC 9438 CUBIC), and zero-trust failover engine
// in pure Go.
//
// Strict SCION Visibility Guarantee:
//   - Controller sees ONLY inter-AS border interfaces (ASU, IFU, ASV, IFV), expiry, MTU.
//   - Zero intra-AS router IDs, zero hidden hop counts, zero oracle RTT/capacity.
//   - Deterministic cross-language numeric parity (tol <= 1e-6) with ns3/sapex_v4_core.h via SplitMix64.
package v4core

import (
	"math"
	"sort"
	"strings"
)

// ---------------------------------------------------------------------------
// 0. Deterministic SplitMix64 PRNG (Exact Cross-Language C++/Go Parity)
// ---------------------------------------------------------------------------

// SplitMix64 matches sapex_v4::SplitMix64 in ns3/sapex_v4_core.h bit-for-bit.
type SplitMix64 struct {
	State uint64
}

// NewSplitMix64 creates a deterministic SplitMix64 generator.
func NewSplitMix64(seed uint64) SplitMix64 {
	return SplitMix64{State: seed}
}

// NextU64 advances state and returns the next 64-bit pseudorandom word.
func (s *SplitMix64) NextU64() uint64 {
	s.State += 0x9e3779b97f4a7c15
	z := s.State
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
	z = (z ^ (z >> 27)) * 0x94d049bb133111eb
	return z ^ (z >> 31)
}

// NextUnit returns a float64 uniformly distributed in [0, 1).
func (s *SplitMix64) NextUnit() float64 {
	return float64(s.NextU64()>>11) * (1.0 / 9007199254740992.0)
}

// Uniform returns a float64 uniformly distributed in [lo, hi).
func (s *SplitMix64) Uniform(lo, hi float64) float64 {
	return lo + (hi-lo)*s.NextUnit()
}

// CoinSign returns +1 or -1 with equal probability.
func (s *SplitMix64) CoinSign() int {
	if (s.NextU64() & 1) != 0 {
		return 1
	}
	return -1
}

// Bounded returns a uniform integer in [0, n).
func (s *SplitMix64) Bounded(n uint64) uint64 {
	if n <= 1 {
		return 0
	}
	return s.NextU64() % n
}

// Shuffle performs a deterministic Fisher-Yates shuffle matching C++ SplitMix64::Shuffle.
func (s *SplitMix64) Shuffle(v []int) {
	for i := len(v); i > 1; i-- {
		j := int(s.NextU64() % uint64(i))
		v[i-1], v[j] = v[j], v[i-1]
	}
}

// ---------------------------------------------------------------------------
// 1. SCION Inter-AS Interface Primitives & Delivery Profiles
// ---------------------------------------------------------------------------

// ScionEdge identifies a directed inter-AS border hop (ASU#IFU -> ASV#IFV).
type ScionEdge struct {
	ASU uint32
	IFU uint16
	ASV uint32
	IFV uint16
}

// Less implements total lexicographical ordering on ScionEdge.
func (e ScionEdge) Less(o ScionEdge) bool {
	if e.ASU != o.ASU {
		return e.ASU < o.ASU
	}
	if e.IFU != o.IFU {
		return e.IFU < o.IFU
	}
	if e.ASV != o.ASV {
		return e.ASV < o.ASV
	}
	return e.IFV < o.IFV
}

// EdgeKey64 produces a deterministic 64-bit edge hash matching C++ EdgeKey64 bit-for-bit.
func EdgeKey64(e ScionEdge) uint64 {
	h1 := (uint64(e.ASU) << 16) | uint64(e.IFU)
	h2 := (uint64(e.ASV) << 16) | uint64(e.IFV)
	return h1 ^ (h2*0x9e3779b97f4a7c15 + 0x9e3779b9 + (h1 << 6) + (h1 >> 2))
}

// UndirectedEdge canonicalizes a ScionEdge into an undirected interface link.
func UndirectedEdge(e ScionEdge) ScionEdge {
	if e.ASU < e.ASV || (e.ASU == e.ASV && e.IFU <= e.IFV) {
		return e
	}
	return ScionEdge{ASU: e.ASV, IFU: e.IFV, ASV: e.ASU, IFV: e.IFU}
}

// PathPairKey identifies an unordered pair of path IDs (A <= B).
type PathPairKey struct {
	A int
	B int
}

// MakePathPairKey returns a canonical PathPairKey with A <= B.
func MakePathPairKey(x, y int) PathPairKey {
	if x <= y {
		return PathPairKey{A: x, B: y}
	}
	return PathPairKey{A: y, B: x}
}

// ScionPathInfo describes one SCION candidate path using only SCION-visible metadata.
type ScionPathInfo struct {
	PathID          int
	DstAS           uint32
	LocalIfaceID    uint32 // v4.1: local OS physical NIC index (0 = unknown/single -> fail-closed v4.0)
	DirEdges        []ScionEdge
	UndirEdges      []ScionEdge // sorted unique
	ASes            []uint32    // sorted unique
	ExpiryMs        float64     // +Inf if unbounded
	StaticLatencyMs float64     // <0 if absent
	StaticBWMbps    float64     // <0 if absent
	MTU             uint16
}

// SrcAS returns the source AS of the path's first border hop (0 if empty).
func (p *ScionPathInfo) SrcAS() uint32 {
	if len(p.DirEdges) == 0 {
		return 0
	}
	return p.DirEdges[0].ASU
}

// Finalize computes sorted unique UndirEdges and ASes from DirEdges.
func (p *ScionPathInfo) Finalize() {
	if p.MTU == 0 {
		p.MTU = 1500
	}
	undir := make([]ScionEdge, 0, len(p.DirEdges))
	ases := make([]uint32, 0, 2*len(p.DirEdges))
	for _, de := range p.DirEdges {
		undir = append(undir, UndirectedEdge(de))
		ases = append(ases, de.ASU, de.ASV)
	}
	sort.Slice(undir, func(i, j int) bool { return undir[i].Less(undir[j]) })
	if len(undir) > 1 {
		out := undir[:1]
		for i := 1; i < len(undir); i++ {
			if undir[i] != out[len(out)-1] {
				out = append(out, undir[i])
			}
		}
		undir = out
	}
	sort.Slice(ases, func(i, j int) bool { return ases[i] < ases[j] })
	if len(ases) > 1 {
		out := ases[:1]
		for i := 1; i < len(ases); i++ {
			if ases[i] != out[len(out)-1] {
				out = append(out, ases[i])
			}
		}
		ases = out
	}
	p.UndirEdges = undir
	p.ASes = ases
}

// HasUndirEdge performs binary search on finalized sorted UndirEdges.
func (p *ScionPathInfo) HasUndirEdge(target ScionEdge) bool {
	idx := sort.Search(len(p.UndirEdges), func(i int) bool {
		return !p.UndirEdges[i].Less(target)
	})
	return idx < len(p.UndirEdges) && p.UndirEdges[idx] == target
}

// DeliveryMode encodes RFC 9621/9622-inspired delivery semantics.
type DeliveryMode int

const (
	DeliveryReliableOrdered DeliveryMode = iota
	DeliveryDeadlinePartial
	DeliveryUnreliableEqualized
)

// TrafficClass enumerates C1-C5 traffic classes plus Auto inference.
type TrafficClass int

const (
	TrafficAuto TrafficClass = iota
	TrafficInteractive
	TrafficRealtimeMedia
	TrafficBulk
	TrafficScavenger
	TrafficConstantRate
)

// String returns the canonical CLI/report name for tc.
func (tc TrafficClass) String() string {
	switch tc {
	case TrafficInteractive:
		return "interactive"
	case TrafficRealtimeMedia:
		return "realtime_media"
	case TrafficBulk:
		return "bulk"
	case TrafficScavenger:
		return "scavenger"
	case TrafficConstantRate:
		return "constant_rate"
	default:
		return "auto"
	}
}

// ParseTrafficClass parses a CLI/config string into TrafficClass.
func ParseTrafficClass(s string) TrafficClass {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "interactive", "c1":
		return TrafficInteractive
	case "media", "realtime_media", "realtime-media", "c2":
		return TrafficRealtimeMedia
	case "bulk", "c3":
		return TrafficBulk
	case "scavenger", "background", "c4":
		return TrafficScavenger
	case "cbr", "constant_rate", "constant-rate", "c5":
		return TrafficConstantRate
	default:
		return TrafficAuto
	}
}

// TrafficProfile encapsulates per-class scheduling and latency/jitter weights.
type TrafficProfile struct {
	Name             string
	WDelay           float64
	WJitter          float64
	YieldTargetMs    float64
	DeliveryMode     DeliveryMode
	MaxKCap          int
	LedbatSlowdown   bool
	MediaSmoothAlpha float64
}

// GetTrafficProfile returns the canonical TrafficProfile for tc.
func GetTrafficProfile(tc TrafficClass) TrafficProfile {
	inf := math.Inf(1)
	switch tc {
	case TrafficInteractive:
		return TrafficProfile{"interactive", 3.0, 1.5, inf, DeliveryReliableOrdered, 2, false, 0.0}
	case TrafficRealtimeMedia:
		return TrafficProfile{"realtime_media", 2.5, 4.0, 25.0, DeliveryDeadlinePartial, 2, false, 0.18}
	case TrafficScavenger:
		return TrafficProfile{"scavenger", 1.0, 0.5, 25.0, DeliveryReliableOrdered, 3, true, 0.0}
	case TrafficConstantRate:
		return TrafficProfile{"constant_rate", 0.25, 2.5, inf, DeliveryUnreliableEqualized, 4, false, 0.0}
	case TrafficBulk, TrafficAuto:
		fallthrough
	default:
		return TrafficProfile{"bulk", 1.0, 0.5, inf, DeliveryReliableOrdered, 4, false, 0.0}
	}
}

// PktSerMs computes single-packet serialization delay in milliseconds.
func PktSerMs(bwMbps float64, pktBytes uint32) float64 {
	bw := math.Max(0.1, bwMbps)
	return (float64(pktBytes) * 8.0) / (bw * 1000.0)
}

// SbdState represents the 3-valued null-power SBD classification for a path pair.
type SbdState int

const (
	SbdUnderpoweredUnknown SbdState = 0
	SbdShared              SbdState = 1
	SbdExoneratedDisjoint  SbdState = -1
)

// CcEngineType selects SAPEX-NG v4.0 Cluster CC or matched published baselines.
type CcEngineType int

const (
	EngineSapexV4Cluster CcEngineType = iota
	EngineSapexV4ExtOlia
	EngineMPBBRv3Uncoupled
	EngineDraftBBRv3SP
	EngineMPQUICOLIA
	EngineMPBALIA
	EngineMPWVegas
	EnginePragueMP
	EngineLeoCCSP
)

// ClusterMode enumerates the active congestion-control regime of a bottleneck cluster.
type ClusterMode int

const (
	ClusterP5BBRv3 ClusterMode = iota
	ClusterP4Cubic
	ClusterL4SPrague
)

// BbrMode enumerates IETF BBRv3 finite-state phases.
type BbrMode int

const (
	BbrStartup BbrMode = iota
	BbrDrain
	BbrProbeBWDown
	BbrProbeBWCruise
	BbrProbeBWRefill
	BbrProbeBWUp
	BbrProbeRTT
)

// CurationAlgo selects headline SBD-/SBL-aware Greedy Disjoint or matched baselines.
type CurationAlgo int

const (
	CurationLexV4 CurationAlgo = iota // Headline v4.0 SBD-/SBL-aware BW-prioritized Greedy Disjoint
	CurationDppV32
	CurationGreedyDisjoint
	CurationNaiveTopK
)

// SbdAlgo selects Hybrid v4.0 anytime-valid SBD or matched baselines.
type SbdAlgo int

const (
	SbdHybridV4 SbdAlgo = iota
	SbdRfc8382
	SbdUmcc
	SbdOracle
	SbdDisabled
)

// SchedAlgo selects W_rx admission gate or baseline schedulers.
type SchedAlgo int

const (
	SchedSapexWrx SchedAlgo = iota
	SchedBlestOnly
	SchedEcf
	SchedMinRtt
)

// ResearchKnobs exposes unbundled single-factor ablation switches and perturbation knobs.
type ResearchKnobs struct {
	EnablePeeling           bool
	EnableActiveSbd         bool
	EnableNullPowerCoupling bool
	EnableEdgeExon          bool
	EnableClusterCubicP4    bool
	EnableP3Wireless        bool
	EnableP2Handover        bool
	EnableWrxGate           bool
	EnableL4sFallback       bool
	EnableIfaceAwareSbd     bool

	SbdAlpha       float64
	LockInEps      float64
	P4DeepQRatio   float64
	WrxSafety      float64
	SlowVetoThresh float64
}

// DefaultResearchKnobs returns the frozen v4.1 dimensionless defaults.
func DefaultResearchKnobs() ResearchKnobs {
	return ResearchKnobs{
		EnablePeeling:           true,
		EnableActiveSbd:         true,
		EnableNullPowerCoupling: true,
		EnableEdgeExon:          true,
		EnableClusterCubicP4:    true,
		EnableP3Wireless:        true,
		EnableP2Handover:        true,
		EnableWrxGate:           true,
		EnableL4sFallback:       true,
		EnableIfaceAwareSbd:     true,
		SbdAlpha:                0.01,
		LockInEps:               0.16,
		P4DeepQRatio:            1.00,
		WrxSafety:               0.80,
		SlowVetoThresh:          0.36,
	}
}

// ProbeOrder instructs the transport layer to emit a shadow or packet-pair probe.
type ProbeOrder struct {
	PathID     int
	PacketPair bool
	PairSize   uint32
}

// ControllerConfig configures SapexV4Controller.
type ControllerConfig struct {
	CcEngine       CcEngineType
	TrafficClass   TrafficClass
	CurationAlgo   CurationAlgo
	SbdAlgo        SbdAlgo
	SchedAlgo      SchedAlgo
	UseOraclePath  bool
	UseRandomProbe bool

	KMax          int
	CandidateCap  int
	AllowRxTS     bool
	AllowECN      bool
	AllowPeerCoop bool
	L4SCapable    bool
	EnableSCMP    bool // Zero-trust default: false!
	TCurateMs     float64
	ExpiryDrainMs float64
	Kappa         float64
	BSlew         float64
	Seed          uint32
	RK            ResearchKnobs
}

// DefaultControllerConfig returns the frozen SAPEX-NG v4.0 defaults.
func DefaultControllerConfig() ControllerConfig {
	return ControllerConfig{
		CcEngine:       EngineSapexV4Cluster,
		TrafficClass:   TrafficAuto,
		CurationAlgo:   CurationLexV4,
		SbdAlgo:        SbdHybridV4,
		SchedAlgo:      SchedSapexWrx,
		UseOraclePath:  false,
		UseRandomProbe: false,
		KMax:           4,
		CandidateCap:   512,
		AllowRxTS:      true,
		AllowECN:       true,
		AllowPeerCoop:  true,
		L4SCapable:     false,
		EnableSCMP:     false,
		TCurateMs:      1500.0,
		ExpiryDrainMs:  1500.0,
		Kappa:          0.22,
		BSlew:          0.22,
		Seed:           42,
		RK:             DefaultResearchKnobs(),
	}
}

func clampFloat(x, lo, hi float64) float64 {
	if x < lo {
		return lo
	}
	if x > hi {
		return hi
	}
	return x
}
