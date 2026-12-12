package mpquic

import (
	"context"
	"io"
	"net"
	"testing"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/tjohn327/go-sapex/pkg/controller"
	"github.com/tjohn327/go-sapex/pkg/graph"
	"github.com/tjohn327/go-sapex/pkg/v3core"
)

func TestMPQUICDialStreamAndZeroDowntimePathMigration(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	srvTLS, cliTLS, err := GenerateSelfSignedTLSConfig("sapex-ng-test")
	if err != nil {
		t.Fatalf("tls gen: %v", err)
	}

	// Start real quic-go v0.60 server on loopback UDP
	srvUDP, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen srv: %v", err)
	}
	defer srvUDP.Close()
	srvTr := &quic.Transport{Conn: srvUDP}
	defer srvTr.Close()

	ln, err := srvTr.Listen(srvTLS, &quic.Config{})
	if err != nil {
		t.Fatalf("quic listen: %v", err)
	}
	defer ln.Close()

	srvDone := make(chan error, 1)
	go func() {
		conn, err := ln.Accept(ctx)
		if err != nil {
			srvDone <- err
			return
		}
		str, err := conn.AcceptStream(ctx)
		if err != nil {
			srvDone <- err
			return
		}
		_, err = io.Copy(str, str) // Echo back across pre- and post-migration packets!
		_ = str.Close()
		srvDone <- err
	}()

	// Client Transport #1 (initial SCION path A)
	cUDP1, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen c1: %v", err)
	}
	defer cUDP1.Close()
	cTr1 := &quic.Transport{Conn: cUDP1}
	defer cTr1.Close()

	// Client Transport #2 (backup disjoint SCION path B for zero-downtime migration!)
	cUDP2, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen c2: %v", err)
	}
	defer cUDP2.Close()
	cTr2 := &quic.Transport{Conn: cUDP2}
	defer cTr2.Close()

	now := time.Now()
	pA := graph.NewPathDescriptor("pathA", []graph.DirEdge{{From: "1-101#1", To: "1-111#1"}}, []string{"1-ff00:0:111"}, 1472, now.Add(time.Minute), 20, 0, nil)
	pB := graph.NewPathDescriptor("pathB", []graph.DirEdge{{From: "1-101#2", To: "1-112#1"}}, []string{"1-ff00:0:112"}, 1472, now.Add(time.Minute), 22, 0, nil)

	hostG := graph.NewHostInterfaceGraph("quic-client", 42)
	ctrl := controller.NewController(hostG, controller.DefaultConfig())
	sess, err := Dial(ctx, "q1", cTr1, srvUDP.LocalAddr(), cliTLS, &quic.Config{}, ctrl, []*graph.PathDescriptor{pA, pB})
	if err != nil {
		t.Fatalf("Dial failed: %v", err)
	}
	defer sess.Conn.CloseWithError(0, "done")

	stream, err := sess.Conn.OpenStreamSync(ctx)
	if err != nil {
		t.Fatalf("OpenStream: %v", err)
	}

	msg1 := []byte("hello-before-scion-migration")
	if _, err := stream.Write(msg1); err != nil {
		t.Fatalf("write1: %v", err)
	}
	buf1 := make([]byte, len(msg1))
	if _, err := io.ReadFull(stream, buf1); err != nil {
		t.Fatalf("read1: %v", err)
	}
	if string(buf1) != string(msg1) {
		t.Fatalf("echo1 mismatch: %q", buf1)
	}
	stats1 := sess.SyncStats()
	if stats1.PacketsSent == 0 {
		t.Fatalf("expected nonzero QUIC stats")
	}

	// Zero-downtime live QUIC path migration using quic-go AddPath -> Probe -> Switch!
	if err := sess.MigrateToPath(ctx, cTr2, pB); err != nil {
		t.Fatalf("MigrateToPath failed: %v", err)
	}
	if sess.Migrations() != 1 {
		t.Fatalf("expected 1 completed migration, got %d", sess.Migrations())
	}

	msg2 := []byte("hello-after-zero-downtime-migration")
	if _, err := stream.Write(msg2); err != nil {
		t.Fatalf("write2: %v", err)
	}
	buf2 := make([]byte, len(msg2))
	if _, err := io.ReadFull(stream, buf2); err != nil {
		t.Fatalf("read2: %v", err)
	}
	if string(buf2) != string(msg2) {
		t.Fatalf("echo2 mismatch: %q", buf2)
	}
	_ = stream.Close()
	sess.SyncStats()

	select {
	case err := <-srvDone:
		if err != nil {
			t.Fatalf("server copy err: %v", err)
		}
	case <-ctx.Done():
		t.Fatalf("server timeout")
	}
}

func TestMPQUICDialV3AndMigration(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	srvTLS, cliTLS, err := GenerateSelfSignedTLSConfig("sapex-ng-v3-test")
	if err != nil {
		t.Fatalf("tls gen: %v", err)
	}
	srvUDP, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen srv: %v", err)
	}
	defer srvUDP.Close()
	srvTr := &quic.Transport{Conn: srvUDP}
	defer srvTr.Close()
	ln, err := srvTr.Listen(srvTLS, &quic.Config{})
	if err != nil {
		t.Fatalf("quic listen: %v", err)
	}
	defer ln.Close()

	srvDone := make(chan error, 1)
	go func() {
		conn, err := ln.Accept(ctx)
		if err != nil {
			srvDone <- err
			return
		}
		str, err := conn.AcceptStream(ctx)
		if err != nil {
			srvDone <- err
			return
		}
		_, err = io.Copy(str, str)
		_ = str.Close()
		srvDone <- err
	}()

	cUDP1, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen c1: %v", err)
	}
	defer cUDP1.Close()
	cTr1 := &quic.Transport{Conn: cUDP1}
	defer cTr1.Close()

	cUDP2, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen c2: %v", err)
	}
	defer cUDP2.Close()
	cTr2 := &quic.Transport{Conn: cUDP2}
	defer cTr2.Close()

	now := time.Now()
	pA := graph.NewPathDescriptor("v3pathA", []graph.DirEdge{{From: "1-101#1", To: "1-111#1"}}, []string{"1-ff00:0:111"}, 1472, now.Add(time.Minute), 20, 100, nil)
	pB := graph.NewPathDescriptor("v3pathB", []graph.DirEdge{{From: "1-101#2", To: "1-112#1"}}, []string{"1-ff00:0:112"}, 1472, now.Add(time.Minute), 22, 100, nil)

	cfg := controller.DefaultV3Config()
	cfg.Core.CcEngine = v3core.EngineV3ExtOliaAdapter
	cfg.Core.AllowRxTS = true // Verify SyncStats passes NaN relOWDMs and never fabricates HasRxTS!
	v3Ctrl := controller.NewV3Controller(cfg, now)
	defer v3Ctrl.Close()

	sess, err := DialV3(ctx, "qv3", cTr1, srvUDP.LocalAddr(), cliTLS, &quic.Config{}, v3Ctrl, []*graph.PathDescriptor{pA, pB})
	if err != nil {
		t.Fatalf("DialV3 failed: %v", err)
	}
	defer sess.Close()

	stream, err := sess.Conn.OpenStreamSync(ctx)
	if err != nil {
		t.Fatalf("OpenStream: %v", err)
	}
	msg1 := []byte("v3-before-migration")
	if _, err := stream.Write(msg1); err != nil {
		t.Fatalf("write1: %v", err)
	}
	buf1 := make([]byte, len(msg1))
	if _, err := io.ReadFull(stream, buf1); err != nil {
		t.Fatalf("read1: %v", err)
	}
	if string(buf1) != string(msg1) {
		t.Fatalf("echo1 mismatch: %q", buf1)
	}
	sess.SyncStats()
	// Idle SyncStats call (no new packets sent) must NOT inject synthetic ACKs or fabricate RxTS!
	sess.SyncStats()
	if ps := v3Ctrl.Core().Graph.PathStats[0]; ps != nil && ps.HasRxTS {
		t.Fatalf("SyncStats must pass NaN relOWDMs (RTT-only), never set HasRxTS=true")
	}

	if err := sess.MigrateToPath(ctx, cTr2, pB); err != nil {
		t.Fatalf("MigrateToPath v3 failed: %v", err)
	}
	msg2 := []byte("v3-after-migration")
	if _, err := stream.Write(msg2); err != nil {
		t.Fatalf("write2: %v", err)
	}
	buf2 := make([]byte, len(msg2))
	if _, err := io.ReadFull(stream, buf2); err != nil {
		t.Fatalf("read2: %v", err)
	}
	if string(buf2) != string(msg2) {
		t.Fatalf("echo2 mismatch: %q", buf2)
	}
	_ = stream.Close()
	sess.SyncStats()

	select {
	case err := <-srvDone:
		if err != nil {
			t.Fatalf("server copy err: %v", err)
		}
	case <-ctx.Done():
		t.Fatalf("server timeout")
	}
}
