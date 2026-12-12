// Package v3core implements the canonical SAPEX-NG v3.2 clean-sheet multipath
// path selection, traffic splitting, congestion control, causal Walsh-Hadamard
// Lock-In SBD, and zero-trust failure-handling engine in pure Go.
//
// Strict SCION Visibility Guarantee:
//   - Controller sees ONLY inter-AS border interfaces (ASU, IFU, ASV, IFV).
//   - Zero intra-AS router IDs, zero hidden hop counts, zero oracle RTT/capacity.
//   - Explicit progressive enhancement flags: AllowRxTS, AllowECN, AllowPeerCoop.
//
// Bit-for-bit cross-language deterministic parity with ns3/sapex_v3_core.h
// (C++20) and sapex_v3_core.py (Python 3) is verified by tests/parity/.
package v3core

import (
	"math"
	"sort"
)

// SplitMix64 is a cross-language deterministic PRNG matching C++ and Python bit-for-bit.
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

// Shuffle performs a deterministic Fisher-Yates shuffle matching C++ SplitMix64::Shuffle.
func (s *SplitMix64) Shuffle(v []int) {
	for i := len(v); i > 1; i-- {
		j := int(s.NextU64() % uint64(i))
		v[i-1], v[j] = v[j], v[i-1]
	}
}

// ---------------------------------------------------------------------------
// 1. SCION Inter-AS Interface Primitives (Zero Intra-AS Oracle Leakage)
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

// EdgePairKey identifies an (ingress, egress) corridor key.
type EdgePairKey struct {
	In  ScionEdge
	Out ScionEdge
}

// ScionPathInfo describes one SCION candidate path using only SCION-visible metadata.
type ScionPathInfo struct {
	PathID          int
	DstAS           uint32
	DirEdges        []ScionEdge
	UndirEdges      []ScionEdge // sorted unique
	ASes            []uint32    // sorted unique
	ExpiryMs        float64     // +Inf if unbounded
	StaticLatencyMs float64     // <0 if absent
	StaticBWMbps    float64     // <0 if absent
	MTU             uint16
}

// Finalize computes sorted unique UndirEdges and ASes from DirEdges.
// ExpiryMs is preserved verbatim (use math.Inf(1) for non-expiring paths, matching C++/Python).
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

// Clone returns a deep copy of ScionPathInfo.
func (p ScionPathInfo) Clone() ScionPathInfo {
	cp := p
	if p.DirEdges != nil {
		cp.DirEdges = append([]ScionEdge(nil), p.DirEdges...)
	}
	if p.UndirEdges != nil {
		cp.UndirEdges = append([]ScionEdge(nil), p.UndirEdges...)
	}
	if p.ASes != nil {
		cp.ASes = append([]uint32(nil), p.ASes...)
	}
	return cp
}

// ---------------------------------------------------------------------------
// 2. Researched 5-Class Traffic Taxonomy (RFC 9621-9623 TAPS / MoQ / LEDBAT++ / RFC 8084)
// ---------------------------------------------------------------------------

// DeliveryMode specifies reliability and ordering semantics for a traffic class.
type DeliveryMode int

const (
	DeliveryReliableOrdered DeliveryMode = iota
	DeliveryDeadlinePartial
	DeliveryUnreliableEqualized
)

// TrafficClass enumerates SAPEX-NG's 5 traffic classes plus zero-config Auto.
type TrafficClass int

const (
	TrafficAuto TrafficClass = iota
	TrafficInteractive
	TrafficRealtimeMedia
	TrafficBulk
	TrafficScavenger
	TrafficConstantRate
)

// String returns the canonical lowercase name of a TrafficClass.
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

// ParseTrafficClass parses a CLI/config traffic class string.
func ParseTrafficClass(s string) TrafficClass {
	switch s {
	case "interactive", "c1", "rpc":
		return TrafficInteractive
	case "realtime_media", "media", "c2":
		return TrafficRealtimeMedia
	case "bulk", "c3":
		return TrafficBulk
	case "scavenger", "c4", "ledbat":
		return TrafficScavenger
	case "constant_rate", "cbr", "datagram", "c5":
		return TrafficConstantRate
	default:
		return TrafficAuto
	}
}

// TrafficProfile holds per-class scheduling and control parameters.
type TrafficProfile struct {
	Name             string
	WDelay           float64
	WJitter          float64
	YieldTargetMs    float64
	DeliveryMode     DeliveryMode
	MaxKCap          int
	LedbatSlowdown   bool
	MediaSmoothAlpha float64
	CircuitBreaker   bool
}

// GetTrafficProfile returns the canonical TrafficProfile for tc.
func GetTrafficProfile(tc TrafficClass) TrafficProfile {
	inf := math.Inf(1)
	switch tc {
	case TrafficInteractive:
		return TrafficProfile{"interactive", 3.0, 1.5, inf, DeliveryReliableOrdered, 2, false, 0.0, false}
	case TrafficRealtimeMedia:
		return TrafficProfile{"realtime_media", 2.5, 4.0, 25.0, DeliveryDeadlinePartial, 2, false, 0.18, false}
	case TrafficScavenger:
		return TrafficProfile{"scavenger", 1.0, 0.5, 25.0, DeliveryReliableOrdered, 3, true, 0.0, false}
	case TrafficConstantRate:
		return TrafficProfile{"constant_rate", 0.25, 2.5, inf, DeliveryUnreliableEqualized, 4, false, 0.0, true}
	default:
		return TrafficProfile{"bulk", 1.0, 0.5, inf, DeliveryReliableOrdered, 4, false, 0.0, false}
	}
}

// CcEngineType selects the congestion control engine.
// Production default is EngineP1MPBBRv3Q; EngineV3ExtOliaAdapter is the validated external-CC seam.
type CcEngineType int

const (
	EngineP1MPBBRv3Q CcEngineType = iota
	EngineV3ExtOliaAdapter
	EngineMPQUIC_OLIA
)

// CoexistenceProfile is an internal/benchmark-only coexistence bias.
// Public production default is ALWAYS CoexAuto (self-adapting, no manual BBR switch).
type CoexistenceProfile int

const (
	CoexAuto CoexistenceProfile = iota
	CoexCubicStrict
	CoexBbrCompetitive
)

// BbrMode enumerates the P1+ (MP-BBRv3-Q+) finite state machine phases.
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
