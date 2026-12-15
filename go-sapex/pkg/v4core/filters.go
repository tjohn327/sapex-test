package v4core

import (
	"math"
	"sort"
)

// ---------------------------------------------------------------------------
// 2. Bounded O(1) Streaming Telemetry & Scale-Free OWD Tracker
// ---------------------------------------------------------------------------

// SlidingMin maintains an O(1)-memory two-epoch sliding minimum.
type SlidingMin struct {
	halfWin  float64
	curStart float64
	curMin   float64
	prevMin  float64
	hasVal   bool
}

// NewSlidingMin constructs a SlidingMin with the given window in milliseconds.
func NewSlidingMin(windowMs float64) SlidingMin {
	return SlidingMin{
		halfWin:  math.Max(1.0, 0.5*windowMs),
		curStart: -1e12,
		curMin:   math.Inf(1),
		prevMin:  math.Inf(1),
	}
}

// Reset re-initializes the minimum baseline to val at nowMs.
func (s *SlidingMin) Reset(val, nowMs float64) {
	s.curStart = nowMs
	s.curMin = val
	s.prevMin = val
	s.hasVal = true
}

// Update inserts val at nowMs (optionally updating windowMs if >0) and returns the current min.
func (s *SlidingMin) Update(val, nowMs, windowMs float64) float64 {
	if windowMs > 0.0 {
		s.halfWin = math.Max(1.0, 0.5*windowMs)
	}
	if !s.hasVal {
		s.Reset(val, nowMs)
		return val
	}
	elapsed := nowMs - s.curStart
	if elapsed >= 2.0*s.halfWin {
		s.prevMin = val
		s.curMin = val
		s.curStart = nowMs
	} else if elapsed >= s.halfWin {
		s.prevMin = s.curMin
		s.curMin = val
		s.curStart = nowMs
	} else if val < s.curMin {
		s.curMin = val
	}
	return math.Min(s.curMin, s.prevMin)
}

// HasVal reports whether any sample has been recorded.
func (s *SlidingMin) HasVal() bool { return s.hasVal }

// Value returns the current minimum or fallback if uninitialized.
func (s *SlidingMin) Value(fallback float64) float64 {
	if !s.hasVal {
		return fallback
	}
	return math.Min(s.curMin, s.prevMin)
}

// SlidingMax maintains an O(1)-memory two-epoch sliding maximum.
type SlidingMax struct {
	halfWin  float64
	curStart float64
	curMax   float64
	prevMax  float64
	hasVal   bool
}

// NewSlidingMax constructs a SlidingMax with the given window in milliseconds.
func NewSlidingMax(windowMs float64) SlidingMax {
	return SlidingMax{
		halfWin:  math.Max(1.0, 0.5*windowMs),
		curStart: -1e12,
		curMax:   math.Inf(-1),
		prevMax:  math.Inf(-1),
	}
}

// Reset re-initializes the maximum baseline to val at nowMs.
func (s *SlidingMax) Reset(val, nowMs float64) {
	s.curStart = nowMs
	s.curMax = val
	s.prevMax = val
	s.hasVal = true
}

// Update inserts val at nowMs (optionally updating windowMs if >0) and returns the current max.
func (s *SlidingMax) Update(val, nowMs, windowMs float64) float64 {
	if windowMs > 0.0 {
		s.halfWin = math.Max(1.0, 0.5*windowMs)
	}
	if !s.hasVal {
		s.Reset(val, nowMs)
		return val
	}
	elapsed := nowMs - s.curStart
	if elapsed >= 2.0*s.halfWin {
		s.prevMax = val
		s.curMax = val
		s.curStart = nowMs
	} else if elapsed >= s.halfWin {
		s.prevMax = s.curMax
		s.curMax = val
		s.curStart = nowMs
	} else if val > s.curMax {
		s.curMax = val
	}
	return math.Max(s.curMax, s.prevMax)
}

// HasVal reports whether any sample has been recorded.
func (s *SlidingMax) HasVal() bool { return s.hasVal }

// Value returns the current maximum or fallback if uninitialized.
func (s *SlidingMax) Value(fallback float64) float64 {
	if !s.hasVal {
		return fallback
	}
	return math.Max(s.curMax, s.prevMax)
}

type roundRateEntry struct {
	roundID int
	val     float64
}

// WindowedMaxRate tracks the monotone maximum rate over the last win rounds.
type WindowedMaxRate struct {
	win int
	q   []roundRateEntry
}

// NewWindowedMaxRate constructs a windowed max filter over windowRounds rounds.
func NewWindowedMaxRate(windowRounds int) WindowedMaxRate {
	if windowRounds < 1 {
		windowRounds = 1
	}
	return WindowedMaxRate{win: windowRounds}
}

// Reset clears the filter.
func (w *WindowedMaxRate) Reset() { w.q = w.q[:0] }

// Update inserts (roundID, val) and returns the current window maximum.
func (w *WindowedMaxRate) Update(roundID int, val float64) float64 {
	for len(w.q) > 0 && (roundID-w.q[0].roundID) > w.win {
		w.q = w.q[1:]
	}
	for len(w.q) > 0 && w.q[len(w.q)-1].val <= val {
		w.q = w.q[:len(w.q)-1]
	}
	w.q = append(w.q, roundRateEntry{roundID: roundID, val: val})
	return w.q[0].val
}

// DecayToward gently decays retained peaks toward target.
func (w *WindowedMaxRate) DecayToward(target, alpha float64) {
	for i := range w.q {
		w.q[i].val = (1.0-alpha)*w.q[i].val + alpha*target
	}
}

// Empty reports whether the filter has no samples.
func (w *WindowedMaxRate) Empty() bool { return len(w.q) == 0 }

// MaxVal returns the current window maximum or fallback if empty.
func (w *WindowedMaxRate) MaxVal(fallback float64) float64 {
	if len(w.q) == 0 {
		return fallback
	}
	return w.q[0].val
}

// MemBytes estimates footprint in bytes.
func (w *WindowedMaxRate) MemBytes() int { return 32 + len(w.q)*16 }

type deliveryBucket struct {
	bid        int64
	bytes      uint64
	firstBytes uint64
	pkts       uint32
	firstMs    float64
	lastMs     float64
	firstRxMs  float64
}

// TimeBucketDeliveryEstimator estimates delivery rate in Mbps with O(1) memory (10 Gbps+ safe).
type TimeBucketDeliveryEstimator struct {
	bucketMs   float64
	maxBuckets int
	buckets    []deliveryBucket
}

// NewTimeBucketDeliveryEstimator creates an estimator with 20 ms buckets and 64-bucket cap.
func NewTimeBucketDeliveryEstimator(bucketMs float64, maxBuckets int) TimeBucketDeliveryEstimator {
	if bucketMs <= 0 {
		bucketMs = 20.0
	}
	if maxBuckets <= 0 {
		maxBuckets = 64
	}
	return TimeBucketDeliveryEstimator{
		bucketMs:   bucketMs,
		maxBuckets: maxBuckets,
	}
}

// Reset clears accumulated buckets.
func (e *TimeBucketDeliveryEstimator) Reset() { e.buckets = e.buckets[:0] }

// OnAck records delivered bytes and returns current delivery rate in Mbps (or 0 before warmup).
func (e *TimeBucketDeliveryEstimator) OnAck(nowMs float64, pktBytes uint32, minRttMs float64, ackedPkts uint32) float64 {
	return e.OnAckWithRx(nowMs, pktBytes, minRttMs, ackedPkts, math.NaN())
}

// OnAckWithRx uses exact receiver-side arrival timestamps when available (immune to return-path ACK compression and drain bias).
func (e *TimeBucketDeliveryEstimator) OnAckWithRx(
	nowMs float64,
	pktBytes uint32,
	minRttMs float64,
	ackedPkts uint32,
	rxMs float64,
) float64 {
	if ackedPkts < 1 {
		ackedPkts = 1
	}
	bid := int64(math.Floor(nowMs / e.bucketMs))
	bytes := uint64(pktBytes) * uint64(ackedPkts)
	if len(e.buckets) > 0 && e.buckets[len(e.buckets)-1].bid == bid {
		b := &e.buckets[len(e.buckets)-1]
		b.bytes += bytes
		b.pkts += ackedPkts
		b.lastMs = nowMs
	} else {
		e.buckets = append(e.buckets, deliveryBucket{
			bid: bid, bytes: bytes, firstBytes: bytes, pkts: ackedPkts, firstMs: nowMs, lastMs: nowMs,
			firstRxMs: rxMs,
		})
		for len(e.buckets) > e.maxBuckets {
			e.buckets = e.buckets[1:]
		}
	}
	targetSpan := math.Max(60.0, math.Min(300.0, 2.0*math.Max(1.0, minRttMs)))
	for len(e.buckets) > 2 && (nowMs-e.buckets[0].firstMs) > 2.5*targetSpan {
		e.buckets = e.buckets[1:]
	}
	var sumB uint64
	var sumP uint32
	oldestMs := nowMs
	oldestRxMs := math.NaN()
	var oldestFirstB uint64
	for i := len(e.buckets) - 1; i >= 0; i-- {
		sumB += e.buckets[i].bytes
		sumP += e.buckets[i].pkts
		oldestMs = e.buckets[i].firstMs
		oldestRxMs = e.buckets[i].firstRxMs
		oldestFirstB = e.buckets[i].firstBytes
		if (nowMs-oldestMs) >= targetSpan && sumP >= 6 {
			break
		}
	}
	ackSpan := nowMs - oldestMs
	spanMs := ackSpan
	if !math.IsNaN(rxMs) && !math.IsInf(rxMs, 0) && !math.IsNaN(oldestRxMs) && !math.IsInf(oldestRxMs, 0) {
		rxSpan := rxMs - oldestRxMs
		if rxSpan >= 20.0 && rxSpan >= 0.5*ackSpan && rxSpan <= 2.0*ackSpan {
			spanMs = rxSpan
		}
	}
	if sumP < 4 || spanMs < 20.0 {
		return 0.0
	}
	effB := sumB
	if sumB > oldestFirstB {
		effB = sumB - oldestFirstB
	}
	return (float64(effB) * 8.0) / (spanMs * 1000.0)
}

// MemBytes estimates footprint in bytes.
func (e *TimeBucketDeliveryEstimator) MemBytes() int { return 48 + len(e.buckets)*40 }

// LockInBucket stores 10 ms OWD and ECN aggregates for causal SBD telemetry.
type LockInBucket struct {
	BID    int64
	SumQ   float64
	CntQ   int
	SumECN float64
	CntECN int
}

// LockInBucketRing is a bounded 640-tick (6.4 s @ 10 ms) causal SBD ring buffer.
type LockInBucketRing struct {
	bucketMs   float64
	maxBuckets int
	buckets    []LockInBucket
}

// NewLockInBucketRing constructs a LockInBucketRing with 10 ms ticks and 640-bucket cap.
func NewLockInBucketRing(bucketMs float64, maxBuckets int) *LockInBucketRing {
	if bucketMs <= 0 {
		bucketMs = 10.0
	}
	if maxBuckets <= 0 {
		maxBuckets = 640
	}
	return &LockInBucketRing{
		bucketMs:   bucketMs,
		maxBuckets: maxBuckets,
	}
}

// Add inserts an OWD (and optional ECN) sample timestamped at tsMs.
func (r *LockInBucketRing) Add(tsMs, qVal float64, ecnObs, hasEcnSample bool) {
	bid := int64(math.Floor(tsMs / r.bucketMs))
	if n := len(r.buckets); n > 0 && r.buckets[n-1].BID == bid {
		b := &r.buckets[n-1]
		b.SumQ += qVal
		b.CntQ++
		if hasEcnSample {
			if ecnObs {
				b.SumECN += 1.0
			}
			b.CntECN++
		}
		return
	}
	if n := len(r.buckets); n > 0 && bid < r.buckets[n-1].BID {
		for i := n - 1; i >= 0; i-- {
			if r.buckets[i].BID == bid {
				r.buckets[i].SumQ += qVal
				r.buckets[i].CntQ++
				if hasEcnSample {
					if ecnObs {
						r.buckets[i].SumECN += 1.0
					}
					r.buckets[i].CntECN++
				}
				return
			}
			if r.buckets[i].BID < bid {
				break
			}
		}
		return
	}
	se := 0.0
	ce := 0
	if hasEcnSample {
		if ecnObs {
			se = 1.0
		}
		ce = 1
	}
	r.buckets = append(r.buckets, LockInBucket{
		BID: bid, SumQ: qVal, CntQ: 1, SumECN: se, CntECN: ce,
	})
	for len(r.buckets) > r.maxBuckets {
		r.buckets = r.buckets[1:]
	}
}

// BucketMs returns the tick width in milliseconds.
func (r *LockInBucketRing) BucketMs() float64 { return r.bucketMs }

// Buckets returns the underlying chronological buckets slice.
func (r *LockInBucketRing) Buckets() []LockInBucket { return r.buckets }

// MemBytes estimates footprint in bytes.
func (r *LockInBucketRing) MemBytes() int { return 48 + len(r.buckets)*40 }

// BlockSample stores one 5-packet block median and within-block MAD timestamped at TsMs.
type BlockSample struct {
	TsMs  float64
	Med   float64
	MadIn float64
}

// ScaleFreeOwdTracker is a bounded O(1)-memory scale-free OWD noise and block-median tracker.
type ScaleFreeOwdTracker struct {
	MinOwdWin   SlidingMin
	LastMedOwd  float64
	SigmaMed    float64
	Initialized bool
	BlockHist   []BlockSample // bounded <= 256 entries, 2-ms strided

	ring5    [5]float64
	ring5Pos int
	ring5Len int
	blk5     [5]float64
	blkCnt   int
	m1       float64
	m2       float64
	hasM1    bool
	hasM2    bool
	d2Ring   [32]float64
	d2Pos    int
	d2Len    int
}

const d2MadScale = 1.6521557863751797 // sqrt(6) * Phi^-1(0.75)

// NewScaleFreeOwdTracker constructs a tracker with cold-start sigma_med = 0.25 ms.
func NewScaleFreeOwdTracker() ScaleFreeOwdTracker {
	return ScaleFreeOwdTracker{
		MinOwdWin: NewSlidingMin(10000.0),
		SigmaMed:  0.25,
	}
}

// ResetBaseline resets the OWD baseline after a confirmed propagation-delay handover.
func (t *ScaleFreeOwdTracker) ResetBaseline(newMinOwd, nowMs float64) {
	t.MinOwdWin.Reset(newMinOwd, nowMs)
	t.LastMedOwd = newMinOwd
	t.BlockHist = t.BlockHist[:0]
	t.ring5Len = 0
	t.ring5Pos = 0
	t.blkCnt = 0
	t.hasM1 = false
	t.hasM2 = false
}

// OnSample feeds one raw OWD/RTT observation and returns the 5-packet running median.
func (t *ScaleFreeOwdTracker) OnSample(nowMs, owdMs float64) float64 {
	t.ring5[t.ring5Pos] = owdMs
	t.ring5Pos = (t.ring5Pos + 1) % 5
	if t.ring5Len < 5 {
		t.ring5Len++
	}
	var tmp [5]float64
	for i := 0; i < t.ring5Len; i++ {
		v := t.ring5[i]
		j := i
		for j > 0 && tmp[j-1] > v {
			tmp[j] = tmp[j-1]
			j--
		}
		tmp[j] = v
	}
	med := tmp[t.ring5Len/2]
	t.LastMedOwd = med

	if !t.Initialized {
		t.MinOwdWin.Reset(med, nowMs)
		t.Initialized = true
	} else if t.ring5Len == 5 {
		t.MinOwdWin.Update(med, nowMs, -1.0)
	}

	t.blk5[t.blkCnt] = owdMs
	t.blkCnt++
	if t.blkCnt == 5 {
		s5 := t.blk5[:]
		sort.Float64s(s5)
		m0 := s5[2]
		var ad [5]float64
		for k := 0; k < 5; k++ {
			ad[k] = math.Abs(s5[k] - m0)
		}
		sort.Float64s(ad[:])
		w0 := ad[2]
		t.blkCnt = 0
		if len(t.BlockHist) == 0 || (nowMs-t.BlockHist[len(t.BlockHist)-1].TsMs) >= 2.0 {
			t.BlockHist = append(t.BlockHist, BlockSample{TsMs: nowMs, Med: m0, MadIn: w0})
			if len(t.BlockHist) > 256 {
				t.BlockHist = t.BlockHist[1:]
			}
		}
		if t.hasM1 && t.hasM2 {
			d2 := math.Abs(m0 - 2.0*t.m1 + t.m2)
			t.d2Ring[t.d2Pos] = d2
			t.d2Pos = (t.d2Pos + 1) % 32
			if t.d2Len < 32 {
				t.d2Len++
			}
			if t.d2Len >= 8 {
				sbuf := make([]float64, t.d2Len)
				copy(sbuf, t.d2Ring[:t.d2Len])
				sort.Float64s(sbuf)
				sEst := math.Max(0.02, sbuf[t.d2Len/2]/d2MadScale)
				t.SigmaMed = 0.85*t.SigmaMed + 0.15*sEst
			}
		}
		t.m2 = t.m1
		t.hasM2 = t.hasM1
		t.m1 = m0
		t.hasM1 = true
	}
	return med
}

// CurrentQueueMs returns estimated queuing delay above the 10-second sliding minimum.
func (t *ScaleFreeOwdTracker) CurrentQueueMs() float64 {
	if !t.Initialized || !t.MinOwdWin.HasVal() {
		return 0.0
	}
	return math.Max(0.0, t.LastMedOwd-t.MinOwdWin.Value(0.0))
}

// EmptyPipeThreshMs computes the scale-free empty-pipe threshold max(0.25, 2*pktSer, 5*sigmaMed).
func (t *ScaleFreeOwdTracker) EmptyPipeThreshMs(pktSerMs float64) float64 {
	return math.Max(0.25, math.Max(2.0*pktSerMs, 5.0*t.SigmaMed))
}
