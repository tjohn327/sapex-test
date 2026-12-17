package v4core

import (
	"math"
	"math/bits"
)

// ---------------------------------------------------------------------------
// 3. Anytime-Valid Active SBD (A1 Active W_16 + A2 Self-Power & Boxcar-4 OOG Skew)
// ---------------------------------------------------------------------------

// SylvesterHadamard builds the n x n Sylvester Hadamard matrix (n must be a power of 2).
func SylvesterHadamard(n int) [][]int {
	h := [][]int{{1}}
	for len(h) < n {
		sz := len(h)
		nxt := make([][]int, 2*sz)
		for i := range nxt {
			nxt[i] = make([]int, 2*sz)
		}
		for i := 0; i < sz; i++ {
			for j := 0; j < sz; j++ {
				v := h[i][j]
				nxt[i][j] = v
				nxt[i][j+sz] = v
				nxt[i+sz][j] = v
				nxt[i+sz][j+sz] = -v
			}
		}
		h = nxt
	}
	return h
}

// TrendOrthogonalIndices returns Walsh row indices with popcount(m) >= 2
// (exact zero inner product with constant 1 and linear ramp t).
func TrendOrthogonalIndices(n int) []int {
	out := make([]int, 0, n)
	for m := 0; m < n; m++ {
		if bits.OnesCount(uint(m)) >= 2 {
			out = append(out, m)
		}
	}
	return out
}

// GramSchmidt returns an orthonormal basis spanning cols.
func GramSchmidt(cols [][]float64) [][]float64 {
	if len(cols) == 0 {
		return nil
	}
	n := len(cols[0])
	basis := make([][]float64, 0, len(cols))
	for _, v := range cols {
		if len(v) != n {
			continue
		}
		u := make([]float64, n)
		copy(u, v)
		for _, b := range basis {
			dp := 0.0
			for i := 0; i < n; i++ {
				dp += u[i] * b[i]
			}
			for i := 0; i < n; i++ {
				u[i] -= dp * b[i]
			}
		}
		nrm2 := 0.0
		for _, x := range u {
			nrm2 += x * x
		}
		nrm := math.Sqrt(nrm2)
		if nrm > 1e-10 {
			for i := range u {
				u[i] /= nrm
			}
			basis = append(basis, u)
		}
	}
	return basis
}

// ComputeV4EValue computes the exact finite-sample per-pair randomization e-value
// on non-circular masked chips (E_H0[E] == 1.0 exactly under row-sign symmetry).
func ComputeV4EValue(
	y []float64,
	mask []bool,
	H [][]int,
	targetRow int,
	targetSign float64,
	poolRows []int,
	nuisanceRows []int,
	sigFloor float64,
) float64 {
	return ComputeV4EValueShifted(y, mask, H, targetRow, targetSign, poolRows, nuisanceRows, sigFloor, -1, 0)
}

// ComputeV4EValueShifted extends ComputeV4EValue with CE-1(b) shifted nuisance projection
// at nonzero half-chip/full-chip shifts (preserving exact E_H0[E] == 1.0!).
func ComputeV4EValueShifted(
	y []float64,
	mask []bool,
	H [][]int,
	targetRow int,
	targetSign float64,
	poolRows []int,
	nuisanceRows []int,
	sigFloor float64,
	selfRow int,
	lagHalfChips int,
) float64 {
	ev, _ := ComputeV4EValueShiftedWithRMS(y, mask, H, targetRow, targetSign, poolRows, nuisanceRows, sigFloor, selfRow, lagHalfChips)
	return ev
}

// ComputeV4EValueShiftedWithRMS returns both the exact randomization e-value and the pool RMS noise scale.
func ComputeV4EValueShiftedWithRMS(
	y []float64,
	mask []bool,
	H [][]int,
	targetRow int,
	targetSign float64,
	poolRows []int,
	nuisanceRows []int,
	sigFloor float64,
	selfRow int,
	lagHalfChips int,
) (float64, float64) {
	if sigFloor <= 0 {
		sigFloor = 0.08
	}
	idx := make([]int, 0, len(y))
	for i := 0; i < len(y) && i < len(mask); i++ {
		if mask[i] {
			idx = append(idx, i)
		}
	}
	lObs := len(idx)
	if lObs < 6 || len(poolRows) == 0 {
		return 1.0, sigFloor
	}

	yMean, tMean := 0.0, 0.0
	for _, k := range idx {
		yMean += y[k]
		tMean += float64(k)
	}
	yMean /= float64(lObs)
	tMean /= float64(lObs)

	yC := make([]float64, lObs)
	ones := make([]float64, lObs)
	tObs := make([]float64, lObs)
	for i, k := range idx {
		yC[i] = y[k] - yMean
		ones[i] = 1.0
		tObs[i] = float64(k) - tMean
	}

	nuis := make([][]float64, 0, 3+2*len(nuisanceRows))
	nuis = append(nuis, ones, tObs)
	for _, nr := range nuisanceRows {
		nv := make([]float64, lObs)
		for i, k := range idx {
			nv[i] = float64(H[nr][k])
		}
		nuis = append(nuis, nv)
	}
	if lagHalfChips != 0 {
		kLo := int(math.Floor(0.5 * float64(lagHalfChips)))
		halfOdd := (lagHalfChips % 2) != 0
		addShift := func(nr, sh int) {
			if sh == 0 || nr < 0 || nr >= len(H) || len(nuis)+2 >= lObs {
				return
			}
			hLen := len(H[nr])
			nvSh := make([]float64, lObs)
			for i, k := range idx {
				pos := k + sh
				if pos >= 0 && pos < hLen {
					nvSh[i] = float64(H[nr][pos])
				}
			}
			nuis = append(nuis, nvSh)
		}
		addShifted := func(nr int) {
			addShift(nr, kLo)
			if halfOdd {
				addShift(nr, kLo+1)
			}
		}
		if selfRow >= 0 {
			addShifted(selfRow)
		}
		for _, nr := range nuisanceRows {
			if nr != selfRow {
				addShifted(nr)
			}
		}
	}
	qN := GramSchmidt(nuis)

	yPerp := make([]float64, lObs)
	copy(yPerp, yC)
	for _, b := range qN {
		dp := 0.0
		for i := 0; i < lObs; i++ {
			dp += yPerp[i] * b[i]
		}
		for i := 0; i < lObs; i++ {
			yPerp[i] -= dp * b[i]
		}
	}

	arr := make([]float64, len(poolRows))
	targetPos := -1
	for p, r := range poolRows {
		if r == targetRow {
			targetPos = p
		}
		col := make([]float64, lObs)
		for i, k := range idx {
			col[i] = float64(H[r][k])
		}
		for _, b := range qN {
			dp := 0.0
			for i := 0; i < lObs; i++ {
				dp += col[i] * b[i]
			}
			for i := 0; i < lObs; i++ {
				col[i] -= dp * b[i]
			}
		}
		nrm2 := 0.0
		for _, x := range col {
			nrm2 += x * x
		}
		nrm := math.Sqrt(nrm2)
		if nrm > 1e-8 {
			ip := 0.0
			for i := 0; i < lObs; i++ {
				ip += (col[i] / nrm) * yPerp[i]
			}
			arr[p] = ip
		}
	}
	if targetPos < 0 {
		return 1.0, sigFloor
	}

	meanSq := 0.0
	for _, a := range arr {
		meanSq += a * a
	}
	meanSq /= float64(len(arr))
	rms := math.Sqrt(meanSq + sigFloor*sigFloor)

	zPool := make([]float64, len(arr))
	for p, a := range arr {
		zPool[p] = a / rms
	}
	zObs := targetSign * zPool[targetPos]

	lambdas := [2]float64{0.9, 1.8}
	eTotal := 0.0
	for _, lam := range lambdas {
		mShift := lam * math.Abs(zObs)
		for _, zp := range zPool {
			if v := lam * math.Abs(zp); v > mShift {
				mShift = v
			}
		}
		num := math.Exp(lam*zObs - mShift)
		den := 0.0
		for _, zp := range zPool {
			den += 0.5 * (math.Exp(lam*zp-mShift) + math.Exp(-lam*zp-mShift))
		}
		den /= float64(len(zPool))
		eTotal += num / math.Max(den, 1e-300)
	}
	return eTotal * 0.5, rms
}

// StartTimeMixtureEProcess implements the exact O(1) start-time mixture supermartingale
// with w_s = 1/(s*(s+1)) and overflow cap 1e12 (Ville's inequality: P_H0(sup M_t >= 1/alpha) <= alpha).
type StartTimeMixtureEProcess struct {
	t uint64
	a float64
	r float64
}

const eProcessWealthCap = 1e12

// NewStartTimeMixtureEProcess initializes a fresh e-process with initial wealth 1.0.
func NewStartTimeMixtureEProcess() StartTimeMixtureEProcess {
	return StartTimeMixtureEProcess{t: 0, a: 0.0, r: 1.0}
}

// Update ingests one e-value and returns the updated anytime-valid wealth.
func (p *StartTimeMixtureEProcess) Update(eVal float64) float64 {
	if p.t == 0 && p.r == 0.0 {
		p.r = 1.0
	}
	if math.IsNaN(eVal) || math.IsInf(eVal, 0) || eVal < 0.0 {
		eVal = 1.0
	}
	p.t++
	wt := 1.0 / (float64(p.t) * float64(p.t+1))
	p.r = 1.0 / float64(p.t+1)
	p.a = math.Min(eProcessWealthCap, eVal*(p.a+wt))
	return p.Wealth()
}

// Wealth returns the current supermartingale wealth.
func (p *StartTimeMixtureEProcess) Wealth() float64 {
	if p.t == 0 && p.r == 0.0 {
		return 1.0
	}
	return p.a + p.r
}

// Steps returns the number of updates ingested.
func (p *StartTimeMixtureEProcess) Steps() uint64 { return p.t }

// LagMixtureEProcess maintains an exact anytime-valid mixture over a fixed blind lag grid.
type LagMixtureEProcess struct {
	lags  []int
	procs []StartTimeMixtureEProcess
}

// NewLagMixtureEProcess constructs a LagMixtureEProcess over lags.
func NewLagMixtureEProcess(lags []int) LagMixtureEProcess {
	cp := make([]int, len(lags))
	copy(cp, lags)
	procs := make([]StartTimeMixtureEProcess, len(cp))
	for i := range procs {
		procs[i] = NewStartTimeMixtureEProcess()
	}
	return LagMixtureEProcess{lags: cp, procs: procs}
}

// Update ingests a vector of lag e-values and returns the averaged mixture wealth.
func (m *LagMixtureEProcess) Update(eVals []float64) float64 {
	if len(m.procs) == 0 {
		return 1.0
	}
	tot := 0.0
	for i := range m.procs {
		ev := 1.0
		if i < len(eVals) {
			ev = eVals[i]
		}
		tot += m.procs[i].Update(ev)
	}
	return tot / float64(len(m.procs))
}

// Wealth returns the current lag-mixture supermartingale wealth.
func (m *LagMixtureEProcess) Wealth() float64 {
	if len(m.procs) == 0 {
		return 1.0
	}
	tot := 0.0
	for i := range m.procs {
		tot += m.procs[i].Wealth()
	}
	return tot / float64(len(m.procs))
}

// MaxLagWealth returns the maximum supermartingale wealth across all grid lags.
func (m *LagMixtureEProcess) MaxLagWealth() float64 {
	if len(m.procs) == 0 {
		return 1.0
	}
	mx := 0.0
	for i := range m.procs {
		if w := m.procs[i].Wealth(); w > mx {
			mx = w
		}
	}
	return mx
}

// Steps returns the number of epochs ingested.
func (m *LagMixtureEProcess) Steps() uint64 {
	if len(m.procs) == 0 {
		return 0
	}
	return m.procs[0].Steps()
}

// Lags returns the blind lag grid.
func (m *LagMixtureEProcess) Lags() []int { return m.lags }

// HasOogSkewPeak detects out-of-grid (|lag| >= 130 ms) shared-bottleneck peaks using raw + Boxcar-4 smoothing (CE-4).
func HasOogSkewPeak(si, sj []float64, minStdRaw, minStdSm float64) bool {
	nO := len(si)
	if len(sj) < nO {
		nO = len(sj)
	}
	if nO < 244 {
		return false
	}
	// Tail-align series (both end at end_bid = floor(now_ms / bucket_ms), preserving alignment on staggered joins!)
	offI := len(si) - nO
	offJ := len(sj) - nO
	// (a) Raw 4-tick diff OOG peak (sharp narrow-queue / L4S spikes)
	{
		ld := nO - 4
		di := make([]float64, ld)
		dj := make([]float64, ld)
		for i := 0; i < ld; i++ {
			di[i] = si[offI+i+4] - si[offI+i]
			dj[i] = sj[offJ+i+4] - sj[offJ+i]
		}
		wo := ld / 3
		if wo > 120 {
			wo = 120
		}
		co := ld - 2*wo
		if co >= 80 {
			ma := 0.0
			for i := 0; i < co; i++ {
				ma += di[wo+i]
			}
			ma /= float64(co)
			ao := make([]float64, co)
			va := 0.0
			for i := 0; i < co; i++ {
				ao[i] = di[wo+i] - ma
				va += ao[i] * ao[i]
			}
			sao := math.Sqrt(va / float64(co))
			if sao > minStdRaw {
				inPk, oogPk := -2.0, -2.0
				for sh := -wo; sh <= wo; sh++ {
					b0 := wo + sh
					mb := 0.0
					for i := 0; i < co; i++ {
						mb += dj[b0+i]
					}
					mb /= float64(co)
					vb, dot := 0.0, 0.0
					for i := 0; i < co; i++ {
						v := dj[b0+i] - mb
						vb += v * v
						dot += ao[i] * v
					}
					sbo := math.Sqrt(vb / float64(co))
					rv := 0.0
					if sbo > minStdRaw {
						rv = dot / (float64(co) * sao * sbo)
					}
					ash := sh
					if ash < 0 {
						ash = -ash
					}
					if ash <= 12 {
						if rv > inPk {
							inPk = rv
						}
					} else if ash >= 13 {
						if rv > oogPk {
							oogPk = rv
						}
					}
				}
				if oogPk >= 0.60 && oogPk > inPk+0.15 {
					return true
				}
			}
		}
	}
	// (b) Boxcar-4 (40 ms = 1 chip) smoothed peak-over-sidelobe OOG guard
	{
		ns := nO - 3
		if ns < 241 {
			return false
		}
		sis := make([]float64, ns)
		sjs := make([]float64, ns)
		for i := 0; i < ns; i++ {
			sis[i] = 0.25 * (si[offI+i] + si[offI+i+1] + si[offI+i+2] + si[offI+i+3])
			sjs[i] = 0.25 * (sj[offJ+i] + sj[offJ+i+1] + sj[offJ+i+2] + sj[offJ+i+3])
		}
		lds := ns - 4
		dis := make([]float64, lds)
		djs := make([]float64, lds)
		for i := 0; i < lds; i++ {
			dis[i] = sis[i+4] - sis[i]
			djs[i] = sjs[i+4] - sjs[i]
		}
		ws := lds / 3
		if ws > 120 {
			ws = 120
		}
		cs := lds - 2*ws
		if cs >= 80 {
			ma := 0.0
			for i := 0; i < cs; i++ {
				ma += dis[ws+i]
			}
			ma /= float64(cs)
			asmV := make([]float64, cs)
			va := 0.0
			for i := 0; i < cs; i++ {
				asmV[i] = dis[ws+i] - ma
				va += asmV[i] * asmV[i]
			}
			sasm := math.Sqrt(va / float64(cs))
			if sasm > minStdSm {
				ccs := make([]float64, 2*ws+1)
				inPk, oogPk := -2.0, -2.0
				bestLag := 0
				hasOog := false
				for sh := -ws; sh <= ws; sh++ {
					b0 := ws + sh
					mb := 0.0
					for i := 0; i < cs; i++ {
						mb += djs[b0+i]
					}
					mb /= float64(cs)
					vb, dot := 0.0, 0.0
					for i := 0; i < cs; i++ {
						v := djs[b0+i] - mb
						vb += v * v
						dot += asmV[i] * v
					}
					sbs := math.Sqrt(vb / float64(cs))
					rv := 0.0
					if sbs > minStdSm {
						rv = dot / (float64(cs) * sasm * sbs)
					}
					ccs[sh+ws] = rv
					ash := sh
					if ash < 0 {
						ash = -ash
					}
					if ash <= 12 {
						if rv > inPk {
							inPk = rv
						}
					} else if ash >= 13 {
						if !hasOog || rv > oogPk {
							hasOog = true
							oogPk = rv
							bestLag = sh
						}
					}
				}
				if hasOog {
					sidePk := 0.0
					inFarPk := -1.0
					for sh := -ws; sh <= ws; sh++ {
						rv := ccs[sh+ws]
						dBest := sh - bestLag
						if dBest < 0 {
							dBest = -dBest
						}
						ash := sh
						if ash < 0 {
							ash = -ash
						}
						if dBest >= 15 && rv > sidePk {
							sidePk = rv
						}
						if ash <= 12 && dBest >= 7 && rv > inFarPk {
							inFarPk = rv
						}
					}
					if oogPk >= 0.48 && oogPk >= inPk && oogPk > inFarPk+0.15 && oogPk > sidePk+0.14 {
						return true
					}
				}
			}
		}
	}
	return false
}

// MaxAllLagSlowCorr computes the all-lag max positive Pearson correlation of boxcar-smoothed
// boxcar-lagged differences. Tail-aligned across staggered joins; returns math.NaN() when
// boxTicks < 1, insufficient samples, or zero/sub-threshold variance on either series (Invariant #3).
// Used STRICTLY as a passive veto on Tier-A soft exoneration (NEVER confirms Shared -> exact Theorem 1 FWER preserved!).
func MaxAllLagSlowCorr(si, sj []float64, maxLagTicks, boxTicks int, minStd float64) float64 {
	if boxTicks < 1 {
		return math.NaN()
	}
	nO := len(si)
	if len(sj) < nO {
		nO = len(sj)
	}
	if nO < 200+2*boxTicks {
		return math.NaN()
	}
	offI := len(si) - nO
	offJ := len(sj) - nO
	ns := nO - boxTicks + 1
	sis := make([]float64, ns)
	sjs := make([]float64, ns)
	sumI, sumJ := 0.0, 0.0
	for i := 0; i < boxTicks; i++ {
		sumI += si[offI+i]
		sumJ += sj[offJ+i]
	}
	sis[0] = sumI / float64(boxTicks)
	sjs[0] = sumJ / float64(boxTicks)
	for i := 1; i < ns; i++ {
		sumI += si[offI+i+boxTicks-1] - si[offI+i-1]
		sumJ += sj[offJ+i+boxTicks-1] - sj[offJ+i-1]
		sis[i] = sumI / float64(boxTicks)
		sjs[i] = sumJ / float64(boxTicks)
	}
	lds := ns - boxTicks
	if lds < 120 {
		return math.NaN()
	}
	di := make([]float64, lds)
	dj := make([]float64, lds)
	for i := 0; i < lds; i++ {
		di[i] = sis[i+boxTicks] - sis[i]
		dj[i] = sjs[i+boxTicks] - sjs[i]
	}
	ws := maxLagTicks
	if ws < 12 {
		ws = 12
	}
	if lds/3 < ws {
		ws = lds / 3
	}
	cs := lds - 2*ws
	if cs < 80 {
		return math.NaN()
	}
	ma := 0.0
	for i := 0; i < cs; i++ {
		ma += di[ws+i]
	}
	ma /= float64(cs)
	a := make([]float64, cs)
	va := 0.0
	for i := 0; i < cs; i++ {
		a[i] = di[ws+i] - ma
		va += a[i] * a[i]
	}
	sa := math.Sqrt(va / float64(cs))
	if !(sa > minStd) {
		return math.NaN()
	}
	best := -1.0
	anyPowered := false
	for sh := -ws; sh <= ws; sh++ {
		b0 := ws + sh
		mb := 0.0
		for i := 0; i < cs; i++ {
			mb += dj[b0+i]
		}
		mb /= float64(cs)
		vb, dot := 0.0, 0.0
		for i := 0; i < cs; i++ {
			v := dj[b0+i] - mb
			vb += v * v
			dot += a[i] * v
		}
		sb := math.Sqrt(vb / float64(cs))
		if sb > minStd {
			anyPowered = true
			rv := dot / (float64(cs) * sa * sb)
			if rv > best {
				best = rv
			}
		}
	}
	if !anyPowered {
		return math.NaN()
	}
	return best
}

// Rfc8382Grouped implements the faithful RFC 8382 Sec 3.2-3.3 SBD baseline.
func Rfc8382Grouped(qi, qj []float64, dtMs float64) bool {
	if dtMs <= 0 {
		dtMs = 10.0
	}
	segLen := int(math.Round(350.0 / dtMs))
	if segLen < 1 {
		segLen = 1
	}
	minN := len(qi)
	if len(qj) < minN {
		minN = len(qj)
	}
	nSeg := minN / segLen
	if nSeg < 6 {
		return false
	}
	feats := func(q []float64) [3]float64 {
		et := make([]float64, nSeg)
		skSum, vaSum := 0.0, 0.0
		for m := 0; m < nSeg; m++ {
			sm := 0.0
			for k := 0; k < segLen; k++ {
				sm += q[m*segLen+k]
			}
			meanM := sm / float64(segLen)
			et[m] = meanM
			lt, gt := 0, 0
			mad := 0.0
			for k := 0; k < segLen; k++ {
				d := q[m*segLen+k] - meanM
				if d < 0.0 {
					lt++
				} else if d > 0.0 {
					gt++
				}
				mad += math.Abs(d)
			}
			skSum += float64(lt-gt) / float64(segLen)
			vaSum += mad / float64(segLen)
		}
		sk := skSum / float64(nSeg)
		va := vaSum / float64(nSeg)
		if va < 1e-6 {
			return [3]float64{0, 0, 0}
		}
		muE := 0.0
		for _, x := range et {
			muE += x
		}
		muE /= float64(nSeg)
		thr := 0.70 * va
		st, cr := 0, 0
		for _, x := range et {
			d := x - muE
			if d > thr {
				if st == -1 {
					cr++
				}
				st = 1
			} else if d < -thr {
				if st == 1 {
					cr++
				}
				st = -1
			}
		}
		return [3]float64{sk, va, float64(cr) / float64(nSeg)}
	}
	fi := feats(qi)
	fj := feats(qj)
	if math.Max(fi[1], fj[1]) < 0.05 {
		return false
	}
	if !(fi[0] < 0.10 && fj[0] < 0.10) {
		return false
	}
	return math.Abs(fi[0]-fj[0]) < 0.15 &&
		math.Abs(fi[1]-fj[1]) < 0.10*math.Max(fi[1], fj[1]) &&
		math.Abs(fi[2]-fj[2]) < 0.10
}
