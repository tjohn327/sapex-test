package v4core

import (
	"math"
	"math/bits"
)

// ---------------------------------------------------------------------------
// 3. Anytime-Valid Hybrid SBD (A1 Active W_16 + A2 Self-Power & Prime-Z_17 Passive)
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

// ComputeV4EValueShifted extends ComputeV4EValue with CE-1(b) shifted self-modulation nuisance projection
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
		return 1.0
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

	nuis := make([][]float64, 0, 3+len(nuisanceRows))
	nuis = append(nuis, ones, tObs)
	for _, nr := range nuisanceRows {
		nv := make([]float64, lObs)
		for i, k := range idx {
			nv[i] = float64(H[nr][k])
		}
		nuis = append(nuis, nv)
	}
	if selfRow >= 0 && lagHalfChips != 0 && len(nuis)+2 < lObs {
		dir := -1
		if lagHalfChips > 0 {
			dir = 1
		}
		hLen := len(H[selfRow])
		nvSh := make([]float64, lObs)
		for i, k := range idx {
			pos := k + dir
			if pos >= 0 && pos < hLen {
				nvSh[i] = float64(H[selfRow][pos])
			}
		}
		nuis = append(nuis, nvSh)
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
		return 1.0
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
	return eTotal * 0.5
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

// Steps returns the number of epochs ingested.
func (m *LagMixtureEProcess) Steps() uint64 {
	if len(m.procs) == 0 {
		return 0
	}
	return m.procs[0].Steps()
}

// Lags returns the blind lag grid.
func (m *LagMixtureEProcess) Lags() []int { return m.lags }

// PassiveEvalResult holds untapered prime-Z_17 passive shift-permutation e-values.
type PassiveEvalResult struct {
	EVals   []float64
	MaxCorr float64
	Valid   bool
}

// ComputeObsAcf1 computes lag-1 autocorrelation strictly over observed ticks (never forward-filled).
func ComputeObsAcf1(vals []float64, obsCov []uint8) float64 {
	sx, sy := 0.0, 0.0
	n := 0
	for i := 1; i < len(vals) && i < len(obsCov); i++ {
		if obsCov[i] != 0 && obsCov[i-1] != 0 {
			sx += vals[i-1]
			sy += vals[i]
			n++
		}
	}
	if n < 12 {
		return 0.0
	}
	mx := sx / float64(n)
	my := sy / float64(n)
	num, vx, vy := 0.0, 0.0, 0.0
	for i := 1; i < len(vals) && i < len(obsCov); i++ {
		if obsCov[i] != 0 && obsCov[i-1] != 0 {
			dx := vals[i-1] - mx
			dy := vals[i] - my
			num += dx * dy
			vx += dx * dx
			vy += dy * dy
		}
	}
	den := math.Sqrt(vx * vy)
	if den <= 1e-12 {
		return 0.0
	}
	return num / den
}

// PasSubgroupEValues computes exact untapered prime-Z_17 cyclic subgroup shift-permutation
// passive e-values with causal non-circular peak-to-sidelobe & far-lag periodic comb veto.
func PasSubgroupEValues(rng *SplitMix64, siRaw, sjRaw []float64, lags []int, usePsr bool) PassiveEvalResult {
	res := PassiveEvalResult{
		EVals: make([]float64, len(lags)),
	}
	for i := range res.EVals {
		res.EVals[i] = 1.0
	}
	const (
		kBlocks     = 17
		kDiffLag    = 4
		kHalfW      = 2
		kMinEffectR = 0.16
	)
	n := len(siRaw)
	if len(sjRaw) < n {
		n = len(sjRaw)
	}
	if n < kDiffLag+68 {
		return res
	}
	nUse := n
	if nUse > 256 {
		nUse = 256
	}
	off := n - nUse
	dn := nUse - kDiffLag
	stride := dn / kBlocks
	m := stride * kBlocks
	if m < 68 {
		return res
	}

	a := make([]float64, m)
	b := make([]float64, m)
	ma, mb := 0.0, 0.0
	for i := 0; i < m; i++ {
		a[i] = siRaw[off+i+kDiffLag] - siRaw[off+i]
		b[i] = sjRaw[off+i+kDiffLag] - sjRaw[off+i]
		ma += a[i]
		mb += b[i]
	}
	ma /= float64(m)
	mb /= float64(m)
	va, vb := 0.0, 0.0
	for i := 0; i < m; i++ {
		a[i] -= ma
		b[i] -= mb
		va += a[i] * a[i]
		vb += b[i] * b[i]
	}
	sa := math.Sqrt(va / float64(m))
	sb := math.Sqrt(vb / float64(m))
	if sa < 0.04 || sb < 0.04 {
		return res
	}

	cc := make([]float64, m)
	invDen := 1.0 / (float64(m) * sa * sb)
	for lag := 0; lag < m; lag++ {
		s := 0.0
		for i := 0; i < m; i++ {
			j := i + lag
			if j >= m {
				j -= m
			}
			s += a[i] * b[j]
		}
		cc[lag] = s * invDen
	}

	wNc := 0
	var ccNc []float64
	if usePsr && dn >= 100 {
		wNc = dn / 3
		if wNc > 48 {
			wNc = 48
		}
		core := dn - 2*wNc
		if core >= 40 {
			anc := make([]float64, core)
			mac := 0.0
			for i := 0; i < core; i++ {
				anc[i] = siRaw[off+wNc+i+kDiffLag] - siRaw[off+wNc+i]
				mac += anc[i]
			}
			mac /= float64(core)
			vac := 0.0
			for i := 0; i < core; i++ {
				anc[i] -= mac
				vac += anc[i] * anc[i]
			}
			sac := math.Sqrt(vac / float64(core))
			if sac > 0.04 {
				ccNc = make([]float64, 2*wNc+1)
				for sh := -wNc; sh <= wNc; sh++ {
					b0 := wNc + sh
					mbc := 0.0
					for i := 0; i < core; i++ {
						mbc += sjRaw[off+b0+i+kDiffLag] - sjRaw[off+b0+i]
					}
					mbc /= float64(core)
					vbc, dot := 0.0, 0.0
					for i := 0; i < core; i++ {
						v := (sjRaw[off+b0+i+kDiffLag] - sjRaw[off+b0+i]) - mbc
						vbc += v * v
						dot += anc[i] * v
					}
					sbc := math.Sqrt(vbc / float64(core))
					if sbc > 0.04 {
						ccNc[sh+wNc] = dot / (float64(core) * sac * sbc)
					}
				}
			}
		}
	}

	farPeriodicVeto := false
	if usePsr && n >= kDiffLag+120 {
		df := n - kDiffLag
		wFar := df / 3
		if wFar > 140 {
			wFar = 140
		}
		coreF := df - 2*wFar
		if coreF >= 40 {
			aic := make([]float64, coreF)
			ajc := make([]float64, coreF)
			mai, maj := 0.0, 0.0
			for i := 0; i < coreF; i++ {
				aic[i] = siRaw[wFar+i+kDiffLag] - siRaw[wFar+i]
				ajc[i] = sjRaw[wFar+i+kDiffLag] - sjRaw[wFar+i]
				mai += aic[i]
				maj += ajc[i]
			}
			mai /= float64(coreF)
			maj /= float64(coreF)
			vai, vaj := 0.0, 0.0
			for i := 0; i < coreF; i++ {
				aic[i] -= mai
				ajc[i] -= maj
				vai += aic[i] * aic[i]
				vaj += ajc[i] * ajc[i]
			}
			sai := math.Sqrt(vai / float64(coreF))
			saj := math.Sqrt(vaj / float64(coreF))
			if sai > 0.04 && saj > 0.04 {
				acAt := func(s, ac []float64, sc float64, lag int) float64 {
					b0 := wFar + lag
					mm := 0.0
					for i := 0; i < coreF; i++ {
						mm += s[b0+i+kDiffLag] - s[b0+i]
					}
					mm /= float64(coreF)
					vv, dd := 0.0, 0.0
					for i := 0; i < coreF; i++ {
						v := (s[b0+i+kDiffLag] - s[b0+i]) - mm
						vv += v * v
						dd += ac[i] * v
					}
					sd := math.Sqrt(vv / float64(coreF))
					if sd > 0.04 {
						return dd / (float64(coreF) * sc * sd)
					}
					return 0.0
				}
				commonPeriod := false
				for p := 24; p <= wFar; p += 2 {
					if acAt(siRaw, aic, sai, p) >= 0.28 {
						loQ := p - 4
						if loQ < 24 {
							loQ = 24
						}
						hiQ := p + 4
						if hiQ > wFar {
							hiQ = wFar
						}
						for q := loQ; q <= hiQ; q += 2 {
							if acAt(sjRaw, ajc, saj, q) >= 0.28 {
								commonPeriod = true
								break
							}
						}
						if commonPeriod {
							break
						}
					}
				}
				if commonPeriod {
					cPk, fPk := -1.0, 0.0
					for sh := -wFar; sh <= wFar; sh += 2 {
						ash := sh
						if ash < 0 {
							ash = -ash
						}
						if ash > 12 && ash < 20 {
							continue
						}
						b0 := wFar + sh
						mm := 0.0
						for i := 0; i < coreF; i++ {
							mm += sjRaw[b0+i+kDiffLag] - sjRaw[b0+i]
						}
						mm /= float64(coreF)
						vv, dd := 0.0, 0.0
						for i := 0; i < coreF; i++ {
							v := (sjRaw[b0+i+kDiffLag] - sjRaw[b0+i]) - mm
							vv += v * v
							dd += aic[i] * v
						}
						sd := math.Sqrt(vv / float64(coreF))
						rv := 0.0
						if sd > 0.04 {
							rv = dd / (float64(coreF) * sai * sd)
						}
						if ash <= 12 {
							if rv > cPk {
								cPk = rv
							}
						} else if rv > fPk {
							fPk = rv
						}
					}
					zC := math.Atanh(clampFloat(cPk, -0.999, 0.999))
					zF := math.Atanh(clampFloat(fPk, 0.0, 0.999))
					// Invariant #3: strong common-period oscillation (fPk >= 0.30) is fundamentally
					// confounded for passive observational SBD -> abstain cleanly and defer to Active Lock-In!
					if fPk >= 0.25 && (fPk >= 0.30 || (zC-zF) < 0.35) {
						farPeriodicVeto = true
					}
				}
			}
		}
	}

	res.Valid = true
	for li, sh := range lags {
		var vals [kBlocks]float64
		for k := 0; k < kBlocks; k++ {
			c := ((k*stride+sh)%m + m) % m
			mx := -2.0
			for d := -kHalfW; d <= kHalfW; d++ {
				ii := ((c+d)%m + m) % m
				if cc[ii] > mx {
					mx = cc[ii]
				}
			}
			vals[k] = mx
		}
		tObs := vals[0]
		if tObs > res.MaxCorr {
			res.MaxCorr = tObs
		}
		greater, ties := 0, 0
		for k := 1; k < kBlocks; k++ {
			if vals[k] > tObs {
				greater++
			} else if vals[k] == tObs {
				ties++
			}
		}
		tieOff := 0
		if ties > 0 {
			tieOff = int(rng.Bounded(uint64(ties + 1)))
		}
		rank := 1 + greater + tieOff
		w := 0.5
		if rank == 1 {
			w = 7.0
		} else if rank == 2 {
			w = 2.0
		} else if rank == 3 {
			w = 1.0
		}

		isUnique := !farPeriodicVeto
		if isUnique && usePsr && len(ccNc) > 0 {
			c0 := wNc + sh
			lo := c0 - kHalfW
			if lo < 0 {
				lo = 0
			}
			hi := c0 + kHalfW
			if hi >= len(ccNc) {
				hi = len(ccNc) - 1
			}
			tNc := -2.0
			for i := lo; i <= hi; i++ {
				if ccNc[i] > tNc {
					tNc = ccNc[i]
				}
			}
			maxSide := 0.0
			for i := 0; i < len(ccNc); i++ {
				diff := i - c0
				if diff < 0 {
					diff = -diff
				}
				if diff >= 15 && ccNc[i] > maxSide {
					maxSide = ccNc[i]
				}
			}
			if tNc < kMinEffectR || tNc < math.Max(1.10*maxSide, maxSide+0.05) {
				isUnique = false
			}
		}
		if tObs < kMinEffectR || !isUnique {
			if w > 0.80 {
				w = 0.80
			}
		}
		res.EVals[li] = w
	}
	return res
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
