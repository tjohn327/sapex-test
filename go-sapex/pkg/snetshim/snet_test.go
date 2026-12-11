package snetshim

import "testing"

func TestWireHeaderRoundTrip(t *testing.T) {
	orig := WireHeader{
		Type:         PktAck,
		Flags:        FlagShadowAck | FlagHasDisp | FlagECN,
		PathIdx:      37,
		ReplyHint:    4,
		StreamSeq:    99881,
		PathSeq:      4412,
		HiPathSeq:    4420,
		RcvNxt:       99800,
		TxTimeNs:     1700000000123456,
		RxTimeNs:     1700000025123456,
		Nonce:        777,
		PayloadBytes: 512,
		PairID:       88,
		PairDispNs:   74500,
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
}
