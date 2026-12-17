package snetshim

import (
	"context"
	"fmt"
	"math"
	"math/rand"
	"net"
	"net/netip"
	"os"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/scionproto/scion/pkg/addr"
	"github.com/scionproto/scion/pkg/daemon"
	"github.com/scionproto/scion/pkg/slayers/path/empty"
	"github.com/scionproto/scion/pkg/slayers/path/epic"
	"github.com/scionproto/scion/pkg/slayers/path/onehop"
	scionpath "github.com/scionproto/scion/pkg/slayers/path/scion"
	"github.com/scionproto/scion/pkg/snet"
	snetpath "github.com/scionproto/scion/pkg/snet/path"
	"github.com/tjohn327/go-sapex/pkg/controller"
	"github.com/tjohn327/go-sapex/pkg/graph"
	"github.com/tjohn327/go-sapex/pkg/v4core"
)

// ExtractDescriptors converts live sciond snet.Path objects into SAPEX-NG PathDescriptors.
// SCION PathMetadata (Interfaces, MTU, Expiry, StaticInfo Latency/Bandwidth) is mapped
// directly; StaticInfo acts ONLY as a soft cold-start prior.
func ExtractDescriptors(paths []snet.Path) []*graph.PathDescriptor {
	descs := make([]*graph.PathDescriptor, 0, len(paths))
	seen := make(map[string]bool, len(paths))
	for idx, p := range paths {
		if p == nil {
			continue
		}
		meta := p.Metadata()
		var dirEdges []graph.DirEdge
		var transitASes []string
		seenAS := make(map[string]bool)
		mtu := 1472
		var expiry time.Time
		staticLatMs := 0.0
		staticBWMbps := 0.0

		if meta != nil {
			if meta.MTU > 0 {
				mtu = int(meta.MTU)
			}
			expiry = meta.Expiry
			ifaces := meta.Interfaces
			for i := 0; i+1 < len(ifaces); i += 2 {
				from := fmt.Sprintf("%s#%d", ifaces[i].IA, ifaces[i].ID)
				to := fmt.Sprintf("%s#%d", ifaces[i+1].IA, ifaces[i+1].ID)
				dirEdges = append(dirEdges, graph.DirEdge{From: from, To: to})
			}
			if len(ifaces) >= 2 {
				srcIA := ifaces[0].IA.String()
				dstIA := ifaces[len(ifaces)-1].IA.String()
				for _, iface := range ifaces {
					ia := iface.IA.String()
					if ia != srcIA && ia != dstIA && !seenAS[ia] {
						seenAS[ia] = true
						transitASes = append(transitASes, ia)
					}
				}
			}
			latSum := time.Duration(0)
			hasLat := false
			for _, l := range meta.Latency {
				if l > 0 {
					latSum += l
					hasLat = true
				}
			}
			if hasLat {
				staticLatMs = float64(latSum.Microseconds()) / 1000.0
			}
			minBW := uint64(0)
			for _, bw := range meta.Bandwidth {
				if bw > 0 && (minBW == 0 || bw < minBW) {
					minBW = bw
				}
			}
			if minBW > 0 {
				staticBWMbps = float64(minBW) / 1000.0 // kbps -> Mbps
			}
		}

		pid := graph.FormatPathID(dirEdges)
		if pid == "" {
			pid = fmt.Sprintf("path-%d", idx)
		}
		if seen[pid] {
			continue
		}
		seen[pid] = true
		descs = append(descs, graph.NewPathDescriptor(
			pid, dirEdges, transitASes, mtu, expiry, staticLatMs, staticBWMbps, p,
		))
	}
	sort.Slice(descs, func(i, j int) bool {
		if len(descs[i].DirEdges) != len(descs[j].DirEdges) {
			return len(descs[i].DirEdges) < len(descs[j].DirEdges)
		}
		return descs[i].ID < descs[j].ID
	})
	return descs
}

type staticSCIONTopology struct {
	ia      addr.IA
	ifaces  map[uint16]netip.AddrPort
	minPort uint16
	maxPort uint16
}

func (t staticSCIONTopology) LocalIA(_ context.Context) (addr.IA, error) { return t.ia, nil }
func (t staticSCIONTopology) PortRange(_ context.Context) (uint16, uint16, error) {
	return t.minPort, t.maxPort, nil
}
func (t staticSCIONTopology) Interfaces(_ context.Context) (map[uint16]netip.AddrPort, error) {
	return t.ifaces, nil
}

const scionEndhostPort = 30041

func resolveShimLastHop(p *snet.Packet, ifaces map[uint16]netip.AddrPort) (*net.UDPAddr, error) {
	rpath, ok := p.Path.(snet.RawPath)
	if !ok {
		return nil, fmt.Errorf("unsupported SCION path type %T", p.Path)
	}
	getIface := func(id uint16) (*net.UDPAddr, error) {
		ap, ok := ifaces[id]
		if !ok {
			return nil, fmt.Errorf("unknown SCION interface %d", id)
		}
		return net.UDPAddrFromAddrPort(ap), nil
	}
	switch rpath.PathType {
	case empty.PathType:
		if p.Source.Host.Type() != addr.HostTypeIP {
			return nil, fmt.Errorf("unexpected source host type %s", p.Source.Host.Type())
		}
		port := scionEndhostPort
		if udpPay, ok := p.Payload.(snet.UDPPayload); ok {
			port = int(udpPay.SrcPort)
		}
		return &net.UDPAddr{IP: p.Source.Host.IP().AsSlice(), Port: port}, nil
	case onehop.PathType:
		var path onehop.Path
		if err := path.DecodeFromBytes(rpath.Raw); err != nil {
			return nil, err
		}
		ifID := path.SecondHop.ConsIngress
		if !path.Info.ConsDir {
			ifID = path.SecondHop.ConsEgress
		}
		return getIface(ifID)
	case epic.PathType:
		var path epic.Path
		if err := path.DecodeFromBytes(rpath.Raw); err != nil {
			return nil, err
		}
		infoField, err := path.ScionPath.GetCurrentInfoField()
		if err != nil {
			return nil, err
		}
		hf, err := path.ScionPath.GetCurrentHopField()
		if err != nil {
			return nil, err
		}
		ifID := hf.ConsIngress
		if !infoField.ConsDir {
			ifID = hf.ConsEgress
		}
		return getIface(ifID)
	case scionpath.PathType:
		var path scionpath.Raw
		if err := path.DecodeFromBytes(rpath.Raw); err != nil {
			return nil, err
		}
		infoField, err := path.GetCurrentInfoField()
		if err != nil {
			return nil, err
		}
		hf, err := path.GetCurrentHopField()
		if err != nil {
			return nil, err
		}
		ifID := hf.ConsIngress
		if !infoField.ConsDir {
			ifID = hf.ConsEgress
		}
		return getIface(ifID)
	default:
		return nil, fmt.Errorf("unknown SCION path type %v", rpath.PathType)
	}
}

// readSCIONPacketWithECN reads a SCION packet via ReadMsgUDP (recvmsg) when backed by
// *snet.SCIONPacketConn so Linux IP_RECVTOS / IPV6_TCLASS ECN CE marks are preserved
// alongside SCION shim-dispatcher last-hop resolution.
func readSCIONPacketWithECN(
	pconn snet.PacketConn,
	ifaces map[uint16]netip.AddrPort,
	pkt *snet.Packet,
	ov *net.UDPAddr,
	oobBuf []byte,
) (bool, int64, error) {
	spc, ok := pconn.(*snet.SCIONPacketConn)
	if !ok || spc.Conn == nil {
		err := pconn.ReadFrom(pkt, ov)
		return false, time.Now().UnixNano(), err
	}
	localAddr, _ := spc.LocalAddr().(*net.UDPAddr)
	for {
		pkt.Prepare()
		n, oobn, _, remoteAddr, err := spc.Conn.ReadMsgUDP(pkt.Bytes, oobBuf)
		if err != nil {
			return false, 0, err
		}
		ceMarked, _ := ExtractECNFromOOB(oobBuf[:oobn])
		rxNs, hasTs := ExtractTimestampNsFromOOB(oobBuf[:oobn])
		if !hasTs {
			rxNs = time.Now().UnixNano()
		}
		pkt.Bytes = pkt.Bytes[:n]
		if err := pkt.Decode(); err != nil {
			return false, 0, err
		}
		if _, isSCMP := pkt.Payload.(snet.SCMPPayload); isSCMP {
			if spc.SCMPHandler != nil {
				if err := spc.SCMPHandler.Handle(pkt); err != nil {
					return false, 0, err
				}
			}
			continue
		}
		lastHop := remoteAddr
		if localAddr != nil && remoteAddr != nil &&
			(remoteAddr.IP.Equal(localAddr.IP) || (remoteAddr.IP.IsLoopback() && remoteAddr.Port == scionEndhostPort)) {
			if lh, err := resolveShimLastHop(pkt, ifaces); err == nil && lh != nil {
				lastHop = lh
			}
		}
		if lastHop != nil {
			*ov = *lastHop
		}
		return ceMarked, rxNs, nil
	}
}

// OpenSCIONPacketConn opens a real SCION snet.PacketConn populated with local border-router
// interface mappings and dispatched port range from sciond.
func OpenSCIONPacketConn(ctx context.Context, localAddr string, sd daemon.Connector, scmpH snet.SCMPHandler) (snet.PacketConn, addr.IA, error) {
	localIA, err := sd.LocalIA(ctx)
	if err != nil {
		return nil, 0, err
	}
	ifaces, err := sd.Interfaces(ctx)
	if err != nil {
		return nil, 0, fmt.Errorf("sciond interfaces: %w", err)
	}
	minPort, maxPort, err := sd.PortRange(ctx)
	if err != nil || maxPort == 0 {
		minPort, maxPort = 31000, 65535
	}
	ludp, err := net.ResolveUDPAddr("udp4", localAddr)
	if err != nil {
		return nil, 0, err
	}
	netw := &snet.SCIONNetwork{
		Topology:    staticSCIONTopology{ia: localIA, ifaces: ifaces, minPort: minPort, maxPort: maxPort},
		SCMPHandler: scmpH,
	}
	pconn, err := netw.OpenRaw(ctx, ludp)
	if err != nil {
		return nil, 0, err
	}
	if spc, ok := pconn.(*snet.SCIONPacketConn); ok {
		_ = spc.SetReadBuffer(8 * 1024 * 1024)
		_ = spc.SetWriteBuffer(8 * 1024 * 1024)
		if spc.Conn != nil {
			_ = ConfigureECNSocket(spc.Conn, true, false)
		}
	}
	return pconn, localIA, nil
}

// SCMPAlert captures an unauthenticated SCMP ExternalInterfaceDown notification.
type SCMPAlert struct {
	IA   string
	IFID uint64
}

type scmpHandler struct {
	ch chan SCMPAlert
}

func (h *scmpHandler) Handle(pkt *snet.Packet) error {
	if h == nil || h.ch == nil {
		return nil
	}
	if scmp, ok := pkt.Payload.(snet.SCMPExternalInterfaceDown); ok {
		select {
		case h.ch <- SCMPAlert{IA: scmp.IA.String(), IFID: scmp.Interface}:
		default:
		}
	}
	return nil
}

// RunServer starts a cooperative SAPEX-NG v3.2 SCION UDP/snet echo/reassembly server.
// Uses bounded O(W_rx) sliding-window reassembly, RFC 9000 cumulative+64-bit SACK ACK tracking,
// piggybacked C2 CumFwdTSN skipping, 3-packet compression-proof dispersion, and clean-path ACK return.
func RunServer(ctx context.Context, localAddrStr, sciondAddr string) error {
	sd, err := daemon.NewService(sciondAddr).Connect(ctx)
	if err != nil {
		return fmt.Errorf("sciond connect: %w", err)
	}
	defer sd.Close()
	ifaces, _ := sd.Interfaces(ctx)
	pconn, localIA, err := OpenSCIONPacketConn(ctx, localAddrStr, sd, &scmpHandler{})
	if err != nil {
		return err
	}
	defer pconn.Close()
	go func() {
		<-ctx.Done()
		_ = pconn.Close()
	}()

	const maxServerFlows = 4096
	const maxPathsPerFlow = 128

	type revPathCache struct {
		rpath snet.DataplanePath
		ov    net.UDPAddr
		srcIA addr.IA
	}
	type pairTiming struct {
		t1   int64
		prev int64
		gaps []float64
	}
	type flowRx struct {
		pathTrack map[uint16]*PathAckTracker
		rxWin     *RxWindow
		revPaths  map[uint16]revPathCache
		pairFirst map[uint32]pairTiming
		lastSeen  time.Time
	}
	flows := make(map[string]*flowRx)
	replyPather := snet.DefaultReplyPather{}
	ackBuf := make([]byte, HeaderLen)
	oobBuf := make([]byte, 256)
	rxCount := 0

	_ = localIA
	errLogged := 0
	for {
		var pkt snet.Packet
		var ov net.UDPAddr
		ceMarked, rxNs, err := readSCIONPacketWithECN(pconn, ifaces, &pkt, &ov, oobBuf)
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			if errLogged < 5 {
				fmt.Fprintf(os.Stderr, "server ReadFrom err: %v\n", err)
				errLogged++
			}
			continue
		}
		udpPay, ok := pkt.Payload.(snet.UDPPayload)
		if !ok {
			if errLogged < 5 {
				fmt.Fprintf(os.Stderr, "server non-UDP payload: %T\n", pkt.Payload)
				errLogged++
			}
			continue
		}
		h, ok := DecodeHeader(udpPay.Payload)
		if !ok {
			if errLogged < 5 {
				fmt.Fprintf(os.Stderr, "server bad hdr len=%d\n", len(udpPay.Payload))
				errLogged++
			}
			continue
		}
		rxNow := time.Now()
		rxCount++
		if rxCount%2000 == 0 && len(flows) > 16 {
			for k, v := range flows {
				if rxNow.Sub(v.lastSeen) > 30*time.Second {
					delete(flows, k)
				}
			}
		}
		fk := fmt.Sprintf("flow:%d", h.FlowTag)
		if h.FlowTag == 0 {
			fk = fmt.Sprintf("%s:%d:0", pkt.Source.IA, udpPay.SrcPort)
		}
		fr, exists := flows[fk]
		if !exists {
			if len(flows) >= maxServerFlows {
				oldestKey := ""
				oldestTime := rxNow
				for k, v := range flows {
					if rxNow.Sub(v.lastSeen) > 10*time.Second {
						delete(flows, k)
					} else if oldestKey == "" || v.lastSeen.Before(oldestTime) {
						oldestKey = k
						oldestTime = v.lastSeen
					}
				}
				if len(flows) >= maxServerFlows && oldestKey != "" {
					delete(flows, oldestKey)
				}
			}
			fr = &flowRx{
				pathTrack: make(map[uint16]*PathAckTracker, 8),
				rxWin:     NewRxWindow(defaultMaxOOO),
				revPaths:  make(map[uint16]revPathCache, 8),
				pairFirst: make(map[uint32]pairTiming, 16),
			}
			flows[fk] = fr
		}
		fr.lastSeen = rxNow

		rawP, ok := pkt.Path.(snet.RawPath)
		if !ok {
			continue
		}
		rpath, err := replyPather.ReplyPath(rawP)
		if err != nil {
			if errLogged < 5 {
				fmt.Fprintf(os.Stderr, "server ReplyPath err: %v\n", err)
				errLogged++
			}
			continue
		}
		ovCopy := ov
		if _, hasRP := fr.revPaths[h.PathIdx]; !hasRP && len(fr.revPaths) >= maxPathsPerFlow {
			for evK := range fr.revPaths {
				delete(fr.revPaths, evK)
				break
			}
		}
		fr.revPaths[h.PathIdx] = revPathCache{rpath: rpath, ov: ovCopy, srcIA: pkt.Source.IA}

		var ackFlags byte
		if ceMarked {
			ackFlags |= FlagECN
		}
		var dispNs uint32
		var ackCum, ackMask, hiPN uint64
		switch h.Type {
		case PktShadowProbe:
			ackFlags |= FlagShadowAck
		case PktProbePair1:
			fr.pairFirst[h.PairID] = pairTiming{t1: rxNs, prev: rxNs}
			if len(fr.pairFirst) > 512 {
				for k := range fr.pairFirst {
					delete(fr.pairFirst, k)
					if len(fr.pairFirst) <= 256 {
						break
					}
				}
			}
			continue
		case PktProbePad:
			if pt, ok := fr.pairFirst[h.PairID]; ok && pt.t1 > 0 && rxNs > pt.prev {
				pt.gaps = append(pt.gaps, float64(rxNs-pt.prev))
				pt.prev = rxNs
				fr.pairFirst[h.PairID] = pt
			}
			continue
		case PktProbePair2:
			ackFlags |= FlagShadowAck
			if pt, ok := fr.pairFirst[h.PairID]; ok {
				delete(fr.pairFirst, h.PairID)
				if pt.t1 > 0 && rxNs > pt.t1 {
					totalDiff := rxNs - pt.t1
					if totalDiff < 1e9 {
						if rxNs > pt.prev {
							pt.gaps = append(pt.gaps, float64(rxNs-pt.prev))
						}
						nGaps := len(pt.gaps)
						if nGaps < 1 {
							nGaps = 1
						}
						// Exact Pathrate packet-train dispersion: max(mean_gap, median_gap)
						// resists single-router userspace preemption compression across multi-hop SCION paths.
						meanGap := float64(totalDiff) / float64(nGaps)
						eff := meanGap
						if len(pt.gaps) >= 3 {
							sort.Float64s(pt.gaps)
							medGap := pt.gaps[len(pt.gaps)/2]
							if medGap > eff {
								eff = medGap
							}
						} else if len(pt.gaps) == 2 {
							mx := math.Max(pt.gaps[0], pt.gaps[1])
							if 0.75*mx > eff {
								eff = 0.75 * mx
							}
						}
						dispNs = uint32(eff)
						ackFlags |= FlagHasDisp
					}
				}
			}
		default:
			pt, ok := fr.pathTrack[h.PathIdx]
			if !ok {
				if len(fr.pathTrack) >= maxPathsPerFlow {
					for evK := range fr.pathTrack {
						delete(fr.pathTrack, evK)
						break
					}
				}
				pt = NewPathAckTracker()
				fr.pathTrack[h.PathIdx] = pt
			}
			if h.AckCumPathSeq > 0 {
				pt.AdvanceFloor(h.AckCumPathSeq)
			}
			pt.OnPathSeq(h.PathSeq)
			ackCum = pt.CumPathSeq
			ackMask = pt.AckMask64
			hiPN = pt.HiPathSeq
			if (h.Flags&FlagHasFwdTSN) != 0 && h.CumFwdTSN > 0 {
				fr.rxWin.AdvanceFwdTSN(h.CumFwdTSN)
			}
			fr.rxWin.OnPacket(h.StreamSeq)
		}

		outPath := rpath
		outOv := ovCopy
		if h.ReplyHint != ReplyHintSymmetric {
			if alt, ok := fr.revPaths[h.ReplyHint]; ok && alt.srcIA == pkt.Source.IA {
				outPath = alt.rpath
				outOv = alt.ov
			}
		}

		ackHdr := WireHeader{
			Version:       WireVersion,
			Type:          PktAck,
			Flags:         ackFlags,
			TrafficClass:  h.TrafficClass,
			PathIdx:       h.PathIdx,
			ReplyHint:     ReplyHintSymmetric,
			FlowTag:       h.FlowTag,
			DeadlineRelMs: h.DeadlineRelMs,
			StreamSeq:     h.StreamSeq,
			PathSeq:       h.PathSeq,
			AckCumPathSeq: ackCum,
			AckMask64:     ackMask,
			HiPathSeq:     hiPN,
			RcvNxt:        fr.rxWin.RcvNxt,
			CumFwdTSN:     h.CumFwdTSN,
			TxTimeNs:      h.TxTimeNs,
			RxTimeNs:      rxNs,
			CreateTimeNs:  h.CreateTimeNs,
			Nonce:         h.Nonce,
			PayloadBytes:  h.PayloadBytes,
			PairID:        h.PairID,
			PairDispNs:    dispNs,
		}
		ackHdr.Encode(ackBuf)
		ackPkt := snet.Packet{
			PacketInfo: snet.PacketInfo{
				Destination: pkt.Source,
				Source:      pkt.Destination,
				Path:        outPath,
				Payload: snet.UDPPayload{
					SrcPort: udpPay.DstPort,
					DstPort: udpPay.SrcPort,
					Payload: append([]byte(nil), ackBuf...),
				},
			},
		}
		if err := pconn.WriteTo(&ackPkt, &outOv); err != nil && errLogged < 5 {
			fmt.Fprintf(os.Stderr, "server WriteTo err: %v\n", err)
			errLogged++
		}
	}
}

// TransferOptions configures a real SCION multipath client transfer driven by SAPEX-NG v4.1.
type TransferOptions struct {
	LocalAddr      string
	RemoteAddr     string
	SciondAddr     string
	LocalAddr2     string  // Optional secondary physical NIC UDP address (dual-NIC multi-homing)
	SciondAddr2    string  // Optional secondary SrcAS SCION daemon gRPC address
	NoIfaceAware   bool    // Single-factor ablation: disable v4.1 Tier-A interface-aware SBD
	SlowVetoThresh float64 // Optional override for v4.1 multi-scale passive veto threshold (<=0 -> default 0.36)
	Algo           string  // "sapex-v4", "sapex-ng", "sapex-v4-olia", "mp-bbrv3-uncoupled", "mpquic-olia", "single-path", "static-ecmp"
	Mode          string // "cc" or "cbr"
	Intent        string // Legacy alias for TrafficClass ("auto", "interactive", "bulk", "datagram")
	TrafficClass  string // "auto", "interactive", "media", "bulk", "scavenger", "cbr"
	CoexProfile   string // Internal/benchmark only: "auto" (default), "cubic-strict", "bbr-competitive"
	ScmpPolicy    string // "off" (zero-trust default), "advisory"
	L4SCapable    bool
	DeadlineMs    int // >0 enables C2 DeadlinePartial drop-before-send + CumFwdTSN skipping
	AllowRxTS     *bool
	AllowECN      *bool
	AllowPeerCoop *bool
	NumPackets    int
	PacketSize    int
	RwndPackets   int
	KMax          int
	CBRMbps       float64
	DurationSec   float64
	WarmupSec     float64
	SpoofAtSec    float64
	Seed          int64
}

// TransferReport summarizes real SCION wire-level measurements.
type TransferReport struct {
	Algo              string             `json:"algo"`
	Mode              string             `json:"mode"`
	TrafficClass      string             `json:"traffic_class"`
	Intent            string             `json:"intent"`
	ScmpPolicy        string             `json:"scmp_policy"`
	NumPaths          int                `json:"num_paths"`
	ActivePaths       int                `json:"active_paths"`
	Completed          bool               `json:"completed"`
	FctMs              float64            `json:"fct_ms"`
	GoodputMbps        float64            `json:"goodput_mbps"`
	SteadyGoodputMbps  float64            `json:"steady_goodput_mbps"`
	InOrderGoodputMbps float64            `json:"in_order_goodput_mbps"`
	NetAppGoodputMbps  float64            `json:"net_app_goodput_mbps"`
	SentPackets        int64              `json:"sent_packets"`
	AckedPackets      int64              `json:"acked_packets"`
	LostPackets       int64              `json:"lost_packets"`
	DeadlineDrops     int64              `json:"deadline_drops"`
	LossPct           float64            `json:"loss_pct"`
	AvgRttMs          float64            `json:"avg_rtt_ms"`
	P95RttMs          float64            `json:"p95_rtt_ms"`
	EcnMarks          int64              `json:"ecn_marks"`
	L4SFallback       bool               `json:"l4s_fallback"`
	CbrFinalScale     float64            `json:"cbr_final_scale"`
	ProbeBytes        int64              `json:"probe_bytes"`
	ProbePct          float64            `json:"probe_pct"`
	RwndStallMs       float64            `json:"rwnd_stall_ms"`
	PathSharesPct     map[string]float64 `json:"path_shares_pct"`
	LockInEpochs           int                `json:"lockin_epochs"`
	LockInConfirm          int                `json:"lockin_confirmations"`
	SbdActiveConfirm       int                `json:"sbd_active_confirmations"`
	SbdPassiveConfirm      int                `json:"sbd_passive_confirmations"`
	SbdExonerated          int                `json:"sbd_exonerated"`
	SbdSoftExon            int                `json:"sbd_soft_exonerated"`
	SbdSoftVetoes          int                `json:"sbd_soft_vetoes"`
	SbdSoftRevokes         int                `json:"sbd_soft_revokes"`
	LockInSBL              int                `json:"lockin_sbl_detections"`
	P3Exons                int                `json:"p3_exons"`
	P3Revokes              int                `json:"p3_revokes"`
	SpoofsRejected    int                `json:"spoofs_rejected"`
	CausalFailovers   int                `json:"causal_failovers"`
	DecisionAvgUs          float64            `json:"decision_avg_us"`
	DecisionP95Us          float64            `json:"decision_p95_us"`
	DecisionP99Us          float64            `json:"decision_p99_us"`
	DecisionDiscoveryAvgUs float64            `json:"decision_discovery_avg_us"`
	DecisionSteadyAvgUs    float64            `json:"decision_steady_avg_us"`
	DecisionSteadyP95Us    float64            `json:"decision_steady_p95_us"`
	DecisionSteadyP99Us    float64            `json:"decision_steady_p99_us"`
	ControllerMemKB        float64            `json:"controller_mem_kb"`
}

// ScalePairBandwidthMbps computes packet-pair bandwidth from 3-packet compression-proof dispersion.
// Scaled for 5 Mbps .. 100 Gbps links (min dispersion 200 ns so 512B+150B=662B v4core probes
// accurately measure up to 26.5 Gbps and 1200B+150B probes up to 54 Gbps).
func ScalePairBandwidthMbps(pairSizeBytes int, dispNs uint32) float64 {
	if dispNs < 200 {
		return 0.0
	}
	wireBytes := float64(pairSizeBytes + 150) // payload + SCION/UDP framing
	dispSec := float64(dispNs) / 1e9
	est := (wireBytes * 8.0) / (dispSec * 1e6)
	if est <= 0.05 || est > 100000.0 {
		return 0.0
	}
	return est
}

// resolveLocalIfaceIndex maps a local IP address to its Linux/OS non-loopback net.Interface.Index (>=1), or 0 if unmatched/unspecified/loopback.
func resolveLocalIfaceIndex(ip net.IP) uint32 {
	if ip == nil || ip.IsUnspecified() || ip.IsLoopback() {
		return 0
	}
	ifaces, err := net.Interfaces()
	if err != nil {
		return 0
	}
	for _, ifc := range ifaces {
		if (ifc.Flags & net.FlagLoopback) != 0 {
			continue
		}
		addrs, err := ifc.Addrs()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			if ipn, ok := a.(*net.IPNet); ok && ipn.IP.Equal(ip) {
				if ifc.Index > 0 {
					return uint32(ifc.Index)
				}
			}
		}
	}
	return 0
}

// RunTransfer executes a real SCION UDP/snet multipath transfer driven by SAPEX-NG v4.1.
func RunTransfer(ctx context.Context, opts TransferOptions) (TransferReport, error) {
	if opts.PacketSize <= HeaderLen {
		opts.PacketSize = 1200
	}
	if opts.KMax <= 0 {
		opts.KMax = 4
	}
	if opts.DurationSec <= 0 {
		opts.DurationSec = 15.0
	}
	if opts.Mode == "" {
		opts.Mode = "cc"
	}
	if opts.Algo == "" {
		opts.Algo = "sapex-ng"
	}

	type scionEndpoint struct {
		sd            daemon.Connector
		pconn         snet.PacketConn
		underlayUDP   *net.UDPConn
		localIA       addr.IA
		localAddrPort *net.UDPAddr
		srcHost       addr.Host
		ifaceID       uint32
	}
	scmpCh := make(chan SCMPAlert, 64)
	openEndpoint := func(localAddr, sciondAddr string) (*scionEndpoint, error) {
		sdConn, err := daemon.NewService(sciondAddr).Connect(ctx)
		if err != nil {
			return nil, fmt.Errorf("sciond connect (%s): %w", sciondAddr, err)
		}
		pc, lia, err := OpenSCIONPacketConn(ctx, localAddr, sdConn, &scmpHandler{ch: scmpCh})
		if err != nil {
			sdConn.Close()
			return nil, err
		}
		var uUDP *net.UDPConn
		if spc, ok := pc.(*snet.SCIONPacketConn); ok && spc.Conn != nil {
			uUDP = spc.Conn
			if opts.AllowECN != nil && !*opts.AllowECN {
				_ = SetSocketECN(uUDP, ECNNotECT)
			} else if opts.L4SCapable {
				_ = SetSocketECN(uUDP, ECNECT1)
			}
		}
		lap := pc.LocalAddr().(*net.UDPAddr)
		lip, _ := netip.ParseAddr(lap.IP.String())
		if !lip.IsValid() {
			lip = netip.MustParseAddr("127.0.0.1")
		}
		// Never fabricate distinct interface IDs: verbatim OS ifindex (0 if unspecified/loopback/unresolved).
		// Two IPs sharing one NIC yield equal ifindex -> Layer-0 IsTierADisjoint fails closed!
		ifID := resolveLocalIfaceIndex(lap.IP)
		return &scionEndpoint{
			sd:            sdConn,
			pconn:         pc,
			underlayUDP:   uUDP,
			localIA:       lia,
			localAddrPort: lap,
			srcHost:       addr.HostIP(lip),
			ifaceID:       ifID,
		}, nil
	}

	if (opts.LocalAddr2 != "") != (opts.SciondAddr2 != "") {
		return TransferReport{}, fmt.Errorf("dual-NIC mode requires both -local2 and -sciond2 (got local2=%q sciond2=%q)", opts.LocalAddr2, opts.SciondAddr2)
	}
	dualNic := (opts.LocalAddr2 != "" && opts.SciondAddr2 != "")
	ep0, err := openEndpoint(opts.LocalAddr, opts.SciondAddr)
	if err != nil {
		return TransferReport{}, err
	}
	defer ep0.sd.Close()
	defer ep0.pconn.Close()

	endpoints := []*scionEndpoint{ep0}
	var ep1 *scionEndpoint
	if dualNic {
		ep1, err = openEndpoint(opts.LocalAddr2, opts.SciondAddr2)
		if err != nil {
			return TransferReport{}, err
		}
		defer ep1.sd.Close()
		defer ep1.pconn.Close()
		endpoints = append(endpoints, ep1)
	}
	l4sSocketDropped := false
	remote, err := snet.ParseUDPAddr(opts.RemoteAddr)
	if err != nil {
		return TransferReport{}, err
	}
	fetchAllDescs := func(qCtx context.Context) ([]*graph.PathDescriptor, map[string]*scionEndpoint, error) {
		var combined []*graph.PathDescriptor
		epMap := make(map[string]*scionEndpoint)
		seenID := make(map[string]bool)
		for _, ep := range endpoints {
			var spaths []snet.Path
			if remote.IA == ep.localIA {
				spaths = []snet.Path{snetpath.Path{
					Src:           ep.localIA,
					Dst:           remote.IA,
					DataplanePath: snetpath.Empty{},
					NextHop:       remote.Host,
					Meta: snet.PathMetadata{
						MTU:    1472,
						Expiry: time.Now().Add(time.Hour),
					},
				}}
			} else {
				var perr error
				spaths, perr = ep.sd.Paths(qCtx, remote.IA, ep.localIA, daemon.PathReqFlags{Refresh: true})
				if perr != nil || len(spaths) == 0 {
					continue
				}
			}
			ds := ExtractDescriptors(spaths)
			for _, d := range ds {
				if dualNic {
					d.LocalIfaceID = ep.ifaceID
				}
				if !seenID[d.ID] {
					seenID[d.ID] = true
					epMap[d.ID] = ep
					combined = append(combined, d)
				}
			}
		}
		if len(combined) == 0 {
			return nil, nil, fmt.Errorf("no SCION paths to %s", remote.IA)
		}
		sort.Slice(combined, func(i, j int) bool {
			if len(combined[i].DirEdges) != len(combined[j].DirEdges) {
				return len(combined[i].DirEdges) < len(combined[j].DirEdges)
			}
			return combined[i].ID < combined[j].ID
		})
		return combined, epMap, nil
	}
	allDescs, epByPathID, err := fetchAllDescs(ctx)
	if err != nil {
		return TransferReport{}, err
	}
	// Socket TX dispatch is strictly decoupled from LocalIfaceID: always route via the owning scionEndpoint.
	epForPathLocked := func(pathID string) *scionEndpoint {
		if ep, ok := epByPathID[pathID]; ok && ep != nil {
			return ep
		}
		return ep0
	}
	filterBaselineDescs := func(in []*graph.PathDescriptor) []*graph.PathDescriptor {
		switch opts.Algo {
		case "single-path":
			if len(in) > 1 {
				return in[:1]
			}
		case "mpquic-olia-firstk":
			if len(in) > opts.KMax {
				return in[:opts.KMax]
			}
		}
		// sapex-ng, sapex-ng-olia, mpquic-olia, and static-ecmp ALL receive the full sciond catalog
		// so EngineMPQUIC_OLIA's canonical static greedy edge-disjoint selector runs fairly (matching Phase 2 ns-3).
		return in
	}
	descs := filterBaselineDescs(allDescs)
	totalDiscoveredPaths := len(allDescs)
	dstIP, _ := netip.ParseAddr(remote.Host.IP.String())
	dstHost := addr.HostIP(dstIP)

	// Build SAPEX-NG v4.1 controller config
	v4cfg := controller.DefaultV4Config()
	v4cfg.Core.KMax = opts.KMax
	tcStr := opts.TrafficClass
	if tcStr == "" {
		tcStr = opts.Intent
	}
	v4cfg.Core.TrafficClass = v4core.ParseTrafficClass(tcStr)
	v4cfg.Core.EnableSCMP = (opts.ScmpPolicy == "advisory")
	v4cfg.Core.L4SCapable = opts.L4SCapable
	if opts.AllowRxTS != nil {
		v4cfg.Core.AllowRxTS = *opts.AllowRxTS
	}
	if opts.AllowECN != nil {
		v4cfg.Core.AllowECN = *opts.AllowECN
	}
	if opts.AllowPeerCoop != nil {
		v4cfg.Core.AllowPeerCoop = *opts.AllowPeerCoop
	}
	if opts.NoIfaceAware {
		v4cfg.Core.RK.EnableIfaceAwareSbd = false
	}
	if opts.SlowVetoThresh > 0.0 {
		v4cfg.Core.RK.SlowVetoThresh = opts.SlowVetoThresh
	}
	if opts.Seed != 0 {
		v4cfg.Core.Seed = uint32(opts.Seed)
	}

	isSAPEXNG := (opts.Algo == "sapex-v4" || opts.Algo == "sapex-ng" ||
		opts.Algo == "sapex-v4-olia" || opts.Algo == "sapex-ng-olia" ||
		opts.Algo == "rfc8382-sbd" || opts.Algo == "dpp-v32")
	isStaticBaseline := false
	switch opts.Algo {
	case "sapex-v4", "sapex-ng":
		v4cfg.Core.CcEngine = v4core.EngineSapexV4Cluster
	case "sapex-v4-olia", "sapex-ng-olia":
		v4cfg.Core.CcEngine = v4core.EngineSapexV4ExtOlia
	case "rfc8382-sbd":
		v4cfg.Core.CcEngine = v4core.EngineSapexV4Cluster
		v4cfg.Core.SbdAlgo = v4core.SbdRfc8382
	case "dpp-v32":
		v4cfg.Core.CcEngine = v4core.EngineSapexV4Cluster
		v4cfg.Core.CurationAlgo = v4core.CurationDppV32
	case "mp-bbrv3-uncoupled":
		v4cfg.Core.CcEngine = v4core.EngineMPBBRv3Uncoupled
		v4cfg.Core.SbdAlgo = v4core.SbdDisabled
		v4cfg.Core.RK.EnablePeeling = false
		v4cfg.Core.RK.EnableWrxGate = false
		v4cfg.Core.RK.EnableP2Handover = false
		isStaticBaseline = true
	case "mpquic-olia", "olia-mp", "mpquic-olia-firstk":
		v4cfg.Core.CcEngine = v4core.EngineMPQUICOLIA
		v4cfg.Core.SbdAlgo = v4core.SbdDisabled
		v4cfg.Core.RK.EnablePeeling = false
		v4cfg.Core.RK.EnableWrxGate = false
		v4cfg.Core.RK.EnableP2Handover = false
		isStaticBaseline = true
	case "mp-balia":
		v4cfg.Core.CcEngine = v4core.EngineMPBALIA
		v4cfg.Core.SbdAlgo = v4core.SbdDisabled
		v4cfg.Core.RK.EnablePeeling = false
		v4cfg.Core.RK.EnableWrxGate = false
		v4cfg.Core.RK.EnableP2Handover = false
		isStaticBaseline = true
	case "mp-wvegas":
		v4cfg.Core.CcEngine = v4core.EngineMPWVegas
		v4cfg.Core.SbdAlgo = v4core.SbdDisabled
		v4cfg.Core.RK.EnablePeeling = false
		v4cfg.Core.RK.EnableWrxGate = false
		v4cfg.Core.RK.EnableP2Handover = false
		isStaticBaseline = true
	case "single-path":
		v4cfg.Core.KMax = 1
		v4cfg.Core.SbdAlgo = v4core.SbdDisabled
		v4cfg.Core.RK.EnableP2Handover = false
	case "static-ecmp":
		// Genuine probe-free static edge-disjoint ECMP (equal round-robin across ready subflows)
		v4cfg.Core.CcEngine = v4core.EngineMPQUICOLIA
		v4cfg.Core.SbdAlgo = v4core.SbdDisabled
		v4cfg.Core.RK.EnablePeeling = false
		v4cfg.Core.RK.EnableWrxGate = false
		v4cfg.Core.RK.EnableP2Handover = false
		v4cfg.Core.AllowPeerCoop = false
		isStaticBaseline = true
	}

	tStart := time.Now()
	ctrl := controller.NewV4Controller(v4cfg, tStart)
	defer ctrl.Close()
	ctrl.SetCandidates(descs)

	// Map PathID <-> uint16 wire index
	var mu sync.Mutex
	descByIdx := make([]*graph.PathDescriptor, 0, len(descs)+64)
	idxByID := make(map[string]uint16, len(descs)+64)
	for _, d := range descs {
		idx := uint16(len(descByIdx))
		descByIdx = append(descByIdx, d)
		idxByID[d.ID] = idx
	}

	type inflightRec struct {
		txMs         float64
		streamSeq    uint64
		createTimeNs int64
		size         int
	}
	type subflowRT struct {
		desc            *graph.PathDescriptor
		idx             uint16
		cwnd            float64
		pacingRateBms   float64
		modFactor       float64
		srttMs          float64
		rttvarMs        float64
		minRttMs        float64
		latestRttMs     float64
		hasMinOwd       bool
		minRelOwdMs     float64
		fwdQueueMs      float64
		deliveryRateBms float64
		delivEst        v4core.TimeBucketDeliveryEstimator
		nextSendMs      float64
		nextPN          uint64
		finalizedFloor  uint64
		inflight        map[uint64]inflightRec
		consecPTO       int
		lastPtoMs       float64
		lastAckMs       float64
		totalAcked      uint64
		totalLost       uint64
		sentPkts        int64
	}
	sfs := make(map[string]*subflowRT, len(descs))
	ensureSF := func(d *graph.PathDescriptor) *subflowRT {
		if sf, ok := sfs[d.ID]; ok {
			return sf
		}
		sf := &subflowRT{
			desc:            d,
			idx:             idxByID[d.ID],
			cwnd:            10.0,
			pacingRateBms:   300.0,
			modFactor:       1.0,
			srttMs:          40.0,
			rttvarMs:        10.0,
			minRttMs:        40.0,
			latestRttMs:     40.0,
			deliveryRateBms: 300.0,
			delivEst:        v4core.NewTimeBucketDeliveryEstimator(20.0, 64),
			nextPN:          1,
			inflight:        make(map[uint64]inflightRec, 128),
		}
		sfs[d.ID] = sf
		return sf
	}

	sendRawOn := func(ep *scionEndpoint, sp snet.Path, payload []byte) error {
		nh := sp.UnderlayNextHop()
		if nh == nil && remote.IA == ep.localIA {
			nh = remote.Host
		}
		if nh == nil {
			return fmt.Errorf("nil underlay next hop")
		}
		pkt := snet.Packet{
			PacketInfo: snet.PacketInfo{
				Destination: snet.SCIONAddress{IA: remote.IA, Host: dstHost},
				Source:      snet.SCIONAddress{IA: ep.localIA, Host: ep.srcHost},
				Path:        sp.Dataplane(),
				Payload: snet.UDPPayload{
					SrcPort: uint16(ep.localAddrPort.Port),
					DstPort: uint16(remote.Host.Port),
					Payload: payload,
				},
			},
		}
		return ep.pconn.WriteTo(&pkt, nh)
	}

	nowMs := func() float64 { return float64(time.Since(tStart).Nanoseconds()) / 1e6 }
	flowTag := uint16(1 + uint64(time.Now().UnixNano()^(opts.Seed*2654435761))%65534)
	isCBR := (opts.Mode == "cbr")
	hasDeadline := (opts.DeadlineMs > 0)
	deadlineNs := int64(opts.DeadlineMs) * 1_000_000
	tcByte := byte(v4cfg.Core.TrafficClass)
	numPktsU64 := uint64(0)
	if opts.NumPackets > 0 {
		numPktsU64 = uint64(opts.NumPackets)
	}

	maxWin := opts.RwndPackets * 4
	if maxWin < defaultMaxOOO {
		maxWin = defaultMaxOOO
	}
	txWin := NewTxWindow(maxWin)

	type retxEntry struct {
		seq          uint64
		createTimeNs int64
	}
	var (
		activeAdmitted  []*graph.PathDescriptor
		activeWeights   = make(map[string]float64)
		sentDataPkts    int64
		cbrAckedPkts    int64
		lostDataPkts    int64
		deadlineDrops   int64
		ecnMarks        int64
		warmupCaptured  bool
		ackedAtWarmup   int64
		probeBytesSent  int64
		rttSumMs        float64
		rttCnt          int64
		rttSamples      []float64
		rttRng          = rand.New(rand.NewSource(int64(v4cfg.Core.Seed) + 9973))
		ecmpRRIdx       int
		rwndStallMs     float64
		causalFailovers int
		spoofsRejected  int
		decisionUs      []float64
		decisionDiscUs  []float64
		decisionStdyUs  []float64

		retxQ   []retxEntry
		retxSet = make(map[uint64]struct{})

		nextNonce uint32 = 1
		nextPair  uint32 = 1
		pendingProbes = make(map[uint32]struct {
			desc     *graph.PathDescriptor
			sentMs   float64
			pairSize int
		})
	)

	type queuedProbe struct {
		ep  *scionEndpoint
		sp  snet.Path
		pkt [][]byte
	}
	probeTxCh := make(chan queuedProbe, 128)
	ackWakeCh := make(chan struct{}, 1)
	runCtx, runCancel := context.WithCancel(ctx)
	defer runCancel()
	var done atomic.Bool
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		for !done.Load() {
			select {
			case <-runCtx.Done():
				return
			case qp := <-probeTxCh:
				tx := time.Now().UnixNano()
				nh := qp.sp.UnderlayNextHop()
				ep := qp.ep
				if ep == nil {
					ep = ep0
				}
				if ep.underlayUDP != nil && nh != nil && len(qp.pkt) > 1 {
					// Pre-serialize all packet-pair frames before the tight WriteToUDP burst
					// to eliminate gopacket serialization jitter between pair frames.
					rawFrames := make([][]byte, 0, len(qp.pkt))
					for _, b := range qp.pkt {
						StampTxTimeNs(b, tx)
						pkt := snet.Packet{
							PacketInfo: snet.PacketInfo{
								Destination: snet.SCIONAddress{IA: remote.IA, Host: dstHost},
								Source:      snet.SCIONAddress{IA: ep.localIA, Host: ep.srcHost},
								Path:        qp.sp.Dataplane(),
								Payload: snet.UDPPayload{
									SrcPort: uint16(ep.localAddrPort.Port),
									DstPort: uint16(remote.Host.Port),
									Payload: b,
								},
							},
						}
						if err := pkt.Serialize(); err == nil {
							rawFrames = append(rawFrames, append([]byte(nil), pkt.Bytes...))
						}
					}
					for _, raw := range rawFrames {
						_, _ = ep.underlayUDP.WriteToUDP(raw, nh)
					}
				} else {
					for _, b := range qp.pkt {
						StampTxTimeNs(b, tx)
						_ = sendRawOn(ep, qp.sp, b)
					}
				}
				select {
				case <-runCtx.Done():
					return
				case <-time.After(2500 * time.Microsecond):
				}
			case <-time.After(30 * time.Millisecond):
			}
		}
	}()

	emitProbesLocked := func(reqs []controller.V3ProbeRequest, tNow float64) {
		for _, pr := range reqs {
			sp, ok := pr.Desc.UserData.(snet.Path)
			if !ok || sp == nil {
				continue
			}
			pidx, ok := idxByID[pr.Desc.ID]
			if !ok {
				continue
			}
			nonce := nextNonce
			nextNonce++
			if pr.PacketPair {
				// Symmetric 4-packet 1024B Pathrate dispersion train (3 gaps -> max(mean, median))
				// matching ns-3 SapexSenderApp/SapexReceiverApp and resisting single-router preemption compression.
				pairSz := pr.PairSize
				if pairSz < 1024 {
					pairSz = 1024
				}
				if opts.PacketSize > HeaderLen && pairSz > opts.PacketSize {
					pairSz = opts.PacketSize
				}
				pid := nextPair
				nextPair++
				b1 := make([]byte, pairSz)
				bPad1 := make([]byte, pairSz)
				bPad2 := make([]byte, pairSz)
				b2 := make([]byte, pairSz)
				tx := time.Now().UnixNano()
				WireHeader{Version: WireVersion, Type: PktProbePair1, TrafficClass: tcByte, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(b1)
				WireHeader{Version: WireVersion, Type: PktProbePad, TrafficClass: tcByte, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(bPad1)
				WireHeader{Version: WireVersion, Type: PktProbePad, TrafficClass: tcByte, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(bPad2)
				WireHeader{Version: WireVersion, Type: PktProbePair2, TrafficClass: tcByte, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(b2)
				select {
				case probeTxCh <- queuedProbe{ep: epForPathLocked(pr.Desc.ID), sp: sp, pkt: [][]byte{b1, bPad1, bPad2, b2}}:
					pendingProbes[nonce] = struct {
						desc     *graph.PathDescriptor
						sentMs   float64
						pairSize int
					}{desc: pr.Desc, sentMs: tNow, pairSize: pairSz}
					probeBytesSent += int64(4 * pairSz)
				default:
				}
			} else {
				b := make([]byte, HeaderLen)
				WireHeader{Version: WireVersion, Type: PktShadowProbe, TrafficClass: tcByte, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: time.Now().UnixNano(), Nonce: nonce, PayloadBytes: HeaderLen}.Encode(b)
				select {
				case probeTxCh <- queuedProbe{ep: epForPathLocked(pr.Desc.ID), sp: sp, pkt: [][]byte{b}}:
					pendingProbes[nonce] = struct {
						desc     *graph.PathDescriptor
						sentMs   float64
						pairSize int
					}{desc: pr.Desc, sentMs: tNow, pairSize: HeaderLen}
					probeBytesSent += HeaderLen
				default:
				}
			}
		}
	}

	buildSFsMapLocked := func() map[string]v4core.SubflowRuntime {
		m := make(map[string]v4core.SubflowRuntime, len(sfs))
		for id, sf := range sfs {
			m[id] = v4core.SubflowRuntime{
				Inflight:        uint32(len(sf.inflight)),
				MaxCwnd:         200000,
				PktBytes:        uint32(opts.PacketSize),
				SRTTMs:          sf.srttMs,
				MinRTTMs:        sf.minRttMs,
				LatestRTTMs:     sf.latestRttMs,
				TotalAcked:      sf.totalAcked,
				DeliveryRateBMs: sf.deliveryRateBms,
			}
		}
		return m
	}

	remFlowPktsLocked := func() uint64 {
		if numPktsU64 == 0 {
			return 0
		}
		if txWin.AckedCount >= numPktsU64 {
			return 1
		}
		return numPktsU64 - txWin.AckedCount
	}

	syncClusterCCLocked := func(tNow float64) {
		if isCBR {
			return
		}
		for _, ad := range activeAdmitted {
			if sf2, ok := sfs[ad.ID]; ok {
				cCwnd, cRate, _, _ := ctrl.CCStateSnapshot(ad.ID, tNow)
				if cCwnd > 0 {
					sf2.cwnd = cCwnd
				}
				if cRate > 0 {
					sf2.pacingRateBms = cRate
				}
				sf2.modFactor = ctrl.GetPacingModFactor(ad.ID, tNow)
			}
		}
	}

	runTickUnlocked := func(tNow float64) {
		mu.Lock()
		sfsMap := buildSFsMapLocked()
		sentSnap := uint64(sentDataPkts)
		remSnap := remFlowPktsLocked()
		probeSnap := uint64(probeBytesSent)
		mu.Unlock()

		// Execute ctrl.Tick outside global transport mu (V4Controller holds its own v.mu),
		// eliminating ACK/TX stall spikes during 200 ms curation & SBD ticks!
		t0 := time.Now()
		tr := ctrl.Tick(
			tNow, isCBR, hasDeadline, opts.CBRMbps,
			uint32(opts.RwndPackets), uint32(opts.PacketSize),
			sentSnap, remSnap, probeSnap, sfsMap,
		)
		dtUs := float64(time.Since(t0).Nanoseconds()) / 1e3

		mu.Lock()
		if len(decisionUs) < 10000 {
			decisionUs = append(decisionUs, dtUs)
		}
		if tNow < 4000.0 {
			if len(decisionDiscUs) < 5000 {
				decisionDiscUs = append(decisionDiscUs, dtUs)
			}
		} else {
			if len(decisionStdyUs) < 10000 {
				decisionStdyUs = append(decisionStdyUs, dtUs)
			}
		}
		activeAdmitted = tr.Admitted
		activeWeights = tr.Weights
		if opts.Algo == "static-ecmp" && len(activeAdmitted) > 0 {
			w := 1.0 / float64(len(activeAdmitted))
			for _, d := range activeAdmitted {
				activeWeights[d.ID] = w
			}
		}
		for _, d := range activeAdmitted {
			sf := ensureSF(d)
			cw, rate, l4sFb, _ := ctrl.CCStateSnapshot(d.ID, tNow)
			if cw > 0 {
				sf.cwnd = cw
			}
			if rate > 0 {
				sf.pacingRateBms = rate
			}
			if l4sFb && opts.L4SCapable && !l4sSocketDropped {
				allOK := true
				for _, ep := range endpoints {
					if ep.underlayUDP != nil && SetSocketECN(ep.underlayUDP, ECNECT0) != nil {
						allOK = false
					}
				}
				if allOK {
					l4sSocketDropped = true
				}
			}
			sf.modFactor = ctrl.GetPacingModFactor(d.ID, tNow)
		}
		if len(tr.Probes) > 0 && !isStaticBaseline {
			emitProbesLocked(tr.Probes, tNow)
		}
		mu.Unlock()
	}

	// Initial control tick
	runTickUnlocked(0.0)

	// Background ACK receiver goroutine(s) — one per bound physical NIC endpoint
	for _, ep := range endpoints {
		epCur := ep
		wg.Add(1)
		go func() {
			defer wg.Done()
			for !done.Load() && runCtx.Err() == nil {
				var pkt snet.Packet
				var ov net.UDPAddr
				_ = epCur.pconn.SetReadDeadline(time.Now().Add(50 * time.Millisecond))
				if err := epCur.pconn.ReadFrom(&pkt, &ov); err != nil {
					continue
				}
			udpPay, ok := pkt.Payload.(snet.UDPPayload)
			if !ok {
				continue
			}
			h, ok := DecodeHeader(udpPay.Payload)
			if !ok || h.Type != PktAck || h.FlowTag != flowTag {
				continue
			}
			rxNow := time.Now()
			tNow := nowMs()
			rttMs := float64(rxNow.UnixNano()-h.TxTimeNs) / 1e6
			if rttMs < 0.25 {
				rttMs = 0.25
			} else if rttMs > 30000.0 {
				rttMs = 20.0
			}
			allowRxTS := (opts.AllowRxTS == nil || *opts.AllowRxTS)
			allowECN := (opts.AllowECN == nil || *opts.AllowECN)
			relOWDMs := math.NaN()
			if allowRxTS && h.RxTimeNs != 0 {
				relOWDMs = float64(h.RxTimeNs-h.TxTimeNs) / 1e6
			}
			ecn := allowECN && ((h.Flags & FlagECN) != 0)

			mu.Lock()
			if (h.Flags & FlagShadowAck) != 0 {
				if pp, ok := pendingProbes[h.Nonce]; ok {
					delete(pendingProbes, h.Nonce)
					pairBW := -1.0
					if (h.Flags & FlagHasDisp) != 0 {
						if est := ScalePairBandwidthMbps(pp.pairSize, h.PairDispNs); est > 0 {
							pairBW = est
						}
					}
					sfsMap := buildSFsMapLocked()
					ctrl.OnAck(pp.desc.ID, tNow, rttMs, relOWDMs, ecn, uint32(pp.pairSize), pairBW, tNow-rttMs,
						true, isCBR, hasDeadline, uint32(opts.RwndPackets), uint64(sentDataPkts),
						remFlowPktsLocked(), v4core.SubflowRuntime{}, sfsMap, 1)
				}
				mu.Unlock()
				continue
			}

			if int(h.PathIdx) >= len(descByIdx) {
				mu.Unlock()
				continue
			}
			desc := descByIdx[h.PathIdx]
			sf := ensureSF(desc)
			sf.consecPTO = 0
			sf.lastAckMs = tNow

			// Acknowledge exact PathSeq + RFC 9000 cumulative/64-bit SACK bitmap without double-counting.
			txMs := tNow - rttMs
			ackedHere := uint32(0)
			if rec, ok := sf.inflight[h.PathSeq]; ok {
				txMs = rec.txMs
				monoRTT := tNow - rec.txMs
				if monoRTT >= 0.25 && monoRTT <= 30000.0 {
					rttMs = monoRTT
				}
				delete(sf.inflight, h.PathSeq)
				if !isCBR {
					txWin.MarkDelivered(rec.streamSeq, h.RcvNxt)
				}
				ackedHere++
			} else if !isCBR && txWin.MarkDelivered(h.StreamSeq, h.RcvNxt) {
				ackedHere++
			}
			for pn, rec := range sf.inflight {
				if IsAckedByHeader(pn, h.AckCumPathSeq, h.HiPathSeq, h.AckMask64) {
					delete(sf.inflight, pn)
					if !isCBR {
						txWin.MarkDelivered(rec.streamSeq, h.RcvNxt)
					}
					ackedHere++
				}
			}
			if isCBR && ackedHere > 0 {
				cbrAckedPkts += int64(ackedHere)
			}
			if opts.WarmupSec > 0 && !warmupCaptured && tNow >= opts.WarmupSec*1000.0 {
				warmupCaptured = true
				if isCBR {
					ackedAtWarmup = cbrAckedPkts
				} else {
					ackedAtWarmup = int64(txWin.AckedCount)
				}
			}

			sf.latestRttMs = rttMs
			rttSumMs += rttMs
			rttCnt++
			const maxRTTSamples = 16384
			if len(rttSamples) < maxRTTSamples {
				rttSamples = append(rttSamples, rttMs)
			} else if j := rttRng.Int63n(rttCnt); j < maxRTTSamples {
				rttSamples[j] = rttMs
			}
			if ecn {
				ecnMarks++
			}

			if sf.totalAcked == 0 {
				sf.minRttMs = rttMs
				sf.srttMs = rttMs
				sf.rttvarMs = 0.25 * rttMs
			} else {
				if rttMs < sf.minRttMs {
					sf.minRttMs = rttMs
				}
				sf.rttvarMs = 0.75*sf.rttvarMs + 0.25*math.Abs(rttMs-sf.srttMs)
				sf.srttMs = 0.875*sf.srttMs + 0.125*rttMs
			}
			if !math.IsNaN(relOWDMs) {
				if !sf.hasMinOwd || relOWDMs < sf.minRelOwdMs {
					sf.minRelOwdMs = relOWDMs
					sf.hasMinOwd = true
				}
				sf.fwdQueueMs = 0.75*sf.fwdQueueMs + 0.25*math.Max(0.0, relOWDMs-sf.minRelOwdMs)
			} else {
				sf.fwdQueueMs = math.Max(0.0, sf.srttMs-sf.minRttMs)
			}

			// RFC 9002 causal packet-number loss detection BEFORE OnAck (deterministic ascending pn order,
			// matching ns-3 HandleAck so SubflowRuntime.Inflight excludes declared-lost packets).
			hiPN := h.HiPathSeq
			if hiPN >= sf.nextPN {
				hiPN = h.PathSeq
			}
			if hiPN >= sf.nextPN {
				hiPN = 0
			}
			lossThreshMs := math.Max(15.0, 1.125*math.Max(sf.srttMs, rttMs))
			nowNs := rxNow.UnixNano()
			minRemPN := sf.nextPN
			var lostPNs []uint64
			for pn, rec := range sf.inflight {
				if (hiPN >= pn+3) || (tNow-rec.txMs > lossThreshMs && pn < hiPN) {
					lostPNs = append(lostPNs, pn)
				} else if pn < minRemPN {
					minRemPN = pn
				}
			}
			if len(lostPNs) > 1 {
				sort.Slice(lostPNs, func(i, j int) bool { return lostPNs[i] < lostPNs[j] })
			}
			for _, pn := range lostPNs {
				rec := sf.inflight[pn]
				delete(sf.inflight, pn)
				sf.totalLost++
				lostDataPkts++
				if !isCBR && !txWin.IsDelivered(rec.streamSeq) {
					if hasDeadline && rec.createTimeNs > 0 && (nowNs-rec.createTimeNs) > deadlineNs {
						deadlineDrops++
						txWin.MarkExpired(rec.streamSeq)
					} else if _, queued := retxSet[rec.streamSeq]; !queued {
						retxQ = append(retxQ, retxEntry{seq: rec.streamSeq, createTimeNs: rec.createTimeNs})
						retxSet[rec.streamSeq] = struct{}{}
					}
				}
				lCwnd, lRate := ctrl.OnLoss(
					desc.ID, tNow, rec.txMs, uint32(opts.PacketSize),
					isCBR, hasDeadline, uint64(sentDataPkts), remFlowPktsLocked(),
				)
				if !isCBR && lCwnd > 0 {
					sf.cwnd = lCwnd
					if lRate > 0 {
						sf.pacingRateBms = lRate
					}
				}
				syncClusterCCLocked(tNow)
			}
			if minRemPN > 0 && minRemPN-1 > sf.finalizedFloor {
				sf.finalizedFloor = minRemPN - 1
			}

			if ackedHere > 0 {
				sf.totalAcked += uint64(ackedHere)
				if mbps := sf.delivEst.OnAck(tNow, uint32(opts.PacketSize), sf.minRttMs, ackedHere); mbps > 0.01 {
					sf.deliveryRateBms = mbps * 125.0
				}

				sfsMap := buildSFsMapLocked()
				newCwnd, newRate := ctrl.OnAck(
					desc.ID, tNow, rttMs, relOWDMs, ecn, uint32(opts.PacketSize), -1.0, txMs,
					false, isCBR, hasDeadline, uint32(opts.RwndPackets), uint64(sentDataPkts),
					remFlowPktsLocked(), sfsMap[desc.ID], sfsMap, ackedHere,
				)
				if !isCBR && newCwnd > 0 {
					sf.cwnd = newCwnd
					if newRate > 0 {
						sf.pacingRateBms = newRate
					}
					sf.modFactor = ctrl.GetPacingModFactor(desc.ID, tNow)
				}
				syncClusterCCLocked(tNow)
				if opts.L4SCapable && !l4sSocketDropped {
					if _, _, l4sFb, _ := ctrl.CCStateSnapshot(desc.ID, tNow); l4sFb {
						allOK := true
						for _, ep := range endpoints {
							if ep.underlayUDP != nil && SetSocketECN(ep.underlayUDP, ECNECT0) != nil {
								allOK = false
							}
						}
						if allOK {
							l4sSocketDropped = true
						}
					}
				}
			}
			mu.Unlock()
			select {
			case ackWakeCh <- struct{}{}:
			default:
			}
		}
		}()
	}

	// Background control loop: 200ms SAPEX-NG ticks, 25ms PTO sweep, sciond refresh, spoof guard
	wg.Add(1)
	go func() {
		defer wg.Done()
		ptoTicker := time.NewTicker(25 * time.Millisecond)
		defer ptoTicker.Stop()
		lastTickMs := 0.0
		lastSciondRefresh := time.Now()
		spoofInjected := false
		for !done.Load() {
			select {
			case <-runCtx.Done():
				return
			case <-ptoTicker.C:
			}
			if done.Load() {
				return
			}
			tNow := nowMs()
			nowNs := time.Now().UnixNano()

			if opts.SpoofAtSec > 0 && !spoofInjected && tNow >= opts.SpoofAtSec*1000.0 {
				spoofInjected = true
				targetIA := ep0.localIA.String()
				targetIF := uint64(1)
				mu.Lock()
				var bestSF *subflowRT
				for _, sf := range sfs {
					if sf.desc != nil && len(sf.desc.DirEdges) > 0 {
						if bestSF == nil || sf.sentPkts > bestSF.sentPkts ||
							(sf.sentPkts == bestSF.sentPkts && sf.desc.ID < bestSF.desc.ID) {
							bestSF = sf
						}
					}
				}
				if bestSF != nil {
					if parts := strings.SplitN(bestSF.desc.DirEdges[0].From, "#", 2); len(parts) == 2 {
						if idVal, err := strconv.ParseUint(parts[1], 10, 64); err == nil && idVal > 0 {
							targetIA = parts[0]
							targetIF = idVal
						}
					}
				}
				mu.Unlock()
				for i := 0; i < 20; i++ {
					select {
					case scmpCh <- SCMPAlert{IA: targetIA, IFID: targetIF}:
					default:
					}
				}
			}
			for {
				select {
				case alert := <-scmpCh:
					mu.Lock()
					if !ctrl.OnScmpInterfaceDown(alert.IA, alert.IFID, tNow) {
						spoofsRejected++
					}
					mu.Unlock()
				default:
					goto doneSCMP
				}
			}
		doneSCMP:

			needSciondRefresh := (remote.IA != ep0.localIA) || (ep1 != nil && remote.IA != ep1.localIA)
			if needSciondRefresh && time.Since(lastSciondRefresh) >= 6*time.Second {
				lastSciondRefresh = time.Now()
				if freshAll, freshEpMap, err := fetchAllDescs(runCtx); err == nil && len(freshAll) > 0 && !done.Load() {
					freshDescs := filterBaselineDescs(freshAll)
					mu.Lock()
					for pid, ep := range freshEpMap {
						epByPathID[pid] = ep
					}
					for _, fd := range freshDescs {
						if idx, ok := idxByID[fd.ID]; ok {
							descByIdx[idx] = fd
							if sf, exists := sfs[fd.ID]; exists {
								sf.desc = fd
							}
						} else if len(descByIdx) < 65000 {
							idxByID[fd.ID] = uint16(len(descByIdx))
							descByIdx = append(descByIdx, fd)
						}
					}
					descs = freshDescs
					ctrl.SetCandidates(descs)
					mu.Unlock()
				}
			}

			mu.Lock()
			for nonce, pp := range pendingProbes {
				if (tNow - pp.sentMs) > 650.0 {
					delete(pendingProbes, nonce)
					ctrl.OnShadowProbeTimeout(pp.desc.ID)
				}
			}
			activeSet := make(map[string]bool, len(activeAdmitted))
			for _, ad := range activeAdmitted {
				activeSet[ad.ID] = true
			}
			triggeredFailover := false
			for id, sf := range sfs {
				if sf == nil || len(sf.inflight) == 0 {
					continue
				}
				pto := math.Max(180.0, math.Max(1.8*sf.srttMs, sf.srttMs+math.Max(4.0*sf.rttvarMs, 25.0)+80.0))
				oldest := math.Inf(1)
				for _, rec := range sf.inflight {
					if rec.txMs < oldest {
						oldest = rec.txMs
					}
				}
				if (tNow - oldest) > pto {
					expiredCount := 0
					var sampleTxMs float64
					minRemPN := sf.nextPN
					for pn, rec := range sf.inflight {
						if (tNow - rec.txMs) > pto {
							delete(sf.inflight, pn)
							sf.totalLost++
							lostDataPkts++
							expiredCount++
							if rec.txMs > sampleTxMs {
								sampleTxMs = rec.txMs
							}
							if !isCBR && !txWin.IsDelivered(rec.streamSeq) {
								if hasDeadline && rec.createTimeNs > 0 && (nowNs-rec.createTimeNs) > deadlineNs {
									deadlineDrops++
									txWin.MarkExpired(rec.streamSeq)
								} else if _, queued := retxSet[rec.streamSeq]; !queued {
									retxQ = append(retxQ, retxEntry{seq: rec.streamSeq, createTimeNs: rec.createTimeNs})
									retxSet[rec.streamSeq] = struct{}{}
								}
							}
						} else if pn < minRemPN {
							minRemPN = pn
						}
					}
					if minRemPN > 0 && minRemPN-1 > sf.finalizedFloor {
						sf.finalizedFloor = minRemPN - 1
					}
					if expiredCount > 0 {
						reportN := expiredCount
						if reportN > 16 {
							reportN = 16
						}
						remFlow := remFlowPktsLocked()
						for i := 0; i < reportN; i++ {
							lCwnd, lRate := ctrl.OnLoss(
								sf.desc.ID, tNow, sampleTxMs, uint32(opts.PacketSize),
								isCBR, hasDeadline, uint64(sentDataPkts), remFlow,
							)
							if !isCBR && lCwnd > 0 {
								sf.cwnd = lCwnd
								if lRate > 0 {
									sf.pacingRateBms = lRate
								}
							}
						}
						syncClusterCCLocked(tNow)
					}
					if activeSet[id] {
						trulySilent := (sf.totalAcked == 0 && (tNow-oldest) >= pto) || (sf.totalAcked > 0 && (tNow-sf.lastAckMs) >= pto)
						if trulySilent && (tNow-sf.lastPtoMs) >= 0.75*pto {
							sf.lastPtoMs = tNow
							sf.consecPTO++
							if sf.consecPTO >= 2 {
								sf.consecPTO = 0
								if ctrl.OnPathSilence(sf.desc.ID, tNow, uint32(opts.PacketSize)) {
									causalFailovers++
									triggeredFailover = true
								}
							}
						} else if !trulySilent {
							sf.consecPTO = 0
						}
					}
				}
			}
			needTick := triggeredFailover || (tNow-lastTickMs) >= 200.0
			if needTick {
				lastTickMs = tNow
			}
			mu.Unlock()
			if needTick {
				runTickUnlocked(tNow)
			}
		}
	}()

	// Main data transmission loop (CC or CBR)
	payloadBuf := make([]byte, opts.PacketSize)
	stopMs := opts.DurationSec * 1000.0

	if isCBR {
		baseMbps := opts.CBRMbps
		if baseMbps <= 0 {
			baseMbps = 20.0
		}
		allowRxTS := (opts.AllowRxTS == nil || *opts.AllowRxTS)
		cbrDrrCredit := make(map[string]float64, 8)
		cbrLastTxNs := make(map[string]int64, 8)
		type delayedCbrPkt struct {
			targetNs int64
			ep       *scionEndpoint
			sp       snet.Path
			descID   string
			pn       uint64
			seq      uint64
			createNs int64
			buf      []byte
		}
		cbrHoldCh := make(map[string]chan delayedCbrPkt, 8)
		getCbrHoldCh := func(descID string) chan delayedCbrPkt {
			if ch, ok := cbrHoldCh[descID]; ok {
				return ch
			}
			ch := make(chan delayedCbrPkt, 2048)
			cbrHoldCh[descID] = ch
			wg.Add(1)
			go func() {
				defer wg.Done()
				for {
					select {
					case <-runCtx.Done():
						return
					case dp, ok := <-ch:
						if !ok {
							return
						}
						if d := time.Until(time.Unix(0, dp.targetNs)); d > 0 {
							select {
							case <-runCtx.Done():
								return
							case <-time.After(d):
							}
						}
						if done.Load() || runCtx.Err() != nil {
							return
						}
						txNowNs := time.Now().UnixNano()
						StampTxTimeNs(dp.buf, txNowNs)
						mu.Lock()
						if sfH, okH := sfs[dp.descID]; okH {
							if rec, okR := sfH.inflight[dp.pn]; okR {
								rec.txMs = nowMs()
								sfH.inflight[dp.pn] = rec
							}
						}
						mu.Unlock()
						_ = sendRawOn(dp.ep, dp.sp, dp.buf)
					}
				}
			}()
			return ch
		}

		nextTx := time.Now()
		seq := uint64(0)
		for nowMs() < stopMs && (numPktsU64 == 0 || seq < numPktsU64) && ctx.Err() == nil {
			mu.Lock()
			if len(activeAdmitted) == 0 {
				mu.Unlock()
				time.Sleep(5 * time.Millisecond)
				continue
			}
			tNow := nowMs()
			cbScale := ctrl.GetCbrRateScale(tNow, true, hasDeadline)
			effMbps := math.Max(0.5, baseMbps*cbScale)
			interNs := float64(opts.PacketSize*8) / (effMbps * 1e6) * 1e9

			// Exact Deficit Round-Robin (DRR) weighted interleaving (parity with ns-3 ScheduleNextCbr!)
			chosen := activeAdmitted[0]
			bestCred := -1e18
			actIDs := make([]string, len(activeAdmitted))
			for i, d := range activeAdmitted {
				actIDs[i] = d.ID
				cr := cbrDrrCredit[d.ID] + activeWeights[d.ID]
				cbrDrrCredit[d.ID] = cr
				if cr > bestCred {
					bestCred = cr
					chosen = d
				}
			}
			cbrDrrCredit[chosen.ID] -= 1.0

			holdMs := 0.0
			if isSAPEXNG && len(actIDs) >= 2 {
				holdMs = ctrl.CbrHoldbackMs(chosen.ID, actIDs, allowRxTS)
			}

			txWin.NoteSent(seq)
			sf := ensureSF(chosen)
			pn := sf.nextPN
			sf.nextPN++
			nowNs := time.Now().UnixNano()
			targetTxNs := nowNs + int64(holdMs*1e6)
			if isSAPEXNG && len(actIDs) >= 2 {
				if lastNs := cbrLastTxNs[chosen.ID]; targetTxNs <= lastNs {
					targetTxNs = lastNs + 1000
				}
				cbrLastTxNs[chosen.ID] = targetTxNs
			}
			sf.inflight[pn] = inflightRec{txMs: tNow, streamSeq: seq, createTimeNs: nowNs, size: opts.PacketSize}
			sf.sentPkts++
			sentDataPkts++
			epChosen := epForPathLocked(chosen.ID)
			retPath := ctrl.ChooseCleanReturnPath(chosen.ID, tNow)
			hint := ReplyHintSymmetric
			if retPath != nil && retPath.ID != chosen.ID && epForPathLocked(retPath.ID) == epChosen {
				if rIdx, ok := idxByID[retPath.ID]; ok {
					hint = rIdx
				}
			}
			sp := chosen.UserData.(snet.Path)
			hdr := WireHeader{
				Version: WireVersion, Type: PktData, TrafficClass: tcByte,
				PathIdx: sf.idx, ReplyHint: hint, FlowTag: flowTag,
				DeadlineRelMs: uint16(opts.DeadlineMs),
				StreamSeq:     seq, PathSeq: pn, AckCumPathSeq: sf.finalizedFloor,
				TxTimeNs: nowNs, CreateTimeNs: nowNs,
				PayloadBytes: uint32(opts.PacketSize),
			}
			if targetTxNs > nowNs+100000 { // > 100 us holdback -> monotonic per-path FIFO queue
				bufCopy := make([]byte, opts.PacketSize)
				hdr.Encode(bufCopy)
				ch := getCbrHoldCh(chosen.ID)
				mu.Unlock()
				select {
				case ch <- delayedCbrPkt{targetNs: targetTxNs, ep: epChosen, sp: sp, descID: chosen.ID, pn: pn, seq: seq, createNs: nowNs, buf: bufCopy}:
				default:
					_ = sendRawOn(epChosen, sp, bufCopy)
				}
			} else {
				hdr.Encode(payloadBuf)
				mu.Unlock()
				_ = sendRawOn(epChosen, sp, payloadBuf)
			}
			seq++
			nextTx = nextTx.Add(time.Duration(interNs))
			if d := time.Until(nextTx); d > 0 {
				time.Sleep(d)
			} else if time.Since(nextTx) > 20*time.Millisecond {
				nextTx = time.Now()
			}
		}
	} else {
		// Closed-loop reliable / C2 deadline-partial CC loop (exact parity with ns-3 PumpReliable!)
		for nowMs() < stopMs && ctx.Err() == nil {
			mu.Lock()
			if numPktsU64 > 0 && txWin.SndUna >= numPktsU64 {
				mu.Unlock()
				break
			}
			rem := txWin.RemainingUnsent(numPktsU64)
			hasRetx := len(retxQ) > 0
			if !hasRetx && rem == 0 {
				mu.Unlock()
				time.Sleep(2 * time.Millisecond)
				continue
			}
			rwndAvail := 0
			if opts.RwndPackets > 0 {
				rwndLimit := txWin.SndUna + uint64(opts.RwndPackets)
				if rwndLimit > txWin.HeadSeq {
					rwndAvail = int(rwndLimit - txWin.HeadSeq)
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

			tNow := nowMs()
			var readyIDs []string
			for _, d := range activeAdmitted {
				sf := ensureSF(d)
				sf.modFactor = ctrl.GetPacingModFactor(d.ID, tNow)
				effW := sf.cwnd * math.Max(1.0, math.Min(1.5, sf.modFactor))
				if float64(len(sf.inflight)) < effW && tNow >= sf.nextSendMs {
					readyIDs = append(readyIDs, d.ID)
				}
			}
			if len(readyIDs) == 0 {
				hasPacingWait := false
				minWaitMs := math.Inf(1)
				for _, d := range activeAdmitted {
					sf := sfs[d.ID]
					if sf == nil {
						continue
					}
					effW := sf.cwnd * math.Max(1.0, math.Min(1.5, sf.modFactor))
					if float64(len(sf.inflight)) < effW {
						hasPacingWait = true
						w := sf.nextSendMs - tNow
						if w < minWaitMs {
							minWaitMs = w
						}
					}
				}
				mu.Unlock()
				if hasPacingWait && minWaitMs > 0 {
					if minWaitMs > 1.5 {
						sleepUs := int((minWaitMs - 1.0) * 1000.0)
						if sleepUs > 2000 {
							sleepUs = 2000
						}
						time.Sleep(time.Duration(sleepUs) * time.Microsecond)
					} else {
						// Wait completely lock-free until exact nextSendMs so ACK goroutine has zero contention
						// and packets emit smoothly without 0.6ms/750us Linux timer-slack bursts.
						deadline := tNow + minWaitMs
						for nowMs() < deadline && runCtx.Err() == nil {
							runtime.Gosched()
						}
					}
				} else {
					select {
					case <-ackWakeCh:
					case <-time.After(500 * time.Microsecond):
					case <-runCtx.Done():
					}
				}
				continue
			}

			chosenID, offset, wait := "", 0, false
			if opts.Algo == "static-ecmp" {
				chosenID = readyIDs[ecmpRRIdx%len(readyIDs)]
				ecmpRRIdx++
			} else if isSAPEXNG {
				// Canonical SAPEX-NG v4.0 in-order BLEST + Min-RTT scheduler (exact parity with ns-3 PumpReliable!)
				minSRTT := math.Inf(1)
				for _, d := range activeAdmitted {
					if sf := sfs[d.ID]; sf != nil && sf.srttMs < minSRTT {
						minSRTT = sf.srttMs
					}
				}
				bestScore := math.Inf(1)
				pktB := math.Max(1.0, float64(opts.PacketSize))
				useBlestChk := (v4cfg.Core.SchedAlgo == v4core.SchedSapexWrx && v4cfg.Core.RK.EnableWrxGate) ||
					v4cfg.Core.SchedAlgo == v4core.SchedBlestOnly
				for _, id := range readyIDs {
					sf := sfs[id]
					if useBlestChk && !hasRetx && opts.RwndPackets > 0 && len(activeAdmitted) >= 2 && sf.srttMs > 1.15*minSRTT {
						fastRatePktsMs := 0.0
						for _, d2 := range activeAdmitted {
							if d2.ID == id {
								continue
							}
							if sf2 := sfs[d2.ID]; sf2 != nil && sf2.srttMs < sf.srttMs {
								fastRatePktsMs += sf2.pacingRateBms / pktB
							}
						}
						estFastPkts := fastRatePktsMs * sf.srttMs
						if estFastPkts > v4cfg.Core.RK.WrxSafety*float64(rwndAvail) {
							continue
						}
					}
					estArr := 0.5 * sf.srttMs
					if !hasRetx {
						estArr += float64(len(sf.inflight)) * 0.05
					}
					if estArr < bestScore {
						bestScore = estArr
						chosenID = id
					}
				}
				if chosenID == "" {
					wait = true
				}
			} else {
				bestRTT := math.Inf(1)
				for _, id := range readyIDs {
					if sfs[id].srttMs < bestRTT {
						bestRTT = sfs[id].srttMs
						chosenID = id
					}
				}
			}
			if wait || chosenID == "" {
				mu.Unlock()
				select {
				case <-ackWakeCh:
				case <-time.After(300 * time.Microsecond):
				case <-runCtx.Done():
				}
				continue
			}

			nowNs := time.Now().UnixNano()
			var seq uint64
			var createNs int64
			var flags byte
			if hasRetx {
				entry := retxQ[0]
				retxQ = retxQ[1:]
				delete(retxSet, entry.seq)
				if txWin.IsDelivered(entry.seq) {
					mu.Unlock()
					continue
				}
				if hasDeadline && entry.createTimeNs > 0 && (nowNs-entry.createTimeNs) > deadlineNs {
					deadlineDrops++
					txWin.MarkExpired(entry.seq)
					mu.Unlock()
					continue
				}
				seq = entry.seq
				createNs = entry.createTimeNs
				flags |= FlagRetx
			} else {
				maxWinSeq := uint64(0)
				if opts.RwndPackets > 0 {
					maxWinSeq = txWin.SndUna + uint64(opts.RwndPackets)
				}
				var ok bool
				seq, ok = txWin.PullSeq(offset, numPktsU64, maxWinSeq)
				if !ok {
					mu.Unlock()
					time.Sleep(500 * time.Microsecond)
					continue
				}
				createNs = nowNs
			}
			if hasDeadline {
				flags |= FlagHasDeadline
				if txWin.CumFwdTSN > 0 {
					flags |= FlagHasFwdTSN
				}
			}

			sf := sfs[chosenID]
			baseRate := sf.pacingRateBms
			if math.Abs(sf.modFactor-1.0) > 1e-4 {
				cwRate := (sf.cwnd * float64(opts.PacketSize)) / math.Max(1.0, sf.srttMs)
				if cwRate > 0.0 && cwRate < baseRate {
					baseRate = cwRate
				}
				baseRate *= math.Max(0.5, math.Min(1.5, sf.modFactor))
			}
			paceMs := float64(opts.PacketSize) / math.Max(15.0, baseRate)
			paceMs = math.Max(0.001, paceMs)
			if sf.nextSendMs == 0 {
				sf.nextSendMs = tNow + paceMs
			} else {
				if (tNow - sf.nextSendMs) > 0.50 {
					sf.nextSendMs = tNow - 0.50
				}
				sf.nextSendMs += paceMs
			}
			pn := sf.nextPN
			sf.nextPN++
			txStampNs := time.Now().UnixNano()
			sf.inflight[pn] = inflightRec{txMs: nowMs(), streamSeq: seq, createTimeNs: createNs, size: opts.PacketSize}
			sf.sentPkts++
			sentDataPkts++

			epSF := epForPathLocked(sf.desc.ID)
			retPath := ctrl.ChooseCleanReturnPath(sf.desc.ID, tNow)
			hint := ReplyHintSymmetric
			if retPath != nil && retPath.ID != sf.desc.ID && epForPathLocked(retPath.ID) == epSF {
				if rIdx, ok := idxByID[retPath.ID]; ok {
					hint = rIdx
				}
			}
			sp := sf.desc.UserData.(snet.Path)
			WireHeader{
				Version: WireVersion, Type: PktData, Flags: flags, TrafficClass: tcByte,
				PathIdx: sf.idx, ReplyHint: hint, FlowTag: flowTag,
				DeadlineRelMs: uint16(opts.DeadlineMs),
				StreamSeq:     seq, PathSeq: pn, AckCumPathSeq: sf.finalizedFloor, CumFwdTSN: txWin.CumFwdTSN,
				TxTimeNs: txStampNs, CreateTimeNs: createNs, PayloadBytes: uint32(opts.PacketSize),
			}.Encode(payloadBuf)
			mu.Unlock()

			_ = sendRawOn(epSF, sp, payloadBuf)
		}
	}

	done.Store(true)
	runCancel()
	for _, ep := range endpoints {
		_ = ep.pconn.Close()
	}
	wg.Wait()
	fctMs := nowMs()

	mu.Lock()
	defer mu.Unlock()
	shares := make(map[string]float64)
	totSent := maxInt64(1, sentDataPkts)
	for id, sf := range sfs {
		if sf.sentPkts > 0 {
			shares[id] = math.Round(1000.0*float64(sf.sentPkts)/float64(totSent)) / 10.0
		}
	}
	avgRTT := 0.0
	if rttCnt > 0 {
		avgRTT = rttSumMs / float64(rttCnt)
	}
	p95RTT := 0.0
	if len(rttSamples) > 0 {
		sort.Float64s(rttSamples)
		p95RTT = percentileSorted(rttSamples, 0.95)
	}
	cbrFinalScale := 1.0
	if isCBR {
		cbrFinalScale = ctrl.GetCbrRateScale(fctMs, true, hasDeadline)
	}
	l4sFallbackFinal := l4sSocketDropped
	if !l4sFallbackFinal && opts.L4SCapable {
		for id := range sfs {
			if _, _, fb, _ := ctrl.CCStateSnapshot(id, fctMs); fb {
				l4sFallbackFinal = true
				break
			}
		}
	}
	avgDecUs, p95DecUs, p99DecUs := 0.0, 0.0, 0.0
	if len(decisionUs) > 0 {
		sort.Float64s(decisionUs)
		for _, v := range decisionUs {
			avgDecUs += v
		}
		avgDecUs /= float64(len(decisionUs))
		p95DecUs = percentileSorted(decisionUs, 0.95)
		p99DecUs = percentileSorted(decisionUs, 0.99)
	}
	discAvgUs := 0.0
	if len(decisionDiscUs) > 0 {
		for _, v := range decisionDiscUs {
			discAvgUs += v
		}
		discAvgUs /= float64(len(decisionDiscUs))
	}
	stdyAvgUs, stdyP95Us, stdyP99Us := 0.0, 0.0, 0.0
	if len(decisionStdyUs) > 0 {
		sort.Float64s(decisionStdyUs)
		for _, v := range decisionStdyUs {
			stdyAvgUs += v
		}
		stdyAvgUs /= float64(len(decisionStdyUs))
		stdyP95Us = percentileSorted(decisionStdyUs, 0.95)
		stdyP99Us = percentileSorted(decisionStdyUs, 0.99)
	}
	ackedCount := int64(txWin.AckedCount)
	inOrderCount := int64(txWin.SndUna)
	if isCBR {
		ackedCount = cbrAckedPkts
		inOrderCount = cbrAckedPkts
	}
	netAppPayloadBytes := opts.PacketSize - HeaderLen
	if netAppPayloadBytes < 0 {
		netAppPayloadBytes = 0
	}
	goodputMbps := (float64(ackedCount*int64(opts.PacketSize)) * 8.0) / math.Max(1.0, fctMs) / 1000.0
	steadyGoodputMbps := goodputMbps
	if opts.WarmupSec > 0 && fctMs > opts.WarmupSec*1000.0+100.0 {
		steadyPkts := ackedCount - ackedAtWarmup
		if steadyPkts < 0 {
			steadyPkts = 0
		}
		steadyGoodputMbps = (float64(steadyPkts*int64(opts.PacketSize)) * 8.0) / (fctMs - opts.WarmupSec*1000.0) / 1000.0
	}
	inOrderGoodputMbps := (float64(inOrderCount*int64(opts.PacketSize)) * 8.0) / math.Max(1.0, fctMs) / 1000.0
	netAppGoodputMbps := (float64(inOrderCount*int64(netAppPayloadBytes)) * 8.0) / math.Max(1.0, fctMs) / 1000.0
	lossPct := 100.0 * float64(lostDataPkts) / float64(totSent)
	probePct := 100.0 * float64(probeBytesSent) / float64(maxInt64(1, sentDataPkts*int64(opts.PacketSize)))
	completed := numPktsU64 > 0 && txWin.SndUna >= numPktsU64
	epRun, confirmed, sblDet, memBytes := ctrl.LockInStats()
	actConf, pasConf, exonPairs := ctrl.SbdBreakdown()
	softExon, softVetoes, softRevokes := ctrl.SoftSbdBreakdown()
	p3Exons, p3Revokes := ctrl.P3Stats()

	return TransferReport{
		Algo:               opts.Algo,
		Mode:               opts.Mode,
		TrafficClass:       v4cfg.Core.TrafficClass.String(),
		Intent:             v4cfg.Core.TrafficClass.String(),
		ScmpPolicy:         opts.ScmpPolicy,
		NumPaths:           totalDiscoveredPaths,
		ActivePaths:        len(activeAdmitted),
		Completed:          completed,
		FctMs:              math.Round(fctMs*10) / 10,
		GoodputMbps:        math.Round(goodputMbps*100) / 100,
		SteadyGoodputMbps:  math.Round(steadyGoodputMbps*100) / 100,
		InOrderGoodputMbps: math.Round(inOrderGoodputMbps*100) / 100,
		NetAppGoodputMbps:  math.Round(netAppGoodputMbps*100) / 100,
		SentPackets:        sentDataPkts,
		AckedPackets:       ackedCount,
		LostPackets:        lostDataPkts,
		DeadlineDrops:      deadlineDrops,
		LossPct:            math.Round(lossPct*100) / 100,
		AvgRttMs:           math.Round(avgRTT*10) / 10,
		P95RttMs:           math.Round(p95RTT*10) / 10,
		EcnMarks:           ecnMarks,
		L4SFallback:        l4sFallbackFinal,
		CbrFinalScale:      math.Round(cbrFinalScale*1000) / 1000,
		ProbeBytes:         probeBytesSent,
		ProbePct:           math.Round(probePct*1000) / 1000,
		RwndStallMs:        math.Round(rwndStallMs*10) / 10,
		PathSharesPct:      shares,
		LockInEpochs:       epRun,
		LockInConfirm:      confirmed,
		SbdActiveConfirm:   actConf,
		SbdPassiveConfirm:  pasConf,
		SbdExonerated:      exonPairs,
		SbdSoftExon:        softExon,
		SbdSoftVetoes:      softVetoes,
		SbdSoftRevokes:     softRevokes,
		LockInSBL:          sblDet,
		P3Exons:            p3Exons,
		P3Revokes:          p3Revokes,
		SpoofsRejected:     spoofsRejected,
		CausalFailovers:    causalFailovers,
		DecisionAvgUs:          math.Round(avgDecUs*10) / 10,
		DecisionP95Us:          math.Round(p95DecUs*10) / 10,
		DecisionP99Us:          math.Round(p99DecUs*10) / 10,
		DecisionDiscoveryAvgUs: math.Round(discAvgUs*10) / 10,
		DecisionSteadyAvgUs:    math.Round(stdyAvgUs*10) / 10,
		DecisionSteadyP95Us:    math.Round(stdyP95Us*10) / 10,
		DecisionSteadyP99Us:    math.Round(stdyP99Us*10) / 10,
		ControllerMemKB:        math.Round(float64(memBytes)/102.4) / 10.0,
	}, nil
}

func percentileSorted(sorted []float64, p float64) float64 {
	n := len(sorted)
	if n == 0 {
		return 0
	}
	idx := int(math.Ceil(p*float64(n))) - 1
	if idx < 0 {
		idx = 0
	} else if idx >= n {
		idx = n - 1
	}
	return sorted[idx]
}

func maxInt64(a, b int64) int64 {
	if a > b {
		return a
	}
	return b
}
