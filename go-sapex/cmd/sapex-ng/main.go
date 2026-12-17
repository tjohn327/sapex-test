// Command sapex-ng is the standalone real SCION multipath client/server binary
// powered by the go-sapex v4.0 library (4-Plane Cluster CC + Hybrid SBD + SCION snet + sciond + quic-go).
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/scionproto/scion/pkg/daemon"
	"github.com/scionproto/scion/pkg/snet"
	"github.com/tjohn327/go-sapex/pkg/controller"
	"github.com/tjohn327/go-sapex/pkg/mpquic"
	"github.com/tjohn327/go-sapex/pkg/snetshim"
	"github.com/tjohn327/go-sapex/pkg/v4core"
)

func main() {
	server := flag.Bool("server", false, "Run as cooperative SAPEX-NG v4.0 SCION receiver")
	mpquicServer := flag.Bool("mpquic-server", false, "Run as real SCION quic-go TLS 1.3 echo server")
	mpquicClient := flag.Bool("mpquic-client", false, "Run real SCION quic-go client with live AddPath->Probe->Switch migration")
	local := flag.String("local", "127.0.0.1:0", "Local UDP listen address (ip:port)")
	remote := flag.String("remote", "", "Remote SCION UDP address (ISD-AS,ip:port)")
	sciond := flag.String("sciond", "127.0.0.1:30255", "SCION daemon gRPC address")
	local2 := flag.String("local2", "", "Optional secondary physical NIC local UDP address (dual-NIC multi-homing)")
	sciond2 := flag.String("sciond2", "", "Optional secondary SrcAS SCION daemon gRPC address")
	noIfaceAware := flag.Bool("no-iface-aware", false, "Single-factor ablation: disable v4.1 Tier-A interface-aware SBD")
	slowVetoThresh := flag.Float64("slow-veto-thresh", 0.36, "v4.1 multi-scale passive veto correlation threshold")
	algo := flag.String("algo", "sapex-v4", "Algorithm: sapex-v4 | sapex-ng | sapex-v4-olia | mp-bbrv3-uncoupled | mpquic-olia | mpquic-olia-firstk | mp-balia | mp-wvegas | rfc8382-sbd | dpp-v32 | static-ecmp | single-path")
	mode := flag.String("mode", "cc", "Transport mode: cc | cbr")
	class := flag.String("class", "auto", "Traffic class (C1-C5): auto | interactive | media | bulk | scavenger | cbr")
	intent := flag.String("intent", "", "Legacy alias for -class")
	coex := flag.String("coex", "auto", "Internal coexistence ablation profile: auto | cubic-strict | bbr-competitive")
	l4s := flag.Bool("l4s", false, "Enable negotiated L4S ECT(1) with RFC 9331 Classic-Queue fallback")
	allowRxTS := flag.Bool("allow-rxts", true, "Use cooperative receiver timestamps when present (false = RTT-only fallback)")
	allowECN := flag.Bool("allow-ecn", true, "Enable IP ECN marking and CE-mark reaction (false = Not-ECT)")
	allowPeerCoop := flag.Bool("allow-peer-coop", true, "Enable cooperative packet-pair dispersion & clean return-path hints")
	deadlineMs := flag.Int("deadline-ms", 0, "Relative frame deadline in ms (>0 enables C2 partial-reliability CumFwdTSN)")
	scmp := flag.String("scmp", "off", "SCMP policy: off (zero-trust default) | advisory")
	pkts := flag.Int("pkts", 6000, "Total packets to transfer (0 = duration-limited)")
	pktSize := flag.Int("size", 1200, "Payload size in bytes")
	rwnd := flag.Int("rwnd", 1024, "Receive window in packets (0 = unbounded)")
	kMax := flag.Int("k", 4, "Maximum active multipath working set size K_max")
	cbrRate := flag.Float64("rate", 48.0, "Offered rate in Mbps for cbr mode")
	dur := flag.Float64("dur", 15.0, "Maximum run duration in seconds")
	warmup := flag.Float64("warmup", 0.0, "Optional measurement warmup window in seconds for steady_goodput_mbps")
	spoofAt := flag.Float64("spoof-at", 0.0, "Inject forged SCMP flood at T seconds (>0)")
	seed := flag.Int64("seed", 42, "Deterministic RNG seed")
	flag.Parse()

	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	if *mpquicServer {
		if err := runSCIONQUICServer(ctx, *local, *sciond); err != nil {
			fmt.Fprintf(os.Stderr, "mpquic server error: %v\n", err)
			os.Exit(1)
		}
		return
	}
	if *mpquicClient {
		if *remote == "" {
			fmt.Fprintln(os.Stderr, "error: -remote required")
			os.Exit(2)
		}
		if err := runSCIONQUICClient(ctx, *local, *remote, *sciond); err != nil {
			fmt.Fprintf(os.Stderr, "mpquic client error: %v\n", err)
			os.Exit(1)
		}
		return
	}

	if *server {
		fmt.Fprintf(os.Stderr, "SAPEX-NG v4.1 SCION server listening on %s (sciond=%s)\n", *local, *sciond)
		if err := snetshim.RunServer(ctx, *local, *sciond); err != nil {
			fmt.Fprintf(os.Stderr, "server error: %v\n", err)
			os.Exit(1)
		}
		return
	}

	if *remote == "" {
		fmt.Fprintln(os.Stderr, "error: -remote ISD-AS,ip:port is required in client mode")
		os.Exit(2)
	}

	tc := *class
	if *intent != "" && tc == "auto" {
		tc = *intent
	}
	rep, err := snetshim.RunTransfer(ctx, snetshim.TransferOptions{
		LocalAddr:      *local,
		RemoteAddr:     *remote,
		SciondAddr:     *sciond,
		LocalAddr2:     *local2,
		SciondAddr2:    *sciond2,
		NoIfaceAware:   *noIfaceAware,
		SlowVetoThresh: *slowVetoThresh,
		Algo:           *algo,
		Mode:         *mode,
		TrafficClass: tc,
		CoexProfile:   *coex,
		L4SCapable:    *l4s,
		AllowRxTS:     allowRxTS,
		AllowECN:      allowECN,
		AllowPeerCoop: allowPeerCoop,
		DeadlineMs:    *deadlineMs,
		ScmpPolicy:   *scmp,
		NumPackets:   *pkts,
		PacketSize:   *pktSize,
		RwndPackets:  *rwnd,
		KMax:         *kMax,
		CBRMbps:      *cbrRate,
		DurationSec:  *dur,
		WarmupSec:    *warmup,
		SpoofAtSec:   *spoofAt,
		Seed:         *seed,
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "client error: %v\n", err)
		os.Exit(1)
	}
	b, _ := json.Marshal(rep)
	fmt.Println(string(b))
}

func runSCIONQUICServer(ctx context.Context, localAddr, sciondAddr string) error {
	sd, err := daemon.NewService(sciondAddr).Connect(ctx)
	if err != nil {
		return err
	}
	defer sd.Close()
	localIA, err := sd.LocalIA(ctx)
	if err != nil {
		return err
	}
	pc, err := mpquic.NewSCIONServerPacketConn(ctx, localAddr, sd)
	if err != nil {
		return err
	}
	defer pc.Close()
	srvTLS, _, err := mpquic.GenerateSelfSignedTLSConfig("sapex-ng-scion")
	if err != nil {
		return err
	}
	tr := &quic.Transport{Conn: pc}
	defer tr.Close()
	ln, err := tr.Listen(srvTLS, &quic.Config{})
	if err != nil {
		return err
	}
	defer ln.Close()
	fmt.Fprintf(os.Stderr, "SAPEX-NG v4.1 SCION quic-go server listening on %s,%s\n", localIA, localAddr)
	for {
		conn, err := ln.Accept(ctx)
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			continue
		}
		go func(c *quic.Conn) {
			for {
				str, err := c.AcceptStream(ctx)
				if err != nil {
					return
				}
				go func(s *quic.Stream) {
					_, _ = io.Copy(s, s)
					_ = s.Close()
				}(str)
			}
		}(conn)
	}
}

func runSCIONQUICClient(ctx context.Context, localAddr, remoteStr, sciondAddr string) error {
	sd, err := daemon.NewService(sciondAddr).Connect(ctx)
	if err != nil {
		return err
	}
	defer sd.Close()
	localIA, err := sd.LocalIA(ctx)
	if err != nil {
		return err
	}
	remote, err := snet.ParseUDPAddr(remoteStr)
	if err != nil {
		return err
	}
	spaths, err := sd.Paths(ctx, remote.IA, localIA, daemon.PathReqFlags{Refresh: true})
	if err != nil || len(spaths) == 0 {
		return fmt.Errorf("no SCION paths to %s: %v", remote.IA, err)
	}
	descs := snetshim.ExtractDescriptors(spaths)
	if len(descs) == 0 {
		return fmt.Errorf("no usable SCION path descriptors")
	}
	v4 := controller.NewV4Controller(controller.DefaultV4Config(), time.Now())
	defer v4.Close()
	v4.SetCandidates(descs)
	tickRes := v4.Tick(0, false, false, 0, 1024, 1400, 0, 1000, 0, map[string]v4core.SubflowRuntime{})
	p1 := descs[0]
	if len(tickRes.WorkingSet) > 0 {
		p1 = tickRes.WorkingSet[0]
	}
	p2 := p1
	if len(tickRes.WorkingSet) > 1 {
		p2 = tickRes.WorkingSet[1]
	} else if len(descs) > 1 {
		p2 = descs[len(descs)-1]
	}

	pc1, err := mpquic.NewSCIONPacketConn(ctx, localAddr, sd, remote, p1.UserData.(snet.Path))
	if err != nil {
		return err
	}
	defer pc1.Close()
	pc2LocalAddr := localAddr
	if host, port, err := net.SplitHostPort(localAddr); err == nil && port != "0" {
		pc2LocalAddr = net.JoinHostPort(host, "0")
	}
	pc2, err := mpquic.NewSCIONPacketConn(ctx, pc2LocalAddr, sd, remote, p2.UserData.(snet.Path))
	if err != nil {
		return err
	}
	defer pc2.Close()

	_, cliTLS, err := mpquic.GenerateSelfSignedTLSConfig("sapex-ng-scion")
	if err != nil {
		return err
	}
	tr1 := &quic.Transport{Conn: pc1}
	defer tr1.Close()
	tr2 := &quic.Transport{Conn: pc2}
	defer tr2.Close()

	t0 := time.Now()
	sess, err := mpquic.DialV4(ctx, "q1", tr1, &net.UDPAddr{IP: remote.Host.IP, Port: remote.Host.Port}, cliTLS, &quic.Config{}, v4, nil)
	if err != nil {
		return err
	}
	defer sess.Conn.CloseWithError(0, "done")
	str, err := sess.Conn.OpenStreamSync(ctx)
	if err != nil {
		return err
	}

	payload := make([]byte, 128*1024)
	for i := range payload {
		payload[i] = byte(i % 251)
	}
	echo := make([]byte, len(payload))
	errCh := make(chan error, 1)
	go func() {
		_, e := str.Write(payload)
		errCh <- e
	}()
	if _, err := io.ReadFull(str, echo); err != nil {
		return fmt.Errorf("pre-mig read: %w", err)
	}
	if err := <-errCh; err != nil {
		return fmt.Errorf("pre-mig write: %w", err)
	}
	s1 := sess.SyncStats()

	tMig := time.Now()
	if err := sess.MigrateToPath(ctx, tr2, p2); err != nil {
		return fmt.Errorf("live SCION QUIC migration failed: %w", err)
	}
	migMs := float64(time.Since(tMig).Microseconds()) / 1000.0

	go func() {
		_, e := str.Write(payload)
		errCh <- e
	}()
	if _, err := io.ReadFull(str, echo); err != nil {
		return fmt.Errorf("post-mig read: %w", err)
	}
	if err := <-errCh; err != nil {
		return fmt.Errorf("post-mig write: %w", err)
	}
	s2 := sess.SyncStats()
	_ = str.Close()

	out := map[string]any{
		"num_paths":    len(descs),
		"path1":        p1.ID,
		"path2":        p2.ID,
		"migrations":   sess.Migrations(),
		"migration_ms": migMs,
		"total_ms":     float64(time.Since(t0).Microseconds()) / 1000.0,
		"bytes_echoed": 2 * len(payload),
		"srtt_pre_ms":  float64(s1.SmoothedRTT.Microseconds()) / 1000.0,
		"srtt_post_ms": float64(s2.SmoothedRTT.Microseconds()) / 1000.0,
		"packets_lost": s2.PacketsLost,
	}
	b, _ := json.Marshal(out)
	fmt.Println(string(b))
	return nil
}
