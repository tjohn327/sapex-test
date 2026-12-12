package v3core

import "math"

// ---------------------------------------------------------------------------
// 6. Per-Subflow CC State & Active v3.2 Engines
//    (P1+ MP-BBRv3-Q+, External-OLIA Adapter Seam / MPQUIC-OLIA, C4 LEDBAT++)
// ---------------------------------------------------------------------------

// SubflowCcState stores per-subflow congestion control state across active v3.2 engines.
type SubflowCcState struct {
	Cwnd           float64
	SSThresh       float64
	WMax           float64
	CubicEpochMs   float64
	CubicK         float64
	CubicOrigin    float64
	WTCP           float64
	RateBMs        float64
	LastLossRedMs  float64
	LastLossTickMs float64
	LastECNRedMs   float64
	LastMediaRedMs float64

	// P1+ (MP-BBRv3-Q+) state
	BbrMode              BbrMode
	BbrPhaseStartMs      float64
	BbrPhaseRound        int
	BbrFullBW            float64
	BbrFullBWCnt         int
	BbrInflightHi        float64
	BbrBWLo              float64
	BbrNextProbeRTTMs    float64
	BbrLastRoundID       int
	BbrRoundAcked        int
	BbrRoundLost         int
	BbrRoundRawLost      int
	BbrRoundECN          int
	BbrRoundReduced      bool
	BbrConsecQRounds     int
	BbrCleanUpCycles     int
	BbrCubicEpochMs      float64
	BbrCubicWMax         float64
	BbrCubicK            float64
	BbrCubicWTCP         float64
	BbrNonYieldingRounds int

	CausalProbeActive     bool
	CausalProbeTxAfterMs  float64
	CausalProbeEndMs      float64
	CausalProbeAcked      int
	CausalProbeLost       int
	CausalProbeMaxQ       float64
	CausalProbeConsecHits int

	BbrPrevCutW       float64
	BbrStarveRatchet  int
	BbrNYHoldUntilMs  float64
	LastNC            int
	HandbackAppliedNC int
	NC1ConsecRounds   int

	HasLeoccSavedCwnd bool
	LeoccSavedCwnd    float64
	MediaCwndCap      float64
	L4SCapable        bool
	L4SFallback       bool
	L4SClassicRounds  int
	BbrBWLoCleanCyc   int
	PolicerHits       int
	PolicerUntilMs    float64

	// OLIA state (External-OLIA Adapter Seam & MPQUIC-OLIA baseline)
	OliaBytesSinceLoss uint64
	OliaPrevLossBytes  uint64

	// C4 LEDBAT++ scavenger state
	LedbatSlowdownUntilMs float64
	LedbatNextSlowdownMs  float64
	LedbatRampStartMs     float64
	LedbatSavedSSThresh   float64

	TargetMediaBps float64
}

// NewSubflowCcState initializes a SubflowCcState matching C++ SubflowCcState::Init.
func NewSubflowCcState(baseRTTMs float64, pktBytes uint32, l4s bool) *SubflowCcState {
	inf := math.Inf(1)
	r := math.Max(4.0, baseRTTMs)
	return &SubflowCcState{
		Cwnd:                  10.0,
		SSThresh:              inf,
		WMax:                  10.0,
		CubicEpochMs:          -1.0,
		CubicOrigin:           10.0,
		WTCP:                  10.0,
		RateBMs:               (10.0 * float64(pktBytes)) / r,
		LastLossRedMs:         -1e9,
		LastLossTickMs:        -1e9,
		LastECNRedMs:          -1e9,
		LastMediaRedMs:        -1e9,
		BbrMode:               BbrStartup,
		BbrPhaseStartMs:       -1e9,
		BbrInflightHi:         inf,
		BbrBWLo:               inf,
		BbrNextProbeRTTMs:     -1.0,
		BbrLastRoundID:        -1,
		BbrCubicEpochMs:       -1.0,
		BbrCubicWMax:          10.0,
		BbrCubicWTCP:          10.0,
		CausalProbeTxAfterMs:  -1e9,
		CausalProbeEndMs:      -1e9,
		BbrNYHoldUntilMs:      -1e9,
		LastNC:                1,
		HandbackAppliedNC:     1,
		LeoccSavedCwnd:        10.0,
		MediaCwndCap:          inf,
		L4SCapable:            l4s,
		PolicerUntilMs:        -1e9,
		LedbatSlowdownUntilMs: -1e9,
		LedbatNextSlowdownMs:  -1.0,
		LedbatRampStartMs:     -1e9,
	}
}

// SubflowRuntime provides read-only transport state of an active subflow into CC and gating.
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

func isFinite(v float64) bool {
	return !math.IsInf(v, 0) && !math.IsNaN(v)
}

// --- P1+ (MP-BBRv3-Q+): Flagship Unified Controller ---

// MPBBRv3QLossThresh computes the scale-free per-round loss threshold separating wireless drops from congestion.
func MPBBRv3QLossThresh(pe *PathStats, qStand, bwMbps float64, pktB uint32, jit float64) float64 {
	wt := GetWirelessThresholds(bwMbps, pktB, jit)
	lossLo := 0.0
	qPk := qStand
	if pe != nil {
		lossLo = pe.LossLoEWMA
		qPk = pe.QRecentMax
	}
	trulyEmpty := (qStand <= math.Max(1.5*wt.TPkt, 0.60*jit)) &&
		(qPk <= math.Max(3.0*wt.TPkt, 1.20*jit))
	if trulyEmpty {
		return math.Max(0.04, math.Min(0.09, 2.2*lossLo+0.04))
	}
	if lossLo >= 0.004 && (qStand <= math.Max(3.5*wt.TPkt, 1.25*jit) ||
		(pe != nil && pe.HasECNObs && pe.ECNEWMA < 0.15 && qStand < 25.0)) {
		return math.Min(0.08, math.Max(0.04, 2.5*lossLo+0.015))
	}
	return math.Min(0.08, math.Max(0.005, 2.2*lossLo+0.005))
}

// MPBBRv3QApplyLossBound applies coupled RFC 6356 + RFC 8312 CUBIC backoff and non-yielding peer ratchet detection.
func MPBBRv3QApplyLossBound(
	ce *SubflowCcState,
	refIn, bwEffMbps float64,
	nC int,
	nowMs float64,
	rid int,
	qStand, rttMs float64,
	fromECN bool,
	_ float64,
	_ float64,
	_ uint32,
	coex CoexistenceProfile,
) {
	if ce.BbrMode == BbrStartup && !fromECN {
		ce.Cwnd = math.Max(4.0, 0.78*refIn)
		ce.BbrMode = BbrDrain
		ce.BbrPhaseStartMs = nowMs
		ce.BbrPhaseRound = rid
		ce.BbrRoundReduced = true
		ce.LastLossRedMs = nowMs
		ce.CausalProbeActive = true
		ce.CausalProbeTxAfterMs = nowMs + 0.6*rttMs
		ce.CausalProbeEndMs = nowMs + 2.4*rttMs
		ce.CausalProbeAcked = 0
		ce.CausalProbeLost = 0
		ce.CausalProbeMaxQ = 0.0
		return
	}

	ncExcess := nC - 1
	if ncExcess < 0 {
		ncExcess = 0
	}
	beta := 0.70 / (1.0 + 0.16*float64(ncExcess))
	prevHi := refIn
	if isFinite(ce.BbrInflightHi) {
		prevHi = ce.BbrInflightHi
	}
	curW := math.Min(refIn, prevHi)

	minRTTS := math.Max(2.0, math.Min(rttMs, rttMs-qStand))
	severeBloat := qStand >= math.Max(10.0, 0.55*minRTTS)
	if severeBloat && coex != CoexCubicStrict {
		ratchWin := math.Max(15.0*rttMs, 1000.0)
		pinnedStarved := curW <= 6.0 && ce.BbrPrevCutW <= 7.5
		starveCeil := 25.0
		if fromECN || coex == CoexBbrCompetitive {
			starveCeil = 80.0
		}
		ratchNeed := 3
		if coex == CoexBbrCompetitive {
			ratchNeed = 2
		}
		shrunk := (ce.BbrPrevCutW > 0.0 && curW <= starveCeil && curW < 0.85*ce.BbrPrevCutW) || pinnedStarved
		if shrunk && (nowMs-ce.LastLossRedMs) <= ratchWin {
			ce.BbrStarveRatchet++
		} else {
			ce.BbrStarveRatchet = 0
		}
		ce.BbrPrevCutW = curW
		if ce.BbrStarveRatchet >= ratchNeed {
			ce.BbrNYHoldUntilMs = nowMs + math.Max(50.0*minRTTS, 4000.0)
			ce.BbrInflightHi = math.Inf(1)
			ce.BbrBWLo = math.Inf(1)
			ce.BbrCubicEpochMs = -1.0
			ce.BbrStarveRatchet = 0
			ce.BbrNonYieldingRounds = 0
			ce.BbrRoundReduced = true
			ce.LastLossRedMs = nowMs
			ce.BbrMode = BbrProbeBWUp
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
			return
		}
	} else {
		ce.BbrStarveRatchet = 0
		ce.BbrPrevCutW = curW
	}

	if curW < ce.BbrCubicWMax {
		ce.BbrCubicWMax = curW * (1.0 + beta) / 2.0
	} else {
		ce.BbrCubicWMax = curW
	}
	newHi := math.Max(4.0, curW*beta)
	ce.BbrInflightHi = newHi
	ce.BbrCubicEpochMs = nowMs
	cCub := 0.4 / math.Pow(float64(nC), 2.4)
	ce.BbrCubicK = math.Cbrt(math.Max(0.0, ce.BbrCubicWMax-newHi) / math.Max(cCub, 1e-6))
	ce.BbrCubicWTCP = newHi
	bwScale := 0.72
	if nC == 1 {
		bwScale = 0.85
	}
	ce.BbrBWLo = math.Max(0.02, math.Min(ce.BbrBWLo, bwEffMbps*bwScale))
	ce.BbrBWLoCleanCyc = 0
	ce.BbrCleanUpCycles = 0
	ce.BbrRoundReduced = true
	ce.LastLossRedMs = nowMs
	if !fromECN {
		ce.CausalProbeActive = true
		ce.CausalProbeTxAfterMs = nowMs + 0.6*rttMs
		ce.CausalProbeEndMs = nowMs + 2.6*rttMs
		ce.CausalProbeAcked = 0
		ce.CausalProbeLost = 0
		ce.CausalProbeMaxQ = 0.0
	}
	ce.BbrNonYieldingRounds = 0
	if ce.BbrMode == BbrStartup || ce.BbrMode == BbrProbeBWUp {
		ce.BbrMode = BbrProbeBWDown
		ce.BbrPhaseStartMs = nowMs
		ce.BbrPhaseRound = rid
	}
}

// MPBBRv3QOnAck advances the P1+ (MP-BBRv3-Q+) state machine on a data ACK.
func MPBBRv3QOnAck(
	ce *SubflowCcState,
	sf SubflowRuntime,
	pe *PathStats,
	nowMs float64,
	pktB uint32,
	ecnMarked bool,
	nC int,
	rwndCap float64,
	profile TrafficProfile,
	coex CoexistenceProfile,
) {
	if nowMs <= ce.LastLossRedMs {
		return
	}
	rttMs := sf.SRTTMs
	if pe != nil {
		rttMs = pe.SRTTMs
	}
	rttMs = math.Max(2.0, rttMs)
	minRTT := sf.MinRTTMs
	if pe != nil && pe.MinRttWin.HasVal() {
		minRTT = pe.MinRttWin.Value(sf.MinRTTMs)
	}
	minRTT = math.Max(2.0, minRTT)
	qStand := math.Max(0.0, sf.LatestRTTMs-sf.MinRTTMs)
	jit := 0.5
	rid := 0
	dataBW := 0.0
	if pe != nil {
		qStand = pe.QStandMs
		jit = pe.JitterMs
		rid = pe.RoundID
		if pe.BWFromData {
			dataBW = pe.BWMaxFilter.MaxVal(0.0)
		}
	}
	bwCur := dataBW
	if pe != nil && pe.BWCurMbps > 0.0 {
		bwCur = pe.BWCurMbps
	}
	cwndMax := math.Min(float64(sf.MaxCwnd), math.Max(32.0, 1.25*rwndCap))

	if ce.BbrNextProbeRTTMs < 0.0 {
		ce.BbrNextProbeRTTMs = nowMs + 10000.0
	}

	// One-shot LeoCC 1-RTT drain probe
	if pe != nil && pe.LeoccDrainActive {
		if !ce.HasLeoccSavedCwnd {
			ce.LeoccSavedCwnd = ce.Cwnd
			ce.HasLeoccSavedCwnd = true
		}
		bwD := dataBW
		if bwD <= 0.0 {
			bwD = (ce.LeoccSavedCwnd * float64(pktB) * 8.0) / (rttMs * 1000.0)
		}
		bwD = math.Max(0.02, bwD)
		ce.Cwnd = math.Max(4.0, 0.60*ce.LeoccSavedCwnd)
		ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, 0.60*bwD*125.0)
		return
	} else if ce.HasLeoccSavedCwnd {
		if pe == nil || (nowMs-pe.ShiftDetectedMs) >= 200.0 {
			ce.Cwnd = math.Max(ce.Cwnd, ce.LeoccSavedCwnd)
		}
		ce.HasLeoccSavedCwnd = false
	}

	if pe != nil && (nowMs-pe.ShiftDetectedMs) < 100.0 && ce.BbrMode != BbrStartup &&
		(pe.LossLoEWMA >= 0.004 || (nowMs-ce.LastLossRedMs) >= 2000.0) {
		ce.BbrInflightHi = math.Inf(1)
		ce.BbrBWLo = math.Inf(1)
		ce.BbrCubicEpochMs = -1.0
		ce.BbrMode = BbrProbeBWRefill
		ce.BbrPhaseStartMs = nowMs
		ce.BbrPhaseRound = rid
	}

	ce.BbrRoundAcked++
	if ecnMarked {
		ce.BbrRoundECN++
	}

	estMbps := dataBW
	if estMbps <= 0.01 {
		estMbps = (ce.Cwnd * float64(pktB) * 8.0) / (rttMs * 1000.0)
	}
	bwEffMbps := math.Max(0.02, math.Min(estMbps, ce.BbrBWLo))
	bwBMs := bwEffMbps * 125.0
	pktBF := math.Max(float64(pktB), 1.0)
	bdpPkts := math.Max(4.0, (bwBMs*minRTT)/pktBF)

	if pe != nil {
		pe.CwndCappedFlag = isFinite(ce.BbrInflightHi) && (ce.Cwnd < 0.75*bdpPkts)
	}

	tPktAck := PktSerMs(estMbps, pktB)
	if nowMs < ce.BbrNYHoldUntilMs && (ce.BbrNYHoldUntilMs-nowMs) <= 800.0 &&
		qStand >= math.Max(10.0, 0.55*minRTT) {
		ce.BbrNYHoldUntilMs = nowMs + math.Max(50.0*minRTT, 4000.0)
	}

	// One-shot RFC 6356 pre-SBD inflight handback when Lock-In newly confirms higher coupling n_c
	nyActiveNow := nowMs < ce.BbrNYHoldUntilMs
	if nC > ce.HandbackAppliedNC && !nyActiveNow && ce.BbrMode != BbrStartup {
		scale := math.Pow(float64(ce.HandbackAppliedNC)/float64(nC), 0.90)
		ce.Cwnd = math.Max(4.0, ce.Cwnd*scale)
		if isFinite(ce.BbrInflightHi) {
			ce.BbrInflightHi = math.Max(4.0, ce.BbrInflightHi*scale)
		} else {
			ce.BbrInflightHi = ce.Cwnd
		}
		ce.BbrCubicWMax = math.Max(ce.Cwnd, ce.BbrCubicWMax*scale)
		ce.BbrCubicWTCP = ce.BbrInflightHi
		if !ce.L4SCapable || ce.L4SFallback {
			ce.BbrCubicEpochMs = nowMs
			cCubH := 0.4 / math.Pow(float64(nC), 2.4)
			ce.BbrCubicK = math.Cbrt(math.Max(0.0, ce.BbrCubicWMax-ce.BbrInflightHi) / math.Max(cCubH, 1e-6))
		}
		ce.HandbackAppliedNC = nC
	}
	if nC != ce.LastNC {
		if ce.BbrCubicEpochMs >= 0.0 && isFinite(ce.BbrInflightHi) {
			cCubH := 0.4 / math.Pow(float64(nC), 2.4)
			ce.BbrCubicK = math.Cbrt(math.Max(0.0, ce.BbrCubicWMax-ce.BbrInflightHi) / math.Max(cCubH, 1e-6))
			ce.BbrCubicEpochMs = nowMs
		}
		ce.LastNC = nC
	}

	// Classic RFC 3168 ECN vs Negotiated L4S (with RFC 9331 Classic-Queue Coexistence Fallback)
	if ecnMarked && (nowMs-ce.LastECNRedMs) >= rttMs {
		ecnF := 0.10
		if pe != nil {
			ecnF = pe.ECNEWMA
		}
		if ce.L4SCapable && !ce.L4SFallback && ce.BbrMode != BbrStartup && ce.BbrMode != BbrDrain {
			deepClassicQ := qStand >= math.Max(8.0, 0.25*minRTT)
			sharedCEBloat := ecnF >= 0.35 && qStand >= 3.5
			if deepClassicQ || sharedCEBloat {
				ce.L4SClassicRounds++
				if ce.L4SClassicRounds >= 3 {
					ce.L4SFallback = true
				}
			} else if qStand < 2.5 {
				ce.L4SClassicRounds = 0
			}
		}

		if nyActiveNow {
			minE := int(0.5 * bdpPkts)
			if minE < 4 {
				minE = 4
			}
			if minE > 12 {
				minE = 12
			}
			totE := ce.BbrRoundAcked + ce.BbrRoundLost
			if totE < minE {
				totE = minE
			}
			ecnR := float64(ce.BbrRoundECN) / float64(totE)
			nyMinCw := math.Min(cwndMax, math.Max(4.0, math.Min(12.0, 0.45*bdpPkts/float64(nC))))
			if ecnR >= 0.70 && qStand >= math.Max(10.0, 0.80*minRTT) && ce.Cwnd > nyMinCw {
				ce.BbrInflightHi = math.Max(nyMinCw, math.Min(ce.BbrInflightHi, math.Max(float64(sf.Inflight), ce.Cwnd))*0.80)
				ce.Cwnd = math.Max(nyMinCw, math.Min(ce.Cwnd, ce.BbrInflightHi))
			}
		} else if !ce.L4SCapable || ce.L4SFallback {
			MPBBRv3QApplyLossBound(ce, math.Max(float64(sf.Inflight), ce.Cwnd), bwEffMbps, nC, nowMs, rid,
				qStand, rttMs, true, ecnF, bdpPkts, pktB, coex)
			ce.Cwnd = math.Max(4.0, math.Min(ce.Cwnd, ce.BbrInflightHi))
		} else {
			betaECN := math.Max(0.50, 1.0-0.50*ecnF)
			curCap := math.Min(math.Max(float64(sf.Inflight), ce.Cwnd), ce.BbrInflightHi)
			ce.BbrInflightHi = math.Max(4.0, curCap*betaECN)
			ce.BbrBWLo = math.Max(0.02, math.Min(ce.BbrBWLo, bwEffMbps)*math.Max(0.75, betaECN))
			ce.Cwnd = math.Max(4.0, math.Min(ce.Cwnd, ce.BbrInflightHi))
			ce.BbrCleanUpCycles = 0
			ce.BbrNonYieldingRounds = 0
			ce.BbrNYHoldUntilMs = -1e9
		}
		ce.LastECNRedMs = nowMs
		if ce.BbrMode == BbrStartup {
			ce.BbrMode = BbrDrain
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
		}
	}

	// Strict Post-Cut Causal Loss-Elasticity Probe
	latRTT := rttMs
	qInstNow := qStand
	if pe != nil {
		latRTT = pe.LatestRTTMs
		qInstNow = pe.QInstMs
	}
	txEst := nowMs - latRTT
	if ce.CausalProbeActive {
		if txEst >= ce.CausalProbeTxAfterMs {
			ce.CausalProbeAcked++
			if qInstNow > ce.CausalProbeMaxQ {
				ce.CausalProbeMaxQ = qInstNow
			}
		}
		if nowMs >= ce.CausalProbeEndMs {
			postTot := ce.CausalProbeAcked + ce.CausalProbeLost
			if pe != nil && postTot >= 8 {
				wtP := GetWirelessThresholds(estMbps, pktB, jit)
				postLR := float64(ce.CausalProbeLost) / float64(postTot)
				qLimP := math.Max(4.0*wtP.TPkt, 1.5*jit)
				ecnCleanWireless := pe.HasECNObs && pe.ECNEWMA < 0.15 && qStand < 25.0
				pipeQuiet := ((ce.CausalProbeMaxQ <= qLimP) && (qStand <= math.Max(2.0*wtP.TPkt, 0.75*jit))) || ecnCleanWireless
				if ce.CausalProbeLost == 0 {
					ce.CausalProbeConsecHits = 0
					if postTot >= 35 {
						decW := 0.88
						if postTot >= 120 {
							decW = 0.70
						}
						pe.LossLoEWMA *= decW
						pe.LossLoTs = nowMs
					}
				} else if pipeQuiet && postLR >= 0.003 && postLR < 0.12 {
					ce.CausalProbeConsecHits++
					wLR := 0.30
					estLR := math.Min(postLR, 0.05)
					if ce.CausalProbeLost >= 2 {
						wLR = 0.50
						estLR = postLR
					}
					pe.LossLoEWMA = (1.0-wLR)*pe.LossLoEWMA + wLR*estLR
					pe.LossLoTs = nowMs
				} else {
					ce.CausalProbeConsecHits = 0
					pe.LossLoEWMA *= 0.60
					pe.LossLoTs = nowMs
				}
			}
			ce.CausalProbeActive = false
		}
	}

	// Elastic-Regime RFC 6356 + RFC 8312 Multipath CUBIC Envelope (plus L4S Prague AI)
	lossLoNow := 0.0
	if pe != nil {
		lossLoNow = pe.LossLoEWMA
	}
	nyActive := nowMs < ce.BbrNYHoldUntilMs
	if isFinite(ce.BbrInflightHi) && ce.BbrMode != BbrStartup {
		if lossLoNow >= 0.004 && nowMs >= ce.PolicerUntilMs {
			ce.BbrInflightHi = math.Inf(1)
			ce.BbrBWLo = math.Inf(1)
			ce.BbrCubicEpochMs = -1.0
		} else if nyActive {
			ce.BbrCubicEpochMs = -1.0
			ce.BbrBWLo = math.Inf(1)
		} else if ce.L4SCapable && !ce.L4SFallback && ce.BbrCubicEpochMs < 0.0 && !ecnMarked {
			ce.BbrInflightHi = math.Min(cwndMax, ce.BbrInflightHi+1.0/(math.Max(ce.BbrInflightHi, 1.0)*float64(nC)*float64(nC)))
		} else if ce.BbrCubicEpochMs >= 0.0 &&
			(float64(sf.Inflight+4) >= 0.70*ce.BbrInflightHi || ce.BbrInflightHi <= math.Min(20.0, 0.5*bdpPkts)) {
			cCub := 0.4 / math.Pow(float64(nC), 2.4)
			ncEx := nC - 1
			if ncEx < 0 {
				ncEx = 0
			}
			betaC := 0.70 / (1.0 + 0.16*float64(ncEx))
			tS := math.Max(0.0, (nowMs-ce.BbrCubicEpochMs)/1000.0)
			rttS := math.Max(0.002, rttMs/1000.0)
			dtK := tS + rttS - ce.BbrCubicK
			wCub := cCub*(dtK*dtK*dtK) + ce.BbrCubicWMax
			alphaTCP := (3.0 * (1.0 - betaC) / (1.0 + betaC)) / math.Pow(float64(nC), 2.3)
			ce.BbrCubicWTCP += alphaTCP / math.Max(ce.BbrInflightHi, 1.0)
			targetHi := math.Max(wCub, ce.BbrCubicWTCP)
			dHi := math.Max(0.0, math.Min(0.5, (targetHi-ce.BbrInflightHi)/math.Max(ce.BbrInflightHi, 1.0)))
			ce.BbrInflightHi = math.Min(cwndMax, ce.BbrInflightHi+math.Max(dHi, 0.01/math.Max(ce.BbrInflightHi, 1.0)))
			if ce.BbrInflightHi > math.Max(2.2*bdpPkts, 2.5*ce.BbrCubicWMax) &&
				qStand < math.Max(2.0*tPktAck, jit) && (pe == nil || pe.LossEWMA < 0.001) {
				ce.BbrInflightHi = math.Inf(1)
				ce.BbrCubicEpochMs = -1.0
			}
		}
	}

	// Single-authority per-round model update
	newRound := rid != ce.BbrLastRoundID
	lossThresh := MPBBRv3QLossThresh(pe, qStand, estMbps, pktB, jit)
	if newRound {
		totR := ce.BbrRoundAcked + ce.BbrRoundLost
		if totR < 1 {
			totR = 1
		}
		lossR := float64(ce.BbrRoundLost) / float64(totR)
		minRPkts := int(0.5 * bdpPkts)
		if minRPkts < 4 {
			minRPkts = 4
		}
		if minRPkts > 16 {
			minRPkts = 16
		}

		if nC == 1 {
			ce.NC1ConsecRounds++
			if ce.NC1ConsecRounds >= 8 {
				ce.HandbackAppliedNC = 1
			}
		} else {
			ce.NC1ConsecRounds = 0
		}

		if nyActive {
			if qStand < math.Max(4.0*tPktAck, 0.25*minRTT) {
				ce.BbrNonYieldingRounds++
				if ce.BbrNonYieldingRounds >= 4 {
					ce.BbrNYHoldUntilMs = -1e9
					ce.BbrNonYieldingRounds = 0
					nyActive = false
				}
			} else {
				ce.BbrNonYieldingRounds = 0
			}
		}

		minCheck := minRPkts
		if minCheck > 8 {
			minCheck = 8
		}
		if pe != nil && totR >= minCheck {
			if pe.LossLoEWMA > 0.0 && qStand >= math.Max(10.0, 0.30*minRTT) &&
				lossR >= 0.02 && (!pe.HasECNObs || pe.ECNEWMA >= 0.05) {
				pe.LossLoEWMA *= 0.45
				pe.LossLoTs = nowMs
			} else if (ce.BbrMode == BbrDrain || ce.BbrMode == BbrProbeBWDown ||
				ce.BbrMode == BbrProbeRTT) && lossR == 0.0 && totR >= 35 {
				if totR >= 120 {
					pe.LossLoEWMA *= 0.68
				} else {
					pe.LossLoEWMA *= 0.85
				}
				pe.LossLoTs = nowMs
			} else if (nowMs - pe.LossLoTs) > 8000.0 {
				pe.LossLoEWMA *= 0.80
			}
			pe.LastRoundLossR = lossR
		}

		// Token-Bucket Policer guard
		wtR := GetWirelessThresholds(estMbps, pktB, jit)
		qPkR := qStand
		if pe != nil {
			qPkR = pe.QRecentMax
		}
		emptyR := (qStand <= math.Max(1.5*wtR.TPkt, 0.60*jit)) &&
			(qPkR <= math.Max(2.5*wtR.TPkt, 1.20*jit))
		policerQ := (qStand <= math.Max(2.5*wtR.TPkt, 0.80*jit)) &&
			(qPkR <= math.Max(3.5*wtR.TPkt, 1.50*jit))
		rawTotR := ce.BbrRoundAcked + ce.BbrRoundRawLost
		if rawTotR < 1 {
			rawTotR = 1
		}
		rawLossR := float64(ce.BbrRoundRawLost) / float64(rawTotR)
		if policerQ && rawTotR >= 24 && ce.BbrRoundRawLost >= 3 && rawLossR >= 0.08 && bwCur > 0.05 {
			if rawTotR >= 40 && ce.BbrRoundRawLost >= 8 && rawLossR >= 0.12 {
				ce.PolicerHits = 2
			} else {
				ce.PolicerHits++
			}
			if ce.PolicerHits >= 2 {
				if pe != nil {
					pe.LossLoEWMA = 0.0
					pe.BWMaxFilter.DecayToward(bwCur, 0.70)
					pe.BWMbps = pe.BWMaxFilter.MaxVal(bwCur)
				}
				ce.BbrBWLo = math.Min(ce.BbrBWLo, 0.96*bwCur)
				ce.BbrInflightHi = math.Min(ce.BbrInflightHi, math.Max(4.0, 1.02*(bwCur*125.0*minRTT)/pktBF))
				ce.BbrCubicEpochMs = -1.0
				ce.PolicerUntilMs = nowMs + 8000.0
				ce.BbrBWLoCleanCyc = 0
				ce.BbrMode = BbrProbeBWCruise
				ce.BbrPhaseStartMs = nowMs
				ce.BbrPhaseRound = rid
				ce.BbrRoundReduced = true
			}
		} else {
			if rawLossR < 0.04 && ce.BbrMode != BbrProbeBWDown && ce.BbrMode != BbrDrain {
				if ce.PolicerHits > 0 {
					ce.PolicerHits--
				}
			}
			if !policerQ && qStand > math.Max(4.0*wtR.TPkt, 1.5*jit) {
				ce.PolicerUntilMs = -1e9
			}
		}

		lossThresh = MPBBRv3QLossThresh(pe, qStand, estMbps, pktB, jit)

		if ce.BbrRoundLost > 0 && lossR >= lossThresh && !ce.BbrRoundReduced {
			if !emptyR {
				if !nyActive {
					ecnV := 0.0
					if pe != nil {
						ecnV = pe.ECNEWMA
					}
					MPBBRv3QApplyLossBound(ce, math.Max(float64(sf.Inflight), ce.Cwnd), bwEffMbps, nC, nowMs, rid,
						qStand, rttMs, false, ecnV, bdpPkts, pktB, coex)
				} else if totR >= minRPkts &&
					((ce.BbrMode == BbrProbeBWUp && lossR >= 0.02 && ce.BbrRoundLost >= 2) ||
						(lossR >= 0.12 && ce.BbrRoundLost >= 4)) {
					curIn := math.Max(float64(sf.Inflight), ce.Cwnd)
					ncEx := nC - 1
					if ncEx < 0 {
						ncEx = 0
					}
					nyBeta := 0.85
					if ce.BbrMode == BbrProbeBWUp {
						nyBeta = 0.78 / (1.0 + 0.14*float64(ncEx))
					}
					nyMinCw := math.Min(cwndMax, math.Max(10.0, 0.45*bdpPkts/float64(nC)))
					ce.BbrInflightHi = math.Max(nyMinCw, math.Min(ce.BbrInflightHi, curIn)*nyBeta)
					ce.Cwnd = math.Max(nyMinCw, math.Min(ce.Cwnd, ce.BbrInflightHi))
					ce.BbrRoundReduced = true
					ce.LastLossRedMs = nowMs
					if ce.BbrMode == BbrProbeBWUp {
						ce.BbrMode = BbrProbeBWDown
						ce.BbrPhaseStartMs = nowMs
						ce.BbrPhaseRound = rid
					}
				}
			}
		} else {
			upLim := lossThresh
			if nyActive {
				upLim = 0.02
			}
			if ce.BbrMode == BbrProbeBWUp && lossR < upLim && (ce.BbrRoundECN == 0 || nyActive) {
				if ce.BbrCubicEpochMs < 0.0 && isFinite(ce.BbrInflightHi) {
					baseInc := 2.0
					fracInc := 0.25
					if nyActive {
						baseInc = 3.0
						fracInc = 0.30
					}
					ce.BbrInflightHi += math.Max(baseInc, (fracInc*bdpPkts)/float64(nC))
				} else if isFinite(ce.BbrInflightHi) &&
					qStand <= 2.0*wtR.TPkt && qPkR <= 2.0*wtR.TPkt &&
					(nowMs-ce.LastLossRedMs) >= 2500.0 &&
					(pe == nil || (pe.LossEWMA < 0.002 && pe.ECNEWMA < 0.005)) {
					ce.BbrCleanUpCycles++
					if ce.BbrCleanUpCycles >= 2 {
						ce.BbrInflightHi = math.Inf(1)
						ce.BbrBWLo = math.Inf(1)
						ce.BbrCubicEpochMs = -1.0
						ce.BbrCleanUpCycles = 0
					}
				}
			}
		}

		if ce.BbrMode == BbrStartup {
			if dataBW >= 1.25*ce.BbrFullBW && dataBW > 0.01 {
				ce.BbrFullBW = dataBW
				ce.BbrFullBWCnt = 0
			} else if dataBW > 0.01 {
				ce.BbrFullBWCnt++
			}
			if ce.Cwnd >= math.Max(10.0, 0.5*bdpPkts) &&
				qStand >= math.Max(8.0, math.Max(2.2*jit, 0.20*minRTT)) {
				ce.BbrConsecQRounds++
			} else {
				ce.BbrConsecQRounds = 0
			}
			if ce.BbrFullBWCnt >= 3 || ce.BbrConsecQRounds >= 2 {
				ce.BbrMode = BbrDrain
				ce.BbrPhaseStartMs = nowMs
				ce.BbrPhaseRound = rid
			}
		}

		ce.BbrLastRoundID = rid
		ce.BbrRoundAcked = 0
		ce.BbrRoundLost = 0
		ce.BbrRoundRawLost = 0
		ce.BbrRoundECN = 0
		ce.BbrRoundReduced = false
	}

	// BBRv3 ProbeBW state transitions
	switch ce.BbrMode {
	case BbrDrain:
		if float64(sf.Inflight) <= 1.00*bdpPkts || (nowMs-ce.BbrPhaseStartMs) >= 1.5*minRTT {
			ce.BbrMode = BbrProbeBWCruise
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
		}
	case BbrProbeBWDown:
		if float64(sf.Inflight) <= 0.95*bdpPkts || (nowMs-ce.BbrPhaseStartMs) >= math.Max(minRTT, 15.0) {
			ce.BbrMode = BbrProbeBWCruise
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
			if isFinite(ce.BbrBWLo) {
				if nowMs < ce.PolicerUntilMs {
					ce.BbrBWLo *= 1.03
				} else {
					ce.BbrBWLoCleanCyc++
					if ce.BbrBWLoCleanCyc >= 2 {
						ce.BbrBWLo = math.Inf(1)
					} else {
						ce.BbrBWLo *= 1.18
					}
				}
			}
		}
	case BbrProbeBWCruise:
		policerMult := 1.0
		if nowMs < ce.PolicerUntilMs {
			policerMult = 2.5
		}
		cruiseMs := math.Max(4.0*minRTT, 180.0) * float64(nC) * policerMult
		if (nowMs - ce.BbrPhaseStartMs) >= cruiseMs {
			ce.BbrMode = BbrProbeBWRefill
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
		}
	case BbrProbeBWRefill:
		if (rid-ce.BbrPhaseRound) >= 1 || (nowMs-ce.BbrPhaseStartMs) >= minRTT {
			ce.BbrMode = BbrProbeBWUp
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
			ce.BbrFullBW = math.Max(0.01, bwCur)
			if nyActive && isFinite(ce.BbrInflightHi) {
				ce.BbrInflightHi += math.Max(3.0, (0.25*bdpPkts)/float64(nC))
			}
		}
	case BbrProbeBWUp:
		upElapsed := nowMs - ce.BbrPhaseStartMs
		upTarget := math.Min(1.25*bdpPkts, ce.BbrInflightHi)
		tPktUp := PktSerMs(estMbps, pktB)
		if !isFinite(ce.BbrInflightHi) && qStand <= 2.5*tPktUp &&
			bwCur >= 1.15*math.Max(0.01, ce.BbrFullBW) {
			ce.BbrFullBW = bwCur
			ce.BbrPhaseStartMs = nowMs
		} else if upElapsed >= minRTT && (float64(sf.Inflight) >= upTarget || upElapsed >= 2.0*minRTT) {
			ce.BbrMode = BbrProbeBWDown
			ce.BbrPhaseStartMs = nowMs
			ce.BbrPhaseRound = rid
		}
	}

	if ce.BbrMode != BbrStartup && ce.BbrMode != BbrProbeRTT && nowMs >= ce.BbrNextProbeRTTMs {
		ce.BbrMode = BbrProbeRTT
		ce.BbrPhaseStartMs = nowMs
	} else if ce.BbrMode == BbrProbeRTT && (nowMs-ce.BbrPhaseStartMs) >= math.Max(150.0, minRTT) {
		ce.BbrMode = BbrProbeBWCruise
		ce.BbrPhaseStartMs = nowMs
		ce.BbrNextProbeRTTMs = nowMs + 10000.0
	}

	tPktC := PktSerMs(estMbps, pktB)
	policerActive := nowMs < ce.PolicerUntilMs
	cleanPipe := !policerActive && (qStand <= 2.5*tPktC) && !isFinite(ce.BbrInflightHi)
	pGain, cGain := 1.0, 1.75
	switch ce.BbrMode {
	case BbrStartup:
		pGain = 2.0 / math.Sqrt(float64(nC))
		cGain = 2.0
	case BbrDrain:
		pGain = 0.75
		cGain = 2.0
	case BbrProbeBWDown:
		if cleanPipe {
			pGain = 0.94
		} else {
			pGain = 0.88
		}
		cGain = 2.0
	case BbrProbeBWCruise:
		if policerActive {
			pGain = 0.98
		} else if nyActive || cleanPipe {
			pGain = 1.02
		} else {
			pGain = 1.00
		}
		if nyActive {
			cGain = math.Min(3.2, math.Max(2.0, 1.35*rttMs/minRTT))
		} else {
			cGain = 1.75
		}
	case BbrProbeBWRefill:
		if policerActive {
			pGain = 0.98
		} else if cleanPipe {
			pGain = 1.02
		} else {
			pGain = 1.00
		}
		if nyActive {
			cGain = math.Min(3.2, math.Max(2.0, 1.35*rttMs/minRTT))
		} else {
			cGain = 1.85
		}
	case BbrProbeBWUp:
		if policerActive {
			pGain = 1.0 + 0.06/float64(nC)
		} else {
			pGain = 1.0 + 0.25/float64(nC)
		}
		if nyActive {
			cGain = math.Min(3.5, math.Max(2.0, 1.45*rttMs/minRTT))
		} else {
			cGain = 2.0
		}
	case BbrProbeRTT:
		pGain = 0.75
		cGain = 0.5
	}
	if profile.MediaSmoothAlpha > 0.0 {
		pGain = math.Min(pGain, 1.02)
	}

	minRate := math.Max(1.0, (2.0*float64(pktB))/rttMs)
	rateBMs := minRate
	if ce.BbrMode == BbrStartup {
		if float64(sf.Inflight+4) >= 0.70*ce.Cwnd || ce.Cwnd <= math.Max(12.0, 0.5*bdpPkts) {
			ce.Cwnd = math.Min(cwndMax, ce.Cwnd+1.0/float64(nC))
		}
		if isFinite(ce.BbrInflightHi) {
			ce.Cwnd = math.Min(ce.Cwnd, ce.BbrInflightHi)
		}
		if isFinite(ce.MediaCwndCap) {
			ce.Cwnd = math.Min(ce.Cwnd, ce.MediaCwndCap)
		}
		rateBMs = math.Max(bwBMs*pGain, (ce.Cwnd*float64(pktB))/rttMs*math.Min(1.5, pGain))
	} else {
		targetCwnd := math.Max(4.0, cGain*bdpPkts)
		if ce.BbrCubicEpochMs >= 0.0 && isFinite(ce.BbrInflightHi) {
			targetCwnd = math.Max(4.0, math.Min(cwndMax, ce.BbrInflightHi))
		} else {
			if nyActive && ce.BbrMode == BbrProbeBWUp {
				targetCwnd = math.Max(targetCwnd, math.Min(cwndMax, ce.Cwnd+math.Max(6.0, 0.35*bdpPkts)/float64(nC)))
			}
			if isFinite(ce.BbrInflightHi) {
				targetCwnd = math.Min(targetCwnd, math.Max(4.0, ce.BbrInflightHi))
			}
		}
		if isFinite(ce.MediaCwndCap) {
			targetCwnd = math.Min(targetCwnd, math.Max(4.0, ce.MediaCwndCap))
		}
		if ce.BbrMode == BbrProbeRTT {
			targetCwnd = math.Max(4.0, 0.5*bdpPkts)
		}
		if ce.Cwnd < targetCwnd {
			ce.Cwnd = math.Min(cwndMax, ce.Cwnd+math.Min(2.0, math.Max(0.35, (targetCwnd-ce.Cwnd)/math.Max(ce.Cwnd, 4.0))))
		} else {
			ce.Cwnd = math.Max(4.0, 0.85*ce.Cwnd+0.15*targetCwnd)
		}
		if isFinite(ce.MediaCwndCap) {
			rateBMs = math.Max(minRate, (ce.MediaCwndCap*float64(pktB))/rttMs)
		} else if policerActive && dataBW > 0.01 {
			rateBMs = math.Max(minRate, pGain*bwBMs)
		} else if isFinite(ce.BbrInflightHi) {
			rateBMs = math.Max(minRate, 1.00*(ce.Cwnd*float64(pktB))/rttMs)
		} else if nyActive && ce.BbrMode == BbrProbeBWUp {
			rateBMs = math.Max(minRate, math.Max(pGain*bwBMs, 1.20*(ce.Cwnd*float64(pktB))/rttMs))
		} else if dataBW > 0.01 {
			rateBMs = math.Max(minRate, pGain*bwBMs)
		} else {
			rateBMs = math.Max(minRate, (ce.Cwnd*float64(pktB))/rttMs)
		}
	}
	ce.RateBMs = math.Max(minRate, rateBMs)
	medBW := bwEffMbps
	if bwCur > 0.0 && bwCur < medBW {
		medBW = bwCur
	}
	ce.TargetMediaBps = medBW * 1e6
}

// MPBBRv3QOnLoss processes a packet loss event for P1+ (MP-BBRv3-Q+).
func MPBBRv3QOnLoss(
	ce *SubflowCcState,
	pe *PathStats,
	nowMs, txMs float64,
	pktB uint32,
	nC int,
	coex CoexistenceProfile,
) {
	ce.BbrRoundRawLost++
	sentAfter := txMs < 0.0 || txMs > ce.LastLossRedMs
	if sentAfter {
		ce.BbrRoundLost++
	}
	ce.LastLossTickMs = nowMs
	if ce.CausalProbeActive && txMs >= 0.0 && txMs >= ce.CausalProbeTxAfterMs {
		ce.CausalProbeLost++
	}
	if ce.BbrRoundReduced || !sentAfter {
		return
	}

	rttMs := 40.0
	qStand := 0.0
	jit := 0.5
	dataBW := 0.0
	rid := 0
	lossLo := 0.0
	qPeak2RTT := 0.0
	if pe != nil {
		rttMs = pe.SRTTMs
		qStand = pe.QStandMs
		jit = pe.JitterMs
		if pe.BWFromData {
			dataBW = pe.BWMaxFilter.MaxVal(0.0)
		}
		rid = pe.RoundID
		lossLo = pe.LossLoEWMA
		qPeak2RTT = pe.QRecentMax
	}
	rttMs = math.Max(2.0, rttMs)
	estMbps := dataBW
	if estMbps <= 0.01 {
		estMbps = (ce.Cwnd * float64(pktB) * 8.0) / (rttMs * 1000.0)
	}
	lossThresh := MPBBRv3QLossThresh(pe, qStand, estMbps, pktB, jit)
	denom := ce.BbrRoundAcked + ce.BbrRoundLost
	if denom < 24 {
		denom = 24
	}
	roundLR := float64(ce.BbrRoundLost) / float64(denom)

	wt := GetWirelessThresholds(estMbps, pktB, jit)
	emptyPipe2RTT := (qStand <= math.Max(1.5*wt.TPkt, 0.60*jit)) &&
		(qPeak2RTT <= math.Max(2.5*wt.TPkt, 1.20*jit))
	ecnCleanWireless := pe != nil && pe.HasECNObs && pe.ECNEWMA < 0.02 &&
		qStand < 8.0 && qPeak2RTT < 12.0 && ce.BbrRoundLost <= 2
	if (emptyPipe2RTT && (ce.BbrRoundLost <= 2 || roundLR < 0.08)) || ecnCleanWireless {
		if pe != nil && nowMs >= ce.PolicerUntilMs {
			pe.LossLoEWMA = math.Min(0.10, 0.75*pe.LossLoEWMA+0.25*math.Max(0.018, roundLR))
			pe.LossLoTs = nowMs
		}
		return
	}

	nyActive := nowMs < ce.BbrNYHoldUntilMs
	wiredDrop := (lossLo < 0.004) && !nyActive
	burstBreach := !nyActive && ce.BbrRoundLost >= 2 && roundLR >= lossThresh
	if (wiredDrop || burstBreach) && (nowMs-ce.LastLossRedMs) >= rttMs {
		bwEff := math.Max(0.02, math.Min(estMbps, ce.BbrBWLo))
		minR := rttMs
		if pe != nil && pe.MinRttWin.HasVal() {
			minR = pe.MinRttWin.Value(rttMs)
		}
		bdpP := math.Max(4.0, (bwEff*125.0*minR)/math.Max(float64(pktB), 1.0))
		ecnV := 0.0
		if pe != nil {
			ecnV = pe.ECNEWMA
		}
		MPBBRv3QApplyLossBound(ce, ce.Cwnd, bwEff, nC, nowMs, rid, qStand, rttMs, false, ecnV, bdpP, pktB, coex)
		ce.Cwnd = math.Max(4.0, math.Min(ce.Cwnd, ce.BbrInflightHi))
		ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, (ce.Cwnd*float64(pktB))/rttMs)
	}
}

// --- True Khalili CoNEXT 2012 OLIA (External-OLIA Adapter Seam & MPQUIC-OLIA) ---

// OliaOnAck updates coupled OLIA cwnd over coupledGroup (sorted deterministically).
func OliaOnAck(
	pid int,
	ce *SubflowCcState,
	sf SubflowRuntime,
	coupledGroup []int,
	allCC map[int]*SubflowCcState,
	allRTTs map[int]float64,
	nowMs float64,
	pktB uint32,
	ecnMarked bool,
	rwndCap float64,
) {
	if nowMs <= ce.LastLossTickMs {
		return
	}
	ce.OliaBytesSinceLoss += uint64(pktB)
	rttMs := math.Max(2.0, sf.SRTTMs)
	cwndMax := math.Min(float64(sf.MaxCwnd), math.Max(32.0, 1.25*rwndCap))
	if ecnMarked && (nowMs-ce.LastECNRedMs) >= rttMs {
		if ce.OliaBytesSinceLoss > uint64(pktB) {
			ce.OliaPrevLossBytes = ce.OliaBytesSinceLoss
		} else {
			ce.OliaPrevLossBytes = uint64(pktB)
		}
		ce.OliaBytesSinceLoss = 0
		ce.SSThresh = math.Max(4.0, 0.5*ce.Cwnd)
		ce.Cwnd = ce.SSThresh
		ce.LastECNRedMs = nowMs
		ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, 1.05*(ce.Cwnd*float64(pktB))/rttMs)
		return
	}
	cwndLim := float64(sf.Inflight+4) >= 0.70*ce.Cwnd || ce.Cwnd <= 16.0
	if ce.Cwnd < ce.SSThresh {
		if cwndLim {
			ce.Cwnd = math.Min(cwndMax, ce.Cwnd+1.0)
		}
	} else if cwndLim {
		sumWOverR := 0.0
		maxW := ce.Cwnd
		bestMetric := -1.0
		bestP := pid
		for _, q := range coupledGroup {
			qc, ok := allCC[q]
			if !ok {
				continue
			}
			wq := math.Max(2.0, qc.Cwnd)
			rqMs := rttMs
			if v, ok := allRTTs[q]; ok {
				rqMs = v
			}
			rq := math.Max(0.002, rqMs/1000.0)
			sumWOverR += wq / rq
			if wq > maxW {
				maxW = wq
			}
			lMax := qc.OliaBytesSinceLoss
			if qc.OliaPrevLossBytes > lMax {
				lMax = qc.OliaPrevLossBytes
			}
			if uint64(pktB) > lMax {
				lMax = uint64(pktB)
			}
			lq := float64(lMax)
			m := (lq * lq) / rq
			if m > bestMetric {
				bestMetric = m
				bestP = q
			}
		}
		rS := math.Max(0.002, rttMs/1000.0)
		denom := math.Max(1e-6, sumWOverR*sumWOverR)
		term1 := (ce.Cwnd / (rS * rS)) / denom
		alpha := 0.0
		nG := len(coupledGroup)
		if nG > 1 {
			if pid == bestP && ce.Cwnd < maxW {
				alpha = 1.0 / float64(nG)
			} else if pid != bestP && ce.Cwnd >= 0.98*maxW {
				alpha = -1.0 / float64(nG)
			}
		}
		inc := math.Max(0.0, term1+alpha/math.Max(ce.Cwnd, 1.0))
		ce.Cwnd = math.Min(cwndMax, ce.Cwnd+math.Min(1.0, inc))
	}
	ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, 1.08*(ce.Cwnd*float64(pktB))/rttMs)
}

// OliaOnLoss applies OLIA multiplicative decrease on loss.
func OliaOnLoss(ce *SubflowCcState, rttMs, nowMs, txMs float64, pktB uint32) {
	ce.LastLossTickMs = nowMs
	r := math.Max(2.0, rttMs)
	if (txMs >= 0.0 && txMs <= ce.LastLossRedMs) || (nowMs-ce.LastLossRedMs) < r {
		return
	}
	if ce.OliaBytesSinceLoss > uint64(pktB) {
		ce.OliaPrevLossBytes = ce.OliaBytesSinceLoss
	} else {
		ce.OliaPrevLossBytes = uint64(pktB)
	}
	ce.OliaBytesSinceLoss = 0
	ce.SSThresh = math.Max(4.0, 0.5*ce.Cwnd)
	ce.Cwnd = ce.SSThresh
	ce.LastLossRedMs = nowMs
	ce.RateBMs = math.Max((2.0*float64(pktB))/r, (ce.Cwnd*float64(pktB))/r)
}

// --- C4 Scavenger: True Proportional LEDBAT++ ---

// ApplyLedbatAck updates C4 Scavenger LEDBAT++ congestion control on ACK.
func ApplyLedbatAck(
	ce *SubflowCcState,
	sf SubflowRuntime,
	pe *PathStats,
	nowMs float64,
	pktB uint32,
	nC int,
	rwndCap float64,
	profile TrafficProfile,
) {
	if nowMs <= ce.LastLossTickMs {
		return
	}
	rttMs := sf.SRTTMs
	baseRTT := sf.MinRTTMs
	qd := math.Max(0.0, sf.LatestRTTMs-sf.MinRTTMs)
	jit := 0.5
	ecnNow := false
	dataBW := 0.0
	if pe != nil {
		rttMs = pe.SRTTMs
		if pe.MinRttWin.HasVal() {
			baseRTT = pe.MinRttWin.Value(sf.MinRTTMs)
		}
		qd = pe.QStandMs
		jit = pe.JitterMs
		ecnNow = pe.LastAckECN
		if pe.BWFromData {
			dataBW = pe.BWMaxFilter.MaxVal(0.0)
		}
	}
	rttMs = math.Max(2.0, rttMs)
	baseRTT = math.Max(2.0, baseRTT)
	bwForSer := 50.0
	if dataBW > 0.01 {
		bwForSer = dataBW
	}
	tPktL := PktSerMs(bwForSer, pktB)
	target := math.Min(profile.YieldTargetMs, math.Max(3.0*tPktL, math.Max(1.5*jit, 0.14*baseRTT)))
	cwndMax := math.Min(float64(sf.MaxCwnd), math.Max(16.0, 1.1*rwndCap))
	minRate := math.Max(1.0, (2.0*float64(pktB))/rttMs)

	if ce.LedbatNextSlowdownMs < 0.0 {
		ce.LedbatNextSlowdownMs = nowMs + 4500.0
	}
	if nowMs >= ce.LedbatNextSlowdownMs && nowMs >= ce.LedbatSlowdownUntilMs {
		ce.LedbatSavedSSThresh = math.Max(4.0, ce.Cwnd)
		ce.Cwnd = 2.0
		ce.LedbatSlowdownUntilMs = nowMs + 2.0*rttMs
		ce.LedbatRampStartMs = ce.LedbatSlowdownUntilMs
		ce.LedbatNextSlowdownMs = nowMs + 12000.0
		ce.RateBMs = minRate
		return
	}
	if nowMs < ce.LedbatSlowdownUntilMs {
		ce.Cwnd = 2.0
		ce.RateBMs = minRate
		return
	}
	if ce.LedbatSavedSSThresh > 0.0 && ce.Cwnd >= ce.LedbatSavedSSThresh {
		rampDur := math.Max(300.0, nowMs-ce.LedbatRampStartMs)
		ce.LedbatNextSlowdownMs = nowMs + 9.0*rampDur
		ce.LedbatSavedSSThresh = 0.0
	}

	if ecnNow && (nowMs-ce.LastECNRedMs) >= rttMs {
		ce.Cwnd = math.Max(2.0, ce.Cwnd*0.50)
		ce.SSThresh = ce.Cwnd
		ce.LastECNRedMs = nowMs
		ce.RateBMs = math.Max(minRate, (ce.Cwnd*float64(pktB))/rttMs)
		return
	}

	gain := math.Min(0.50, 1.0/math.Min(16.0, math.Max(2.0, math.Ceil(2.0*target/baseRTT))))
	cwndLim := float64(sf.Inflight+4) >= 0.70*ce.Cwnd || ce.Cwnd <= 12.0
	offTarget := (target - qd) / math.Max(1.0, target)
	if offTarget > 0.0 {
		if cwndLim {
			inSS := ce.Cwnd < math.Max(ce.SSThresh, ce.LedbatSavedSSThresh) && qd < 0.72*target
			if inSS {
				ce.Cwnd = math.Min(cwndMax, ce.Cwnd+(0.85*offTarget)/float64(nC))
			} else {
				if ce.Cwnd < ce.SSThresh {
					ce.SSThresh = ce.Cwnd
				}
				ce.Cwnd = math.Min(cwndMax, ce.Cwnd+(gain*offTarget/math.Max(ce.Cwnd, 1.0))/float64(nC))
			}
		}
	} else {
		if ce.Cwnd < ce.SSThresh {
			ce.SSThresh = ce.Cwnd
		}
		fDec := math.Min(2.0, 2.0*(-offTarget))
		decStep := math.Max(fDec/math.Max(ce.Cwnd, 1.0), 0.04*(-offTarget))
		ce.Cwnd = math.Max(2.0, ce.Cwnd-math.Min(0.25*ce.Cwnd, decStep))
	}
	ce.RateBMs = math.Max(minRate, (ce.Cwnd*float64(pktB))/rttMs)
}

// ApplyLedbatLoss halves C4 Scavenger cwnd once per RTT on packet loss.
func ApplyLedbatLoss(ce *SubflowCcState, pe *PathStats, nowMs, txMs float64, pktB uint32) {
	ce.LastLossTickMs = nowMs
	sentAfter := txMs < 0.0 || txMs > ce.LastLossRedMs
	rttMs := 40.0
	if pe != nil {
		rttMs = pe.SRTTMs
	}
	rttMs = math.Max(2.0, rttMs)
	if sentAfter && (nowMs-ce.LastLossRedMs) >= rttMs {
		ce.Cwnd = math.Max(2.0, ce.Cwnd*0.50)
		ce.SSThresh = ce.Cwnd
		ce.LastLossRedMs = nowMs
		ce.RateBMs = math.Max((2.0*float64(pktB))/rttMs, (ce.Cwnd*float64(pktB))/rttMs)
	}
}
