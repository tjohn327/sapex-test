// Command parity-driver-v4 executes canonical SAPEX-NG v4.0 golden-vector traces
// against go-sapex/pkg/v4core for cross-language numeric parity verification (tol <= 1e-6).
package main

import (
	"bufio"
	"fmt"
	"math"
	"os"
	"sort"
	"strconv"
	"strings"

	"github.com/tjohn327/go-sapex/pkg/v4core"
)

func parseFloat(s string) float64 {
	if s == "nan" || s == "NaN" || s == "NAN" {
		return math.NaN()
	}
	if s == "inf" || s == "+inf" || s == "INF" {
		return math.Inf(1)
	}
	v, _ := strconv.ParseFloat(s, 64)
	return v
}

func parseInt(s string) int       { v, _ := strconv.Atoi(s); return v }
func parseUint64(s string) uint64 { v, _ := strconv.ParseUint(s, 10, 64); return v }

func mapEngine(code int) v4core.CcEngineType {
	switch code {
	case 1:
		return v4core.EngineSapexV4ExtOlia
	case 2:
		return v4core.EngineMPQUICOLIA
	case 3:
		return v4core.EngineMPBBRv3Uncoupled
	case 4:
		return v4core.EngineMPBALIA
	case 5:
		return v4core.EngineMPWVegas
	case 6:
		return v4core.EnginePragueMP
	case 7:
		return v4core.EngineDraftBBRv3SP
	case 8:
		return v4core.EngineLeoCCSP
	default:
		return v4core.EngineSapexV4Cluster
	}
}

func mapTrafficClass(code int) v4core.TrafficClass {
	switch code {
	case 1:
		return v4core.TrafficInteractive
	case 2:
		return v4core.TrafficRealtimeMedia
	case 3:
		return v4core.TrafficBulk
	case 4:
		return v4core.TrafficScavenger
	case 5:
		return v4core.TrafficConstantRate
	default:
		return v4core.TrafficAuto
	}
}

func fmtNum(v float64) string {
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return "null"
	}
	return strconv.FormatFloat(v, 'g', 10, 64)
}

func main() {
	sc := bufio.NewScanner(os.Stdin)
	sc.Buffer(make([]byte, 1024*1024), 16*1024*1024)
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()

	var ctrl *v4core.SapexV4Controller
	var pendingPaths []v4core.ScionPathInfo
	var lastProbes []v4core.ProbeOrder
	causalQ := make(map[int]float64)
	lastSilence := -1

	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		toks := strings.Fields(line)
		switch toks[0] {
		case "CFG":
			cfg := v4core.DefaultControllerConfig()
			cfg.CcEngine = mapEngine(parseInt(toks[1]))
			cfg.TrafficClass = mapTrafficClass(parseInt(toks[2]))
			cfg.KMax = parseInt(toks[3])
			cfg.CandidateCap = parseInt(toks[4])
			cfg.AllowRxTS = parseInt(toks[5]) != 0
			cfg.AllowECN = parseInt(toks[6]) != 0
			cfg.AllowPeerCoop = parseInt(toks[7]) != 0
			cfg.L4SCapable = parseInt(toks[8]) != 0
			cfg.EnableSCMP = parseInt(toks[9]) != 0
			cfg.Seed = uint32(parseUint64(toks[10]))
			ctrl = v4core.NewSapexV4Controller(cfg)
			pendingPaths = pendingPaths[:0]
			lastProbes = nil
			causalQ = make(map[int]float64)
			lastSilence = -1
		case "PATH", "PATH_IF":
			var localIf uint32
			off := 0
			if toks[0] == "PATH_IF" {
				localIf = uint32(parseUint64(toks[3]))
				off = 1
			}
			expV := parseFloat(toks[3+off])
			expMs := expV
			if expV < 0 {
				expMs = math.Inf(1)
			}
			nEdges := parseInt(toks[7+off])
			edges := make([]v4core.ScionEdge, 0, nEdges)
			idx := 8 + off
			for i := 0; i < nEdges; i++ {
				edges = append(edges, v4core.ScionEdge{
					ASU: uint32(parseUint64(toks[idx])),
					IFU: uint16(parseUint64(toks[idx+1])),
					ASV: uint32(parseUint64(toks[idx+2])),
					IFV: uint16(parseUint64(toks[idx+3])),
				})
				idx += 4
			}
			pendingPaths = append(pendingPaths, v4core.ScionPathInfo{
				PathID:          parseInt(toks[1]),
				DstAS:           uint32(parseUint64(toks[2])),
				LocalIfaceID:    localIf,
				DirEdges:        edges,
				ExpiryMs:        expMs,
				StaticLatencyMs: parseFloat(toks[4+off]),
				StaticBWMbps:    parseFloat(toks[5+off]),
				MTU:             uint16(parseUint64(toks[6+off])),
			})
		case "END_PATHS":
			ctrl.SetPaths(pendingPaths)
			pendingPaths = pendingPaths[:0]
		case "TICK":
			nowMs := parseFloat(toks[1])
			isCBR := parseInt(toks[2]) != 0
			hasDL := parseInt(toks[3]) != 0
			cbrDemand := parseFloat(toks[4])
			rwndPkts := uint32(parseUint64(toks[5]))
			pktBytes := uint32(parseUint64(toks[6]))
			sentPkts := parseUint64(toks[7])
			remPkts := parseUint64(toks[8])
			shadowBytes := parseUint64(toks[9])
			nSFs := parseInt(toks[10])
			sfs := make(map[int]v4core.SubflowRuntime, nSFs)
			idx := 11
			for i := 0; i < nSFs; i++ {
				pid := parseInt(toks[idx])
				sfs[pid] = v4core.SubflowRuntime{
					Inflight:        uint32(parseUint64(toks[idx+1])),
					MaxCwnd:         uint32(parseUint64(toks[idx+2])),
					PktBytes:        uint32(parseUint64(toks[idx+3])),
					SRTTMs:          parseFloat(toks[idx+4]),
					MinRTTMs:        parseFloat(toks[idx+5]),
					LatestRTTMs:     parseFloat(toks[idx+6]),
					TotalAcked:      parseUint64(toks[idx+7]),
					DeliveryRateBMs: parseFloat(toks[idx+8]),
				}
				idx += 9
			}
			lastProbes = ctrl.SelectPathWeights(nowMs, isCBR, hasDL, cbrDemand, rwndPkts, pktBytes, sentPkts, remPkts, shadowBytes, sfs)
			if isCBR {
				_ = ctrl.GetCbrRateScale(nowMs, true, hasDL)
			}
		case "ACK":
			pid := parseInt(toks[1])
			nowMs := parseFloat(toks[2])
			rttMs := parseFloat(toks[3])
			relOWD := parseFloat(toks[4])
			ecn := parseInt(toks[5]) != 0
			pktBytes := uint32(parseUint64(toks[6]))
			pairBW := parseFloat(toks[7])
			txMs := parseFloat(toks[8])
			isSh := parseInt(toks[9]) != 0
			isCBR := parseInt(toks[10]) != 0
			hasDL := parseInt(toks[11]) != 0
			rwndPkts := uint32(parseUint64(toks[12]))
			sentPkts := parseUint64(toks[13])
			remPkts := parseUint64(toks[14])
			ackedPkts := uint32(parseUint64(toks[15]))
			nSFs := parseInt(toks[16])
			sfs := make(map[int]v4core.SubflowRuntime, nSFs)
			idx := 17
			for i := 0; i < nSFs; i++ {
				spid := parseInt(toks[idx])
				sfs[spid] = v4core.SubflowRuntime{
					Inflight:        uint32(parseUint64(toks[idx+1])),
					MaxCwnd:         uint32(parseUint64(toks[idx+2])),
					PktBytes:        uint32(parseUint64(toks[idx+3])),
					SRTTMs:          parseFloat(toks[idx+4]),
					MinRTTMs:        parseFloat(toks[idx+5]),
					LatestRTTMs:     parseFloat(toks[idx+6]),
					TotalAcked:      parseUint64(toks[idx+7]),
					DeliveryRateBMs: parseFloat(toks[idx+8]),
				}
				idx += 9
			}
			sf := sfs[pid]
			ctrl.OnAck(pid, nowMs, rttMs, relOWD, ecn, pktBytes, pairBW, txMs, isSh, isCBR, hasDL, rwndPkts, sentPkts, remPkts, sf, sfs, ackedPkts)
		case "CAUSAL_ACK":
			pid := parseInt(toks[1])
			nowMs := parseFloat(toks[2])
			rtt0 := parseFloat(toks[3])
			owd0 := parseFloat(toks[4])
			qBase := parseFloat(toks[5])
			selfGain := parseFloat(toks[6])
			peerPid := parseInt(toks[7])
			peerGain := parseFloat(toks[8])
			ecn := parseInt(toks[9]) != 0
			pktBytes := uint32(parseUint64(toks[10]))
			rwndPkts := uint32(parseUint64(toks[11]))
			sentPkts := parseUint64(toks[12])
			remPkts := parseUint64(toks[13])
			ackedPkts := uint32(parseUint64(toks[14]))
			nSFs := parseInt(toks[15])
			sfs := make(map[int]v4core.SubflowRuntime, nSFs)
			idx := 16
			for i := 0; i < nSFs; i++ {
				spid := parseInt(toks[idx])
				sfs[spid] = v4core.SubflowRuntime{
					Inflight:        uint32(parseUint64(toks[idx+1])),
					MaxCwnd:         uint32(parseUint64(toks[idx+2])),
					PktBytes:        uint32(parseUint64(toks[idx+3])),
					SRTTMs:          parseFloat(toks[idx+4]),
					MinRTTMs:        parseFloat(toks[idx+5]),
					LatestRTTMs:     parseFloat(toks[idx+6]),
					TotalAcked:      parseUint64(toks[idx+7]),
					DeliveryRateBMs: parseFloat(toks[idx+8]),
				}
				idx += 9
			}
			txMs := nowMs - rtt0
			mSelf := ctrl.GetPacingModFactor(pid, txMs)
			mPeer := 1.0
			if peerPid >= 0 {
				mPeer = ctrl.GetPacingModFactor(peerPid, txMs)
			}
			prevQ, ok := causalQ[pid]
			if !ok {
				prevQ = qBase
			}
			q := 0.82*prevQ + 0.18*qBase + 0.35*(selfGain*(mSelf-1.0)+peerGain*(mPeer-1.0))
			if q < 0.0 {
				q = 0.0
			} else if q > 100.0 {
				q = 100.0
			}
			causalQ[pid] = q
			sf := sfs[pid]
			ctrl.OnAck(pid, nowMs, rtt0+q, owd0+q, ecn, pktBytes, -1.0, txMs, false, false, false, rwndPkts, sentPkts, remPkts, sf, sfs, ackedPkts)
		case "LOSS":
			pid := parseInt(toks[1])
			nowMs := parseFloat(toks[2])
			txMs := parseFloat(toks[3])
			pktBytes := uint32(parseUint64(toks[4]))
			isCBR := parseInt(toks[5]) != 0
			hasDL := parseInt(toks[6]) != 0
			sentPkts := parseUint64(toks[7])
			remPkts := parseUint64(toks[8])
			ctrl.OnLoss(pid, nowMs, txMs, pktBytes, isCBR, hasDL, sentPkts, remPkts)
		case "SILENCE":
			pid := parseInt(toks[1])
			nowMs := parseFloat(toks[2])
			pktBytes := uint32(parseUint64(toks[3]))
			if ctrl.OnPathSilence(pid, nowMs, pktBytes) {
				lastSilence = 1
			} else {
				lastSilence = 0
			}
		case "SNAP":
			nowMs := parseFloat(toks[1])
			fmt.Fprintf(out, `{"anchor":%d,"ws":[`, ctrl.AnchorID)
			for i, wp := range ctrl.WorkingSet {
				if i > 0 {
					out.WriteByte(',')
				}
				fmt.Fprintf(out, "%d", wp)
			}
			out.WriteString(`],"weights":{`)
			wkeys := make([]int, 0, len(ctrl.Weights))
			for k := range ctrl.Weights {
				wkeys = append(wkeys, k)
			}
			sort.Ints(wkeys)
			for i, k := range wkeys {
				if i > 0 {
					out.WriteByte(',')
				}
				fmt.Fprintf(out, `"%d":%s`, k, fmtNum(ctrl.Weights[k]))
			}
			out.WriteString(`},"cc":{`)
			ckeys := make([]int, 0, len(ctrl.CCState))
			for k := range ctrl.CCState {
				ckeys = append(ckeys, k)
			}
			sort.Ints(ckeys)
			for i, k := range ckeys {
				if i > 0 {
					out.WriteByte(',')
				}
				st := ctrl.CCState[k]
				l4sFb := 0
				if st.L4SFallback {
					l4sFb = 1
				}
				p3Ex := 0
				if st.P3Guard.Exonerated {
					p3Ex = 1
				}
				shiftMs := -1.0
				if ps, ok := ctrl.Graph.PathStats[k]; ok && ps.ShiftDetectedMs > 0.0 {
					shiftMs = ps.ShiftDetectedMs
				}
				fmt.Fprintf(out, `"%d":[%s,%s,%d,%d,%s,%s]`,
					k, fmtNum(st.Cwnd), fmtNum(st.RateBMs), l4sFb, p3Ex, fmtNum(ctrl.GetPacingModFactor(k, nowMs)), fmtNum(shiftMs))
			}
			out.WriteString(`},"probes":[`)
			for i, pr := range lastProbes {
				if i > 0 {
					out.WriteByte(',')
				}
				pp := 0
				if pr.PacketPair {
					pp = 1
				}
				fmt.Fprintf(out, "[%d,%d]", pr.PathID, pp)
			}
			bwUpperCnt := 0
			for _, eb := range ctrl.Graph.EdgeBeliefs {
				if !math.IsInf(eb.BWUpper, 0) && !math.IsNaN(eb.BWUpper) {
					bwUpperCnt++
				}
			}
			maxClNc := 0
			p4Cnt := 0
			unkFMin := 1.0
			for cid, cl := range ctrl.Clusters {
				if len(cl.MemberIDs) > maxClNc {
					maxClNc = len(cl.MemberIDs)
				}
				if cl.Mode == v4core.ClusterP4Cubic {
					p4Cnt++
					if len(cl.MemberIDs) > 0 {
						rttC := 40.0
						if ps, ok := ctrl.Graph.PathStats[cl.MemberIDs[0]]; ok && ps.SRTTMs > 1.0 {
							rttC = ps.SRTTMs
						}
						if fc := ctrl.ComputeUnknownCouplingFactor(cid, cl.MemberIDs, cl, rttC, nowMs); fc < unkFMin {
							unkFMin = fc
						}
					}
				}
			}
			p3Revokes := 0
			for _, st := range ctrl.CCState {
				p3Revokes += st.P3Guard.RevokeCount
			}
			fmt.Fprintf(out, `],"sbd":[%d,%d,%d,%d,%d,%d],"soft_sbd":[%d,%d,%d],"bw_upper_cnt":%d,"max_cl_nc":%d,"p4_cnt":%d,"p3_revokes":%d,"unk_f_min":%s,"cbr_scale":%s,"strat_n":%d,"strat_head":[`,
				ctrl.Graph.LockInEpochsRun,
				ctrl.Graph.LockInConfirmedPairs,
				ctrl.Graph.PassiveConfirmedPairs,
				ctrl.Graph.ExoneratedDisjointPairs,
				ctrl.Graph.SBDSBLAvoidances,
				ctrl.Graph.PassiveEvals,
				ctrl.Graph.SoftExoneratedPairs,
				ctrl.Graph.SoftExonVetoes,
				ctrl.Graph.SoftExonRevokes,
				bwUpperCnt,
				maxClNc,
				p4Cnt,
				p3Revokes,
				fmtNum(unkFMin),
				fmtNum(ctrl.CBScale),
				len(ctrl.StratifiedIDs))
			shN := len(ctrl.StratifiedIDs)
			if shN > 16 {
				shN = 16
			}
			for i := 0; i < shN; i++ {
				if i > 0 {
					out.WriteByte(',')
				}
				fmt.Fprintf(out, "%d", ctrl.StratifiedIDs[i])
			}
			fmt.Fprintf(out, `],"silence":%d}`+"\n", lastSilence)
		}
	}
}
