//go:build linux

package snetshim

import (
	"encoding/binary"
	"net"

	"golang.org/x/sys/unix"
)

const (
	// ECN codepoints in IPv4 TOS / IPv6 TCLASS lower 2 bits (RFC 3168 / RFC 9331).
	ECNNotECT byte = 0x00
	ECNECT1   byte = 0x01 // L4S
	ECNECT0   byte = 0x02 // Classic ECN
	ECNCE     byte = 0x03 // Congestion Experienced
)

// ConfigureECNSocket enables IP_RECVTOS on udpConn and sets outgoing IP_TOS to ECT(1) (if l4s)
// or ECT(0) (Classic ECN). Non-fatal if the socket does not support raw syscall control.
func ConfigureECNSocket(conn *net.UDPConn, enableECN, l4s bool) error {
	if conn == nil {
		return nil
	}
	raw, err := conn.SyscallConn()
	if err != nil {
		return err
	}
	var sockErr error
	ctrlErr := raw.Control(func(fd uintptr) {
		_ = unix.SetsockoptInt(int(fd), unix.IPPROTO_IP, unix.IP_RECVTOS, 1)
		_ = unix.SetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_TIMESTAMPNS, 1)
		if enableECN {
			tos := int(ECNECT0)
			if l4s {
				tos = int(ECNECT1)
			}
			sockErr = unix.SetsockoptInt(int(fd), unix.IPPROTO_IP, unix.IP_TOS, tos)
		}
	})
	if ctrlErr != nil {
		return ctrlErr
	}
	return sockErr
}

// SetSocketECN updates the outgoing IP_TOS ECN codepoint on udpConn (e.g., RFC 9331 L4S -> Classic fallback).
func SetSocketECN(conn *net.UDPConn, ect byte) error {
	if conn == nil {
		return nil
	}
	raw, err := conn.SyscallConn()
	if err != nil {
		return err
	}
	var sockErr error
	ctrlErr := raw.Control(func(fd uintptr) {
		sockErr = unix.SetsockoptInt(int(fd), unix.IPPROTO_IP, unix.IP_TOS, int(ect&0x03))
	})
	if ctrlErr != nil {
		return ctrlErr
	}
	return sockErr
}

// ExtractECNFromOOB parses Linux IP_TOS / IPV6_TCLASS control messages from ReadMsgUDP OOB bytes.
// Returns (ceMarked, ecnCodepoint).
func ExtractECNFromOOB(oob []byte) (bool, byte) {
	if len(oob) == 0 {
		return false, ECNNotECT
	}
	msgs, err := unix.ParseSocketControlMessage(oob)
	if err != nil {
		return false, ECNNotECT
	}
	for _, m := range msgs {
		if m.Header.Level == unix.IPPROTO_IP && (m.Header.Type == unix.IP_TOS || m.Header.Type == unix.IP_RECVTOS) && len(m.Data) >= 1 {
			ecn := m.Data[0] & 0x03
			return ecn == ECNCE, ecn
		}
		if m.Header.Level == unix.IPPROTO_IPV6 && m.Header.Type == unix.IPV6_TCLASS && len(m.Data) >= 1 {
			ecn := m.Data[0] & 0x03
			return ecn == ECNCE, ecn
		}
	}
	return false, ECNNotECT
}

// ExtractTimestampNsFromOOB parses Linux kernel SO_TIMESTAMPNS (SCM_TIMESTAMPNS) arrival
// timestamps from ReadMsgUDP OOB bytes, eliminating userspace goroutine wakeup batching
// jitter from packet-pair dispersion and one-way delay measurements.
func ExtractTimestampNsFromOOB(oob []byte) (int64, bool) {
	if len(oob) == 0 {
		return 0, false
	}
	msgs, err := unix.ParseSocketControlMessage(oob)
	if err != nil {
		return 0, false
	}
	for _, m := range msgs {
		if m.Header.Level == unix.SOL_SOCKET && m.Header.Type == unix.SCM_TIMESTAMPNS {
			if len(m.Data) >= 16 {
				sec := int64(binary.NativeEndian.Uint64(m.Data[0:8]))
				nsec := int64(binary.NativeEndian.Uint64(m.Data[8:16]))
				if sec > 0 && nsec >= 0 && nsec < 1_000_000_000 {
					return sec*1_000_000_000 + nsec, true
				}
			} else if len(m.Data) >= 8 {
				sec := int64(binary.NativeEndian.Uint32(m.Data[0:4]))
				nsec := int64(binary.NativeEndian.Uint32(m.Data[4:8]))
				if sec > 0 && nsec >= 0 && nsec < 1_000_000_000 {
					return sec*1_000_000_000 + nsec, true
				}
			}
		}
	}
	return 0, false
}
