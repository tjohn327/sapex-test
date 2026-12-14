#!/usr/bin/env python3
"""
Phase A Prototype A1 (Round-6 Hardened):
Trend-Orthogonal Walsh Basis + Exact Per-Pair Anytime-Valid Randomization e-Process SBD.

Explicitly scopes Theorem 1 to FORWARD OWD telemetry (when RTT-only mode is used without
receiver timestamps, a shared congested reverse ACK path is genuinely causally coupled
through the reverse queue and is reported honestly as an observability boundary).

Addresses every Hostile ToN Audit Round-1..Round-5 defect:
  1. Algebraic orthogonality check: W_16 (popcount>=2, 11 rows) vs v3.2 raw H_16.
  2. Multi-path K in {2, 3, 4, 6} exact per-pair pool P_{i,j} = W_L minus {r_k : k != j} with
     strict disjointness assertion (pool_rows disjoint from nuisance_row_ids), exact
     E_H0[E] == 1.000000 zero-MC verification, Bonferroni alpha_pair = alpha / C(K, 2),
     and K=3 heterogeneous-rate noiseless H1 power verification!
  3. F_{e-1}-predictable congestion gating vs. broken in-epoch Lindley-convexity gating
     (reproduces Agent 1's E_H0[E]~1.54 break under in-epoch gating and proves predictable
     gating restores E_H0[E]=1.000 and lifetime FWER <= alpha!).
  4. Linear boundary-masked lag shifts (ZERO circular np.roll wraparound!) verified under
     strong 3*t linear drift AND true physical nonzero lags lag in {0, +1, +2} chips!
  5. Exact Clopper-Pearson one-sided 95% UB (pure-Python exact binomial tail bisection,
     identical accuracy for k=0 and k>0; zero Wald normal approx!).
  6. Conservative v3.2 baseline matching ns3/sapex_v3_core.h's random column permutation +
     L-1-K=13 null codes (omits slp max-selection & Stouffer from lines 4244/4342, strictly
     favorable to v3.2 under H0).
  7. Late-onset power audit (T=200) explicitly separating pre-onset FPs from post-onset detections
     and printing '--- (N/A)' whenever onset_ep == 0 (strict Invariant #8 eligible denominator!).
"""

from __future__ import annotations

import math
import numpy as np


def sylvester_hadamard(n: int) -> np.ndarray:
    h = np.array([[1.0]])
    while h.shape[0] < n:
        h = np.block([[h, h], [h, -h]])
    return h


def trend_orthogonal_indices(n: int) -> list[int]:
    """Walsh row indices m with popcount(m) >= 2: identically orthogonal to 1 and linear ramp t."""
    return [m for m in range(n) if bin(m).count("1") >= 2]


def exact_clopper_pearson_ub_1s(k: int, n: int, alpha: float = 0.05) -> float:
    """
    Exact one-sided (1 - alpha) Clopper-Pearson upper confidence bound for k successes in n trials:
    solves P(Binomial(n, p) <= k) = alpha via exact log-space binomial CDF bisection.
    For k=0 reduces identically to 1 - alpha^(1/n); for k=1, n=300 gives 1.571% (exact Beta(2,300)).
    """
    if n <= 0 or k >= n:
        return 1.0
    if k == 0:
        return 1.0 - (alpha ** (1.0 / n))

    def binom_cdf(p: float) -> float:
        if p <= 0.0:
            return 1.0
        if p >= 1.0:
            return 0.0
        lp = math.log(p)
        lq = math.log1p(-p)
        log_n_fact = math.lgamma(n + 1)
        tot = 0.0
        for i in range(k + 1):
            log_pmf = log_n_fact - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq
            tot += math.exp(log_pmf)
        return tot

    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if binom_cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def linear_detrend(y: np.ndarray) -> np.ndarray:
    n = len(y)
    t = np.arange(n, dtype=float)
    t = t - t.mean()
    y0 = y - y.mean()
    slope = np.dot(t, y0) / (np.dot(t, t) + 1e-18)
    return y0 - slope * t


def gram_schmidt_orthonormal(cols: list[np.ndarray]) -> np.ndarray:
    basis = []
    for v in cols:
        u = v.astype(float).copy()
        for b in basis:
            u -= np.dot(u, b) * b
        nrm = np.linalg.norm(u)
        if nrm > 1e-10:
            basis.append(u / nrm)
    if not basis:
        return np.zeros((len(cols[0]), 0))
    return np.column_stack(basis)


def linear_shift_with_mask(y: np.ndarray, mask: np.ndarray, lag: int) -> tuple[np.ndarray, np.ndarray]:
    """
    Non-circular linear shift by `lag` chips:
      y_shifted[n] = y[n + lag] if 0 <= n + lag < L else masked out (False)!
    Eliminates artificial circular np.roll wraparound discontinuities across linear drift.
    """
    L = len(y)
    if lag == 0:
        return y, mask
    ys = np.zeros(L, dtype=float)
    ms = np.zeros(L, dtype=bool)
    if lag > 0:
        ys[: L - lag] = y[lag:]
        ms[: L - lag] = mask[lag:]
    else:
        s = -lag
        ys[s:] = y[: L - s]
        ms[s:] = mask[: L - s]
    return ys, ms


def compute_v4_evalue_single_lag(
    y: np.ndarray,
    mask: np.ndarray,
    H: np.ndarray,
    target_row: int,
    target_sign: float,
    pool_rows: list[int],
    nuisance_rows: list[int],
    nuisance_vectors: list[np.ndarray] | None = None,
    lambdas: tuple[float, ...] = (0.9, 1.8),
    sig_floor: float = 0.08,
) -> float:
    """
    Exact finite-sample per-pair randomization e-value for a single lag.
    Strict F1 invariant:
      pool_rows = W_L minus {all active rows except target_row}
      nuisance_rows = {all active rows except target_row}
      assert set(pool_rows).isdisjoint(nuisance_rows)
    Projects y and pool_rows onto span{1, t, nuisance_vectors}_perp on observed mask.
    """
    assert target_row in pool_rows, "target_row must be in pool_rows!"
    assert not (set(pool_rows) & set(nuisance_rows)), "F1 violation: nuisance row inside pool_rows!"

    idx = np.where(mask)[0]
    L_obs = len(idx)
    if L_obs < 6:
        return 1.0

    y_obs = y[idx]
    y_c = y_obs - float(np.mean(y_obs))
    t_obs = idx.astype(float) - np.mean(idx)
    nvecs = nuisance_vectors if nuisance_vectors is not None else [H[r] for r in nuisance_rows]
    nuisance = [np.ones(L_obs), t_obs] + [c[idx] for c in nvecs]
    Q_n = gram_schmidt_orthonormal(nuisance)

    y_perp = y_c - Q_n @ (Q_n.T @ y_c) if Q_n.shape[1] > 0 else y_c

    H_pool = H[pool_rows][:, idx]
    Q_pool = H_pool - (H_pool @ Q_n) @ Q_n.T if Q_n.shape[1] > 0 else H_pool
    norms = np.linalg.norm(Q_pool, axis=1)
    safe_norms = np.where(norms > 1e-8, norms, 1.0)
    Q_unit = np.where(norms[:, None] > 1e-8, Q_pool / safe_norms[:, None], 0.0)
    arr = Q_unit @ y_perp
    target_pos = pool_rows.index(target_row)

    rms = math.sqrt(float(np.mean(arr * arr)) + sig_floor * sig_floor)
    z_pool = arr / rms
    z_obs = target_sign * float(z_pool[target_pos])

    e_total = 0.0
    for lam in lambdas:
        m_shift = max(lam * abs(z_obs), float(np.max(lam * np.abs(z_pool))))
        num = math.exp(lam * z_obs - m_shift)
        den = float(np.mean(0.5 * (np.exp(lam * z_pool - m_shift) + np.exp(-lam * z_pool - m_shift))))
        e_total += num / max(den, 1e-300)
    return e_total / len(lambdas)


class StartTimeMixtureEProcess:
    """
    Exact O(1) start-time mixture supermartingale with w_s = 1 / (s * (s + 1)).
    Note: No unbudgeted resets! Any connection-lifetime reset must consume budgeted alpha_r
    with sum_r alpha_r <= alpha.
    """

    def __init__(self) -> None:
        self.t = 0
        self.A = 0.0
        self.R = 1.0

    def update(self, e_val: float) -> float:
        self.t += 1
        w_t = 1.0 / (self.t * (self.t + 1))
        self.R = 1.0 / (self.t + 1)
        self.A = e_val * (self.A + w_t)
        return self.A + self.R

    @property
    def wealth(self) -> float:
        return self.A + self.R


def faithful_v32_epoch_confirm(
    y_i: np.ndarray,
    y_j: np.ndarray,
    H: np.ndarray,
    col_perm: np.ndarray,
    row_i: int,
    s_i: float,
    row_j: int,
    s_j: float,
    null_rows: list[int],
    z_th: float = 2.75,
) -> bool:
    """
    Faithful reproduction of ns3/sapex_v3_core.h:4157-4343:
      - Random column permutation H[r][col_perm]
      - All remaining L-1-K null rows (13 null codes for L=16, K=2)
      - LinearDetrend() on raw H_16
    """
    yi_d = linear_detrend(y_i)
    yj_d = linear_detrend(y_j)
    L = len(y_i)

    def dir_z(yd: np.ndarray, target_row: int, target_sign: float) -> float:
        c_t = target_sign * H[target_row, col_perm]
        s_obs = float(np.dot(yd, c_t)) / L
        ns2 = 0.0
        for nr in null_rows:
            nv = float(np.dot(yd, H[nr, col_perm])) / L
            ns2 += nv * nv
        sig = max(0.08, math.sqrt(ns2 / len(null_rows)))
        return s_obs / sig

    zij = dir_z(yi_d, row_j, s_j)
    zji = dir_z(yj_d, row_i, s_i)
    return (zij >= z_th) and (zji >= z_th)


def verify_exact_k_multipath_and_algebra() -> None:
    print("=== 1. Algebraic Orthogonality & Exact Zero-MC K=2..6 Per-Pair Expectation (CE-1, F1) ===")
    L = 16
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)  # 11 rows
    t = np.arange(L, dtype=float)
    t_u = (t - t.mean()) / np.linalg.norm(t - t.mean())
    o_u = np.ones(L) / math.sqrt(L)
    P_lin = np.eye(L) - np.outer(o_u, o_u) - np.outer(t_u, t_u)

    cov_v4 = (H[W] @ P_lin @ H[W].T) / L
    max_leak = float(np.max(np.abs(cov_v4 - np.diag(np.diag(cov_v4)))))
    print(f"  v4.0 W16 ({len(W)} rows, popcount>=2): max |off-diag cov| = {max_leak:.2e}  [EXACT]")
    assert max_leak < 1e-14

    # Exact zero-MC enumeration of E_H0[E_{1<-2} | y_1, r_1, r_3..r_K] for K = 2, 3, 4, 6
    rng = np.random.default_rng(7)
    y_adv = 40.0 + 3.0 * t + rng.pareto(1.5, L) * 5.0  # arbitrary non-Gaussian + drift
    mask_miss = np.ones(L, dtype=bool)
    mask_miss[[2, 7, 13]] = False  # 3 missing chips too!

    for K in [2, 3, 4, 6]:
        fixed_other = W[: K - 1]  # r_1, r_3..r_K
        pool = [r for r in W if r not in fixed_other]  # exact per-pair pool P_{1,2}
        # Inject HUGE interference on all other active codes r_1, r_3..r_K!
        y_k = y_adv.copy()
        for idx_o, ro in enumerate(fixed_other):
            y_k += (10.0 + 5.0 * idx_o) * H[ro]
        vals = []
        for rj in pool:
            for sj in (-1.0, 1.0):
                vals.append(compute_v4_evalue_single_lag(y_k, mask_miss, H, rj, sj, pool, fixed_other))
        exact_mean = float(np.mean(vals))
        print(f"  Exact zero-MC E_H0[E] (K={K}, |pool|={len(pool)}, 3 missing chips + drift + heavy-tail): {exact_mean:.12f}")
        assert abs(exact_mean - 1.0) < 1e-12, f"F1 exact E_H0 violated for K={K}: {exact_mean}"

    # Verify Agent 1 F1(b): K=3 heterogeneous-rate noiseless H1 (amp3=10 on r3, amp2=3 on r2)
    r1, r2, r3 = W[0], W[1], W[2]
    pool_12 = [r for r in W if r not in (r1, r3)]
    y_het = 20.0 + 2.0 * t + 10.0 * H[r1] + 10.0 * H[r3] + 3.0 * H[r2]
    e_h1 = compute_v4_evalue_single_lag(y_het, np.ones(L, dtype=bool), H, r2, 1.0, pool_12, [r1, r3])
    print(f"  K=3 noiseless het-rate H1 (amp3=10, amp2=3): E_H1[E_{'{1<-2}'}] = {e_h1:.3f} (was 0.867<1 in broken R1!)")
    assert e_h1 > 10.0, f"Expected strong H1 e-value with r3 projected out, got {e_h1}"


def verify_predictable_vs_inepoch_gating() -> None:
    print("\n=== 2. F_{e-1}-Predictable Gating vs. In-Epoch Lindley Convexity Trap (Agent 1 F2) ===")
    rng = np.random.default_rng(20260501)
    L = 16
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)

    # Reconstruct Agent 1's exact marginal queue convexity trap:
    # Path j has Lindley queue Q(t+1)=max(0, Q(t)+delta_j) hovering near Q=0;
    # Path i is a completely DISJOINT path with red-spectrum AR(1) phi=0.85 noise!
    def simulate_path_j_mean_q(code: np.ndarray) -> float:
        q = 0.0
        qs = []
        for n in range(L):
            for _ in range(4):
                # Marginal drain: only low-sequency rows sustain runs long enough to exceed mean_q >= 1.8!
                q = max(0.0, q + 1.2 * code[n] - 0.55)
                qs.append(q)
        return float(np.mean(qs))

    in_epoch_es = []
    pred_es = []
    prev_congested = True
    for _ in range(5000):
        perm = rng.permutation(W).tolist()
        ri, rj = perm[0], perm[1]
        si = float(rng.choice([-1.0, 1.0]))
        sj = float(rng.choice([-1.0, 1.0]))
        # Disjoint AR(1) noise on path i
        x = np.zeros(L)
        for k in range(1, L):
            x[k] = 0.85 * x[k - 1] + rng.normal(0.0, 2.0)
        y_i = 20.0 + x + 5.0 * si * H[ri]
        pool_i = [r for r in W if r != ri]
        e_val = compute_v4_evalue_single_lag(y_i, np.ones(L, dtype=bool), H, rj, sj, pool_i, [ri])

        cur_congested = simulate_path_j_mean_q(sj * H[rj]) >= 1.8
        if cur_congested:
            in_epoch_es.append(e_val)
        if prev_congested:
            pred_es.append(e_val)
        prev_congested = cur_congested

    mean_in = float(np.mean(in_epoch_es))
    mean_pred = float(np.mean(pred_es))
    print(f"  Broken in-epoch gate (mean(q_j)>=1.8):   E_H0[E] = {mean_in:.4f} (n={len(in_epoch_es)}) [LINDLEY BIAS!]")
    print(f"  Fixed F_{{e-1}}-predictable gate:          E_H0[E] = {mean_pred:.4f} (n={len(pred_es)}) [EXACT SUPERMARTINGALE!]")
    assert mean_in > 1.20, f"Expected in-epoch Lindley convexity bias, got {mean_in}"
    assert abs(mean_pred - 1.0) < 0.08, f"Predictable gate bias detected: {mean_pred}"


def generate_disturbance(rng: np.random.Generator, kind: str, L: int) -> tuple[np.ndarray, np.ndarray]:
    t = np.arange(L, dtype=float)
    if kind == "gaussian_drift":
        return 50.0 + 3.0 * t + rng.normal(0.0, 2.0, L), 20.0 - 2.5 * t + rng.normal(0.0, 2.0, L)
    if kind == "ar1_colored":
        def ar1() -> np.ndarray:
            x = np.zeros(L)
            for k in range(1, L):
                x[k] = 0.85 * x[k - 1] + rng.normal(0.0, 2.0)
            return 40.0 + 1.5 * t + x
        return ar1(), ar1()
    if kind == "pareto_heavy":
        s1 = rng.pareto(1.5, L) * rng.choice([-1.0, 1.0], L) * 3.0
        s2 = rng.pareto(1.5, L) * rng.choice([-1.0, 1.0], L) * 3.0
        return 30.0 + s1, 30.0 + s2
    if kind == "sync_identical_burst":
        burst = np.zeros(L)
        burst[4:10] = 35.0
        burst += rng.pareto(1.8, L) * 4.0 + rng.normal(0.0, 1.0, L)
        return burst.copy(), burst.copy()
    raise ValueError(kind)


def run_null_lifetime_audit() -> None:
    print("\n=== 3. Lifetime T=500 FWER Audit (K=2 & K=4 Bonferroni, Exact Clopper-Pearson, Faithful v3.2) ===")
    rng = np.random.default_rng(20260502)
    L = 16
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)
    alpha = 0.05
    n_conns = 200
    T_epochs = 500

    # K=2 scenarios vs faithful v3.2 (13 null codes + column permutation!)
    scenarios = [
        ("K=2 gaussian_drift", 2, "gaussian_drift", False, False),
        ("K=2 ar1_colored", 2, "ar1_colored", False, False),
        ("K=2 pareto_heavy", 2, "pareto_heavy", False, False),
        ("K=2 sync_identical_burst", 2, "sync_identical_burst", False, False),
        ("K=2 sync_burst+25%miss+5linlag", 2, "sync_identical_burst", True, True),
        ("K=4 ar1_colored (6 pairs, Bonf)", 4, "ar1_colored", False, False),
    ]

    print(f"  Config: T={T_epochs} epochs/conn, n={n_conns} conns/row, target lifetime FWER alpha={alpha:.2f}")
    print(f"  {'Scenario':<34} | {'E_H0[E]':>7} | {'v3.2(faith)':>11} | {'v4.0 k/n (FPR)':>16} | {'1s 95% CP UB':>12}")
    print("  " + "-" * 94)

    for label, K, kind, drop_chips, use_lags in scenarios:
        n_pairs = K * (K - 1) // 2
        thresh = n_pairs / alpha  # Bonferroni over C(K,2) pairs!
        e_samples = []
        v32_fp = 0
        v4_fp = 0

        for _ in range(n_conns):
            procs = {(i, j): StartTimeMixtureEProcess() for i in range(K) for j in range(K) if i != j}
            hit_v32 = False
            hit_v4 = False

            for ep in range(T_epochs):
                perm = rng.permutation(W).tolist()
                act_rows = perm[:K]
                signs = rng.choice([-1.0, 1.0], size=K)

                # Generate K disjoint forward-OWD trajectories
                ys = []
                masks = []
                if K == 2:
                    w0, w1 = generate_disturbance(rng, kind, L)
                    ws = [w0, w1]
                else:
                    ws = [generate_disturbance(rng, kind, L)[0] for _ in range(K)]

                for i in range(K):
                    ys.append(ws[i] + 10.0 * signs[i] * H[act_rows[i]])
                    if drop_chips:
                        mk = rng.random(L) > 0.25
                        if mk.sum() < 8:
                            mk[:8] = True
                        masks.append(mk)
                    else:
                        masks.append(np.ones(L, dtype=bool))

                for i in range(K):
                    for j in range(i + 1, K):
                        nuis_ij = [act_rows[k] for k in range(K) if k != j]
                        pool_ij = [r for r in W if r not in nuis_ij]
                        nuis_ji = [act_rows[k] for k in range(K) if k != i]
                        pool_ji = [r for r in W if r not in nuis_ji]

                        if use_lags:
                            lag_weights = [(0, 0.32), (-1, 0.17), (1, 0.17), (-2, 0.17), (2, 0.17)]
                            e_ij = 0.0
                            e_ji = 0.0
                            for lag, wt in lag_weights:
                                yi_s, mi_s = linear_shift_with_mask(ys[i], masks[i], lag)
                                nvecs_ij = [linear_shift_with_mask(H[r], np.ones(L, dtype=bool), lag)[0] for r in nuis_ij]
                                e_ij += wt * compute_v4_evalue_single_lag(yi_s, mi_s, H, act_rows[j], float(signs[j]), pool_ij, nuis_ij, nvecs_ij)

                                yj_s, mj_s = linear_shift_with_mask(ys[j], masks[j], -lag)
                                nvecs_ji = [linear_shift_with_mask(H[r], np.ones(L, dtype=bool), -lag)[0] for r in nuis_ji]
                                e_ji += wt * compute_v4_evalue_single_lag(yj_s, mj_s, H, act_rows[i], float(signs[i]), pool_ji, nuis_ji, nvecs_ji)
                        else:
                            e_ij = compute_v4_evalue_single_lag(ys[i], masks[i], H, act_rows[j], float(signs[j]), pool_ij, nuis_ij)
                            e_ji = compute_v4_evalue_single_lag(ys[j], masks[j], H, act_rows[i], float(signs[i]), pool_ji, nuis_ji)

                        if ep < 10 and i == 0 and j == 1:
                            e_samples.append(e_ij)

                        m_ij = procs[(i, j)].update(e_ij)
                        m_ji = procs[(j, i)].update(e_ji)
                        if min(m_ij, m_ji) >= thresh:
                            hit_v4 = True

                # Faithful v3.2 comparison for K=2 (column permutation + all 13 null codes!)
                if K == 2 and not hit_v32:
                    col_perm = rng.permutation(L)
                    r32_i, r32_j = 1, 2
                    n32 = list(range(3, L))  # 13 null codes as in ns3/sapex_v3_core.h!
                    y32_i = ws[0] + 10.0 * signs[0] * H[r32_i, col_perm]
                    y32_j = ws[1] + 10.0 * signs[1] * H[r32_j, col_perm]
                    if faithful_v32_epoch_confirm(y32_i, y32_j, H, col_perm, r32_i, float(signs[0]), r32_j, float(signs[1]), n32, z_th=2.75):
                        hit_v32 = True

            if hit_v32:
                v32_fp += 1
            if hit_v4:
                v4_fp += 1

        ub_1s = 100.0 * exact_clopper_pearson_ub_1s(v4_fp, n_conns, alpha=0.05)
        v32_str = f"{100.0*v32_fp/n_conns:10.2f}%" if K == 2 else "       N/A "
        print(
            f"  {label:<34} | {np.mean(e_samples):7.4f} | {v32_str} | "
            f"{v4_fp:3d}/{n_conns:<3d} ({100*v4_fp/n_conns:5.2f}%) | {ub_1s:11.2f}%"
        )
        assert v4_fp / n_conns <= alpha, f"v4.0 exceeded lifetime FWER {alpha} on {label}!"


def run_power_lag_and_late_onset_audit() -> None:
    print("\n=== 4. Detection Power: Physical Nonzero Lags (lag=0,+1,+2) & Late-Onset (T=200, Separate Pre-FP) ===")
    rng = np.random.default_rng(20260503)
    L = 16
    H = sylvester_hadamard(L)
    W = trend_orthogonal_indices(L)
    alpha = 0.01
    thresh = 1.0 / alpha  # 100.0
    n_trials = 150

    # Test true physical nonzero lags under strong 3*t linear drift + AR(1) noise (fixes F3!)
    configs = [
        ("Shared lag=0,  SNR=2.0 (AR1+drift)", 0, 0, 2.0, 20, False),
        ("Shared lag=+1, SNR=2.0 (5-linlag, drift)", 0, 1, 2.0, 25, True),
        ("Shared lag=+2, SNR=2.0 (5-linlag, drift)", 0, 2, 2.0, 30, True),
        ("Shared lag=+1, SNR=2.0 (25%miss+5linlag)", 0, 1, 2.0, 30, True),
        ("LATE-ONSET T=200, lag=0, SNR=2.0", 200, 0, 2.0, 25, False),
        ("LATE-ONSET T=200, lag=+1, SNR=2.0", 200, 1, 2.0, 30, True),
    ]

    print(f"  Config: lifetime alpha={alpha:.2f} (1/alpha={thresh:.0f}), n={n_trials} trials/row")
    print(f"  {'Scenario':<42} | {'PreFP (1s95UB)':>15} | {'Recall':>7} | {'Med Ep':>6} | {'p95 Ep':>6}")
    print("  " + "-" * 88)

    for label, onset_ep, phys_lag, snr, max_det, use_lags in configs:
        use_miss = "25%miss" in label
        pre_fps = 0
        det_lags = []
        for _ in range(n_trials):
            mp_ij = StartTimeMixtureEProcess()
            mp_ji = StartTimeMixtureEProcess()
            aborted_pre = False
            det_ep = None

            for ep in range(onset_ep + max_det):
                perm = rng.permutation(W).tolist()
                ri, rj = perm[0], perm[1]
                si = float(rng.choice([-1.0, 1.0]))
                sj = float(rng.choice([-1.0, 1.0]))
                w_i, w_j = generate_disturbance(rng, "ar1_colored", L)
                t = np.arange(L, dtype=float)
                w_i = w_i + 3.0 * t
                w_j = w_j - 2.5 * t

                amp = (snr * 2.0) if ep >= onset_ep else 0.0
                # Physical non-circular shifted cross-response:
                # Path i observes path j's modulation delayed by +phys_lag chips (y_i[n] += amp * c_j[n - phys_lag])
                # Path j observes path i's modulation advanced by -phys_lag chips (y_j[n] += amp * c_i[n + phys_lag])
                cross_on_i = np.zeros(L)
                cross_on_j = np.zeros(L)
                if amp > 0.0:
                    if phys_lag == 0:
                        cross_on_i = amp * sj * H[rj]
                        cross_on_j = amp * si * H[ri]
                    else:
                        cross_on_i[phys_lag:] = amp * sj * H[rj, : L - phys_lag]
                        cross_on_j[: L - phys_lag] = amp * si * H[ri, phys_lag:]

                y_i = w_i + 10.0 * si * H[ri] + cross_on_i
                y_j = w_j + 10.0 * sj * H[rj] + cross_on_j

                if use_miss:
                    mi = rng.random(L) > 0.25
                    mj = rng.random(L) > 0.25
                    if mi.sum() < 8:
                        mi[:8] = True
                    if mj.sum() < 8:
                        mj[:8] = True
                else:
                    mi = np.ones(L, dtype=bool)
                    mj = np.ones(L, dtype=bool)

                pool_i = [r for r in W if r != ri]
                pool_j = [r for r in W if r != rj]

                if use_lags:
                    lag_weights = [(0, 0.32), (-1, 0.17), (1, 0.17), (-2, 0.17), (2, 0.17)]
                    e_ij = 0.0
                    e_ji = 0.0
                    for lag, wt in lag_weights:
                        yi_s, mi_s = linear_shift_with_mask(y_i, mi, lag)
                        self_i_s, _ = linear_shift_with_mask(H[ri], np.ones(L, dtype=bool), lag)
                        e_ij += wt * compute_v4_evalue_single_lag(yi_s, mi_s, H, rj, sj, pool_i, [ri], [self_i_s])

                        yj_s, mj_s = linear_shift_with_mask(y_j, mj, -lag)
                        self_j_s, _ = linear_shift_with_mask(H[rj], np.ones(L, dtype=bool), -lag)
                        e_ji += wt * compute_v4_evalue_single_lag(yj_s, mj_s, H, ri, si, pool_j, [rj], [self_j_s])
                else:
                    e_ij = compute_v4_evalue_single_lag(y_i, mi, H, rj, sj, pool_i, [ri])
                    e_ji = compute_v4_evalue_single_lag(y_j, mj, H, ri, si, pool_j, [rj])

                m_ij = mp_ij.update(e_ij)
                m_ji = mp_ji.update(e_ji)
                if min(m_ij, m_ji) >= thresh:
                    if ep < onset_ep:
                        aborted_pre = True
                        pre_fps += 1
                        break
                    else:
                        det_ep = (ep - onset_ep) + 1
                        break

            if not aborted_pre and det_ep is not None:
                det_lags.append(det_ep)

        valid_n = max(1, n_trials - pre_fps)
        rec = 100.0 * len(det_lags) / valid_n
        med = float(np.median(det_lags)) if det_lags else float("nan")
        p95 = float(np.percentile(det_lags, 95)) if det_lags else float("nan")
        if onset_ep == 0:
            # Invariant #8: zero eligible pre-onset opportunities when signal starts at ep=0!
            pre_col = f"{'--- (N/A)':>15}"
        else:
            pre_ub = 100.0 * exact_clopper_pearson_ub_1s(pre_fps, n_trials, alpha=0.05)
            pre_col = f"{pre_fps:2d}/{n_trials:<3d} ({pre_ub:4.2f}%)"
        print(f"  {label:<42} | {pre_col} | {rec:6.1f}% | {med:6.1f} | {p95:6.1f}")
        assert rec >= 95.0, f"Low recall on {label}: {rec:.1f}%"


if __name__ == "__main__":
    verify_exact_k_multipath_and_algebra()
    verify_predictable_vs_inepoch_gating()
    run_null_lifetime_audit()
    run_power_lag_and_late_onset_audit()
    print("\nALL A1 ROUND-6 PROTOTYPE ASSERTIONS PASSED!")
