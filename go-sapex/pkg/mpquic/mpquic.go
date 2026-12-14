// Package mpquic binds SAPEX-NG directly to quic-go (v0.60+) over SCION snet
// or standard UDP sockets, providing:
//   - SCIONPacketConn: net.PacketConn shim pinning a quic.Transport to a chosen snet.Path
//   - Session: wraps a live quic.Conn with SAPEX-NG path curation, live ConnectionStats
//     feedback into the shared HostInterfaceGraph, and zero-downtime RFC 9000 connection
//     migration via quic.Conn.AddPath -> Probe -> Switch (e.g., on preemptive SCION expiry
//     or better hidden-gem corridor discovery).
package mpquic

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"fmt"
	"math"
	"math/big"
	"net"
	"net/netip"
	"sync"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/scionproto/scion/pkg/addr"
	"github.com/scionproto/scion/pkg/daemon"
	"github.com/scionproto/scion/pkg/snet"
	"github.com/tjohn327/go-sapex/pkg/controller"
	"github.com/tjohn327/go-sapex/pkg/graph"
	"github.com/tjohn327/go-sapex/pkg/snetshim"
	"github.com/tjohn327/go-sapex/pkg/v3core"
	"github.com/tjohn327/go-sapex/pkg/v4core"
	"os"
)

type noopSCMPHandler struct{}

func (noopSCMPHandler) Handle(_ *snet.Packet) error { return nil }

// SCIONPacketConn adapts a real SCION snet.PacketConn pinned to a specific
// snet.Path into a standard net.PacketConn consumable by quic.Transport!
type SCIONPacketConn struct {
	mu      sync.RWMutex
	pconn   snet.PacketConn
	localIA addr.IA
	srcHost addr.Host
	srcPort uint16
	remote  *snet.UDPAddr
	dstHost addr.Host
	spath   snet.Path
}

// NewSCIONPacketConn wraps a sciond-configured SCION socket as a net.PacketConn bound to spath.
func NewSCIONPacketConn(ctx context.Context, localAddr string, sd daemon.Connector, remote *snet.UDPAddr, spath snet.Path) (*SCIONPacketConn, error) {
	pconn, localIA, err := snetshim.OpenSCIONPacketConn(ctx, localAddr, sd, noopSCMPHandler{})
	if err != nil {
		return nil, err
	}
	la := pconn.LocalAddr().(*net.UDPAddr)
	lip, _ := netip.ParseAddr(la.IP.String())
	if !lip.IsValid() {
		lip = netip.MustParseAddr("127.0.0.1")
	}
	dip, _ := netip.ParseAddr(remote.Host.IP.String())
	return &SCIONPacketConn{
		pconn:   pconn,
		localIA: localIA,
		srcHost: addr.HostIP(lip),
		srcPort: uint16(la.Port),
		remote:  remote,
		dstHost: addr.HostIP(dip),
		spath:   spath,
	}, nil
}

// SetPath updates the underlying SCION forwarding path atomically.
func (c *SCIONPacketConn) SetPath(sp snet.Path) {
	c.mu.Lock()
	c.spath = sp
	c.mu.Unlock()
}

func (c *SCIONPacketConn) ReadFrom(p []byte) (int, net.Addr, error) {
	for {
		var pkt snet.Packet
		var ov net.UDPAddr
		if err := c.pconn.ReadFrom(&pkt, &ov); err != nil {
			return 0, nil, err
		}
		udpPay, ok := pkt.Payload.(snet.UDPPayload)
		if !ok {
			continue
		}
		n := copy(p, udpPay.Payload)
		return n, c.remote.Host, nil
	}
}

func (c *SCIONPacketConn) WriteTo(p []byte, _ net.Addr) (int, error) {
	c.mu.RLock()
	sp := c.spath
	c.mu.RUnlock()
	if sp == nil || sp.UnderlayNextHop() == nil {
		return 0, fmt.Errorf("mpquic: nil SCION path or next hop")
	}
	pkt := snet.Packet{
		PacketInfo: snet.PacketInfo{
			Destination: snet.SCIONAddress{IA: c.remote.IA, Host: c.dstHost},
			Source:      snet.SCIONAddress{IA: c.localIA, Host: c.srcHost},
			Path:        sp.Dataplane(),
			Payload: snet.UDPPayload{
				SrcPort: c.srcPort,
				DstPort: uint16(c.remote.Host.Port),
				Payload: append([]byte(nil), p...),
			},
		},
	}
	if err := c.pconn.WriteTo(&pkt, sp.UnderlayNextHop()); err != nil {
		return 0, err
	}
	return len(p), nil
}

func (c *SCIONPacketConn) Close() error                       { return c.pconn.Close() }
func (c *SCIONPacketConn) LocalAddr() net.Addr                { return c.pconn.LocalAddr() }
func (c *SCIONPacketConn) SetDeadline(t time.Time) error      { return c.pconn.SetDeadline(t) }
func (c *SCIONPacketConn) SetReadDeadline(t time.Time) error  { return c.pconn.SetReadDeadline(t) }
func (c *SCIONPacketConn) SetWriteDeadline(t time.Time) error { return c.pconn.SetWriteDeadline(t) }

// SCIONServerPacketConn implements net.PacketConn on the server side for quic.Transport.Listen
// over real SCION border routers, reversing each peer's incoming SCION path automatically.
type SCIONServerPacketConn struct {
	mu          sync.RWMutex
	pconn       snet.PacketConn
	localIA     addr.IA
	localHost   addr.Host
	localPort   uint16
	replyPather snet.DefaultReplyPather
	peers       map[string]struct {
		dst      snet.SCIONAddress
		dport    uint16
		rpath    snet.DataplanePath
		ov       net.UDPAddr
		lastSeen time.Time
	}
}

const maxMPQUICServerPeers = 4096

// NewSCIONServerPacketConn binds a SCION-framed net.PacketConn ready for quic.Transport.Listen.
func NewSCIONServerPacketConn(ctx context.Context, localAddr string, sd daemon.Connector) (*SCIONServerPacketConn, error) {
	pconn, localIA, err := snetshim.OpenSCIONPacketConn(ctx, localAddr, sd, noopSCMPHandler{})
	if err != nil {
		return nil, err
	}
	la := pconn.LocalAddr().(*net.UDPAddr)
	lip, _ := netip.ParseAddr(la.IP.String())
	if !lip.IsValid() {
		lip = netip.MustParseAddr("127.0.0.1")
	}
	return &SCIONServerPacketConn{
		pconn:     pconn,
		localIA:   localIA,
		localHost: addr.HostIP(lip),
		localPort: uint16(la.Port),
		peers: make(map[string]struct {
			dst      snet.SCIONAddress
			dport    uint16
			rpath    snet.DataplanePath
			ov       net.UDPAddr
			lastSeen time.Time
		}),
	}, nil
}

func (s *SCIONServerPacketConn) ReadFrom(p []byte) (int, net.Addr, error) {
	for {
		var pkt snet.Packet
		var ov net.UDPAddr
		if err := s.pconn.ReadFrom(&pkt, &ov); err != nil {
			fmt.Fprintf(os.Stderr, "mpquic server ReadFrom err: %v\n", err)
			return 0, nil, err
		}
		udpPay, ok := pkt.Payload.(snet.UDPPayload)
		if !ok {
			continue
		}
		rawP, ok := pkt.Path.(snet.RawPath)
		if !ok {
			continue
		}
		rpath, err := s.replyPather.ReplyPath(rawP)
		if err != nil {
			continue
		}
		if pkt.Source.Host.Type() != addr.HostTypeIP {
			continue
		}
		peerAddr := &net.UDPAddr{
			IP:   pkt.Source.Host.IP().AsSlice(),
			Port: int(udpPay.SrcPort),
		}
		now := time.Now()
		key := peerAddr.String()
		s.mu.Lock()
		if _, exists := s.peers[key]; !exists && len(s.peers) >= maxMPQUICServerPeers {
			oldestK := ""
			oldestT := now
			for k, v := range s.peers {
				if now.Sub(v.lastSeen) > 30*time.Second {
					delete(s.peers, k)
				} else if oldestK == "" || v.lastSeen.Before(oldestT) {
					oldestK = k
					oldestT = v.lastSeen
				}
			}
			if len(s.peers) >= maxMPQUICServerPeers && oldestK != "" {
				delete(s.peers, oldestK)
			}
		}
		s.peers[key] = struct {
			dst      snet.SCIONAddress
			dport    uint16
			rpath    snet.DataplanePath
			ov       net.UDPAddr
			lastSeen time.Time
		}{dst: pkt.Source, dport: udpPay.SrcPort, rpath: rpath, ov: ov, lastSeen: now}
		s.mu.Unlock()
		n := copy(p, udpPay.Payload)
		return n, peerAddr, nil
	}
}

func (s *SCIONServerPacketConn) WriteTo(p []byte, a net.Addr) (int, error) {
	s.mu.RLock()
	peer, ok := s.peers[a.String()]
	s.mu.RUnlock()
	if !ok {
		return 0, fmt.Errorf("mpquic server: unknown peer %s", a.String())
	}
	pkt := snet.Packet{
		PacketInfo: snet.PacketInfo{
			Destination: peer.dst,
			Source:      snet.SCIONAddress{IA: s.localIA, Host: s.localHost},
			Path:        peer.rpath,
			Payload: snet.UDPPayload{
				SrcPort: s.localPort,
				DstPort: peer.dport,
				Payload: append([]byte(nil), p...),
			},
		},
	}
	if err := s.pconn.WriteTo(&pkt, &peer.ov); err != nil {
		return 0, err
	}
	return len(p), nil
}

func (s *SCIONServerPacketConn) Close() error                       { return s.pconn.Close() }
func (s *SCIONServerPacketConn) LocalAddr() net.Addr                { return s.pconn.LocalAddr() }
func (s *SCIONServerPacketConn) SetDeadline(t time.Time) error      { return s.pconn.SetDeadline(t) }
func (s *SCIONServerPacketConn) SetReadDeadline(t time.Time) error  { return s.pconn.SetReadDeadline(t) }
func (s *SCIONServerPacketConn) SetWriteDeadline(t time.Time) error { return s.pconn.SetWriteDeadline(t) }

// Session manages a live quic-go connection paired with a SAPEX-NG Controller
// (legacy v2 Controller or production v3.2 V3Controller), continuously ingesting
// QUIC ConnectionStats into the shared interface graph and supporting
// zero-downtime path migration via quic.Conn.AddPath -> Probe -> Switch.
type Session struct {
	mu           sync.Mutex
	FlowID       string
	Conn         *quic.Conn
	Controller   *controller.Controller
	V3Controller *controller.V3Controller
	V4Controller *controller.V4Controller
	ActiveDesc   *graph.PathDescriptor
	ActiveTr     *quic.Transport
	ownsV3       bool
	ownsV4       bool
	tStart       time.Time
	prevLost     uint64
	prevBytes    uint64
	prevSentPkts uint64
	migrations   int
}

// Close closes the underlying QUIC connection and stops any internally owned controller.
func (s *Session) Close() error {
	var err error
	if s.Conn != nil {
		err = s.Conn.CloseWithError(0, "done")
	}
	if s.ownsV3 && s.V3Controller != nil {
		s.V3Controller.Close()
	}
	if s.ownsV4 && s.V4Controller != nil {
		s.V4Controller.Close()
	}
	return err
}

// DialV4 opens a QUIC session curated by the production SAPEX-NG v4.0 V4Controller.
func DialV4(
	ctx context.Context,
	flowID string,
	tr *quic.Transport,
	remoteAddr net.Addr,
	tlsConf *tls.Config,
	quicConf *quic.Config,
	v4Ctrl *controller.V4Controller,
	candidates []*graph.PathDescriptor,
) (*Session, error) {
	ownsV4 := false
	if v4Ctrl == nil {
		cfg := controller.DefaultV4Config()
		cfg.Core.CcEngine = v4core.EngineSapexV4ExtOlia
		cfg.Core.AllowRxTS = false
		v4Ctrl = controller.NewV4Controller(cfg, time.Now())
		ownsV4 = true
	}
	if len(candidates) > 0 {
		v4Ctrl.SetCandidates(candidates)
	}
	tickRes := v4Ctrl.Tick(v4Ctrl.NowMs(), false, false, 0, 1024, 1400, 0, 1000, 0, map[string]v4core.SubflowRuntime{})
	var anchor *graph.PathDescriptor
	if len(tickRes.Admitted) > 0 {
		anchor = tickRes.Admitted[0]
	} else if len(tickRes.WorkingSet) > 0 {
		anchor = tickRes.WorkingSet[0]
	} else if len(candidates) > 0 {
		anchor = candidates[0]
	}
	conn, err := tr.Dial(ctx, remoteAddr, tlsConf, quicConf)
	if err != nil {
		if ownsV4 {
			v4Ctrl.Close()
		}
		return nil, err
	}
	return &Session{
		FlowID:       flowID,
		Conn:         conn,
		V4Controller: v4Ctrl,
		ActiveDesc:   anchor,
		ActiveTr:     tr,
		ownsV4:       ownsV4,
		tStart:       time.Now(),
	}, nil
}

// DialV3 opens a QUIC session curated by the production SAPEX-NG v3.2 V3Controller
// (External-OLIA / P1+ host graph seam, RTT-only QUIC ConnectionStats ingestion).
func DialV3(
	ctx context.Context,
	flowID string,
	tr *quic.Transport,
	remoteAddr net.Addr,
	tlsConf *tls.Config,
	quicConf *quic.Config,
	v3Ctrl *controller.V3Controller,
	candidates []*graph.PathDescriptor,
) (*Session, error) {
	ownsV3 := false
	if v3Ctrl == nil {
		cfg := controller.DefaultV3Config()
		cfg.Core.CcEngine = v3core.EngineV3ExtOliaAdapter
		cfg.Core.AllowRxTS = false
		v3Ctrl = controller.NewV3Controller(cfg, time.Now())
		ownsV3 = true
	}
	if len(candidates) > 0 {
		v3Ctrl.SetCandidates(candidates)
	}
	tickRes := v3Ctrl.Tick(v3Ctrl.NowMs(), false, false, 0, 1024, 1400, 0, 1000, 0, map[string]v3core.SubflowRuntime{})
	var anchor *graph.PathDescriptor
	if len(tickRes.Admitted) > 0 {
		anchor = tickRes.Admitted[0]
	} else if len(tickRes.WorkingSet) > 0 {
		anchor = tickRes.WorkingSet[0]
	} else if len(candidates) > 0 {
		anchor = candidates[0]
	}
	conn, err := tr.Dial(ctx, remoteAddr, tlsConf, quicConf)
	if err != nil {
		if ownsV3 {
			v3Ctrl.Close()
		}
		return nil, err
	}
	return &Session{
		FlowID:       flowID,
		Conn:         conn,
		V3Controller: v3Ctrl,
		ActiveDesc:   anchor,
		ActiveTr:     tr,
		ownsV3:       ownsV3,
		tStart:       time.Now(),
	}, nil
}

// Dial opens a QUIC session over the SAPEX-NG curated anchor path.
func Dial(
	ctx context.Context,
	flowID string,
	tr *quic.Transport,
	remoteAddr net.Addr,
	tlsConf *tls.Config,
	quicConf *quic.Config,
	ctrl *controller.Controller,
	candidates []*graph.PathDescriptor,
) (*Session, error) {
	if ctrl == nil {
		ctrl = controller.NewController(nil, controller.DefaultConfig())
	}
	trRes := ctrl.Tick(controller.FlowContext{
		FlowID:        flowID,
		TransportMode: "cc",
	}, candidates, time.Now(), 0.0)
	var anchor *graph.PathDescriptor
	if len(trRes.Admitted) > 0 {
		anchor = trRes.Admitted[0]
	} else if len(candidates) > 0 {
		anchor = candidates[0]
	}
	conn, err := tr.Dial(ctx, remoteAddr, tlsConf, quicConf)
	if err != nil {
		return nil, err
	}
	return &Session{
		FlowID:     flowID,
		Conn:       conn,
		Controller: ctrl,
		ActiveDesc: anchor,
		ActiveTr:   tr,
		tStart:     time.Now(),
	}, nil
}

// SyncStats samples live quic-go ConnectionStats and projects RTT & loss innovations
// into SAPEX-NG's host-wide shared HostInterfaceGraph (RTT-only graceful fallback).
func (s *Session) SyncStats() quic.ConnectionStats {
	stats := s.Conn.ConnectionStats()
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ActiveDesc == nil {
		return stats
	}
	nowMs := float64(time.Since(s.tStart).Nanoseconds()) / 1e6
	if s.V4Controller != nil {
		nowMs = s.V4Controller.NowMs()
	} else if s.V3Controller != nil {
		nowMs = s.V3Controller.NowMs()
	}
	rttMs := float64(stats.LatestRTT.Microseconds()) / 1000.0
	if rttMs <= 0 {
		rttMs = float64(stats.SmoothedRTT.Microseconds()) / 1000.0
	}
	if rttMs > 0 && stats.PacketsSent > s.prevSentPkts {
		rawDP := stats.PacketsSent - s.prevSentPkts
		dp := rawDP
		if dp > 64 {
			dp = 64
		}
		ackedPkts := uint32(dp)
		deltaBytes := int64(0)
		if stats.BytesSent > s.prevBytes {
			deltaBytes = int64(stats.BytesSent - s.prevBytes)
		}
		perPktBytes := int(deltaBytes / int64(rawDP))
		if perPktBytes < 256 {
			perPktBytes = 256
		} else if perPktBytes > 1500 {
			perPktBytes = 1500
		}
		if s.V4Controller != nil {
			srttMs := float64(stats.SmoothedRTT.Microseconds()) / 1000.0
			if srttMs <= 0 {
				srttMs = rttMs
			}
			minRttMs := float64(stats.MinRTT.Microseconds()) / 1000.0
			if minRttMs <= 0 {
				minRttMs = rttMs
			}
			sf := v4core.SubflowRuntime{
				Inflight:        8,
				MaxCwnd:         200000,
				PktBytes:        uint32(perPktBytes),
				SRTTMs:          srttMs,
				MinRTTMs:        minRttMs,
				LatestRTTMs:     rttMs,
				TotalAcked:      stats.PacketsSent,
				DeliveryRateBMs: float64(deltaBytes) / srttMs,
			}
			allSFs := map[string]v4core.SubflowRuntime{s.ActiveDesc.ID: sf}
			s.V4Controller.OnAck(
				s.ActiveDesc.ID, nowMs, rttMs, math.NaN(), false,
				uint32(perPktBytes), -1.0, nowMs-rttMs,
				false, false, false, 1024, stats.PacketsSent, 1000,
				sf, allSFs, ackedPkts,
			)
		} else if s.V3Controller != nil {
			srttMs := float64(stats.SmoothedRTT.Microseconds()) / 1000.0
			if srttMs <= 0 {
				srttMs = rttMs
			}
			minRttMs := float64(stats.MinRTT.Microseconds()) / 1000.0
			if minRttMs <= 0 {
				minRttMs = rttMs
			}
			sf := v3core.SubflowRuntime{
				Inflight:        8,
				MaxCwnd:         200000,
				PktBytes:        uint32(perPktBytes),
				SRTTMs:          srttMs,
				MinRTTMs:        minRttMs,
				LatestRTTMs:     rttMs,
				TotalAcked:      stats.PacketsSent,
				DeliveryRateBMs: float64(deltaBytes) / srttMs,
			}
			allSFs := map[string]v3core.SubflowRuntime{s.ActiveDesc.ID: sf}
			s.V3Controller.OnAck(
				s.ActiveDesc.ID, nowMs, rttMs, math.NaN(), false,
				uint32(perPktBytes), -1.0, nowMs-rttMs,
				false, false, false, 1024, stats.PacketsSent, 1000,
				sf, allSFs, ackedPkts,
			)
		} else if s.Controller != nil {
			s.Controller.Graph().ObservePathFeedback(graph.Feedback{
				Desc:       s.ActiveDesc,
				NowMs:      nowMs,
				IsLoss:     false,
				HasRTT:     true,
				RTTMs:      rttMs,
				PacketSize: perPktBytes,
				WQ:         s.Controller.Config().WQ,
			})
		}
	}
	if stats.PacketsLost > s.prevLost {
		if s.V4Controller != nil {
			s.V4Controller.OnLoss(
				s.ActiveDesc.ID, nowMs, nowMs-rttMs, 1200,
				false, false, stats.PacketsSent, 1000,
			)
		} else if s.V3Controller != nil {
			s.V3Controller.OnLoss(
				s.ActiveDesc.ID, nowMs, nowMs-rttMs, 1200,
				false, false, stats.PacketsSent, 1000,
			)
		} else if s.Controller != nil {
			s.Controller.Graph().ObservePathFeedback(graph.Feedback{
				Desc:       s.ActiveDesc,
				NowMs:      nowMs,
				IsLoss:     true,
				PacketSize: 1200,
				WQ:         s.Controller.Config().WQ,
			})
		}
	}
	s.prevLost = stats.PacketsLost
	s.prevBytes = stats.BytesSent
	s.prevSentPkts = stats.PacketsSent
	return stats
}

// MigrateToPath performs a zero-downtime QUIC path probe and switch onto newTr/newDesc
// using quic-go's native AddPath -> Probe -> Switch path manager!
func (s *Session) MigrateToPath(ctx context.Context, newTr *quic.Transport, newDesc *graph.PathDescriptor) error {
	qpath, err := s.Conn.AddPath(newTr)
	if err != nil {
		return fmt.Errorf("mpquic add path: %w", err)
	}
	if err := qpath.Probe(ctx); err != nil {
		_ = qpath.Close()
		return fmt.Errorf("mpquic probe path: %w", err)
	}
	if err := qpath.Switch(); err != nil {
		_ = qpath.Close()
		return fmt.Errorf("mpquic switch path: %w", err)
	}
	s.mu.Lock()
	s.ActiveTr = newTr
	s.ActiveDesc = newDesc
	s.migrations++
	s.mu.Unlock()
	return nil
}

// Migrations returns the count of completed zero-downtime QUIC path migrations.
func (s *Session) Migrations() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.migrations
}

// GenerateSelfSignedTLSConfig creates an ephemeral ECDSA TLS 1.3 config for testing/demos.
func GenerateSelfSignedTLSConfig(alpn string) (*tls.Config, *tls.Config, error) {
	priv, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, nil, err
	}
	tmpl := x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: "sapex-ng.scion.local"},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(24 * time.Hour),
		KeyUsage:     x509.KeyUsageKeyEncipherment | x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		DNSNames:     []string{"localhost", "sapex-ng.scion.local"},
		IPAddresses:  []net.IP{net.ParseIP("127.0.0.1")},
	}
	der, err := x509.CreateCertificate(rand.Reader, &tmpl, &tmpl, &priv.PublicKey, priv)
	if err != nil {
		return nil, nil, err
	}
	cert := tls.Certificate{Certificate: [][]byte{der}, PrivateKey: priv}
	srvTLS := &tls.Config{
		Certificates: []tls.Certificate{cert},
		NextProtos:   []string{alpn},
		MinVersion:   tls.VersionTLS13,
	}
	cliTLS := &tls.Config{
		InsecureSkipVerify: true,
		NextProtos:         []string{alpn},
		MinVersion:         tls.VersionTLS13,
	}
	return srvTLS, cliTLS, nil
}
