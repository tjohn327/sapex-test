// Package snetshim provides the real SCION UDP/snet cooperative multipath
// transport shim and SCION PathMetadata extractor for go-sapex.
package snetshim

import "encoding/binary"

const (
	PktData        byte = 1
	PktAck         byte = 2
	PktShadowProbe byte = 3
	PktProbePair1  byte = 4
	PktProbePair2  byte = 5
	PktProbePad    byte = 6

	FlagRetx      byte = 1 << 0
	FlagShadowAck byte = 1 << 1
	FlagECN       byte = 1 << 2
	FlagHasDisp   byte = 1 << 3

	ReplyHintSymmetric uint16 = 0xFFFF
	HeaderLen                 = 56
)

// WireHeader is the 56-byte cooperative SAPEX-NG multipath wire header.
// If a non-cooperative peer omits RxTimeNs (0), SAPEX-NG gracefully falls back
// to pure RTT-only telemetry.
type WireHeader struct {
	Type          byte
	Flags         byte
	PathIdx       uint16
	ReplyHint     uint16
	FlowTag       uint16
	StreamSeq     uint32
	PathSeq       uint32
	HiPathSeq     uint32
	RcvNxt        uint32
	TxTimeNs      int64
	RxTimeNs      int64
	Nonce         uint32
	PayloadBytes  uint32
	PairID        uint32
	PairDispNs    uint32
}

// Encode serializes h into buf (len(buf) >= HeaderLen).
func (h WireHeader) Encode(buf []byte) {
	buf[0] = h.Type
	buf[1] = h.Flags
	binary.BigEndian.PutUint16(buf[2:4], h.PathIdx)
	binary.BigEndian.PutUint16(buf[4:6], h.ReplyHint)
	binary.BigEndian.PutUint16(buf[6:8], h.FlowTag)
	binary.BigEndian.PutUint32(buf[8:12], h.StreamSeq)
	binary.BigEndian.PutUint32(buf[12:16], h.PathSeq)
	binary.BigEndian.PutUint32(buf[16:20], h.HiPathSeq)
	binary.BigEndian.PutUint32(buf[20:24], h.RcvNxt)
	binary.BigEndian.PutUint64(buf[24:32], uint64(h.TxTimeNs))
	binary.BigEndian.PutUint64(buf[32:40], uint64(h.RxTimeNs))
	binary.BigEndian.PutUint32(buf[40:44], h.Nonce)
	binary.BigEndian.PutUint32(buf[44:48], h.PayloadBytes)
	binary.BigEndian.PutUint32(buf[48:52], h.PairID)
	binary.BigEndian.PutUint32(buf[52:56], h.PairDispNs)
}

// DecodeHeader parses a 56-byte SAPEX-NG wire header.
func DecodeHeader(buf []byte) (WireHeader, bool) {
	if len(buf) < HeaderLen {
		return WireHeader{}, false
	}
	return WireHeader{
		Type:         buf[0],
		Flags:        buf[1],
		PathIdx:      binary.BigEndian.Uint16(buf[2:4]),
		ReplyHint:    binary.BigEndian.Uint16(buf[4:6]),
		FlowTag:      binary.BigEndian.Uint16(buf[6:8]),
		StreamSeq:    binary.BigEndian.Uint32(buf[8:12]),
		PathSeq:      binary.BigEndian.Uint32(buf[12:16]),
		HiPathSeq:    binary.BigEndian.Uint32(buf[16:20]),
		RcvNxt:       binary.BigEndian.Uint32(buf[20:24]),
		TxTimeNs:     int64(binary.BigEndian.Uint64(buf[24:32])),
		RxTimeNs:     int64(binary.BigEndian.Uint64(buf[32:40])),
		Nonce:        binary.BigEndian.Uint32(buf[40:44]),
		PayloadBytes: binary.BigEndian.Uint32(buf[44:48]),
		PairID:       binary.BigEndian.Uint32(buf[48:52]),
		PairDispNs:   binary.BigEndian.Uint32(buf[52:56]),
	}, true
}
