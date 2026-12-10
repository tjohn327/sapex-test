// SAPEX-v3 Real SCION v0.11 Prototype (Dispatcherless snet + sciond)
//
// Runs directly over real sciond path discovery, real scion-border-router
// forwarding, and real Linux kernel tc netem/tbf/fq_codel queues across
// isolated multi-AS Linux network namespaces.
//
// Modes:
//   -server : SCION receiver echoing real reverse-path SCION ACKs with rx_time_ns
//   -client : Multipath sender running sapex3 | sapex3-minrtt | olia-mp |
//             umcc-mp | single-path | static-ecmp in cc or cbr transport mode,
//             with configurable rwnd, lock-in tomography, and scmp policy
//             (off | advisory | naive) plus optional forged-SCMP injection.
package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"math"
	"math/rand"
	"net"
	"net/netip"
	"os"
	"runtime"
	"sort"
	"sync"
	"time"

	"github.com/scionproto/scion/pkg/addr"
	"github.com/scionproto/scion/pkg/daemon"
	"github.com/scionproto/scion/pkg/slayers/path/scion"
	"github.com/scionproto/scion/pkg/snet"
	"github.com/scionproto/scion/pkg/snet/path"
)

const (
	pktTypeData  byte = 1
	pktTypeAck   byte = 2
	pktTypeAudit byte = 3
	hdrLen            = 48
)

// Wire header (48 bytes):
// [0]     type (1=DATA, 2=ACK, 3=AUDIT)
// [1]     flags (bit 0 = isRetx, bit 1 = isAuditAck)
// [2:4]   pathIdx (uint16)
// [4:8]   streamSeq (uint32)
// [8:12]  pathSeq (uint32)
// [12:16] highestPathSeq (uint32)
// [16:20] rcvNxt (uint32)
// [20:28] txTimeNs (int64)
// [28:36] rxTimeNs (int64)
// [36:40] auditNonce (uint32)
// [40:44] payloadBytes (uint32)
// [44:48] reserved

func encodeHeader(buf []byte, ptype, flags byte, pathIdx uint16, streamSeq, pathSeq, hiPN, rcvNxt uint32, txNs, rxNs int64, nonce, payBytes uint32) {
	buf[0] = ptype
	buf[1] = flags
	binary.BigEndian.PutUint16(buf[2:4], pathIdx)
	binary.BigEndian.PutUint32(buf[4:8], streamSeq)
	binary.BigEndian.PutUint32(buf[8:12], pathSeq)
	binary.BigEndian.PutUint32(buf[12:16], hiPN)
	binary.BigEndian.PutUint32(buf[16:20], rcvNxt)
	binary.BigEndian.PutUint64(buf[20:28], uint64(txNs))
	binary.BigEndian.PutUint64(buf[28:36], uint64(rxNs))
	binary.BigEndian.PutUint32(buf[36:40], nonce)
	binary.BigEndian.PutUint32(buf[40:44], payBytes)
}

type wireHdr struct {
	ptype     byte
	flags     byte
	pathIdx   uint16
	streamSeq uint32
	pathSeq   uint32
	hiPN      uint32
	rcvNxt    uint32
	txNs      int64
	rxNs      int64
	nonce     uint32
	payBytes  uint32
}

func decodeHeader(buf []byte) (wireHdr, bool) {
	if len(buf) < hdrLen {
		return wireHdr{}, false
	}
	return wireHdr{
		ptype:     buf[0],
		flags:     buf[1],
		pathIdx:   binary.BigEndian.Uint16(buf[2:4]),
		streamSeq: binary.BigEndian.Uint32(buf[4:8]),
		pathSeq:   binary.BigEndian.Uint32(buf[8:12]),
		hiPN:      binary.BigEndian.Uint32(buf[12:16]),
		rcvNxt:    binary.BigEndian.Uint32(buf[16:20]),
		txNs:      int64(binary.BigEndian.Uint64(buf[20:28])),
		rxNs:      int64(binary.BigEndian.Uint64(buf[28:36])),
		nonce:     binary.BigEndian.Uint32(buf[36:40]),
		payBytes:  binary.BigEndian.Uint32(buf[40:44]),
	}, true
}

// ---------------------------------------------------------------------------
// SCION Path Metadata & Log-Det Hypergraph Curation
// ---------------------------------------------------------------------------

type ifEdge struct {
	ia string
	id uint64
}

type scionPathInfo struct {
	idx         int
	spath       snet.Path
	key         string
	edges       map[ifEdge]bool
	transitASes map[string]bool
	baseOwdMs   float64
}

func extractPathInfo(idx int, p snet.Path) *scionPathInfo {
	edges := make(map[ifEdge]bool)
	ases := make(map[string]bool)
	meta := p.Metadata()
	var hops []string
	if meta != nil {
		for _, iface := range meta.Interfaces {
			ia := iface.IA.String()
			edges[ifEdge{ia: ia, id: uint64(iface.ID)}] = true
			ases[ia] = true
			hops = append(hops, fmt.Sprintf("%s#%d", ia, iface.ID))
		}
	}
	// Remove source & destination ASes from transit AS set
	if meta != nil && len(meta.Interfaces) >= 2 {
		delete(ases, meta.Interfaces[0].IA.String())
		delete(ases, meta.Interfaces[len(meta.Interfaces)-1].IA.String())
	}
	return &scionPathInfo{
		idx:         idx,
		spath:       p,
		key:         fmt.Sprintf("%v", hops),
		edges:       edges,
		transitASes: ases,
		baseOwdMs:   20.0 + float64(idx)*5.0,
	}
}

func logDetSmallSPD(mat [][]float64) float64 {
	k := len(mat)
	if k == 0 {
		return 0
	}
	if k == 1 {
		return math.Log(math.Max(mat[0][0], 1e-12))
	}
	if k == 2 {
		d := mat[0][0]*mat[1][1] - mat[0][1]*mat[1][0]
		return math.Log(math.Max(d, 1e-12))
	}
	if k == 3 {
		a, b, c := mat[0][0], mat[0][1], mat[0][2]
		d, e, f := mat[1][0], mat[1][1], mat[1][2]
		g, h, i := mat[2][0], mat[2][1], mat[2][2]
		det := a*(e*i-f*h) - b*(d*i-f*g) + c*(d*h-e*g)
		return math.Log(math.Max(det, 1e-12))
	}
	L := make([][]float64, k)
	for i := range L {
		L[i] = make([]float64, k)
	}
	ld := 0.0
	for i := 0; i < k; i++ {
		for j := 0; j <= i; j++ {
			s := 0.0
			for m := 0; m < j; m++ {
				s += L[i][m] * L[j][m]
			}
			if i == j {
				v := mat[i][i] - s
				if v <= 1e-12 {
					return -27.6
				}
				L[i][j] = math.Sqrt(v)
				ld += 2.0 * math.Log(L[i][j])
			} else {
				L[i][j] = (mat[i][j] - s) / L[j][j]
			}
		}
	}
	return ld
}

func curateLogDet(cands []*scionPathInfo, kMax int, bridges map[ifEdge]bool) []*scionPathInfo {
	if len(cands) <= kMax {
		out := make([]*scionPathInfo, len(cands))
		copy(out, cands)
		sort.Slice(out, func(i, j int) bool { return out[i].baseOwdMs < out[j].baseOwdMs })
		return out
	}
	// Anchor on lowest base OWD
	sorted := make([]*scionPathInfo, len(cands))
	copy(sorted, cands)
	sort.Slice(sorted, func(i, j int) bool { return sorted[i].baseOwdMs < sorted[j].baseOwdMs })
	minD0 := math.Max(sorted[0].baseOwdMs, 1.0)
	first := sorted[0]
	rem := sorted[1:]

	type featMap map[string]float64
	feats := make(map[int]featMap)
	phi := make(map[int]float64)
	for _, p := range sorted {
		rho0 := math.Max(0, (p.baseOwdMs-minD0)/minD0)
		phi[p.idx] = 1.0 / (1.0 + 1.2*rho0)
		fm := make(featMap)
		nb := 0
		for e := range p.edges {
			if !bridges[e] {
				nb++
			}
		}
		if nb < 1 {
			nb = 1
		}
		wif := 1.0 / math.Sqrt(float64(nb))
		for e := range p.edges {
			if !bridges[e] {
				fm[fmt.Sprintf("if:%s#%d", e.ia, e.id)] = wif
			}
		}
		if len(p.transitASes) > 0 {
			was := 0.5 / math.Sqrt(float64(len(p.transitASes)))
			for a := range p.transitASes {
				fm["as:"+a] = was
			}
		}
		feats[p.idx] = fm
	}
	dot := func(a, b featMap) float64 {
		s := 0.0
		for k, v := range a {
			if bv, ok := b[k]; ok {
				s += v * bv
			}
		}
		return s
	}
	score := func(set []*scionPathInfo) float64 {
		n := len(set)
		G := make([][]float64, n)
		for i := 0; i < n; i++ {
			G[i] = make([]float64, n)
			for j := 0; j < n; j++ {
				v := math.Sqrt(phi[set[i].idx]*phi[set[j].idx]) * dot(feats[set[i].idx], feats[set[j].idx])
				if i == j {
					v += 0.25
				}
				G[i][j] = v
			}
		}
		return logDetSmallSPD(G)
	}

	selected := []*scionPathInfo{first}
	used := map[int]bool{first.idx: true}
	for len(selected) < kMax {
		bestIdx := -1
		bestVal := -1e18
		for _, p := range rem {
			if used[p.idx] {
				continue
			}
			v := score(append(append([]*scionPathInfo{}, selected...), p))
			if v > bestVal {
				bestVal = v
				bestIdx = p.idx
			}
		}
		if bestIdx < 0 {
			break
		}
		for _, p := range rem {
			if p.idx == bestIdx {
				selected = append(selected, p)
				used[p.idx] = true
				break
			}
		}
	}
	return selected
}

// ---------------------------------------------------------------------------
// Hadamard Lock-In Tomography
// ---------------------------------------------------------------------------

func hadamard(n int) [][]int {
	if n == 1 {
		return [][]int{{1}}
	}
	h := hadamard(n / 2)
	out := make([][]int, n)
	for i := 0; i < n/2; i++ {
		out[i] = append(append([]int{}, h[i]...), h[i]...)
		neg := make([]int, len(h[i]))
		for j, v := range h[i] {
			neg[j] = -v
		}
		out[i+n/2] = append(append([]int{}, h[i]...), neg...)
	}
	return out
}

func linearDetrend(v []float64) []float64 {
	L := len(v)
	if L < 3 {
		return v
	}
	mx := 0.5 * float64(L-1)
	my := 0.0
	for _, x := range v {
		my += x
	}
	my /= float64(L)
	num, den := 0.0, 0.0
	for i, x := range v {
		dx := float64(i) - mx
		num += dx * (x - my)
		den += dx * dx
	}
	slope := 0.0
	if den > 1e-12 {
		slope = num / den
	}
	out := make([]float64, L)
	for i, x := range v {
		out[i] = x - (my + slope*(float64(i)-mx))
	}
	return out
}

type tomoSample struct {
	txMs float64
	qMs  float64
}

type lockInTomo struct {
	L            int
	H            [][]int
	eps          float64
	zThresh      float64
	active       bool
	epochStartMs float64
	lastEndMs    float64
	chipMs       float64
	paths        []int
	codes        map[int][]int
	unused       [][]int
	zHist        map[[2]int][]float64
	coupledPairs map[[2]int]float64 // expiryMs
	coupledCount int
	sblDetected  int
}

func newLockInTomo(L int, eps, zThresh float64) *lockInTomo {
	return &lockInTomo{
		L:            L,
		H:            hadamard(L),
		eps:          eps,
		zThresh:      zThresh,
		lastEndMs:    -1e9,
		codes:        make(map[int][]int),
		zHist:        make(map[[2]int][]float64),
		coupledPairs: make(map[[2]int]float64),
	}
}

func (lt *lockInTomo) maybeStart(nowMs float64, activeIDs []int, maxOwd float64) {
	if lt.active || len(activeIDs) < 2 || (nowMs-lt.lastEndMs) < lt.chipMs {
		return
	}
	lt.chipMs = math.Max(60.0, math.Min(120.0, math.Round(maxOwd*1.4)))
	lt.epochStartMs = nowMs
	lt.paths = append([]int{}, activeIDs...)
	perm := rand.Perm(lt.L)
	lt.codes = make(map[int][]int)
	for idx, pid := range lt.paths {
		if idx+1 >= lt.L {
			break
		}
		row := lt.H[idx+1]
		sgn := 1
		if rand.Intn(2) == 0 {
			sgn = -1
		}
		c := make([]int, lt.L)
		for n := 0; n < lt.L; n++ {
			c[n] = sgn * row[perm[n]]
		}
		lt.codes[pid] = c
	}
	lt.unused = nil
	for r := len(lt.paths) + 1; r < lt.L; r++ {
		row := lt.H[r]
		c := make([]int, lt.L)
		for n := 0; n < lt.L; n++ {
			c[n] = row[perm[n]]
		}
		lt.unused = append(lt.unused, c)
	}
	lt.active = true
}

func (lt *lockInTomo) modFactor(pid int, nowMs float64) float64 {
	if !lt.active {
		return 1.0
	}
	c, ok := lt.codes[pid]
	if !ok {
		return 1.0
	}
	el := nowMs - lt.epochStartMs
	if el < 0 {
		return 1.0
	}
	idx := int(el / lt.chipMs)
	if idx >= lt.L {
		return 1.0
	}
	return 1.0 + lt.eps*float64(c[idx])
}

func (lt *lockInTomo) maybeFinish(nowMs float64, maxRtt float64, samplesByPath map[int][]tomoSample, pInfos map[int]*scionPathInfo, bridges map[ifEdge]bool) {
	if !lt.active {
		return
	}
	endMs := lt.epochStartMs + float64(lt.L)*lt.chipMs
	if nowMs < endMs+math.Min(maxRtt*1.2, 220.0) {
		return
	}
	L := lt.L
	t0 := lt.epochStartMs
	chip := lt.chipMs
	lags := []float64{-0.35 * chip, 0.0, 0.35 * chip}

	extract := func(samps []tomoSample, lag float64) ([]float64, int) {
		sec := make([][]float64, L)
		all := make([][]float64, L)
		tEnd := t0 + float64(L)*chip
		for _, s := range samps {
			ta := s.txMs - lag
			if ta < t0 || ta >= tEnd {
				continue
			}
			rel := ta - t0
			n := int(rel / chip)
			if n >= 0 && n < L {
				if rel-float64(n)*chip >= 0.5*chip {
					sec[n] = append(sec[n], s.qMs)
				}
				all[n] = append(all[n], s.qMs)
			}
		}
		out := make([]float64, L)
		valid := 0
		for n := 0; n < L; n++ {
			arr := sec[n]
			if len(arr) == 0 {
				arr = all[n]
			}
			if len(arr) > 0 {
				sum := 0.0
				for _, x := range arr {
					sum += x
				}
				out[n] = sum / float64(len(arr))
				valid++
			} else if n > 0 {
				out[n] = out[n-1]
			}
		}
		return linearDetrend(out), valid
	}

	sigs := make(map[int][][]float64)
	sigmas := make(map[int]float64)
	for _, pi := range lt.paths {
		samps := samplesByPath[pi]
		if len(samps) < L {
			continue
		}
		var vecs [][]float64
		maxV := 0
		for _, lg := range lags {
			v, cnt := extract(samps, lg)
			vecs = append(vecs, v)
			if cnt > maxV {
				maxV = cnt
			}
		}
		if maxV < L/2 {
			continue
		}
		sigs[pi] = vecs
		sumSq := 0.0
		for _, u := range lt.unused {
			bestAbs := 0.0
			for _, vec := range vecs {
				dot := 0.0
				for n := 0; n < L; n++ {
					dot += vec[n] * float64(u[n])
				}
				if a := math.Abs(dot / float64(L)); a > bestAbs {
					bestAbs = a
				}
			}
			sumSq += bestAbs * bestAbs
		}
		rms := 0.5
		if len(lt.unused) > 0 {
			rms = math.Sqrt(sumSq / float64(len(lt.unused)))
		}
		sigmas[pi] = math.Max(rms, 0.25)
	}

	zDir := make(map[[2]int]float64)
	for _, pi := range lt.paths {
		vecs, ok := sigs[pi]
		if !ok {
			continue
		}
		for _, pj := range lt.paths {
			code := lt.codes[pj]
			bestMag := -1.0
			bestSgn := 0.0
			for _, vec := range vecs {
				dot := 0.0
				for n := 0; n < L; n++ {
					dot += vec[n] * float64(code[n])
				}
				val := dot / float64(L)
				if math.Abs(val) > bestMag {
					bestMag = math.Abs(val)
					bestSgn = val
				}
			}
			zDir[[2]int{pi, pj}] = bestSgn / sigmas[pi]
		}
	}

	for i := 0; i < len(lt.paths); i++ {
		for j := i + 1; j < len(lt.paths); j++ {
			pi, pj := lt.paths[i], lt.paths[j]
			zij, zji := zDir[[2]int{pi, pj}], zDir[[2]int{pj, pi}]
			kij, kji := [2]int{pi, pj}, [2]int{pj, pi}
			lt.zHist[kij] = append(lt.zHist[kij], zij)
			lt.zHist[kji] = append(lt.zHist[kji], zji)
			if len(lt.zHist[kij]) > 4 {
				lt.zHist[kij] = lt.zHist[kij][1:]
				lt.zHist[kji] = lt.zHist[kji][1:]
			}
			nEp := float64(len(lt.zHist[kij]))
			sij, sji := 0.0, 0.0
			for _, v := range lt.zHist[kij] {
				sij += v
			}
			for _, v := range lt.zHist[kji] {
				sji += v
			}
			zmij := sij / math.Sqrt(nEp)
			zmji := sji / math.Sqrt(nEp)
			zBiNow := math.Min(zij, zji)
			zBiMeta := math.Min(zmij, zmji)
			zJoint := (zmij + zmji) / math.Sqrt(2.0)
			if zBiNow >= lt.zThresh || zBiMeta >= lt.zThresh || (nEp >= 2 && zBiMeta >= 0.72*lt.zThresh && zJoint >= 1.55*lt.zThresh) {
				// Check avoidable inter-AS intersection
				avoid := 0
				for e := range pInfos[pi].edges {
					if pInfos[pj].edges[e] && !bridges[e] {
						avoid++
					}
				}
				if avoid > 0 {
					lt.sblDetected++
				} else {
					pair := [2]int{pi, pj}
					if pi > pj {
						pair = [2]int{pj, pi}
					}
					if _, existed := lt.coupledPairs[pair]; !existed {
						lt.coupledCount++
					}
					lt.coupledPairs[pair] = nowMs + 12000.0
				}
			}
		}
	}
	lt.active = false
	lt.lastEndMs = nowMs
}

// ---------------------------------------------------------------------------
// Per-Path Subflow State
// ---------------------------------------------------------------------------

type inflightMeta struct {
	txMs      float64
	streamSeq uint32
	isAudit   bool
	nonce     uint32
}

type subflowState struct {
	info            *scionPathInfo
	cwnd            float64
	ssthresh        float64
	cwndCap         float64 // 0 means uncapped
	inflight        map[uint32]inflightMeta
	nextPN          uint32
	srttMs          float64
	rttvarMs        float64
	minRttMs        float64
	relOwdMs        float64
	minRelOwdMs     float64
	hasRelOwd       bool
	fwdQueueMs      float64
	ewmaLoss        float64
	lastAckMs       float64
	lastLossMs      float64
	lastRedMs       float64
	consecPTOs      int
	nextSendMs      float64
	bytesSinceLoss  int64
	prevBytesLoss   int64
	ackedCount      int64
	lostCount       int64
	sentBytes       int64
	deliveryRateBms float64
	ackWinTimes     []float64
	ackWinBytes     []int64
	ackWinSum       int64
	tomoSamples     []tomoSample
	quarantineUntil float64
	flapCount       int
	lastFailMs      float64
	suspect         bool
	spoofStrikes    int
	spoofCooldown   float64
	cbrRateMbps     float64
}

func newSubflow(info *scionPathInfo) *subflowState {
	baseRtt := 2.0 * info.baseOwdMs
	return &subflowState{
		info:            info,
		cwnd:            10.0,
		ssthresh:        1000.0,
		inflight:        make(map[uint32]inflightMeta),
		srttMs:          baseRtt,
		rttvarMs:        baseRtt * 0.25,
		minRttMs:        baseRtt,
		lastAckMs:       0,
		lastLossMs:      -1e9,
		lastRedMs:       -1e9,
		lastFailMs:      -1e9,
		deliveryRateBms: 2000.0,
	}
}

func (sf *subflowState) ptoMs() float64 {
	return math.Max(45.0, sf.srttMs+math.Max(4.0*sf.rttvarMs, 12.0)+20.0)
}

func (sf *subflowState) effCwnd(mod float64) float64 {
	w := sf.cwnd
	if sf.cwndCap > 0 {
		if w > sf.cwndCap {
			w = sf.cwndCap
		}
	} else {
		w *= mod
	}
	if w < 2.0 {
		w = 2.0
	}
	return w
}

func (sf *subflowState) onAck(nowMs, rttMs, relOwdMs float64, pktBytes int64, oliaPeers []*subflowState) {
	sf.ackedCount++
	sf.bytesSinceLoss += pktBytes
	sf.lastAckMs = nowMs
	sf.consecPTOs = 0
	sf.ewmaLoss *= 0.90

	if sf.ackedCount == 1 {
		sf.srttMs = rttMs
		sf.rttvarMs = rttMs * 0.25
		sf.minRttMs = rttMs
		sf.info.baseOwdMs = math.Max(1.0, rttMs*0.5)
	} else {
		sf.rttvarMs = 0.75*sf.rttvarMs + 0.25*math.Abs(sf.srttMs-rttMs)
		sf.srttMs = 0.875*sf.srttMs + 0.125*rttMs
		if rttMs < sf.minRttMs {
			sf.minRttMs = rttMs
			sf.info.baseOwdMs = math.Max(1.0, rttMs*0.5)
		}
	}

	if !sf.hasRelOwd {
		sf.hasRelOwd = true
		sf.minRelOwdMs = relOwdMs
		sf.relOwdMs = relOwdMs
	} else {
		if relOwdMs < sf.minRelOwdMs {
			sf.minRelOwdMs = relOwdMs
		}
		sf.relOwdMs = 0.8*sf.relOwdMs + 0.2*relOwdMs
	}
	sf.fwdQueueMs = math.Max(0, sf.relOwdMs-sf.minRelOwdMs)

	// Windowed delivery rate (bytes/ms)
	sf.ackWinTimes = append(sf.ackWinTimes, nowMs)
	sf.ackWinBytes = append(sf.ackWinBytes, pktBytes)
	sf.ackWinSum += pktBytes
	winMs := math.Max(2.0*sf.minRttMs, 200.0)
	for len(sf.ackWinTimes) > 1 && sf.ackWinTimes[0] < nowMs-winMs {
		sf.ackWinSum -= sf.ackWinBytes[0]
		sf.ackWinTimes = sf.ackWinTimes[1:]
		sf.ackWinBytes = sf.ackWinBytes[1:]
	}
	if len(sf.ackWinTimes) >= 4 {
		span := math.Max(5.0, nowMs-sf.ackWinTimes[0])
		inst := float64(sf.ackWinSum) / span
		sf.deliveryRateBms = 0.7*sf.deliveryRateBms + 0.3*inst
	}

	if sf.cwnd < sf.ssthresh {
		sf.cwnd = math.Min(1500.0, sf.cwnd+1.0)
		return
	}
	delta := 1.0 / math.Max(sf.cwnd, 1.0)
	if len(oliaPeers) > 1 {
		denom := 0.0
		maxW := 0.0
		maxScore := 0.0
		for _, p := range oliaPeers {
			rs := math.Max(p.srttMs/1000.0, 0.001)
			denom += p.cwnd / rs
			if p.cwnd > maxW {
				maxW = p.cwnd
			}
			lr := float64(p.bytesSinceLoss)
			if float64(p.prevBytesLoss) > lr {
				lr = float64(p.prevBytesLoss)
			}
			if lr < 1300 {
				lr = 1300
			}
			if sc := lr / (rs * rs); sc > maxScore {
				maxScore = sc
			}
		}
		rs := math.Max(sf.srttMs/1000.0, 0.001)
		baseTerm := (sf.cwnd / (rs * rs)) / math.Max(denom*denom, 1e-9)
		nM, nW := 0, 0
		isM, isW := false, false
		for _, p := range oliaPeers {
			pm := p.cwnd >= maxW-1e-6
			if pm {
				nM++
				if p == sf {
					isM = true
				}
			}
			lr := float64(p.bytesSinceLoss)
			if float64(p.prevBytesLoss) > lr {
				lr = float64(p.prevBytesLoss)
			}
			if lr < 1300 {
				lr = 1300
			}
			prs := math.Max(p.srttMs/1000.0, 0.001)
			pb := (lr / (prs * prs)) >= maxScore*0.999
			if pb && !pm {
				nW++
				if p == sf {
					isW = true
				}
			}
		}
		alpha := 0.0
		if nW > 0 {
			if isW {
				alpha = (1.0 / float64(len(oliaPeers))) / float64(nW)
			} else if isM && nM > 0 {
				alpha = -(1.0 / float64(len(oliaPeers))) / float64(nM)
			}
		}
		delta = baseTerm + alpha/math.Max(sf.cwnd, 1.0)
	}
	sf.cwnd = math.Min(1500.0, math.Max(2.0, sf.cwnd+delta))
}

func (sf *subflowState) onLoss(nowMs float64) {
	sf.lostCount++
	sf.lastLossMs = nowMs
	sf.ewmaLoss = 0.90*sf.ewmaLoss + 0.10
	if nowMs-sf.lastRedMs >= math.Max(sf.srttMs, 10.0) {
		sf.ssthresh = math.Max(2.0, sf.cwnd*0.5)
		sf.cwnd = sf.ssthresh
		sf.lastRedMs = nowMs
		sf.prevBytesLoss = sf.bytesSinceLoss
		sf.bytesSinceLoss = 0
	}
}

// Exact O(K log K) Slew-Bounded Kirchhoff Water-Filling step
func waterfillStep(rates, pots, conds, floors map[int]float64, targetR, bSlew float64) (map[int]float64, float64) {
	type bp struct {
		vp  float64
		pid int
	}
	var bps []bp
	floorSum := 0.0
	for pid := range rates {
		g := math.Max(conds[pid], 1e-6)
		bps = append(bps, bp{vp: pots[pid] + (floors[pid]-rates[pid])/g, pid: pid})
		floorSum += floors[pid]
	}
	sort.Slice(bps, func(i, j int) bool { return bps[i].vp < bps[j].vp })
	sumG, sumGE, remF := 0.0, 0.0, floorSum
	vStar := bps[len(bps)-1].vp
	for i, b := range bps {
		g := math.Max(conds[b.pid], 1e-6)
		sumG += g
		sumGE += g*pots[b.pid] - rates[b.pid]
		remF -= floors[b.pid]
		vc := (targetR - remF + sumGE) / sumG
		nxt := math.Inf(1)
		if i+1 < len(bps) {
			nxt = bps[i+1].vp
		}
		if vc <= nxt+1e-12 {
			vStar = math.Max(vc, b.vp)
			break
		}
	}
	wf := make(map[int]float64)
	tot := 0.0
	for pid := range rates {
		g := math.Max(conds[pid], 1e-6)
		r := math.Max(floors[pid], rates[pid]+g*(vStar-pots[pid]))
		wf[pid] = r
		tot += r
	}
	if tot > 0 {
		for pid := range wf {
			wf[pid] *= targetR / tot
		}
	}
	// Adaptive TV slew cap
	tv := 0.0
	for pid := range rates {
		tv += math.Abs(wf[pid] - rates[pid])
	}
	tv = 0.5 * tv / math.Max(targetR, 1e-9)
	gamma := 1.0
	if tv > bSlew && tv > 1e-12 {
		gamma = bSlew / tv
	}
	out := make(map[int]float64)
	for pid := range rates {
		out[pid] = rates[pid] + gamma*(wf[pid]-rates[pid])
	}
	return out, vStar
}

// ---------------------------------------------------------------------------
// SCMP Handler (captures real SCION SCMP ExternalInterfaceDown)
// ---------------------------------------------------------------------------

type scmpAlert struct {
	ia   string
	ifid uint64
}

type testSCMPHandler struct {
	ch chan scmpAlert
}

func (h *testSCMPHandler) Handle(pkt *snet.Packet) error {
	if h.ch == nil {
		return nil
	}
	if scmp, ok := pkt.Payload.(snet.SCMPExternalInterfaceDown); ok {
		select {
		case h.ch <- scmpAlert{ia: scmp.IA.String(), ifid: scmp.Interface}:
		default:
		}
	}
	return nil
}

// ---------------------------------------------------------------------------
// Server Mode: Real SCION Receiver with In-Order Reassembly & Reverse ACKs
// ---------------------------------------------------------------------------

func runServer(localAddrStr, sciondAddr string, pktSize int) {
	ctx := context.Background()
	sd, err := daemon.NewService(sciondAddr).Connect(ctx)
	if err != nil {
		panic(fmt.Errorf("sciond connect: %w", err))
	}
	defer sd.Close()
	localIA, err := sd.LocalIA(ctx)
	if err != nil {
		panic(err)
	}
	ludp, err := net.ResolveUDPAddr("udp4", localAddrStr)
	if err != nil {
		panic(err)
	}
	rawConn, err := net.ListenUDP("udp4", ludp)
	if err != nil {
		panic(err)
	}
	_ = rawConn.SetReadBuffer(8 * 1024 * 1024)
	_ = rawConn.SetWriteBuffer(8 * 1024 * 1024)
	pconn := &snet.SCIONPacketConn{Conn: rawConn, SCMPHandler: &testSCMPHandler{}}

	type flowRx struct {
		hiPN   map[uint16]uint32
		seen   map[uint32]bool
		rcvNxt uint32
	}
	flows := make(map[string]*flowRx)
	replyPather := snet.DefaultReplyPather{}
	ackBuf := make([]byte, hdrLen)

	fmt.Fprintf(os.Stderr, "SAPEX SCION server listening on %s,%s\n", localIA, localAddrStr)
	for {
		var pkt snet.Packet
		var ov net.UDPAddr
		if err := pconn.ReadFrom(&pkt, &ov); err != nil {
			continue
		}
		udpPay, ok := pkt.Payload.(snet.UDPPayload)
		if !ok {
			continue
		}
		h, ok := decodeHeader(udpPay.Payload)
		if !ok {
			continue
		}
		rxNs := time.Now().UnixNano()
		fk := fmt.Sprintf("%s:%d", pkt.Source.IA, udpPay.SrcPort)
		fr, exists := flows[fk]
		if !exists {
			fr = &flowRx{hiPN: make(map[uint16]uint32), seen: make(map[uint32]bool)}
			flows[fk] = fr
		}
		var flags byte
		if h.ptype == pktTypeAudit {
			flags = 2
		} else {
			if h.pathSeq > fr.hiPN[h.pathIdx] || fr.hiPN[h.pathIdx] == 0 {
				fr.hiPN[h.pathIdx] = h.pathSeq
			}
			fr.seen[h.streamSeq] = true
			for fr.seen[fr.rcvNxt] {
				delete(fr.seen, fr.rcvNxt)
				fr.rcvNxt++
			}
		}
		rawP, ok := pkt.Path.(snet.RawPath)
		if !ok {
			continue
		}
		rpath, err := replyPather.ReplyPath(rawP)
		if err != nil {
			continue
		}
		encodeHeader(ackBuf, pktTypeAck, flags, h.pathIdx, h.streamSeq, h.pathSeq, fr.hiPN[h.pathIdx], fr.rcvNxt, h.txNs, rxNs, h.nonce, h.payBytes)
		ackPkt := snet.Packet{
			PacketInfo: snet.PacketInfo{
				Destination: pkt.Source,
				Source:      pkt.Destination,
				Path:        rpath,
				Payload: snet.UDPPayload{
					SrcPort: udpPay.DstPort,
					DstPort: udpPay.SrcPort,
					Payload: append([]byte{}, ackBuf...),
				},
			},
		}
		_ = pconn.WriteTo(&ackPkt, &ov)
	}
}

// ---------------------------------------------------------------------------
// Client Mode: Real SCION Multipath Sender & Metrics Reporter
// ---------------------------------------------------------------------------

type runReport struct {
	Algo           string             `json:"algo"`
	Mode           string             `json:"mode"`
	ScmpPolicy     string             `json:"scmp_policy"`
	NumPaths       int                `json:"num_paths"`
	ActivePaths    int                `json:"active_paths"`
	Completed      bool               `json:"completed"`
	FctMs          float64            `json:"fct_ms"`
	GoodputMbps    float64            `json:"goodput_mbps"`
	SentPackets    int64              `json:"sent_packets"`
	AckedPackets   int64              `json:"acked_packets"`
	LostPackets    int64              `json:"lost_packets"`
	LossPct        float64            `json:"loss_pct"`
	AvgRttMs       float64            `json:"avg_rtt_ms"`
	AppP95Ms       float64            `json:"app_p95_ms"`
	ReordPct       float64            `json:"reord_pct"`
	ReorderDepth95 int                `json:"reorder_depth_p95"`
	RwndStallMs    float64            `json:"rwnd_stall_ms"`
	PathSharesPct  map[string]float64 `json:"path_shares_pct"`
	CoupledDet     int                `json:"coupled_detections"`
	SblDet         int                `json:"sbl_detections"`
	SpoofsRej      int                `json:"spoofs_rejected"`
	CausalFailover int                `json:"causal_failovers"`
	DecisionAvgUs  float64            `json:"decision_avg_us"`
	DecisionP99Us  float64            `json:"decision_p99_us"`
}

func runClient(
	localAddrStr, remoteStr, sciondAddr, algo, mode, scmpPolicy string,
	numPkts, pktSize, rwndPkts, kMax int,
	cbrMbps, durationSec float64,
	spoofAtSec float64,
) {
	rand.Seed(time.Now().UnixNano())
	ctx := context.Background()
	sd, err := daemon.NewService(sciondAddr).Connect(ctx)
	if err != nil {
		panic(fmt.Errorf("sciond connect: %w", err))
	}
	defer sd.Close()
	localIA, err := sd.LocalIA(ctx)
	if err != nil {
		panic(err)
	}
	remote, err := snet.ParseUDPAddr(remoteStr)
	if err != nil {
		panic(err)
	}
	spaths, err := sd.Paths(ctx, remote.IA, localIA, daemon.PathReqFlags{Refresh: true})
	if err != nil || len(spaths) == 0 {
		panic(fmt.Errorf("no SCION paths to %s: %v", remote.IA, err))
	}

	ludp, err := net.ResolveUDPAddr("udp4", localAddrStr)
	if err != nil {
		panic(err)
	}
	rawConn, err := net.ListenUDP("udp4", ludp)
	if err != nil {
		panic(err)
	}
	_ = rawConn.SetReadBuffer(8 * 1024 * 1024)
	_ = rawConn.SetWriteBuffer(8 * 1024 * 1024)
	scmpCh := make(chan scmpAlert, 64)
	pconn := &snet.SCIONPacketConn{Conn: rawConn, SCMPHandler: &testSCMPHandler{ch: scmpCh}}
	localPort := uint16(rawConn.LocalAddr().(*net.UDPAddr).Port)
	localIP, _ := netip.ParseAddr(ludp.IP.String())
	dstIP, _ := netip.ParseAddr(remote.Host.IP.String())

	// Extract SCION interface metadata & universal bridges E_bridge
	var allInfos []*scionPathInfo
	infoMap := make(map[int]*scionPathInfo)
	for i, sp := range spaths {
		inf := extractPathInfo(i, sp)
		allInfos = append(allInfos, inf)
		infoMap[i] = inf
	}
	bridges := make(map[ifEdge]bool)
	if len(allInfos) >= 2 {
		for e := range allInfos[0].edges {
			inAll := true
			for _, p := range allInfos[1:] {
				if !p.edges[e] {
					inAll = false
					break
				}
			}
			if inAll {
				bridges[e] = true
			}
		}
	}

	// Quick initial 1-packet RTT probe on every discovered path to seed real propagation OWD
	sendRaw := func(sp snet.Path, payload []byte) error {
		pkt := snet.Packet{
			PacketInfo: snet.PacketInfo{
				Destination: snet.SCIONAddress{IA: remote.IA, Host: addr.HostIP(dstIP)},
				Source:      snet.SCIONAddress{IA: localIA, Host: addr.HostIP(localIP)},
				Path:        sp.Dataplane(),
				Payload: snet.UDPPayload{
					SrcPort: localPort,
					DstPort: uint16(remote.Host.Port),
					Payload: payload,
				},
			},
		}
		return pconn.WriteTo(&pkt, sp.UnderlayNextHop())
	}

	_ = scion.Decoded{}
	_ = path.SCION{}

	// Probe each path once to measure true baseline RTT over the real Linux tc links
	probeBuf := make([]byte, hdrLen)
	for _, inf := range allInfos {
		t0 := time.Now().UnixNano()
		encodeHeader(probeBuf, pktTypeAudit, 0, uint16(inf.idx), 0, 0, 0, 0, t0, 0, uint32(inf.idx+1), 0)
		_ = sendRaw(inf.spath, append([]byte{}, probeBuf...))
	}
	_ = rawConn.SetReadDeadline(time.Now().Add(350 * time.Millisecond))
	for got := 0; got < len(allInfos); {
		var pkt snet.Packet
		var ov net.UDPAddr
		if err := pconn.ReadFrom(&pkt, &ov); err != nil {
			break
		}
		if up, ok := pkt.Payload.(snet.UDPPayload); ok {
			if h, ok := decodeHeader(up.Payload); ok {
				rttMs := float64(time.Now().UnixNano()-h.txNs) / 1e6
				if inf, ok := infoMap[int(h.pathIdx)]; ok && rttMs > 0 {
					inf.baseOwdMs = rttMs * 0.5
					got++
				}
			}
		}
	}
	_ = rawConn.SetReadDeadline(time.Time{})

	// Select active working set
	var activeInfos []*scionPathInfo
	if algo == "single-path" {
		activeInfos = curateLogDet(allInfos, 1, bridges)
	} else {
		activeInfos = curateLogDet(allInfos, kMax, bridges)
	}

	sfs := make(map[int]*subflowState)
	var activeIDs []int
	for _, inf := range activeInfos {
		sfs[inf.idx] = newSubflow(inf)
		activeIDs = append(activeIDs, inf.idx)
	}
	// Seed CBR water-filling rates: start on shortest path(s)
	minD0 := activeInfos[0].baseOwdMs
	for _, inf := range activeInfos {
		if inf.baseOwdMs < minD0 {
			minD0 = inf.baseOwdMs
		}
	}
	for _, id := range activeIDs {
		if algo == "static-ecmp" || sfs[id].info.baseOwdMs <= minD0+5.0 {
			sfs[id].cbrRateMbps = cbrMbps / float64(len(activeIDs))
		} else {
			sfs[id].cbrRateMbps = cbrMbps * 0.003
		}
	}
	if algo == "sapex3" || algo == "sapex3-minrtt" {
		var near []int
		for _, id := range activeIDs {
			if sfs[id].info.baseOwdMs <= minD0+5.0 {
				near = append(near, id)
			}
		}
		remR := cbrMbps * (1.0 - 0.003*float64(len(activeIDs)-len(near)))
		for _, id := range activeIDs {
			if sfs[id].info.baseOwdMs <= minD0+5.0 {
				sfs[id].cbrRateMbps = remR / float64(len(near))
			} else {
				sfs[id].cbrRateMbps = cbrMbps * 0.003
			}
		}
	}

	tomo := newLockInTomo(16, 0.15, 1.85)
	useDeskew := (algo == "sapex3")
	useLockIn := (algo == "sapex3" || algo == "sapex3-minrtt")
	useOliaAll := (algo == "olia-mp")
	useUmccNaive := (algo == "umcc-mp")

	var mu sync.Mutex
	startTime := time.Now()
	nowMs := func() float64 { return float64(time.Since(startTime).Nanoseconds()) / 1e6 }

	// Sequence & reassembly tracking (sender-side causal view + metrics)
	delivered := make(map[uint32]bool)
	seqCreation := make(map[uint32]float64)
	oooBuf := make(map[uint32]float64)
	var rcvNxt uint32
	var senderRcvNxt uint32
	var headSeq uint32
	sentAhead := make(map[uint32]bool)
	var retxQ []uint32
	retxSet := make(map[uint32]bool)
	var maxSeqSeen uint32
	hasMaxSeq := false
	var reorderedCnt int64
	var rttSum float64
	var rttCnt int64
	var appLats []float64
	var reorderDepths []int
	var rwndStallMs float64
	var sentPkts, ackedPkts, lostPkts int64
	var spoofsRej, causalFailovers int
	var decTimesUs []float64
	var auditNonce uint32 = 100
	auditMap := make(map[uint32]int) // nonce -> pathIdx

	doneCh := make(chan struct{})

	// Optional forged unauthenticated SCMP injector (for spoof-attack test!)
	if spoofAtSec > 0 && len(activeIDs) > 0 {
		go func() {
			firstP := sfs[activeIDs[0]].info
			var targetEdge ifEdge
			for e := range firstP.edges {
				if !bridges[e] {
					targetEdge = e
					break
				}
			}
			for t := spoofAtSec; t < durationSec-1.0; t += 0.5 {
				select {
				case <-doneCh:
					return
				case <-time.After(time.Duration(t*1000)*time.Millisecond - time.Since(startTime)):
					scmpCh <- scmpAlert{ia: targetEdge.ia, ifid: targetEdge.id}
				}
			}
		}()
	}

	// ACK + SCMP receiver goroutine
	go func() {
		for {
			select {
			case <-doneCh:
				return
			default:
			}
			_ = rawConn.SetReadDeadline(time.Now().Add(20 * time.Millisecond))
			var pkt snet.Packet
			var ov net.UDPAddr
			if err := pconn.ReadFrom(&pkt, &ov); err != nil {
				continue
			}
			up, ok := pkt.Payload.(snet.UDPPayload)
			if !ok {
				continue
			}
			h, ok := decodeHeader(up.Payload)
			if !ok || h.ptype != pktTypeAck {
				continue
			}
			tNow := nowMs()
			rttMs := float64(time.Now().UnixNano()-h.txNs) / 1e6
			if rttMs < 0.5 {
				rttMs = 0.5
			}
			relOwdMs := float64(h.rxNs-h.txNs) / 1e6

			mu.Lock()
			pid := int(h.pathIdx)
			sf, exists := sfs[pid]
			if !exists {
				mu.Unlock()
				continue
			}
			if h.rcvNxt > senderRcvNxt {
				senderRcvNxt = h.rcvNxt
			}
			if (h.flags & 2) != 0 {
				// Audit probe ACK -> spoofed SCMP proven!
				if apid, ok := auditMap[h.nonce]; ok {
					delete(auditMap, h.nonce)
					if asf := sfs[apid]; asf != nil && asf.suspect {
						asf.suspect = false
						asf.spoofStrikes++
						asf.spoofCooldown = tNow + 60000.0
						spoofsRej++
					}
				}
				mu.Unlock()
				continue
			}

			meta, inFl := sf.inflight[h.pathSeq]
			if inFl {
				delete(sf.inflight, h.pathSeq)
			}
			ackedPkts++
			rttSum += rttMs
			rttCnt++

			if !delivered[h.streamSeq] {
				delivered[h.streamSeq] = true
				if hasMaxSeq && h.streamSeq < maxSeqSeen {
					reorderedCnt++
				} else {
					maxSeqSeen = h.streamSeq
					hasMaxSeq = true
				}
				if h.streamSeq >= rcvNxt {
					ct := seqCreation[h.streamSeq]
					oooBuf[h.streamSeq] = ct
					for {
						if c, ok := oooBuf[rcvNxt]; ok {
							delete(oooBuf, rcvNxt)
							appLats = append(appLats, math.Max(0, tNow-c))
							rcvNxt++
						} else {
							break
						}
					}
					reorderDepths = append(reorderDepths, len(oooBuf))
				}
			}

			// Determine OLIA peers (global for olia-mp, non-transitive lock-in pairs for sapex3)
			var oliaPeers []*subflowState
			if useOliaAll {
				for _, id := range activeIDs {
					p := sfs[id]
					if tNow >= p.quarantineUntil && !p.suspect && (p.cwndCap == 0 || p.cwndCap > 2.0) {
						oliaPeers = append(oliaPeers, p)
					}
				}
			} else if useLockIn {
				oliaPeers = []*subflowState{sf}
				for pair, exp := range tomo.coupledPairs {
					if tNow < exp {
						if pair[0] == pid && sfs[pair[1]] != nil {
							oliaPeers = append(oliaPeers, sfs[pair[1]])
						} else if pair[1] == pid && sfs[pair[0]] != nil {
							oliaPeers = append(oliaPeers, sfs[pair[0]])
						}
					}
				}
			}
			sf.onAck(tNow, rttMs, relOwdMs, int64(pktSize), oliaPeers)
			if inFl {
				sf.tomoSamples = append(sf.tomoSamples, tomoSample{txMs: meta.txMs, qMs: sf.fwdQueueMs})
				if len(sf.tomoSamples) > 16000 {
					sf.tomoSamples = sf.tomoSamples[len(sf.tomoSamples)-16000:]
				}
			}

			// RFC 9002 causal per-path packet-number loss detection (gap >= 3)
			timeThresh := 1.125 * math.Max(rttMs, sf.srttMs)
			var lostPNs []uint32
			for pn, m := range sf.inflight {
				if (pn+3 <= h.hiPN) || (pn < h.hiPN && tNow-m.txMs >= timeThresh) {
					lostPNs = append(lostPNs, pn)
				}
			}
			for _, pn := range lostPNs {
				m := sf.inflight[pn]
				delete(sf.inflight, pn)
				if !m.isAudit {
					lostPkts++
					sf.onLoss(tNow)
					if mode == "cc" && !delivered[m.streamSeq] && !retxSet[m.streamSeq] {
						retxSet[m.streamSeq] = true
						retxQ = append(retxQ, m.streamSeq)
					}
				}
			}
			mu.Unlock()
		}
	}()

	// Control plane & PTO causal silence watchdog goroutine (runs every 20 ms)
	go func() {
		lastCtrlMs := 0.0
		ticker := time.NewTicker(20 * time.Millisecond)
		defer ticker.Stop()
		for {
			select {
			case <-doneCh:
				return
			case alert := <-scmpCh:
				// Handle optional SCMP alert according to scmpPolicy
				if scmpPolicy == "off" {
					continue
				}
				mu.Lock()
				tNow := nowMs()
				e := ifEdge{ia: alert.ia, id: alert.ifid}
				for _, id := range activeIDs {
					sf := sfs[id]
					if !sf.info.edges[e] {
						continue
					}
					if scmpPolicy == "naive" {
						sf.quarantineUntil = tNow + 5000.0
					} else if scmpPolicy == "advisory" {
						// Zero-trust continuity audit + anti-pinning spoof budget!
						if sf.spoofStrikes >= 1 && tNow < sf.spoofCooldown {
							continue
						}
						if !sf.suspect && tNow >= sf.quarantineUntil {
							sf.suspect = true
							auditNonce++
							n := auditNonce
							auditMap[n] = id
							abuf := make([]byte, hdrLen)
							encodeHeader(abuf, pktTypeAudit, 0, uint16(id), 0, sf.nextPN, 0, 0, time.Now().UnixNano(), 0, n, 0)
							sf.inflight[sf.nextPN] = inflightMeta{txMs: tNow, isAudit: true, nonce: n}
							sf.nextPN++
							_ = sendRaw(sf.info.spath, abuf)
						}
					}
				}
				mu.Unlock()
			case <-ticker.C:
				mu.Lock()
				tNow := nowMs()
				// 1. Causal PTO watchdog (works at 0% SCMP!)
				for _, id := range activeIDs {
					sf := sfs[id]
					pto := sf.ptoMs()
					var expPNs []uint32
					for pn, m := range sf.inflight {
						if tNow-m.txMs >= pto {
							expPNs = append(expPNs, pn)
						}
					}
					for _, pn := range expPNs {
						m := sf.inflight[pn]
						delete(sf.inflight, pn)
						if m.isAudit {
							delete(auditMap, m.nonce)
							sf.suspect = false
							sf.flapCount++
							sf.quarantineUntil = tNow + math.Min(60000.0, 5000.0*math.Pow(2, float64(sf.flapCount-1)))
							causalFailovers++
							continue
						}
						lostPkts++
						sf.consecPTOs++
						sf.onLoss(tNow)
						if mode == "cc" && !delivered[m.streamSeq] && !retxSet[m.streamSeq] {
							retxSet[m.streamSeq] = true
							retxQ = append(retxQ, m.streamSeq)
						}
					}
					if (algo == "sapex3" || algo == "sapex3-minrtt") && sf.consecPTOs >= 4 && (tNow-sf.lastAckMs) >= math.Max(2.0*pto, 250.0) && tNow >= sf.quarantineUntil {
						if tNow-sf.lastFailMs <= 60000.0 {
							sf.flapCount++
						} else {
							sf.flapCount = 1
						}
						sf.lastFailMs = tNow
						jit := 0.75 + 0.5*rand.Float64()
						sf.quarantineUntil = tNow + math.Min(60000.0, 5000.0*math.Pow(2, float64(sf.flapCount-1)))*jit
						sf.consecPTOs = 0
						causalFailovers++
					}
				}

				// 2. Periodic Fast-Plane Control (every 250 ms) + Lock-In Tomography
				if tNow-lastCtrlMs >= 250.0 {
					dt := tNow - lastCtrlMs
					lastCtrlMs = tNow
					tDec0 := time.Now()

					// Healthy non-quarantined active paths
					var healthy []int
					for _, id := range activeIDs {
						sf := sfs[id]
						if tNow >= sf.quarantineUntil && !sf.suspect {
							healthy = append(healthy, id)
						}
					}
					if len(healthy) == 0 {
						healthy = activeIDs
					}

					// Active Lock-In Tomography
					if useLockIn && len(healthy) >= 2 {
						maxRtt := 40.0
						maxOwd := 20.0
						sMap := make(map[int][]tomoSample)
						var cong []int
						for _, id := range healthy {
							sf := sfs[id]
							if sf.srttMs > maxRtt {
								maxRtt = sf.srttMs
							}
							if sf.info.baseOwdMs > maxOwd {
								maxOwd = sf.info.baseOwdMs
							}
							sMap[id] = sf.tomoSamples
							if sf.fwdQueueMs > 5.0 || sf.ewmaLoss > 0.003 || (tNow-sf.lastLossMs) <= 1000.0 {
								cong = append(cong, id)
							}
						}
						tomo.maybeFinish(tNow, maxRtt, sMap, infoMap, bridges)
						if len(cong) >= 2 {
							tomo.maybeStart(tNow, healthy, maxOwd)
						}
					}

					// Vanilla UMCC naive interface intersection (for bridge-collapse comparison!)
					if useUmccNaive && len(healthy) >= 2 {
						var cong []int
						for _, id := range healthy {
							sf := sfs[id]
							if sf.fwdQueueMs > 0.25*sf.info.baseOwdMs || (tNow-sf.lastLossMs) <= 800.0 {
								cong = append(cong, id)
							}
						}
						if len(cong) >= 2 {
							// Naive intersection DOES NOT exclude E_bridge -> suppresses all but fastest!
							sharedAny := false
							for e := range sfs[cong[0]].info.edges {
								allHave := true
								for _, cid := range cong[1:] {
									if !sfs[cid].info.edges[e] {
										allHave = false
										break
									}
								}
								if allHave {
									sharedAny = true
									break
								}
							}
							if sharedAny {
								tomo.sblDetected++
								keeper := cong[0]
								for _, cid := range cong[1:] {
									if sfs[cid].info.baseOwdMs < sfs[keeper].info.baseOwdMs {
										keeper = cid
									}
								}
								for _, cid := range cong {
									if cid != keeper {
										sfs[cid].cwndCap = 2.0
									} else {
										sfs[cid].cwndCap = 0
									}
								}
							}
						}
					}

					// Kirchhoff Water-Filling (both CBR rates AND CC detour gating)
					if algo == "sapex3" || algo == "sapex3-minrtt" {
						minD := 1e9
						for _, id := range healthy {
							if sfs[id].info.baseOwdMs < minD {
								minD = sfs[id].info.baseOwdMs
							}
						}
						dScale := math.Max(minD, 20.0)
						pots := make(map[int]float64)
						rates := make(map[int]float64)
						conds := make(map[int]float64)
						floors := make(map[int]float64)
						for _, id := range healthy {
							sf := sfs[id]
							zLoss := dScale * math.Min(math.Max(0, sf.ewmaLoss-0.001)/0.02, 6.0)
							pots[id] = sf.info.baseOwdMs + 3.5*sf.fwdQueueMs + zLoss + 1.0*(sf.cbrRateMbps/40.0)
							rates[id] = sf.cbrRateMbps
							dtRatio := math.Min(1.0, dt/math.Max(sf.srttMs, 10.0))
							conds[id] = math.Max(1e-4, 0.22*cbrMbps*dtRatio/dScale)
							floors[id] = 0.003 * cbrMbps
						}
						if mode == "cbr" && len(healthy) > 1 {
							nr, _ := waterfillStep(rates, pots, conds, floors, cbrMbps, 0.22)
							for id, r := range nr {
								sfs[id].cbrRateMbps = r
							}
						}
						if mode == "cc" {
							maxFastE := 0.0
							fastCong := false
							for _, id := range healthy {
								sf := sfs[id]
								if sf.info.baseOwdMs <= minD*1.15+5.0 {
									if pots[id] > maxFastE {
										maxFastE = pots[id]
									}
									if sf.ssthresh < 1000.0 {
										fastCong = true
									}
								}
							}
							for _, id := range healthy {
								sf := sfs[id]
								if sf.info.baseOwdMs <= minD*1.15+5.0 || maxFastE >= sf.info.baseOwdMs || fastCong {
									sf.cwndCap = 0
								} else {
									sf.cwndCap = 2.0
								}
							}
						}
					}
					decTimesUs = append(decTimesUs, float64(time.Since(tDec0).Nanoseconds())/1e3)
				}
				mu.Unlock()
			}
		}
	}()

	// Main Send Loop (CC or CBR)
	payloadBuf := make([]byte, pktSize)
	deadline := startTime.Add(time.Duration(durationSec * float64(time.Second)))
	pullUnassigned := func(offset int) (uint32, bool) {
		for sentAhead[headSeq] {
			delete(sentAhead, headSeq)
			headSeq++
		}
		if int(headSeq) >= numPkts {
			return 0, false
		}
		if offset <= 0 {
			s := headSeq
			headSeq++
			for sentAhead[headSeq] {
				delete(sentAhead, headSeq)
				headSeq++
			}
			return s, true
		}
		cand := headSeq
		sk := 0
		for int(cand) < numPkts {
			if !sentAhead[cand] {
				if sk == offset {
					sentAhead[cand] = true
					return cand, true
				}
				sk++
			}
			cand++
		}
		return 0, false
	}

	if mode == "cbr" {
		interDur := time.Duration(float64(pktSize*8) / (cbrMbps * 1e6) * 1e9)
		nextTick := time.Now()
		credits := make(map[int]float64)
		for seq := 0; seq < numPkts && time.Now().Before(deadline); seq++ {
			for {
				d := time.Until(nextTick)
				if d <= 0 {
					break
				}
				if d > 400*time.Microsecond {
					time.Sleep(d - 200*time.Microsecond)
				} else {
					runtime.Gosched()
				}
			}
			nextTick = nextTick.Add(interDur)
			mu.Lock()
			tNow := nowMs()
			var pool []int
			totW := 0.0
			for _, id := range activeIDs {
				sf := sfs[id]
				if tNow >= sf.quarantineUntil && !sf.suspect {
					pool = append(pool, id)
					totW += math.Max(sf.cbrRateMbps, 0.01)
				}
			}
			if len(pool) == 0 {
				pool = activeIDs
				for _, id := range pool {
					totW += math.Max(sfs[id].cbrRateMbps, 0.01)
				}
			}
			bestID := pool[0]
			bestC := -1e18
			for _, id := range pool {
				w := math.Max(sfs[id].cbrRateMbps, 0.01) / totW
				credits[id] += w
				if credits[id] > bestC {
					bestC = credits[id]
					bestID = id
				}
			}
			credits[bestID] -= 1.0
			sf := sfs[bestID]
			pn := sf.nextPN
			sf.nextPN++
			seqCreation[uint32(seq)] = tNow
			sf.inflight[pn] = inflightMeta{txMs: tNow, streamSeq: uint32(seq)}
			sf.sentBytes += int64(pktSize)
			sentPkts++
			encodeHeader(payloadBuf, pktTypeData, 0, uint16(bestID), uint32(seq), pn, 0, 0, time.Now().UnixNano(), 0, 0, uint32(pktSize))
			sp := sf.info.spath
			mu.Unlock()
			_ = sendRaw(sp, payloadBuf)
		}
		time.Sleep(250 * time.Millisecond)
	} else {
		// Closed-loop reliable CC loop
		for time.Now().Before(deadline) {
			mu.Lock()
			if len(delivered) >= numPkts {
				mu.Unlock()
				break
			}
			tNow := nowMs()
			for sentAhead[headSeq] {
				delete(sentAhead, headSeq)
				headSeq++
			}
			remUnsent := numPkts - int(headSeq) - len(sentAhead)
			if remUnsent < 0 {
				remUnsent = 0
			}
			hasRetx := len(retxQ) > 0
			if !hasRetx && remUnsent == 0 {
				mu.Unlock()
				time.Sleep(500 * time.Microsecond)
				continue
			}
			// rwnd HoL check
			rwndAvail := 1000000
			if rwndPkts > 0 {
				rwndAvail = int(senderRcvNxt) + rwndPkts - int(headSeq)
				if rwndAvail < 0 {
					rwndAvail = 0
				}
				if !hasRetx && rwndAvail <= 0 {
					mu.Unlock()
					tSt := time.Now()
					time.Sleep(1 * time.Millisecond)
					mu.Lock()
					rwndStallMs += float64(time.Since(tSt).Nanoseconds()) / 1e6
					mu.Unlock()
					continue
				}
			}

			var healthy, ready []int
			for _, id := range activeIDs {
				sf := sfs[id]
				if tNow >= sf.quarantineUntil && !sf.suspect {
					healthy = append(healthy, id)
					mod := 1.0
					if useLockIn {
						mod = tomo.modFactor(id, tNow)
					}
					effW := sf.effCwnd(mod)
					if float64(len(sf.inflight)) < effW && tNow >= sf.nextSendMs-0.5 {
						ready = append(ready, id)
					}
				}
			}
			if len(ready) == 0 {
				mu.Unlock()
				runtime.Gosched()
				time.Sleep(50 * time.Microsecond)
				continue
			}

			chosenID := ready[0]
			offset := 0
			if !useDeskew || len(healthy) == 1 {
				for _, id := range ready[1:] {
					if sfs[id].srttMs < sfs[chosenID].srttMs {
						chosenID = id
					}
				}
			} else {
				// Arrival-Horizon TX-Deskew Lookahead
				horizons := make(map[int]float64)
				minH := 1e18
				fastestID := healthy[0]
				for _, id := range healthy {
					sf := sfs[id]
					ratePms := math.Max(0.1, math.Max(sf.deliveryRateBms/float64(pktSize), sf.cwnd/math.Max(sf.srttMs, 1.0)))
					bdp := ratePms * sf.minRttMs
					bl := math.Max(0, float64(len(sf.inflight))-bdp)
					h := tNow + bl/ratePms + sf.minRttMs*0.5 + sf.fwdQueueMs
					horizons[id] = h
					if (sf.cwndCap == 0 || sf.cwndCap > 2.0) && h < minH {
						minH = h
						fastestID = id
					}
				}
				chosenID = ready[0]
				for _, id := range ready[1:] {
					if horizons[id] < horizons[chosenID] {
						chosenID = id
					}
				}
				if horizons[chosenID] > minH+1.0 {
					la := 0.0
					for _, qid := range healthy {
						if qid != chosenID && horizons[qid] < horizons[chosenID] && (sfs[qid].cwndCap == 0 || sfs[qid].cwndCap > 2.0) {
							qsf := sfs[qid]
							rq := math.Max(qsf.deliveryRateBms/float64(pktSize), qsf.cwnd/math.Max(qsf.srttMs, 1.0))
							la += rq * (horizons[chosenID] - horizons[qid])
						}
					}
					offset = int(math.Round(la))
					if offset >= remUnsent {
						fsf := sfs[fastestID]
						fastFinish := (float64(remUnsent)/math.Max(fsf.cwnd, 1.0))*fsf.srttMs + fsf.srttMs*0.5
						if fastFinish < (horizons[chosenID] - tNow) {
							mu.Unlock()
							time.Sleep(500 * time.Microsecond)
							continue
						}
						offset = remUnsent - 1
						if offset < 0 {
							offset = 0
						}
					}
					if rwndPkts > 0 {
						maxOff := int(0.65 * float64(rwndAvail-1))
						if maxOff <= 0 {
							mu.Unlock()
							time.Sleep(500 * time.Microsecond)
							continue
						}
						if offset > maxOff {
							offset = maxOff
						}
					}
				}
			}

			var seq uint32
			var flags byte
			if hasRetx {
				seq = retxQ[0]
				retxQ = retxQ[1:]
				delete(retxSet, seq)
				if delivered[seq] {
					mu.Unlock()
					continue
				}
				flags = 1
			} else {
				var ok bool
				seq, ok = pullUnassigned(offset)
				if !ok {
					mu.Unlock()
					time.Sleep(500 * time.Microsecond)
					continue
				}
				seqCreation[seq] = tNow
			}

			sf := sfs[chosenID]
			mod := 1.0
			if useLockIn {
				mod = tomo.modFactor(chosenID, tNow)
			}
			pacingMs := math.Max(0.05, sf.srttMs/math.Max(sf.effCwnd(mod), 1.0))
			if tNow > sf.nextSendMs {
				sf.nextSendMs = tNow + pacingMs
			} else {
				sf.nextSendMs += pacingMs
			}
			pn := sf.nextPN
			sf.nextPN++
			sf.inflight[pn] = inflightMeta{txMs: tNow, streamSeq: seq}
			sf.sentBytes += int64(pktSize)
			sentPkts++
			encodeHeader(payloadBuf, pktTypeData, flags, uint16(chosenID), seq, pn, 0, 0, time.Now().UnixNano(), 0, 0, uint32(pktSize))
			sp := sf.info.spath
			mu.Unlock()
			_ = sendRaw(sp, payloadBuf)
		}
	}

	close(doneCh)
	fctMs := nowMs()

	mu.Lock()
	defer mu.Unlock()
	totSentBytes := int64(0)
	for _, id := range activeIDs {
		totSentBytes += sfs[id].sentBytes
	}
	shares := make(map[string]float64)
	for _, id := range activeIDs {
		if totSentBytes > 0 {
			shares[fmt.Sprintf("P%d", id)] = math.Round(1000.0*float64(sfs[id].sentBytes)/float64(totSentBytes)) / 10.0
		}
	}
	sort.Float64s(appLats)
	appP95 := 0.0
	if len(appLats) > 0 {
		appP95 = appLats[int(0.95*float64(len(appLats)-1))]
	}
	sort.Ints(reorderDepths)
	rd95 := 0
	if len(reorderDepths) > 0 {
		rd95 = reorderDepths[int(0.95*float64(len(reorderDepths)-1))]
	}
	sort.Float64s(decTimesUs)
	decAvg, decP99 := 0.0, 0.0
	if len(decTimesUs) > 0 {
		for _, v := range decTimesUs {
			decAvg += v
		}
		decAvg /= float64(len(decTimesUs))
		decP99 = decTimesUs[int(0.99*float64(len(decTimesUs)-1))]
	}
	usefulBytes := float64(len(delivered)) * float64(pktSize)
	gpMbps := usefulBytes * 8.0 / (math.Max(fctMs, 1.0) * 1000.0)
	avgRtt := 0.0
	if rttCnt > 0 {
		avgRtt = rttSum / float64(rttCnt)
	}
	lossPct := 0.0
	if sentPkts > 0 {
		lossPct = 100.0 * float64(lostPkts) / float64(sentPkts)
	}
	reordPct := 0.0
	if len(delivered) > 0 {
		reordPct = 100.0 * float64(reorderedCnt) / float64(len(delivered))
	}

	rep := runReport{
		Algo:           algo,
		Mode:           mode,
		ScmpPolicy:     scmpPolicy,
		NumPaths:       len(allInfos),
		ActivePaths:    len(activeIDs),
		Completed:      len(delivered) >= numPkts,
		FctMs:          math.Round(fctMs*10) / 10,
		GoodputMbps:    math.Round(gpMbps*100) / 100,
		SentPackets:    sentPkts,
		AckedPackets:   ackedPkts,
		LostPackets:    lostPkts,
		LossPct:        math.Round(lossPct*1000) / 1000,
		AvgRttMs:       math.Round(avgRtt*100) / 100,
		AppP95Ms:       math.Round(appP95*100) / 100,
		ReordPct:       math.Round(reordPct*100) / 100,
		ReorderDepth95: rd95,
		RwndStallMs:    math.Round(rwndStallMs*10) / 10,
		PathSharesPct:  shares,
		CoupledDet:     tomo.coupledCount,
		SblDet:         tomo.sblDetected,
		SpoofsRej:      spoofsRej,
		CausalFailover: causalFailovers,
		DecisionAvgUs:  math.Round(decAvg*100) / 100,
		DecisionP99Us:  math.Round(decP99*100) / 100,
	}
	b, _ := json.Marshal(rep)
	fmt.Println(string(b))
}

func main() {
	isServer := flag.Bool("server", false, "Run as SCION receiver")
	local := flag.String("local", "10.110.0.1:0", "Local underlay IP:port")
	remote := flag.String("remote", "1-ff00:0:120,10.120.0.1:33000", "Remote SCION address")
	sciond := flag.String("sciond", "127.0.0.1:30255", "Local SCION daemon address")
	algo := flag.String("algo", "sapex3", "sapex3|sapex3-minrtt|olia-mp|umcc-mp|single-path|static-ecmp")
	mode := flag.String("mode", "cc", "cc|cbr")
	scmp := flag.String("scmp", "off", "off|advisory|naive")
	numPkts := flag.Int("pkts", 4000, "Number of data packets")
	pktSize := flag.Int("size", 1300, "UDP payload bytes per packet (fits 1472 SCION MTU)")
	rwnd := flag.Int("rwnd", 256, "Receive window in packets (0=unlimited)")
	kMax := flag.Int("k", 3, "Working-set size K")
	cbrMbps := flag.Float64("rate", 48.0, "Open-loop CBR rate (Mbps)")
	dur := flag.Float64("dur", 12.0, "Max duration (seconds)")
	spoofAt := flag.Float64("spoof-at", 0.0, "If >0, inject forged SCMP every 0.5s starting at t (s)")
	flag.Parse()

	if *isServer {
		runServer(*local, *sciond, *pktSize)
	} else {
		runClient(*local, *remote, *sciond, *algo, *mode, *scmp, *numPkts, *pktSize, *rwnd, *kMax, *cbrMbps, *dur, *spoofAt)
	}
}
