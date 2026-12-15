package v4core

import (
	"math"
	"sort"
)

// ---------------------------------------------------------------------------
// 5. Minimal 6-Invariant Fail-Closed Finite-Lease Causal Wireless Guard (P3)
// ---------------------------------------------------------------------------

// WilsonLower95 computes the one-sided 95% Wilson binomial lower bound for k/n.
func WilsonLower95(k, n int) float64 {
	if n <= 0 || k <= 0 {
		return 0.0
	}
	const z = 1.96
	const z2 = z * z
	p := float64(k) / float64(n)
	nf := float64(n)
	den := 1.0 + z2/nf
	cen := p + z2/(2.0*nf)
	rad := z * math.Sqrt((p*(1.0-p)+z2/(4.0*nf))/nf)
	return math.Max(0.0, (cen-rad)/den)
}

type wirelessBin struct {
	bid int64
	n   int
	d   int
}

// MinimalWirelessGuard enforces the 6 fail-closed causal invariants for wireless loss exoneration.
type MinimalWirelessGuard struct {
	Exonerated     bool
	LeaseEndMs     float64
	LeaseHardCapMs float64
	ExLossRate     float64
	ExonCount    int
	RevokeCount  int

	ProbeActive     bool
	ProbeStartMs    float64
	ProbeMeasureMs  float64
	ProbeEndMs      float64
	ProbePreMedOWD  float64
	ProbePreLo      float64
	ProbeNPkts      int
	ProbeEmptyDrops int
	ProbeDrainSum   float64
	ProbeDrainCnt   int
	ProbeCooldownMs float64
	ProbeBackoffMs  float64

	ConsecDrops         int
	ConsecNonemptyDrops int
	LastNonemptyDropMs  float64

	bins []wirelessBin // bounded <= 128 x 50 ms = 6.4 s
}

// NewMinimalWirelessGuard constructs a fail-closed P3 wireless guard.
func NewMinimalWirelessGuard() MinimalWirelessGuard {
	return MinimalWirelessGuard{
		LeaseEndMs:      -1e9,
		LeaseHardCapMs:  -1e9,
		ProbeStartMs:    -1e9,
		ProbeMeasureMs:  -1e9,
		ProbeEndMs:      -1e9,
		ProbeCooldownMs:    -1e9,
		ProbeBackoffMs:     3000.0,
		LastNonemptyDropMs: -1e9,
	}
}

// PacingFactor returns 0.50 during an active empty-pipe probe and 1.0 otherwise.
func (g *MinimalWirelessGuard) PacingFactor() float64 {
	if g.ProbeActive {
		return 0.50
	}
	return 1.0
}

// AbortProbe cancels an in-flight probe (preempted by Plane B handover or ECN).
func (g *MinimalWirelessGuard) AbortProbe(nowMs float64) {
	if !g.ProbeActive {
		return
	}
	g.ProbeActive = false
	if nowMs+1500.0 > g.ProbeCooldownMs {
		g.ProbeCooldownMs = nowMs + 1500.0
	}
}

// Revoke terminates any active wireless exoneration lease immediately.
func (g *MinimalWirelessGuard) Revoke(nowMs float64) {
	if g.Exonerated {
		g.Exonerated = false
		g.RevokeCount++
	}
	g.LeaseEndMs = -1e9
	g.LeaseHardCapMs = -1e9
	g.ConsecNonemptyDrops = 0
	g.LastNonemptyDropMs = -1e9
	g.ProbeActive = false
	g.ProbeBackoffMs = math.Min(15000.0, g.ProbeBackoffMs*1.5)
	if nowMs+g.ProbeBackoffMs > g.ProbeCooldownMs {
		g.ProbeCooldownMs = nowMs + g.ProbeBackoffMs
	}
}

// OnAck updates empty-pipe packet counts and revokes immediately on ECN congestion marks.
func (g *MinimalWirelessGuard) OnAck(nowMs, txMs float64, ackedPkts uint32, medOWD float64, ecnMarked bool) {
	g.ConsecDrops = 0
	if ecnMarked && g.Exonerated {
		g.Revoke(nowMs)
		return
	}
	ap := int(ackedPkts)
	if ap < 1 {
		ap = 1
	}
	if g.ProbeActive {
		if txMs >= g.ProbeMeasureMs {
			g.ProbeNPkts += ap
			g.ProbeDrainSum += medOWD
			g.ProbeDrainCnt++
		}
	} else {
		g.addBucket(nowMs, ap, 0)
	}
}

// ClassifyLoss returns true iff the loss must trigger congestion backoff, false iff suppressed under valid empty-pipe lease.
func (g *MinimalWirelessGuard) ClassifyLoss(
	nowMs, txMs float64,
	tr *ScaleFreeOwdTracker,
	pktSerMs float64,
	inBbrProbe bool,
	srttMs, qStandMs float64,
) bool {
	g.ConsecDrops++
	burstCut := g.ConsecDrops >= 12
	fq := tr.CurrentQueueMs()
	thr := tr.EmptyPipeThreshMs(pktSerMs)
	isEmpty := !burstCut && (fq <= thr)

	if g.Exonerated && (nowMs >= g.LeaseHardCapMs || (nowMs >= g.LeaseEndMs && !g.ProbeActive)) {
		g.Revoke(nowMs)
	}
	if !isEmpty {
		qChk := fq
		if qStandMs >= 0.0 {
			qChk = qStandMs
		}
		jitCap := math.Min(4.0, math.Max(thr, 10.0*pktSerMs))
		probeBlip := inBbrProbe && fq <= math.Max(10.0, 0.40*srttMs) &&
			(qStandMs < 0.0 || qStandMs <= math.Max(4.0, 0.20*srttMs))
		cruiseJit := (fq <= math.Max(2.0*jitCap, 2.0)) && (qStandMs < 0.0 || qStandMs <= jitCap)
		if g.Exonerated && !burstCut && (probeBlip || cruiseJit) {
			if g.ProbeActive {
				if txMs >= g.ProbeMeasureMs {
					g.ProbeNPkts++
					g.ProbeEmptyDrops++
				}
			} else {
				g.addBucket(nowMs, 1, 1)
			}
			return false
		}
		if !g.Exonerated && g.ProbeActive && !burstCut && cruiseJit && txMs >= g.ProbeMeasureMs {
			g.ProbeNPkts++
			g.ProbeEmptyDrops++
		}
		if g.LastNonemptyDropMs > -1e8 && (nowMs-g.LastNonemptyDropMs) > math.Max(1000.0, 6.0*srttMs) {
			g.ConsecNonemptyDrops = 0
		}
		if (nowMs - g.LastNonemptyDropMs) >= math.Max(5.0, srttMs) {
			g.ConsecNonemptyDrops++
			g.LastNonemptyDropMs = nowMs
		}
		var severeQ bool
		if inBbrProbe {
			severeQ = fq > math.Max(20.0, 1.0*srttMs)
		} else {
			severeQ = (qChk > math.Max(4.0*jitCap, 8.0)) || (qChk > jitCap && g.ConsecNonemptyDrops >= 3)
		}
		if g.Exonerated && (burstCut || severeQ) {
			g.Revoke(nowMs)
		}
		return true
	}
	g.ConsecNonemptyDrops = 0
	g.LastNonemptyDropMs = -1e9
	if g.ProbeActive {
		if txMs >= g.ProbeMeasureMs {
			g.ProbeNPkts++
			g.ProbeEmptyDrops++
		}
		return !g.Exonerated
	}
	g.addBucket(nowMs, 1, 1)
	return !g.Exonerated
}

// StepProbe drives causal 0.5x drain probes and 15 s finite lease renewal (preempted by Plane B).
func (g *MinimalWirelessGuard) StepProbe(
	nowMs, srttMs float64,
	tr *ScaleFreeOwdTracker,
	pktSerMs float64,
	ecnSeen, blocked bool,
) {
	if tr.CurrentQueueMs() <= tr.EmptyPipeThreshMs(pktSerMs) {
		g.ConsecNonemptyDrops = 0
		g.LastNonemptyDropMs = -1e9
	}
	if blocked || ecnSeen {
		if g.ProbeActive {
			g.AbortProbe(nowMs)
		}
		if g.Exonerated && nowMs >= g.LeaseEndMs {
			g.Revoke(nowMs)
		}
		return
	}
	if g.ProbeActive {
		elapsed := nowMs - g.ProbeStartMs
		minDur := math.Max(300.0, 2.5*srttMs)
		minDropsEarly := 3
		if g.Exonerated {
			minDropsEarly = 2
		}
		done := (nowMs >= g.ProbeEndMs) ||
			(elapsed >= minDur &&
				(g.ProbeNPkts >= 600 ||
					(g.ProbeNPkts >= 300 && g.ProbeEmptyDrops >= minDropsEarly)))
		if !done {
			return
		}
		thr := tr.EmptyPipeThreshMs(pktSerMs)
		dMed := tr.LastMedOwd
		if g.ProbeDrainCnt > 0 {
			dMed = g.ProbeDrainSum / float64(g.ProbeDrainCnt)
		}

		// CE-8: Clock-drift-detrended Robust ANOVA + Lindley Autocorrelation + Nyquist-Aliasing guard (fail-closed)
		ackMeasMs := g.ProbeMeasureMs + srttMs
		var pHalf []BlockSample
		for _, b := range tr.BlockHist {
			if b.TsMs >= ackMeasMs {
				pHalf = append(pHalf, b)
			}
		}
		qStanding := len(pHalf) < 12
		negDrift := 0.0
		if !qStanding {
			nB := len(pHalf)
			ts := make([]float64, nB)
			ba := make([]float64, nB)
			wa := make([]float64, nB)
			mt, mb := 0.0, 0.0
			for i := 0; i < nB; i++ {
				ts[i] = pHalf[i].TsMs * 0.001
				ba[i] = pHalf[i].Med
				wa[i] = pHalf[i].MadIn
				mt += ts[i]
				mb += ba[i]
			}
			mt /= float64(nB)
			mb /= float64(nB)
			tv, tb := 0.0, 0.0
			for i := 0; i < nB; i++ {
				tc := ts[i] - mt
				tv += tc * tc
				tb += tc * (ba[i] - mb)
			}
			if tv > 1e-6 {
				slp := tb / tv
				if math.Abs(slp) <= 0.16 {
					for i := 0; i < nB; i++ {
						ba[i] -= slp * (ts[i] - mt)
					}
					if slp < 0.0 {
						negDrift = -slp
					}
				}
			}
			vecMedian := func(src []float64) float64 {
				if len(src) == 0 {
					return 0.0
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
			medBa := vecMedian(ba)
			dev := make([]float64, nB)
			for i := 0; i < nB; i++ {
				dev[i] = math.Abs(ba[i] - medBa)
			}
			madRaw := vecMedian(dev)
			madTot := madRaw / 0.6744897501960817
			winRaw := math.Max(0.015, vecMedian(wa))
			rAnova := madRaw / winRaw
			rThr := math.Max(1.40, 0.70+5.2/math.Sqrt(float64(nB)))

			m0, m1 := 0.0, 0.0
			for i := 0; i+1 < nB; i++ {
				m0 += ba[i]
				m1 += ba[i+1]
			}
			m0 /= float64(nB - 1)
			m1 /= float64(nB - 1)
			num, vx, vy := 0.0, 0.0, 0.0
			for i := 0; i+1 < nB; i++ {
				dx := ba[i] - m0
				dy := ba[i+1] - m1
				num += dx * dy
				vx += dx * dx
				vy += dy * dy
			}
			rho1 := 0.0
			if vx*vy > 1e-12 {
				rho1 = num / math.Sqrt(vx*vy)
			}
			zRho := rho1 * math.Sqrt(float64(nB))
			var dts []float64
			if nB >= 3 {
				dts = make([]float64, nB-1)
				for i := 1; i < nB; i++ {
					dts[i-1] = (ts[i] - ts[i-1]) * 1000.0
				}
			}
			dt5Med := vecMedian(dts)
			if madTot > 0.45 &&
				(rAnova >= rThr ||
					(rAnova >= 1.50 && rho1 >= 0.35 && zRho >= 2.5) ||
					(nB >= 16 && rho1 >= 0.32 && zRho >= 3.2)) {
				qStanding = true
			}
			if (dt5Med >= 40.0 && madTot >= 1.15 && winRaw >= 0.55) ||
				(dt5Med >= 80.0 && madTot >= 0.95) {
				qStanding = true
			}
		}
		dtDriftS := clampFloat((nowMs-g.ProbeStartMs)*0.00075, 0.0, 15.0)
		qDropped := (g.ProbeDrainCnt >= 8) && ((g.ProbePreMedOWD - dMed - negDrift*dtDriftS) > thr)
		qHigh := tr.MinOwdWin.HasVal() && ((dMed - tr.MinOwdWin.Value(0.0)) > thr)

		np := g.ProbeNPkts
		if np < 1 {
			np = 1
		}
		pDrain := float64(g.ProbeEmptyDrops) / float64(np)
		minDrops := 3
		if g.Exonerated {
			minDrops = 2
		}
		pass := !qDropped && !qHigh && !qStanding &&
			g.ProbeNPkts >= 60 && g.ProbeEmptyDrops >= minDrops &&
			pDrain >= math.Max(0.004, 0.35*g.ProbePreLo)

		g.ProbeActive = false
		if pass {
			g.Exonerated = true
			g.ConsecNonemptyDrops = 0
			g.LastNonemptyDropMs = -1e9
			g.ExLossRate = pDrain
			g.LeaseEndMs = nowMs + 15000.0
			g.LeaseHardCapMs = g.LeaseEndMs + 2500.0
			g.ExonCount++
			g.ProbeBackoffMs = 3000.0
			g.ProbeCooldownMs = nowMs + 13500.0
		} else {
			if g.Exonerated {
				g.Revoke(nowMs)
			} else {
				g.ProbeBackoffMs = math.Min(15000.0, g.ProbeBackoffMs*1.5)
				g.ProbeCooldownMs = nowMs + g.ProbeBackoffMs
			}
		}
		return
	}

	if g.Exonerated && (nowMs >= g.LeaseHardCapMs || (nowMs >= g.LeaseEndMs && !g.ProbeActive)) {
		g.Revoke(nowMs)
		return
	}
	if nowMs < g.ProbeCooldownMs {
		return
	}
	nWin, dWin := g.windowCounts(nowMs)
	if g.Exonerated {
		if nowMs >= g.LeaseEndMs-1500.0 {
			if tr.CurrentQueueMs() > tr.EmptyPipeThreshMs(pktSerMs) && nowMs < g.LeaseEndMs-600.0 {
				return
			}
			pLo := WilsonLower95(dWin, nWin)
			if nWin < 60 || dWin == 0 || pLo < 0.002 {
				g.Revoke(nowMs)
			} else {
				g.startProbe(nowMs, srttMs, tr, pLo)
			}
		}
		return
	}

	nDen := nWin
	if nDen < 1 {
		nDen = 1
	}
	pHat := float64(dWin) / float64(nDen)
	pLo := WilsonLower95(dWin, nWin)
	if nWin >= 60 && dWin >= 4 && pHat >= 0.006 && pLo >= 0.0035 {
		g.startProbe(nowMs, srttMs, tr, pLo)
	}
}

func (g *MinimalWirelessGuard) addBucket(nowMs float64, n, d int) {
	bid := int64(math.Floor(nowMs / 50.0))
	if l := len(g.bins); l > 0 && g.bins[l-1].bid == bid {
		g.bins[l-1].n += n
		g.bins[l-1].d += d
		return
	}
	g.bins = append(g.bins, wirelessBin{bid: bid, n: n, d: d})
	for len(g.bins) > 128 {
		g.bins = g.bins[1:]
	}
}

func (g *MinimalWirelessGuard) windowCounts(nowMs float64) (int, int) {
	minBid := int64(math.Floor((nowMs - 6000.0) / 50.0))
	tn, td := 0, 0
	for _, b := range g.bins {
		if b.bid >= minBid {
			tn += b.n
			td += b.d
		}
	}
	return tn, td
}

func (g *MinimalWirelessGuard) startProbe(nowMs, srttMs float64, tr *ScaleFreeOwdTracker, pLo float64) {
	dur := clampFloat(math.Max(3000.0, 12.0*srttMs), 3000.0, 4500.0)
	if g.Exonerated {
		dur = clampFloat(math.Max(1200.0, 6.0*srttMs), 1200.0, 2500.0)
	}
	g.ProbeActive = true
	g.ProbeStartMs = nowMs
	g.ProbeMeasureMs = nowMs + 0.5*srttMs
	g.ProbeEndMs = nowMs + dur
	g.ProbePreMedOWD = tr.LastMedOwd
	g.ProbePreLo = pLo
	g.ProbeNPkts = 0
	g.ProbeEmptyDrops = 0
	g.ProbeDrainSum = 0.0
	g.ProbeDrainCnt = 0
}

// ---------------------------------------------------------------------------
// 6. Unified Cluster CC State & Matched Published Baselines
// ---------------------------------------------------------------------------

// SubflowRuntime captures live transport-level subflow telemetry passed into v4core.
type SubflowRuntime struct {
	Inflight        uint32
	MaxCwnd         uint32
	PktBytes        uint32
	SRTTMs          float64
	MinRTTMs        float64
	LatestRTTMs     float64
	TotalAcked      uint64
	DeliveryRateBMs float64
}

// SubflowCcState stores per-subflow pacing/cwnd outputs, P3 wireless guard, and baseline states.
type SubflowCcState struct {
	Cwnd           float64
	SSThresh       float64
	RateBMs        float64
	LastLossRedMs  float64
	LastECNRedMs   float64
	LastMediaRedMs float64

	L4SCapable  bool
	L4SFallback bool

	HasHandoverSavedCwnd bool
	HandoverSavedCwnd    float64

	P3Guard MinimalWirelessGuard

	// Standalone Draft BBRv3 state (MP_BBRv3_Uncoupled, Draft_BBRv3_SP, LeoCC_SP)
	BbrMode          BbrMode
	BbrPhaseStartMs  float64
	BbrFullBW        float64
	BbrFullBWCnt     int
	BbrInflightHi    float64
	BbrInflightLo    float64
	BbrBWLo          float64
	BbrNextProbeRTT  float64
	BbrLastRoundID   int
	BbrRoundAcked    int
	BbrRoundLost     int
	BbrRoundECN      int
	LeoccJumpRounds  int
	LeoccLastResetMs float64

	// OLIA / BALIA / wVegas / Prague / LEDBAT++ baseline state
	OliaBytesSinceLoss  uint64
	OliaPrevLossBytes   uint64
	PragueAlpha         float64
	LedbatSlowdownUntil float64
	LedbatNextSlowdown  float64
}

func newSubflowCcState(baseRttMs float64, pktBytes uint32, l4s bool) *SubflowCcState {
	r := math.Max(2.0, baseRttMs)
	return &SubflowCcState{
		Cwnd:                10.0,
		SSThresh:            math.Inf(1),
		RateBMs:             (10.0 * float64(pktBytes)) / r,
		LastLossRedMs:       -1e9,
		LastECNRedMs:        -1e9,
		LastMediaRedMs:      -1e9,
		L4SCapable:          l4s,
		HandoverSavedCwnd:   10.0,
		P3Guard:             NewMinimalWirelessGuard(),
		BbrMode:             BbrStartup,
		BbrPhaseStartMs:     -1e9,
		BbrInflightHi:       math.Inf(1),
		BbrInflightLo:       math.Inf(1),
		BbrBWLo:             math.Inf(1),
		BbrNextProbeRTT:     -1.0,
		BbrLastRoundID:      -1,
		LeoccLastResetMs:    -1e9,
		LedbatSlowdownUntil: -1e9,
		LedbatNextSlowdown:  -1.0,
	}
}

// ClusterCcState is the single unified congestion controller per SBD bottleneck cluster.
// Zero empirical n_c exponents: exact unmodified IETF BBRv3 (P5) <-> exact unmodified RFC 9438 CUBIC (P4).
type ClusterCcState struct {
	Mode      ClusterMode
	Cwnd      float64
	RateBMs   float64
	NC        int
	MemberIDs []int

	BbrMode         BbrMode
	BbrPhaseStartMs float64
	BbrFullBW       float64
	BbrFullBWCnt    int
	BbrInflightHi   float64
	BbrInflightLo   float64
	BbrBWLo         float64
	BbrNextProbeRTT float64
	BbrBWCycle      int
	BbrBWMax        WindowedMaxRate
	DelivEst        TimeBucketDeliveryEstimator

	RoundID          int
	RoundStartMs     float64
	RoundAcked       float64
	RoundLost        float64
	RoundECN         float64
	LastLossCutMs      float64
	LastECNCutMs       float64
	LastP4ShallowLosMs float64
	NondrainQSinceMs   float64
	NondrainLossCnt  int

	// Exact unmodified RFC 9438 CUBIC state (C = 0.4, beta = 0.7)
	CubicWMax     float64
	CubicK        float64
	CubicEpochMs  float64
	CubicWTcp     float64
	LastP4EventMs float64
	P3ExActive    bool

	// L4S Prague state (RFC 9331 §4.1: alpha initialized to 1.0!)
	L4SCapable       bool
	L4SFallback      bool
	L4SClassicRounds int
	PragueAlpha      float64
	LastL4SCeMs      float64
}

func newClusterCcState(nc int, members []int, cwnd, rateBMs, nowMs float64, l4s bool, rng *SplitMix64) *ClusterCcState {
	mCopy := make([]int, len(members))
	copy(mCopy, members)
	return &ClusterCcState{
		Mode:               ClusterP5BBRv3,
		Cwnd:               cwnd,
		RateBMs:            rateBMs,
		NC:                 nc,
		MemberIDs:          mCopy,
		BbrMode:            BbrStartup,
		BbrPhaseStartMs:    -1e9,
		BbrInflightHi:      math.Inf(1),
		BbrInflightLo:      math.Inf(1),
		BbrBWLo:            math.Inf(1),
		BbrNextProbeRTT:    nowMs + rng.Uniform(8000.0, 12000.0),
		BbrBWCycle:         0,
		BbrBWMax:           NewWindowedMaxRate(1),
		DelivEst:           NewTimeBucketDeliveryEstimator(20.0, 64),
		RoundStartMs:     -1e9,
		LastLossCutMs:      -1e9,
		LastECNCutMs:       -1e9,
		LastP4ShallowLosMs: -1e9,
		NondrainQSinceMs:   -1e9,
		CubicWMax:          cwnd,
		CubicEpochMs:       -1e9,
		CubicWTcp:          cwnd,
		LastP4EventMs:      -1e9,
		L4SCapable:         l4s,
		PragueAlpha:        1.0,
		LastL4SCeMs:        -1e9,
	}
}

// DraftBBRv3OnAck executes draft-ietf-ccwg-bbr (used by MP_BBRv3_Uncoupled, Draft_BBRv3_SP, LeoCC_SP).
func DraftBBRv3OnAck(
	ce *SubflowCcState,
	sf SubflowRuntime,
	pe *PathStats,
	nowMs float64,
	pktB uint32,
	ecnMarked bool,
	rwndCap float64,
	ackedPkts uint32,
	rng *SplitMix64,
	isLeocc bool,
) {
	rttSrc := sf.SRTTMs
	if pe != nil {
		rttSrc = pe.SRTTMs
	}
	rttMs := math.Max(0.5, rttSrc)
	minRTTSrc := sf.MinRTTMs
	if pe != nil && pe.MinRTTWin.HasVal() {
		minRTTSrc = pe.MinRTTWin.Value(sf.MinRTTMs)
	}
	minRTT := math.Max(0.5, minRTTSrc)
	rid := 0
	if pe != nil {
		rid = pe.RoundID
	}
	dataBW := 0.0
	if pe != nil && pe.BWFromData {
		dataBW = pe.BWMaxFilter.MaxVal(0.0)
	}
	bwCur := dataBW
	if pe != nil && pe.BWFromData && pe.BWCurMbps > 0.01 {
		bwCur = pe.BWCurMbps
	}
	estMbps := (ce.Cwnd * float64(pktB) * 8.0) / (rttMs * 1000.0)
	if dataBW > 0.01 {
		estMbps = dataBW
	}
	bwEff := math.Max(0.02, math.Min(estMbps, ce.BbrBWLo))
	bwBMs := bwEff * 125.0
	pb := math.Max(float64(pktB), 1.0)
	bdpPkts := math.Max(4.0, (bwBMs*minRTT)/pb)
	maxCw := float64(sf.MaxCwnd)
	if maxCw <= 0 {
		maxCw = 200000.0
	}
	cwndMax := math.Min(maxCw, math.Max(32.0, 1.25*rwndCap))

	if ce.BbrNextProbeRTT < 0.0 {
		ce.BbrNextProbeRTT = nowMs + rng.Uniform(8000.0, 12000.0)
	}

	// Standalone LeoCC reactive RTT-jump reset (distinct from vanilla Draft BBRv3 and SAPEX Plane B)
	if isLeocc && pe != nil && rid != ce.BbrLastRoundID {
		if pe.QStandMs >= math.Max(12.0, 0.25*minRTT) && pe.ECNEWMA < 0.01 {
			ce.LeoccJumpRounds++
		} else {
			ce.LeoccJumpRounds = 0
		}
		if ce.LeoccJumpRounds >= 3 && (nowMs-ce.LeoccLastResetMs) >= 3000.0 {
			pe.MinRTTWin.Reset(pe.LatestRTTMs, nowMs)
			pe.D0Ms = math.Max(0.1, 0.5*pe.LatestRTTMs)
			pe.QStandWin.Reset(0.0, nowMs)
			pe.QStandMs = 0.0
			ce.BbrInflightHi = math.Inf(1)
			ce.BbrInflightLo = math.Inf(1)
			ce.BbrBWLo = math.Inf(1)
			ce.BbrMode = BbrProbeBWUp
			ce.BbrPhaseStartMs = nowMs
			ce.LeoccLastResetMs = nowMs
			ce.LeoccJumpRounds = 0
			minRTT = math.Max(0.5, pe.LatestRTTMs)
			bdpPkts = math.Max(4.0, (bwBMs*minRTT)/pb)
		}
	}

	if pe != nil && pe.HandoverDrainActive {
		if !ce.HasHandoverSavedCwnd {
			ce.HandoverSavedCwnd = ce.Cwnd
			ce.HasHandoverSavedCwnd = true
		}
		ce.Cwnd = math.Max(4.0, 0.60*ce.HandoverSavedCwnd)
		ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, 0.60*bwBMs)
		return
	} else if ce.HasHandoverSavedCwnd {
		ce.Cwnd = math.Max(ce.Cwnd, ce.HandoverSavedCwnd)
		ce.HasHandoverSavedCwnd = false
	}

	ap := int(ackedPkts)
	if ap < 1 {
		ap = 1
	}
	ce.BbrRoundAcked += ap
	if ecnMarked {
		ce.BbrRoundECN++
	}

	if rid != ce.BbrLastRoundID {
		tot := ce.BbrRoundAcked + ce.BbrRoundLost
		if tot >= 8 {
			lr := float64(ce.BbrRoundLost) / float64(tot)
			er := float64(ce.BbrRoundECN) / float64(tot)
			lossTrig := (lr > 0.02) && (ce.BbrMode != BbrStartup || ce.BbrRoundLost >= 6)
			if lossTrig || er > 0.50 {
				bwLoBase := estMbps
				if !math.IsInf(ce.BbrBWLo, 0) {
					bwLoBase = ce.BbrBWLo
				}
				ce.BbrBWLo = math.Max(0.02, math.Max(bwCur, 0.70*bwLoBase))
				if ce.BbrMode == BbrStartup || ce.BbrMode == BbrProbeBWUp {
					hiSample := math.Max(float64(sf.Inflight), bdpPkts)
					ce.BbrInflightHi = math.Max(4.0, math.Min(ce.BbrInflightHi, hiSample*0.85))
				} else {
					ifLoBase := math.Max(float64(sf.Inflight), ce.Cwnd)
					if !math.IsInf(ce.BbrInflightLo, 0) {
						ifLoBase = ce.BbrInflightLo
					}
					ce.BbrInflightLo = math.Max(4.0, math.Max(float64(ce.BbrRoundAcked), 0.70*ifLoBase))
				}
				if ce.BbrMode == BbrStartup {
					ce.BbrMode = BbrDrain
					ce.BbrPhaseStartMs = nowMs
				} else if ce.BbrMode == BbrProbeBWUp {
					ce.BbrMode = BbrProbeBWDown
					ce.BbrPhaseStartMs = nowMs
				}
			}
		}
		if ce.BbrMode == BbrStartup {
			if estMbps >= 1.25*ce.BbrFullBW {
				ce.BbrFullBW = estMbps
				ce.BbrFullBWCnt = 0
			} else {
				ce.BbrFullBWCnt++
				if ce.BbrFullBWCnt >= 3 {
					ce.BbrMode = BbrDrain
					ce.BbrPhaseStartMs = nowMs
				}
			}
		}
		ce.BbrLastRoundID = rid
		ce.BbrRoundAcked = 0
		ce.BbrRoundLost = 0
		ce.BbrRoundECN = 0
	}

	pg, cg := 1.0, 2.0
	switch ce.BbrMode {
	case BbrStartup:
		pg, cg = 2.0, 2.0
	case BbrDrain:
		pg, cg = 0.75, 2.0
		if float64(sf.Inflight) <= bdpPkts || (nowMs-ce.BbrPhaseStartMs) > 2.0*rttMs {
			ce.BbrBWLo = math.Inf(1)
			ce.BbrMode = BbrProbeBWCruise
			ce.BbrPhaseStartMs = nowMs
		}
	case BbrProbeRTT:
		prCw := math.Max(4.0, 0.5*bdpPkts)
		ce.Cwnd = math.Min(cwndMax, prCw)
		ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, bwBMs)
		if (nowMs - ce.BbrPhaseStartMs) >= math.Max(200.0, rttMs) {
			ce.BbrMode = BbrProbeBWCruise
			ce.BbrPhaseStartMs = nowMs
			ce.BbrNextProbeRTT = nowMs + rng.Uniform(8000.0, 12000.0)
		}
		return
	default:
		if nowMs >= ce.BbrNextProbeRTT {
			ce.BbrMode = BbrProbeRTT
			ce.BbrPhaseStartMs = nowMs
			return
		}
		el := nowMs - ce.BbrPhaseStartMs
		switch ce.BbrMode {
		case BbrProbeBWDown:
			pg = 0.90
			if float64(sf.Inflight) <= bdpPkts || el >= rttMs {
				ce.BbrBWLo = math.Inf(1)
				ce.BbrMode = BbrProbeBWCruise
				ce.BbrPhaseStartMs = nowMs
			}
		case BbrProbeBWCruise:
			pg = 0.99
			if el >= math.Max(1800.0, 14.0*rttMs) {
				ce.BbrMode = BbrProbeBWRefill
				ce.BbrPhaseStartMs = nowMs
			}
		case BbrProbeBWRefill:
			pg = 1.0
			if el >= rttMs {
				ce.BbrInflightHi = math.Inf(1)
				ce.BbrInflightLo = math.Inf(1)
				ce.BbrBWLo = math.Inf(1)
				ce.BbrMode = BbrProbeBWUp
				ce.BbrPhaseStartMs = nowMs
			}
		default:
			pg = 1.25
			qNow := 0.0
			if pe != nil {
				qNow = pe.QStandMs
			}
			if (el >= rttMs && (qNow >= 2.0 || float64(sf.Inflight) >= 1.40*bdpPkts)) ||
				(el >= math.Max(120.0, 3.0*rttMs)) {
				ce.BbrMode = BbrProbeBWDown
				ce.BbrPhaseStartMs = nowMs
			}
		}
	}

	targetCw := math.Min(cwndMax, math.Max(4.0, cg*bdpPkts))
	if ce.BbrMode != BbrProbeBWUp && ce.BbrMode != BbrProbeBWRefill {
		if !math.IsInf(ce.BbrInflightHi, 0) {
			targetCw = math.Min(targetCw, ce.BbrInflightHi)
		}
		if !math.IsInf(ce.BbrInflightLo, 0) {
			targetCw = math.Min(targetCw, ce.BbrInflightLo)
		}
	}
	ce.Cwnd = math.Max(4.0, targetCw)
	ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, pg*bwBMs)
}

// DraftBBRv3OnLoss increments the per-round loss count.
func DraftBBRv3OnLoss(ce *SubflowCcState) {
	ce.BbrRoundLost++
}

func lookupSf(sfs map[int]SubflowRuntime, pid int) SubflowRuntime {
	if sf, ok := sfs[pid]; ok {
		return sf
	}
	return SubflowRuntime{
		MaxCwnd:     200000,
		PktBytes:    1400,
		SRTTMs:      100.0,
		MinRTTMs:    100.0,
		LatestRTTMs: 100.0,
	}
}

// OliaOnAck executes Khalili CoNEXT 2012 OLIA over coupledIDs.
func OliaOnAck(
	pid int,
	ccMap map[int]*SubflowCcState,
	sfs map[int]SubflowRuntime,
	coupledIDs []int,
	nowMs float64,
	pktB uint32,
	ecnMarked bool,
	ackedPkts uint32,
) {
	ce := ccMap[pid]
	sfSelf := lookupSf(sfs, pid)
	srttSelf := math.Max(0.5, sfSelf.SRTTMs)
	if ecnMarked && (nowMs-ce.LastLossRedMs) >= math.Max(5.0, srttSelf) {
		OliaOnLoss(ce, sfSelf, nowMs, pktB)
		return
	}
	ap := ackedPkts
	if ap < 1 {
		ap = 1
	}
	ce.OliaBytesSinceLoss += uint64(pktB) * uint64(ap)
	rttI := srttSelf * 0.001
	if ce.Cwnd < ce.SSThresh {
		ce.Cwnd += float64(ap)
	} else {
		sumWR := 0.0
		bestRate := -1.0
		bestRateP := pid
		maxCwnd := -1.0
		for _, q := range coupledIDs {
			qce, ok1 := ccMap[q]
			qsf, ok2 := sfs[q]
			if !ok1 || !ok2 {
				continue
			}
			wq := math.Max(1.0, qce.Cwnd)
			rq := math.Max(0.5, qsf.SRTTMs) * 0.001
			sumWR += wq / rq
			lq := qce.OliaBytesSinceLoss
			if qce.OliaPrevLossBytes > lq {
				lq = qce.OliaPrevLossBytes
			}
			rateQ := float64(lq) / (rq * rq)
			if rateQ > bestRate {
				bestRate = rateQ
				bestRateP = q
			}
			if wq > maxCwnd {
				maxCwnd = wq
			}
		}
		den := math.Max(1e-9, sumWR*sumWR)
		term1 := (ce.Cwnd / (rttI * rttI)) / den
		alpha := 0.0
		if len(coupledIDs) >= 2 {
			if pid == bestRateP && ce.Cwnd < maxCwnd {
				alpha = 1.0 / float64(len(coupledIDs))
			} else if pid != bestRateP && ce.Cwnd >= maxCwnd {
				alpha = -1.0 / float64(len(coupledIDs))
			}
		}
		inc := math.Max(0.0, term1+alpha/math.Max(1.0, ce.Cwnd))
		ce.Cwnd += float64(ap) * math.Min(1.0, inc)
	}
	maxCw := float64(sfSelf.MaxCwnd)
	if maxCw <= 0 {
		maxCw = 200000.0
	}
	ce.Cwnd = math.Min(maxCw, math.Max(2.0, ce.Cwnd))
	ce.RateBMs = 1.25 * (ce.Cwnd * float64(pktB)) / srttSelf
}

// OliaOnLoss halves cwnd once per RTT.
func OliaOnLoss(ce *SubflowCcState, sf SubflowRuntime, nowMs float64, pktB uint32) {
	srtt := math.Max(0.5, sf.SRTTMs)
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, srtt) {
		return
	}
	ce.OliaPrevLossBytes = ce.OliaBytesSinceLoss
	ce.OliaBytesSinceLoss = 0
	ce.Cwnd = math.Max(2.0, 0.5*ce.Cwnd)
	ce.SSThresh = ce.Cwnd
	ce.LastLossRedMs = nowMs
	ce.RateBMs = 1.25 * (ce.Cwnd * float64(pktB)) / srtt
}

// BaliaOnAck executes Peng et al. ToN 2016 BALIA multipath CC.
func BaliaOnAck(
	pid int,
	ccMap map[int]*SubflowCcState,
	sfs map[int]SubflowRuntime,
	coupledIDs []int,
	nowMs float64,
	pktB uint32,
	ecnMarked bool,
	ackedPkts uint32,
) {
	ce := ccMap[pid]
	sfSelf := lookupSf(sfs, pid)
	srttSelf := math.Max(0.5, sfSelf.SRTTMs)
	if ecnMarked && (nowMs-ce.LastLossRedMs) >= math.Max(5.0, srttSelf) {
		BaliaOnLoss(pid, ccMap, sfs, coupledIDs, nowMs, pktB)
		return
	}
	ap := ackedPkts
	if ap < 1 {
		ap = 1
	}
	if ce.Cwnd < ce.SSThresh {
		ce.Cwnd += float64(ap)
	} else {
		ri := srttSelf * 0.001
		xi := ce.Cwnd / ri
		sumX, maxX := 0.0, xi
		for _, q := range coupledIDs {
			qce, ok1 := ccMap[q]
			qsf, ok2 := sfs[q]
			if !ok1 || !ok2 {
				continue
			}
			xq := math.Max(1.0, qce.Cwnd) / (math.Max(0.5, qsf.SRTTMs) * 0.001)
			sumX += xq
			if xq > maxX {
				maxX = xq
			}
		}
		alpha := 1.0
		if xi > 1e-9 {
			alpha = maxX / xi
		}
		inc := (xi / (ri * math.Max(1e-9, sumX*sumX))) * ((1.0 + alpha) / 2.0) * ((4.0 + alpha) / 5.0)
		ce.Cwnd += float64(ap) * math.Min(1.0, math.Max(0.0, inc))
	}
	maxCw := float64(sfSelf.MaxCwnd)
	if maxCw <= 0 {
		maxCw = 200000.0
	}
	ce.Cwnd = math.Min(maxCw, math.Max(2.0, ce.Cwnd))
	ce.RateBMs = 1.25 * (ce.Cwnd * float64(pktB)) / srttSelf
}

// BaliaOnLoss applies BALIA's alpha-weighted multiplicative decrease.
func BaliaOnLoss(
	pid int,
	ccMap map[int]*SubflowCcState,
	sfs map[int]SubflowRuntime,
	coupledIDs []int,
	nowMs float64,
	pktB uint32,
) {
	ce := ccMap[pid]
	sfSelf := lookupSf(sfs, pid)
	srttSelf := math.Max(0.5, sfSelf.SRTTMs)
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, srttSelf) {
		return
	}
	ri := srttSelf * 0.001
	xi := ce.Cwnd / ri
	maxX := xi
	for _, q := range coupledIDs {
		qce, ok1 := ccMap[q]
		qsf, ok2 := sfs[q]
		if !ok1 || !ok2 {
			continue
		}
		xq := math.Max(1.0, qce.Cwnd) / (math.Max(0.5, qsf.SRTTMs) * 0.001)
		if xq > maxX {
			maxX = xq
		}
	}
	alpha := 1.0
	if xi > 1e-9 {
		alpha = maxX / xi
	}
	cut := 0.5 * math.Min(alpha, 1.5)
	ce.Cwnd = math.Max(2.0, ce.Cwnd-cut*(ce.Cwnd*0.5))
	ce.SSThresh = ce.Cwnd
	ce.LastLossRedMs = nowMs
	ce.RateBMs = 1.25 * (ce.Cwnd * float64(pktB)) / srttSelf
}

// WVegasOnAck executes Cao et al. ICNP 2012 wVegas delay-based coupled multipath CC.
func WVegasOnAck(
	pid int,
	ccMap map[int]*SubflowCcState,
	sfs map[int]SubflowRuntime,
	coupledIDs []int,
	pe *PathStats,
	pktB uint32,
	ackedPkts uint32,
) {
	ce := ccMap[pid]
	sfSelf := lookupSf(sfs, pid)
	rttSrc := sfSelf.LatestRTTMs
	if pe != nil {
		rttSrc = pe.LatestRTTMs
	}
	rttMs := math.Max(0.5, rttSrc)
	minRTTSrc := sfSelf.MinRTTMs
	if pe != nil && pe.MinRTTWin.HasVal() {
		minRTTSrc = pe.MinRTTWin.Value(sfSelf.MinRTTMs)
	}
	minRTT := math.Max(0.5, minRTTSrc)
	totRate := 0.0
	for _, q := range coupledIDs {
		qce, ok1 := ccMap[q]
		qsf, ok2 := sfs[q]
		if ok1 && ok2 {
			totRate += qce.Cwnd / math.Max(0.5, qsf.SRTTMs)
		}
	}
	myRate := ce.Cwnd / math.Max(0.5, sfSelf.SRTTMs)
	wI := 1.0 / math.Max(1.0, float64(len(coupledIDs)))
	if totRate > 1e-9 {
		wI = myRate / totRate
	}
	alphaI := math.Max(1.0, 10.0*wI)
	qPkts := ce.Cwnd * math.Max(0.0, rttMs-minRTT) / math.Max(0.5, rttMs)
	ap := ackedPkts
	if ap < 1 {
		ap = 1
	}
	step := float64(ap) / math.Max(1.0, ce.Cwnd)
	if qPkts < alphaI {
		ce.Cwnd += step
	} else if qPkts > alphaI+1.0 {
		ce.Cwnd = math.Max(2.0, ce.Cwnd-step)
	}
	maxCw := float64(sfSelf.MaxCwnd)
	if maxCw <= 0 {
		maxCw = 200000.0
	}
	ce.Cwnd = math.Min(maxCw, math.Max(2.0, ce.Cwnd))
	ce.RateBMs = 1.20 * (ce.Cwnd * float64(pktB)) / math.Max(0.5, rttMs)
}

// WVegasOnLoss reduces cwnd to 0.70x once per RTT.
func WVegasOnLoss(ce *SubflowCcState, sf SubflowRuntime, nowMs float64, pktB uint32) {
	srtt := math.Max(0.5, sf.SRTTMs)
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, srtt) {
		return
	}
	ce.Cwnd = math.Max(2.0, 0.70*ce.Cwnd)
	ce.LastLossRedMs = nowMs
	ce.RateBMs = 1.20 * (ce.Cwnd * float64(pktB)) / srtt
}

// PragueOnAck executes native RFC 9331 Prague L4S baseline.
func PragueOnAck(ce *SubflowCcState, sf SubflowRuntime, nowMs float64, pktB uint32, ecnMarked bool, nc int, ackedPkts uint32) {
	rttMs := math.Max(0.5, sf.SRTTMs)
	mark := 0.0
	if ecnMarked {
		mark = 1.0
	}
	ce.PragueAlpha = (1.0-0.0625)*ce.PragueAlpha + 0.0625*mark
	if ecnMarked && (nowMs-ce.LastECNRedMs) >= rttMs {
		beta := math.Max(0.50, 1.0-0.50*ce.PragueAlpha)
		ce.Cwnd = math.Max(2.0, ce.Cwnd*beta)
		ce.SSThresh = ce.Cwnd
		ce.LastECNRedMs = nowMs
	} else if !ecnMarked {
		ap := ackedPkts
		if ap < 1 {
			ap = 1
		}
		if nc < 1 {
			nc = 1
		}
		ai := float64(ap) / (math.Max(1.0, ce.Cwnd) * float64(nc))
		maxCw := float64(sf.MaxCwnd)
		if maxCw <= 0 {
			maxCw = 200000.0
		}
		ce.Cwnd = math.Min(maxCw, ce.Cwnd+ai)
	}
	ce.RateBMs = 1.20 * (ce.Cwnd * float64(pktB)) / rttMs
}

// PragueOnLoss halves cwnd once per RTT.
func PragueOnLoss(ce *SubflowCcState, sf SubflowRuntime, nowMs float64, pktB uint32) {
	srtt := math.Max(0.5, sf.SRTTMs)
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, srtt) {
		return
	}
	ce.Cwnd = math.Max(2.0, 0.50*ce.Cwnd)
	ce.SSThresh = ce.Cwnd
	ce.LastLossRedMs = nowMs
	ce.RateBMs = 1.20 * (ce.Cwnd * float64(pktB)) / srtt
}

// LedbatOnAck executes C4 Scavenger proportional LEDBAT++ (RFC 6817 + periodic slowdowns).
func LedbatOnAck(ce *SubflowCcState, sf SubflowRuntime, pe *PathStats, nowMs float64, pktB uint32, ecnMarked bool, targetMs float64, ackedPkts uint32) {
	rttSrc := sf.SRTTMs
	if pe != nil {
		rttSrc = pe.SRTTMs
	}
	rttMs := math.Max(1.0, rttSrc)
	qNow := math.Max(0.0, sf.LatestRTTMs-sf.MinRTTMs)
	if pe != nil {
		qNow = pe.QInstMs
	}
	if ce.LedbatNextSlowdown < 0.0 {
		ce.LedbatNextSlowdown = nowMs + 8000.0
	}
	if nowMs >= ce.LedbatNextSlowdown {
		ce.SSThresh = math.Max(2.0, 0.75*ce.Cwnd)
		ce.Cwnd = 2.0
		ce.LedbatSlowdownUntil = nowMs + 2.0*rttMs
		ce.LedbatNextSlowdown = nowMs + 10000.0
		ce.RateBMs = (ce.Cwnd * float64(pktB)) / rttMs
		return
	}
	if nowMs < ce.LedbatSlowdownUntil {
		ce.Cwnd = 2.0
		ce.RateBMs = (ce.Cwnd * float64(pktB)) / rttMs
		return
	}
	ap := float64(ackedPkts)
	if ap < 1.0 {
		ap = 1.0
	}
	maxCw := float64(sf.MaxCwnd)
	if maxCw <= 0 {
		maxCw = 200000.0
	}
	if ecnMarked && (nowMs-ce.LastECNRedMs) >= rttMs {
		ce.Cwnd = math.Max(2.0, 0.50*ce.Cwnd)
		ce.SSThresh = ce.Cwnd
		ce.LastECNRedMs = nowMs
	} else if ce.Cwnd < ce.SSThresh && qNow < 0.75*targetMs {
		// LEDBAT++ modified slow start: fast recovery to ssthresh on empty queue
		ce.Cwnd = math.Min(maxCw, ce.Cwnd+ap)
	} else {
		if qNow >= 0.75*targetMs && math.IsInf(ce.SSThresh, 0) {
			ce.SSThresh = ce.Cwnd
		}
		off := (targetMs - qNow) / math.Max(1.0, targetMs)
		gain := math.Max(-1.0, 2.0*off)
		if off >= 0.0 {
			gain = math.Min(1.0, off)
		}
		ce.Cwnd = clampFloat(ce.Cwnd+gain*ap/math.Max(1.0, ce.Cwnd), 2.0, maxCw)
	}
	ce.RateBMs = (ce.Cwnd * float64(pktB)) / rttMs
}

// LedbatOnLoss applies standard RFC 6817 / LEDBAT++ multiplicative decrease on packet loss.
func LedbatOnLoss(ce *SubflowCcState, sf SubflowRuntime, nowMs float64, pktB uint32) {
	rttMs := math.Max(1.0, sf.SRTTMs)
	if (nowMs - ce.LastLossRedMs) < math.Max(5.0, rttMs) {
		return
	}
	ce.Cwnd = math.Max(2.0, 0.50*ce.Cwnd)
	ce.SSThresh = ce.Cwnd
	ce.LastLossRedMs = nowMs
	ce.RateBMs = (ce.Cwnd * float64(pktB)) / rttMs
}
