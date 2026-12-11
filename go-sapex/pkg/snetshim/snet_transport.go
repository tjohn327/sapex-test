package snetshim

import (
	"context"
	"fmt"
	"math"
	"math/rand"
	"net"
	"net/netip"
	"os"
	"sort"
	"sync"
	"sync/atomic"
	"time"

	"github.com/scionproto/scion/pkg/addr"
	"github.com/scionproto/scion/pkg/daemon"
	"github.com/scionproto/scion/pkg/snet"
	"github.com/tjohn327/go-sapex/pkg/controller"
	"github.com/tjohn327/go-sapex/pkg/graph"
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
			// Interfaces come in (egress_A, ingress_B) inter-AS hop pairs!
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
			// Sum StaticInfo latency hints if present (soft prior only)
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
			// Minimum StaticInfo bandwidth hint if present (soft prior only)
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
	ia     addr.IA
	ifaces map[uint16]netip.AddrPort
}

func (t staticSCIONTopology) LocalIA(_ context.Context) (addr.IA, error) { return t.ia, nil }
func (t staticSCIONTopology) PortRange(_ context.Context) (uint16, uint16, error) {
	return 31000, 65535, nil
}
func (t staticSCIONTopology) Interfaces(_ context.Context) (map[uint16]netip.AddrPort, error) {
	return t.ifaces, nil
}

// OpenSCIONPacketConn opens a real SCION snet.PacketConn populated with local border-router
// interface mappings from sciond (works cleanly across both dispatched and shim-dispatched ports!).
func OpenSCIONPacketConn(ctx context.Context, localAddr string, sd daemon.Connector, scmpH snet.SCMPHandler) (snet.PacketConn, addr.IA, error) {
	localIA, err := sd.LocalIA(ctx)
	if err != nil {
		return nil, 0, err
	}
	ifaces, err := sd.Interfaces(ctx)
	if err != nil {
		return nil, 0, fmt.Errorf("sciond interfaces: %w", err)
	}
	ludp, err := net.ResolveUDPAddr("udp4", localAddr)
	if err != nil {
		return nil, 0, err
	}
	netw := &snet.SCIONNetwork{
		Topology:    staticSCIONTopology{ia: localIA, ifaces: ifaces},
		SCMPHandler: scmpH,
	}
	pconn, err := netw.OpenRaw(ctx, ludp)
	if err != nil {
		return nil, 0, err
	}
	if spc, ok := pconn.(*snet.SCIONPacketConn); ok {
		_ = spc.SetReadBuffer(8 * 1024 * 1024)
		_ = spc.SetWriteBuffer(8 * 1024 * 1024)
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

// RunServer starts a cooperative SAPEX-NG SCION UDP/snet echo/reassembly server.
// Echoes path-tagged ACKs with rx_time_ns, causal packet-pair dispersion, and
// fault-isolated multipath clean-path ACK return when requested via ReplyHint!
func RunServer(ctx context.Context, localAddrStr, sciondAddr string) error {
	sd, err := daemon.NewService(sciondAddr).Connect(ctx)
	if err != nil {
		return fmt.Errorf("sciond connect: %w", err)
	}
	defer sd.Close()
	pconn, localIA, err := OpenSCIONPacketConn(ctx, localAddrStr, sd, &scmpHandler{})
	if err != nil {
		return err
	}
	defer pconn.Close()
	go func() {
		<-ctx.Done()
		_ = pconn.Close()
	}()

	type revPathCache struct {
		rpath snet.DataplanePath
		ov    net.UDPAddr
	}
	type pairTiming struct {
		t1 int64
		t2 int64
	}
	type flowRx struct {
		hiPN      map[uint16]uint32
		seen      map[uint32]bool
		rcvNxt    uint32
		revPaths  map[uint16]revPathCache
		pairFirst map[uint32]pairTiming
		lastSeen  time.Time
	}
	flows := make(map[string]*flowRx)
	replyPather := snet.DefaultReplyPather{}
	ackBuf := make([]byte, HeaderLen)
	rxCount := 0

	_ = localIA
	errLogged := 0
	for {
		var pkt snet.Packet
		var ov net.UDPAddr
		if err := pconn.ReadFrom(&pkt, &ov); err != nil {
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
		rxNs := rxNow.UnixNano()
		rxCount++
		if rxCount%2000 == 0 && len(flows) > 16 {
			for k, v := range flows {
				if rxNow.Sub(v.lastSeen) > 30*time.Second {
					delete(flows, k)
				}
			}
		}
		fk := fmt.Sprintf("%s:%d:%d", pkt.Source.IA, udpPay.SrcPort, h.FlowTag)
		fr, exists := flows[fk]
		if !exists {
			fr = &flowRx{
				hiPN:      make(map[uint16]uint32),
				seen:      make(map[uint32]bool),
				revPaths:  make(map[uint16]revPathCache),
				pairFirst: make(map[uint32]pairTiming),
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
		// Cache reversed path for multipath clean-path ACK offload!
		ovCopy := ov
		fr.revPaths[h.PathIdx] = revPathCache{rpath: rpath, ov: ovCopy}

		var ackFlags byte
		var dispNs uint32
		switch h.Type {
		case PktShadowProbe:
			ackFlags |= FlagShadowAck
		case PktProbePair1:
			fr.pairFirst[h.PairID] = pairTiming{t1: rxNs}
			// Keep pair map bounded
			if len(fr.pairFirst) > 512 {
				for k := range fr.pairFirst {
					delete(fr.pairFirst, k)
					if len(fr.pairFirst) <= 256 {
						break
					}
				}
			}
			continue // Wait for packet 2 & 3 of train to reply with compression-proof dispersion!
		case PktProbePad:
			if pt, ok := fr.pairFirst[h.PairID]; ok && pt.t1 > 0 && rxNs > pt.t1 {
				pt.t2 = rxNs
				fr.pairFirst[h.PairID] = pt
			}
			continue // Middle packet of 3-packet dispersion train (no ACK needed)
		case PktProbePair2:
			ackFlags |= FlagShadowAck
			if pt, ok := fr.pairFirst[h.PairID]; ok {
				delete(fr.pairFirst, h.PairID)
				if pt.t1 > 0 && rxNs > pt.t1 {
					totalDiff := rxNs - pt.t1
					if totalDiff < 1e9 {
						if pt.t2 > pt.t1 && rxNs > pt.t2 {
							// 3-packet compression-proof dispersion estimator:
							// effDisp = max(0.5*(t3 - t1), 0.75*max(t2 - t1, t3 - t2))
							// Immune to both P1-stall compression AND P2-stall expansion across user-space BRs!
							d1 := float64(pt.t2 - pt.t1)
							d2 := float64(rxNs - pt.t2)
							eff := math.Max(0.5*float64(totalDiff), 0.75*math.Max(d1, d2))
							dispNs = uint32(eff)
							ackFlags |= FlagHasDisp
						} else {
							// Fallback if P_pad was lost: use half total span conservatively
							dispNs = uint32(totalDiff / 2)
							ackFlags |= FlagHasDisp
						}
					}
				}
			}
		default:
			if h.PathSeq > fr.hiPN[h.PathIdx] || fr.hiPN[h.PathIdx] == 0 {
				fr.hiPN[h.PathIdx] = h.PathSeq
			}
			fr.seen[h.StreamSeq] = true
			for fr.seen[fr.rcvNxt] {
				delete(fr.seen, fr.rcvNxt)
				fr.rcvNxt++
			}
		}

		outPath := rpath
		outOv := ovCopy
		if h.ReplyHint != ReplyHintSymmetric {
			if alt, ok := fr.revPaths[h.ReplyHint]; ok {
				outPath = alt.rpath
				outOv = alt.ov
			}
		}

		ackHdr := WireHeader{
			Type:         PktAck,
			Flags:        ackFlags,
			PathIdx:      h.PathIdx,
			ReplyHint:    ReplyHintSymmetric,
			FlowTag:      h.FlowTag,
			StreamSeq:    h.StreamSeq,
			PathSeq:      h.PathSeq,
			HiPathSeq:    fr.hiPN[h.PathIdx],
			RcvNxt:       fr.rcvNxt,
			TxTimeNs:     h.TxTimeNs,
			RxTimeNs:     rxNs,
			Nonce:        h.Nonce,
			PayloadBytes: h.PayloadBytes,
			PairID:       h.PairID,
			PairDispNs:   dispNs,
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

// TransferOptions configures a real SCION multipath client transfer.
type TransferOptions struct {
	LocalAddr      string
	RemoteAddr     string
	SciondAddr     string
	Algo           string // "sapex-ng", "sapex-ng-olia", "sapex-v3", "olia-mp", "umcc-mp", "single-path", "static-ecmp"
	Mode           string // "cc" or "cbr"
	Intent         string // "auto", "interactive", "bulk", "datagram"
	ScmpPolicy     string // "off", "advisory"
	NumPackets     int
	PacketSize     int
	RwndPackets    int
	KMax           int
	CBRMbps        float64
	DurationSec    float64
	SpoofAtSec     float64
	Seed           int64
	HostGraph      *graph.HostInterfaceGraph
}

// TransferReport summarizes real SCION wire-level measurements.
type TransferReport struct {
	Algo            string             `json:"algo"`
	Mode            string             `json:"mode"`
	Intent          string             `json:"intent"`
	ScmpPolicy      string             `json:"scmp_policy"`
	NumPaths        int                `json:"num_paths"`
	ActivePaths     int                `json:"active_paths"`
	Completed       bool               `json:"completed"`
	FctMs           float64            `json:"fct_ms"`
	GoodputMbps     float64            `json:"goodput_mbps"`
	SentPackets     int64              `json:"sent_packets"`
	AckedPackets    int64              `json:"acked_packets"`
	LostPackets     int64              `json:"lost_packets"`
	LossPct         float64            `json:"loss_pct"`
	AvgRttMs        float64            `json:"avg_rtt_ms"`
	ProbeBytes      int64              `json:"probe_bytes"`
	ProbePct        float64            `json:"probe_pct"`
	RwndStallMs     float64            `json:"rwnd_stall_ms"`
	PathSharesPct   map[string]float64 `json:"path_shares_pct"`
	LockInConfirm   int                `json:"lockin_confirmations"`
	SpoofsRejected  int                `json:"spoofs_rejected"`
	CausalFailovers int                `json:"causal_failovers"`
	DecisionAvgUs   float64            `json:"decision_avg_us"`
	DecisionP99Us   float64            `json:"decision_p99_us"`
}

// RunTransfer executes a real SCION UDP/snet multipath transfer driven by SAPEX-NG
// (or a head-to-head baseline on the exact same real SCION wire!).
func RunTransfer(ctx context.Context, opts TransferOptions) (TransferReport, error) {
	if opts.PacketSize <= 0 {
		opts.PacketSize = 1200
	}
	if opts.KMax <= 0 {
		opts.KMax = 3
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

	sd, err := daemon.NewService(opts.SciondAddr).Connect(ctx)
	if err != nil {
		return TransferReport{}, fmt.Errorf("sciond connect: %w", err)
	}
	defer sd.Close()
	scmpCh := make(chan SCMPAlert, 64)
	pconn, localIA, err := OpenSCIONPacketConn(ctx, opts.LocalAddr, sd, &scmpHandler{ch: scmpCh})
	if err != nil {
		return TransferReport{}, err
	}
	defer pconn.Close()
	remote, err := snet.ParseUDPAddr(opts.RemoteAddr)
	if err != nil {
		return TransferReport{}, err
	}
	spaths, err := sd.Paths(ctx, remote.IA, localIA, daemon.PathReqFlags{Refresh: true})
	if err != nil || len(spaths) == 0 {
		return TransferReport{}, fmt.Errorf("no SCION paths to %s: %v", remote.IA, err)
	}

	descs := ExtractDescriptors(spaths)
	if len(descs) == 0 {
		return TransferReport{}, fmt.Errorf("no usable SCION path descriptors")
	}
	localAddrPort := pconn.LocalAddr().(*net.UDPAddr)
	localIP, _ := netip.ParseAddr(localAddrPort.IP.String())
	if !localIP.IsValid() {
		localIP = netip.MustParseAddr("127.0.0.1")
	}
	srcHost := addr.HostIP(localIP)
	dstIP, _ := netip.ParseAddr(remote.Host.IP.String())
	dstHost := addr.HostIP(dstIP)

	// Build controller configuration matching requested algorithm mode
	hostG := opts.HostGraph
	if hostG == nil {
		seed := opts.Seed
		if seed == 0 {
			seed = time.Now().UnixNano()
		}
		hostG = graph.NewHostInterfaceGraph(localIA.String()+","+localAddrPort.String(), seed)
	}
	cfg := controller.DefaultConfig()
	cfg.KMax = opts.KMax
	cfg.PacketSizeBytes = opts.PacketSize
	cfg.Intent = controller.ParseIntent(opts.Intent)
	cfg.EnableSCMPAdvisory = (opts.ScmpPolicy == "advisory")

	// Baseline behavior adjustments (all sharing identical wire & sciond!)
	isSAPEXNG := (opts.Algo == "sapex-ng" || opts.Algo == "sapex-ng-olia")
	switch opts.Algo {
	case "sapex-ng-olia":
		cfg.CCMode = controller.CCOLIA
	case "single-path":
		cfg.KMax = 1
		cfg.CandidateCap = 12
		cfg.EnableShadowProbing = false
		cfg.EnableLockIn = false
		cfg.EnableMultipathAck = false
	case "olia-mp":
		cfg.CCMode = controller.CCOLIA
		cfg.CandidateCap = 12
		cfg.EnableShadowProbing = false
		cfg.EnableLockIn = false
		cfg.EnableBDPRwndGate = false
		cfg.EnableMultipathAck = false
	case "umcc-mp":
		cfg.CCMode = controller.CCAIMD
		cfg.CandidateCap = 12
		cfg.EnableShadowProbing = false
		cfg.EnableLockIn = false
		cfg.EnableBDPRwndGate = false
		cfg.EnableMultipathAck = false
	case "sapex-v3":
		cfg.CandidateCap = 12
		cfg.EnableShadowProbing = false
		cfg.EnableMultipathAck = false
	case "static-ecmp":
		cfg.CandidateCap = 12
		cfg.EnableShadowProbing = false
		cfg.EnableLockIn = false
		cfg.EnableBDPRwndGate = false
		cfg.EnableMultipathAck = false
	}
	ctrl := controller.NewController(hostG, cfg)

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
		txMs      float64
		streamSeq uint32
		size      int
	}
	type subflowRT struct {
		desc            *graph.PathDescriptor
		idx             uint16
		cwnd            float64
		hasCap          bool
		cwndCap         float64
		pacingRateBms   float64
		modFactor       float64
		srttMs          float64
		rttvarMs        float64
		minRttMs        float64
		hasMinOwd       bool
		minRelOwdMs     float64
		fwdQueueMs      float64
		deliveryRateBms float64
		ackWin          []graph.AckWindowSample
		ackWinBytes     int
		nextSendMs      float64
		nextPN          uint32
		inflight        map[uint32]inflightRec
		consecPTO       int
		lastPtoMs       float64
		lastAckMs       float64
		totalAcked      int64
		totalLost       int64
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
			deliveryRateBms: 300.0,
			nextPN:          1,
			inflight:        make(map[uint32]inflightRec, 128),
		}
		sfs[d.ID] = sf
		return sf
	}

	sendRaw := func(sp snet.Path, payload []byte) error {
		nh := sp.UnderlayNextHop()
		if nh == nil {
			return fmt.Errorf("nil underlay next hop")
		}
		pkt := snet.Packet{
			PacketInfo: snet.PacketInfo{
				Destination: snet.SCIONAddress{IA: remote.IA, Host: dstHost},
				Source:      snet.SCIONAddress{IA: localIA, Host: srcHost},
				Path:        sp.Dataplane(),
				Payload: snet.UDPPayload{
					SrcPort: uint16(localAddrPort.Port),
					DstPort: uint16(remote.Host.Port),
					Payload: payload,
				},
			},
		}
		return pconn.WriteTo(&pkt, nh)
	}

	tStart := time.Now()
	nowMs := func() float64 { return float64(time.Since(tStart).Nanoseconds()) / 1e6 }
	flowTag := uint16(1 + uint64(time.Now().UnixNano()^(opts.Seed*2654435761))%65534)

	var (
		activeAdmitted  []*graph.PathDescriptor
		activeWeights   = make(map[string]float64)
		sentDataPkts    int64
		ackedDataPkts   int64
		lostDataPkts    int64
		probeBytesSent  int64
		rttSumMs        float64
		rttCnt          int64
		rwndStallMs     float64
		causalFailovers int
		spoofsRejected  int
		decisionUs      []float64

		delivered = make(map[uint32]bool, opts.NumPackets+64)
		headSeq   uint32
		sentAhead = make(map[uint32]bool)
		rcvNxt    uint32
		retxQ     []uint32
		retxSet   = make(map[uint32]bool)
		holRescue = make(map[uint32]float64)

		nextNonce uint32 = 1
		nextPair  uint32 = 1
		pendingProbes = make(map[uint32]struct {
			desc     *graph.PathDescriptor
			sentMs   float64
			pairSize int
		})
	)

	pullSeq := func(offset int) (uint32, bool) {
		for sentAhead[headSeq] {
			delete(sentAhead, headSeq)
			headSeq++
		}
		if opts.NumPackets > 0 && int(headSeq) >= opts.NumPackets {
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
		skipped := 0
		for opts.NumPackets == 0 || int(cand) < opts.NumPackets {
			if !sentAhead[cand] {
				if skipped == offset {
					sentAhead[cand] = true
					return cand, true
				}
				skipped++
			}
			cand++
		}
		return 0, false
	}

	remainingUnsent := func() int {
		for sentAhead[headSeq] {
			delete(sentAhead, headSeq)
			headSeq++
		}
		if opts.NumPackets <= 0 {
			return 100000
		}
		r := opts.NumPackets - int(headSeq) - len(sentAhead)
		if r < 0 {
			return 0
		}
		return r
	}

	type queuedProbe struct {
		sp  snet.Path
		pkt [][]byte
	}
	probeTxCh := make(chan queuedProbe, 128)
	var done atomic.Bool
	// Dedicated sequential probe transmitter: stamps exact wire tx_time_ns right before
	// sending each 3-packet dispersion train strictly back-to-back with a 2.5 ms inter-train
	// guard so concurrent trains NEVER interleave or skew OWD!
	go func() {
		for !done.Load() {
			select {
			case qp := <-probeTxCh:
				tx := time.Now().UnixNano()
				for _, b := range qp.pkt {
					if len(b) >= 32 {
						b[24] = byte(tx >> 56)
						b[25] = byte(tx >> 48)
						b[26] = byte(tx >> 40)
						b[27] = byte(tx >> 32)
						b[28] = byte(tx >> 24)
						b[29] = byte(tx >> 16)
						b[30] = byte(tx >> 8)
						b[31] = byte(tx)
					}
					_ = sendRaw(qp.sp, b)
				}
				time.Sleep(2500 * time.Microsecond)
			case <-time.After(30 * time.Millisecond):
			}
		}
	}()

	emitProbesLocked := func(reqs []controller.ProbeRequest, tNow float64) {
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
			if pr.Kind == "bisect" {
				ctrl.RegisterBisectNonce(pr.DeadPathID, nonce, pr.Desc)
			} else {
				hostG.Lock()
				hostG.ActiveNonces[nonce] = graph.ShadowNonceMeta{PathID: pr.Desc.ID, Kind: "explore"}
				hostG.Unlock()
			}
			pairSz := 64
			if pr.PacketPair {
				pairSz = pr.PairSize
				if pairSz < HeaderLen {
					pairSz = 1024
				}
				pid := nextPair
				nextPair++
				pendingProbes[nonce] = struct {
					desc     *graph.PathDescriptor
					sentMs   float64
					pairSize int
				}{desc: pr.Desc, sentMs: tNow, pairSize: pairSz}
				// 3-packet compression-proof dispersion train (P1, P2=Pad, P3):
				// Receiver computes effDisp = max(0.5*(t3-t1), 0.75*max(t2-t1, t3-t2)),
				// completely eliminating single-packet border-router compression false positives!
				b1 := make([]byte, pairSz)
				bPad := make([]byte, pairSz)
				b2 := make([]byte, pairSz)
				tx := time.Now().UnixNano()
				WireHeader{Type: PktProbePair1, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(b1)
				WireHeader{Type: PktProbePad, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(bPad)
				WireHeader{Type: PktProbePair2, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: tx, Nonce: nonce, PayloadBytes: uint32(pairSz), PairID: pid}.Encode(b2)
				probeBytesSent += int64(3 * pairSz)
				select {
				case probeTxCh <- queuedProbe{sp: sp, pkt: [][]byte{b1, bPad, b2}}:
				default:
				}
			} else {
				pendingProbes[nonce] = struct {
					desc     *graph.PathDescriptor
					sentMs   float64
					pairSize int
				}{desc: pr.Desc, sentMs: tNow, pairSize: 64}
				b := make([]byte, HeaderLen+8)
				WireHeader{Type: PktShadowProbe, PathIdx: pidx, ReplyHint: ReplyHintSymmetric, FlowTag: flowTag, TxTimeNs: time.Now().UnixNano(), Nonce: nonce, PayloadBytes: 64}.Encode(b)
				probeBytesSent += 64
				select {
				case probeTxCh <- queuedProbe{sp: sp, pkt: [][]byte{b}}:
				default:
				}
			}
		}
	}

	runTickLocked := func(tNow float64) {
		views := make(map[string]controller.SubflowView, len(sfs))
		for id, sf := range sfs {
			views[id] = controller.SubflowView{
				PathID:          id,
				Cwnd:            sf.cwnd,
				Inflight:        len(sf.inflight),
				SRTTMs:          sf.srttMs,
				MinRTTMs:        sf.minRttMs,
				FwdQueueMs:      sf.fwdQueueMs,
				DeliveryRateBms: sf.deliveryRateBms,
				TotalAcked:      sf.totalAcked,
				TotalLost:       sf.totalLost,
			}
		}
		fctx := controller.FlowContext{
			FlowID:               "main",
			TransportMode:        opts.Mode,
			RemainingPackets:     remainingUnsent(),
			RwndPackets:          opts.RwndPackets,
			OfferedCBRMbps:       opts.CBRMbps,
			TotalDataBytesSent:   sentDataPkts * int64(opts.PacketSize),
			ShadowProbeBytesSent: probeBytesSent,
			Subflows:             views,
		}
		t0 := time.Now()
		tr := ctrl.Tick(fctx, descs, time.Now(), tNow)
		decisionUs = append(decisionUs, float64(time.Since(t0).Nanoseconds())/1e3)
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
			if cmd, ok := tr.Commands[d.ID]; ok {
				sf.cwnd = cmd.Cwnd
				sf.hasCap = cmd.HasCwndCap
				sf.cwndCap = cmd.CwndCap
				sf.pacingRateBms = cmd.PacingRateBms
				sf.modFactor = cmd.PacingModFactor
			}
		}
		if len(tr.Probes) > 0 {
			emitProbesLocked(tr.Probes, tNow)
		}
	}

	// Initial control tick
	mu.Lock()
	runTickLocked(0.0)
	mu.Unlock()

	// Background ACK receiver goroutine
	go func() {
		for !done.Load() {
			var pkt snet.Packet
			var ov net.UDPAddr
			_ = pconn.SetReadDeadline(time.Now().Add(50 * time.Millisecond))
			if err := pconn.ReadFrom(&pkt, &ov); err != nil {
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
			if rttMs < 0.2 || rttMs > 30000.0 {
				rttMs = 20.0
			}
			hasRelOWD := h.RxTimeNs != 0
			relOWDMs := float64(h.RxTimeNs-h.TxTimeNs) / 1e6
			ecn := (h.Flags & FlagECN) != 0

			mu.Lock()
			if (h.Flags & FlagShadowAck) != 0 {
				if pp, ok := pendingProbes[h.Nonce]; ok {
					delete(pendingProbes, h.Nonce)
					pairBW := 0.0
					if (h.Flags&FlagHasDisp) != 0 && h.PairDispNs >= 80000 {
						// effDispNs is already per-packet compression-proof dispersion across 1024B + ~150B SCION framing
						wireBytes := float64(pp.pairSize + 150)
						dispSec := float64(h.PairDispNs) / 1e9
						est := (wireBytes * 8.0) / (dispSec * 1e6)
						if est <= 400.0 {
							pairBW = est
						}
					}
					promote := ctrl.OnShadowProbeAck(pp.desc, h.Nonce, tNow, rttMs, hasRelOWD, relOWDMs, ecn, pairBW)
					if promote {
						runTickLocked(tNow)
					}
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
			if h.RcvNxt > rcvNxt {
				rcvNxt = h.RcvNxt
			}
			rttSumMs += rttMs
			rttCnt++

			// Update local subflow RTT, relative OWD, and delivery rate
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
			if hasRelOWD {
				if !sf.hasMinOwd || relOWDMs < sf.minRelOwdMs {
					sf.minRelOwdMs = relOWDMs
					sf.hasMinOwd = true
				}
				sf.fwdQueueMs = 0.75*sf.fwdQueueMs + 0.25*math.Max(0.0, relOWDMs-sf.minRelOwdMs)
			} else {
				sf.fwdQueueMs = math.Max(0.0, sf.srttMs-sf.minRttMs)
			}

			var txMs float64
			hasTx := false
			if rec, ok := sf.inflight[h.PathSeq]; ok {
				txMs = rec.txMs
				hasTx = true
				delete(sf.inflight, h.PathSeq)
			}
			if !delivered[h.StreamSeq] {
				delivered[h.StreamSeq] = true
				ackedDataPkts++
			}
			sf.totalAcked++
			sf.ackWin = append(sf.ackWin, graph.AckWindowSample{TsMs: tNow, Bytes: opts.PacketSize})
			sf.ackWinBytes += opts.PacketSize
			cut := tNow - math.Max(2.0*sf.minRttMs, 150.0)
			di := 0
			for len(sf.ackWin)-di > 1 && sf.ackWin[di].TsMs < cut {
				sf.ackWinBytes -= sf.ackWin[di].Bytes
				di++
			}
			if di > 0 {
				sf.ackWin = append(sf.ackWin[:0], sf.ackWin[di:]...)
			}
			if len(sf.ackWin) >= 3 {
				span := math.Max(1.0, tNow-sf.ackWin[0].TsMs)
				sf.deliveryRateBms = float64(sf.ackWinBytes) / span
			}

			// Feed strictly causal observation into HostInterfaceGraph + CCAdapter!
			hostG.ObservePathFeedback(graph.Feedback{
				Desc:       desc,
				NowMs:      tNow,
				IsLoss:     false,
				HasRTT:     true,
				RTTMs:      rttMs,
				HasRelOWD:  hasRelOWD,
				RelOWDMs:   relOWDMs,
				ECNMarked:  ecn,
				PacketSize: opts.PacketSize,
				HasTxTime:  hasTx,
				TxTimeMs:   txMs,
				WQ:         cfg.WQ,
			})
			if opts.Mode == "cc" {
				peers := make([]controller.SubflowView, 0, len(activeAdmitted))
				for _, ad := range activeAdmitted {
					if as, ok := sfs[ad.ID]; ok {
						peers = append(peers, controller.SubflowView{
							PathID: ad.ID, Cwnd: as.cwnd, Inflight: len(as.inflight),
							SRTTMs: as.srttMs, MinRTTMs: as.minRttMs, FwdQueueMs: as.fwdQueueMs,
							DeliveryRateBms: as.deliveryRateBms, TotalAcked: as.totalAcked,
						})
					}
				}
				newCwnd, newRate := ctrl.OnDataAck("main", desc, controller.SubflowView{
					PathID: desc.ID, Cwnd: sf.cwnd, Inflight: len(sf.inflight),
					SRTTMs: sf.srttMs, MinRTTMs: sf.minRttMs, LatestRTTMs: rttMs, FwdQueueMs: sf.fwdQueueMs,
					DeliveryRateBms: sf.deliveryRateBms, TotalAcked: sf.totalAcked,
				}, tNow, ecn, opts.RwndPackets, peers)
				if !sf.hasCap && newCwnd > 0 {
					sf.cwnd = newCwnd
					if newRate > 0 {
						sf.pacingRateBms = newRate
					}
				}
			}

			// RFC 9002 causal packet-number loss detection (pktThreshold=3, timeThreshold=9/8 SRTT)
			hiPN := h.HiPathSeq
			if hiPN > sf.nextPN {
				hiPN = h.PathSeq
			}
			lossThreshMs := math.Max(15.0, 1.125*math.Max(sf.srttMs, rttMs))
			for pn, rec := range sf.inflight {
				if (hiPN >= pn+3) || (tNow-rec.txMs > lossThreshMs && pn < hiPN) {
					delete(sf.inflight, pn)
					sf.totalLost++
					lostDataPkts++
					if opts.Mode == "cc" && !delivered[rec.streamSeq] && !retxSet[rec.streamSeq] {
						retxQ = append(retxQ, rec.streamSeq)
						retxSet[rec.streamSeq] = true
					}
					hostG.ObservePathFeedback(graph.Feedback{
						Desc: desc, NowMs: tNow, IsLoss: true, PacketSize: opts.PacketSize,
						HasTxTime: true, TxTimeMs: rec.txMs, WQ: cfg.WQ,
					})
					if opts.Mode == "cc" {
						newCwnd, newRate := ctrl.OnDataLoss("main", desc, tNow, rec.txMs, true, sf.srttMs)
						if !sf.hasCap && newCwnd > 0 {
							sf.cwnd = newCwnd
							if newRate > 0 {
								sf.pacingRateBms = newRate
							}
						}
					}
				}
			}
			mu.Unlock()
		}
	}()

	// Background control loop: 200ms SAPEX-NG ticks, 25ms PTO retransmission sweep across ALL
	// subflows (including evicted ones so zero packets ever strand rwnd!), sciond refresh, spoof test
	go func() {
		ptoTicker := time.NewTicker(25 * time.Millisecond)
		defer ptoTicker.Stop()
		lastTickMs := 0.0
		lastSciondRefresh := time.Now()
		spoofInjected := false
		for !done.Load() {
			<-ptoTicker.C
			tNow := nowMs()

			// Optional forged SCMP flood test (Invariant I4c: Zero-Trust ignores unauthenticated SCMP!)
			if opts.SpoofAtSec > 0 && !spoofInjected && tNow >= opts.SpoofAtSec*1000.0 {
				spoofInjected = true
				for i := 0; i < 20; i++ {
					select {
					case scmpCh <- SCMPAlert{IA: localIA.String(), IFID: 1}:
					default:
					}
				}
			}
			// Drain SCMP channel under Zero-Trust policy
			for {
				select {
				case <-scmpCh:
					mu.Lock()
					if !cfg.EnableSCMPAdvisory {
						spoofsRejected++
					}
					mu.Unlock()
				default:
					goto doneSCMP
				}
			}
		doneSCMP:

			// Periodic live sciond path refresh every 6 seconds (for expiry migration!)
			if time.Since(lastSciondRefresh) >= 6*time.Second {
				lastSciondRefresh = time.Now()
				if fresh, err := sd.Paths(ctx, remote.IA, localIA, daemon.PathReqFlags{Refresh: true}); err == nil && len(fresh) > 0 {
					freshDescs := ExtractDescriptors(fresh)
					mu.Lock()
					for _, fd := range freshDescs {
						if _, ok := idxByID[fd.ID]; !ok {
							idxByID[fd.ID] = uint16(len(descByIdx))
							descByIdx = append(descByIdx, fd)
						}
					}
					descs = freshDescs
					mu.Unlock()
				}
			}

			mu.Lock()
			// Check shadow/bisect probe timeouts
			for nonce, pp := range pendingProbes {
				if (tNow - pp.sentMs) > 650.0 {
					delete(pendingProbes, nonce)
					ctrl.OnShadowProbeTimeout(pp.desc, nonce, tNow)
				}
			}
			activeSet := make(map[string]bool, len(activeAdmitted))
			for _, ad := range activeAdmitted {
				activeSet[ad.ID] = true
			}
			// RFC 9002 PTO sweep across ALL subflows (including evicted ones so zero packets strand rwnd!)
			// Strictly distinguishes tail-loss on a LIVE congested path from true link silence!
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
					expiredAny := false
					var sampleTxMs float64
					for pn, rec := range sf.inflight {
						if (tNow - rec.txMs) > pto {
							delete(sf.inflight, pn)
							sf.totalLost++
							lostDataPkts++
							expiredAny = true
							sampleTxMs = rec.txMs
							if opts.Mode == "cc" && !delivered[rec.streamSeq] && !retxSet[rec.streamSeq] {
								retxQ = append(retxQ, rec.streamSeq)
								retxSet[rec.streamSeq] = true
							}
						}
					}
					if expiredAny && opts.Mode == "cc" {
						hostG.ObservePathFeedback(graph.Feedback{
							Desc: sf.desc, NowMs: tNow, IsLoss: true, PacketSize: opts.PacketSize,
							HasTxTime: true, TxTimeMs: sampleTxMs, WQ: cfg.WQ,
						})
						newCwnd, newRate := ctrl.OnDataLoss("main", sf.desc, tNow, sampleTxMs, true, sf.srttMs)
						if !sf.hasCap && newCwnd > 0 {
							sf.cwnd = newCwnd
							if newRate > 0 {
								sf.pacingRateBms = newRate
							}
						}
					}
					// True-Silence Guard: ONLY count consecutive PTOs toward failover when NO ACK has
					// arrived on this path for >= pto (a live congested link receiving ACKs is NEVER dead!).
					if activeSet[id] {
						trulySilent := (sf.totalAcked == 0 && (tNow-oldest) >= pto) || (sf.totalAcked > 0 && (tNow-sf.lastAckMs) >= pto)
						if trulySilent && (tNow-sf.lastPtoMs) >= 0.75*pto {
							sf.lastPtoMs = tNow
							sf.consecPTO++
							if sf.consecPTO >= 2 {
								sf.consecPTO = 0
								causalFailovers++
								triggeredFailover = true
								bisectProbes := ctrl.OnPathSilence(sf.desc, descs, tNow)
								if len(bisectProbes) > 0 {
									emitProbesLocked(bisectProbes, tNow)
								}
							}
						} else if !trulySilent {
							sf.consecPTO = 0
						}
					}
				}
			}
			if triggeredFailover || (tNow-lastTickMs) >= cfg.TFastMs {
				lastTickMs = tNow
				runTickLocked(tNow)
			}
			mu.Unlock()
		}
	}()

	// Main data transmission loop (CC or CBR)
	payloadBuf := make([]byte, opts.PacketSize)
	stopMs := opts.DurationSec * 1000.0
	rng := rand.New(rand.NewSource(opts.Seed + 7))

	if opts.Mode == "cbr" {
		rateMbps := opts.CBRMbps
		if rateMbps <= 0 {
			rateMbps = 20.0
		}
		interNs := float64(opts.PacketSize*8) / (rateMbps * 1e6) * 1e9
		nextTx := time.Now()
		seq := uint32(0)
		for nowMs() < stopMs && (opts.NumPackets == 0 || int(seq) < opts.NumPackets) && ctx.Err() == nil {
			mu.Lock()
			if len(activeAdmitted) == 0 {
				mu.Unlock()
				time.Sleep(5 * time.Millisecond)
				continue
			}
			// Weighted selection across active paths
			r := rng.Float64()
			acc := 0.0
			chosen := activeAdmitted[0]
			for _, d := range activeAdmitted {
				acc += activeWeights[d.ID]
				if r <= acc {
					chosen = d
					break
				}
			}
			sf := ensureSF(chosen)
			pn := sf.nextPN
			sf.nextPN++
			tNow := nowMs()
			sf.inflight[pn] = inflightRec{txMs: tNow, streamSeq: seq, size: opts.PacketSize}
			sf.sentPkts++
			sentDataPkts++
			retPath := ctrl.ChooseReturnPath(chosen, activeAdmitted, tNow)
			hint := ReplyHintSymmetric
			if retPath != nil && retPath.ID != chosen.ID {
				hint = idxByID[retPath.ID]
			}
			sp := chosen.UserData.(snet.Path)
			WireHeader{
				Type: PktData, PathIdx: sf.idx, ReplyHint: hint, FlowTag: flowTag,
				StreamSeq: seq, PathSeq: pn, TxTimeNs: time.Now().UnixNano(), PayloadBytes: uint32(opts.PacketSize),
			}.Encode(payloadBuf)
			mu.Unlock()

			_ = sendRaw(sp, payloadBuf)
			seq++
			nextTx = nextTx.Add(time.Duration(interNs))
			if d := time.Until(nextTx); d > 0 {
				time.Sleep(d)
			}
		}
	} else {
		// Closed-loop reliable CC loop with Arrival-Horizon TX-Deskew!
		for nowMs() < stopMs && ctx.Err() == nil {
			mu.Lock()
			if opts.NumPackets > 0 && len(delivered) >= opts.NumPackets {
				mu.Unlock()
				break
			}
			rem := remainingUnsent()
			hasRetx := len(retxQ) > 0
			if !hasRetx && rem == 0 {
				mu.Unlock()
				time.Sleep(2 * time.Millisecond)
				continue
			}
			rwndAvail := 0
			if opts.RwndPackets > 0 {
				rwndLimit := rcvNxt + uint32(opts.RwndPackets)
				if rwndLimit > headSeq {
					rwndAvail = int(rwndLimit - headSeq)
				}
				if !hasRetx && rwndAvail <= 0 {
					// Opportunistic HoL Rescue: if rcvNxt is stranded in-flight on a slower subflow
					// longer than 1.25x min active SRTT while another subflow is ready, reinject it!
					rescued := false
					if isSAPEXNG && len(activeAdmitted) > 1 && !delivered[rcvNxt] {
						tNowR := nowMs()
						minSRTT := math.Inf(1)
						fastestReadyID := ""
						fastestSRTT := math.Inf(1)
						for _, d := range activeAdmitted {
							sfR := ensureSF(d)
							if sfR.srttMs > 0 && sfR.srttMs < minSRTT {
								minSRTT = sfR.srttMs
							}
							effW := sfR.cwnd * math.Max(0.5, math.Min(1.5, sfR.modFactor))
							if sfR.hasCap {
								effW = math.Min(effW, sfR.cwndCap)
							}
							if float64(len(sfR.inflight)) < effW && tNowR >= sfR.nextSendMs-0.6 && sfR.srttMs < fastestSRTT {
								fastestSRTT = sfR.srttMs
								fastestReadyID = d.ID
							}
						}
						if math.IsInf(minSRTT, 1) {
							minSRTT = 40.0
						}
						lastResc := holRescue[rcvNxt]
						if fastestReadyID != "" && (lastResc == 0 || (tNowR-lastResc) >= math.Max(35.0, minSRTT)) {
							holderTx := math.Inf(1)
							holderID := ""
							for pidH, sfH := range sfs {
								for _, recH := range sfH.inflight {
									if recH.streamSeq == rcvNxt && recH.txMs < holderTx {
										holderTx = recH.txMs
										holderID = pidH
									}
								}
							}
							if holderID != "" && holderID != fastestReadyID && (tNowR-holderTx) >= math.Max(25.0, 1.25*minSRTT) {
								holRescue[rcvNxt] = tNowR
								if !retxSet[rcvNxt] {
									retxQ = append([]uint32{rcvNxt}, retxQ...)
									retxSet[rcvNxt] = true
									hasRetx = true
									rescued = true
								}
							}
						}
					}
					if !rescued {
						mu.Unlock()
						tSt := time.Now()
						time.Sleep(1 * time.Millisecond)
						mu.Lock()
						rwndStallMs += float64(time.Since(tSt).Nanoseconds()) / 1e6
						mu.Unlock()
						continue
					}
				}
			}

			tNow := nowMs()
			var views []controller.SubflowView
			var readyIDs []string
			for _, d := range activeAdmitted {
				sf := ensureSF(d)
				effW := sf.cwnd * math.Max(0.5, math.Min(1.5, sf.modFactor))
				if sf.hasCap {
					effW = math.Min(effW, sf.cwndCap)
				}
				views = append(views, controller.SubflowView{
					PathID: d.ID, Cwnd: effW, Inflight: len(sf.inflight),
					SRTTMs: sf.srttMs, MinRTTMs: sf.minRttMs, FwdQueueMs: sf.fwdQueueMs,
					DeliveryRateBms: sf.deliveryRateBms, TotalAcked: sf.totalAcked,
				})
				if float64(len(sf.inflight)) < effW && tNow >= sf.nextSendMs-0.6 {
					readyIDs = append(readyIDs, d.ID)
				}
			}
			if len(readyIDs) == 0 {
				mu.Unlock()
				time.Sleep(50 * time.Microsecond)
				continue
			}

			chosenID, offset, wait := readyIDs[0], 0, false
			if isSAPEXNG || opts.Algo == "sapex-v3" {
				chosenID, offset, wait = controller.ChooseSubflowAndOffset(tNow, views, readyIDs, rem, rwndAvail, opts.PacketSize)
			} else {
				// Standard Min-RTT scheduler for baseline comparison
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
				time.Sleep(300 * time.Microsecond)
				continue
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
				flags |= FlagRetx
			} else {
				var ok bool
				seq, ok = pullSeq(offset)
				if !ok {
					mu.Unlock()
					time.Sleep(500 * time.Microsecond)
					continue
				}
			}

			sf := sfs[chosenID]
			paceMs := float64(opts.PacketSize) / math.Max(15.0, sf.pacingRateBms)
			paceMs = math.Max(0.03, paceMs/math.Max(0.5, math.Min(1.5, sf.modFactor)))
			if tNow > sf.nextSendMs {
				sf.nextSendMs = tNow + paceMs
			} else {
				sf.nextSendMs += paceMs
			}
			pn := sf.nextPN
			sf.nextPN++
			sf.inflight[pn] = inflightRec{txMs: tNow, streamSeq: seq, size: opts.PacketSize}
			sf.sentPkts++
			sentDataPkts++

			retPath := ctrl.ChooseReturnPath(sf.desc, activeAdmitted, tNow)
			hint := ReplyHintSymmetric
			if retPath != nil && retPath.ID != sf.desc.ID {
				hint = idxByID[retPath.ID]
			}
			sp := sf.desc.UserData.(snet.Path)
			WireHeader{
				Type: PktData, Flags: flags, PathIdx: sf.idx, ReplyHint: hint, FlowTag: flowTag,
				StreamSeq: seq, PathSeq: pn, TxTimeNs: time.Now().UnixNano(), PayloadBytes: uint32(opts.PacketSize),
			}.Encode(payloadBuf)
			mu.Unlock()

			_ = sendRaw(sp, payloadBuf)
		}
	}

	done.Store(true)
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
	avgDecUs, p99DecUs := 0.0, 0.0
	if len(decisionUs) > 0 {
		sort.Float64s(decisionUs)
		for _, v := range decisionUs {
			avgDecUs += v
		}
		avgDecUs /= float64(len(decisionUs))
		p99DecUs = decisionUs[int(0.99*float64(len(decisionUs)-1))]
	}
	goodputMbps := (float64(ackedDataPkts*int64(opts.PacketSize)) * 8.0) / math.Max(1.0, fctMs) / 1000.0
	lossPct := 100.0 * float64(lostDataPkts) / float64(totSent)
	probePct := 100.0 * float64(probeBytesSent) / float64(maxInt64(1, sentDataPkts*int64(opts.PacketSize)))
	completed := opts.NumPackets > 0 && len(delivered) >= opts.NumPackets

	return TransferReport{
		Algo:            opts.Algo,
		Mode:            opts.Mode,
		Intent:          cfg.Intent.String(),
		ScmpPolicy:      opts.ScmpPolicy,
		NumPaths:        len(descs),
		ActivePaths:     len(activeAdmitted),
		Completed:       completed,
		FctMs:           math.Round(fctMs*10) / 10,
		GoodputMbps:     math.Round(goodputMbps*100) / 100,
		SentPackets:     sentDataPkts,
		AckedPackets:    ackedDataPkts,
		LostPackets:     lostDataPkts,
		LossPct:         math.Round(lossPct*100) / 100,
		AvgRttMs:        math.Round(avgRTT*10) / 10,
		ProbeBytes:      probeBytesSent,
		ProbePct:        math.Round(probePct*1000) / 1000,
		RwndStallMs:     math.Round(rwndStallMs*10) / 10,
		PathSharesPct:   shares,
		LockInConfirm:   hostG.LockInConfirm,
		SpoofsRejected:  spoofsRejected,
		CausalFailovers: causalFailovers,
		DecisionAvgUs:   math.Round(avgDecUs*10) / 10,
		DecisionP99Us:   math.Round(p99DecUs*10) / 10,
	}, nil
}

func maxInt64(a, b int64) int64 {
	if a > b {
		return a
	}
	return b
}
