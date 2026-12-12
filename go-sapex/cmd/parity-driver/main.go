// Command parity-driver executes canonical SAPEX-NG v3.2 golden-vector traces
// against go-sapex/pkg/v3core for cross-language parity verification (C++ <-> Go <-> Python).
package main

import (
	"bufio"
	"fmt"
	"math"
	"os"
	"sort"
	"strconv"
	"strings"

	"github.com/tjohn327/go-sapex/pkg/v3core"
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

func parseInt(s string) int {
	v, _ := strconv.Atoi(s)
	return v
}

func parseUint64(s string) uint64 {
	v, _ := strconv.ParseUint(s, 10, 64)
	return v
}

func mapEngine(code int) v3core.CcEngineType {
	switch code {
	case 1:
		return v3core.EngineV3ExtOliaAdapter
	case 2:
		return v3core.EngineMPQUIC_OLIA
	default:
		return v3core.EngineP1MPBBRv3Q
	}
}

func mapTrafficClass(code int) v3core.TrafficClass {
	switch code {
	case 1:
		return v3core.TrafficInteractive
	case 2:
		return v3core.TrafficRealtimeMedia
	case 3:
		return v3core.TrafficBulk
	case 4:
		return v3core.TrafficScavenger
	case 5:
		return v3core.TrafficConstantRate
	default:
		return v3core.TrafficAuto
	}
}

func mapCoex(code int) v3core.CoexistenceProfile {
	switch code {
	case 1:
		return v3core.CoexCubicStrict
	case 2:
		return v3core.CoexBbrCompetitive
	default:
		return v3core.CoexAuto
	}
}

func fmtNum(v float64) string {
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return "null"
	}
	return strconv.FormatFloat(v, 'g', 12, 64)
}

func main() {
	sc := bufio.NewScanner(os.Stdin)
	sc.Buffer(make([]byte, 1024*1024), 16*1024*1024)
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()

	var ctrl *v3core.SapexV3Controller
	var pendingPaths []v3core.ScionPathInfo
	var lastProbes []v3core.ProbeOrder
	lastSilence := -1

	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		toks := strings.Fields(line)
		cmd := toks[0]
		switch cmd {
		case "CFG":
			cfg := v3core.DefaultControllerConfig()
			cfg.CcEngine = mapEngine(parseInt(toks[1]))
			cfg.TrafficClass = mapTrafficClass(parseInt(toks[2]))
			cfg.CoexProfile = mapCoex(parseInt(toks[3]))
			cfg.KMax = parseInt(toks[4])
			cfg.CandidateCap = parseInt(toks[5])
			cfg.AllowRxTS = parseInt(toks[6]) != 0
			cfg.AllowECN = parseInt(toks[7]) != 0
			cfg.AllowPeerCoop = parseInt(toks[8]) != 0
			cfg.L4SCapable = parseInt(toks[9]) != 0
			cfg.EnableLockIn = parseInt(toks[10]) != 0
			cfg.EnableSCMP = parseInt(toks[11]) != 0
			cfg.Seed = uint32(parseUint64(toks[12]))
			ctrl = v3core.NewSapexV3Controller(cfg)
			pendingPaths = pendingPaths[:0]
			lastProbes = nil
			lastSilence = -1

		case "PATH":
			expV := parseFloat(toks[3])
			if expV < 0 {
				expV = math.Inf(1)
			}
			nEdges := parseInt(toks[7])
			edges := make([]v3core.ScionEdge, 0, nEdges)
			idx := 8
			for i := 0; i < nEdges; i++ {
				edges = append(edges, v3core.ScionEdge{
					ASU: uint32(parseUint64(toks[idx])),
					IFU: uint16(parseUint64(toks[idx+1])),
					ASV: uint32(parseUint64(toks[idx+2])),
					IFV: uint16(parseUint64(toks[idx+3])),
				})
				idx += 4
			}
			pendingPaths = append(pendingPaths, v3core.ScionPathInfo{
				PathID:          parseInt(toks[1]),
				DstAS:           uint32(parseUint64(toks[2])),
				ExpiryMs:        expV,
				StaticLatencyMs: parseFloat(toks[4]),
				StaticBWMbps:    parseFloat(toks[5]),
				MTU:             uint16(parseUint64(toks[6])),
				DirEdges:        edges,
			})

		case "END_PATHS":
			ctrl.SetPaths(pendingPaths)
			pendingPaths = pendingPaths[:0]

		case "TICK":
			nowMs := parseFloat(toks[1])
			isCBR := parseInt(toks[2]) != 0
			hasDL := parseInt(toks[3]) != 0
			cbrDemand := parseFloat(toks[4])
			rwnd := uint32(parseUint64(toks[5]))
			pktBytes := uint32(parseUint64(toks[6]))
			sentPkts := parseUint64(toks[7])
			remPkts := parseUint64(toks[8])
			shadowBytes := parseUint64(toks[9])
			nSfs := parseInt(toks[10])
			sfs := make(map[int]v3core.SubflowRuntime, nSfs)
			idx := 11
			for i := 0; i < nSfs; i++ {
				pid := parseInt(toks[idx])
				sfs[pid] = v3core.SubflowRuntime{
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
			lastProbes = ctrl.SelectPathWeights(nowMs, isCBR, hasDL, cbrDemand, rwnd, pktBytes, sentPkts, remPkts, shadowBytes, sfs)

		case "ACK":
			pid := parseInt(toks[1])
			nowMs := parseFloat(toks[2])
			rttMs := parseFloat(toks[3])
			relOwd := parseFloat(toks[4])
			ecn := parseInt(toks[5]) != 0
			pktBytes := uint32(parseUint64(toks[6]))
			pairBW := parseFloat(toks[7])
			txMs := parseFloat(toks[8])
			isSh := parseInt(toks[9]) != 0
			isCBR := parseInt(toks[10]) != 0
			hasDL := parseInt(toks[11]) != 0
			rwnd := uint32(parseUint64(toks[12]))
			sentPkts := parseUint64(toks[13])
			remPkts := parseUint64(toks[14])
			ackedPkts := uint32(parseUint64(toks[15]))
			sf := v3core.SubflowRuntime{
				Inflight:        uint32(parseUint64(toks[16])),
				MaxCwnd:         uint32(parseUint64(toks[17])),
				PktBytes:        uint32(parseUint64(toks[18])),
				SRTTMs:          parseFloat(toks[19]),
				MinRTTMs:        parseFloat(toks[20]),
				LatestRTTMs:     parseFloat(toks[21]),
				TotalAcked:      parseUint64(toks[22]),
				DeliveryRateBMs: parseFloat(toks[23]),
			}
			nAll := parseInt(toks[24])
			allSfs := make(map[int]v3core.SubflowRuntime, nAll)
			idx := 25
			for i := 0; i < nAll; i++ {
				q := parseInt(toks[idx])
				allSfs[q] = v3core.SubflowRuntime{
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
			ctrl.OnAck(pid, nowMs, rttMs, relOwd, ecn, pktBytes, pairBW, txMs,
				isSh, isCBR, hasDL, rwnd, sentPkts, remPkts, sf, allSfs, ackedPkts)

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

		case "SCMP":
			ue := v3core.UndirectedEdge(v3core.ScionEdge{
				ASU: uint32(parseUint64(toks[1])),
				IFU: uint16(parseUint64(toks[2])),
				ASV: uint32(parseUint64(toks[3])),
				IFV: uint16(parseUint64(toks[4])),
			})
			nowMs := parseFloat(toks[5])
			ctrl.OnScmpInterfaceDown(ue, nowMs)

		case "PROBE_TIMEOUT":
			ctrl.OnShadowProbeTimeout(parseInt(toks[1]))

		case "SNAP":
			tag := toks[1]
			nowMs := parseFloat(toks[2])
			isCBR := parseInt(toks[3]) != 0
			hasDL := parseInt(toks[4]) != 0
			fwdPID := parseInt(toks[5])
			cbrScale := ctrl.GetCbrRateScale(nowMs, isCBR, hasDL)
			retPath := -1
			if fwdPID >= 0 {
				retPath = ctrl.ChooseCleanReturnPath(fwdPID, nowMs)
			}

			var sb strings.Builder
			sb.WriteString(`{"tag":"`)
			sb.WriteString(tag)
			sb.WriteString(`","ws":[`)
			for i, wp := range ctrl.WorkingSet {
				if i > 0 {
					sb.WriteByte(',')
				}
				sb.WriteString(strconv.Itoa(wp))
			}
			sb.WriteString(`],"weights":[`)
			wIDs := make([]int, 0, len(ctrl.Weights))
			for p := range ctrl.Weights {
				wIDs = append(wIDs, p)
			}
			sort.Ints(wIDs)
			for i, p := range wIDs {
				if i > 0 {
					sb.WriteByte(',')
				}
				fmt.Fprintf(&sb, "[%d,%s]", p, fmtNum(ctrl.Weights[p]))
			}
			sb.WriteString(`],"cc":[`)
			ccIDs := make([]int, 0, len(ctrl.CCState))
			for p := range ctrl.CCState {
				ccIDs = append(ccIDs, p)
			}
			sort.Ints(ccIDs)
			for i, p := range ccIDs {
				ce := ctrl.CCState[p]
				if i > 0 {
					sb.WriteByte(',')
				}
				l4sFb, polAct, nyAct, medFin := 0, 0, 0, 0
				if ce.L4SFallback {
					l4sFb = 1
				}
				if nowMs < ce.PolicerUntilMs {
					polAct = 1
				}
				if nowMs < ce.BbrNYHoldUntilMs {
					nyAct = 1
				}
				if !math.IsInf(ce.MediaCwndCap, 0) && !math.IsNaN(ce.MediaCwndCap) {
					medFin = 1
				}
				fmt.Fprintf(&sb, "[%d,%s,%s,%d,%d,%d,%d,%d,%d]",
					p, fmtNum(ce.Cwnd), fmtNum(ce.RateBMs), int(ce.BbrMode),
					l4sFb, polAct, nyAct, medFin, ctrl.NCoupled(p, nowMs))
			}
			sb.WriteString(`],"mods":[`)
			for i, p := range wIDs {
				if i > 0 {
					sb.WriteByte(',')
				}
				fmt.Fprintf(&sb, "[%d,%s]", p, fmtNum(ctrl.GetPacingModFactor(p, nowMs)))
			}
			sb.WriteString(`],"probes":[`)
			for i, pr := range lastProbes {
				if i > 0 {
					sb.WriteByte(',')
				}
				pp := 0
				if pr.PacketPair {
					pp = 1
				}
				fmt.Fprintf(&sb, "[%d,%d,%d]", pr.PathID, pp, pr.PairSize)
			}
			sb.WriteString(`],"sbl_edges":[`)
			sbls := make([]v3core.ScionEdge, 0, len(ctrl.Graph.SBLEdges))
			for ue, exp := range ctrl.Graph.SBLEdges {
				if nowMs < exp {
					sbls = append(sbls, ue)
				}
			}
			sort.Slice(sbls, func(i, j int) bool { return sbls[i].Less(sbls[j]) })
			for i, ue := range sbls {
				if i > 0 {
					sb.WriteByte(',')
				}
				fmt.Fprintf(&sb, "[%d,%d,%d,%d]", ue.ASU, ue.IFU, ue.ASV, ue.IFV)
			}
			fmt.Fprintf(&sb, `],"sbd_confirmed":%d,"sbd_epochs":%d,"cbr_scale":%s,"ret_path":%d,"last_silence":%d}`+"\n",
				ctrl.Graph.LockInConfirmed, ctrl.Graph.LockInEpochsRun, fmtNum(cbrScale), retPath, lastSilence)
			_, _ = out.WriteString(sb.String())
		}
	}
}
