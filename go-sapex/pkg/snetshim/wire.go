// Package snetshim provides the real SCION UDP/snet cooperative multipath
// transport shim and SCION PathMetadata extractor for go-sapex v3.2.
package snetshim

import "encoding/binary"

const (
	WireVersion byte = 3

	PktData        byte = 1
	PktAck         byte = 2
	PktShadowProbe byte = 3
	PktProbePair1  byte = 4
	PktProbePair2  byte = 5
	PktProbePad    byte = 6

	FlagRetx        byte = 1 << 0
	FlagShadowAck   byte = 1 << 1
	FlagECN         byte = 1 << 2
	FlagHasDisp     byte = 1 << 3
	FlagHasDeadline byte = 1 << 4
	FlagHasFwdTSN   byte = 1 << 5

	ReplyHintSymmetric uint16 = 0xFFFF
	HeaderLen                 = 108
)

// WireHeader is the 108-byte cooperative SAPEX-NG v3.2 multipath wire header:
//   - 64-bit StreamSeq, PathSeq, AckCumPathSeq, HiPathSeq, RcvNxt, CumFwdTSN (no 32-bit wrap at 10G+)
//   - 64-bit backward SACK bitmap (AckMask64) relative to HiPathSeq (RFC 9000 style)
//   - Piggybacked CumFwdTSN + E2E CreateTimeNs & DeadlineRelMs for C2 partial-reliability media
//   - Graceful fallback to pure RTT-only telemetry when a non-cooperative peer omits RxTimeNs (0).
type WireHeader struct {
	Version       byte
	Type          byte
	Flags         byte
	TrafficClass  byte
	PathIdx       uint16
	ReplyHint     uint16
	FlowTag       uint16
	DeadlineRelMs uint16
	StreamSeq     uint64
	PathSeq       uint64
	AckCumPathSeq uint64
	AckMask64     uint64
	HiPathSeq     uint64
	RcvNxt        uint64
	CumFwdTSN     uint64
	TxTimeNs      int64
	RxTimeNs      int64
	CreateTimeNs  int64
	Nonce         uint32
	PayloadBytes  uint32
	PairID        uint32
	PairDispNs    uint32
}

// Encode serializes h into buf (len(buf) >= HeaderLen).
func (h WireHeader) Encode(buf []byte) {
	ver := h.Version
	if ver == 0 {
		ver = WireVersion
	}
	buf[0] = ver
	buf[1] = h.Type
	buf[2] = h.Flags
	buf[3] = h.TrafficClass
	binary.BigEndian.PutUint16(buf[4:6], h.PathIdx)
	binary.BigEndian.PutUint16(buf[6:8], h.ReplyHint)
	binary.BigEndian.PutUint16(buf[8:10], h.FlowTag)
	binary.BigEndian.PutUint16(buf[10:12], h.DeadlineRelMs)
	binary.BigEndian.PutUint64(buf[12:20], h.StreamSeq)
	binary.BigEndian.PutUint64(buf[20:28], h.PathSeq)
	binary.BigEndian.PutUint64(buf[28:36], h.AckCumPathSeq)
	binary.BigEndian.PutUint64(buf[36:44], h.AckMask64)
	binary.BigEndian.PutUint64(buf[44:52], h.HiPathSeq)
	binary.BigEndian.PutUint64(buf[52:60], h.RcvNxt)
	binary.BigEndian.PutUint64(buf[60:68], h.CumFwdTSN)
	binary.BigEndian.PutUint64(buf[68:76], uint64(h.TxTimeNs))
	binary.BigEndian.PutUint64(buf[76:84], uint64(h.RxTimeNs))
	binary.BigEndian.PutUint64(buf[84:92], uint64(h.CreateTimeNs))
	binary.BigEndian.PutUint32(buf[92:96], h.Nonce)
	binary.BigEndian.PutUint32(buf[96:100], h.PayloadBytes)
	binary.BigEndian.PutUint32(buf[100:104], h.PairID)
	binary.BigEndian.PutUint32(buf[104:108], h.PairDispNs)
}

// StampTxTimeNs overwrites only the TxTimeNs wire field (bytes 68..76) in place right before TX.
func StampTxTimeNs(buf []byte, txNs int64) {
	if len(buf) >= 76 {
		binary.BigEndian.PutUint64(buf[68:76], uint64(txNs))
	}
}

// DecodeHeader parses a 108-byte SAPEX-NG v3.2 wire header.
func DecodeHeader(buf []byte) (WireHeader, bool) {
	if len(buf) < HeaderLen || buf[0] != WireVersion {
		return WireHeader{}, false
	}
	return WireHeader{
		Version:       buf[0],
		Type:          buf[1],
		Flags:         buf[2],
		TrafficClass:  buf[3],
		PathIdx:       binary.BigEndian.Uint16(buf[4:6]),
		ReplyHint:     binary.BigEndian.Uint16(buf[6:8]),
		FlowTag:       binary.BigEndian.Uint16(buf[8:10]),
		DeadlineRelMs: binary.BigEndian.Uint16(buf[10:12]),
		StreamSeq:     binary.BigEndian.Uint64(buf[12:20]),
		PathSeq:       binary.BigEndian.Uint64(buf[20:28]),
		AckCumPathSeq: binary.BigEndian.Uint64(buf[28:36]),
		AckMask64:     binary.BigEndian.Uint64(buf[36:44]),
		HiPathSeq:     binary.BigEndian.Uint64(buf[44:52]),
		RcvNxt:        binary.BigEndian.Uint64(buf[52:60]),
		CumFwdTSN:     binary.BigEndian.Uint64(buf[60:68]),
		TxTimeNs:      int64(binary.BigEndian.Uint64(buf[68:76])),
		RxTimeNs:      int64(binary.BigEndian.Uint64(buf[76:84])),
		CreateTimeNs:  int64(binary.BigEndian.Uint64(buf[84:92])),
		Nonce:         binary.BigEndian.Uint32(buf[92:96]),
		PayloadBytes:  binary.BigEndian.Uint32(buf[96:100]),
		PairID:        binary.BigEndian.Uint32(buf[100:104]),
		PairDispNs:    binary.BigEndian.Uint32(buf[104:108]),
	}, true
}
