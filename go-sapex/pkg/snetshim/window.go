package snetshim

// Bounded O(W_rx) sliding-window sequence & RFC 9000 SACK trackers.
// Eliminates all unbounded per-packet maps so memory stays strictly O(W_rx) even on 100+ GB transfers.

const defaultMaxOOO = 65536

// RxWindow tracks receiver cumulative in-order sequence (RcvNxt) with a bounded OOO set
// and supports piggybacked C2 partial-reliability CumFwdTSN skips.
type RxWindow struct {
	RcvNxt uint64
	maxOOO int
	ooo    map[uint64]struct{}
}

// NewRxWindow constructs a bounded receive window.
func NewRxWindow(maxOOO int) *RxWindow {
	if maxOOO <= 0 {
		maxOOO = defaultMaxOOO
	}
	return &RxWindow{
		maxOOO: maxOOO,
		ooo:    make(map[uint64]struct{}, 256),
	}
}

// AdvanceFwdTSN advances RcvNxt to at least cumFwdTSN (for C2 DeadlinePartial expired frames),
// pruning any skipped out-of-order entries to prevent HoL deadlock.
func (w *RxWindow) AdvanceFwdTSN(cumFwdTSN uint64) {
	if cumFwdTSN <= w.RcvNxt {
		return
	}
	for seq := range w.ooo {
		if seq < cumFwdTSN {
			delete(w.ooo, seq)
		}
	}
	w.RcvNxt = cumFwdTSN
	for {
		if _, ok := w.ooo[w.RcvNxt]; !ok {
			break
		}
		delete(w.ooo, w.RcvNxt)
		w.RcvNxt++
	}
}

// OnPacket records receipt of streamSeq, returning true if newly delivered and advancing RcvNxt.
func (w *RxWindow) OnPacket(streamSeq uint64) bool {
	if streamSeq < w.RcvNxt {
		return false
	}
	if streamSeq == w.RcvNxt {
		w.RcvNxt++
		for {
			if _, ok := w.ooo[w.RcvNxt]; !ok {
				break
			}
			delete(w.ooo, w.RcvNxt)
			w.RcvNxt++
		}
		return true
	}
	if _, dup := w.ooo[streamSeq]; dup {
		return false
	}
	// Hard memory bound against pathological OOO gaps
	if len(w.ooo) >= w.maxOOO {
		return false
	}
	w.ooo[streamSeq] = struct{}{}
	return true
}

// OOOCount returns current buffered out-of-order packets.
func (w *RxWindow) OOOCount() int { return len(w.ooo) }

// PathAckTracker tracks per-path received packet numbers (starting at 1) with an
// RFC 9000 cumulative ACK number (CumPathSeq), a fixed-size zero-allocation 256-bit
// out-of-order window above CumPathSeq, and a 64-bit backward SACK bitmap (AckMask64)
// relative to HiPathSeq (bit i == 1 means HiPathSeq - i was received, for i in [0..63]).
// Memory is strictly O(1) (56 bytes per path) even under permanent packet drops.
type PathAckTracker struct {
	CumPathSeq uint64
	HiPathSeq  uint64
	AckMask64  uint64
	oooBits    [4]uint64 // bit k (0..255) == 1 iff packet CumPathSeq + 1 + k was received
}

// NewPathAckTracker creates a per-path zero-allocation SACK tracker (packet numbers start at 1).
func NewPathAckTracker() *PathAckTracker {
	return &PathAckTracker{}
}

func (t *PathAckTracker) shiftOOORight(n uint64) {
	if n == 0 {
		return
	}
	if n >= 256 {
		t.oooBits = [4]uint64{}
		return
	}
	wordShift := int(n / 64)
	bitShift := uint(n % 64)
	var next [4]uint64
	for i := 0; i < 4; i++ {
		src := i + wordShift
		if src < 4 {
			v := t.oooBits[src] >> bitShift
			if bitShift != 0 && src+1 < 4 {
				v |= t.oooBits[src+1] << (64 - bitShift)
			}
			next[i] = v
		}
	}
	t.oooBits = next
}

func (t *PathAckTracker) drainContiguousOOO() {
	for (t.oooBits[0] & 1) != 0 {
		t.CumPathSeq++
		t.shiftOOORight(1)
	}
}

// AdvanceFloor advances CumPathSeq up to min(senderFinalizedFloor, HiPathSeq) when the
// sender explicitly signals that all PathSeq <= senderFinalizedFloor are already finalized
// (acknowledged or declared lost) and removed from sender inflight tracking. This prevents
// permanent CumPathSeq freeze after an un-retransmitted PathSeq loss without ever falsely
// acknowledging an in-flight packet.
func (t *PathAckTracker) AdvanceFloor(senderFinalizedFloor uint64) {
	if senderFinalizedFloor > t.HiPathSeq {
		senderFinalizedFloor = t.HiPathSeq
	}
	if senderFinalizedFloor <= t.CumPathSeq {
		return
	}
	shift := senderFinalizedFloor - t.CumPathSeq
	t.CumPathSeq = senderFinalizedFloor
	t.shiftOOORight(shift)
	t.drainContiguousOOO()
}

// OnPathSeq records arrival of pathSeq (>= 1) and updates CumPathSeq, HiPathSeq, and AckMask64.
func (t *PathAckTracker) OnPathSeq(pathSeq uint64) {
	if pathSeq == 0 {
		return
	}
	if pathSeq > t.HiPathSeq {
		shift := pathSeq - t.HiPathSeq
		if t.HiPathSeq == 0 {
			t.AckMask64 = 1
		} else if shift >= 64 {
			t.AckMask64 = 1
		} else {
			t.AckMask64 = (t.AckMask64 << shift) | 1
		}
		t.HiPathSeq = pathSeq
	} else {
		diff := t.HiPathSeq - pathSeq
		if diff < 64 {
			t.AckMask64 |= (uint64(1) << diff)
		}
	}

	// Advance cumulative path sequence within bounded 256-packet window (never falsely skips a gap)
	if pathSeq > t.CumPathSeq {
		delta := pathSeq - t.CumPathSeq - 1
		if delta == 0 {
			t.CumPathSeq++
			t.shiftOOORight(1)
			t.drainContiguousOOO()
		} else if delta < 256 {
			t.oooBits[delta/64] |= uint64(1) << (delta % 64)
		}
	}
}

// IsAckedByHeader reports whether pathSeq is acknowledged by (ackCum, hiSeq, mask64).
func IsAckedByHeader(pathSeq, ackCum, hiSeq, mask64 uint64) bool {
	if pathSeq == 0 {
		return false
	}
	if pathSeq <= ackCum {
		return true
	}
	if pathSeq <= hiSeq {
		diff := hiSeq - pathSeq
		if diff < 64 {
			return (mask64 & (uint64(1) << diff)) != 0
		}
	}
	return false
}

// TxWindow tracks sender stream delivery using a bounded sliding window (SndUna + SACK map
// + PR-SCTP abandoned set for C2 partial reliability) so memory never grows with duration.
type TxWindow struct {
	SndUna     uint64
	HeadSeq    uint64
	MaxSent    uint64 // exclusive upper bound of stream sequences emitted so far
	CumFwdTSN  uint64
	AckedCount uint64
	ackedOOO   map[uint64]struct{}
	abandoned  map[uint64]struct{}
	sentAhead  map[uint64]struct{}
	holRescue  map[uint64]float64
	maxWindow  int
}

// NewTxWindow initializes a bounded sender sliding window.
func NewTxWindow(maxWindow int) *TxWindow {
	if maxWindow <= 0 {
		maxWindow = defaultMaxOOO
	}
	return &TxWindow{
		ackedOOO:  make(map[uint64]struct{}, 256),
		abandoned: make(map[uint64]struct{}, 64),
		sentAhead: make(map[uint64]struct{}, 64),
		holRescue: make(map[uint64]float64, 64),
		maxWindow: maxWindow,
	}
}

// NoteSent records that stream sequence seq was transmitted so peerRcvNxt bounds stay tight.
func (w *TxWindow) NoteSent(seq uint64) {
	if seq+1 > w.MaxSent {
		w.MaxSent = seq + 1
	}
}

// IsDelivered reports whether seq has already been delivered or abandoned past SndUna.
func (w *TxWindow) IsDelivered(seq uint64) bool {
	if seq < w.SndUna {
		return true
	}
	if _, ok := w.ackedOOO[seq]; ok {
		return true
	}
	_, ab := w.abandoned[seq]
	return ab
}

func (w *TxWindow) advanceSndUnaContiguous() {
	for {
		if _, ok := w.ackedOOO[w.SndUna]; ok {
			delete(w.ackedOOO, w.SndUna)
			delete(w.abandoned, w.SndUna)
			delete(w.holRescue, w.SndUna)
			delete(w.sentAhead, w.SndUna)
			w.SndUna++
			continue
		}
		if _, ok := w.abandoned[w.SndUna]; ok {
			delete(w.abandoned, w.SndUna)
			delete(w.holRescue, w.SndUna)
			delete(w.sentAhead, w.SndUna)
			w.SndUna++
			if w.SndUna > w.CumFwdTSN {
				w.CumFwdTSN = w.SndUna
			}
			continue
		}
		break
	}
	if w.SndUna > w.HeadSeq {
		w.HeadSeq = w.SndUna
		for s := range w.sentAhead {
			if s < w.HeadSeq {
				delete(w.sentAhead, s)
			}
		}
	}
}

// MarkDelivered records delivery of seq and advances SndUna in O(|ackedOOO|+|abandoned|)
// (immune to untrusted peerRcvNxt loop DoS), pruning all < SndUna state.
func (w *TxWindow) MarkDelivered(seq, peerRcvNxt uint64) bool {
	newly := false
	// Clamp untrusted wire peerRcvNxt against highest sequence actually sent.
	maxAllowed := w.MaxSent
	if maxAllowed == 0 {
		maxAllowed = w.SndUna + uint64(w.maxWindow)
	}
	if peerRcvNxt > maxAllowed {
		peerRcvNxt = maxAllowed
	}

	if seq >= w.SndUna && seq < maxAllowed {
		if _, exists := w.ackedOOO[seq]; !exists {
			delete(w.abandoned, seq)
			if len(w.ackedOOO) < w.maxWindow {
				w.ackedOOO[seq] = struct{}{}
			}
			w.AckedCount++
			newly = true
		}
	}
	// Advance SndUna up to peerRcvNxt in O(|maps|) without linear scan over untrusted gap.
	if peerRcvNxt > w.SndUna {
		alreadyAccounted := uint64(0)
		for s := range w.ackedOOO {
			if s < peerRcvNxt {
				if s >= w.SndUna {
					alreadyAccounted++
				}
				delete(w.ackedOOO, s)
			}
		}
		for s := range w.abandoned {
			if s < peerRcvNxt {
				if s >= w.SndUna {
					alreadyAccounted++
				}
				delete(w.abandoned, s)
			}
		}
		for s := range w.holRescue {
			if s < peerRcvNxt {
				delete(w.holRescue, s)
			}
		}
		for s := range w.sentAhead {
			if s < peerRcvNxt {
				delete(w.sentAhead, s)
			}
		}
		span := peerRcvNxt - w.SndUna
		if span > alreadyAccounted {
			w.AckedCount += (span - alreadyAccounted)
			newly = true
		}
		w.SndUna = peerRcvNxt
	}
	w.advanceSndUnaContiguous()
	// Prune any stale holRescue entries below SndUna
	if len(w.holRescue) > 128 {
		for s := range w.holRescue {
			if s < w.SndUna {
				delete(w.holRescue, s)
			}
		}
	}
	return newly
}

// MarkExpired marks a single C2 deadline-expired stream sequence as abandoned (RFC 3758
// PR-SCTP semantics). CumFwdTSN and SndUna advance ONLY contiguously across delivered or
// abandoned packets so a deskewed higher-sequence expiration never kills earlier live
// in-flight packets and tail expirations drain cleanly without hanging completion.
func (w *TxWindow) MarkExpired(seq uint64) {
	if seq < w.SndUna {
		return
	}
	delete(w.holRescue, seq)
	if _, acked := w.ackedOOO[seq]; acked {
		w.advanceSndUnaContiguous()
		return
	}
	if len(w.abandoned) < w.maxWindow {
		w.abandoned[seq] = struct{}{}
	}
	w.advanceSndUnaContiguous()
}

// AdvanceFwdTSN explicitly skips expired C2 stream sequence numbers below newFwdTSN,
// drains any contiguous ackedOOO/abandoned entries past newFwdTSN, and keeps HeadSeq synced.
func (w *TxWindow) AdvanceFwdTSN(newFwdTSN uint64) {
	if newFwdTSN > w.CumFwdTSN {
		w.CumFwdTSN = newFwdTSN
	}
	if newFwdTSN > w.SndUna {
		for s := range w.ackedOOO {
			if s < newFwdTSN {
				delete(w.ackedOOO, s)
			}
		}
		for s := range w.abandoned {
			if s < newFwdTSN {
				delete(w.abandoned, s)
			}
		}
		for s := range w.holRescue {
			if s < newFwdTSN {
				delete(w.holRescue, s)
			}
		}
		for s := range w.sentAhead {
			if s < newFwdTSN {
				delete(w.sentAhead, s)
			}
		}
		w.SndUna = newFwdTSN
	}
	w.advanceSndUnaContiguous()
}

// PullSeq assigns the next stream sequence number at arrival-horizon deskew offset,
// strictly bounded by both numPackets (if > 0) and maxWindowSeq (if > 0, e.g. SndUna + RwndPackets).
func (w *TxWindow) PullSeq(offset int, numPackets, maxWindowSeq uint64) (uint64, bool) {
	for {
		_, sa := w.sentAhead[w.HeadSeq]
		_, ab := w.abandoned[w.HeadSeq]
		if !sa && !ab {
			break
		}
		delete(w.sentAhead, w.HeadSeq)
		w.HeadSeq++
	}
	limit := numPackets
	if maxWindowSeq > 0 && (limit == 0 || maxWindowSeq < limit) {
		limit = maxWindowSeq
	}
	if limit > 0 && w.HeadSeq >= limit {
		return 0, false
	}
	// If offset <= 0 or sentAhead cap is reached, emit sequential HeadSeq to avoid duplicate loops.
	if offset <= 0 || len(w.sentAhead) >= w.maxWindow {
		s := w.HeadSeq
		w.HeadSeq++
		for {
			_, sa := w.sentAhead[w.HeadSeq]
			_, ab := w.abandoned[w.HeadSeq]
			if !sa && !ab {
				break
			}
			delete(w.sentAhead, w.HeadSeq)
			w.HeadSeq++
		}
		w.NoteSent(s)
		return s, true
	}
	cand := w.HeadSeq
	skipped := 0
	for limit == 0 || cand < limit {
		_, sa := w.sentAhead[cand]
		_, ab := w.abandoned[cand]
		if !sa && !ab {
			if skipped == offset {
				w.sentAhead[cand] = struct{}{}
				w.NoteSent(cand)
				return cand, true
			}
			skipped++
		}
		cand++
	}
	return 0, false
}

// RemainingUnsent returns remaining unsent stream packets (or 100000 when duration-limited).
func (w *TxWindow) RemainingUnsent(numPackets uint64) int {
	for {
		if _, ok := w.sentAhead[w.HeadSeq]; !ok {
			break
		}
		delete(w.sentAhead, w.HeadSeq)
		w.HeadSeq++
	}
	if numPackets == 0 {
		return 100000
	}
	sent := w.HeadSeq + uint64(len(w.sentAhead))
	if sent >= numPackets {
		return 0
	}
	return int(numPackets - sent)
}

// LastHoLRescue returns the last HoL rescue timestamp for seq (0 if never rescued).
func (w *TxWindow) LastHoLRescue(seq uint64) float64 {
	return w.holRescue[seq]
}

// RecordHoLRescue records a HoL rescue timestamp for seq.
func (w *TxWindow) RecordHoLRescue(seq uint64, nowMs float64) {
	if len(w.holRescue) < w.maxWindow {
		w.holRescue[seq] = nowMs
	}
}

// StateSize returns the total bounded map occupancy (for unit-test memory bound checks).
func (w *TxWindow) StateSize() int {
	return len(w.ackedOOO) + len(w.abandoned) + len(w.sentAhead) + len(w.holRescue)
}
