package snetshim

import (
	"math"
	"net"
	"runtime"
	"testing"
	"time"
)

func TestWireHeaderV3RoundTrip(t *testing.T) {
	orig := WireHeader{
		Version:       WireVersion,
		Type:          PktAck,
		Flags:         FlagShadowAck | FlagHasDisp | FlagECN | FlagHasDeadline | FlagHasFwdTSN,
		TrafficClass:  2,
		PathIdx:       37,
		ReplyHint:     4,
		FlowTag:       555,
		DeadlineRelMs: 60,
		StreamSeq:     1<<40 + 99881, // > 32-bit!
		PathSeq:       1<<38 + 4412,
		AckCumPathSeq: 1<<38 + 4400,
		AckMask64:     0xFFFF_00FF_0F0F_0001,
		HiPathSeq:     1<<38 + 4420,
		RcvNxt:        1<<40 + 99800,
		CumFwdTSN:     1<<40 + 99750,
		TxTimeNs:      1700000000123456,
		RxTimeNs:      1700000025123456,
		CreateTimeNs:  1700000000000000,
		Nonce:         777,
		PayloadBytes:  1400,
		PairID:        88,
		PairDispNs:    1200, // 10G+ sub-2us dispersion!
	}
	buf := make([]byte, HeaderLen)
	orig.Encode(buf)
	got, ok := DecodeHeader(buf)
	if !ok {
		t.Fatalf("DecodeHeader failed")
	}
	if got != orig {
		t.Fatalf("header mismatch:\n got=%+v\nwant=%+v", got, orig)
	}
	// Verify StampTxTimeNs updates only TxTimeNs in-place
	StampTxTimeNs(buf, 1700000099999999)
	got2, ok := DecodeHeader(buf)
	if !ok || got2.TxTimeNs != 1700000099999999 || got2.StreamSeq != orig.StreamSeq {
		t.Fatalf("StampTxTimeNs failed: %+v", got2)
	}
}

func TestBoundedSlidingWindowsAndSACK64(t *testing.T) {
	// 1. PathAckTracker: RFC 9000 cumulative ACK + 64-bit backward SACK bitmap
	pt := NewPathAckTracker()
	pt.OnPathSeq(1)
	pt.OnPathSeq(2)
	pt.OnPathSeq(4) // gap at 3
	pt.OnPathSeq(5)
	if pt.CumPathSeq != 2 || pt.HiPathSeq != 5 {
		t.Fatalf("unexpected tracker state: cum=%d hi=%d", pt.CumPathSeq, pt.HiPathSeq)
	}
	if !IsAckedByHeader(1, pt.CumPathSeq, pt.HiPathSeq, pt.AckMask64) ||
		!IsAckedByHeader(2, pt.CumPathSeq, pt.HiPathSeq, pt.AckMask64) ||
		IsAckedByHeader(3, pt.CumPathSeq, pt.HiPathSeq, pt.AckMask64) ||
		!IsAckedByHeader(4, pt.CumPathSeq, pt.HiPathSeq, pt.AckMask64) ||
		!IsAckedByHeader(5, pt.CumPathSeq, pt.HiPathSeq, pt.AckMask64) {
		t.Fatalf("SACK64 membership mismatch: mask=%b", pt.AckMask64)
	}
	pt.OnPathSeq(3) // fill gap
	if pt.CumPathSeq != 5 {
		t.Fatalf("expected CumPathSeq=5 after gap fill, got %d", pt.CumPathSeq)
	}

	// 2. RxWindow with C2 CumFwdTSN partial-reliability skip
	rx := NewRxWindow(1024)
	rx.OnPacket(0)
	rx.OnPacket(2)
	rx.OnPacket(3)
	if rx.RcvNxt != 1 {
		t.Fatalf("expected RcvNxt=1, got %d", rx.RcvNxt)
	}
	rx.AdvanceFwdTSN(2) // sender gave up on expired seq 1 -> must immediately advance past 2 & 3 to 4!
	if rx.RcvNxt != 4 || rx.OOOCount() != 0 {
		t.Fatalf("expected RcvNxt=4 & OOO=0 after FwdTSN=2, got RcvNxt=%d OOO=%d", rx.RcvNxt, rx.OOOCount())
	}

	// 3. TxWindow stays O(1) bounded after 100,000 packets!
	tx := NewTxWindow(4096)
	for seq := uint64(0); seq < 100000; seq++ {
		s, ok := tx.PullSeq(0, 100000, 0)
		if !ok || s != seq {
			t.Fatalf("PullSeq mismatch at %d", seq)
		}
		tx.MarkDelivered(seq, seq+1)
	}
	if tx.SndUna != 100000 || tx.StateSize() != 0 {
		t.Fatalf("expected bounded zero residual state after 100k pkts, SndUna=%d size=%d", tx.SndUna, tx.StateSize())
	}
}

func TestPathAckTrackerPermanentDropAndAdvanceFloor(t *testing.T) {
	pt := NewPathAckTracker()
	pt.OnPathSeq(1)
	pt.OnPathSeq(2)
	// Packet 3 is permanently lost; packets 4..5000 arrive cleanly.
	for pn := uint64(4); pn <= 5000; pn++ {
		pt.OnPathSeq(pn)
	}
	// Must NEVER falsely acknowledge lost packet 3 before sender finalizes it!
	if pt.CumPathSeq != 2 || IsAckedByHeader(3, pt.CumPathSeq, pt.HiPathSeq, pt.AckMask64) {
		t.Fatalf("expected CumPathSeq=2 and pn=3 unacked before AdvanceFloor, got cum=%d", pt.CumPathSeq)
	}
	// Sender declares pn=3 lost and sends finalized floor = 3 -> CumPathSeq advances across 4..258 without false-acking 3
	pt2 := NewPathAckTracker()
	pt2.OnPathSeq(1)
	pt2.OnPathSeq(2)
	for pn := uint64(4); pn <= 100; pn++ {
		pt2.OnPathSeq(pn)
	}
	pt2.AdvanceFloor(3)
	if pt2.CumPathSeq != 100 {
		t.Fatalf("expected CumPathSeq to unfreeze to 100 after AdvanceFloor(3), got %d", pt2.CumPathSeq)
	}
	// Spoofed huge floor must clamp to HiPathSeq
	pt2.AdvanceFloor(1 << 60)
	if pt2.CumPathSeq != 100 {
		t.Fatalf("spoofed floor must clamp to HiPathSeq=100, got %d", pt2.CumPathSeq)
	}
}

func TestTxWindowPRSCTPAndUntrustedRcvNxtAndRwndCap(t *testing.T) {
	// 1. PR-SCTP C2 MarkExpired under TX-deskew: expiring higher deskewed seq MUST NOT skip live lower packets,
	//    and once lower packets arrive/expire, SndUna/CumFwdTSN/HeadSeq drain cleanly to completion (no tail hang!).
	tx := NewTxWindow(64)
	s0, ok := tx.PullSeq(0, 10, 10)
	s1, ok2 := tx.PullSeq(0, 10, 10)
	s4, ok3 := tx.PullSeq(2, 10, 10) // deskew ahead: pulls seq 4 while 2, 3 still unsent!
	if !ok || !ok2 || !ok3 || s0 != 0 || s1 != 1 || s4 != 4 {
		t.Fatalf("unexpected PullSeq: %d %d %d", s0, s1, s4)
	}
	tx.MarkExpired(4)
	if tx.SndUna != 0 || tx.CumFwdTSN != 0 {
		t.Fatalf("deskewed expiry of seq 4 must NOT skip live seq 0..3: SndUna=%d CumFwdTSN=%d", tx.SndUna, tx.CumFwdTSN)
	}
	// Pull remaining 2, 3, 5; ACK 0, 1, 2, 3, 5 -> SndUna must drain seamlessly past expired 4 AND acked 5 to 6!
	for _, want := range []uint64{2, 3, 5} {
		s, ok := tx.PullSeq(0, 10, 10)
		if !ok || s != want {
			t.Fatalf("expected seq %d, got %d (ok=%v)", want, s, ok)
		}
	}
	tx.MarkDelivered(5, 0)
	tx.MarkDelivered(0, 1)
	tx.MarkDelivered(1, 2)
	tx.MarkDelivered(2, 3)
	tx.MarkDelivered(3, 4)
	if tx.SndUna != 6 || tx.CumFwdTSN != 5 || tx.HeadSeq < 6 {
		t.Fatalf("expected contiguous drain to SndUna=6 CumFwdTSN=5 HeadSeq>=6, got SndUna=%d Fwd=%d Head=%d",
			tx.SndUna, tx.CumFwdTSN, tx.HeadSeq)
	}

	// 2. Untrusted wire peerRcvNxt = 1<<60 MUST finish in O(1) without hanging or exceeding MaxSent!
	t0 := time.Now()
	tx.MarkDelivered(6, 1<<60)
	if time.Since(t0) > 100*time.Millisecond {
		t.Fatalf("MarkDelivered hung on untrusted peerRcvNxt")
	}
	if tx.SndUna > tx.MaxSent {
		t.Fatalf("SndUna=%d exceeded MaxSent=%d", tx.SndUna, tx.MaxSent)
	}

	// 3. PullSeq enforces maxWindowSeq and maxWindow sentAhead cap without emitting duplicates!
	tx2 := NewTxWindow(4)
	seen := make(map[uint64]bool)
	for i := 0; i < 8; i++ {
		s, ok := tx2.PullSeq(2, 100, 8)
		if ok {
			if s >= 8 {
				t.Fatalf("PullSeq violated maxWindowSeq=8: got %d", s)
			}
			if seen[s] {
				t.Fatalf("PullSeq emitted duplicate seq %d", s)
			}
			seen[s] = true
		}
	}
}

func TestScalePairBandwidth10G(t *testing.T) {
	// 1200B payload + 150B framing = 1350B = 10800 bits. At 10 Gbps -> 1080 ns dispersion!
	bw10g := ScalePairBandwidthMbps(1200, 1080)
	if math.Abs(bw10g-10000.0) > 10.0 {
		t.Fatalf("expected ~10000 Mbps for 1200B/1080ns dispersion, got %.2f", bw10g)
	}
	// v3core default 512B payload + 150B framing = 662B = 5296 bits. At 10 Gbps -> 530 ns dispersion!
	bw512 := ScalePairBandwidthMbps(512, 530)
	if math.Abs(bw512-9992.45) > 25.0 {
		t.Fatalf("expected ~10000 Mbps for 512B/530ns dispersion, got %.2f", bw512)
	}
	if ScalePairBandwidthMbps(1200, 150) != 0.0 {
		t.Fatalf("expected sub-200ns dispersion noise to be filtered out")
	}
}

func TestLinuxECNLoopbackExtraction(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("Linux IP_RECVTOS / IP_TOS test")
	}
	rx, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen rx: %v", err)
	}
	defer rx.Close()
	tx, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 0})
	if err != nil {
		t.Fatalf("listen tx: %v", err)
	}
	defer tx.Close()
	if err := ConfigureECNSocket(rx, true, false); err != nil {
		t.Fatalf("ConfigureECNSocket rx: %v", err)
	}
	if err := SetSocketECN(tx, ECNCE); err != nil {
		t.Fatalf("SetSocketECN CE: %v", err)
	}
	if _, err := tx.WriteToUDP([]byte("ecn-probe"), rx.LocalAddr().(*net.UDPAddr)); err != nil {
		t.Fatalf("WriteToUDP: %v", err)
	}
	buf := make([]byte, 64)
	oob := make([]byte, 128)
	_ = rx.SetReadDeadline(time.Now().Add(2 * time.Second))
	_, oobn, _, _, err := rx.ReadMsgUDP(buf, oob)
	if err != nil {
		t.Fatalf("ReadMsgUDP: %v", err)
	}
	ce, code := ExtractECNFromOOB(oob[:oobn])
	if !ce || code != ECNCE {
		t.Fatalf("expected Linux kernel IP_RECVTOS CE mark (0x03), got ce=%v code=0x%02x (oobn=%d)", ce, code, oobn)
	}
	tsNs, okTs := ExtractTimestampNsFromOOB(oob[:oobn])
	if !okTs || tsNs <= 0 {
		t.Fatalf("expected Linux kernel SO_TIMESTAMPNS arrival timestamp, got ok=%v ts=%d", okTs, tsNs)
	}
}
