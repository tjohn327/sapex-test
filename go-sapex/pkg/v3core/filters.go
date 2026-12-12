package v3core

import "math"

// ---------------------------------------------------------------------------
// 3. O(1) Scale-Free Sliding Min/Max, Windowed Max Rate, Delivery Rate & Lock-In Ring
// ---------------------------------------------------------------------------

// SlidingMin maintains a two-pane O(1) sliding minimum over windowMs.
type SlidingMin struct {
	halfWin  float64
	curStart float64
	curMin   float64
	prevMin  float64
	hasVal   bool
}

// NewSlidingMin constructs a SlidingMin with the given window length in ms.
func NewSlidingMin(windowMs float64) SlidingMin {
	return SlidingMin{
		halfWin:  math.Max(5.0, 0.5*windowMs),
		curStart: -1e12,
		curMin:   math.Inf(1),
		prevMin:  math.Inf(1),
	}
}

// Reset reinitializes both panes to val at nowMs.
func (s *SlidingMin) Reset(val, nowMs float64) {
	s.curStart = nowMs
	s.curMin = val
	s.prevMin = val
	s.hasVal = true
}

// Update inserts val at nowMs (optionally updating windowMs when > 0) and returns the current min.
func (s *SlidingMin) Update(val, nowMs, windowMs float64) float64 {
	if windowMs > 0.0 {
		s.halfWin = math.Max(5.0, 0.5*windowMs)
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

// HasVal reports whether at least one sample has been recorded.
func (s *SlidingMin) HasVal() bool { return s.hasVal }

// Value returns the current sliding minimum or fallback if empty.
func (s *SlidingMin) Value(fallback float64) float64 {
	if s.hasVal {
		return math.Min(s.curMin, s.prevMin)
	}
	return fallback
}

// SlidingMax maintains a two-pane O(1) sliding maximum over windowMs.
type SlidingMax struct {
	halfWin  float64
	curStart float64
	curMax   float64
	prevMax  float64
	hasVal   bool
}

// NewSlidingMax constructs a SlidingMax with the given window length in ms.
func NewSlidingMax(windowMs float64) SlidingMax {
	return SlidingMax{
		halfWin:  math.Max(5.0, 0.5*windowMs),
		curStart: -1e12,
	}
}

// Reset reinitializes both panes to val at nowMs.
func (s *SlidingMax) Reset(val, nowMs float64) {
	s.curStart = nowMs
	s.curMax = val
	s.prevMax = val
	s.hasVal = true
}

// Update inserts val at nowMs (optionally updating windowMs when > 0) and returns the current max.
func (s *SlidingMax) Update(val, nowMs, windowMs float64) float64 {
	if windowMs > 0.0 {
		s.halfWin = math.Max(5.0, 0.5*windowMs)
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

// HasVal reports whether at least one sample has been recorded.
func (s *SlidingMax) HasVal() bool { return s.hasVal }

// Value returns the current sliding maximum or 0 if empty.
func (s *SlidingMax) Value() float64 {
	if s.hasVal {
		return math.Max(s.curMax, s.prevMax)
	}
	return 0.0
}

type roundRateSample struct {
	roundID int
	rate    float64
}

// WindowedMaxRate maintains the windowed maximum bandwidth over winRounds RTT rounds.
type WindowedMaxRate struct {
	winRounds int
	samples   []roundRateSample
}

// NewWindowedMaxRate constructs a WindowedMaxRate with the given round window.
func NewWindowedMaxRate(winRounds int) WindowedMaxRate {
	if winRounds < 2 {
		winRounds = 2
	}
	return WindowedMaxRate{
		winRounds: winRounds,
		samples:   make([]roundRateSample, 0, winRounds+4),
	}
}

// Update records rateMbps for roundID.
func (w *WindowedMaxRate) Update(rateMbps float64, roundID int) {
	r := math.Max(0.01, rateMbps)
	n := len(w.samples)
	if n > 0 && w.samples[n-1].roundID == roundID {
		if r > w.samples[n-1].rate {
			w.samples[n-1].rate = r
		}
	} else {
		w.samples = append(w.samples, roundRateSample{roundID: roundID, rate: r})
		if len(w.samples) > w.winRounds+2 {
			copy(w.samples, w.samples[1:])
			w.samples = w.samples[:len(w.samples)-1]
		}
	}
	cutoff := roundID - w.winRounds
	drop := 0
	for drop < len(w.samples) && w.samples[drop].roundID < cutoff {
		drop++
	}
	if drop > 0 {
		copy(w.samples, w.samples[drop:])
		w.samples = w.samples[:len(w.samples)-drop]
	}
}

// DecayToward gently pulls stale elevated samples downward toward targetMbps.
func (w *WindowedMaxRate) DecayToward(targetMbps, alpha float64) {
	t := math.Max(0.01, targetMbps)
	for i := range w.samples {
		if w.samples[i].rate > t {
			w.samples[i].rate = (1.0-alpha)*w.samples[i].rate + alpha*t
		}
	}
}

// Reset clears the filter to a single sample.
func (w *WindowedMaxRate) Reset(rateMbps float64, roundID int) {
	w.samples = w.samples[:0]
	w.samples = append(w.samples, roundRateSample{roundID: roundID, rate: math.Max(0.01, rateMbps)})
}

// MaxVal returns the maximum stored rate or fallback if empty.
func (w *WindowedMaxRate) MaxVal(fallback float64) float64 {
	if len(w.samples) == 0 {
		return fallback
	}
	m := w.samples[0].rate
	for i := 1; i < len(w.samples); i++ {
		if w.samples[i].rate > m {
			m = w.samples[i].rate
		}
	}
	return m
}

// MemBytes returns an estimate of memory consumed in bytes.
func (w *WindowedMaxRate) MemBytes() int {
	return 32 + cap(w.samples)*16
}

// DeliveryBucket is one time-bucketed cumulative delivery sample.
type DeliveryBucket struct {
	TsMs     float64
	CumBytes uint64
	CumPkts  uint64
}

// TimeBucketDeliveryEstimator estimates delivery bandwidth in O(1) bounded memory (32 buckets).
type TimeBucketDeliveryEstimator struct {
	cumBytes     uint64
	cumPkts      uint64
	buckets      []DeliveryBucket
	lastBucketTs float64
}

// NewTimeBucketDeliveryEstimator initializes a bounded 32-bucket estimator.
func NewTimeBucketDeliveryEstimator() TimeBucketDeliveryEstimator {
	return TimeBucketDeliveryEstimator{
		buckets:      make([]DeliveryBucket, 0, 32),
		lastBucketTs: -1e12,
	}
}

// OnAck records delivered bytes/packets and returns estimated rate in Mbps (or -1 if insufficient span).
func (e *TimeBucketDeliveryEstimator) OnAck(nowMs float64, pktBytes uint32, minRTTMs float64, pktsAcked uint32) float64 {
	e.cumBytes += uint64(pktBytes) * uint64(pktsAcked)
	e.cumPkts += uint64(pktsAcked)
	mr := math.Max(0.5, minRTTMs)
	// Uncapped step_ms covers 3.84*min_rtt even at RTT > 1.9 s.
	stepMs := math.Max(0.25, 0.12*mr)
	if len(e.buckets) == 0 || (nowMs-e.lastBucketTs) >= stepMs {
		if len(e.buckets) >= 32 {
			copy(e.buckets, e.buckets[1:])
			e.buckets = e.buckets[:len(e.buckets)-1]
		}
		e.buckets = append(e.buckets, DeliveryBucket{
			TsMs:     nowMs,
			CumBytes: e.cumBytes,
			CumPkts:  e.cumPkts,
		})
		e.lastBucketTs = nowMs
	}
	targetSpan := math.Max(2.0, 1.0*mr)
	minSpan := math.Max(0.8, 0.40*mr)
	maxSpan := math.Max(4.0, 2.4*targetSpan)

	bestIdx := -1
	for i := range e.buckets {
		span := nowMs - e.buckets[i].TsMs
		if span >= minSpan && span <= maxSpan {
			bestIdx = i
			if span <= 1.6*targetSpan {
				break
			}
		}
	}
	if bestIdx < 0 {
		return -1.0
	}
	best := e.buckets[bestIdx]
	spanMs := nowMs - best.TsMs
	dp := e.cumPkts - best.CumPkts
	db := e.cumBytes - best.CumBytes
	if spanMs < minSpan || dp < 3 || db == 0 {
		return -1.0
	}
	return (float64(db) * 8.0) / (spanMs * 1000.0)
}

// MemBytes returns an estimate of memory consumed in bytes.
func (e *TimeBucketDeliveryEstimator) MemBytes() int {
	return 48 + cap(e.buckets)*24
}

// LockInBucket stores aggregated TX-time-aligned queue/loss impulses for Lock-In SBD.
type LockInBucket struct {
	BID    int64
	SumVal float64
	Cnt    int
}

// LockInBucketRing maintains a bounded 320-bucket (3.2 s at 10 ms) TX-time ring.
type LockInBucketRing struct {
	bucketMs float64
	maxlen   int
	buckets  []LockInBucket
}

// NewLockInBucketRing constructs a LockInBucketRing (default 10 ms buckets, 320 max).
func NewLockInBucketRing(bucketMs float64, maxlen int) LockInBucketRing {
	if bucketMs <= 0 {
		bucketMs = 10.0
	}
	if maxlen <= 0 {
		maxlen = 320
	}
	return LockInBucketRing{
		bucketMs: bucketMs,
		maxlen:   maxlen,
		buckets:  make([]LockInBucket, 0, 64),
	}
}

// Add appends val to the bucket corresponding to tsMs.
func (r *LockInBucketRing) Add(tsMs, val float64) {
	bid := int64(math.Floor(tsMs / r.bucketMs))
	n := len(r.buckets)
	if n > 0 && r.buckets[n-1].BID == bid {
		r.buckets[n-1].SumVal += val
		r.buckets[n-1].Cnt++
	} else if n > 0 && bid < r.buckets[n-1].BID {
		if bid < r.buckets[0].BID {
			return // Drop stale pre-window PTO timestamps
		}
		stop := n - 32
		if stop < 0 {
			stop = 0
		}
		for i := n - 1; i >= stop; i-- {
			if r.buckets[i].BID == bid {
				r.buckets[i].SumVal += val
				r.buckets[i].Cnt++
				return
			}
		}
	} else {
		if n >= r.maxlen {
			copy(r.buckets, r.buckets[1:])
			r.buckets = r.buckets[:n-1]
		}
		r.buckets = append(r.buckets, LockInBucket{BID: bid, SumVal: val, Cnt: 1})
	}
}

// BucketMs returns the bucket width in ms.
func (r *LockInBucketRing) BucketMs() float64 { return r.bucketMs }

// Buckets returns the underlying chronological bucket slice.
func (r *LockInBucketRing) Buckets() []LockInBucket { return r.buckets }

// MemBytes returns an estimate of memory consumed in bytes.
func (r *LockInBucketRing) MemBytes() int {
	return 40 + cap(r.buckets)*24
}

// ---------------------------------------------------------------------------
// 4. Math Helpers: Sylvester-Hadamard, Detrending, Cholesky Log-Det, Scale-Free Queue Bounds
// ---------------------------------------------------------------------------

// SylvesterHadamard generates an n x n (power-of-two) Sylvester-Hadamard matrix.
func SylvesterHadamard(n int) [][]int {
	h := [][]int{{1}}
	for len(h) < n {
		m := len(h)
		nxt := make([][]int, 2*m)
		for i := range nxt {
			nxt[i] = make([]int, 2*m)
		}
		for i := 0; i < m; i++ {
			for j := 0; j < m; j++ {
				v := h[i][j]
				nxt[i][j] = v
				nxt[i][j+m] = v
				nxt[i+m][j] = v
				nxt[i+m][j+m] = -v
			}
		}
		h = nxt
	}
	return h
}

// LinearDetrend removes the ordinary least-squares linear trend from y.
func LinearDetrend(y []float64) []float64 {
	n := len(y)
	if n <= 2 {
		out := make([]float64, n)
		copy(out, y)
		return out
	}
	meanX := 0.5 * float64(n-1)
	meanY := 0.0
	for _, v := range y {
		meanY += v
	}
	meanY /= float64(n)
	num, den := 0.0, 0.0
	for i := 0; i < n; i++ {
		dx := float64(i) - meanX
		num += dx * (y[i] - meanY)
		den += dx * dx
	}
	slope := 0.0
	if den > 1e-12 {
		slope = num / den
	}
	out := make([]float64, n)
	for i := 0; i < n; i++ {
		out[i] = y[i] - (meanY + slope*(float64(i)-meanX))
	}
	return out
}

// CholeskyLogDet computes log det(G) for a symmetric positive-definite matrix G.
func CholeskyLogDet(G [][]float64) float64 {
	m := len(G)
	if m == 0 {
		return 0.0
	}
	L := make([][]float64, m)
	for i := range L {
		L[i] = make([]float64, m)
	}
	ld := 0.0
	for i := 0; i < m; i++ {
		for j := 0; j <= i; j++ {
			s := G[i][j]
			for k := 0; k < j; k++ {
				s -= L[i][k] * L[j][k]
			}
			if i == j {
				if s <= 1e-12 {
					s = 1e-12
				}
				L[i][j] = math.Sqrt(s)
				ld += 2.0 * math.Log(L[i][j])
			} else {
				L[i][j] = s / L[j][j]
			}
		}
	}
	return ld
}

// PktSerMs returns one packet serialization time in ms at bwMbps.
func PktSerMs(bwMbps float64, pktBytes uint32) float64 {
	if bwMbps <= 0.01 {
		return 0.5
	}
	return (float64(pktBytes) * 8.0) / (bwMbps * 1000.0)
}

// WirelessThresholds holds scale-free queue separation thresholds.
type WirelessThresholds struct {
	TPkt    float64
	QEmpty  float64
	QCong   float64
	HSAmbig bool
}

// GetWirelessThresholds computes scale-free serialization/jitter queue bounds.
func GetWirelessThresholds(bwMbps float64, pktBytes uint32, jitMs float64) WirelessThresholds {
	tp := PktSerMs(bwMbps, pktBytes)
	return WirelessThresholds{
		TPkt:    tp,
		QEmpty:  math.Max(2.0*tp, 0.75*jitMs),
		QCong:   math.Max(6.0*tp, 1.8*jitMs),
		HSAmbig: false,
	}
}
