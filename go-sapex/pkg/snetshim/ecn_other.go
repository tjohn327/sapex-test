//go:build !linux

package snetshim

import "net"

const (
	ECNNotECT byte = 0x00
	ECNECT1   byte = 0x01
	ECNECT0   byte = 0x02
	ECNCE     byte = 0x03
)

func ConfigureECNSocket(_ *net.UDPConn, _, _ bool) error { return nil }
func SetSocketECN(_ *net.UDPConn, _ byte) error          { return nil }
func ExtractECNFromOOB(_ []byte) (bool, byte)            { return false, ECNNotECT }
func ExtractTimestampNsFromOOB(_ []byte) (int64, bool)   { return 0, false }
