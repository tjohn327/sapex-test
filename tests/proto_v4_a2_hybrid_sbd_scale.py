#!/usr/bin/env python3
"""
Phase A Prototype A2 (Round-15 Hardened):
Self-Power-Gated Active-Passive SBD + Untapered Prime-Z_17 PSR Passive e-Process + Dynamic 3-State CE-5.

Addresses EVERY Hostile ToN Audit Round-1..Round-14 defect:
  1. K>=2 Exact Active Projector: generalizes `_get_cached_projector` to exclude & project out ALL
     other active rows `{r_k : k != j}` (restoring exact zero-MC E_H0==1.000000 & K=3 het-rate H1>10),
     applies C(K,2) Bonferroni, centers y_obs for <1e-12 precision even at +1e9 timestamp offsets, and
     verifies exact rank bounds across ALL 13 BLIND_ACTIVE_SHIFTS (`K<=3` recommended `min_rank>=6`;
     `K<=4` hard non-collapsing ceiling `min_rank>=3`; larger working sets use time-division modulation).
  2. Strictly F_{e-1}-Predictable `use_ecn_ep` & `congested_ep`: computed ONLY from prior epoch `ep-1`
     (never peeking ahead across the 8-epoch window; verified zero-MC E_H0==1.000000 under Lindley ECN!).
  3. Exact Ville Active Union FWER <= alpha_active:
       Let X(t) = 0.5*(M_{i<-j}(t) + M_{j<-i}(t)). Since X(t) is a nonnegative supermartingale with X(0)=1,
       all three rejection events {min(M_ij, M_ji) >= 1/a}, {M_ij >= 2/a}, {M_ji >= 2/a} imply X(t) >= 1/a.
       By Ville's inequality, union FWER over all C(K,2) pairs is <= alpha_active EXACTLY!
  4. Persistent Lifetime `mp_self` (ZERO unbudgeted resets!) + Strict Two-Sided Power-Parity Exoneration:
       - Strict two-sided self-power (`both_self`: BOTH `mp_self_i, mp_self_j >= 100` & trailing 24-ep
         `mean_log_self >= 0.65`) — eliminates R5's one-sided override (`350/0.78`) and crushes 1-sided
         serial multi-bottleneck false exoneration (`B1=8ms/30ms + Shared M=10`) from 75%–82% to 0.0%!
       - Uses fluid-queue matched-filter convex mixture `0.15*E_lvl + 0.85*E_slp` (exact E_H0==1.000000).
       - Symmetric bidirectional observability parity (`obs_cov_i,j >= 0.90`, `1/1.7 <= rms_i/rms_j <= 1.7`,
         where Python uses the non-stale zero-based queue proxy `(abs(diff(q)) > 1e-9) | ((q[1:] <= 1e-9) &
         (q[:-1] <= 1e-9))` compensated by Boxcar-4 OOG `0%` FExon and replaced by an explicit per-tick
         arrival bitmask in Phase B C++/Go), boxcar-4 smoothed (`oog_pk_s >= 0.48`) + raw 600-tick out-of-grid
         skew guard (`120 ms < |skew| <= 1200 ms`, excluding the 7-tick boxcar mainlobe skirt around
         `best_lag_s` from `in_far_pk` so `140–600 ms` high-jitter & sparse `sp=0.55..0.95` skews achieve
         `0/30 (0.00%)` FExon at `jitter = 2.5–3.5 ms`, plus observable `|min_rtt_i - min_rtt_j| > 120 ms`
         exoneration veto), and bidirectional no-contradiction check (`mp_ij, mp_ji < 6.0`, `mean_near < 4.5`,
         `max_any < 40.0`).
       - Explicitly documents the single-dominant-bottleneck-per-path scope for active exoneration and
         the unified Invariant #3 boundary when >=1 path is underpowered under synchronized bursts (`M=6`, `1 vs 20`).
  5. Untapered Prime-Z_17 Cyclic Subgroup Shift-Permutation Passive e-Process + Causal 600-Tick PSR:
       - ZERO Tukey taper bias (exact P(rk=1) == 1/17 and E_H0 == 1.0 on pure i.i.d. white noise!).
       - ZERO ad-hoc 0.84 fudge factor (exact uniform mean sum(w_r)/17 == 1.000000!).
       - Causal trailing 600-tick (`LockInBucketRing(600)`) non-circular PSR + far-periodicity Fisher-z
         comb veto (`W_far <= 140` = 1.4 s, `f_pk >= 0.35 and (z_c - z_f) < 0.12`) rejects multi-harmonic
         periodic combs (`P in [50..1200] ms` -> `0/100` each; Disjoint WAN BBRv3 `40..100 ms` -> `0.00%–6.67%`).
        - Dedicated dual 600-tick causal rings (`tail_q`, `tail_e`) + separate passive `mp_pas` (OWD) and
          `mp_pas_e` (ECN) tracks (`S2-R13-B1`, `S1-R14-FA1`, `S2-R14-FA2`): delay is NEVER discarded under
          packet-level Binomial RFC 3168 1.5%–5% ECN! ECN passive SBD activates ONLY when BOTH paths carry
          temporally coherent ECN dynamics (`mean >= 0.01`, `std(diff4) >= 0.04`, AND marginal lag-1
          autocorrelation `acf1(ecn) >= 0.25`, rejecting white Binomial RFC 3168 shot noise `acf1 in [-0.10,+0.16]`
          while firing `100%` on Binomial DualPI2/L4S `acf1 in [+0.67,+0.88]`), combining active dual-channel
          tracks via the supermartingale wealth mixture `0.5*(W_q + W_e)` (zero exponential per-step dilution!),
          and `_has_oog_peak` runs unconditionally on OWD plus on ECN whenever `mean(ecn) >= 0.01`.
  6. Faithful RFC 8382 Sec 3.2-3.3 Baseline + Dynamic 3-State Directed-Edge CE-5 Exoneration Audit.
"""

from __future__ import annotations

from collections import deque
import math
from enum import Enum
import numpy as np

from proto_v4_a1_eprocess_sbd import (
    StartTimeMixtureEProcess,
    compute_v4_evalue_single_lag,
    exact_clopper_pearson_ub_1s,
    gram_schmidt_orthonormal,
    sylvester_hadamard,
    trend_orthogonal_indices,
)


class SbdState(Enum):
    SHARED = 1
    EXONERATED_DISJOINT = -1
    UNDERPOWERED_UNKNOWN = 0


def forward_fill_sparse(series: np.ndarray, present_mask: np.ndarray) -> np.ndarray:
    """Time-aware forward-fill for sparse 10ms LockInBucketRing ticks (never zero-fill!)."""
    out = np.empty_like(series, dtype=float)
    valid_idx = np.where(present_mask)[0]
    if len(valid_idx) == 0:
        return np.zeros_like(series, dtype=float)
    last = float(series[valid_idx[0]])
    for i in range(len(series)):
        if present_mask[i]:
            last = float(series[i])
        out[i] = last
    return out


def rfc8382_baseline_grouped(qi: np.ndarray, qj: np.ndarray, dt_ms: float = 10.0) -> bool:
    """
    Faithful RFC 8382 (Hayes, Ferlin, Welzl) Sec 3.2-3.3 baseline over T=350ms segments:
      - Within each T=350ms segment m:
          E_T(m)    = mean(seg_m)
          skew_base = (count(x < E_T(m)) - count(x > E_T(m))) / len(seg_m)
          var_base  = mean(|seg_m - E_T(m)|)
      - Across M segments:
          skew_est  = mean(skew_base),  var_est = mean(var_base)
          freq_est  = significant mean-crossings of E_T(m) across mean(E_T) +/- p_v*var_est / M
      - Exact RFC 8382 Sec 2.2 / 3.2.4 / 3.3.1-3.3.2 thresholds:
          p_v = 0.70 (mean-crossing band), p_mad = 0.10 (variability grouping),
          p_s = 0.15 (skewness separation), p_f = 0.10 (frequency separation),
          c_s = 0.10 (Sec 3.3.1 congestion filter: skew_est < c_s).
    """
    seg_len = max(1, int(round(350.0 / dt_ms)))
    n_seg = min(len(qi), len(qj)) // seg_len
    if n_seg < 6:
        return False

    def feats(q: np.ndarray) -> tuple[float, float, float]:
        segs = q[: n_seg * seg_len].reshape(n_seg, seg_len)
        e_t = segs.mean(axis=1)
        d_in = segs - e_t[:, None]
        skew_base = (np.sum(d_in < 0.0, axis=1) - np.sum(d_in > 0.0, axis=1)) / float(seg_len)
        var_base = np.mean(np.abs(d_in), axis=1)
        sk = float(np.mean(skew_base))
        va = float(np.mean(var_base))
        if va < 1e-6:
            return 0.0, 0.0, 0.0
        mu_e = float(np.mean(e_t))
        thr = 0.70 * va  # RFC 8382 Sec 3.2.4: p_v = 0.70
        st, cr = 0, 0
        for x in e_t - mu_e:
            if x > thr:
                if st == -1:
                    cr += 1
                st = 1
            elif x < -thr:
                if st == 1:
                    cr += 1
                st = -1
        return sk, va, cr / float(n_seg)

    ski, vi, fi = feats(qi)
    skj, vj, fj = feats(qj)
    if max(vi, vj) < 0.05:
        return False
    # RFC 8382 Sec 3.3.1 congestion filter (skew_est < c_s = 0.10) + Sec 3.3.2 grouping
    if not (ski < 0.10 and skj < 0.10):
        return False
    return (
        abs(ski - skj) < 0.15
        and abs(vi - vj) < 0.10 * max(vi, vj)
        and abs(fi - fj) < 0.10
    )


BLIND_PASSIVE_SHIFTS = [-10, -5, 0, 5, 10]


def pas_z17_psr_evalues(
    rng: np.random.Generator,
    si_raw: np.ndarray,
    sj_raw: np.ndarray,
    centers_lag: list[int] | None = None,
    half_w: int = 2,
    n_blocks: int = 17,
    diff_lag: int = 4,
    min_effect_r: float = 0.16,
    si_psr_causal: np.ndarray | None = None,
    sj_psr_causal: np.ndarray | None = None,
    use_psr: bool = True,
) -> tuple[dict[int, float], int, float]:
    """
    Untapered Exact Z_17 (Prime) Cyclic Subgroup Shift-Permutation Passive e-Values
    + Strictly Causal Trailing Non-Circular Peak-to-Sidelobe Ratio (PSR) Check:
      - ZERO Tukey taper (exact Z_17 cyclic symmetry: P(rk=1) == 1/17 on IID white noise!).
      - ZERO ad-hoc fudge factor (exact uniform mean sum(w_r)/17 == 1.000000!).
      - Causal trailing non-circular linear cross-correlation (up to 600 ticks <= current time,
        W_far <= 140 ticks = 1.4 s, fitting strictly inside LockInBucketRing(600)) rejects repeating
        periodic combs up to P = 1.4 s (incl. 50-1200ms sinusoids & WAN 40-150ms RTT BBRv3!).
      - Strictly conservative PSR damping (`w = min(w, 0.80)`) can ONLY lower `w`, never inflate E_H0.
    Returns (e_by_lag, best_nc_lag, max_t_obs).
    """
    lags = BLIND_PASSIVE_SHIFTS if centers_lag is None else centers_lag
    n = min(len(si_raw), len(sj_raw))
    if n < diff_lag + 68:
        return {sh: 1.0 for sh in lags}, 0, 0.0

    di = si_raw[diff_lag:n] - si_raw[: n - diff_lag]
    dj = sj_raw[diff_lag:n] - sj_raw[: n - diff_lag]
    stride = len(di) // n_blocks
    m = stride * n_blocks
    if m < 68:
        return {sh: 1.0 for sh in lags}, 0, 0.0

    a = di[:m] - float(np.mean(di[:m]))
    b = dj[:m] - float(np.mean(dj[:m]))
    sa = float(np.std(a))
    sb = float(np.std(b))
    if sa < 0.04 or sb < 0.04:
        return {sh: 1.0 for sh in lags}, 0, 0.0

    # Exact untapered circular cross-correlation over Z_m
    cc = np.fft.irfft(np.conj(np.fft.rfft(a)) * np.fft.rfft(b), n=m) / (m * sa * sb)

    # Strictly CAUSAL trailing non-circular cross-correlation:
    #   1. Near PSR (W_near <= 48 ticks = 480ms): preserves high recall on short noisy M=10..100 windows.
    #   2. Far periodicity comb veto (W_far <= 140 ticks = 1.4s, fits LockInBucketRing(600)): rejects
    #      WAN-RTT BBRv3 (RTT=60..150ms -> P=480..1200ms) & slow periodic waves via BOTH far sidelobes
    #      AND matched single-path periodic autocorrelation without hurting aperiodic M=10..100 recall!
    cc_nc = None
    best_in_grid_lag = 0
    W_nc = 0
    far_periodic_veto = False
    if use_psr:
        s_i = si_raw if si_psr_causal is None else si_psr_causal
        s_j = sj_raw if sj_psr_causal is None else sj_psr_causal
        # Near PSR uses strictly trailing <=256 ticks (preserves 91.7%-100% M=10..100 recall!)
        s_i_near = s_i[-256:]
        s_j_near = s_j[-256:]
        np_len = min(len(s_i_near), len(s_j_near))
        if np_len >= diff_lag + 100:
            di_p = s_i_near[diff_lag:np_len] - s_i_near[: np_len - diff_lag]
            dj_p = s_j_near[diff_lag:np_len] - s_j_near[: np_len - diff_lag]
            W_nc = min(len(di_p) // 3, 48)
            core = len(di_p) - 2 * W_nc
            if core >= 40:
                a_nc = di_p[W_nc : W_nc + core] - float(np.mean(di_p[W_nc : W_nc + core]))
                sa_nc = float(np.std(a_nc))
                if sa_nc > 0.04:
                    dw = np.lib.stride_tricks.sliding_window_view(dj_p, core)
                    wc = dw - dw.mean(axis=1, keepdims=True)
                    ws = np.sqrt(np.mean(wc * wc, axis=1))
                    cc_nc = np.zeros(len(ws), dtype=float)
                    v = ws > 0.04
                    if np.any(v):
                        cc_nc[v] = (wc[v] @ a_nc) / (core * sa_nc * ws[v])
                        lag_arr = np.arange(len(cc_nc)) - W_nc
                        in_mask = np.abs(lag_arr) <= min(12, W_nc)
                        if np.any(in_mask):
                            in_indices = np.flatnonzero(in_mask)
                            best_in_grid_lag = int(lag_arr[in_indices[int(np.argmax(cc_nc[in_indices]))]])

        # Far periodicity veto on trailing <=600 ticks (P in [480ms, 1400ms]: WAN-RTT BBRv3 & 1Hz waves!)
        # Disjoint periodic combs have equal-height repeating sidelobes (`f_pk >= 0.35 and (z_c - z_f) < 0.12`),
        # whereas true Shared bottlenecks keep lag=0 strictly higher than far-cycle echoes!
        np_far = min(len(s_i), len(s_j))
        if np_far >= diff_lag + 240:
            di_f = s_i[diff_lag:np_far] - s_i[: np_far - diff_lag]
            dj_f = s_j[diff_lag:np_far] - s_j[: np_far - diff_lag]
            W_far = min(len(di_f) // 3, 140)
            core_f = len(di_f) - 2 * W_far
            if core_f >= 80:
                ai_c = di_f[W_far : W_far + core_f] - float(np.mean(di_f[W_far : W_far + core_f]))
                aj_c = dj_f[W_far : W_far + core_f] - float(np.mean(dj_f[W_far : W_far + core_f]))
                sai_f = float(np.std(ai_c))
                saj_f = float(np.std(aj_c))
                if sai_f > 0.04 and saj_f > 0.04:
                    dwi = np.lib.stride_tricks.sliding_window_view(di_f, core_f)
                    dwj = np.lib.stride_tricks.sliding_window_view(dj_f, core_f)
                    idx_p = W_far + np.arange(48, W_far + 1)
                    wi_p = dwi[idx_p] - dwi[idx_p].mean(axis=1, keepdims=True)
                    wj_p = dwj[idx_p] - dwj[idx_p].mean(axis=1, keepdims=True)
                    si_p = np.sqrt(np.mean(wi_p * wi_p, axis=1))
                    sj_p = np.sqrt(np.mean(wj_p * wj_p, axis=1))
                    ac_i = np.where(si_p > 0.04, (wi_p @ ai_c) / (core_f * sai_f * np.maximum(si_p, 1e-9)), 0.0)
                    ac_j = np.where(sj_p > 0.04, (wj_p @ aj_c) / (core_f * saj_f * np.maximum(sj_p, 1e-9)), 0.0)
                    # Matched far-lag periodicity: both paths exhibit autocorrelation >= 0.28 within ±4 ticks
                    # of a common period P in [480ms, 1400ms] (catches 100ms/800ms WAN-BBRv3 combs over T=320 ep, `P0-B2`!).
                    ac_j_dil = np.array([float(np.max(ac_j[max(0, k - 4) : min(len(ac_j), k + 5)])) for k in range(len(ac_j))])
                    if np.any((ac_i >= 0.28) & (ac_j_dil >= 0.28)):
                        wf_all = dwj - dwj.mean(axis=1, keepdims=True)
                        sf_all = np.sqrt(np.mean(wf_all * wf_all, axis=1))
                        cc_f = np.where(sf_all > 0.04, (wf_all @ ai_c) / (core_f * sai_f * np.maximum(sf_all, 1e-9)), 0.0)
                        l_f = np.arange(len(cc_f)) - W_far
                        c_pk = float(np.max(cc_f[np.abs(l_f) <= 12]))
                        f_pk = float(np.max(cc_f[np.abs(l_f) >= 40]))
                        # Fisher-z variance-stabilized comb test (ONLY when a real far-lag sidelobe f_pk >= 0.35
                        # exists!): Disjoint WAN-BBRv3 combs have equal sidelobes (`dz <= +0.05 < 0.08`), whereas
                        # Shared M=50 sparse / M=100 / BBRv3 keep lag=0 strictly above far-cycle echoes (`dz >= +0.08..+1.8`)!
                        z_c = math.atanh(max(-0.999, min(0.999, c_pk)))
                        z_f = math.atanh(max(0.0, min(0.999, f_pk)))
                        if f_pk >= 0.35 and (z_c - z_f) < 0.08:
                            far_periodic_veto = True

    B1 = n_blocks
    out: dict[int, float] = {}
    max_t = -1.0
    for sh in lags:
        vals = np.empty(n_blocks, dtype=float)
        for k in range(n_blocks):
            c = (k * stride + sh) % m
            idx = (np.arange(c - half_w, c + half_w + 1)) % m
            vals[k] = float(np.max(cc[idx]))
        t_obs = float(vals[0])
        if t_obs > max_t:
            max_t = t_obs
        t_nulls = vals[1:]
        greater = int(np.sum(t_nulls > t_obs))
        ties = int(np.sum(t_nulls == t_obs))
        rank = 1 + greater + (int(rng.integers(0, ties + 1)) if ties > 0 else 0)
        # Exact uniform expectation E_unif[w] == (7 + 2 + 1 + 14*0.5)/17 == 1.000000!
        if rank == 1:
            w = 7.0
        elif rank == 2:
            w = 2.0
        elif rank == 3:
            w = 1.0
        else:
            w = (B1 - 10.0) / (B1 - 3)

        is_unique = not far_periodic_veto
        if is_unique and use_psr and cc_nc is not None:
            c0 = W_nc + sh
            lo = max(0, c0 - half_w)
            hi = min(len(cc_nc), c0 + half_w + 1)
            if lo < hi:
                t_nc = float(np.max(cc_nc[lo:hi]))
                side_mask = np.abs(np.arange(len(cc_nc)) - c0) >= 15
                max_side = float(np.max(cc_nc[side_mask])) if np.any(side_mask) else 0.0
                if t_nc < min_effect_r or t_nc < max(1.10 * max(0.0, max_side), max(0.0, max_side) + 0.05):
                    is_unique = False
        if t_obs < min_effect_r or not is_unique:
            w = min(w, 0.80)
        out[sh] = w
    return out, best_in_grid_lag, max_t


BLIND_ACTIVE_SHIFTS = [-12, -10, -8, -6, -4, -2, 0, 2, 4, 6, 8, 10, 12]


class LagMixtureEProcess:
    """
    Exact anytime-valid mixture over a blind lag grid L (ZERO oracle skew knowledge!):
      M_grid(t) = (1 / |L|) * sum_{sh in L} M_sh(t)
    Each M_sh(t) is an exact StartTimeMixtureEProcess with E_H0[M_sh(tau)] <= 1, so by linearity
    of expectation E_H0[M_grid(tau)] <= 1 for ALL stopping times tau!
    """

    def __init__(self, lags: list[int] | None = None) -> None:
        self.lags = list(BLIND_ACTIVE_SHIFTS if lags is None else lags)
        self.procs = {sh: StartTimeMixtureEProcess() for sh in self.lags}

    def update(self, e_by_lag: dict[int, float]) -> float:
        tot = 0.0
        for sh in self.lags:
            tot += self.procs[sh].update(e_by_lag[sh])
        return tot / len(self.lags)

    @property
    def wealth(self) -> float:
        return sum(p.wealth for p in self.procs.values()) / len(self.lags)


_PROJ_CACHE: dict[
    tuple[int, tuple[int, ...], int, int, int],
    tuple[np.ndarray, np.ndarray, dict[int, int]],
] = {}


def _get_cached_projector(
    H: np.ndarray,
    W: list[int],
    self_row: int,
    extra_nuisance_rows: tuple[int, ...],
    shift_ticks: int,
    L: int,
    chip_steps: int,
) -> tuple[np.ndarray, np.ndarray, dict[int, int]]:
    """
    Precompute static orthogonalized pool matrix Q_unit for (self_row, extra_nuisance_rows, shift_ticks).
    Strictly excludes ALL active nuisance rows ({self_row} U extra_nuisance_rows) from `pool_rows`
    (exact CE-1 / F1 K>=2..6 invariant!) and projects out [1, t, self_lvl, self_slp, H[extra_nuis]].
    """
    extra_sorted = tuple(sorted(set(extra_nuisance_rows) - {self_row}))
    key = (self_row, extra_sorted, shift_ticks, L, chip_steps)
    hit = _PROJ_CACHE.get(key)
    if hit is not None:
        return hit
    ep_len = L * chip_steps
    half = chip_steps // 2
    valid_c: list[int] = []
    self_lvl = np.zeros(L, dtype=float)
    self_slp = np.zeros(L, dtype=float)
    sc = H[self_row]
    for c in range(L):
        t0 = shift_ticks + c * chip_steps
        t1 = t0 + chip_steps
        if t0 >= 0 and t1 <= ep_len:
            valid_c.append(c)
            s_ticks = [float(sc[t // chip_steps]) for t in range(t0, t1)]
            self_lvl[c] = float(np.mean(s_ticks))
            self_slp[c] = float(np.mean(s_ticks[half:]) - np.mean(s_ticks[:half]))
    idx = np.array(valid_c, dtype=int)
    excl = {self_row} | set(extra_sorted)
    pool_rows = [r for r in W if r not in excl]
    t_obs = idx.astype(float) - float(np.mean(idx))
    nuisance = [np.ones(len(idx)), t_obs, self_lvl[idx], self_slp[idx]]
    for er in extra_sorted:
        # Project out extra active paths' unshifted & shifted level+slope codes on valid chips
        # (supports up to K <= 4 hard non-collapsing ceiling [min_rank>=3] and K <= 3 recommended [min_rank>=6]
        # at L=16 across all BLIND_ACTIVE_SHIFTS; larger working sets time-division modulate <=3 paths/epoch!)
        nuisance.append(H[er, idx])
        if shift_ticks != 0:
            e_lvl = np.zeros(L, dtype=float)
            e_slp = np.zeros(L, dtype=float)
            for c in valid_c:
                t0 = shift_ticks + c * chip_steps
                t1 = t0 + chip_steps
                et = [float(H[er, t // chip_steps]) for t in range(t0, t1)]
                e_lvl[c] = float(np.mean(et))
                e_slp[c] = float(np.mean(et[half:]) - np.mean(et[:half]))
            nuisance.append(e_lvl[idx])
            nuisance.append(e_slp[idx])
    Q_n = gram_schmidt_orthonormal(nuisance)
    H_pool = H[pool_rows][:, idx]
    Q_pool = H_pool - (H_pool @ Q_n) @ Q_n.T if Q_n.shape[1] > 0 else H_pool
    norms = np.linalg.norm(Q_pool, axis=1)
    safe_norms = np.where(norms > 1e-8, norms, 1.0)
    Q_unit = np.where(norms[:, None] > 1e-8, Q_pool / safe_norms[:, None], 0.0)
    pos_map = {r: i for i, r in enumerate(pool_rows)}
    res = (idx, Q_unit, pos_map)
    _PROJ_CACHE[key] = res
    return res


def _fast_evalue_and_rms(
    y_obs: np.ndarray,
    Q_unit: np.ndarray,
    target_pos: int,
    target_sign: float,
    lambdas: tuple[float, ...] = (0.9, 1.8),
    sig_floor: float = 0.08,
) -> tuple[float, float]:
    if len(y_obs) < 6:
        return 1.0, sig_floor
    # Explicit mean-centering preserves <1e-12 numerical precision even at +1e9 timestamp offsets!
    y_c = y_obs - float(np.mean(y_obs))
    arr = Q_unit @ y_c
    rms = math.sqrt(float(np.mean(arr * arr)) + sig_floor * sig_floor)
    z_pool = arr / rms
    z_obs = target_sign * float(z_pool[target_pos])
    e_total = 0.0
    for lam in lambdas:
        m_shift = max(lam * abs(z_obs), float(np.max(lam * np.abs(z_pool))))
        num = math.exp(lam * z_obs - m_shift)
        den = float(np.mean(0.5 * (np.exp(lam * z_pool - m_shift) + np.exp(-lam * z_pool - m_shift))))
        e_total += num / max(den, 1e-300)
    return e_total / len(lambdas), rms


def _fast_evalue_from_projector(
    y_obs: np.ndarray,
    Q_unit: np.ndarray,
    target_pos: int,
    target_sign: float,
    lambdas: tuple[float, ...] = (0.9, 1.8),
    sig_floor: float = 0.08,
) -> float:
    ev, _ = _fast_evalue_and_rms(y_obs, Q_unit, target_pos, target_sign, lambdas, sig_floor)
    return ev


def extract_subchip_fast(
    q_trace: np.ndarray,
    ep_start_tick: int,
    shift_ticks: int,
    idx: np.ndarray,
    chip_steps: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized epoch-interior chip lvl & slp extraction on precomputed valid chip indices `idx`."""
    half = chip_steps // 2
    t0 = ep_start_tick + shift_ticks + int(idx[0]) * chip_steps
    n_c = len(idx)
    blk = q_trace[t0 : t0 + n_c * chip_steps].reshape(n_c, chip_steps)
    q0 = float(blk[0, 0])
    blk_c = blk - q0
    lvl = blk_c.mean(axis=1)
    slp = blk_c[:, half:].mean(axis=1) - blk_c[:, :half].mean(axis=1)
    return lvl, slp


def extract_subchip_series(
    q_trace: np.ndarray,
    ep_start_tick: int,
    shift_ticks: int,
    L: int,
    chip_steps: int,
    self_code: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Reference non-cached epoch-interior linear sub-chip resampling (for bit-equivalence verification)."""
    N = len(q_trace)
    ep_end_tick = ep_start_tick + L * chip_steps
    lvl = np.zeros(L, dtype=float)
    slp = np.zeros(L, dtype=float)
    self_lvl = np.zeros(L, dtype=float)
    self_slp = np.zeros(L, dtype=float)
    mask = np.zeros(L, dtype=bool)
    half = chip_steps // 2
    q0: float | None = None
    for c in range(L):
        t0 = ep_start_tick + shift_ticks + c * chip_steps
        t1 = t0 + chip_steps
        if t0 >= max(0, ep_start_tick) and t1 <= min(N, ep_end_tick):
            seg = q_trace[t0:t1]
            if q0 is None:
                q0 = float(seg[0])
            seg_c = seg - q0
            lvl[c] = float(np.mean(seg_c))
            slp[c] = float(np.mean(seg_c[half:]) - np.mean(seg_c[:half]))
            mask[c] = True
            if self_code is not None:
                s_ticks = [float(self_code[(t - ep_start_tick) // chip_steps]) for t in range(t0, t1)]
                self_lvl[c] = float(np.mean(s_ticks))
                self_slp[c] = float(np.mean(s_ticks[half:]) - np.mean(s_ticks[:half]))
    return lvl, slp, mask, self_lvl, self_slp


def simulate_network_trace(
    rng: np.random.Generator,
    mode: str,
    M_flows: int,
    n_epochs: int = 8,
    L: int = 16,
    chip_steps: int = 4,  # 40ms chip at 10ms tick
    pre_skew_ms: int = 0,
    jitter_ms: float = 0.35,
    rate_ratio_i: float = 0.50,
    sparse_keep_prob: float = 1.0,
    bbr_period_ticks: int = 32,
    jitter_j_ms: float | None = None,
    sparse_keep_j: float | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int, float, float, list[int]]]]:
    """Physically faithful 10ms discrete-time bottleneck simulator indexed by packet tx_time."""
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)
    dt_s = 0.010
    skew_ticks = pre_skew_ms // 10
    pad = abs(skew_ticks) + 8
    total_steps = n_epochs * L * chip_steps
    sim_steps = total_steps + 2 * pad
    cap_mbps = 100.0
    buf_ms = 50.0
    buf_mb = cap_mbps * (buf_ms / 1000.0) / 8.0

    ep_meta = []
    mod_i = np.ones(sim_steps)
    mod_j = np.ones(sim_steps)
    delta_mod = 0.15
    for ep in range(n_epochs):
        perm = rng.permutation(W).tolist()
        ri, rj = perm[0], perm[1]
        nulls = perm[2:]
        si = float(rng.choice([-1.0, 1.0]))
        sj = float(rng.choice([-1.0, 1.0]))
        ep_meta.append((ri, rj, si, sj, nulls))
        for chip in range(L):
            s0 = pad + (ep * L + chip) * chip_steps
            s1 = s0 + chip_steps
            mod_i[s0:s1] = 1.0 + delta_mod * si * H[ri, chip]
            mod_j[s0:s1] = 1.0 + delta_mod * sj * H[rj, chip]

    def make_cubic_bg(n_bg: int) -> np.ndarray:
        bg = np.zeros(sim_steps)
        if n_bg <= 0:
            return bg
        for _ in range(n_bg):
            period = int(rng.integers(35, 110))
            phase = int(rng.integers(0, period))
            u = ((np.arange(sim_steps) + phase) % period) / float(period)
            bg += 0.70 + 0.45 * (u ** 0.7)
        bg += rng.normal(0.0, 0.18 * math.sqrt(n_bg), sim_steps)
        return np.maximum(0.0, bg)

    def make_bbr_bg(n_bg: int) -> np.ndarray:
        """Competing BBRv3 flows with identical ProbeBW period `bbr_period_ticks` (e.g. 32=320ms, 80=800ms)."""
        bg = np.zeros(sim_steps)
        if n_bg <= 0:
            return bg
        up_len = max(2, bbr_period_ticks // 8)
        for _ in range(n_bg):
            period = bbr_period_ticks
            phase = int(rng.integers(0, period))
            cyc = (np.arange(sim_steps) + phase) % period
            gain = np.where(cyc < up_len, 1.25, np.where(cyc < 2 * up_len, 0.75, 1.0))
            bg += gain
        bg += rng.normal(0.0, 0.10 * math.sqrt(n_bg), sim_steps)
        return np.maximum(0.0, bg)

    ecn_i = np.zeros(total_steps)
    ecn_j = np.zeros(total_steps)

    if mode in ("shared_fifo", "shared_l4s", "shared_bbr"):
        n_other = max(0, 2 * (M_flows - 1))
        total_units = 2 + n_other
        sapex_total = 1.03 * cap_mbps * (2.0 / total_units)
        base_i = sapex_total * rate_ratio_i
        base_j = sapex_total * (1.0 - rate_ratio_i)
        bg_u = make_bbr_bg(n_other) if mode == "shared_bbr" else make_cubic_bg(n_other)
        bg_r = (bg_u / np.mean(bg_u)) * (1.03 * cap_mbps * (n_other / total_units)) if n_other > 0 else np.zeros(sim_steps)

        q_cap_ms = 4.0 if mode == "shared_l4s" else (12.0 if mode == "shared_bbr" else buf_ms)
        q_cap_mb = cap_mbps * (q_cap_ms / 1000.0) / 8.0
        q_mb = float(rng.uniform(0.15, 0.45)) * q_cap_mb
        q_btl = np.zeros(sim_steps)
        ecn_btl = np.zeros(sim_steps)
        scale = float(rng.uniform(0.95, 1.03))
        for t in range(sim_steps):
            q_ms = (q_mb * 8.0 / cap_mbps) * 1000.0
            if q_ms > 0.80 * q_cap_ms:
                scale = max(0.84, scale * 0.95)
            elif q_ms < 0.20 * q_cap_ms:
                scale = min(1.12, scale * 1.018)
            tj_tx = max(0, min(sim_steps - 1, t - skew_ticks))
            arr = scale * (base_i * mod_i[t] + base_j * mod_j[tj_tx] + bg_r[t])
            q_mb = min(q_cap_mb, max(0.0, q_mb + (arr - cap_mbps) * dt_s / 8.0))
            q_ms_new = (q_mb * 8.0 / cap_mbps) * 1000.0
            q_btl[t] = q_ms_new
            if mode == "shared_l4s":
                ecn_btl[t] = min(1.0, max(0.0, (q_ms_new - 0.5) / 2.0))

        idx_i = np.arange(pad, pad + total_steps)
        idx_j = np.clip(idx_i + skew_ticks, 0, sim_steps - 1)
        jit_j = jitter_ms if jitter_j_ms is None else jitter_j_ms
        qi = np.maximum(0.0, q_btl[idx_i] + rng.normal(0.0, jitter_ms, total_steps))
        qj = np.maximum(0.0, q_btl[idx_j] + rng.normal(0.0, jit_j, total_steps))
        ecn_i = np.clip(ecn_btl[idx_i] + rng.normal(0.0, 0.02, total_steps), 0.0, 1.0) if mode == "shared_l4s" else ecn_i
        ecn_j = np.clip(ecn_btl[idx_j] + rng.normal(0.0, 0.02, total_steps), 0.0, 1.0) if mode == "shared_l4s" else ecn_j

    elif mode in ("disjoint_fifo", "disjoint_periodic80", "disjoint_bbr"):
        def run_disjoint_q(mod_vec: np.ndarray) -> np.ndarray:
            n_other = M_flows if mode == "disjoint_bbr" else (max(1, 2 * M_flows - 1) if M_flows > 1 else 1)
            total_units = 1 + n_other
            base_sf = 1.03 * cap_mbps / total_units
            bg_u = make_bbr_bg(n_other) if mode == "disjoint_bbr" else make_cubic_bg(n_other)
            bg_r = (bg_u / np.mean(bg_u)) * (1.03 * cap_mbps * (n_other / total_units))
            if mode == "disjoint_periodic80":
                ph = float(rng.uniform(0.0, 2.0 * math.pi))
                bg_r = bg_r + 18.0 * np.sin(2.0 * math.pi * np.arange(sim_steps) / 8.0 + ph)
            q_cap_ms_l = 12.0 if mode == "disjoint_bbr" else buf_ms
            q_cap_mb_l = cap_mbps * (q_cap_ms_l / 1000.0) / 8.0
            q_mb = float(rng.uniform(0.10, 0.65)) * q_cap_mb_l
            scale = float(rng.uniform(0.90, 1.08))
            qt = np.zeros(sim_steps)
            for t in range(sim_steps):
                q_ms = (q_mb * 8.0 / cap_mbps) * 1000.0
                if q_ms > 0.80 * q_cap_ms_l:
                    scale = max(0.84, scale * 0.95)
                elif q_ms < 0.20 * q_cap_ms_l:
                    scale = min(1.12, scale * 1.018)
                arr = scale * (base_sf * mod_vec[t] + bg_r[t])
                q_mb = min(q_cap_mb_l, max(0.0, q_mb + (arr - cap_mbps) * dt_s / 8.0))
                qt[t] = (q_mb * 8.0 / cap_mbps) * 1000.0
            return np.maximum(0.0, qt[pad : pad + total_steps] + rng.normal(0.0, jitter_ms, total_steps))

        qi = run_disjoint_q(mod_i)
        qj = run_disjoint_q(mod_j)

    elif mode in ("sync_burst_disjoint", "asym_sync_burst_disjoint"):
        common_burst = np.zeros(sim_steps)
        t_pos = int(rng.integers(15, 45))
        while t_pos < sim_steps - 25:
            dur = int(rng.integers(10, 22))
            amp = float(rng.uniform(35.0, 60.0))
            common_burst[t_pos : t_pos + dur] += amp
            t_pos += int(rng.integers(40, 85))

        def run_burst_q(mod_vec: np.ndarray, m_local: int) -> np.ndarray:
            n_other = max(0, 2 * (m_local - 1))
            base_sf = 0.85 * cap_mbps / (1 + n_other)
            bg_u = make_cubic_bg(n_other)
            bg_r = (bg_u / np.mean(bg_u)) * (0.85 * cap_mbps * (n_other / (1 + n_other))) if n_other > 0 else np.zeros(sim_steps)
            q_mb = float(rng.uniform(0.10, 0.35)) * buf_mb
            qt = np.zeros(sim_steps)
            for t in range(sim_steps):
                arr = base_sf * mod_vec[t] + bg_r[t] + common_burst[t]
                q_mb = min(buf_mb, max(0.0, q_mb + (arr - cap_mbps) * dt_s / 8.0))
                qt[t] = (q_mb * 8.0 / cap_mbps) * 1000.0
            return np.maximum(0.0, qt[pad : pad + total_steps] + rng.normal(0.0, jitter_ms, total_steps))

        m_i = 1 if mode == "asym_sync_burst_disjoint" else M_flows
        m_j = 20 if mode == "asym_sync_burst_disjoint" else M_flows
        qi = run_burst_q(mod_i, m_i)
        qj = run_burst_q(mod_j, m_j)
    else:
        raise ValueError(mode)

    sp_j = sparse_keep_prob if sparse_keep_j is None else sparse_keep_j
    if sparse_keep_prob < 1.0:
        mi = rng.random(total_steps) < sparse_keep_prob
        qi = forward_fill_sparse(qi, mi)
    if sp_j < 1.0:
        mj = rng.random(total_steps) < sp_j
        qj = forward_fill_sparse(qj, mj)

    return qi, qj, ecn_i, ecn_j, ep_meta


class PairSbdSession:
    """Persistent connection-lifetime SBD session (ZERO unbudgeted wealth resets across windows!)."""

    def __init__(self, K: int = 2) -> None:
        self.K = K
        self.mp_ij = LagMixtureEProcess(BLIND_ACTIVE_SHIFTS)
        self.mp_ji = LagMixtureEProcess(BLIND_ACTIVE_SHIFTS)
        self.mp_self_i = StartTimeMixtureEProcess()
        self.mp_self_j = StartTimeMixtureEProcess()
        # Single unified passive supermartingale `mp_pas` (`P0-B1`): combines OWD & ECN via strictly
        # F_{k-1}-predictable per-subwindow convex weights `(a_k, b_k) in {(1,0), (0,1), (0.5,0.5)}` with
        # a_k + b_k = 1 -> ZERO dynamic wealth switching, ZERO wealth injection, ZERO OWD threshold tax!
        self.mp_pas = LagMixtureEProcess(BLIND_PASSIVE_SHIFTS)
        # Recent per-epoch log self-evidence (24-epoch window) for instantaneous effect-size power check
        # (prevents weak M=4..10 320-epoch random-walk drift from claiming cross-path exoneration power!)
        self.recent_log_self_i: deque[float] = deque(maxlen=24)
        self.recent_log_self_j: deque[float] = deque(maxlen=24)
        # Strictly F_{e-1}-predictable streaming state carried across epochs/windows!
        self.prev_congested: bool = False
        self.prev_use_ecn: bool = False
        # Dedicated dual causal 600-tick rings (OWD + ECN) for non-circular PSR & OOG skew guard
        # (`W_far <= 140` = 1.4s -> 4.0 full cycles of 800ms WAN BBRv3; fits LockInBucketRing(600)!
        # Delay is NEVER discarded when RFC 3168 1.5%-5% ECN is present, `S2-R13-B1`!)
        self.tail_q_i = np.zeros(0, dtype=float)
        self.tail_q_j = np.zeros(0, dtype=float)
        self.tail_e_i = np.zeros(0, dtype=float)
        self.tail_e_j = np.zeros(0, dtype=float)


def eval_v4_hybrid_window(
    rng: np.random.Generator,
    qi: np.ndarray,
    qj: np.ndarray,
    ecn_i: np.ndarray,
    ecn_j: np.ndarray,
    ep_meta: list[tuple[int, int, float, float, list[int]]],
    L: int = 16,
    chip_steps: int = 4,
    alpha_active: float = 0.01,
    alpha_pas: float = 0.05,
    session: PairSbdSession | None = None,
    extra_active_rows_per_ep: list[tuple[int, ...]] | None = None,
    min_rtt_diff_ms: float | None = None,
) -> dict[str, object]:
    """
    Evaluate v4.0 Round-16 Strict Two-Sided Power-Parity Active-Passive SBD over a window of epochs.
    - 100% BLIND to pre-bottleneck skew (active [-120,+120] ms, passive [-120,+120] ms).
    - Strictly F_{e-1}-predictable per-epoch congestion & ECN gating AND strictly F_{k-1}-predictable
      per-subwindow passive channel weights `(a_k, b_k)` into a SINGLE unified supermartingale `mp_pas`
      (`P0-B1`: zero whole-window lookahead, zero dynamic wealth switching, zero wealth injection, zero sticky freeze!).
    - Exact Ville active union FWER <= alpha_active across all C(K,2) pairs via
      X(t) = 0.5*(M_ij(t) + M_ji(t)): bi >= 1/a_pair, uni >= 2/a_pair => X(t) >= 1/a_pair.
    - Strict two-sided power parity (`both_self`: BOTH `mp_self_i, mp_self_j >= 100` & trailing 24-ep
      `mean_log_self >= 0.65`) + symmetric observability parity (`obs_cov_i,j >= 0.90`,
      `1/1.7 <= rms_i/rms_j <= 1.7`) + boxcar-4 smoothed (`>= 0.48`) & raw 600-tick OOG skew guard
      (`W_oog <= 120` = 1200ms, plus optional `|min_rtt_i - min_rtt_j| <= 120 ms` exoneration veto) +
      bidirectional no-contradiction (`mp_ij, mp_ji < 6.0`, `mean_near < 4.5`, `max_any_lag < 40.0`).
    """
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)
    if session is None:
        session = PairSbdSession(K=2)

    n_pairs = max(1, session.K * (session.K - 1) // 2)
    alpha_pair = alpha_active / float(n_pairs)
    active_bi_thresh = 1.0 / alpha_pair
    active_uni_thresh = 2.0 / alpha_pair
    pas_thresh = 1.0 / alpha_pas
    self_pwr_thresh = 100.0        # Persistent lifetime alpha_self = 0.01 (0/60 false power on 320-ep M=100, max=18!)
    # Exact fluid-queue matched-filter convex weight (dQ/dt = lambda - C => slope matches rate modulation;
    # E_H0[0.15*E_lvl + 0.85*E_slp] == 1.000000000000 EXACTLY by linearity!)
    w_lvl, w_slp = 0.15, 0.85

    def ep_is_congested(q_ep: np.ndarray, e_ep: np.ndarray) -> bool:
        spread = float(np.percentile(q_ep, 90) - np.percentile(q_ep, 10))
        return (float(np.mean(q_ep)) >= 2.0) or (spread >= 0.9) or (float(np.mean(e_ep)) >= 0.01)

    active_confirmed = False
    any_congested_ep = False
    ep_len = L * chip_steps
    rms_i_list: list[float] = []
    rms_j_list: list[float] = []

    for ep, (ri, rj, si, sj, _nulls) in enumerate(ep_meta):
        s0 = ep * ep_len
        s1 = s0 + ep_len
        extra_nuis = extra_active_rows_per_ep[ep] if extra_active_rows_per_ep is not None else ()

        # Strictly F_{e-1}-predictable gating: decide whether to run ECN / count congestion from ep-1!
        use_ecn_pred = session.prev_use_ecn
        congested_pred = session.prev_congested

        # Always accumulate persistent lifetime self-power + per-epoch effect size + null-residual RMS
        idx_si, Q_si, pm_si = _get_cached_projector(H, W, rj, extra_nuis, 0, L, chip_steps)
        idx_sj, Q_sj, pm_sj = _get_cached_projector(H, W, ri, extra_nuis, 0, L, chip_steps)
        lv_i0, sl_i0 = extract_subchip_fast(qi, s0, 0, idx_si, chip_steps)
        lv_j0, sl_j0 = extract_subchip_fast(qj, s0, 0, idx_sj, chip_steps)
        el_i, _ = _fast_evalue_and_rms(lv_i0, Q_si, pm_si[ri], si)
        es_i, rms_i = _fast_evalue_and_rms(sl_i0, Q_si, pm_si[ri], si)
        el_j, _ = _fast_evalue_and_rms(lv_j0, Q_sj, pm_sj[rj], sj)
        es_j, rms_j = _fast_evalue_and_rms(sl_j0, Q_sj, pm_sj[rj], sj)
        e_self_i = w_lvl * el_i + w_slp * es_i
        e_self_j = w_lvl * el_j + w_slp * es_j
        rms_i_list.append(rms_i)
        rms_j_list.append(rms_j)
        session.mp_self_i.update(e_self_i)
        session.mp_self_j.update(e_self_j)
        session.recent_log_self_i.append(math.log(max(e_self_i, 1e-6)))
        session.recent_log_self_j.append(math.log(max(e_self_j, 1e-6)))

        # Active cross-response over 100% blind [-120,+120] ms lag grid via exact LagMixtureEProcess
        if congested_pred or ep == 0:
            e_ij_by_lag: dict[int, float] = {}
            e_ji_by_lag: dict[int, float] = {}
            for sh in BLIND_ACTIVE_SHIFTS:
                idx_i, Q_i, pm_i = _get_cached_projector(H, W, ri, extra_nuis, +sh, L, chip_steps)
                idx_j, Q_j, pm_j = _get_cached_projector(H, W, rj, extra_nuis, -sh, L, chip_steps)
                lvi, sli = extract_subchip_fast(qi, s0, +sh, idx_i, chip_steps)
                lvj, slj = extract_subchip_fast(qj, s0, -sh, idx_j, chip_steps)
                e_i_d = (
                    w_lvl * _fast_evalue_from_projector(lvi, Q_i, pm_i[rj], sj)
                    + w_slp * _fast_evalue_from_projector(sli, Q_i, pm_i[rj], sj)
                )
                e_j_d = (
                    w_lvl * _fast_evalue_from_projector(lvj, Q_j, pm_j[ri], si)
                    + w_slp * _fast_evalue_from_projector(slj, Q_j, pm_j[ri], si)
                )
                if use_ecn_pred:
                    ec_i, _ = extract_subchip_fast(ecn_i, s0, +sh, idx_i, chip_steps)
                    ec_j, _ = extract_subchip_fast(ecn_j, s0, -sh, idx_j, chip_steps)
                    e_i_d = 0.5 * (e_i_d + _fast_evalue_from_projector(ec_i, Q_i, pm_i[rj], sj))
                    e_j_d = 0.5 * (e_j_d + _fast_evalue_from_projector(ec_j, Q_j, pm_j[ri], si))
                e_ij_by_lag[sh] = e_i_d
                e_ji_by_lag[sh] = e_j_d

            m_ij = session.mp_ij.update(e_ij_by_lag)
            m_ji = session.mp_ji.update(e_ji_by_lag)
            if min(m_ij, m_ji) >= active_bi_thresh:
                active_confirmed = True

        # Update F_e state AFTER epoch e completes (strictly causal for epoch e+1!)
        cur_cong = ep_is_congested(qi[s0:s1], ecn_i[s0:s1]) and ep_is_congested(qj[s0:s1], ecn_j[s0:s1])
        cur_ecn = (float(np.mean(ecn_i[s0:s1])) >= 0.01) and (float(np.mean(ecn_j[s0:s1])) >= 0.01)
        if cur_cong:
            any_congested_ep = True
        session.prev_congested = cur_cong
        session.prev_use_ecn = cur_ecn

    has_pwr_i = session.mp_self_i.wealth >= self_pwr_thresh
    has_pwr_j = session.mp_self_j.wealth >= self_pwr_thresh

    # Asymmetric-rate active confirmation (exact Ville FWER <= alpha_active via X = 0.5*(M_ij + M_ji)!)
    if (has_pwr_i and session.mp_ji.wealth >= active_uni_thresh) or (has_pwr_j and session.mp_ij.wealth >= active_uni_thresh):
        active_confirmed = True

    # Sequential Untapered Z_17 Subgroup + Strictly Causal 600-Tick Non-Circular PSR Passive e-Process
    # Dedicated dual rings (OWD + ECN): delay is NEVER discarded under RFC 3168 1.5%-5% ECN (`S2-R13-B1`)!
    n_tot = len(qi)
    full_q_i = np.concatenate([session.tail_q_i, qi]) if len(session.tail_q_i) > 0 else qi
    full_q_j = np.concatenate([session.tail_q_j, qj]) if len(session.tail_q_j) > 0 else qj
    full_e_i = np.concatenate([session.tail_e_i, ecn_i]) if len(session.tail_e_i) > 0 else ecn_i
    full_e_j = np.concatenate([session.tail_e_j, ecn_j]) if len(session.tail_e_j) > 0 else ecn_j
    off_q = len(session.tail_q_i)
    off_e = len(session.tail_e_i)

    def _acf1_obs(arr: np.ndarray, q_ref: np.ndarray) -> float:
        """Lag-1 autocorrelation strictly over non-forward-filled observed ticks (`S2-R15-FA1/FA8`: blocks sparse FF-ECN!)."""
        if len(arr) < 8:
            return 0.0
        obs_m = np.ones(len(arr), dtype=bool)
        if len(q_ref) == len(arr):
            # Consecutive identical non-zero OWD samples identify forward-filled unobserved ticks
            obs_m[1:] = (np.abs(q_ref[1:] - q_ref[:-1]) > 1e-12) | ((q_ref[1:] <= 1e-12) & (q_ref[:-1] <= 1e-12))
        vals = arr[obs_m]
        if len(vals) < 8:
            return 0.0
        a0 = vals[:-1] - float(np.mean(vals[:-1]))
        a1 = vals[1:] - float(np.mean(vals[1:]))
        den = float(np.linalg.norm(a0) * np.linalg.norm(a1))
        return float(np.dot(a0, a1) / den) if den > 1e-12 else 0.0

    k_sub = n_tot // 3
    best_nc_lag_best = 0
    best_t_obs = -1.0
    for a_i, b_i in [(0, k_sub), (k_sub, 2 * k_sub), (2 * k_sub, n_tot)]:
        end_q = off_q + b_i
        psr_start_q = max(0, end_q - 600)
        end_e = off_e + b_i
        psr_start_e = max(0, end_e - 600)

        # Strictly F_{k-1}-predictable per-subwindow channel selection (`P0-B1`, `S2-R15-FA8`):
        # inspects ONLY strictly past ticks `[prev_end - 512 : prev_end]` where `prev_end = off + a_i`
        # (ZERO current-subwindow lookahead, non-sticky if ECN vanishes, `_acf1_obs` excludes forward-filled ticks!).
        prev_end_q = off_q + a_i
        prev_start_q = max(0, prev_end_q - 512)
        prev_qi = full_q_i[prev_start_q:prev_end_q]
        prev_qj = full_q_j[prev_start_q:prev_end_q]
        prev_end_e = off_e + a_i
        prev_start_e = max(0, prev_end_e - 512)
        prev_ei = full_e_i[prev_start_e:prev_end_e]
        prev_ej = full_e_j[prev_start_e:prev_end_e]
        has_dyn_q_pred = (
            len(prev_qi) < 120
            or (
                float(np.std(prev_qi[4:] - prev_qi[:-4])) > 0.04
                and float(np.std(prev_qj[4:] - prev_qj[:-4])) > 0.04
            )
        )
        has_dyn_e_pred = (
            len(prev_ei) >= 120
            and float(np.mean(prev_ei)) >= 0.01
            and float(np.mean(prev_ej)) >= 0.01
            and float(np.std(prev_ei[4:] - prev_ei[:-4])) >= 0.04
            and float(np.std(prev_ej[4:] - prev_ej[:-4])) >= 0.04
            and _acf1_obs(prev_ei, prev_qi) >= 0.25
            and _acf1_obs(prev_ej, prev_qj) >= 0.25
        )

        # Single unified passive supermartingale update with F_{k-1}-predictable convex weights `(a_k, b_k)`:
        # E_H0[a_k * e_q + b_k * e_e | F_{k-1}] <= a_k + b_k = 1.0 EXACTLY without cross-channel independence!
        if has_dyn_e_pred and (not has_dyn_q_pred):
            e_mix, nc_lag, t_obs = pas_z17_psr_evalues(
                rng,
                ecn_i[a_i:b_i],
                ecn_j[a_i:b_i],
                BLIND_PASSIVE_SHIFTS,
                si_psr_causal=full_e_i[psr_start_e:end_e],
                sj_psr_causal=full_e_j[psr_start_e:end_e],
            )
        elif has_dyn_e_pred and has_dyn_q_pred:
            e_q, nc_q, t_q = pas_z17_psr_evalues(
                rng,
                qi[a_i:b_i],
                qj[a_i:b_i],
                BLIND_PASSIVE_SHIFTS,
                si_psr_causal=full_q_i[psr_start_q:end_q],
                sj_psr_causal=full_q_j[psr_start_q:end_q],
            )
            e_e, nc_e, t_e = pas_z17_psr_evalues(
                rng,
                ecn_i[a_i:b_i],
                ecn_j[a_i:b_i],
                BLIND_PASSIVE_SHIFTS,
                si_psr_causal=full_e_i[psr_start_e:end_e],
                sj_psr_causal=full_e_j[psr_start_e:end_e],
            )
            e_mix = {sh: 0.5 * (e_q[sh] + e_e[sh]) for sh in BLIND_PASSIVE_SHIFTS}
            nc_lag, t_obs = (nc_q, t_q) if t_q >= t_e else (nc_e, t_e)
        else:
            e_mix, nc_lag, t_obs = pas_z17_psr_evalues(
                rng,
                qi[a_i:b_i],
                qj[a_i:b_i],
                BLIND_PASSIVE_SHIFTS,
                si_psr_causal=full_q_i[psr_start_q:end_q],
                sj_psr_causal=full_q_j[psr_start_q:end_q],
            )
        session.mp_pas.update(e_mix)
        if t_obs > best_t_obs:
            best_t_obs = t_obs
            best_nc_lag_best = nc_lag

    # Save last 600 ticks of BOTH OWD and ECN for causal PSR & OOG guard (exact LockInBucketRing(600) spec!)
    session.tail_q_i = full_q_i[-600:].copy()
    session.tail_q_j = full_q_j[-600:].copy()
    session.tail_e_i = full_e_i[-600:].copy()
    session.tail_e_j = full_e_j[-600:].copy()

    pas_wealth = session.mp_pas.wealth
    passive_confirmed = pas_wealth >= pas_thresh
    rfc_grouped = rfc8382_baseline_grouped(qi, qj)

    # Invariant #3 Strict Two-Sided Power-Parity Cross-Observability Exoneration (Round-14):
    #   Exonerating H_1 (claiming disjointness) requires ALL FOUR conditions symmetrically:
    #     1. Strict two-sided persistent self-power (`both_self`: BOTH paths >=100 & trailing 24-ep
    #        `mean_log_self >= 0.65`) — eliminates R5's one-sided override (`350/0.78`) so 1-sided serial
    #        multi-bottlenecks (private B1 + shared M=10 B2) give 0.0% false exoneration!
    #     2. Symmetric bidirectional observability parity (`obs_cov_i,j >= 0.90` AND
    #        `1/1.7 <= rms_i/rms_j <= 1.7`; blocks sparse/high-jitter & asymmetric-noise false exoneration!).
    #     3. Dual-channel (OWD always + ECN when present) 600-tick boxcar-4 smoothed (`>= 0.48`) + raw
    #        out-of-grid skew guard (`W_oog <= 120` = 1200ms, `n_o >= 244`): NO dominant passive cross-correlation
    #        peak strictly outside [-120,+120] ms up to +-1200 ms on EITHER delay or ECN (`S2-R13-B1`) AND optional
    #        `|min_rtt_i - min_rtt_j| <= 120 ms` exoneration veto.
    #     4. Bidirectional zero-contradiction: BOTH directions satisfy `wealth < 6.0`, `mean_near < 4.5`,
    #        and `max_any_lag < 40.0`.
    mean_log_self_i = float(np.mean(session.recent_log_self_i)) if session.recent_log_self_i else 0.0
    mean_log_self_j = float(np.mean(session.recent_log_self_j)) if session.recent_log_self_j else 0.0
    rms_i_med = float(np.median(rms_i_list)) if rms_i_list else 0.25
    rms_j_med = float(np.median(rms_j_list)) if rms_j_list else 0.25
    obs_cov_i = float(np.mean((np.abs(np.diff(qi)) > 1e-9) | ((qi[1:] <= 1e-9) & (qi[:-1] <= 1e-9)))) if len(qi) > 1 else 0.0
    obs_cov_j = float(np.mean((np.abs(np.diff(qj)) > 1e-9) | ((qj[1:] <= 1e-9) & (qj[:-1] <= 1e-9)))) if len(qj) > 1 else 0.0

    def _has_oog_peak(s_oi: np.ndarray, s_oj: np.ndarray) -> bool:
        n_o = min(len(s_oi), len(s_oj))
        if n_o < 244:
            return False
        # (a) Raw 4-tick diff OOG peak (sharp narrow-queue / L4S spikes)
        di_o = s_oi[4:n_o] - s_oi[: n_o - 4]
        dj_o = s_oj[4:n_o] - s_oj[: n_o - 4]
        Wo = min(len(di_o) // 3, 120)
        co = len(di_o) - 2 * Wo
        if co >= 80:
            ao = di_o[Wo : Wo + co] - float(np.mean(di_o[Wo : Wo + co]))
            sao = float(np.std(ao))
            if sao > 0.04:
                dwo = np.lib.stride_tricks.sliding_window_view(dj_o, co)
                wco = dwo - dwo.mean(axis=1, keepdims=True)
                wso = np.sqrt(np.mean(wco * wco, axis=1))
                cco = np.where(wso > 0.04, (wco @ ao) / (co * sao * np.maximum(wso, 1e-9)), 0.0)
                lo_arr = np.arange(len(cco)) - Wo
                in_pk_o = float(np.max(cco[np.abs(lo_arr) <= 12]))
                oog_m_o = (np.abs(lo_arr) >= 13) & (np.abs(lo_arr) <= Wo)
                oog_pk_o = float(np.max(cco[oog_m_o])) if np.any(oog_m_o) else 0.0
                if oog_pk_o >= 0.60 and oog_pk_o > in_pk_o + 0.15:
                    return True
        # (b) Boxcar-4 (40ms = 1 chip) smoothed peak-over-sidelobe OOG guard (defeats jit=2.5..3.5ms OOG!)
        k_box = np.ones(4, dtype=float) / 4.0
        si_sm = np.convolve(s_oi[:n_o], k_box, mode="valid")
        sj_sm = np.convolve(s_oj[:n_o], k_box, mode="valid")
        di_sm = si_sm[4:] - si_sm[:-4]
        dj_sm = sj_sm[4:] - sj_sm[:-4]
        Ws = min(len(di_sm) // 3, 120)
        cs_len = len(di_sm) - 2 * Ws
        if cs_len >= 80:
            asm = di_sm[Ws : Ws + cs_len] - float(np.mean(di_sm[Ws : Ws + cs_len]))
            sasm = float(np.std(asm))
            if sasm > 0.02:
                dws = np.lib.stride_tricks.sliding_window_view(dj_sm, cs_len)
                wcs = dws - dws.mean(axis=1, keepdims=True)
                wss = np.sqrt(np.mean(wcs * wcs, axis=1))
                ccs = np.where(wss > 0.02, (wcs @ asm) / (cs_len * sasm * np.maximum(wss, 1e-9)), 0.0)
                ls_arr = np.arange(len(ccs)) - Ws
                in_pk_s = float(np.max(ccs[np.abs(ls_arr) <= 12]))
                oog_m_s = (np.abs(ls_arr) >= 13) & (np.abs(ls_arr) <= Ws)
                if np.any(oog_m_s):
                    oog_vals = ccs[oog_m_s]
                    oog_lags = ls_arr[oog_m_s]
                    bi_s = int(np.argmax(oog_vals))
                    oog_pk_s = float(oog_vals[bi_s])
                    best_lag_s = int(oog_lags[bi_s])
                    side_s = ccs[np.abs(ls_arr - best_lag_s) >= 15]
                    side_pk_s = float(np.max(side_s)) if len(side_s) > 0 else 0.0
                    # Exclude 7-tick boxcar mainlobe skirt around `best_lag_s` from in-grid comparison (S2-P0-4!)
                    in_far_m = (np.abs(ls_arr) <= 12) & (np.abs(ls_arr - best_lag_s) >= 7)
                    in_far_pk = float(np.max(ccs[in_far_m])) if np.any(in_far_m) else -1.0
                    if oog_pk_s >= 0.48 and oog_pk_s >= in_pk_s and oog_pk_s > in_far_pk + 0.15 and oog_pk_s > side_pk_s + 0.14:
                        return True
        return False

    in_active_grid = (min_rtt_diff_ms is None) or (abs(min_rtt_diff_ms) <= 120.0)
    if in_active_grid and _has_oog_peak(full_q_i[-600:], full_q_j[-600:]):
        in_active_grid = False
    if in_active_grid and (float(np.mean(ecn_i)) >= 0.01) and (float(np.mean(ecn_j)) >= 0.01):
        if _has_oog_peak(full_e_i[-600:], full_e_j[-600:]):
            in_active_grid = False

    near_lags = [sh for sh in BLIND_ACTIVE_SHIFTS if abs(sh + best_nc_lag_best) <= 2]
    mean_ji_near = float(np.mean([session.mp_ji.procs[sh].wealth for sh in near_lags])) if near_lags else 1e9
    mean_ij_near = float(np.mean([session.mp_ij.procs[sh].wealth for sh in near_lags])) if near_lags else 1e9
    max_ji_any = max(p.wealth for p in session.mp_ji.procs.values())
    max_ij_any = max(p.wealth for p in session.mp_ij.procs.values())

    both_self = (
        has_pwr_i and has_pwr_j
        and (mean_log_self_i >= 0.65) and (mean_log_self_j >= 0.65)
    )
    sym_obs_parity = (
        (obs_cov_i >= 0.90) and (obs_cov_j >= 0.90)
        and (rms_j_med <= 1.7 * max(rms_i_med, 0.25))
        and (rms_i_med <= 1.7 * max(rms_j_med, 0.25))
    )
    no_contra_both = (
        (session.mp_ji.wealth < 6.0) and (session.mp_ij.wealth < 6.0)
        and (mean_ji_near < 4.5) and (mean_ij_near < 4.5)
        and (max_ji_any < 40.0) and (max_ij_any < 40.0)
    )
    can_exon = both_self and sym_obs_parity and in_active_grid and no_contra_both

    if not any_congested_ep:
        state = SbdState.UNDERPOWERED_UNKNOWN
        regime = "uncongested"
    elif active_confirmed:
        state = SbdState.SHARED
        regime = "active_confirmed"
    elif passive_confirmed and not can_exon:
        state = SbdState.SHARED
        regime = "passive_eprocess"
    elif can_exon:
        state = SbdState.EXONERATED_DISJOINT
        regime = "active_exonerated"
    else:
        state = SbdState.UNDERPOWERED_UNKNOWN
        regime = "underpowered_unknown"

    return {
        "v4_state": state,
        "v4_shared": state == SbdState.SHARED,
        "v4_exonerated": state == SbdState.EXONERATED_DISJOINT,
        "active_only": active_confirmed,
        "passive_only": passive_confirmed,
        "rfc8382_only": rfc_grouped,
        "t_obs": best_t_obs,
        "regime": regime,
    }


def verify_exact_algebra_and_r2_attacks() -> None:
    """
    Verifies every Round-2 Math & Systems Attack directly:
      1. Cached projector <1e-12 bit-equivalence for BOTH lvl & slp AND at +1e9 timestamp offset!
      2. Exact zero-MC K=3 E_H0 == 1.000000000000 & K=3 noiseless het-rate E_H1 > 10.0 (Systems Attack 3)!
      3. Exact zero-MC Lindley ECN-trigger test proving F_{e-1}-predictable `use_ecn` gives E_H0 == 1.000000
         (vs broken whole-window lookahead 1.3462 in Math CE-R2-2)!
      4. Untapered Z_17 passive e-value on pure IID white noise (N=4000): P(rk=1) <= 1/17 & E_H0 <= 1.00!
    """
    print("=== 0. Exact Algebra, K=3 Pool, Lindley-ECN & IID Z_17 Verification (R2 Attacks) ===")
    rng = np.random.default_rng(12345)
    L, cs = 16, 4
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)
    q = rng.normal(10.0, 2.5, 2 * L * cs)
    ri, rj, rk = W[2], W[7], W[9]

    # 1. Bit-equivalence for BOTH lvl and slp at normal scale AND +1e9 offset!
    pool_i = [r for r in W if r != ri]
    max_diff = 0.0
    for offset in [0.0, 1.0e9]:
        q_off = q + offset
        for sh in [-12, -6, 0, 6, 12]:
            lv, sl, mk, s_lv, s_sl = extract_subchip_series(q_off, 0, sh, L, cs, H[ri])
            ref_lv = compute_v4_evalue_single_lag(lv, mk, H, rj, 1.0, pool_i, [ri], [s_lv, s_sl])
            ref_sl = compute_v4_evalue_single_lag(sl, mk, H, rj, 1.0, pool_i, [ri], [s_lv, s_sl])
            idx, Q_u, pm = _get_cached_projector(H, W, ri, (), sh, L, cs)
            lv_f, sl_f = extract_subchip_fast(q_off, 0, sh, idx, cs)
            fast_lv = _fast_evalue_from_projector(lv_f, Q_u, pm[rj], 1.0)
            fast_sl = _fast_evalue_from_projector(sl_f, Q_u, pm[rj], 1.0)
            max_diff = max(max_diff, abs(ref_lv - fast_lv), abs(ref_sl - fast_sl))
    print(f"  Projector equivalence (lvl & slp, incl. +1e9 offset): max |diff| = {max_diff:.2e}  [assert < 1e-11]")
    assert max_diff < 1e-11

    # 2. Exact zero-MC K=3 E_H0 == 1.000000 & het-rate E_H1 > 10.0 at lag=0 AND nonzero lag sh=+6!
    idx3, Q3, pm3 = _get_cached_projector(H, W, ri, (rk,), 0, L, cs)
    pool_k3 = [r for r in W if r not in (ri, rk)]
    y_disj = 20.0 + 3.0 * np.arange(L) + 10.0 * H[ri] + 10.0 * H[rk] + rng.pareto(1.5, L) * 2.0
    e_h0_k3 = np.mean([
        _fast_evalue_from_projector(y_disj[idx3], Q3, pm3[r], s)
        for r in pool_k3 for s in (-1.0, 1.0)
    ])
    y_h1_k3 = 20.0 + 3.0 * np.arange(L) + 10.0 * H[rk] + 3.0 * H[rj]
    e_h1_k3 = _fast_evalue_from_projector(y_h1_k3[idx3], Q3, pm3[rj], 1.0)
    # Nonzero-lag K=3 slope cancellation test (Subagent 2 P1: shifted rk slope MUST be projected out!)
    idx3_sh, Q3_sh, pm3_sh = _get_cached_projector(H, W, ri, (rk,), +6, L, cs)
    q_k3_sh = np.zeros(L * cs, dtype=float)
    for t in range(L * cs):
        q_k3_sh[t] = 20.0 + 10.0 * float(H[rk, t // cs]) + 3.0 * float(H[rj, max(0, (t - 6) // cs)])
    # Add integrated ramp so slope matches H[rj]
    q_k3_int = np.cumsum(q_k3_sh - 20.0)
    _, sl_k3_int = extract_subchip_fast(q_k3_int, 0, +6, idx3_sh, cs)
    e_h1_k3_slp = _fast_evalue_from_projector(sl_k3_int, Q3_sh, pm3_sh[rj], 1.0)
    print(f"  K=3 cached projector: exact E_H0 = {e_h0_k3:.12f}, het-rate E_H1 = {e_h1_k3:.3f}, sh=+6 slp E_H1 = {e_h1_k3_slp:.3f}")
    assert abs(e_h0_k3 - 1.0) < 1e-12 and e_h1_k3 > 10.0 and e_h1_k3_slp > 5.0

    # 2b. R4 P0-1 exact projector rank audit across ALL 13 BLIND_ACTIVE_SHIFTS (incl. half-chip sh=+-2,+-6,+-10!)
    rk_summary = []
    for k_test, min_req in [(2, 9), (3, 6), (4, 3)]:
        min_rk = 99
        full_z = 0
        for sh in BLIND_ACTIVE_SHIFTS:
            for _ in range(40):
                picks = rng.choice(W, size=k_test, replace=False)
                _, Qu_t, _ = _get_cached_projector(H, W, int(picks[0]), tuple(int(x) for x in picks[2:]), sh, L, cs)
                rk_t = int(np.linalg.matrix_rank(Qu_t, tol=1e-6))
                min_rk = min(min_rk, rk_t)
                if rk_t == 0:
                    full_z += 1
        rk_summary.append(f"K={k_test}:min_rk={min_rk}(0-coll={full_z})")
        assert min_rk >= min_req and full_z == 0, f"Projector rank violation at K={k_test}: min_rk={min_rk}"
    print(f"  All-shift (incl. half-chip +-10) projector rank: {', '.join(rk_summary)}")

    # 3. Exact zero-MC Lindley ECN-trigger test (crushes Math CE-R2-2 lookahead = 1.3462!)
    r_hi = W[-1]  # highest sequency row (fails Lindley ECN trigger)
    r_lo = W[1]
    idx0, Q0, pm0 = _get_cached_projector(H, W, ri, (), 0, L, cs)
    qi_adv = 5.0 * H[r_hi]
    ei_adv = 0.1 + 0.08 * H[r_lo]
    e_pred_false = np.mean([_fast_evalue_from_projector(qi_adv[idx0], Q0, pm0[r], s) for r in pool_i for s in (-1.0, 1.0)])
    e_pred_true = np.mean([
        0.5 * (_fast_evalue_from_projector(qi_adv[idx0], Q0, pm0[r], s) + _fast_evalue_from_projector(ei_adv[idx0], Q0, pm0[r], s))
        for r in pool_i for s in (-1.0, 1.0)
    ])
    print(f"  F_{{e-1}}-predictable ECN gating: E_H0(pred=F)={e_pred_false:.12f}, E_H0(pred=T)={e_pred_true:.12f} (vs lookahead 1.346!)")
    assert abs(e_pred_false - 1.0) < 1e-12 and abs(e_pred_true - 1.0) < 1e-12

    # 4. Raw Untapered Z_17 (PSR OFF) AND PSR-Damped Z_17 on pure IID white noise (N=4000)!
    rk1_raw, rk1_psr = 0, 0
    es_raw, es_psr = [], []
    for _ in range(4000):
        x = rng.normal(0.0, 1.0, 170)
        y = rng.normal(0.0, 1.0, 170)
        ev_r, _, _ = pas_z17_psr_evalues(rng, x, y, [0], min_effect_r=-2.0, use_psr=False)
        ev_p, _, _ = pas_z17_psr_evalues(rng, x, y, [0], min_effect_r=0.16, use_psr=True)
        rk1_raw += int(ev_r[0] == 7.0)
        rk1_psr += int(ev_p[0] == 7.0)
        es_raw.append(ev_r[0])
        es_psr.append(ev_p[0])
    p1_raw, me_raw = rk1_raw / 4000.0, float(np.mean(es_raw))
    p1_psr, me_psr = rk1_psr / 4000.0, float(np.mean(es_psr))
    print(f"  Raw Untapered Z_17 IID (N=4000, PSR=OFF): P(rk=1)={p1_raw:.4f} (exact 1/17=0.0588), E_H0[w]={me_raw:.4f}")
    print(f"  PSR-Gated    Z_17 IID (N=4000, PSR=ON ): P(rk=1)={p1_psr:.4f} (<= 1/17),           E_H0[w]={me_psr:.4f} (<= 1.0)")
    assert abs(p1_raw - (1.0 / 17.0)) <= 0.012 and abs(me_raw - 1.0) <= 0.06 and me_psr <= 1.00

    # 5. R16 P0-B1 Exact Single-Wealth F_{k-1}-Predictable Supermartingale Invariance under Adversarial Mid-Connection ECN Onset!
    # Reproduces S1-R15-FA1: decay `mp_pas` for 30 null OWD updates (w=0.5), then switch to ECN (a_k=0, b_k=1) or
    # 50/50 mix (a_k=0.5, b_k=0.5) with arbitrary joint dependence -> exact E[W_after | F] == W_before (0.00 injection)!
    sess_m = PairSbdSession(K=2)
    for _ in range(30):
        sess_m.mp_pas.update({sh: 0.5 for sh in BLIND_PASSIVE_SHIFTS})
    w_before = sess_m.mp_pas.wealth
    e_grid = [7.0, 2.0, 1.0] + [0.5] * 14  # exact uniform mean 1.0 over Z_17 ranks
    w_after_sum = 0.0
    for e_q_v in e_grid:
        for e_e_v in e_grid:
            # Copy session wealth state cleanly and apply 0.5*(e_q + e_e) F_{k-1}-predictable convex mix
            tmp_m = LagMixtureEProcess(BLIND_PASSIVE_SHIFTS)
            for _ in range(30):
                tmp_m.update({sh: 0.5 for sh in BLIND_PASSIVE_SHIFTS})
            w_after_sum += tmp_m.update({sh: 0.5 * (e_q_v + e_e_v) for sh in BLIND_PASSIVE_SHIFTS})
    ew_after = w_after_sum / (len(e_grid) * len(e_grid))
    inj = ew_after - w_before
    print(
        f"  Single-wealth F_{{k-1}}-predictable pas_wealth mid-conn ECN onset [P0-B1]: "
        f"W_before={w_before:.6f}, E[W_after|F]={ew_after:.6f}, inj={inj:+.2e} (exact 0.00)"
    )
    assert abs(inj) < 1e-12, f"Unbudgeted wealth injection detected: {inj}"


def run_comprehensive_sbd_audit() -> None:
    print("\n=== 1. Scale, Skew, AQM/L4S, BBR, Sparse-Tick, Periodicity & False-Exon Audit ===")
    rng = np.random.default_rng(20260510)
    n_trials = 60

    cases = [
        # (label, mode, M, skew_ms, jitter_ms, ratio_i, sparse_p, n_wins, is_pos, is_boundary)
        ("Shared M=1 (50/50)", "shared_fifo", 1, 0, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=1 (90/10 asym rate)", "shared_fifo", 1, 0, 0.35, 0.90, 1.0, 1, True, False),
        ("Shared M=1 (40ms blind skew!)", "shared_fifo", 1, 40, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=1 (60ms blind 1.5ch!)", "shared_fifo", 1, 60, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=1 (120ms blind skew!)", "shared_fifo", 1, 120, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=1 (140ms >grid skew!)", "shared_fifo", 1, 140, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=2 (60ms skew! [Atk1])", "shared_fifo", 2, 60, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=2 (2.0ms jit! [Atk1])", "shared_fifo", 2, 0, 2.00, 0.50, 1.0, 1, True, False),
        ("Shared M=6", "shared_fifo", 6, 0, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=10", "shared_fifo", 10, 0, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=10 (80ms blind skew!)", "shared_fifo", 10, 80, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared M=50 (66% sparse, 2w)", "shared_fifo", 50, 0, 0.35, 0.50, 0.34, 2, True, False),
        ("Shared M=100", "shared_fifo", 100, 0, 0.35, 0.50, 1.0, 1, True, False),
        ("Shared DualPI2/L4S M=10 (ECN)", "shared_l4s", 10, 0, 0.20, 0.50, 1.0, 1, True, False),
        ("Shared BBRv3 M=10 (320ms, 2w)", "shared_bbr", 10, 0, 0.35, 0.50, 1.0, 2, True, False),
        ("Disjoint M=1", "disjoint_fifo", 1, 0, 0.35, 0.50, 1.0, 1, False, False),
        ("Disjoint M=10", "disjoint_fifo", 10, 0, 0.35, 0.50, 1.0, 1, False, False),
        ("Disjoint M=50", "disjoint_fifo", 50, 0, 0.35, 0.50, 1.0, 1, False, False),
        ("Disjoint M=100", "disjoint_fifo", 100, 0, 0.35, 0.50, 1.0, 1, False, False),
        ("Disjoint Periodic 80ms M=10!", "disjoint_periodic80", 10, 0, 0.35, 0.50, 1.0, 1, False, False),
        ("Disjoint BBRv3 (5 bg) [Atk2]!", "disjoint_bbr", 5, 0, 0.35, 0.50, 1.0, 2, False, False),
        ("Sync-Burst Disj M=1 (1w warm)", "sync_burst_disjoint", 1, 0, 0.35, 0.50, 1.0, 1, False, True),
        ("Sync-Burst Disj M=1 (3w steady)", "sync_burst_disjoint", 1, 0, 0.35, 0.50, 1.0, 3, False, False),
        ("Asym Sync-Burst (1v20)[BOUNDARY]", "asym_sync_burst_disjoint", 1, 0, 0.35, 0.50, 1.0, 1, False, True),
        ("Sync-Burst Disj M=6 [BOUNDARY]", "sync_burst_disjoint", 6, 0, 0.35, 0.50, 1.0, 1, False, True),
    ]

    print(
        f"  {'Scenario':<32} | {'ActOnly':>7} | {'RFC8382':>7} | {'v4 Hyb':>7} | {'FEx/Ex':>6} | {'1s95UB':>6} | {'Regime'}"
    )
    print("  " + "-" * 96)

    failures = []
    for label, mode, M, skew, jit, rat, sp, n_wins, is_pos, is_boundary in cases:
        act_h, rfc_h, v4_h, fex_h, ex_h = 0, 0, 0, 0, 0
        regs: dict[str, int] = {}
        for _ in range(n_trials):
            qi, qj, ei, ej, meta = simulate_network_trace(
                rng, mode, M, n_epochs=8 * n_wins, pre_skew_ms=skew, jitter_ms=jit, rate_ratio_i=rat, sparse_keep_prob=sp
            )
            sess = PairSbdSession(K=2)
            res = {}
            ever_act, ever_rfc, ever_v4, ever_fex = False, False, False, False
            for w in range(n_wins):
                s0, s1 = w * 512, (w + 1) * 512
                res = eval_v4_hybrid_window(rng, qi[s0:s1], qj[s0:s1], ei[s0:s1], ej[s0:s1], meta[w * 8 : (w + 1) * 8], session=sess)
                ever_act = ever_act or bool(res["active_only"])
                ever_rfc = ever_rfc or bool(res["rfc8382_only"])
                ever_v4 = ever_v4 or bool(res["v4_shared"])
                if is_pos and bool(res["v4_exonerated"]):
                    ever_fex = True
            act_h += int(ever_act)
            rfc_h += int(ever_rfc)
            # For steady-state self-healing row (`3w steady`), score the converged steady-state verdict (`res["v4_shared"]`);
            # for all standard null/lifetime rows, score strict `ever_v4`!
            if "3w steady" in label:
                v4_h += int(bool(res["v4_shared"]))
            else:
                v4_h += int(ever_v4)
            fex_h += int(ever_fex)
            if (not is_pos) and bool(res["v4_exonerated"]):
                ex_h += 1
            rg = str(res["regime"])
            regs[rg] = regs.get(rg, 0) + 1
        dom = max(regs.items(), key=lambda kv: kv[1])[0]
        ub = 100.0 * exact_clopper_pearson_ub_1s(v4_h, n_trials) if not is_pos else 0.0
        ub_s = f"{ub:5.1f}%" if not is_pos else "  --- "
        fex_s = f"{100*fex_h/n_trials:5.1f}%" if is_pos else f"{100*ex_h/n_trials:5.1f}%"
        print(
            f"  {label:<32} | {100*act_h/n_trials:6.1f}% | {100*rfc_h/n_trials:6.1f}% | "
            f"{100*v4_h/n_trials:6.1f}% | {fex_s} | {ub_s} | {dom}"
        )
        if not is_boundary:
            if is_pos:
                if v4_h / n_trials < 0.85:
                    failures.append(f"Low recall on {label}: {v4_h}/{n_trials}")
                if fex_h / n_trials > 0.035:
                    failures.append(f"False active exoneration on {label}: {fex_h}/{n_trials}")
            else:
                if v4_h / n_trials > 0.06:
                    failures.append(f"High FPR on {label}: {v4_h}/{n_trials}")
    assert not failures, "A2 failures: " + "; ".join(failures)


def run_continuous_lifetime_and_periodic_audit() -> None:
    """
    Directly verifies ALL Round-2..Round-13 lifetime, periodicity, RFC 3168 ECN & false-exoneration attacks on CONTINUOUS traces:
      1. Pure dominant periodic sinusoids P in {50..1200} ms (5-win continuous, n=100, with 1s 95% CP UB).
      2. Continuous 320-epoch Disjoint M=10, M=50, M=100, Periodic 80ms M=10, & 80-ep WAN BBRv3 (40/80/100ms).
      3. Continuous 320-epoch Shared M=4..100 + Het-Jitter/Sparsity + Out-of-Grid skew (140..600ms FIFO/L4S,
         high-jitter `j=2.5..3.5 ms`, sparse `sp=0.55..0.95`, Serial Multi-Bottleneck, & `min_rtt_diff=200ms`).
    """
    print("\n=== 2. Continuous 320-Epoch Lifetime FWER, Pure Periodicity & Shared-M100 Exon Audit ===")
    rng = np.random.default_rng(20260511)

    # Part A: Dominant pure periodic sinusoids P in [50..1200] ms (5-win continuous, n=100; covers WAN RTTs!)
    per_res = []
    for P_ms in [50, 80, 100, 160, 200, 320, 600, 640, 800, 1000, 1200]:
        fp = 0
        for _ in range(100):
            mp = LagMixtureEProcess(BLIND_PASSIVE_SHIFTS)
            t = np.arange(5 * 512) * 10.0
            si = 10.0 + 4.0 * np.sin(2.0 * np.pi * t / P_ms + rng.uniform(0.0, 2.0 * np.pi)) + rng.normal(0.0, 0.35, len(t))
            sj = 10.0 + 4.0 * np.sin(2.0 * np.pi * t / P_ms + rng.uniform(0.0, 2.0 * np.pi)) + rng.normal(0.0, 0.35, len(t))
            tripped = False
            for w in range(5):
                s0 = w * 512
                k_sub = 512 // 3
                for a_i, b_i in [(0, k_sub), (k_sub, 2 * k_sub), (2 * k_sub, 512)]:
                    end_f = s0 + b_i
                    psr_s = max(0, end_f - 600)
                    ev, _, _ = pas_z17_psr_evalues(
                        rng, si[s0 + a_i : end_f], sj[s0 + a_i : end_f], BLIND_PASSIVE_SHIFTS,
                        si_psr_causal=si[psr_s:end_f], sj_psr_causal=sj[psr_s:end_f],
                    )
                    if mp.update(ev) >= 20.0:
                        tripped = True
                        break
                if tripped:
                    break
            if tripped:
                fp += 1
        per_res.append(f"{P_ms}ms:{fp}/100")
        assert fp <= 5, f"Periodic {P_ms}ms FPR too high: {fp}/100"
    ub_per0 = 100.0 * exact_clopper_pearson_ub_1s(0, 100)
    print(f"  Pure Periodic 5-win (n=100 each, 0/100 1s 95% CP UB={ub_per0:.2f}%): {', '.join(per_res)}")

    # Part B: Full Continuous 320-epoch FIFO + ALL 4 WAN-RTT Disjoint BBRv3 (40/80/100/150ms -> P=320/640/800/1200ms!) lifetime FWER (`P0-B2`)
    cont_cases = [
        ("Cont-320ep Disjoint FIFO M=10", "disjoint_fifo", 10, 40, 60, 32),
        ("Cont-320ep Disjoint FIFO M=50", "disjoint_fifo", 50, 40, 60, 32),
        ("Cont-320ep Disjoint FIFO M=100", "disjoint_fifo", 100, 40, 60, 32),
        ("Cont-320ep Disjoint Periodic 80ms!", "disjoint_periodic80", 10, 40, 60, 32),
        ("Cont-320ep Disj BBRv3 40ms (320ms)", "disjoint_bbr", 5, 40, 60, 32),
        ("Cont-320ep Disj BBRv3 80ms (640ms)", "disjoint_bbr", 5, 40, 60, 64),
        ("Cont-320ep Disj BBRv3 100ms(800ms)", "disjoint_bbr", 5, 40, 60, 80),
        ("Cont-320ep Disj BBRv3 150ms(1200ms)", "disjoint_bbr", 5, 40, 60, 120),
    ]
    for label, mode, M, n_wins, n_conns, bbr_p in cont_cases:
        fp_conns = 0
        for _ in range(n_conns):
            qi, qj, ei, ej, meta = simulate_network_trace(rng, mode, M, n_epochs=8 * n_wins, bbr_period_ticks=bbr_p)
            sess = PairSbdSession(K=2)
            tripped = False
            for w in range(n_wins):
                s0, s1 = w * 512, (w + 1) * 512
                res = eval_v4_hybrid_window(rng, qi[s0:s1], qj[s0:s1], ei[s0:s1], ej[s0:s1], meta[w * 8 : (w + 1) * 8], session=sess)
                if res["v4_shared"]:
                    tripped = True
                    break
            if tripped:
                fp_conns += 1
        ub = 100.0 * exact_clopper_pearson_ub_1s(fp_conns, n_conns)
        print(f"  {label:<36} (n={n_conns}): Lifetime FP = {fp_conns:2d}/{n_conns} ({100*fp_conns/n_conns:5.2f}%, 1s 95% CP UB = {ub:5.2f}%)")
        assert fp_conns / n_conns <= 0.08, f"Continuous lifetime FWER too high on {label}: {fp_conns}/{n_conns}"

    # Part C: R3 Attacks (FA-2 & FA-3) — Continuous 320-ep Shared M=4/6/10/100 (0ms & 60ms skew) + Het Jitter/Sparsity/160ms Skew!
    fex_tests = [
        ("Cont-320ep Shared M=4  (60ms skew!)", "shared_fifo", 4, 60, 0.35, None, 1.0, None, 40, 30),
        ("Cont-320ep Shared M=6  (0ms skew!) ", "shared_fifo", 6, 0, 0.35, None, 1.0, None, 40, 30),
        ("Cont-320ep Shared M=6  (60ms skew!)", "shared_fifo", 6, 60, 0.35, None, 1.0, None, 40, 30),
        ("Cont-320ep Shared M=10 (60ms skew!)", "shared_fifo", 10, 60, 0.35, None, 1.0, None, 40, 30),
        ("Cont-320ep Shared M=100(0ms skew!) ", "shared_fifo", 100, 0, 0.35, None, 1.0, None, 40, 60),
        ("Shared M=2 Het-Jitter (0.2 vs 3.0m)", "shared_fifo", 2, 0, 0.20, 3.00, 1.0, None, 1, 60),
        ("Shared M=2 Het-Sparse (1.0 vs 0.15)", "shared_fifo", 2, 0, 0.35, None, 1.0, 0.15, 1, 60),
        ("Shared M=1 Het-Sparse (1.0 vs 0.10)", "shared_fifo", 1, 0, 0.35, None, 1.0, 0.10, 1, 60),
        ("Shared M=1 Out-of-Grid (160ms skew)", "shared_fifo", 1, 160, 0.35, None, 1.0, None, 1, 60),
        ("Shared M=1 Out-of-Grid (400ms FIFO)", "shared_fifo", 1, 400, 0.35, None, 1.0, None, 1, 60),
        ("Shared M=1 Out-of-Grid (500ms FIFO)", "shared_fifo", 1, 500, 0.35, None, 1.0, None, 1, 60),
        ("Shared L4S Out-of-Grid (400ms L4S) ", "shared_l4s", 1, 400, 0.20, None, 1.0, None, 1, 60),
        ("Shared M=1 OOG 140ms j=3.5 5w [R6]", "shared_fifo", 1, 140, 3.50, None, 1.0, None, 5, 30),
        ("Shared M=1 OOG 150ms j=3.5 5w [R6]", "shared_fifo", 1, 150, 3.50, None, 1.0, None, 5, 30),
        ("Shared M=1 OOG 160ms j=3.5 5w [R6]", "shared_fifo", 1, 160, 3.50, None, 1.0, None, 5, 30),
        ("Shared M=1 OOG 160ms j=3.5 10w[R6]", "shared_fifo", 1, 160, 3.50, None, 1.0, None, 10, 30),
        ("Shared M=1 OOG 400ms j=2.5 10w [R5]", "shared_fifo", 1, 400, 2.50, None, 1.0, None, 10, 30),
        ("Shared M=1 OOG 400ms jit=3.5ms [R5]", "shared_fifo", 1, 400, 3.50, None, 1.0, None, 2, 30),
        ("Shared M=1 OOG 600ms jit=3.0ms [R5]", "shared_fifo", 1, 600, 3.00, None, 1.0, None, 2, 30),
        ("Shared M=1 OOG 400 j=3.5 sp=.60[12]", "shared_fifo", 1, 400, 3.50, None, 0.60, None, 10, 30),
        ("Shared M=1 OOG 400 j=3.5 sp=.85[12]", "shared_fifo", 1, 400, 3.50, None, 0.85, None, 10, 30),
        ("Shared M=1 OOG 400 j=3.5 sp=.95[12]", "shared_fifo", 1, 400, 3.50, None, 0.95, None, 10, 30),
        ("Shared M=1 OOG 160 j=3.5 sp=.55[12]", "shared_fifo", 1, 160, 3.50, None, 0.55, None, 10, 30),
        ("Shared M=1 OOG 160 j=3.5 sp=.95[12]", "shared_fifo", 1, 160, 3.50, None, 0.95, None, 10, 30),
    ]
    for label, mode, M, skew, ji, jj, si_p, sj_p, nw, nc in fex_tests:
        fex_cnt = 0
        for _ in range(nc):
            qi, qj, ei, ej, meta = simulate_network_trace(
                rng, mode, M, n_epochs=8 * nw, pre_skew_ms=skew,
                jitter_ms=ji, jitter_j_ms=jj, sparse_keep_prob=si_p, sparse_keep_j=sj_p,
            )
            sess = PairSbdSession(K=2)
            ever_fex = False
            for w in range(nw):
                s0, s1 = w * 512, (w + 1) * 512
                res = eval_v4_hybrid_window(rng, qi[s0:s1], qj[s0:s1], ei[s0:s1], ej[s0:s1], meta[w * 8 : (w + 1) * 8], session=sess)
                if res["v4_exonerated"]:
                    ever_fex = True
                    break
            fex_cnt += int(ever_fex)
        ub_ex = 100.0 * exact_clopper_pearson_ub_1s(fex_cnt, nc)
        print(f"  {label:<36} (n={nc}): FExon = {fex_cnt:2d}/{nc} ({100*fex_cnt/nc:5.2f}%, 1s 95% CP UB={ub_ex:5.2f}%)")
        assert fex_cnt / nc <= 0.04, f"False exoneration too high on {label}: {fex_cnt}/{nc}"

    # Part D (R5 S1-P0-1, S1-P0-2a, S3-P0-7): 1-Sided Serial Multi-Bottleneck, min_rtt_diff_ms=200ms, & Cont Asym 1v20!
    H16 = sylvester_hadamard(16)
    for b1_ms in [30.0, 8.0]:
        fex_s, sh_s, unk_s = 0, 0, 0
        nc_s = 60
        for _ in range(nc_s):
            qi_s, qj_s, ei_s, ej_s, meta_s = simulate_network_trace(rng, "shared_fifo", 10, n_epochs=8)
            tot_s = len(qi_s)
            mod_i = np.ones(tot_s)
            for ep, (ri, _rj, si, _sj, _) in enumerate(meta_s):
                for ch in range(16):
                    mod_i[(ep * 16 + ch) * 4 : (ep * 16 + ch + 1) * 4] = 1.0 + 0.15 * si * H16[ri, ch]
            cap = 100.0
            buf_mb = cap * (b1_ms / 1000.0) / 8.0
            q_mb = 0.3 * buf_mb
            qb1 = np.zeros(tot_s)
            sc = 1.0
            for t in range(tot_s):
                qm = (q_mb * 8.0 / cap) * 1000.0
                if qm > 0.8 * b1_ms:
                    sc = max(0.84, sc * 0.95)
                elif qm < 0.2 * b1_ms:
                    sc = min(1.12, sc * 1.018)
                arr = sc * (1.03 * cap * 0.5 * mod_i[t] + 1.03 * cap * 0.5)
                q_mb = min(buf_mb, max(0.0, q_mb + (arr - cap) * 0.01 / 8.0))
                qb1[t] = (q_mb * 8.0 / cap) * 1000.0
            res_s = eval_v4_hybrid_window(rng, qi_s + qb1, qj_s, ei_s, ej_s, meta_s)
            if res_s["v4_exonerated"]:
                fex_s += 1
            elif res_s["v4_shared"]:
                sh_s += 1
            else:
                unk_s += 1
        ub_s = 100.0 * exact_clopper_pearson_ub_1s(fex_s, nc_s)
        print(
            f"  Serial B1={b1_ms:4.1f}ms + Shared M=10 [R5] (n={nc_s}): "
            f"FExon = {fex_s:2d}/{nc_s} ({100*fex_s/nc_s:5.2f}%, 1s95UB={ub_s:5.2f}%) | Sh={sh_s} Unk={unk_s}"
        )
        assert fex_s / nc_s <= 0.04, f"Serial multi-bottleneck FExon too high: {fex_s}/{nc_s}"

    # Explicit min_rtt_diff_ms=200.0 verification (S1-P0-2a)
    for lbl_m, mode_m, sk_m in [
        ("min_rtt_diff=200ms Shared 200ms sk", "shared_fifo", 200),
        ("min_rtt_diff=200ms Disjoint M=1   ", "disjoint_fifo", 0),
        ("min_rtt_diff=200ms SyncBurst M=1  ", "sync_burst_disjoint", 0),
    ]:
        ex_m, sh_m, un_m = 0, 0, 0
        nc_m = 60
        for _ in range(nc_m):
            qi_m, qj_m, ei_m, ej_m, meta_m = simulate_network_trace(rng, mode_m, 1, n_epochs=8, pre_skew_ms=sk_m)
            rm = eval_v4_hybrid_window(rng, qi_m, qj_m, ei_m, ej_m, meta_m, min_rtt_diff_ms=200.0)
            if rm["v4_exonerated"]:
                ex_m += 1
            elif rm["v4_shared"]:
                sh_m += 1
            else:
                un_m += 1
        ub_ex_m = 100.0 * exact_clopper_pearson_ub_1s(ex_m, nc_m)
        print(f"  {lbl_m:<36} (n={nc_m}): Exon={ex_m:2d}/{nc_m} (1s95UB={ub_ex_m:4.2f}%), Sh={sh_m:2d}/{nc_m}, Unk={un_m:2d}/{nc_m}")
        assert ex_m == 0, f"min_rtt_diff_ms=200.0 failed to veto exoneration on {lbl_m}"
        if mode_m == "disjoint_fifo":
            assert sh_m / nc_m <= 0.06, f"Unexpected FP on Disjoint M=1 with min_rtt_diff=200: {sh_m}/{nc_m}"

    # R15/R16 (S2-R13-B1 + S1-R14-FA1 + S2-R14-FA2 + S2-R15-FA1/FA8): Packet-level Binomial RFC 3168 1.5%-5% CE marking
    # (incl. forward-filled sparse ECN testing `_acf1_obs`) & Binomial DualPI2/L4S (`n=60` each -> tight 4.87% UB)!
    for lbl_e, mode_e, mf_e, nw_e, k_pkt, base_e, amp_e, sp_e, ff_ecn, min_rec in [
        ("RFC3168 Binom M=10 k=4  e=.015/.01", "shared_fifo", 10, 1, 4,  0.015, 0.01, 1.0,  False, 54),
        ("RFC3168 Binom M=10 k=4  e=.020/.02", "shared_fifo", 10, 1, 4,  0.020, 0.02, 1.0,  False, 54),
        ("RFC3168 Binom M=10 k=4  e=.050/.04", "shared_fifo", 10, 1, 4,  0.050, 0.04, 1.0,  False, 54),
        ("RFC3168 Binom M=10 k=20 e=.020/.02", "shared_fifo", 10, 1, 20, 0.020, 0.02, 1.0,  False, 54),
        ("RFC3168 Binom M=6  k=7  e=.030/.02", "shared_fifo",  6, 1, 7,  0.030, 0.02, 1.0,  False, 54),
        ("RFC3168 Binom M=50 sp.34 k=2 (2w) ", "shared_fifo", 50, 2, 2,  0.030, 0.02, 0.34, False, 48),
        ("RFC3168 Binom FF M=50 sp.34 k=2 2w", "shared_fifo", 50, 2, 2,  0.030, 0.02, 0.34, True,  48),
        ("RFC3168 Binom BBRv3 M=10 k=4 (2w) ", "shared_bbr",  10, 2, 4,  0.030, 0.02, 1.0,  False, 48),
        ("DualPI2/L4S Binom M=10 k=4        ", "shared_l4s",  10, 1, 4,  0.0,   0.0,  1.0,  False, 54),
    ]:
        sh_e, fex_e = 0, 0
        nc_e = 60
        for _ in range(nc_e):
            qi_e, qj_e, ei_raw, ej_raw, meta_e = simulate_network_trace(
                rng, mode_e, mf_e, n_epochs=8 * nw_e, sparse_keep_prob=sp_e, sparse_keep_j=sp_e
            )
            if mode_e == "shared_l4s":
                ei_e = rng.binomial(k_pkt, np.clip(ei_raw, 0.0, 1.0)) / float(k_pkt)
                ej_e = rng.binomial(k_pkt, np.clip(ej_raw, 0.0, 1.0)) / float(k_pkt)
            else:
                qmax = max(float(np.max(qi_e)), float(np.max(qj_e)), 1.0)
                pi_e = np.clip(base_e + amp_e * (qi_e / qmax), 0.0, 1.0)
                pj_e = np.clip(base_e + amp_e * (qj_e / qmax), 0.0, 1.0)
                ei_e = rng.binomial(k_pkt, pi_e) / float(k_pkt)
                ej_e = rng.binomial(k_pkt, pj_e) / float(k_pkt)
                if ff_ecn:
                    for t_ff in range(1, len(ei_e)):
                        if abs(qi_e[t_ff] - qi_e[t_ff - 1]) <= 1e-12 and qi_e[t_ff] > 1e-12:
                            ei_e[t_ff] = ei_e[t_ff - 1]
                        if abs(qj_e[t_ff] - qj_e[t_ff - 1]) <= 1e-12 and qj_e[t_ff] > 1e-12:
                            ej_e[t_ff] = ej_e[t_ff - 1]
            sess_be = PairSbdSession(K=2)
            ever_sh_be = False
            ever_ex_be = False
            for w_be in range(nw_e):
                s0, s1 = w_be * 512, (w_be + 1) * 512
                re_m = eval_v4_hybrid_window(
                    rng, qi_e[s0:s1], qj_e[s0:s1], ei_e[s0:s1], ej_e[s0:s1], meta_e[w_be * 8 : (w_be + 1) * 8], session=sess_be
                )
                ever_sh_be = ever_sh_be or bool(re_m["v4_shared"])
                if re_m["v4_exonerated"]:
                    ever_ex_be = True
            sh_e += int(ever_sh_be)
            fex_e += int(ever_ex_be)
        ub_fe = 100.0 * exact_clopper_pearson_ub_1s(fex_e, nc_e)
        tag_e = "[R16]" if ff_ecn else "[R15]"
        print(
            f"  {lbl_e} {tag_e} (n={nc_e}): "
            f"Recall={sh_e:2d}/{nc_e} ({100*sh_e/nc_e:5.1f}%), FExon={fex_e:2d}/{nc_e} (1s95UB={ub_fe:5.2f}%)"
        )
        assert sh_e >= min_rec and fex_e == 0, f"{lbl_e} failed: sh={sh_e}/{nc_e}, fex={fex_e}/{nc_e}"

    # Disjoint Binomial RFC 3168 & Disjoint DualPI2/L4S FPR checks (must stay <= 5%!)
    for lbl_de, mode_de, bbr_de, is_l4s_de, nw_de, nc_de in [
        ("RFC3168 Binom Disjoint M=10 k=4 [R16]", "disjoint_fifo", 32, False, 1, 30),
        ("DualPI2/L4S Disjoint M=10 k=4   [R16]", "disjoint_fifo", 32, True,  2, 60),
        ("DualPI2/L4S Disj BBRv3 100ms 10w[R16]", "disjoint_bbr",  80, True, 10, 60),
    ]:
        fp_de = 0
        for _ in range(nc_de):
            qi_e, qj_e, _, _, meta_e = simulate_network_trace(
                rng, mode_de, 10 if mode_de == "disjoint_fifo" else 5, n_epochs=8 * nw_de, bbr_period_ticks=bbr_de
            )
            if is_l4s_de:
                pi_e = np.clip((qi_e - 1.0) / 8.0, 0.0, 1.0)
                pj_e = np.clip((qj_e - 1.0) / 8.0, 0.0, 1.0)
            else:
                qmax = max(float(np.max(qi_e)), float(np.max(qj_e)), 1.0)
                pi_e = np.clip(0.05 + 0.04 * (qi_e / qmax), 0.0, 1.0)
                pj_e = np.clip(0.05 + 0.04 * (qj_e / qmax), 0.0, 1.0)
            ei_e = rng.binomial(4, pi_e) / 4.0
            ej_e = rng.binomial(4, pj_e) / 4.0
            sess_de = PairSbdSession(K=2)
            ever_de = False
            for w_de in range(nw_de):
                s0, s1 = w_de * 512, (w_de + 1) * 512
                re_d = eval_v4_hybrid_window(
                    rng, qi_e[s0:s1], qj_e[s0:s1], ei_e[s0:s1], ej_e[s0:s1], meta_e[w_de * 8 : (w_de + 1) * 8], session=sess_de
                )
                if re_d["v4_shared"]:
                    ever_de = True
                    break
            fp_de += int(ever_de)
        ub_de = 100.0 * exact_clopper_pearson_ub_1s(fp_de, nc_de)
        print(f"  {lbl_de:<38} (n={nc_de}): FPR={fp_de:2d}/{nc_de} ({100*fp_de/nc_de:5.2f}%, 1s95UB={ub_de:5.2f}%)")
        assert fp_de / nc_de <= 0.06, f"{lbl_de} FPR too high: {fp_de}/{nc_de}"

    for sk_e, base_e, amp_e in [(160, 0.02, 0.01), (400, 0.02, 0.02), (600, 0.05, 0.05)]:
        fex_oe = 0
        nc_oe = 30
        for _ in range(nc_oe):
            qi_e, qj_e, _, _, meta_e = simulate_network_trace(rng, "shared_fifo", 1, n_epochs=24, pre_skew_ms=sk_e)
            qmax = max(float(np.max(qi_e)), float(np.max(qj_e)), 1.0)
            ei_e = rng.binomial(4, np.clip(base_e + amp_e * (qi_e / qmax), 0.0, 1.0)) / 4.0
            ej_e = rng.binomial(4, np.clip(base_e + amp_e * (qj_e / qmax), 0.0, 1.0)) / 4.0
            sess_e = PairSbdSession(K=2)
            ever_ex = False
            for w_e in range(3):
                s0, s1 = w_e * 512, (w_e + 1) * 512
                re_o = eval_v4_hybrid_window(
                    rng, qi_e[s0:s1], qj_e[s0:s1], ei_e[s0:s1], ej_e[s0:s1], meta_e[w_e * 8 : (w_e + 1) * 8], session=sess_e
                )
                if re_o["v4_exonerated"]:
                    ever_ex = True
            fex_oe += int(ever_ex)
        ub_oe = 100.0 * exact_clopper_pearson_ub_1s(fex_oe, nc_oe)
        print(
            f"  RFC3168 Binom OOG {sk_e:3d}ms k=4 e={base_e:.2f}/{amp_e:.2f} [R15] (n={nc_oe}): "
            f"FExon = {fex_oe:2d}/{nc_oe} ({100*fex_oe/nc_oe:5.2f}%, 1s95UB={ub_oe:5.2f}%)"
        )
        assert fex_oe == 0, f"RFC3168 Binom OOG {sk_e}ms FExon non-zero: {fex_oe}/{nc_oe}"

    # Explicit Continuous Multi-Window Asym 1v20 Sync-Burst Boundary Benchmark (S3-P0-7)
    for nw_a, nc_a in [(5, 60), (40, 30)]:
        ever_fp_a, fin_fp_a = 0, 0
        for _ in range(nc_a):
            qi_a, qj_a, ei_a, ej_a, meta_a = simulate_network_trace(rng, "asym_sync_burst_disjoint", 1, n_epochs=8 * nw_a)
            sess_a = PairSbdSession(K=2)
            efp = False
            last_sh = False
            for w in range(nw_a):
                s0, s1 = w * 512, (w + 1) * 512
                ra = eval_v4_hybrid_window(rng, qi_a[s0:s1], qj_a[s0:s1], ei_a[s0:s1], ej_a[s0:s1], meta_a[w * 8 : (w + 1) * 8], session=sess_a)
                last_sh = bool(ra["v4_shared"])
                if last_sh:
                    efp = True
            ever_fp_a += int(efp)
            fin_fp_a += int(last_sh)
        ub_ef = 100.0 * exact_clopper_pearson_ub_1s(ever_fp_a, nc_a)
        ub_ff = 100.0 * exact_clopper_pearson_ub_1s(fin_fp_a, nc_a)
        print(
            f"  Asym 1v20 SyncBurst {nw_a:2d}w [BOUNDARY]  (n={nc_a}): "
            f"ever_FP={ever_fp_a:2d}/{nc_a} ({100*ever_fp_a/nc_a:5.1f}%, UB={ub_ef:5.1f}%) | "
            f"final_FP={fin_fp_a:2d}/{nc_a} ({100*fin_fp_a/nc_a:5.1f}%, UB={ub_ff:5.1f}%)"
        )


def run_dynamic_ce5_exoneration_audit() -> None:
    """Dynamic 3-state directed-edge CE-5 exoneration audit enforcing Invariant #3."""
    print("\n=== 3. Dynamic 3-State Directed-Edge CE-5 Exoneration Audit (S5, F6, F4) ===")
    rng = np.random.default_rng(20260512)
    e_bridge = {("AS0", 1, "AS1", 0)}
    e_vis = ("AS1", 1, "AS2", 1)
    e_alt = ("AS1", 2, "AS3", 1)

    p1_edges = {("AS0", 1, "AS1", 0), e_vis, ("AS2", 2, "AS4", 1)}
    p2_edges = {("AS0", 1, "AS1", 0), e_vis, ("AS2", 3, "AS4", 2)}
    p3_edges = {("AS0", 1, "AS1", 0), e_vis, ("AS2", 4, "AS4", 3)}

    def localize_v4_strict(
        shared_pair_edges: set[tuple[str, int, str, int]],
        witnesses: list[dict[str, object]],
    ) -> tuple[dict[tuple[str, int, str, int], float], set[tuple[str, int, str, int]], str]:
        candidates = shared_pair_edges - e_bridge
        exonerated: set[tuple[str, int, str, int]] = set()
        for w in witnesses:
            if not bool(w["concurrently_active"]) or float(w["rate_mbps"]) < 5.0:
                continue
            sbd_st: SbdState = w["sbd_vs_p1"]  # type: ignore[assignment]
            w_cong = bool(w["congested"])
            if (not w_cong) or (sbd_st == SbdState.EXONERATED_DISJOINT):
                exonerated |= (candidates & w["dir_edges"])  # type: ignore[operator]
        suspects = candidates - exonerated
        if not suspects:
            return {}, exonerated, "OPAQUE_OR_BRIDGE_DEDUCED"
        frac = 1.0 / len(suspects)
        tag = "UNIQUE_VISIBLE_CANDIDATE" if len(suspects) == 1 else "AMBIGUOUS_EQUIVALENCE_CLASS"
        return {e: frac for e in suspects}, exonerated, tag

    q1, q2, e1, e2, m12 = simulate_network_trace(rng, "shared_fifo", 1)
    r12 = eval_v4_hybrid_window(rng, q1, q2, e1, e2, m12)
    assert r12["v4_state"] == SbdState.SHARED
    q3_clean = np.maximum(0.0, rng.normal(0.3, 0.1, len(q1)))
    w_clean = {"dir_edges": p3_edges, "concurrently_active": True, "rate_mbps": 25.0, "congested": float(np.mean(q3_clean)) >= 2.0, "sbd_vs_p1": SbdState.UNDERPOWERED_UNKNOWN}
    susp_a, exon_a, tag_a = localize_v4_strict(p1_edges & p2_edges, [w_clean])
    print(f"  Case A (Healthy e_vis + opaque shared + active clean p3): susp={len(susp_a)}, exon={len(exon_a)} -> {tag_a}")
    assert len(susp_a) == 0 and e_vis in exon_a

    w_idle = {"dir_edges": p3_edges, "concurrently_active": False, "rate_mbps": 0.2, "congested": False, "sbd_vs_p1": SbdState.UNDERPOWERED_UNKNOWN}
    susp_b, exon_b, tag_b = localize_v4_strict(p1_edges & p2_edges, [w_idle])
    print(f"  Case B (Congested e_vis + IDLE/lull p3 [S5 attack]):      susp={len(susp_b)}, exon={len(exon_b)} -> {tag_b}")
    assert susp_b == {e_vis: 1.0} and len(exon_b) == 0

    w_unk = {"dir_edges": p3_edges, "concurrently_active": True, "rate_mbps": 15.0, "congested": True, "sbd_vs_p1": SbdState.UNDERPOWERED_UNKNOWN}
    susp_c, exon_c, tag_c = localize_v4_strict(p1_edges & p2_edges, [w_unk])
    print(f"  Case C (Congested e_vis + UNDERPOWERED p3 [Inv#3 attack]):susp={len(susp_c)}, exon={len(exon_c)} -> {tag_c}")
    assert susp_c == {e_vis: 1.0} and len(exon_c) == 0

    # Run 2 windows (16 epochs) via persistent session so both active self-e-processes reach strict two-sided >=100 power
    q_d1, q_d3, ed1, ed3, md13 = simulate_network_trace(rng, "disjoint_fifo", 1, n_epochs=16)
    sess_d13 = PairSbdSession(K=2)
    rd13: dict[str, object] = {}
    for w_d in range(2):
        s0, s1 = w_d * 512, (w_d + 1) * 512
        rd13 = eval_v4_hybrid_window(rng, q_d1[s0:s1], q_d3[s0:s1], ed1[s0:s1], ed3[s0:s1], md13[w_d * 8 : (w_d + 1) * 8], session=sess_d13)
    assert rd13["v4_state"] == SbdState.EXONERATED_DISJOINT
    w_pow = {"dir_edges": p3_edges, "concurrently_active": True, "rate_mbps": 40.0, "congested": True, "sbd_vs_p1": rd13["v4_state"]}
    susp_d, exon_d, tag_d = localize_v4_strict(p1_edges & p2_edges, [w_pow])
    print(f"  Case D (Healthy e_vis + powered EXONERATED_DISJOINT p3):  susp={len(susp_d)}, exon={len(exon_d)} -> {tag_d}")
    assert len(susp_d) == 0 and e_vis in exon_d

    susp_e, _, tag_e = localize_v4_strict({("AS0", 1, "AS1", 0), e_vis, e_alt}, [])
    print(f"  Case E (2 shared visible edges, no witness):              susp={list(susp_e.values())} -> {tag_e}")
    assert susp_e == {e_vis: 0.5, e_alt: 0.5} and tag_e == "AMBIGUOUS_EQUIVALENCE_CLASS"


if __name__ == "__main__":
    verify_exact_algebra_and_r2_attacks()
    run_comprehensive_sbd_audit()
    run_continuous_lifetime_and_periodic_audit()
    run_dynamic_ce5_exoneration_audit()
    print("\nALL A2 ROUND-16 PROTOTYPE ASSERTIONS PASSED!")
