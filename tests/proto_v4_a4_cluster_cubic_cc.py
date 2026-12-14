#!/usr/bin/env python3
"""
Phase A Prototype A4 (Round-15 Hardened):
  1. Unified ZERO-ORACLE Plane C Congestion Controller (`P5` Online-Lag-Aligned Work-Conserving
     `1x-BDP` Non-HoL Little's-Law IETF Cluster BBRv3 <-> `P4` Exact RFC 9438 Cluster CUBIC) inside
     a 100% 1-RTT ACK-Delayed, Packet-Conserving, Multi-Flow Bottleneck Simulator:
       - ZERO simulator oracle mode switches, ZERO pre-seeded `min_rtt_seen_s` (initialized to 1e9),
         and ZERO zero-delay queue leaks.
       - Zero-Oracle Online Post-Bottleneck Lag-Aligned Departure Conservation (`estimate_post_lag_online`):
         learns `L_hat_i = tau_post_i - min_k tau_post_k` online from ACK queueing-delay cross-correlation
         for BOTH heterogeneous-RTT (`[10,200]ms`) AND equal-RTT asymmetric-`pre_frac` (`[200,200]ms`,
         `pre_frac=[0.0, 0.9]`), wired directly into BOTH Sec 0 and Sec 1!
       - Work-Conserving `1x-BDP` Non-HoL Per-Subflow Cwnd Credit + Floor-1-First Hamilton Integer Split
         under the Single Cluster Pacing Cap: exact packet-conserving `sum(sf_cwnds) == round(cluster_cwnd)`
         (zero overshoot, `CE-R6-5`) and exact `1x-BDP` (`sf_cwnds[j] / cwnd_gain`) pipe-fill credit for
         under-committed fast subflows while preserving slow-peer conservation!
       - RTT-Scaled Analytical RFC 9438 Ceiling-Confirmed Doubling Horizon `P4 -> P5` Quiescence
         (`S1-P0-3`, `S2-R7-P0-2`) + Exact Continuity BBRv3 Handoff (`R11`): runs `real_bbr_update` ONLY
         while in `P5`, uses Linux `tcp_bbr.c`'s `0.99` Cruise pacing margin (`bbr_pacing_margin_percent=1`),
         requires a full CUBIC epoch (`>= max(2.0, 12*RTT, k_prev)`) to confirm steady P4 ceiling, gates
         low-queue exit on `q_now_s < min(0.25 * max(q_peak_at_loss_s, 0.004), tau_rate_eff)` (`FA-6`,
         guaranteeing `tau_curr_eff < 2 * tau_rate_eff` so `cwnd_gain` never saturates on deep buffers!),
         scales quiescence floor to `max(15.0, 120*RTT, 2.5*k_hi)`, provides a `4x` empty-pipe (`q < 2ms`)
         unconfirmed escape, and seeds `est_bw = pre_exit_cwnd / tau_curr_eff`, `cwnd_gain = clamp(tau_curr/tau_min, 1, 2)`
         (`cwnd_0 == pre_exit_cwnd` algebraically across ALL buffer depths!), starting in `0.75x` Drain
         if `q_now_s > 2 ms` else `0.99x` Cruise!
       - Faithful IETF `draft-ietf-ccwg-bbr` §4.3.3.6 `RealBbrState` (`loss_aware=True` BBRv3 &
         `loss_aware=False` Linux BBRv1; zero-ACK round guard `if tot_round == 0: st.round_start_s = now_s; return False`
         preserving WAN/LEO/GEO Startup at `RTT > 150 ms`, `P0-A4-4`, jittered `U[8, 12] s` ProbeRTT cadence breaking
         deterministic lockstep, ProbeRTT-frozen `2.0 s` `p_share_ewma`; documents shallow-buffer BBRv1
         Ware-2019 & lossy BBRv3 parity bounds).
  2. Full-60s Link-Rate Scale-Free `ScaleFreeP3Tracker` + Affirmative Finite-Lease `P3LossGuard` +
     Rate-Independent Time-Binned Local Change-Point `P2` Handover Reset:
       - `40 ms` (min >= 100 pkts, <= 250 bins/10s) time-binned baseline `min_fwd_owd` + uncensored
         16-window 2nd-difference MAD `sigma_med` + bit-exact (`0.000e+00` diff) `on_ack_batch`.
       - `P3LossGuard` (Round-15 Invariant #3 Zero-Oracle Affirmative Finite-Lease Guard): starts CONSERVATIVE
         (`wireless_exonerated = False`); uses a true O(1) 50-ms time-binned sliding window (`8000 ms` history),
         rate-independent `2 ms` temporal stride on `block_hist(maxlen=256)` (`>= 510 ms` span at `10 Gbps+`,
         `S1-R14-FA2`), online signed quartz-drift-compensated `10 s` sliding `min_fwd_owd` (`sec_min_hist` `maxlen=32`
         500-ms bins, `>= 8` bins / `span >= 3.0 s`, signed slope `abs(slp) in [0.005, 0.16]` clamped to `[-0.15, +0.15]`
         ms/s when `res_mad <= 0.10 ms` & `R^2 >= 0.88`, compensating both `+50..+120 ppm` baseline aging and `-50..-100 ppm`
         `q_dropped`, with documented `4 s` cold-start/post-handover lock-in window, `P0-A4-2`, `S1-R14-FA4`, `S2-R14-FA3`),
         and online `tr.est_pkt_ser_ms` (`S2-B6`, cleared on `reset_handover`, zero ground-truth `pkt_ser_ms`
         param); exonerates wireless (`>= 1%` scope, including `100-150 ms` WAN/LEO cold-start, `S2-B3`) ONLY
         on `d >= 4, n >= 100, p_hat >= 0.6%, p_lo >= 0.35%` followed by a `0.50x` drain probe (`target_pkts=800`
         if `p_hat < 1.5%` else `600`, `dur_ms <= 18000` if `< 90 pps`, `<= 15000` if `< 140 pps`, `<= 8000` if
         `< 220 pps`, else `3500`) counting ONLY empty-pipe drops (`is_low_q`, `FA-5`/`S2-B2`) with `not q_dropped,
         not q_high, not q_standing` (clock-drift-detrended `|slp| <= 0.15 ms/s`, fail-closed `len(p_half) < 12`,
         Nyquist-aliasing-guarded `dt5_med >= 40 ms & mad_tot >= 1.15 ms & win_raw >= 0.80 ms`, Robust ANOVA +
         Lindley autocorrelation guard, `S2-R12-P0-B1`, `P0-A4-1/2`, `S2-R13-B2/B3`), `early_exon` (`len(p_half) >= 48,
         N_d >= 260`) & `early_keep` (`len(p_half) >= 48, N_d >= 480`), `N_d >= 100, L_d >= min_d_init` (`3` for
         `N_d >= 350` at `>= 0.50%`, else `4` at `>= 0.60%`), `p_drain >= max(min_p_init, (0.35 if N_d >= 350 else
         0.45)*p_pre_lo), p_val >= 0.002`; clears RFC 3522 Eifel undo state via `_clear_pre_ex()` /
         `consume_eifel_undo(ms)` on ANY high-q/burst cut, failed probe, `abort_probe`, `10 s` idle TTL expiry
         (`28 s` hard cap, `FA-6`/`S2-B3`), lease expiry, or post-undo consumption (`FA-3` & `FA-10`); enforces a
         mandatory finite `15 s` lease + hard `<= 17.5 s` lease+grace cap (`lease_hard_cap_ms = t_grant + 17500`,
         1-shot P2-preemption grace clamped to `min(ms + 2500, lease_hard_cap_ms)` and unconditionally revoked via
         `_apply_bounded_lease_grace_or_revoke` on any `abort_probe`, `reset_handover`, or `blocked=True` at
         `ms >= lease_hard_cap_ms`, `P0-A4-3`/`S3-B3`), unconditionally expiring on `n_r < 200` (`FA-8`),
         `d_r == 0` (`FA-9`), or `wilson_upper_95(d_r, n_r) < 0.005`, else running affirmative `0.50x` renewal
         (`target_pkts=1200` if `p_hat < 1.5%` else `800`, `not q_dropped, not q_high, not q_standing` on post-drain half, `N_d >= 100, L_d >= 2,
         p_drain >= max(0.0020, 0.20*p_pre_lo), p_val >= 0.0002` — default is REVOKE!) plus empty-pipe-gated
         closed-loop dominance (`cwnd >= 2x ex_cwnd`) and loss-surge (`1.8x ex_p_hi`) checks and catastrophic
         `>= 50%` burst fail-safe (`consec >= 12` or `win32 >= 16`).
       - Plane B `P2` Handover Reset (Round-14 Strict Plane B > Plane C Precedence): NEVER blocked by `P3`
         probes; tracks BOTH forward (`min_fwd_owd`) AND reverse (`min_rev_owd`, `S1-FA-9`) baselines via 10 s
         sliding windows (bounding 50 ppm quartz drift to `< 0.5 ms` on both directions); runs passive
         `_find_reversible_changepoint` scan on rate-independent 1-ms `owd_bins(maxlen=1200)` BEFORE launching a
         `0.50x` drain probe or aborting P3 (`FA-12`), requires strict post-drain `d_fwd_base >= 3.0 ms` (`FA-11`),
         reversible symmetry (`d_ef, imm_ef, raw_er >= 4.5 ms`, `gap <= max(45 ms, 4*med_sp)`), capped reset
         `new_b = min(df_med, min_fwd_owd + max(step_est, 5.0))`, and strict FIFO Queue-Drain Conservation +
         Post-Pause Floor Continuity fallback for CUBIC post-cut pauses (`8..60 ms`).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
import numpy as np


D2_MAD_SCALE = math.sqrt(6.0) * 0.6744897501960817
EXACT_5MED_SD = 0.5356  # Exact sqrt(Var(median of 5 i.i.d. N(0,1))) = sqrt(0.286834) = 0.535569


class DelayedMinWindow:
    """Exact O(1)-amortized sliding minimum over `[ms - max_age_ms, ms - min_age_ms]`."""

    def __init__(self, min_age_ms: int = 200, max_age_ms: int = 1000) -> None:
        self.min_age_ms = min_age_ms
        self.max_age_ms = max_age_ms
        self.pending: deque[tuple[int, float]] = deque()
        self.mono: deque[tuple[int, float]] = deque()
        self.last_floor: float = 1e9

    def push(self, ms: int, val: float) -> float:
        self.pending.append((ms, val))
        while self.pending and (ms - self.pending[0][0]) >= self.min_age_ms:
            tm, v = self.pending.popleft()
            if (ms - tm) <= self.max_age_ms:
                while self.mono and self.mono[-1][1] >= v:
                    self.mono.pop()
                self.mono.append((tm, v))
        while self.mono and (ms - self.mono[0][0]) > self.max_age_ms:
            self.mono.popleft()
        if self.mono:
            self.last_floor = self.mono[0][1]
        return self.last_floor


class ScaleFreeP3Tracker:
    """
    True Link-Rate Scale-Free Zero-Oracle P3 Tracker (20 Mbps .. 10 Gbps+, Full 60s Stationary Safe, Round-15):
      1. Single `10 s` sliding time-binned `40 ms` (min >= 100 pkts -> <= 250 bins/10s) baseline `min_fwd_owd`
         with online signed quartz-drift compensation (`sec_min_hist(maxlen=32)` 500-ms lower-envelope bins,
         `>= 8` bins / `span >= 3.0 s`, `abs(slp) in [0.005, 0.16]` clamped to `[-0.15, +0.15] ms/s` when
         `res_mad <= 0.10 ms` & `R^2 >= 0.88`, `P0-A4-2`, `S1-R14-FA4`, `S2-R14-FA3`): bounds Fisher-Tippett floor
         bias, compensates `±50..±120 ppm` quartz clock drift after `~4 s` lock-in (bounding slow-ramp shift to
         `<= 1.5 ms` over 10 s), lets Plane B P2 age out small/unidirectional `< 7.5 ms` reroutes within `<= 10 s`,
         and preserves exact 5-sigma wireless tail headroom at `1000M..10G` (while standing wired queues are caught
         clock-drift-invariantly across `20M..10G` via the `2 ms`-strided `block_hist` Robust ANOVA + Lindley
         autocorrelation + Nyquist-aliasing `q_standing` guard in `P3LossGuard`!).
      2. Uncensored 16-window (`>= 50 ms`, `>= 12` d2 samples) 2nd-difference MAD median `sigma_med`:
         exact 5-pkt Gaussian median SD `0.5356 * sigma_raw`, zero drop-corner blowup, 50% breakdown.
      3. Zero-oracle online `est_pkt_ser_ms` from 10 s sliding peak ACK delivery rate across completed
         40-ms bins (`min(1.0, 1000.0 / max(peak_pps, 1000.0))`), cleared on `reset_handover` (`S1-FA-6`),
         eliminating ground-truth `cap_pps` input completely.
      4. Bit-exact (`0.000e+00` diff) `on_ack_batch` acceleration for high-rate ticks.
    """

    def __init__(self, init_med_fwd: float = 10.0) -> None:
        self.fwd_ring: deque[float] = deque(maxlen=5)
        self.base_start_ms: int = -1
        self.base_bin: list[float] = []
        self._base_chunks: list[np.ndarray] = []
        self._base_len: int = 0
        self.base_hist: deque[tuple[int, float]] = deque()
        self.sec_cur_id: int = -1
        self.sec_cur_ms: int = 0
        self.sec_cur_min: float = 1e9
        self.sec_min_hist: deque[tuple[int, float]] = deque(maxlen=32)
        self.est_drift_ms_per_s: float = 0.0
        self.rate_hist: deque[tuple[int, float]] = deque()
        self.est_pkt_ser_ms: float = 0.50  # Universal zero-oracle cold-start (2000 pps default)
        self.min_fwd_owd: float = 1e9
        self.last_med_fwd: float = init_med_fwd
        self.j_blk: list[float] = []
        self.m1: float | None = None
        self.m2: float | None = None
        self.d2_cur: list[float] = []
        self._d2_chunks: list[np.ndarray] = []
        self._d2_len: int = 0
        self.d2_win_start_ms: int = -1
        self.sig_hist: deque[float] = deque(maxlen=16)
        self.sigma_med: float = 0.25  # Universal cold-start (ZERO jitter_ms pre-seeding oracle!)
        self.block_hist: deque[tuple[int, float, float]] = deque(maxlen=512)

    def _base_median_and_clear(self) -> float:
        parts = list(self._base_chunks)
        if self.base_bin:
            parts.append(np.asarray(self.base_bin, dtype=float))
        arr = parts[0] if len(parts) == 1 else np.concatenate(parts)
        bmed = float(np.median(arr))
        self.base_bin.clear()
        self._base_chunks.clear()
        self._base_len = 0
        return bmed

    def _d2_median_and_clear(self) -> float:
        parts = list(self._d2_chunks)
        if self.d2_cur:
            parts.append(np.asarray(self.d2_cur, dtype=float))
        arr = parts[0] if len(parts) == 1 else np.concatenate(parts)
        med = float(np.median(arr))
        self.d2_cur.clear()
        self._d2_chunks.clear()
        self._d2_len = 0
        return med

    def _on_block_med(self, ms: int, m0: float, w0: float = 0.0) -> None:
        # Rate-independent 2-ms temporal stride (`S1-R14-FA2`, `P0-B5`): keeps `w0` strictly over 5 consecutive packets
        # while guaranteeing `block_hist(maxlen=512)` spans `>= 1024 ms` at 10 Gbps+ (bit-exact with `on_ack_batch`!).
        if (not self.block_hist) or (ms - self.block_hist[-1][0]) >= 2:
            self.block_hist.append((ms, m0, w0))
        if self.m1 is not None and self.m2 is not None:
            if self.d2_win_start_ms < 0:
                self.d2_win_start_ms = ms
            self.d2_cur.append(abs(m0 - 2.0 * self.m1 + self.m2))
            self._d2_len += 1
            if (ms - self.d2_win_start_ms) >= 50 and self._d2_len >= 12:
                s_w = max(0.02, self._d2_median_and_clear() / D2_MAD_SCALE)
                self.d2_win_start_ms = ms
                self.sig_hist.append(s_w)
                self.sigma_med = float(np.median(self.sig_hist))
            elif not self.sig_hist and self._d2_len >= 6:
                parts = list(self._d2_chunks) + ([np.asarray(self.d2_cur, dtype=float)] if self.d2_cur else [])
                arr = parts[0] if len(parts) == 1 else np.concatenate(parts)
                self.sigma_med = max(0.02, float(np.median(arr)) / D2_MAD_SCALE)
        self.m2 = self.m1
        self.m1 = m0

    def on_ack(self, ms: int, fwd_owd: float) -> float:
        self.fwd_ring.append(fwd_owd)
        fr = sorted(self.fwd_ring)
        nf = len(fr)
        med_fwd = fr[nf >> 1] if (nf & 1) else 0.5 * (fr[(nf >> 1) - 1] + fr[nf >> 1])
        self.last_med_fwd = med_fwd

        if self.base_start_ms < 0:
            self.base_start_ms = ms
        self.base_bin.append(fwd_owd)
        self._base_len += 1
        if (ms - self.base_start_ms) >= 40 and self._base_len >= 100:
            n_bin = self._base_len
            dt_bin_ms = max(1, ms - self.base_start_ms)
            bmed = self._base_median_and_clear()
            self.base_start_ms = ms
            self.base_hist.append((ms, bmed))
            while self.base_hist and (ms - self.base_hist[0][0]) > 10000:
                self.base_hist.popleft()
            # Online signed physical quartz clock-drift compensation (`P0-A4-2`, `S1-R14-FA4`, `S2-R14-FA3`):
            # estimate signed linear drift `+-5..+-150 ppm` (`[-0.15, +0.15] ms/s`) ONLY when >= 8 half-second
            # (`500 ms`) lower-envelope bins spanning >= 3.0 s form a tight physical linear ramp (`res_mad <= 0.10 ms`
            # AND `R^2 >= 0.88`), locking in by `~4 s` while guaranteeing zero false drift on 0-ppm links!
            sec_id = ms // 500
            if self.sec_cur_id < 0:
                self.sec_cur_id = sec_id
                self.sec_cur_ms = ms
                self.sec_cur_min = bmed
            elif sec_id == self.sec_cur_id:
                if bmed < self.sec_cur_min:
                    self.sec_cur_min = bmed
                    self.sec_cur_ms = ms
            else:
                self.sec_min_hist.append((self.sec_cur_ms, self.sec_cur_min))
                self.sec_cur_id = sec_id
                self.sec_cur_ms = ms
                self.sec_cur_min = bmed
                if len(self.sec_min_hist) >= 8:
                    # High-breakdown (29.3%) Theil-Sen pairwise median slope + inlier-trimmed fit (`P0-B4`):
                    # immune to transient 1-2 s queue excursions (`+4 ms`) that broke 0%-breakdown OLS R^2!
                    st_arr = np.asarray([t for t, _ in self.sec_min_hist], dtype=float) * 0.001
                    sv_arr = np.asarray([v for _, v in self.sec_min_hist], dtype=float)
                    n_h = len(st_arr)
                    if float(st_arr[-1] - st_arr[0]) >= 3.0:
                        slp_parts = []
                        for i_h in range(n_h - 1):
                            dt_h = st_arr[i_h + 1 :] - st_arr[i_h]
                            dv_h = sv_arr[i_h + 1 :] - sv_arr[i_h]
                            v_m = dt_h > 1e-6
                            if np.any(v_m):
                                slp_parts.append(dv_h[v_m] / dt_h[v_m])
                        if slp_parts:
                            slp0 = float(np.median(np.concatenate(slp_parts)))
                            icp0 = float(np.median(sv_arr - slp0 * st_arr))
                            inl = np.abs(sv_arr - (slp0 * st_arr + icp0)) <= 0.25
                            n_in = int(np.sum(inl))
                            if n_in >= max(8, int(math.ceil(0.75 * n_h))):
                                ti_arr = st_arr[inl]
                                vi_arr = sv_arr[inl]
                                if float(ti_arr[-1] - ti_arr[0]) >= 3.0:
                                    st_c = ti_arr - float(np.mean(ti_arr))
                                    sv_c = vi_arr - float(np.mean(vi_arr))
                                    st_v = float(np.sum(st_c * st_c))
                                    sv_v = float(np.sum(sv_c * sv_c))
                                    if st_v > 1e-6 and sv_v > 1e-9:
                                        slp = float(np.sum(st_c * sv_c) / st_v)
                                        res = sv_c - slp * st_c
                                        res_mad = float(np.median(np.abs(res)))
                                        r2 = (slp * slp * st_v) / sv_v
                                        if 0.005 <= abs(slp) <= 0.16 and res_mad <= 0.10 and r2 >= 0.88:
                                            self.est_drift_ms_per_s = max(-0.15, min(0.15, slp))
                                        else:
                                            self.est_drift_ms_per_s = 0.0
                                    else:
                                        self.est_drift_ms_per_s = 0.0
                                else:
                                    self.est_drift_ms_per_s = 0.0
                            else:
                                self.est_drift_ms_per_s = 0.0
                        else:
                            self.est_drift_ms_per_s = 0.0
                    else:
                        self.est_drift_ms_per_s = 0.0
            if self.est_drift_ms_per_s > 0.0:
                self.min_fwd_owd = min(v + self.est_drift_ms_per_s * ((ms - t) * 0.001) for t, v in self.base_hist)
            else:
                self.min_fwd_owd = min(v for _, v in self.base_hist)
            bin_pps = (n_bin * 1000.0) / float(dt_bin_ms)
            self.rate_hist.append((ms, bin_pps))
            while self.rate_hist and (ms - self.rate_hist[0][0]) > 10000:
                self.rate_hist.popleft()
            peak_pps = max(r for _, r in self.rate_hist)
            self.est_pkt_ser_ms = min(1.0, 1000.0 / max(peak_pps, 1000.0))
        elif self.min_fwd_owd > 1e8 and nf >= 5:
            self.min_fwd_owd = med_fwd

        self.j_blk.append(fwd_owd)
        if len(self.j_blk) >= 5:
            sb = sorted(self.j_blk)
            m0 = sb[2]
            w0 = sorted(abs(x - m0) for x in sb)[2]
            self.j_blk.clear()
            self._on_block_med(ms, m0, w0)
        return med_fwd

    def on_ack_batch(self, ms: int, owds: np.ndarray) -> float:
        """Bit-exact (`0.000e+00` diff) vectorized equivalent of looping `on_ack(ms, v)` for high-rate ticks."""
        n = len(owds)
        if n == 0:
            return self.last_med_fwd
        if (not self.base_hist) or n < 10:
            for v in owds:
                self.on_ack(ms, float(v))
            return self.last_med_fwd
        if self.base_start_ms < 0:
            self.base_start_ms = ms
        start = 0
        if (ms - self.base_start_ms) >= 40:
            need = max(1, 100 - self._base_len)
            if need <= n:
                for idx in range(need):
                    self.on_ack(ms, float(owds[idx]))
                start = need
                if start >= n:
                    return self.last_med_fwd
        rem = owds[start:]
        if self.base_bin:
            self._base_chunks.append(np.asarray(self.base_bin, dtype=float))
            self.base_bin.clear()
        self._base_chunks.append(rem)
        self._base_len += len(rem)
        for v in rem[-5:].tolist():
            self.fwd_ring.append(v)
        fr = sorted(self.fwd_ring)
        nf = len(fr)
        self.last_med_fwd = fr[nf >> 1] if (nf & 1) else 0.5 * (fr[(nf >> 1) - 1] + fr[nf >> 1])

        full = np.concatenate((np.asarray(self.j_blk, dtype=float), rem)) if self.j_blk else rem
        n_blk = len(full) // 5
        rem_len = len(full) - 5 * n_blk
        self.j_blk = full[5 * n_blk:].tolist() if rem_len > 0 else []
        if n_blk == 0:
            return self.last_med_fwd
        blk = full[: 5 * n_blk].reshape(n_blk, 5)
        meds = np.partition(blk, 2, axis=1)[:, 2]
        wmads = np.partition(np.abs(blk - meds[:, None]), 2, axis=1)[:, 2]
        if self.m1 is None or self.m2 is None or not self.sig_hist or ((ms - self.d2_win_start_ms) >= 50):
            b_idx = 0
            while b_idx < n_blk and (self.m1 is None or self.m2 is None or not self.sig_hist or ((ms - self.d2_win_start_ms) >= 50)):
                self._on_block_med(ms, float(meds[b_idx]), float(wmads[b_idx]))
                b_idx += 1
            if b_idx >= n_blk:
                return self.last_med_fwd
            meds = meds[b_idx:]
            wmads = wmads[b_idx:]
            n_blk = len(meds)
        prev2 = np.empty(n_blk + 2, dtype=float)
        prev2[0] = self.m2
        prev2[1] = self.m1
        prev2[2:] = meds
        d2s = np.abs(prev2[2:] - 2.0 * prev2[1:-1] + prev2[:-2])
        if self.d2_cur:
            self._d2_chunks.append(np.asarray(self.d2_cur, dtype=float))
            self.d2_cur.clear()
        self._d2_chunks.append(d2s)
        self._d2_len += n_blk
        if (not self.block_hist) or (ms - self.block_hist[-1][0]) >= 2:
            self.block_hist.append((ms, float(meds[0]), float(wmads[0])))
        self.m2 = float(prev2[-2])
        self.m1 = float(prev2[-1])
        return self.last_med_fwd

    def reset_handover(self, ms: int, new_min_fwd: float) -> None:
        self.min_fwd_owd = new_min_fwd
        self.base_bin.clear()
        self._base_chunks.clear()
        self._base_len = 0
        self.base_start_ms = ms
        self.base_hist.clear()
        self.base_hist.append((ms, new_min_fwd))
        self.sec_cur_id = -1
        self.sec_cur_ms = ms
        self.sec_cur_min = 1e9
        self.sec_min_hist.clear()
        self.est_drift_ms_per_s = 0.0
        self.rate_hist.clear()
        self.est_pkt_ser_ms = 0.50
        self.block_hist.clear()
        self.j_blk.clear()
        self.m1 = None
        self.m2 = None
        self.d2_cur.clear()
        self._d2_chunks.clear()
        self._d2_len = 0
        self.d2_win_start_ms = ms


def binom_cdf_le(k: int, n: int, p: float) -> float:
    """Exact overflow-safe (log-space `math.lgamma`) lower Binomial CDF P(Binom(n, p) <= k)."""
    if k >= n:
        return 1.0
    if k < 0 or p >= 1.0:
        return 0.0
    if p <= 0.0:
        return 1.0
    lp = math.log(p)
    lq = math.log1p(-p)
    lgn = math.lgamma(n + 1)
    return sum(
        math.exp(lgn - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq)
        for i in range(k + 1)
    )


def wilson_lower_95(k: int, n: int) -> float:
    """Exact 95% Wilson score lower bound on empirical drop probability k/n."""
    if n <= 0 or k <= 0:
        return 0.0
    p = k / n
    z = 1.96
    denom = 1.0 + (z * z) / n
    center = p + (z * z) / (2.0 * n)
    rad = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)
    return max(0.0, (center - rad) / denom)


def wilson_upper_95(k: int, n: int) -> float:
    """Exact 95% Wilson score upper bound on empirical drop probability k/n."""
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0
    p = k / n
    z = 1.96
    denom = 1.0 + (z * z) / n
    center = p + (z * z) / (2.0 * n)
    rad = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)
    return min(1.0, (center + rad) / denom)


class P3LossGuard:
    """
    Round-16 Null-Power-Disciplined Zero-Oracle Affirmative Finite-Lease Causal Wireless Exoneration Guard (Invariant #3!):
      - Starts CONSERVATIVE (`wireless_exonerated = False`): low-queue drops trigger P4 CUBIC cuts by
        default so shallow & deep wired Drop-Tail, AQM, and RFC 8033 PIE buffers (`10p..4000p`, `20M..10G`,
        `1v1..1v50`, `1v2 BBRv1`, `+100/-100 ppm` drift, and `LateJoin@5s`) never suffer silent wired starvation.
      - True O(1) 50-ms Time-Binned Sliding Window (`8000 ms` history), Theil-Sen high-breakdown (29.3%) signed
        quartz-drift-compensated `10 s` sliding `min_fwd_owd` (`±50..±150 ppm` after `~4 s` lock-in, immune to
        transient queue spikes, negative drift compensated up to `15 s` probe horizon in `q_dropped`),
        rate-independent `2 ms`-strided `block_hist(maxlen=512)` (`>= 1024 ms` span at `10 Gbps+`, covering
        `T = 60..1000 ms` slow-period standing queues with `>= 560 ms` initial post-drain observation), and
        online `tr.est_pkt_ser_ms` (zero ground-truth `pkt_ser_ms`).
      - Clock-Drift-Detrended Fail-Closed Two-Timescale Robust ANOVA + Lindley Autocorrelation + Nyquist-Aliasing
        Guard (`q_standing`, `S2-R12-P0-B1`, `P0-A4-1/2`, `S2-R13-B2/B3`, `P0-S2-4`):
        linearly detrends `|slope| <= 0.16 ms/s` (`150 ppm + estimation margin`), fails CLOSED whenever `len(p_half) < 12`,
        gates `early_exon` (`len(p_half) >= 48, N_d >= 260`) and `early_keep` (`len(p_half) >= 48, N_d >= 480`), and flags
        Nyquist-aliased low-rate high-variance blocks (`(dt5_med >= 40 ms & mad_tot >= 1.15 ms & win_raw >= 0.55 ms)`
        or `(dt5_med >= 80 ms & mad_tot >= 0.95 ms)`).
      - Initial Causal Wireless Exoneration (`>= 1%` scope, incl. `100-150 ms` WAN/LEO cold-start, `S2-B3`):
        triggers on `d >= 4`, `n >= 100`, `p_hat >= 0.6%`, `wilson_lower_95(d, n) >= 0.35%`; runs a `0.50x`
        drain probe (`target_pkts=800` if `p_hat < 1.5%` else `600`, `dur_ms <= 18000` if `< 90 pps`,
        `<= 15000` if `< 140 pps`, `<= 8000` if `< 220 pps`, else `3500`) counting ONLY empty-pipe drops
        (`is_low_q`); exonerates ONLY on `not q_dropped, not q_high, not q_standing, N_d >= 100,
        L_d >= (3 if N_d >= 350 else 4), p_drain >= max(0.0050 if N_d >= 350 else 0.0060, (0.35 if N_d >= 350 else 0.45) * p_pre_lo),
        p_val >= 0.002`, issuing a `15 s` lease + Eifel undo (`10 s` idle TTL / `28 s` hard cap).
      - Mandatory 15 s Finite-Lease Expiry + Hard <=17.5 s Lease+Grace Cap (`P0-A4-3 / S3-B3`):
        tracks `lease_hard_cap_ms = t_grant + 17500` on every grant/renewal; clamps 1-shot P2-preemption grace
        to `min(ms + 2500, lease_hard_cap_ms)` and unconditionally revokes on any `abort_probe`, `reset_handover`,
        or `blocked=True` at `ms >= lease_hard_cap_ms` (once renewal starts at `<= 17.5 s`, at most one bounded
        `0.50x`-rate renewal probe `<= 3.5-18 s` runs if unpreempted; default = REVOKE!).
      - Catastrophic `>= 50%` burst fail-safe (`consec >= 24` or `len(win64) >= 48 and win64 >= 32`;
        exact i.i.d. `P(Bin(64, 0.03) >= 32) = 1.32e-31`, geometric Markov `E[burst]=2.0` per-burst
        `P(consec >= 24) = 0.5^23 = 1.19e-7`, eliminating 1 Gbps Markov wireless collapse `P0-S2-5`!).
    """

    def __init__(self) -> None:
        self.wireless_exonerated: bool = False
        self.consec_drops: int = 0
        self.win64: deque[int] = deque(maxlen=64)
        self.win64_sum: int = 0
        self.probe_active: bool = False
        self.probe_start_s: float = -1.0
        self.probe_measure_s: float = -1.0
        self.probe_end_ms: int = -1
        self.probe_target_pkts: int = 600
        self.probe_cooldown_ms: int = 0
        self.probe_backoff_ms: int = 1000
        self.probe_pre_rate_lo: float = 0.0
        self.probe_pre_med_fwd: float = 0.0
        self.pre_probe_fwds: deque[tuple[int, float]] = deque(maxlen=40)
        self.pre_bin_id: int = -1
        self.pre_bin_sum: float = 0.0
        self.pre_bin_cnt: int = 0
        self.probe_pre_time_ms: float = 0.0
        self.probe_n_pkts: int = 0
        self.probe_nonburst_drops: int = 0
        self.probe_drain_fwds: list[float] = []
        # O(1) 50-ms time-binned sliding window: entries are [bucket_id, pkts, lowq_drops]
        self.buckets: deque[list[int]] = deque()
        self.exon_time_ms: int = -100000
        self.exon_lease_end_ms: int = -100000
        self.lease_hard_cap_ms: int = -100000
        self.lease_grace_used: bool = False
        self.early_recheck_cd_ms: int = 0
        self.ex_cwnd: float = 0.0
        self.ex_p_hi: float = 0.0
        self.dom_checked: bool = False
        self.exon_count: int = 0
        self.revoke_count: int = 0
        self.just_exonerated: bool = False
        self.pre_ex_cwnd: float = 0.0
        self.pre_ex_wmax: float = 0.0
        self.pre_ex_sst: float = 0.0
        self.pre_ex_time_ms: int = -100000

    def _clear_pre_ex(self) -> None:
        self.pre_ex_cwnd = 0.0
        self.pre_ex_wmax = 0.0
        self.pre_ex_sst = 0.0
        self.pre_ex_time_ms = -100000

    def consume_eifel_undo(self, ms: int = -1) -> tuple[float, float, float]:
        """Consume & immediately zero RFC 3522 Eifel pre-exoneration snapshot (`FA-10` & `FA-6` TTL safe!)."""
        if ms >= 0 and self.pre_ex_time_ms >= 0 and (ms - self.pre_ex_time_ms) > 28000:
            self._clear_pre_ex()
            return (0.0, 0.0, 0.0)
        out = (self.pre_ex_cwnd, self.pre_ex_wmax, self.pre_ex_sst)
        self._clear_pre_ex()
        return out

    def _add_bucket(self, ms: int, d_pkts: int, d_lowq: int) -> None:
        bid = ms // 50
        if self.buckets and self.buckets[-1][0] == bid:
            self.buckets[-1][1] += d_pkts
            self.buckets[-1][2] += d_lowq
        else:
            self.buckets.append([bid, d_pkts, d_lowq])
            cutoff = bid - 160  # 8000 ms history (covers WAN/LEO 100-150ms cold-start onset!)
            while len(self.buckets) > 1 and self.buckets[0][0] < cutoff:
                self.buckets.popleft()

    def _recent_stats(self, ms: int, target_ms: int, min_pkts: int, max_ms: int) -> tuple[int, int]:
        if not self.buckets:
            return 0, 0
        cur_bid = ms // 50
        t_bins = max(1, target_ms // 50)
        m_bins = max(t_bins, max_ms // 50)
        n_tot = 0
        d_tot = 0
        for bid, pk, dr in reversed(self.buckets):
            age_bins = cur_bid - bid
            if age_bins > m_bins:
                break
            n_tot += pk
            d_tot += dr
            if age_bins >= t_bins and n_tot >= min_pkts:
                break
        return n_tot, d_tot

    def _revoke_expired_lease(self, ms: int) -> None:
        """Unconditionally expire wireless exoneration back to conservative P4 (Invariant #3: default = REVOKE)."""
        self.wireless_exonerated = False
        self.revoke_count += 1
        self._clear_pre_ex()
        self.buckets.clear()
        self.probe_backoff_ms = 5000
        self.probe_cooldown_ms = max(self.probe_cooldown_ms, ms + 5000)

    def _apply_bounded_lease_grace_or_revoke(self, ms: int) -> bool:
        """
        Enforce strict `<= 17.5 s` lease+grace hard cap (`P0-A4-3 / S3-B3`):
        grants at most ONE `+2500 ms` P2-preemption grace clamped to `lease_hard_cap_ms` (`t_grant + 17500`),
        and unconditionally revokes whenever `ms >= cap_ms` or grace is exhausted at `ms >= exon_lease_end_ms`.
        Returns True iff revoked.
        """
        if not self.wireless_exonerated:
            return False
        cap_ms = self.lease_hard_cap_ms if self.lease_hard_cap_ms > 0 else (self.exon_lease_end_ms + 2500)
        if ms >= cap_ms:
            self._revoke_expired_lease(ms)
            return True
        if (not self.lease_grace_used) and (ms + 2500 > self.exon_lease_end_ms):
            self.exon_lease_end_ms = min(ms + 2500, cap_ms)
            self.lease_grace_used = True
            return False
        if ms >= self.exon_lease_end_ms:
            self._revoke_expired_lease(ms)
            return True
        return False

    def abort_probe(self, ms: int) -> None:
        """Immediate preemption hook honoring strict Plane B (P2) > Plane C (P3) precedence (`S2-B5`, `P0-A4-3` safe!)."""
        self._clear_pre_ex()
        if self.probe_active:
            self.probe_active = False
            self.probe_drain_fwds.clear()
            # Do NOT wipe `self.buckets` on non-handover preemption; clamp 1-shot grace strictly to `lease_hard_cap_ms`!
            if self._apply_bounded_lease_grace_or_revoke(ms):
                return
            self.probe_cooldown_ms = max(self.probe_cooldown_ms, ms + 500)

    def reset_handover(self, ms: int = 0) -> None:
        self.consec_drops = 0
        self.win64.clear()
        self.win64_sum = 0
        self.probe_active = False
        self.probe_drain_fwds.clear()
        self.probe_cooldown_ms = ms + 500
        self.probe_backoff_ms = 2000
        self.buckets.clear()
        self.pre_probe_fwds.clear()
        self.pre_bin_id = -1
        self.pre_bin_sum = 0.0
        self.pre_bin_cnt = 0
        self._clear_pre_ex()
        self._apply_bounded_lease_grace_or_revoke(ms)

    def on_ack_n(self, n: int, med_fwd: float | None = None, ms: int = 0, send_s: float = -1.0) -> None:
        if n <= 0:
            return
        self.consec_drops = 0
        if n >= 64:
            self.win64.clear()
            self.win64.extend([0] * 64)
            self.win64_sum = 0
        else:
            for _ in range(n):
                if len(self.win64) == 64:
                    self.win64_sum -= self.win64[0]
                self.win64.append(0)
        if self.probe_active:
            if send_s >= self.probe_measure_s:
                self.probe_n_pkts += n
                if med_fwd is not None:
                    self.probe_drain_fwds.append(med_fwd)
        else:
            self._add_bucket(ms, n, 0)
            if med_fwd is not None:
                # Unbiased 10-ms bin average of 5-pkt medians (`O(1)`): avoids Packet-0 GRO/TSO burst-tail phase bias
                # against `probe_drain_fwds`, and records exact bin midpoints for quartz-drift compensation!
                bid10 = ms // 10
                if self.pre_bin_id < 0:
                    self.pre_bin_id = bid10
                elif bid10 != self.pre_bin_id:
                    if self.pre_bin_cnt > 0:
                        self.pre_probe_fwds.append((self.pre_bin_id * 10 + 5, self.pre_bin_sum / self.pre_bin_cnt))
                    self.pre_bin_id = bid10
                    self.pre_bin_sum = 0.0
                    self.pre_bin_cnt = 0
                self.pre_bin_sum += n * med_fwd
                self.pre_bin_cnt += n

    def classify_loss(
        self,
        ms: int,
        tr: ScaleFreeP3Tracker,
        send_s: float = -1.0,
        cwnd: float = 0.0,
        wmax: float = 0.0,
        sst: float = 0.0,
    ) -> bool:
        """Returns True iff loss should trigger a P4 CUBIC congestion cut; False iff suppressed as exonerated wireless."""
        ser_ms = tr.est_pkt_ser_ms
        self.consec_drops += 1
        if len(self.win64) == 64:
            self.win64_sum -= self.win64[0]
        self.win64.append(1)
        self.win64_sum += 1
        burst_cut = (self.consec_drops >= 24) or (len(self.win64) >= 48 and self.win64_sum >= 32)
        fq = max(0.0, tr.last_med_fwd - tr.min_fwd_owd) if tr.min_fwd_owd < 1e8 else 0.0
        base_thr = p3_empty_pipe_thresh(ser_ms, tr.sigma_med)
        is_low_q = (not burst_cut) and (fq <= base_thr)
        if not is_low_q:
            # Genuine high-queue or burst congestion cut: NEVER allow a later Eifel undo to reverse it!
            self._clear_pre_ex()
        # Event-driven stale-probe & hard-cap expiry (`P0-B5 / P0-S2-6`): NEVER suppress a loss past `probe_end_ms`
        # or `lease_hard_cap_ms` across silent idle gaps even while `probe_active=True`!
        if self.probe_active and self.probe_end_ms > 0 and ms >= self.probe_end_ms:
            self.probe_active = False
            self.probe_drain_fwds.clear()
            self._clear_pre_ex()
            if self.wireless_exonerated:
                self._revoke_expired_lease(ms)
                self.exon_lease_end_ms = 0
                self.lease_hard_cap_ms = 0
                self.lease_grace_used = False
            else:
                self.probe_cooldown_ms = max(self.probe_cooldown_ms, ms + self.probe_backoff_ms)
        if self.probe_active:
            if send_s >= self.probe_measure_s:
                self.probe_n_pkts += 1
                # Count ONLY empty-pipe non-burst drops (`is_low_q`) as wireless evidence (`FA-5` / `S2-B2`!)
                if is_low_q:
                    self.probe_nonburst_drops += 1
            return not is_low_q
        self._add_bucket(ms, 1, 1 if is_low_q else 0)
        if is_low_q:
            if (not self.wireless_exonerated) and (
                self.pre_ex_cwnd <= 0.0 or (ms - self.pre_ex_time_ms) > 10000
            ):
                self.pre_ex_cwnd = cwnd
                self.pre_ex_wmax = wmax
                self.pre_ex_sst = sst
                self.pre_ex_time_ms = ms
        if not is_low_q:
            return True
        # Event-driven hard-cap guard (`S1-R14-FA9 / S2-R14-FA6`): never suppress a loss past `lease_hard_cap_ms`
        # even across idle gaps when no periodic `maybe_step_probe` tick ran!
        if self.wireless_exonerated and (not self.probe_active) and self.lease_hard_cap_ms > 0 and ms >= self.lease_hard_cap_ms:
            self._revoke_expired_lease(ms)
            self.exon_lease_end_ms = 0
            self.lease_hard_cap_ms = 0
            self.lease_grace_used = False
            return True
        return not self.wireless_exonerated

    def _start_probe(
        self,
        ms: int,
        t_s: float,
        curr_rtt_s: float,
        cwnd: float,
        tr: ScaleFreeP3Tracker,
        p_lo: float,
        target_pkts: int,
    ) -> None:
        ser_ms = tr.est_pkt_ser_ms
        if self.pre_ex_cwnd > 0.0 and (ms - self.pre_ex_time_ms) > 10000:
            self._clear_pre_ex()
        pkts_per_s_drain = max(25.0, (0.5 * cwnd) / max(curr_rtt_s, 1e-4))
        # Guarantee >= 560 ms post-drain observation on initial exoneration (`P0-B5`: spans >= 0.5 cycle of
        # 1000 ms slow-period 10 Gbps standing queues in 512-entry `block_hist`!) and >= 220 ms on renewals!
        post_obs_s = 0.22 if self.wireless_exonerated else 0.56
        need_s = max(1.5 * curr_rtt_s + post_obs_s, 2.5 * curr_rtt_s, 1.5 * curr_rtt_s + (target_pkts + 80.0) / pkts_per_s_drain)
        max_dur_ms = (
            18000 if pkts_per_s_drain < 90.0 else (15000 if pkts_per_s_drain < 140.0 else (8000 if pkts_per_s_drain < 220.0 else 3500))
        )
        dur_ms = min(max_dur_ms, max(100, int(round(need_s * 1000.0))))
        self.probe_active = True
        self.probe_start_s = t_s
        self.probe_measure_s = t_s + 0.5 * curr_rtt_s
        self.probe_end_ms = ms + dur_ms
        self.probe_target_pkts = target_pkts
        self.probe_pre_rate_lo = p_lo
        if self.pre_bin_cnt > 0:
            self.pre_probe_fwds.append((self.pre_bin_id * 10 + 5, self.pre_bin_sum / self.pre_bin_cnt))
            self.pre_bin_id = -1
            self.pre_bin_sum = 0.0
            self.pre_bin_cnt = 0
        thr_lo = p3_empty_pipe_thresh(ser_ms, tr.sigma_med)
        lowq_pre = [
            (t_p, v)
            for t_p, v in self.pre_probe_fwds
            if (ms - t_p) <= 1000 and (tr.min_fwd_owd >= 1e8 or (v - tr.min_fwd_owd) <= thr_lo)
        ]
        if len(lowq_pre) >= 3:
            self.probe_pre_med_fwd = float(np.median([v for _, v in lowq_pre]))
            self.probe_pre_time_ms = float(np.median([t_p for t_p, _ in lowq_pre]))
        else:
            self.probe_pre_med_fwd = tr.last_med_fwd
            self.probe_pre_time_ms = float(ms)
        self.probe_n_pkts = 0
        self.probe_nonburst_drops = 0
        self.probe_drain_fwds = []

    def maybe_step_probe(
        self,
        ms: int,
        t_s: float,
        curr_rtt_s: float,
        cwnd: float,
        tr: ScaleFreeP3Tracker,
        blocked: bool = False,
    ) -> bool:
        """Drive causal 0.50x drain probe (immediately preempted while `blocked=True`, e.g. Plane B P2)."""
        ser_ms = tr.est_pkt_ser_ms
        if self.just_exonerated:
            # Safety net: guarantee Eifel snapshot never lingers past the exoneration tick (`FA-10`)!
            self._clear_pre_ex()
            self.just_exonerated = False
        if (not self.probe_active) and self.pre_ex_cwnd > 0.0 and (ms - self.pre_ex_time_ms) > 10000:
            # Expire orphan isolated-drop Eifel snapshot after 10 s idle TTL (covers 8 s WAN onset, blocks 60 s leak, `FA-6`!)
            self._clear_pre_ex()
        if blocked:
            if self.probe_active:
                self.abort_probe(ms)
            if self.wireless_exonerated and ms >= self.exon_lease_end_ms:
                self._apply_bounded_lease_grace_or_revoke(ms)
            return False
        if self.probe_active:
            elapsed_ms = ms - int(round(self.probe_start_s * 1000.0))
            min_obs_s = 0.16 if self.wireless_exonerated else 0.52
            min_ms = max(int(round((1.5 * curr_rtt_s + min_obs_s) * 1000.0)), int(round(2.0 * curr_rtt_s * 1000.0)))
            # Convert send-time `probe_measure_s` to ACK-arrival time (`+ curr_rtt_s`) so pre-drain full-rate
            # ACKs never contaminate `p_blks` on 100-150 ms WAN/LEO renewals!
            ack_meas_ms = int(round((self.probe_measure_s + curr_rtt_s) * 1000.0))
            p_blks = [(t_b, m0, w0) for t_b, m0, w0 in tr.block_hist if t_b >= ack_meas_ms]
            # Evaluate on full probe blocks for initial exoneration and strictly on post-drain second half for renewal:
            p_half = p_blks[len(p_blks) // 2 :] if self.wireless_exonerated else p_blks
            p_cur = self.probe_nonburst_drops / max(1, self.probe_n_pkts)
            # Gate early termination on sufficient block power for `q_standing` (`P0-A4-1 / S2-R13-B2/B3`!):
            # BOTH `early_exon` (`N >= 260`) and `early_keep` (`N >= 480`, 2nd-half slice) require `len(p_half) >= 48`
            # so heavy-tailed `Student-t(5)` finite-sample `r_anova` variance stays well below `r_thr`!
            early_exon = (
                (not self.wireless_exonerated)
                and (elapsed_ms >= min_ms)
                and (self.probe_nonburst_drops >= 5)
                and (self.probe_n_pkts >= 260)
                and (len(p_half) >= 48)
                and (p_cur >= max(0.0060, 0.45 * self.probe_pre_rate_lo))
                and (binom_cdf_le(self.probe_nonburst_drops, self.probe_n_pkts, self.probe_pre_rate_lo) >= 0.002)
            )
            early_keep = (
                self.wireless_exonerated
                and (elapsed_ms >= min_ms)
                and (self.probe_nonburst_drops >= 3)
                and (self.probe_n_pkts >= 480)
                and (len(p_half) >= 48)
                and (p_cur >= max(0.0045, 0.30 * self.probe_pre_rate_lo))
                and (binom_cdf_le(self.probe_nonburst_drops, self.probe_n_pkts, self.probe_pre_rate_lo) >= 0.0005)
            )
            enough_pkts = (elapsed_ms >= min_ms) and (self.probe_n_pkts >= self.probe_target_pkts)
            if ms >= self.probe_end_ms or early_exon or early_keep or enough_pkts:
                d_med = (
                    float(np.median(self.probe_drain_fwds[-max(1, len(self.probe_drain_fwds) // 2) :]))
                    if self.probe_drain_fwds
                    else tr.last_med_fwd
                )
                q_thr = max(2.0 * ser_ms, (5.5 if self.wireless_exonerated else 2.5) * tr.sigma_med)
                # Compensate bounded negative quartz drift (`-5..-150 ppm`) in raw-OWD `q_dropped` (`S2-R14-FA3`, `P0-B4`)
                # using exact midpoint elapsed time `(t_drain_mid - t_pre_mid)` (clamped to `[0, 12.0 s]` to cover
                # slow 4-18 s WAN probes under `-100..-150 ppm`, while real wired drains `>>0.15 ms/s` still fail!).
                neg_drift = max(0.0, -min(0.0, tr.est_drift_ms_per_s))
                drain_mid_ms = 0.25 * float(min(ms, ack_meas_ms)) + 0.75 * float(ms)
                dt_drift_s = min(15.0, max(0.0, (drain_mid_ms - self.probe_pre_time_ms) * 0.001))
                drift_drop_comp = neg_drift * dt_drift_s
                q_dropped = len(self.probe_drain_fwds) >= 10 and (self.probe_pre_med_fwd - d_med - drift_drop_comp) > q_thr
                # Require post-drain median to be empty-pipe (`q_high`) AND pass the clock-drift-detrended
                # fail-closed Robust ANOVA + Lindley Autocorrelation + Nyquist-Aliasing guard (`q_standing`)!
                q_high = (tr.min_fwd_owd < 1e8) and ((d_med - tr.min_fwd_owd) > q_thr)
                q_standing = False
                if len(p_half) < 12:
                    # Invariant #3 Fail-Closed: underpowered standing-queue sample NEVER justifies exoneration/renewal!
                    q_standing = True
                else:
                    ts = np.asarray([t_b for t_b, _, _ in p_half], dtype=float) * 0.001
                    ba = np.asarray([m0 for _, m0, _ in p_half], dtype=float)
                    wa = np.asarray([w0 for _, _, w0 in p_half], dtype=float)
                    n_b = len(ba)
                    # Linear quartz clock-drift detrending (`|slope| <= 0.16 ms/s` = 150 ppm + estimation margin, `P0-A4-2`!):
                    tc = ts - float(np.mean(ts))
                    tv = float(np.sum(tc * tc))
                    if tv > 1e-6:
                        slp = float(np.sum(tc * (ba - float(np.mean(ba)))) / tv)
                        if abs(slp) <= 0.16:
                            ba = ba - slp * tc
                    mad_raw = float(np.median(np.abs(ba - float(np.median(ba)))))
                    mad_tot = mad_raw / 0.6744897501960817
                    win_raw = max(0.015, float(np.median(wa)))
                    r_anova = mad_raw / win_raw
                    r_thr = max(1.40, 0.70 + 5.2 / math.sqrt(n_b))
                    b0 = ba[:-1] - float(np.mean(ba[:-1]))
                    b1 = ba[1:] - float(np.mean(ba[1:]))
                    den_b = float(np.linalg.norm(b0) * np.linalg.norm(b1))
                    rho1 = float(np.dot(b0, b1) / den_b) if den_b > 1e-12 else 0.0
                    z_rho = rho1 * math.sqrt(n_b)
                    dt5_med = float(np.median(np.diff(ts) * 1000.0)) if n_b >= 3 else 0.0
                    if mad_tot > 0.25 and (
                        r_anova >= r_thr
                        or (r_anova >= 1.50 and rho1 >= 0.35 and z_rho >= 2.5)
                        or (n_b >= 16 and rho1 >= 0.32 and z_rho >= 3.2)
                    ):
                        q_standing = True
                    # Nyquist aliasing fail-closed boundary (`S2-R13-B3`, `P0-S2-4` / Invariant #3): when 5-pkt blocks
                    # span >= 40 ms (`<= 125 pps`, Nyquist period >= 80 ms >> 15 ms PIE) with high spread (`mad_tot >= 1.15`
                    # & `win_raw >= 0.55 ms`, or heavy aliasing `dt5_med >= 80 ms & mad_tot >= 0.95`), fail closed!
                    if (dt5_med >= 40.0 and mad_tot >= 1.15 and win_raw >= 0.55) or (dt5_med >= 80.0 and mad_tot >= 0.95):
                        q_standing = True
                p_drain = self.probe_nonburst_drops / max(1, self.probe_n_pkts)
                keep_buckets = False
                if not self.wireless_exonerated:
                    p_val_init = (
                        binom_cdf_le(self.probe_nonburst_drops, self.probe_n_pkts, self.probe_pre_rate_lo)
                        if (self.probe_n_pkts >= 100 and self.probe_pre_rate_lo > 0.0)
                        else 0.0
                    )
                    # Require >=4 empty-pipe drops for small probes (N_d < 350), or >=3 at >=0.50% for high-sample
                    # WAN/LEO probes (N_d >= 350) with exact binomial consistency (`S2-R12-P0-B3`!)
                    min_d_init = 3 if self.probe_n_pkts >= 350 else 4
                    min_p_init = 0.0050 if self.probe_n_pkts >= 350 else 0.0060
                    min_r_init = 0.35 if self.probe_n_pkts >= 350 else 0.45
                    if (
                        (not q_dropped)
                        and (not q_high)
                        and (not q_standing)
                        and self.probe_n_pkts >= 100
                        and self.probe_nonburst_drops >= min_d_init
                        and p_drain >= max(min_p_init, min_r_init * self.probe_pre_rate_lo)
                        and p_val_init >= 0.002
                    ):
                        self.wireless_exonerated = True
                        self.just_exonerated = True
                        self.exon_count += 1
                        self.exon_time_ms = ms
                        self.exon_lease_end_ms = ms + 15000
                        self.lease_hard_cap_ms = ms + 17500
                        self.lease_grace_used = False
                        self.early_recheck_cd_ms = ms + 1500
                        self.ex_cwnd = max(10.0, cwnd)
                        self.ex_p_hi = wilson_upper_95(self.probe_nonburst_drops, self.probe_n_pkts)
                        self.dom_checked = False
                        self.probe_backoff_ms = 5000
                        self.probe_cooldown_ms = ms + 15000
                    else:
                        if q_dropped or q_high or q_standing or self.probe_nonburst_drops == 0:
                            self._clear_pre_ex()
                            if q_standing:
                                self.probe_backoff_ms = min(30000, max(10000, self.probe_backoff_ms * 2))
                            else:
                                self.probe_backoff_ms = min(15000, self.probe_backoff_ms * 2)
                        elif self.probe_n_pkts < int(0.75 * self.probe_target_pkts) or self.probe_nonburst_drops >= 2:
                            # Marginal/underpowered empty-pipe probe on white-noise channel (`not q_standing`):
                            # short retry cooldown without wiping pre-probe buckets!
                            self.probe_backoff_ms = 1000
                            keep_buckets = True
                        else:
                            self._clear_pre_ex()
                            self.probe_backoff_ms = min(15000, self.probe_backoff_ms * 2)
                        self.probe_cooldown_ms = ms + self.probe_backoff_ms
                else:
                    # Invariant #3 Affirmative Renewal: default is REVOKE unless 0.50x drain affirmatively
                    # demonstrates persistent rate-invariant wireless loss on an empty pipe (`FA-5` & `FA-9`!)
                    p_val = (
                        binom_cdf_le(self.probe_nonburst_drops, self.probe_n_pkts, self.probe_pre_rate_lo)
                        if (self.probe_n_pkts >= 100 and self.probe_pre_rate_lo > 0.0)
                        else 0.0
                    )
                    affirmative_wireless = (
                        (not q_dropped)
                        and (not q_high)
                        and (not q_standing)
                        and (self.probe_n_pkts >= 100)
                        and (self.probe_nonburst_drops >= 2)
                        and (p_drain >= max(0.0020, 0.20 * self.probe_pre_rate_lo))
                        and (p_val >= 0.0002)
                    )
                    if affirmative_wireless:
                        self.exon_lease_end_ms = ms + 15000
                        self.lease_hard_cap_ms = ms + 17500
                        self.lease_grace_used = False
                        self.ex_cwnd = max(self.ex_cwnd, cwnd)
                        self.ex_p_hi = max(self.ex_p_hi, wilson_upper_95(self.probe_nonburst_drops, self.probe_n_pkts))
                        self.probe_cooldown_ms = ms + 15000
                    else:
                        self.wireless_exonerated = False
                        self.revoke_count += 1
                        self._clear_pre_ex()
                        self.probe_backoff_ms = min(20000, max(5000, self.probe_backoff_ms * 2))
                        self.probe_cooldown_ms = ms + self.probe_backoff_ms
                self.probe_active = False
                if not keep_buckets:
                    self.buckets.clear()
            return self.probe_active

        if not self.wireless_exonerated:
            if ms >= self.probe_cooldown_ms:
                n_w, d_w = self._recent_stats(ms, target_ms=250, min_pkts=150, max_ms=2000)
                if n_w < 400 or d_w < 4:
                    # Rate-scaled sliding window (up to 8 s) prevents WAN/LEO 100-150ms cold-start starvation (`S2-B3`!)
                    n_w, d_w = self._recent_stats(
                        ms, target_ms=max(250, int(round(4000.0 * curr_rtt_s))), min_pkts=400, max_ms=8000
                    )
                if n_w >= 100 and d_w >= 4:
                    p_hat = d_w / n_w
                    p_lo = wilson_lower_95(d_w, n_w)
                    if p_hat >= 0.006 and p_lo >= 0.0035:
                        tgt_init = 800 if p_hat < 0.015 else 600
                        self._start_probe(ms, t_s, curr_rtt_s, cwnd, tr, p_lo, target_pkts=tgt_init)
        else:
            # 1. Mandatory 15s Finite-Lease Expiry / Affirmative Causal Renewal (`FA-8` & `FA-9` airtight!)
            if ms >= self.exon_lease_end_ms:
                n_r, d_r = self._recent_stats(ms, target_ms=2000, min_pkts=600, max_ms=6000)
                if n_r < 200 or d_r == 0 or wilson_upper_95(d_r, n_r) < 0.005:
                    # Low-rate/idle (`n_r < 200`), zero observed loss (`d_r == 0`), or 95%-confident sub-0.5% loss ->
                    # unconditionally expire finite lease back to conservative P4!
                    self._revoke_expired_lease(ms)
                    return False
                p_lo_r = wilson_lower_95(d_r, n_r)
                tgt_r = 1200 if (d_r / n_r) < 0.015 else 800
                self._start_probe(ms, t_s, curr_rtt_s, cwnd, tr, p_lo_r, target_pkts=tgt_r)
                return self.probe_active
            # 2. Closed-Loop Loss-Surge Early Renewal (rate-dependent wired congestion surges with cwnd!)
            if ms >= self.early_recheck_cd_ms and cwnd >= 1.5 * self.ex_cwnd:
                n_s, d_s = self._recent_stats(ms, target_ms=500, min_pkts=200, max_ms=2000)
                if n_s >= 200 and d_s >= 6 and (d_s / n_s) >= max(0.015, 1.8 * self.ex_p_hi):
                    self.early_recheck_cd_ms = ms + 4000
                    p_lo_s = wilson_lower_95(d_s, n_s)
                    self._start_probe(ms, t_s, curr_rtt_s, cwnd, tr, p_lo_s, target_pkts=600)
                    return self.probe_active
            # 3. Closed-Loop Dominance Sanity Check (once cwnd doubles >= 2s post-exoneration on an empty pipe, verify causally!)
            fq_now = max(0.0, tr.last_med_fwd - tr.min_fwd_owd) if tr.min_fwd_owd < 1e8 else 0.0
            if (
                (not self.dom_checked)
                and (ms >= self.exon_time_ms + 2000)
                and (cwnd >= 2.0 * self.ex_cwnd)
                and (fq_now <= p3_empty_pipe_thresh(ser_ms, tr.sigma_med))
            ):
                n_s, d_s = self._recent_stats(ms, target_ms=500, min_pkts=200, max_ms=2000)
                self.dom_checked = True
                if n_s >= 600 and (d_s == 0 or wilson_upper_95(d_s, n_s) < 0.005):
                    self.wireless_exonerated = False
                    self.revoke_count += 1
                    self._clear_pre_ex()
                    self.probe_backoff_ms = 8000
                    self.probe_cooldown_ms = ms + 8000
                    self.buckets.clear()
                    return False
                if n_s >= 150 and d_s >= 1:
                    p_hat_s = d_s / n_s
                    p_lo_s = wilson_lower_95(d_s, n_s)
                    tgt = 600 if p_hat_s >= 0.015 else 1200
                    self._start_probe(ms, t_s, curr_rtt_s, cwnd, tr, p_lo_s, target_pkts=tgt)
                    return self.probe_active
        return self.probe_active


def clopper_pearson_upper_95(k: int, n: int) -> float:
    """Exact overflow-safe (log-space `math.lgamma`) one-sided 95% Clopper-Pearson upper bound."""
    if k >= n:
        return 1.0
    if k == 0:
        return 1.0 - (0.05 ** (1.0 / n))
    lo, hi = k / n, 1.0
    lg_n1 = math.lgamma(n + 1)
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        log_p = math.log(mid)
        log_q = math.log(1.0 - mid)
        cdf = 0.0
        for i in range(k + 1):
            log_term = lg_n1 - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q
            cdf += math.exp(log_term)
        if cdf > 0.05:
            lo = mid
        else:
            hi = mid
    return hi


def p3_empty_pipe_thresh(pkt_ser_ms: float, med_jitter_ms: float) -> float:
    """
    UNIFIED Link-Rate Scale-Free P3 Threshold (`max(1.5 * pkt_ser_ms, 5.0 * sigma_med)`):
      - Provides >= 4.5*sigma_med headroom above the 40 ms time-binned baseline floor across ALL
        link rates 20 Mbps .. 10 Gbps + Student-t(5) with ZERO decaying shallow-buffer clamp trap.
      - Shallow wired buffers (B_max < 5*sigma_med, e.g., 100M/10p, 1000M/50p, Drop-Tail & AQM)
        are protected strictly by Invariant #3 Null-Power Causal Wireless Exoneration (`P3LossGuard`).
    """
    return max(1.5 * pkt_ser_ms, 5.0 * med_jitter_ms)


def hamilton_split_proportional(w_agg: float, weights: list[float]) -> list[float]:
    """
    Exact Floor-1-First Largest-Remainder Hamilton Integer Split (`CE-R6-5` fix!):
    Reserves floor `1` packet per subflow BEFORE allocating `slack = max(0, w_int - n_c)`
    proportionally to `weights`, guaranteeing `sum == max(n_c, round(w_agg))` with ZERO overshoot!
    """
    n_c = len(weights)
    w_int = max(n_c, int(round(w_agg)))
    slack = max(0, w_int - n_c)
    pos_w = [max(w, 1e-12) for w in weights]
    tot_w = max(sum(pos_w), 1e-12)
    exact = [1.0 + slack * (w / tot_w) for w in pos_w]
    fls = [int(math.floor(x)) for x in exact]
    rem = w_int - sum(fls)
    order = sorted(range(n_c), key=lambda i: (exact[i] - fls[i], pos_w[i]), reverse=True)
    for idx_r in order[:rem]:
        fls[idx_r] += 1
    return [float(x) for x in fls]


def estimate_post_lag_online(
    ack_q_pts: list[deque[tuple[int, float]]],
    max_min_tau_s: float,
) -> dict[int, float]:
    """
    100% Zero-Oracle Online Post-Bottleneck Lag Estimator (used in BOTH Sec 0 and Sec 1!):
    Interpolates endpoint-observable ACK queueing-delay waveforms `q_i(t) = meas_rtt_i(t) - min_rtt_i`
    onto a 5 ms grid and maximizes Pearson cross-correlation `corr(q_i(t + l), q_0(t))` over
    `l in [-max_min_tau, +max_min_tau]`. Returns `{i: lag_s}` for every subflow `i >= 1` with `r >= 0.85`.
    """
    n_c = len(ack_q_pts)
    if n_c < 2 or not all(len(ack_q_pts[i]) >= 12 for i in range(n_c)):
        return {}
    g_lo = max(ack_q_pts[i][0][0] for i in range(n_c))
    g_hi = min(ack_q_pts[i][-1][0] for i in range(n_c))
    if g_hi - g_lo < 600:
        return {}
    grid = np.arange(g_lo, g_hi + 1, 5, dtype=float)
    qs = [
        np.interp(grid, [p[0] for p in ack_q_pts[i]], [p[1] for p in ack_q_pts[i]])
        for i in range(n_c)
    ]
    q0 = qs[0]
    if float(np.std(q0)) <= 0.002:
        return {}
    max_l = max(1, int(round(max_min_tau_s * 1000.0 / 5.0)))
    L_len = len(q0)
    votes: dict[int, float] = {}
    for i in range(1, n_c):
        qi = qs[i]
        if float(np.std(qi)) <= 0.002:
            continue
        best_r, best_l = -1.0, 0
        for l in range(-max_l, max_l + 1):
            if l >= 0:
                a, b = qi[l:], q0[: L_len - l]
            else:
                a, b = qi[: L_len + l], q0[-l:]
            if len(a) < 80:
                continue
            am = a - a.mean()
            bm = b - b.mean()
            denom = float(np.linalg.norm(am) * np.linalg.norm(bm))
            if denom > 1e-9:
                r = float(np.dot(am, bm) / denom)
                if r > best_r:
                    best_r, best_l = r, l
        if best_r >= 0.85:
            votes[i] = best_l * 0.005
    return votes


@dataclass
class RealBbrState:
    """
    Strictly endpoint-observable IETF `draft-ietf-ccwg-bbr` BBRv3 (`loss_aware=True`)
    and Linux BBRv1 (`loss_aware=False`) state machine.
    """
    loss_aware: bool = True
    cwnd: float = 15.0
    pacing_pps: float = 400.0
    bw_win: deque[float] = field(default_factory=lambda: deque(maxlen=10))
    bw_max_cur: float = 400.0
    inflight_hi: float = 1e9
    bw_lo: float = 1e9
    rtt_acks: int = 0
    rtt_losses: int = 0
    round_start_s: float = 0.0
    round_idx: int = 0
    phase: str = "startup"
    prev_bw_max: float = 0.0
    no_grow_rounds: int = 0
    last_probertt_s: float = 0.0
    probertt_int_s: float = 10.0
    probertt_end_s: float = -1.0
    cwnd_gain: float = 2.0
    clean_rounds: int = 0


def real_bbr_update(
    st: RealBbrState,
    now_s: float,
    min_rtt_s: float,
    curr_rtt_s: float,
    acks: int,
    losses: int,
    inflight_pkts: float,
    rng: np.random.Generator,
    dep_log: deque[tuple[float, int]] | None = None,
    align_delay_s: float = 0.0,
) -> bool:
    """
    100% endpoint-observable 10-RTT windowed-max BBRv3/BBRv1 update.
    When `dep_log` is supplied for heterogeneous-RTT multipath clusters (`align_delay_s > 0`),
    computes bottleneck delivery rate over the propagation-aligned departure window
    `[now_s - align_delay_s - dt, now_s - align_delay_s]` so `sum_i B_hat_i <= C` is conserved!
    """
    st.rtt_acks += acks
    st.rtt_losses += losses
    if st.phase == "probertt":
        st.cwnd_gain = 1.0
        st.cwnd = 4.0
        st.pacing_pps = max(200.0, 4.0 / max(min_rtt_s, 1e-4))
        if now_s >= st.probertt_end_s:
            st.phase = "probebw"
            st.last_probertt_s = now_s
            st.probertt_int_s = float(rng.uniform(8.0, 12.0))
            st.round_start_s = now_s
            st.rtt_acks = 0
            st.rtt_losses = 0
        return False

    if st.phase == "probebw" and (now_s - st.last_probertt_s) >= st.probertt_int_s:
        st.phase = "probertt"
        st.probertt_end_s = now_s + 0.200
        st.cwnd_gain = 1.0
        st.cwnd = 4.0
        return False

    dt = now_s - st.round_start_s
    # 1-ms discrete simulator tick resolution requires >= 2 ticks (`0.002 s`) for sub-2 ms LAN rounds
    # so delivery-rate division never suffers 1-tick quantization jitter; for RTT >= 2 ms equals exact `curr_rtt_s`!
    if dt < max(curr_rtt_s, 0.002):
        return False

    tot_round = st.rtt_acks + st.rtt_losses
    # Packet-delivered round semantics (IETF draft-ietf-ccwg-bbr, `P0-A4-4`): NEVER advance Startup/ProbeBW
    # rounds on zero-ACK ticks before the first RTT flight returns on WAN/LEO/GEO (`RTT > 150 ms`) paths,
    # and slide `round_start_s = now_s` so the first returning ACK starts a clean full-RTT measurement window!
    if tot_round == 0:
        st.round_start_s = now_s
        return False
    loss_rate = st.rtt_losses / max(1, tot_round)
    if dep_log is not None and align_delay_s > 0.0:
        t_end = now_s - align_delay_s
        t_start = t_end - dt
        aligned_acks = sum(cnt for td, cnt in dep_log if t_start < td <= t_end)
        deliv_rate = aligned_acks / dt
    else:
        deliv_rate = st.rtt_acks / dt

    round_losses = st.rtt_losses
    st.bw_win.append(deliv_rate)
    bw_max = max(st.bw_win)
    st.bw_max_cur = max(bw_max, 200.0)
    st.rtt_acks = 0
    st.rtt_losses = 0
    st.round_start_s = now_s
    st.round_idx += 1

    # IETF draft-ietf-ccwg-bbr §4.3.3.6 loss response (`loss_thresh = 2%`, `beta = 0.70`), with unconditional
    # clean-round recovery for `0 < tot_round < 10` (`P0-S2-2`: prevents permanent cwnd=12 deadlock at 2ms/sub-Mbps!)
    if st.loss_aware:
        if tot_round >= 10 and loss_rate >= 0.02:
            eff_inf = max(12.0, inflight_pkts + tot_round * 0.5)
            st.inflight_hi = max(12.0, min(st.inflight_hi, 0.70 * eff_inf))
            st.bw_lo = max(200.0, min(st.bw_lo, 0.70 * max(bw_max, 200.0)))
            st.clean_rounds = 0
            if st.phase == "startup":
                st.phase = "drain"
        elif (tot_round >= 10 and loss_rate < 0.02) or (0 < tot_round < 10 and round_losses == 0):
            st.clean_rounds += 1
            if st.clean_rounds >= 8:
                if st.inflight_hi < 1e8:
                    st.inflight_hi = min(1e9, st.inflight_hi * 1.15)
                if st.bw_lo < 1e8:
                    st.bw_lo = min(1e9, st.bw_lo * 1.15)
                st.clean_rounds = 0

    if st.phase == "startup":
        if bw_max >= 1.25 * max(st.prev_bw_max, 1e-6):
            st.prev_bw_max = bw_max
            st.no_grow_rounds = 0
        else:
            st.no_grow_rounds += 1
        if st.no_grow_rounds >= 3:
            st.phase = "drain"
    elif st.phase == "drain":
        st.phase = "probebw"
        st.round_idx = int(rng.integers(0, 8))
        st.last_probertt_s = now_s
        st.probertt_int_s = float(rng.uniform(8.0, 12.0))

    if st.phase == "startup":
        gain, cwnd_gain = 2.0, 2.0
    elif st.phase == "drain":
        gain, cwnd_gain = 0.50, 1.0
    else:
        # Exact IETF BBRv3 / Linux `tcp_bbr.c` ProbeBW cycle with 1% Cruise pacing margin
        # (`bbr_pacing_margin_percent = 1`, preventing 10-RTT max order-statistic standing-queue ratchet!)
        cycle = [1.25, 0.75, 0.99, 0.99, 0.99, 0.99, 0.99, 0.99]
        gain = cycle[st.round_idx % 8]
        # Exact Linux tcp_bbr.c / IETF BBRv3 constant ProbeBW cwnd_gain = 2.0 (prevents M>=6 queue ratcheting!)
        cwnd_gain = 2.0

    bw_eff = min(bw_max, st.bw_lo) if st.loss_aware else bw_max
    st.cwnd_gain = cwnd_gain
    st.pacing_pps = max(200.0, gain * max(bw_eff, 200.0))
    raw_cwnd = max(12.0, round(cwnd_gain * max(bw_eff, 200.0) * min_rtt_s))
    st.cwnd = min(raw_cwnd, st.inflight_hi) if st.loss_aware else raw_cwnd
    return True


@dataclass
class CubicFlowState:
    cwnd: float = 10.0
    ssthresh: float = 1e9  # RFC 9438 Slow Start until first loss!
    w_max: float = 10.0
    w_last_max: float = 0.0
    epoch_start_s: float = -1.0
    last_ack_s: float = -1.0
    origin_point: float = 10.0
    k_cubic: float = 0.0
    w_tcp: float = 10.0
    last_cut_sent_s: float = -1e9
    cuts_count: int = 0


def cubic_on_loss_sendts(
    st: CubicFlowState,
    now_s: float,
    lost_pkt_send_s: float,
    beta: float = 0.7,
    min_cwnd: float = 2.0,
) -> bool:
    """Exact RFC 9438 / RFC 6582 Packet-Send-Timestamp Coalesced Loss Response."""
    if lost_pkt_send_s <= st.last_cut_sent_s + 1e-9:
        return False
    st.last_cut_sent_s = now_s
    st.epoch_start_s = -1.0
    st.cuts_count += 1
    if st.cwnd < st.w_last_max:
        st.w_last_max = st.cwnd
        st.w_max = st.cwnd * (1.0 + beta) / 2.0
    else:
        st.w_last_max = st.cwnd
        st.w_max = st.cwnd
    st.cwnd = max(min_cwnd, st.cwnd * beta)
    st.ssthresh = st.cwnd
    return True


def cubic_on_ack_rfc9438(
    st: CubicFlowState,
    now_s: float,
    rtt_s: float,
    acked_pkts: float,
    is_cwnd_limited: bool = True,
    c_cub: float = 0.4,
    beta: float = 0.7,
    alpha_scale: float = 1.0,
) -> None:
    """
    Exact RFC 9438 Slow Start + Sec 4.3 TCP-Friendly + Sec 4.8 Pause Semantics:
      - Sec 4.8: While NOT cwnd-limited, shift `epoch_start_s += dt_pause` instead of resetting
        `epoch_start_s = -1.0` so `(origin_point, k_cubic, w_tcp)` are preserved across pauses!
    """
    dt_since_ack = max(0.0, now_s - st.last_ack_s) if st.last_ack_s >= 0.0 else 0.0
    st.last_ack_s = now_s
    if not is_cwnd_limited:
        if st.epoch_start_s >= 0.0:
            st.epoch_start_s += dt_since_ack
        return

    if st.cwnd < st.ssthresh:
        st.cwnd += acked_pkts
        return

    if st.epoch_start_s < 0.0:
        st.epoch_start_s = now_s
        if st.cwnd < st.w_max:
            st.k_cubic = ((st.w_max - st.cwnd) / max(c_cub, 1e-6)) ** (1.0 / 3.0)
            st.origin_point = st.w_max
        else:
            st.k_cubic = 0.0
            st.origin_point = st.cwnd
        st.w_tcp = st.cwnd

    t = max(0.0, now_s - st.epoch_start_s)
    w_cubic_target = c_cub * ((t + rtt_s - st.k_cubic) ** 3) + st.origin_point
    alpha_tcp = alpha_scale * (3.0 * (1.0 - beta) / (1.0 + beta))
    st.w_tcp += alpha_tcp * (acked_pkts / max(st.cwnd, 1.0))

    if w_cubic_target > st.cwnd:
        cnt = st.cwnd / max(w_cubic_target - st.cwnd, 1e-6)
        inc_cubic = acked_pkts / max(cnt, 1.0)
    else:
        inc_cubic = acked_pkts / (100.0 * max(st.cwnd, 1.0))

    st.cwnd = max(st.cwnd + inc_cubic, st.w_tcp)


def split_cluster_cwnd(w_agg: float, sf_rtts_s: list[float]) -> list[float]:
    """Exact packet-conserving Hamilton largest-remainder subflow window split."""
    n_c = len(sf_rtts_s)
    w_int = max(n_c, int(round(w_agg)))
    floor_each = min(2, w_int // n_c)
    slack = max(0, w_int - n_c * floor_each)
    inv = [1.0 / max(r, 1e-4) for r in sf_rtts_s]
    s_inv = sum(inv)
    exact = [floor_each + slack * (ir / s_inv) for ir in inv]
    base = [int(math.floor(x)) for x in exact]
    rem = w_int - sum(base)
    order = sorted(range(n_c), key=lambda i: (exact[i] - base[i], inv[i]), reverse=True)
    for k in range(rem):
        base[order[k]] += 1
    return [float(b) for b in base]


@dataclass
class SapexFlowAgent:
    """Single SAPEX-NG multipath endpoint (supports N_sapex >= 1 concurrent SAPEX flows!)."""
    n_c: int
    mp_mode: str
    subflow_rtts_ms: list[float]
    start_s: float = 0.0
    cluster_st: CubicFlowState = field(default_factory=lambda: CubicFlowState(cwnd=15.0, ssthresh=1e9, w_max=15.0))
    mp_sfs: list[CubicFlowState] = field(default_factory=list)
    mp_bbr3: RealBbrState = field(default_factory=lambda: RealBbrState(loss_aware=True, cwnd=15.0, pacing_pps=300.0))
    mp_uncoupled_bbr3: list[RealBbrState] = field(default_factory=list)
    # ZERO pre-seeded min_rtt oracle: initialized to 1e9 and learned strictly from arriving ACKs!
    min_rtt_seen_s: list[float] = field(default_factory=list)
    last_rtt_seen_s: list[float] = field(default_factory=list)
    inflight: list[float] = field(default_factory=list)
    accs: list[float] = field(default_factory=list)
    p_share_ewma: list[float] = field(default_factory=list)
    ack_q_pts: list[deque[tuple[int, float]]] = field(default_factory=list)
    lag_votes: list[deque[float]] = field(default_factory=list)
    est_post_lag_s: list[float] = field(default_factory=list)
    lag_locked: bool = False
    cluster_acc: float = 0.0
    cluster_pace_cur: float = 300.0
    dep_log: deque[tuple[float, int]] = field(default_factory=deque)
    q_now_s: float = 0.0
    q_recent_pts: deque[tuple[float, float]] = field(default_factory=deque)
    q_peak_at_loss_s: float = 0.0
    w_max_p4_hi: float = 0.0
    p4_ceiling_confirmed: bool = False
    last_ca_epoch_s: float = -1e9
    low_q_since_s: float = -1.0
    empty_q_since_s: float = -1.0
    last_loss_s: float = -1e9
    p5_deep_q_since_s: float = -1.0
    p5_deep_loss_s: float = -1.0
    p5_nondrain_since_s: float = -1.0
    p5_nondrain_peak_q_s: float = 0.0
    p5_pbw_mod_losses: int = 0
    startup_losses: int = 0
    cc_plane: str = "P5"
    plane_transitions: list[str] = field(default_factory=list)
    p4_exit_cwnd_ratios: list[float] = field(default_factory=list)
    exit_watch_end_s: float = -1.0
    exit_pre_cwnd: float = 1.0
    exit_min_cwnd: float = 1e9
    deliv_ss: int = 0

    def __post_init__(self) -> None:
        self.min_rtt_seen_s = [1e9] * self.n_c
        # Neutral RFC 6298 initial RTT placeholder (0.050s) before first ACK arrives — ZERO oracle!
        self.last_rtt_seen_s = [0.050] * self.n_c
        self.inflight = [0.0] * self.n_c
        self.accs = [0.0] * self.n_c
        self.p_share_ewma = [1.0 / max(1, self.n_c)] * self.n_c
        self.ack_q_pts = [deque() for _ in range(self.n_c)]
        self.lag_votes = [deque(maxlen=7) for _ in range(self.n_c)]
        self.est_post_lag_s = [0.0] * self.n_c
        self.mp_bbr3.round_start_s = self.start_s
        self.mp_bbr3.last_probertt_s = self.start_s
        if self.mp_mode == "v32_magic":
            self.mp_sfs = [
                CubicFlowState(cwnd=15.0 / self.n_c, ssthresh=1e9, w_max=15.0 / self.n_c)
                for _ in range(self.n_c)
            ]
        elif self.mp_mode == "uncoupled_bbr3":
            self.mp_uncoupled_bbr3 = [
                RealBbrState(loss_aware=True, cwnd=15.0, pacing_pps=300.0, round_start_s=self.start_s, last_probertt_s=self.start_s)
                for _ in range(self.n_c)
            ]


@dataclass
class CompFlowAgent:
    """Single-path competitor flow (CUBIC, IETF BBRv3, or Linux BBRv1)."""
    competitor: str
    rtt_ms: float
    cubic: CubicFlowState = field(default_factory=lambda: CubicFlowState(cwnd=15.0, ssthresh=1e9, w_max=15.0))
    bbr: RealBbrState = field(default_factory=lambda: RealBbrState(loss_aware=True, cwnd=15.0, pacing_pps=300.0))
    min_rtt_seen_s: float = 1e9
    last_rtt_seen_s: float = 0.050
    inflight: float = 0.0
    acc: float = 0.0
    deliv_ss: int = 0

    def __post_init__(self) -> None:
        self.bbr = RealBbrState(loss_aware=(self.competitor != "bbrv1"), cwnd=15.0, pacing_pps=300.0)


def simulate_real_rtt_coexistence(
    mp_mode: str,      # 'v32_magic', 'uncoupled_bbr3', 'sp_cubic', 'v4_unified' (ZERO competitor oracle!)
    competitor: str,   # 'cubic', 'bbrv3', 'bbrv1' (controls ONLY competitor flow!)
    drop_model: str,   # 'sync_droptail', 'indep_aqm', 'zero_drop_deep'
    n_c: int,
    subflow_rtts_ms: list[float],
    comp_rtt_ms: float = 40.0,
    cap_mbps: float = 50.0,
    buf_pkts: int = 120,
    duration_s: float = 45.0,
    seed: int = 42,
    n_comp: int = 1,
    n_sapex: int = 1,
    late_join_s: float = 0.0,
    pre_frac: float = 0.0,
    pre_fracs: list[float] | None = None,
    comp_end_s: float | None = None,
    cap_after_comp_mbps: float | None = None,
    transitions_out: list[str] | None = None,
    handoff_ratios_out: list[float] | None = None,
) -> tuple[float, float, float, int]:
    """
    100% 1-RTT ACK-DELAYED, PACKET-CONSERVING, MULTI-FLOW discrete-time (1 ms tick) bottleneck simulator:
      - ZERO pre-seeded `min_rtt_seen_s` oracle (all flows initialize `min_rtt = 1e9`!).
      - ZERO zero-delay queue leaks (RTT is stamped onto each enqueued packet and read 1 RTT later!).
      - Supports arbitrary pre-bottleneck propagation fraction `pre_frac in [0, 1)` via `enq_pipe`:
        packets traverse `pre_frac * prop_rtt` BEFORE reaching the shared bottleneck queue and
        `(1 - pre_frac) * prop_rtt + q_delay` AFTER departure!
      - ZERO competitor oracle inside `v4_unified`!
      - Returns `(per_sapex_share_pct, link_util_pct, ss_loss_pct, mean_sapex_cuts)`.
    """
    rng = np.random.default_rng(seed)
    dt_s = 0.001
    pkt_bits = 1500.0 * 8.0
    cap_pps = (cap_mbps * 1e6) / pkt_bits
    cap_per_tick = cap_pps * dt_s

    comps = [CompFlowAgent(competitor=competitor, rtt_ms=comp_rtt_ms) for _ in range(n_comp)]
    sapexs = [
        SapexFlowAgent(
            n_c=n_c,
            mp_mode=mp_mode,
            subflow_rtts_ms=list(subflow_rtts_ms),
            start_s=late_join_s if j == 0 else 0.0,
        )
        for j in range(n_sapex)
    ]

    # Physical channel pre-bottleneck propagation delays (NEVER exposed to v4_unified controller!)
    pf_vec = list(pre_fracs) if pre_fracs is not None else [pre_frac] * n_c
    sf_pre_ms = [pf_vec[i] * subflow_rtts_ms[i] for i in range(n_c)]
    comp_pre_ms = pf_vec[0] * comp_rtt_ms

    # enq_pipe[tick] = list of (kind, agent_idx, sf_idx, send_s) arriving at bottleneck
    enq_pipe: dict[int, list[tuple[int, int, int, float]]] = {}
    # fb_pipe[tick] = list of (kind, agent_idx, sf_idx, send_s, is_loss, meas_rtt_s)
    fb_pipe: dict[int, list[tuple[int, int, int, float, bool, float]]] = {}

    q_pkts = 0.0
    drained_ss = 0.0
    sent_ss = 0
    lost_ss = 0
    steps = int(duration_s / dt_s)
    ss_start = max(steps // 2, int((late_join_s + 12.0) / dt_s)) if late_join_s > 0.0 else (steps // 2)

    c_v32 = 0.4 / (n_c ** 2.4)
    beta_v32 = 0.70 / (1.0 + 0.16 * (n_c - 1))
    alpha_v32 = 1.0 / (n_c ** 2.3)

    for step in range(steps):
        now_s = step * dt_s
        if comp_end_s is not None and cap_after_comp_mbps is not None and now_s >= comp_end_s:
            cap_pps = (cap_after_comp_mbps * 1e6) / pkt_bits
            cap_per_tick = cap_pps * dt_s

        # 1. Deliver 1-RTT delayed ACKs & losses
        events = fb_pipe.pop(step, [])
        comp_acks = [0] * n_comp
        comp_losses: list[list[float]] = [[] for _ in range(n_comp)]
        mp_acks = [[0] * n_c for _ in range(n_sapex)]
        mp_losses: list[list[list[float]]] = [[[] for _ in range(n_c)] for _ in range(n_sapex)]

        for kind, aid, sfid, send_s, is_loss, meas_rtt_s in events:
            if kind == 0:
                ag = comps[aid]
                ag.inflight = max(0.0, ag.inflight - 1.0)
                if is_loss:
                    comp_losses[aid].append(send_s)
                else:
                    comp_acks[aid] += 1
                    ag.last_rtt_seen_s = meas_rtt_s
                    if meas_rtt_s < ag.min_rtt_seen_s:
                        ag.min_rtt_seen_s = meas_rtt_s
            else:
                sg = sapexs[aid]
                sg.inflight[sfid] = max(0.0, sg.inflight[sfid] - 1.0)
                if is_loss:
                    mp_losses[aid][sfid].append(send_s)
                else:
                    mp_acks[aid][sfid] += 1
                    sg.last_rtt_seen_s[sfid] = meas_rtt_s
                    if meas_rtt_s < sg.min_rtt_seen_s[sfid]:
                        sg.min_rtt_seen_s[sfid] = meas_rtt_s
                    q_obs_i = max(0.0, meas_rtt_s - sg.min_rtt_seen_s[sfid])
                    sg.q_now_s = q_obs_i
                    # Monotonic max deque for 2-RTT windowed recent peak queue (`P0-S2-3`: prevents 1-RTT drain bypass!)
                    while sg.q_recent_pts and sg.q_recent_pts[-1][1] <= q_obs_i:
                        sg.q_recent_pts.pop()
                    sg.q_recent_pts.append((now_s, q_obs_i))
                    if sg.cc_plane == "P5" and q_obs_i > sg.q_peak_at_loss_s:
                        sg.q_peak_at_loss_s = q_obs_i
                    if not sg.ack_q_pts[sfid] or sg.ack_q_pts[sfid][-1][0] != step:
                        sg.ack_q_pts[sfid].append((step, q_obs_i))
                    else:
                        sg.ack_q_pts[sfid][-1] = (step, q_obs_i)

        if step >= ss_start:
            for aid in range(n_comp):
                comps[aid].deliv_ss += comp_acks[aid]
            for aid in range(n_sapex):
                sapexs[aid].deliv_ss += sum(mp_acks[aid])

        # 2. Update competitor flows
        comp_cwnds = [15.0] * n_comp
        comp_paces = [300.0] * n_comp
        for aid, ag in enumerate(comps):
            min_r = ag.min_rtt_seen_s if ag.min_rtt_seen_s < 1e8 else ag.last_rtt_seen_s
            if competitor in ("bbrv3", "bbrv1"):
                real_bbr_update(
                    ag.bbr, now_s, min_r, ag.last_rtt_seen_s,
                    comp_acks[aid], len(comp_losses[aid]), ag.inflight, rng,
                )
                comp_cwnds[aid] = ag.bbr.cwnd
                comp_paces[aid] = ag.bbr.pacing_pps
            else:
                for s_ts in comp_losses[aid]:
                    cubic_on_loss_sendts(ag.cubic, now_s, s_ts, beta=0.7)
                if comp_acks[aid] > 0:
                    # Fixed Round-3 FA-10 integer deadlock (`- 1.0` matches SAPEX `is_lim`!)
                    comp_lim = (ag.inflight + comp_acks[aid]) >= max(1.0, 0.85 * ag.cubic.cwnd - 1.0)
                    cubic_on_ack_rfc9438(ag.cubic, now_s, ag.last_rtt_seen_s, float(comp_acks[aid]), is_cwnd_limited=comp_lim, c_cub=0.4, beta=0.7)
                comp_cwnds[aid] = ag.cubic.cwnd
                c_gain = 2.0 if ag.cubic.cwnd < ag.cubic.ssthresh else 1.15
                comp_paces[aid] = (ag.cubic.cwnd / max(ag.last_rtt_seen_s, 1e-4)) * c_gain

        # 3. Update SAPEX-NG flows (ZERO competitor oracle!)
        all_sf_cwnds: list[list[float]] = []
        all_sf_paces: list[list[float]] = []
        for aid, sg in enumerate(sapexs):
            if now_s < sg.start_s:
                all_sf_cwnds.append([0.0] * n_c)
                all_sf_paces.append([0.0] * n_c)
                continue

            if sg.cc_plane == "P5":
                sg.q_peak_at_loss_s *= 0.99998

            tot_mp_acks = sum(mp_acks[aid])
            tot_mp_losses = sum(len(lst) for lst in mp_losses[aid])

            m_min_u = [
                sg.min_rtt_seen_s[i] if sg.min_rtt_seen_s[i] < 1e8 else sg.last_rtt_seen_s[i]
                for i in range(n_c)
            ]

            if mp_mode == "v32_magic":
                for i in range(n_c):
                    for s_ts in mp_losses[aid][i]:
                        cubic_on_loss_sendts(sg.mp_sfs[i], now_s, s_ts, beta=beta_v32)
                    if mp_acks[aid][i] > 0:
                        cubic_on_ack_rfc9438(sg.mp_sfs[i], now_s, sg.last_rtt_seen_s[i], float(mp_acks[aid][i]), True, c_v32, beta_v32, alpha_v32)
                sf_cwnds = [sf.cwnd for sf in sg.mp_sfs]
                sf_paces = [(sf.cwnd / max(sg.last_rtt_seen_s[i], 1e-4)) * 1.15 for i, sf in enumerate(sg.mp_sfs)]
            elif mp_mode == "sp_cubic":
                for s_ts in mp_losses[aid][0]:
                    cubic_on_loss_sendts(sg.cluster_st, now_s, s_ts, beta=0.7)
                if mp_acks[aid][0] > 0:
                    is_lim = (sg.inflight[0] + mp_acks[aid][0]) >= max(1.0, 0.85 * sg.cluster_st.cwnd - 1.0)
                    cubic_on_ack_rfc9438(sg.cluster_st, now_s, sg.last_rtt_seen_s[0], float(mp_acks[aid][0]), is_cwnd_limited=is_lim, c_cub=0.4, beta=0.7)
                sf_cwnds = [sg.cluster_st.cwnd] + [0.0] * (n_c - 1)
                g_sp = 2.0 if sg.cluster_st.cwnd < sg.cluster_st.ssthresh else 1.15
                sf_paces = [(sg.cluster_st.cwnd / max(sg.last_rtt_seen_s[0], 1e-4)) * g_sp] + [0.0] * (n_c - 1)
            elif mp_mode == "uncoupled_bbr3":
                for i in range(n_c):
                    real_bbr_update(
                        sg.mp_uncoupled_bbr3[i], now_s, m_min_u[i], sg.last_rtt_seen_s[i],
                        mp_acks[aid][i], len(mp_losses[aid][i]), sg.inflight[i], rng,
                    )
                sf_cwnds = [st.cwnd for st in sg.mp_uncoupled_bbr3]
                sf_paces = [st.pacing_pps for st in sg.mp_uncoupled_bbr3]
            else:
                # UNIFIED ZERO-ORACLE PLANE C (`P5` Online Post-Bottleneck Lag-Aligned Non-HoL Little's-Law
                # IETF Cluster BBRv3 <-> `P4` Exact RFC 9438 Cluster CUBIC; ZERO pre_frac / competitor oracle!)
                # Learn relative post-bottleneck delay `L_hat_i = tau_post_i - min_k tau_post_k` 100% online
                # even when `min_rtt`s are equal (`[200,200]ms, pre_frac=[0.0, 0.9]`, S1-P0-4b)!
                max_min_tau = max(m_min_u)
                min_min_tau = min(m_min_u)
                if n_c >= 2 and step >= 1500 and step % 500 == 0:
                    win_start = step - 2000
                    for i in range(n_c):
                        while sg.ack_q_pts[i] and sg.ack_q_pts[i][0][0] < win_start:
                            sg.ack_q_pts[i].popleft()
                    votes = estimate_post_lag_online(sg.ack_q_pts, max_min_tau)
                    for i, lag_v in votes.items():
                        sg.lag_votes[i].append(lag_v)
                    if all(len(sg.lag_votes[i]) >= 1 for i in range(1, n_c)):
                        raw_lags = [0.0] + [float(np.median(sg.lag_votes[i])) for i in range(1, n_c)]
                        mn_l = min(raw_lags)
                        sg.est_post_lag_s = [x - mn_l for x in raw_lags]
                        sg.lag_locked = True
                if not sg.lag_locked:
                    sg.est_post_lag_s = [
                        (m_min_u[i] - min_min_tau) if sg.min_rtt_seen_s[i] < 1e8 else 0.0
                        for i in range(n_c)
                    ]

                # Stamp zero-oracle post-bottleneck aligned departure times `t_dep_rel = now_s - est_post_lag_s[i]`!
                for i in range(n_c):
                    if mp_acks[aid][i] > 0:
                        sg.dep_log.append((now_s - sg.est_post_lag_s[i], mp_acks[aid][i]))
                while sg.dep_log and sg.dep_log[0][0] < now_s - 4.0:
                    sg.dep_log.popleft()

                # Quadratic Little's-Law cwnd-availability with rate-conserving reallocation (`sum_i R_i == B`)
                avail = [
                    min(1.0, (sg.mp_bbr3.cwnd_gain * m_min_u[i]) / max(sg.last_rtt_seen_s[i], 1e-4))
                    for i in range(n_c)
                ]
                raw_p = [(avail[i] * avail[i]) / max(sg.last_rtt_seen_s[i], 1e-4) for i in range(n_c)]
                s_rp = max(sum(raw_p), 1e-9)
                p_base = [x / s_rp for x in raw_p]
                p_cap = [p_base[i] * avail[i] for i in range(n_c)]
                deficit = max(0.0, 1.0 - sum(p_cap))
                free_idx = [i for i in range(n_c) if avail[i] >= 0.99]
                if deficit > 1e-9 and free_idx:
                    s_free = max(sum(p_base[i] for i in free_idx), 1e-9)
                    p_share = [p_cap[i] + (deficit * p_base[i] / s_free if i in free_idx else 0.0) for i in range(n_c)]
                else:
                    s_pc = max(sum(p_cap), 1e-9)
                    p_share = [x / s_pc for x in p_cap]

                # Smooth active-tier share (~2.0s time constant, frozen during ProbeRTT so 200ms ProbeRTT
                # drain + WAN pipe refill cannot reset the ProbeBW round clock on 200ms paths!)
                if sg.mp_bbr3.phase != "probertt":
                    for i in range(n_c):
                        sg.p_share_ewma[i] = 0.9995 * sg.p_share_ewma[i] + 0.0005 * p_share[i]

                tau_rate_eff = sum(p_share[i] * m_min_u[i] for i in range(n_c))
                tau_curr_eff = sum(p_share[i] * sg.last_rtt_seen_s[i] for i in range(n_c))
                slow_tier_rtts = [sg.last_rtt_seen_s[i] for i in range(n_c) if m_min_u[i] >= 0.95 * max_min_tau]
                slow_rtt = sum(slow_tier_rtts) / max(1, len(slow_tier_rtts))
                act_rtts = [sg.last_rtt_seen_s[i] for i in range(n_c) if sg.p_share_ewma[i] >= 0.25]
                act_rtt = max(act_rtts) if act_rtts else tau_curr_eff
                bbr_round_rtt = max(tau_curr_eff, act_rtt) if sg.mp_bbr3.phase == "probebw" else max(tau_curr_eff, slow_rtt)

                align_delay_s = max(sg.est_post_lag_s)
                use_dep_align = align_delay_s > 0.005
                # Run `real_bbr_update` ONLY while in P5 so ProbeRTT clock / round_idx / rtt_acks never go stale in P4!
                if sg.cc_plane == "P5":
                    real_bbr_update(
                        sg.mp_bbr3, now_s, tau_rate_eff, bbr_round_rtt,
                        tot_mp_acks, tot_mp_losses, sum(sg.inflight), rng,
                        dep_log=sg.dep_log if use_dep_align else None,
                        align_delay_s=align_delay_s if use_dep_align else 0.0,
                    )

                # First-Principles Dual-Signature Buffer-Filler Separator (`S1-R14-FA3`, `S2-R14-FA1`, `P0-B3`, `P0-S2-1/3`):
                # Uses windowed recent peak queue `q_eval = max(q_now_s, q_recent_max_s)` over `max(8 ms, 2 * curr_rtt)`
                # so 1-RTT ProbeRTT drain at 2 ms RTT never bypasses moderate-buffer deferral (`P0-S2-3`).
                # Separates buffer-filling CUBIC from rate-bounded IETF BBRv3 (`M=1..6`, `2..200 ms`, `1.05..3.50 BDP`)
                # via two complementary physical invariants (zero curve-fitted buffer split!):
                #  1. Fast Standing-BDP Ceiling: `q_now_s >= 1.00 * tau_ref` continuously for `>= max(0.15, 60 * tau_ref)`
                #     after any moderate-buffer loss (IETF BBRv3 `cwnd_gain=2.0` caps standing queue `< 1.00 * tau_ref`).
                #  2. Non-Draining Recurrent-Loss Floor: `>= 2` coalesced ProbeBW moderate-buffer losses while
                #     `q_now_s >= 0.20 * tau_ref` continuously (zero drain `< 0.20 * tau_ref`) for `>= max(13.0, 90 * tau_ref)`
                #     spanning >= 1 full ProbeRTT period `[8, 12] s` (CUBIC `beta=0.70` never drains below `0.435 * tau_ref`,
                #     whereas BBRv3 drains `< 0.20 * tau_ref` via ProbeRTT or `inflight_hi/bw_lo = 0.70` backoff!).
                q_win_cut = now_s - max(0.008, 2.0 * max(tau_curr_eff, 1e-4))
                while sg.q_recent_pts and sg.q_recent_pts[0][0] < q_win_cut:
                    sg.q_recent_pts.popleft()
                q_eval_s = max(sg.q_now_s, sg.q_recent_pts[0][1]) if sg.q_recent_pts else sg.q_now_s

                if sg.cc_plane == "P5":
                    tau_ref = max(tau_rate_eff, 1e-4)
                    if sg.q_now_s >= 1.00 * tau_ref:
                        if sg.p5_deep_q_since_s < 0.0:
                            sg.p5_deep_q_since_s = now_s
                    else:
                        sg.p5_deep_q_since_s = -1.0
                    if sg.q_now_s >= 0.20 * tau_ref:
                        if sg.p5_nondrain_since_s < 0.0:
                            sg.p5_nondrain_since_s = now_s
                            sg.p5_nondrain_peak_q_s = sg.q_now_s
                        elif sg.q_now_s > sg.p5_nondrain_peak_q_s:
                            sg.p5_nondrain_peak_q_s = sg.q_now_s
                    else:
                        sg.p5_nondrain_since_s = -1.0
                        sg.p5_nondrain_peak_q_s = 0.0
                    trig_standing = (
                        sg.p5_deep_q_since_s >= 0.0
                        and sg.p5_deep_loss_s >= 0.0
                        and (now_s - sg.p5_deep_q_since_s) >= max(0.15, 60.0 * tau_ref)
                    )
                    trig_nondrain = (
                        sg.p5_pbw_mod_losses >= 1
                        and sg.p5_nondrain_since_s >= 0.0
                        and sg.p5_nondrain_peak_q_s >= 1.05 * tau_ref
                        and (now_s - sg.p5_nondrain_since_s) >= max(13.0, 90.0 * tau_ref)
                    )
                    if trig_standing or trig_nondrain:
                        cur_w = max(float(n_c), sum(sg.inflight) + tot_mp_acks)
                        sg.cluster_st.cwnd = cur_w
                        sg.cluster_st.ssthresh = 1e9  # Slow-Start recovery up to shared buffer ceiling with CUBIC!
                        sg.cluster_st.w_max = cur_w
                        sg.cluster_st.w_last_max = cur_w
                        sg.cluster_st.epoch_start_s = -1.0
                        sg.cluster_st.last_cut_sent_s = now_s
                        sg.q_peak_at_loss_s = q_eval_s
                        sg.w_max_p4_hi = cur_w
                        sg.p4_ceiling_confirmed = False
                        sg.last_ca_epoch_s = now_s
                        sg.low_q_since_s = -1.0
                        sg.empty_q_since_s = -1.0
                        sg.p5_deep_q_since_s = -1.0
                        sg.p5_deep_loss_s = -1.0
                        sg.p5_nondrain_since_s = -1.0
                        sg.p5_nondrain_peak_q_s = 0.0
                        sg.p5_pbw_mod_losses = 0
                        sg.cc_plane = "P4"
                        sg.plane_transitions.append("P5->P4")

                # Coalesced congestion loss response:
                #  - Shallow buffer/AQM (`q_eval_s < 1.05 * min_rtt`) OR extreme bloatbuffer (`q_eval_s >= 3.50 * min_rtt`):
                #    1 ProbeBW loss (or 3rd Startup loss) yields P5 -> P4 immediately.
                #  - Moderate buffer (`1.05 * min_rtt <= q_eval_s < 3.50 * min_rtt`): record `p5_deep_loss_s` (and
                #    increment `p5_pbw_mod_losses` during ProbeBW) and let P5 IETF BBRv3 absorb transient ProbeUp/ProbeRTT
                #    drops; enter P4 ONLY via the dual-signature standing-queue / non-draining separator above!
                all_loss_ts = sorted(ts for lst in mp_losses[aid] for ts in lst)
                for s_ts in all_loss_ts:
                    if s_ts <= sg.cluster_st.last_cut_sent_s + 1e-9:
                        continue
                    sg.last_loss_s = now_s
                    if sg.cc_plane == "P5":
                        sg.startup_losses += 1
                        tau_ref = max(tau_rate_eff, 1e-4)
                        if 1.05 * tau_ref <= q_eval_s < 3.50 * tau_ref:
                            sg.p5_deep_loss_s = now_s
                            if sg.mp_bbr3.phase == "probebw":
                                sg.p5_pbw_mod_losses += 1
                            sg.cluster_st.last_cut_sent_s = now_s
                            continue
                        if sg.mp_bbr3.phase == "probebw" or sg.startup_losses >= 3:
                            sg.p5_deep_q_since_s = -1.0
                            sg.p5_deep_loss_s = -1.0
                            sg.p5_nondrain_since_s = -1.0
                            sg.p5_nondrain_peak_q_s = 0.0
                            sg.p5_pbw_mod_losses = 0
                            cur_w = max(float(n_c), sum(sg.inflight) + tot_mp_acks)
                            sg.cluster_st.cwnd = cur_w
                            sg.cluster_st.ssthresh = cur_w
                            sg.cluster_st.w_max = cur_w
                            sg.cluster_st.w_last_max = cur_w
                            # Record active bottleneck's queue depth at loss (not stale Slow-Start max!)
                            sg.q_peak_at_loss_s = q_eval_s
                            sg.w_max_p4_hi = cur_w
                            sg.p4_ceiling_confirmed = False
                            sg.last_ca_epoch_s = now_s
                            sg.low_q_since_s = -1.0
                            sg.empty_q_since_s = -1.0
                            sg.cc_plane = "P4"
                            sg.plane_transitions.append("P5->P4")
                        else:
                            sg.cluster_st.last_cut_sent_s = now_s
                            continue
                    else:
                        sg.q_peak_at_loss_s = sg.q_now_s
                    if cubic_on_loss_sendts(sg.cluster_st, now_s, s_ts, beta=0.7, min_cwnd=float(n_c)):
                        k_prev = ((0.3 * max(sg.w_max_p4_hi, 1.0)) / 0.4) ** (1.0 / 3.0)
                        # Require a full CUBIC CA epoch (>= max(2.0, 12*RTT, k_prev)) to confirm steady P4 ceiling
                        # (blocks Slow-Start early confirmation at 150-200ms WAN RTTs, fixing S1-P0-3!)
                        if (now_s - sg.last_ca_epoch_s) >= max(2.0, 12.0 * max(tau_curr_eff, 0.02), k_prev):
                            if sg.w_max_p4_hi > 0.0 and sg.cluster_st.w_max <= 1.5 * sg.w_max_p4_hi:
                                sg.p4_ceiling_confirmed = True
                            sg.last_ca_epoch_s = now_s
                        sg.w_max_p4_hi = max(sg.w_max_p4_hi, sg.cluster_st.w_max)
                        sg.low_q_since_s = -1.0
                        sg.empty_q_since_s = -1.0

                # RTT-Scaled Analytical RFC 9438 Ceiling-Confirmed Doubling-Horizon `P4 -> P5` Quiescence
                # (`S1-P0-3`, `S2-R7-P0-2`) + `4x` Unconfirmed Empty-Pipe Escape + Complete Clean BBRv3 Re-Seed!
                if sg.cc_plane == "P4":
                    if sg.q_now_s < min(0.25 * max(sg.q_peak_at_loss_s, 0.004), tau_rate_eff):
                        if sg.low_q_since_s < 0.0:
                            sg.low_q_since_s = now_s
                    else:
                        sg.low_q_since_s = -1.0
                    if sg.q_now_s < 0.002:
                        if sg.empty_q_since_s < 0.0:
                            sg.empty_q_since_s = now_s
                    else:
                        sg.empty_q_since_s = -1.0
                    k_hi = max(sg.cluster_st.k_cubic, ((0.3 * sg.w_max_p4_hi) / 0.4) ** (1.0 / 3.0))
                    sust_req_s = max(1.0, 4.0 * max(tau_curr_eff, 0.02))
                    quiesce_req_s = max(15.0, 120.0 * max(tau_curr_eff, 0.02), 2.5 * k_hi)
                    unconf_quiesce_s = max(15.0, 250.0 * max(tau_curr_eff, 0.02), 2.5 * k_hi)
                    w_ref = max(sg.w_max_p4_hi, sg.cluster_st.w_max)
                    confirmed_exit = (
                        sg.p4_ceiling_confirmed
                        and ((now_s - sg.last_loss_s) >= quiesce_req_s)
                        and (sg.cluster_st.cwnd >= 2.0 * w_ref)
                    )
                    unconf_exit = (
                        (not sg.p4_ceiling_confirmed)
                        and ((now_s - sg.last_loss_s) >= unconf_quiesce_s)
                        and sg.empty_q_since_s >= 0.0
                        and (now_s - sg.empty_q_since_s) >= max(2.0, 8.0 * max(tau_curr_eff, 0.02))
                        and (sg.cluster_st.cwnd >= 4.0 * w_ref)
                    )
                    if (
                        sg.low_q_since_s >= 0.0
                        and (now_s - sg.low_q_since_s) >= sust_req_s
                        and (confirmed_exit or unconf_exit)
                    ):
                        pre_exit_cwnd = sg.cluster_st.cwnd
                        sg.cc_plane = "P5"
                        sg.startup_losses = 0
                        sg.w_max_p4_hi = 0.0
                        sg.p4_ceiling_confirmed = False
                        sg.last_ca_epoch_s = -1e9
                        sg.low_q_since_s = -1.0
                        sg.empty_q_since_s = -1.0
                        sg.p5_deep_q_since_s = -1.0
                        sg.p5_deep_loss_s = -1.0
                        sg.p5_nondrain_since_s = -1.0
                        sg.p5_nondrain_peak_q_s = 0.0
                        sg.p5_pbw_mod_losses = 0
                        sg.q_peak_at_loss_s = sg.q_now_s
                        # Complete clean BBRv3 handoff re-seed (exact P4 delivery-rate continuity `cwnd_0 == pre_exit_cwnd`,
                        # ZERO 2x tick-0 overshoot, drain standing P4 queue if `q_now_s > 2ms`, fresh ProbeRTT clock!)
                        est_bw = max(200.0, pre_exit_cwnd / max(tau_curr_eff, 1e-4))
                        has_standing_q = sg.q_now_s > 0.002
                        sg.mp_bbr3.inflight_hi = 1e9
                        sg.mp_bbr3.bw_lo = 1e9
                        sg.mp_bbr3.clean_rounds = 0
                        sg.mp_bbr3.rtt_acks = 0
                        sg.mp_bbr3.rtt_losses = 0
                        sg.mp_bbr3.bw_win.clear()
                        sg.mp_bbr3.bw_win.append(est_bw)
                        sg.mp_bbr3.bw_max_cur = est_bw
                        sg.mp_bbr3.phase = "probebw"
                        sg.mp_bbr3.round_idx = 1 if has_standing_q else 2  # 0.75x Drain if q>2ms else 0.99x Cruise
                        sg.mp_bbr3.cwnd_gain = min(2.0, max(1.0, tau_curr_eff / max(tau_rate_eff, 1e-4)))
                        sg.mp_bbr3.pacing_pps = (0.75 if has_standing_q else 0.99) * est_bw
                        sg.mp_bbr3.cwnd = pre_exit_cwnd
                        sg.mp_bbr3.round_start_s = now_s
                        sg.mp_bbr3.last_probertt_s = now_s
                        sg.mp_bbr3.probertt_int_s = float(rng.uniform(8.0, 12.0))
                        # Measure ACTUAL minimum post-handoff cwnd over [t_exit, t_exit + 1.0s] (NOT algebraic exit tick!)
                        sg.exit_pre_cwnd = pre_exit_cwnd
                        sg.exit_min_cwnd = 1e9
                        sg.exit_watch_end_s = now_s + 1.0
                        sg.plane_transitions.append("P4->P5")

                if sg.cc_plane == "P5":
                    sg.cluster_pace_cur = sg.mp_bbr3.pacing_pps
                    if sg.mp_bbr3.phase == "probertt":
                        sg.cluster_st.cwnd = sg.mp_bbr3.cwnd
                        sf_cwnds = hamilton_split_proportional(sg.mp_bbr3.cwnd, p_share)
                    elif not sg.mp_bbr3.bw_win:
                        sg.cluster_st.cwnd = sg.mp_bbr3.cwnd
                        sf_cwnds = split_cluster_cwnd(sg.mp_bbr3.cwnd, m_min_u)
                    else:
                        bw_use = min(sg.mp_bbr3.bw_max_cur, sg.mp_bbr3.bw_lo)
                        raw_cc = max(12.0, round(sg.mp_bbr3.cwnd_gain * bw_use * tau_rate_eff))
                        sg.cluster_st.cwnd = min(raw_cc, sg.mp_bbr3.inflight_hi)
                        raw_sf = [
                            max(1e-9, sg.mp_bbr3.cwnd_gain * (p_share[i] * bw_use) * m_min_u[i])
                            for i in range(n_c)
                        ]
                        sf_cwnds = hamilton_split_proportional(sg.cluster_st.cwnd, raw_sf)
                    sf_paces = []  # P5 uses single cluster-level pacer `sg.cluster_pace_cur` directly!
                else:
                    # P4 Exact RFC 9438 Cluster CUBIC
                    sf_cwnds_prev = split_cluster_cwnd(sg.cluster_st.cwnd, sg.last_rtt_seen_s)
                    agg_pps = sum(sf_cwnds_prev[i] / max(sg.last_rtt_seen_s[i], 1e-4) for i in range(n_c))
                    cluster_rtt_s = sum(sf_cwnds_prev) / max(agg_pps, 1e-6)
                    if tot_mp_acks > 0:
                        is_lim = (sum(sg.inflight) + tot_mp_acks) >= max(1.0, 0.80 * sum(sf_cwnds_prev) - 1.0)
                        cubic_on_ack_rfc9438(sg.cluster_st, now_s, cluster_rtt_s, float(tot_mp_acks), is_cwnd_limited=is_lim, c_cub=0.4, beta=0.7)
                    sf_cwnds = split_cluster_cwnd(sg.cluster_st.cwnd, sg.last_rtt_seen_s)
                    sf_paces = [(sf_cwnds[i] / max(sg.last_rtt_seen_s[i], 1e-4)) * 1.15 for i in range(n_c)]

                # Record actual post-handoff min cwnd ratio over the full 1.0s window after P4 -> P5!
                if sg.exit_watch_end_s > 0.0:
                    if sg.cluster_st.cwnd < sg.exit_min_cwnd:
                        sg.exit_min_cwnd = sg.cluster_st.cwnd
                    if now_s >= sg.exit_watch_end_s:
                        sg.p4_exit_cwnd_ratios.append(sg.exit_min_cwnd / max(sg.exit_pre_cwnd, 1.0))
                        sg.exit_watch_end_s = -1.0

            all_sf_cwnds.append(sf_cwnds)
            all_sf_paces.append(sf_paces)

        # 4. Generate packet transmissions respecting inflight <= cwnd & schedule pre-bottleneck arrival
        for aid, ag in enumerate(comps):
            if comp_end_s is not None and now_s >= comp_end_s:
                continue
            c_room = max(0.0, comp_cwnds[aid] - ag.inflight)
            if c_room >= 1.0:
                ag.acc = min(c_room, ag.acc + comp_paces[aid] * dt_s)
            else:
                ag.acc = min(ag.acc, 0.999)
            k = min(int(ag.acc), int(math.floor(c_room + 1e-6)))
            ag.acc = max(0.0, ag.acc - k)
            ag.inflight += k
            if k > 0:
                enq_tick = step + int(round(comp_pre_ms))
                enq_pipe.setdefault(enq_tick, []).extend([(0, aid, 0, now_s)] * k)

        for aid, sg in enumerate(sapexs):
            if now_s < sg.start_s:
                continue
            if mp_mode == "v4_unified" and sg.cc_plane == "P5":
                # Work-Conserving 1x-BDP Non-HoL Per-Subflow Cwnd Credit under the Single Cluster Pacing Cap (S1-P0-4a / S2-P0-2):
                # When balanced (sum(inflight) < cluster_cwnd), sends up to exact cluster_cwnd (2x BDP); when a draining
                # slow subflow temporarily holds sum(inflight) >= cluster_cwnd, under-committed fast subflows still receive
                # exact 1x-BDP (`sf_cwnds[j] / cwnd_gain`) Non-HoL pipe-fill credit so they NEVER starve AND never over-inflate!
                cg_div = max(sg.mp_bbr3.cwnd_gain, 1.0)
                bdp_sf_rooms = [max(0, int(math.floor(max(1.0, all_sf_cwnds[aid][j] / cg_div) - sg.inflight[j] + 1e-6))) for j in range(n_c)]
                c_tot_room = max(0, int(math.floor(sg.cluster_st.cwnd - sum(sg.inflight) + 1e-6)))
                tot_room = float(max(c_tot_room, sum(bdp_sf_rooms)))
                if tot_room >= 1.0:
                    sg.cluster_acc = min(tot_room, sg.cluster_acc + sg.cluster_pace_cur * dt_s)
                else:
                    sg.cluster_acc = min(sg.cluster_acc, 0.999)
                k_tot = min(int(sg.cluster_acc), int(tot_room))
                sg.cluster_acc = max(0.0, sg.cluster_acc - k_tot)
                for _ in range(k_tot):
                    if sum(sg.inflight) + 1.0 <= sg.cluster_st.cwnd + 1e-6:
                        elig = [j for j in range(n_c) if sg.inflight[j] + 1.0 <= all_sf_cwnds[aid][j] + 1e-6] or list(range(n_c))
                    else:
                        elig = [j for j in range(n_c) if sg.inflight[j] + 1.0 <= max(1.0, all_sf_cwnds[aid][j] / cg_div) + 1e-6]
                    if not elig:
                        break
                    best_i = min(
                        elig,
                        key=lambda j: (
                            0 if (sg.min_rtt_seen_s[j] >= 1e8 and sg.inflight[j] < 1.0) else 1,
                            sg.inflight[j] / max(all_sf_cwnds[aid][j], 0.25),
                        ),
                    )
                    sg.inflight[best_i] += 1.0
                    enq_tick = step + int(round(sf_pre_ms[best_i]))
                    enq_pipe.setdefault(enq_tick, []).append((1, aid, best_i, now_s))
            else:
                for i in range(n_c):
                    room_i = max(0.0, all_sf_cwnds[aid][i] - sg.inflight[i])
                    if room_i >= 1.0:
                        sg.accs[i] = min(room_i, sg.accs[i] + all_sf_paces[aid][i] * dt_s)
                    else:
                        sg.accs[i] = min(sg.accs[i], 0.999)
                    k = min(int(sg.accs[i]), int(math.floor(room_i + 1e-6)))
                    sg.accs[i] = max(0.0, sg.accs[i] - k)
                    sg.inflight[i] += k
                    if k > 0:
                        enq_tick = step + int(round(sf_pre_ms[i]))
                        enq_pipe.setdefault(enq_tick, []).extend([(1, aid, i, now_s)] * k)

        arrivals = enq_pipe.pop(step, [])
        if len(arrivals) > 1:
            rng.shuffle(arrivals)

        # 5. Packet-conserving queue enqueue / drop & schedule REAL 1-RTT delayed feedback
        for kind, aid, sfid, send_s in arrivals:
            base_rtt_s = (comps[aid].rtt_ms if kind == 0 else sapexs[aid].subflow_rtts_ms[sfid]) / 1000.0
            enq_q_delay_s = q_pkts / cap_pps
            meas_rtt_s = base_rtt_s + enq_q_delay_s
            pre_s = (comp_pre_ms if kind == 0 else sf_pre_ms[sfid]) / 1000.0
            post_s = max(0.0, meas_rtt_s - pre_s)
            deliv_tick = step + max(1, int(round(post_s / dt_s)))
            dropped = False
            if drop_model == "sync_droptail":
                if q_pkts + 1.0 > buf_pkts:
                    dropped = True
                else:
                    q_pkts += 1.0
            elif drop_model == "indep_aqm":
                if q_pkts + 1.0 > buf_pkts:
                    dropped = True
                else:
                    p_drop = 0.0
                    if q_pkts > 0.35 * buf_pkts:
                        p_drop = min(0.08, 0.015 * ((q_pkts - 0.35 * buf_pkts) / (0.65 * buf_pkts)))
                    if p_drop > 0.0 and rng.random() < p_drop:
                        dropped = True
                    else:
                        q_pkts += 1.0
            elif drop_model == "zero_drop_deep":
                if q_pkts + 1.0 > buf_pkts:
                    dropped = True
                else:
                    q_pkts += 1.0
            else:
                raise ValueError(drop_model)

            if step >= ss_start:
                sent_ss += 1
                if dropped:
                    lost_ss += 1
            fb_pipe.setdefault(deliv_tick, []).append((kind, aid, sfid, send_s, dropped, meas_rtt_s))

        # 6. Drain bottleneck link
        dr = min(q_pkts, cap_per_tick)
        q_pkts = max(0.0, q_pkts - cap_per_tick)
        if step >= ss_start:
            drained_ss += dr

    tot_ss = max(1, sum(ag.deliv_ss for ag in comps) + sum(sg.deliv_ss for sg in sapexs))
    # Report per-SAPEX flow share (`sapexs[0]` when `late_join_s > 0`, mean per SAPEX flow otherwise)
    if late_join_s > 0.0:
        per_sapex_share = 100.0 * sapexs[0].deliv_ss / tot_ss
    else:
        per_sapex_share = 100.0 * (sum(sg.deliv_ss for sg in sapexs) / max(1, n_sapex)) / tot_ss
    util = 100.0 * drained_ss / max(1e-9, (steps - ss_start) * cap_per_tick)
    loss_pct = 100.0 * lost_ss / max(1, sent_ss)
    if mp_mode == "v32_magic":
        cuts = int(round(float(np.mean([sum(s.cuts_count for s in sg.mp_sfs) for sg in sapexs]))))
    else:
        cuts = int(round(float(np.mean([sg.cluster_st.cuts_count for sg in sapexs]))))
    if transitions_out is not None and sapexs:
        transitions_out.extend(sapexs[0].plane_transitions)
    if handoff_ratios_out is not None and sapexs:
        handoff_ratios_out.extend(sapexs[0].p4_exit_cwnd_ratios)
    return per_sapex_share, util, loss_pct, cuts


def run_departure_conservation_audit() -> None:
    """Section 0 (R16 Hardened): Zero-Oracle Online Lag, Hamilton Split Conservation (`CE-R6-5`) & P3 Batch Bit-Exactness."""
    print("=== 0. Zero-Oracle Online Post-Lag, Hamilton Conservation & P3 Batch Equivalence Audit (R16) ===")
    # 0a. CE-R6-5 exact floor-1-first Hamilton integer conservation regression (was sum=14 != 12 in R6!)
    h_ce = hamilton_split_proportional(12.0, [0.01, 0.01, 100.0])
    assert h_ce == [1.0, 1.0, 10.0] and sum(h_ce) == 12.0, f"Hamilton overshoot: {h_ce}"
    h_pr = hamilton_split_proportional(4.0, [0.05, 0.05, 0.90])
    assert sum(h_pr) == 4.0 and all(x >= 1.0 for x in h_pr), f"ProbeRTT Hamilton mismatch: {h_pr}"
    print(f"  CE-R6-5 Hamilton conservation: w=12 [0.01,0.01,100] -> {h_ce} (sum={sum(h_ce):.0f}); ProbeRTT w=4 -> {h_pr} (sum={sum(h_pr):.0f})")

    # 0b. Bit-exact equivalence between `ScaleFreeP3Tracker.on_ack` and `on_ack_batch` at 200 Mbps (3000 ms)
    r_b1 = np.random.default_rng(20260701)
    r_b2 = np.random.default_rng(20260701)
    tr_seq = ScaleFreeP3Tracker(10.0)
    tr_bat = ScaleFreeP3Tracker(10.0)
    max_bdiff = 0.0
    for ms_b in range(3000):
        a_s = 10.0 + r_b1.normal(0.0, 1.0, 17)
        a_b = 10.0 + r_b2.normal(0.0, 1.0, 17)
        for v_s in a_s:
            tr_seq.on_ack(ms_b, float(v_s))
        tr_bat.on_ack_batch(ms_b, a_b)
        max_bdiff = max(
            max_bdiff,
            abs(tr_seq.min_fwd_owd - tr_bat.min_fwd_owd),
            abs(tr_seq.sigma_med - tr_bat.sigma_med),
            abs(tr_seq.last_med_fwd - tr_bat.last_med_fwd),
            abs(tr_seq.est_pkt_ser_ms - tr_bat.est_pkt_ser_ms),
        )
    assert max_bdiff == 0.0, f"on_ack_batch diverged from on_ack: max_diff={max_bdiff}"
    print(f"  ScaleFreeP3Tracker on_ack vs on_ack_batch (200M, 3000ms): max_diff = {max_bdiff:.3e}  [bit-exact!]")

    rng = np.random.default_rng(20260601)
    cap_pps = 4166.67
    win_dt = 0.050

    def max_win_ratio(ts: list[float]) -> float:
        ts_s = sorted(ts)
        best = 0
        j = 0
        for i in range(len(ts_s)):
            while j < len(ts_s) and ts_s[j] - ts_s[i] <= win_dt + 1e-9:
                j += 1
            if j - i > best:
                best = j - i
        return (best / win_dt) / cap_pps

    cases = [
        ("Het [10,200]ms pf=0.0", [0.010, 0.200], [0.0, 0.0]),
        ("Het [10,200]ms pf=0.5", [0.010, 0.200], [0.5, 0.5]),
        ("Het [10,200]ms pf=0.9", [0.010, 0.200], [0.9, 0.9]),
        ("Eq [200,200]ms a[0,.9]", [0.200, 0.200], [0.0, 0.9]),
    ]
    for lbl, rtts_s, pfs in cases:
        post_d = [(1.0 - pfs[i]) * rtts_s[i] for i in range(2)]
        min_post = min(post_d)
        true_lag = [pd - min_post for pd in post_d]

        # Generate realistic multi-burst bottleneck queueing waveform q_bn(t) and observe 1-RTT delayed ACKs
        # arriving at t_ack = t_dep + post_d[i] with realistic 0.3 ms measurement jitter, then run the
        # EXACT SAME `estimate_post_lag_online` function used in Section 1!
        ack_q_pts: list[deque[tuple[int, float]]] = [deque(maxlen=4000), deque(maxlen=4000)]
        t_grid_ms = np.arange(0, 1400, 5)
        q_bn = np.zeros_like(t_grid_ms, dtype=float)
        for center, width, amp in [(260.0, 45.0, 0.018), (640.0, 60.0, 0.024), (1020.0, 50.0, 0.020)]:
            q_bn += amp * np.exp(-0.5 * ((t_grid_ms - center) / width) ** 2)
        for k_idx, t_dep_ms in enumerate(t_grid_ms):
            for i in range(2):
                t_ack_ms = int(round(float(t_dep_ms) + post_d[i] * 1000.0))
                q_obs = max(0.0, float(q_bn[k_idx]) + float(rng.normal(0.0, 0.0003)))
                ack_q_pts[i].append((t_ack_ms, q_obs))
        votes = estimate_post_lag_online(ack_q_pts, max(rtts_s))
        assert 1 in votes, f"Online lag estimator failed to lock on {lbl}"
        raw_hat = [0.0, votes[1]]
        mn_hat = min(raw_hat)
        est_lag = [x - mn_hat for x in raw_hat]
        err_ms = max(abs(est_lag[i] - true_lag[i]) for i in range(2)) * 1000.0

        # Worst-case non-overlapping physical departures at the bottleneck:
        delta_pre = abs(pfs[1] * rtts_s[1] - pfs[0] * rtts_s[0])
        gap = max(win_dt, delta_pre)
        unaligned: list[float] = []
        online_aligned: list[float] = []
        n_half = int(round(cap_pps * win_dt))
        for k in range(n_half):
            td0 = 1.000 + (k + 0.5) / cap_pps
            ta0 = td0 + post_d[0]
            unaligned.append(ta0 - rtts_s[0])
            online_aligned.append(ta0 - est_lag[0])
            td1 = 1.000 + gap + (k + 0.5) / cap_pps
            ta1 = td1 + post_d[1]
            unaligned.append(ta1 - rtts_s[1])
            online_aligned.append(ta1 - est_lag[1])
        u_rat = max_win_ratio(unaligned)
        a_rat = max_win_ratio(online_aligned)
        print(
            f"  {lbl:<23}: true_L=[{true_lag[0]*1000:5.1f},{true_lag[1]*1000:5.1f}]ms, "
            f"est_L=[{est_lag[0]*1000:5.1f},{est_lag[1]*1000:5.1f}]ms (err={err_ms:.1f}ms) | "
            f"unaligned={u_rat:.3f}x C, online_aligned={a_rat:.3f}x C"
        )
        assert err_ms <= 6.0, f"Online lag error too high on {lbl}: {err_ms:.1f}ms"
        if delta_pre > 0.005:
            assert u_rat >= 1.95, f"Expected worst-case unaligned collision on {lbl}, got {u_rat:.3f}x"
        assert a_rat <= 1.08, f"Online-aligned conservation violated on {lbl}: {a_rat:.3f}x C"


def run_unified_fairness_and_bbr_audit() -> None:
    print("\n=== 1. UNIFIED ZERO-ORACLE 1-RTT-Delayed Multi-Flow Fairness & BBR Coexistence Audit (R16) ===")
    print(f"  {'Scenario':<42} | {'Ref/Base':>9} | {'v4 Unif':>8} | {'Util%':>6} | {'Loss%':>6} | {'Cuts':>4} | {'Status'}")
    print("  " + "-" * 102)

    # Part A: CUBIC Coexistence (M=1, 4, 10; 2SAPEX+2CUBIC; Mod 1.15-1.50BDP; deep buf=400/2500; shallow AQM; Het-RTT; LowRTT 2ms; LateJoin!)
    cubic_cases = [
        ("CUBIC Sync (buf=120), n_c=1", "sync_droptail", 1, [40.0], 40.0, 50.0, 120, 1, 1, 0.0, 42.0, 56.0),
        ("CUBIC Sync (buf=120), n_c=2", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 1, 1, 0.0, 42.0, 56.0),
        ("CUBIC Sync (buf=120), n_c=4", "sync_droptail", 4, [40.0, 40.0, 40.0, 40.0], 40.0, 50.0, 120, 1, 1, 0.0, 42.0, 56.0),
        ("CUBIC Mod 1.15B (50M/40ms b192) [R16]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 192, 1, 1, 0.0, 38.0, 58.0),
        ("CUBIC Mod 1.20B (50M/40ms b200) [R16]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 200, 1, 1, 0.0, 40.0, 58.0),
        ("CUBIC Mod 1.25B (50M/40ms b208) [R16]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 208, 1, 1, 0.0, 40.0, 58.0),
        ("CUBIC Mod (buf=250, 1.5 BDP), n_c=2 [15]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 250, 1, 1, 0.0, 40.0, 58.0),
        ("CUBIC Mod 1.20B (100M/100ms b1000) [R16]", "sync_droptail", 2, [100.0, 100.0], 100.0, 100.0, 1000, 1, 1, 0.0, 40.0, 58.0),
        ("CUBIC Mod 1.15B (500M/150ms b7200) [R16]", "sync_droptail", 2, [150.0, 150.0], 150.0, 500.0, 7200, 1, 1, 0.0, 36.0, 58.0),
        ("CUBIC Mod 1.25B (500M/150ms b7800) [R16]", "sync_droptail", 2, [150.0, 150.0], 150.0, 500.0, 7800, 1, 1, 0.0, 36.0, 58.0),
        ("CUBIC DEEP (buf=400), n_c=2", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 400, 1, 1, 0.0, 40.0, 58.0),
        ("CUBIC V-DEEP (buf=2500), n_c=2 [R3 Atk]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 2500, 1, 1, 0.0, 35.0, 60.0),
        ("CUBIC Indep AQM (buf=120), n_c=2", "indep_aqm", 2, [40.0, 40.0], 40.0, 50.0, 120, 1, 1, 0.0, 42.0, 56.0),
        ("CUBIC Indep AQM (buf=120), n_c=4", "indep_aqm", 4, [40.0, 40.0, 40.0, 40.0], 40.0, 50.0, 120, 1, 1, 0.0, 42.0, 56.0),
        ("CUBIC 20ms AQM (buf=120), n_c=2 [R3 Atk]", "indep_aqm", 2, [20.0, 20.0], 20.0, 50.0, 120, 1, 1, 0.0, 40.0, 56.0),
        ("CUBIC 10M/60 AQM, n_c=2 [R3 Atk]", "indep_aqm", 2, [40.0, 40.0], 40.0, 10.0, 60, 1, 1, 0.0, 40.0, 56.0),
        ("CUBIC Het [20,60] vs 20ms Sync", "sync_droptail", 2, [20.0, 60.0], 20.0, 50.0, 120, 1, 1, 0.0, 38.0, 56.0),
        ("CUBIC Het [20,120] vs 20ms Sync", "sync_droptail", 2, [20.0, 120.0], 20.0, 50.0, 120, 1, 1, 0.0, 38.0, 56.0),
        ("CUBIC Het [10,200] vs 10ms Shallow AQM", "indep_aqm", 2, [10.0, 200.0], 10.0, 50.0, 25, 1, 1, 0.0, 36.0, 56.0),
        ("CUBIC M=4 Sync (fair=20%) [R3 Atk]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 4, 1, 0.0, 14.0, 26.0),
        ("CUBIC M=4 AQM (fair=20%) [R3 Atk]", "indep_aqm", 2, [40.0, 40.0], 40.0, 50.0, 120, 4, 1, 0.0, 14.0, 26.0),
        ("CUBIC M=10 AQM (fair=9.1%) [R3 Atk]", "indep_aqm", 2, [40.0, 40.0], 40.0, 50.0, 120, 10, 1, 0.0, 6.0, 14.0),
        ("2 SAPEX + 2 CUBIC (fair=25%) [R3 Atk]", "indep_aqm", 2, [40.0, 40.0], 40.0, 50.0, 120, 2, 2, 0.0, 18.0, 32.0),
        ("CUBIC LateJoin t=6s (buf=120) [R3 Atk]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 1, 1, 6.0, 38.0, 58.0),
        ("CUBIC LowRTT 2ms 1000M/b160 [R12]", "sync_droptail", 2, [2.0, 2.0], 2.0, 1000.0, 160, 1, 1, 0.0, 42.0, 58.0),
        ("CUBIC LowRTT 2ms 1000M/b250 (n=8) [R16]", "sync_droptail", 2, [2.0, 2.0], 2.0, 1000.0, 250, 1, 1, 0.0, 40.0, 58.0),
    ]
    for label, dm, nc, rtts, crtt, cap, buf, n_comp, n_sapex, lj, lo, hi in cubic_cases:
        n_s = 8 if "(n=8)" in label else (3 if ("Mod " in label and "[R16]" in label) else (4 if (n_comp >= 4 or buf >= 400 or n_sapex > 1 or lj > 0) else 6))
        dur = 20.0 if "(n=8)" in label else (60.0 if ("Mod " in label and cap >= 100.0) else (120.0 if buf >= 2500 else (75.0 if buf >= 400 else 45.0)))
        n_s32 = min(n_s, 3) if "[R16]" in label else n_s
        s32 = float(np.mean([
            simulate_real_rtt_coexistence("v32_magic", "cubic", dm, nc, rtts, crtt, cap, buf, dur, 200 + k, n_comp, n_sapex, lj)[0]
            for k in range(n_s32)
        ]))
        r4 = [
            simulate_real_rtt_coexistence("v4_unified", "cubic", dm, nc, rtts, crtt, cap, buf, dur, 200 + k, n_comp, n_sapex, lj)
            for k in range(n_s)
        ]
        s4 = float(np.mean([x[0] for x in r4]))
        min_s4 = float(np.min([x[0] for x in r4]))
        u4 = float(np.mean([x[1] for x in r4]))
        l4 = float(np.mean([x[2] for x in r4]))
        c4 = int(round(float(np.mean([x[3] for x in r4]))))
        ok_min = (min_s4 >= 35.0) if "(n=8)" in label else True
        ok = "PASS" if (lo <= s4 <= hi and u4 >= 90.0 and ok_min) else "FAIL"
        print(f"  {label:<42} | {s32:8.1f}% | {s4:7.1f}% | {u4:5.1f}% | {l4:5.2f}% | {c4:4d} | {ok} [{lo:.0f}-{hi:.0f}%]")
        assert lo <= s4 <= hi and u4 >= 90.0 and ok_min, f"Unified CUBIC failed on {label}: share={s4:.1f}%, min={min_s4:.1f}%, util={u4:.1f}%"

    sp20_vs_60 = float(np.mean([simulate_real_rtt_coexistence("sp_cubic", "cubic", "sync_droptail", 1, [20.0], 60.0, 50.0, 120, seed=300 + k)[0] for k in range(6)]))
    mp20_60_vs_60 = float(np.mean([simulate_real_rtt_coexistence("v4_unified", "cubic", "sync_droptail", 2, [20.0, 60.0], 60.0, 50.0, 120, seed=300 + k)[0] for k in range(6)]))
    ok_g1 = "PASS" if mp20_60_vs_60 <= sp20_vs_60 + 2.0 else "FAIL"
    print(f"  {'RFC 6356 Goal 1 [20,60] vs 60ms CUBIC':<42} | 1c:{sp20_vs_60:4.1f}% | {mp20_60_vs_60:7.1f}% |    --- |    --- |  --- | {ok_g1} (<=1c+2%)")
    assert mp20_60_vs_60 <= sp20_vs_60 + 2.0

    # Part B: Faithful IETF BBRv3 Coexistence (Deep M=1/6, Mod 1.2-2.4BDP M=1/6, LowRTT 1ms/2ms LAN/DC, Lossy M=1/4, 2SAPEX+2BBRv3, ALL Het-RTTs!)
    bbr3_cases = [
        ("BBRv3 Deep (buf=2500), n_c=2 (fair=50%)", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 2500, 1, 1, 42.0, 58.0),
        ("BBRv3 Deep (buf=2500), n_c=4 (fair=50%)", "zero_drop_deep", 4, [40.0, 40.0, 40.0, 40.0], 40.0, 50.0, 2500, 1, 1, 42.0, 58.0),
        ("BBRv3 LowRTT 1ms n_c=2 (1000M/b2000)[13]", "zero_drop_deep", 2, [1.0, 1.0], 1.0, 1000.0, 2000, 1, 1, 42.0, 58.0),
        ("BBRv3 LowRTT 1ms n_c=4 (1000M/b2000)[13]", "zero_drop_deep", 4, [1.0, 1.0, 1.0, 1.0], 1.0, 1000.0, 2000, 1, 1, 42.0, 58.0),
        ("BBRv3 LowRTT 2ms n_c=2 (100M/b500)  [13]", "zero_drop_deep", 2, [2.0, 2.0], 2.0, 100.0, 500, 1, 1, 42.0, 58.0),
        ("BBRv3 LowRTT 2ms 1000M/b200 (n=6)   [16]", "zero_drop_deep", 2, [2.0, 2.0], 2.0, 1000.0, 200, 1, 1, 42.0, 58.0),
        ("BBRv3 LowRTT 2ms 1000M/b250 (n=6)   [16]", "zero_drop_deep", 2, [2.0, 2.0], 2.0, 1000.0, 250, 1, 1, 42.0, 58.0),
        ("BBRv3 LowRTT 2ms 1000M/b300 (n=6)   [16]", "zero_drop_deep", 2, [2.0, 2.0], 2.0, 1000.0, 300, 1, 1, 42.0, 58.0),
        ("BBRv3 Mod 1.2BDP (50M/40ms b200 60s)[16]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 200, 1, 1, 40.0, 58.0),
        ("BBRv3 Mod 1.5BDP (50M/40ms b250 60s)[15]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 250, 1, 1, 40.0, 58.0),
        ("BBRv3 Mod 2.0BDP (50M/40ms b333 60s)[15]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 333, 1, 1, 42.0, 58.0),
        ("BBRv3 Mod 2.4BDP (50M/40ms b400 60s)[15]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 400, 1, 1, 42.0, 58.0),
        ("BBRv3 Mod 1.2BDP M=6 (50M/40m b200) [16]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 200, 5, 1, 9.0, 22.0),
        ("BBRv3 Mod 1.5BDP M=6 (50M/40m b250) [16]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 250, 5, 1, 9.0, 22.0),
        ("BBRv3 Mod 1.2BDP (100M/100m b1000)  [16]", "zero_drop_deep", 2, [100.0, 100.0], 100.0, 100.0, 1000, 1, 1, 40.0, 62.0),
        ("BBRv3 WAN 150ms (500M/b15000 60s)   [15]", "zero_drop_deep", 2, [150.0, 150.0], 150.0, 500.0, 15000, 1, 1, 42.0, 58.0),
        ("BBRv3 WAN 200ms (500M/b20000 60s)   [15]", "zero_drop_deep", 2, [200.0, 200.0], 200.0, 500.0, 20000, 1, 1, 42.0, 58.0),
        ("BBRv3 Deep M=6 (fair=14.3%) [R3 Atk]", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 2500, 6, 1, 9.0, 20.0),
        ("BBRv3 LOSSY (buf=120), M=1 [IETF 2%]", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 1, 1, 28.0, 60.0),
        ("BBRv3 LOSSY (buf=120), M=4 (fair=20%)", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 4, 1, 14.0, 26.0),
        ("2 SAPEX + 2 BBRv3 (buf=120, fair=25%)", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 2, 2, 16.0, 32.0),
    ]
    for label, dm, nc, rtts, crtt, cap, buf, n_comp, n_sapex, lo, hi in bbr3_cases:
        dur_b = 20.0 if "(n=6)" in label else (15.0 if (cap >= 100.0 and max(rtts) <= 2.0) else (60.0 if ("60s" in label or "100M/100m" in label) else 45.0))
        n_s = 6 if "(n=6)" in label else (3 if ("Mod " in label or (cap >= 500.0 and (max(rtts) <= 2.0 or max(rtts) >= 150.0))) else (6 if (n_comp >= 6 or dm == "zero_drop_deep") else 4))
        n_su = min(n_s, 3) if "[16]" in label else n_s
        u_s = float(np.mean([
            simulate_real_rtt_coexistence("uncoupled_bbr3", "bbrv3", dm, nc, rtts, crtt, cap, buf, dur_b, 410 + k, n_comp, n_sapex)[0]
            for k in range(n_su)
        ]))
        r4 = [
            simulate_real_rtt_coexistence("v4_unified", "bbrv3", dm, nc, rtts, crtt, cap, buf, dur_b, 410 + k, n_comp, n_sapex)
            for k in range(n_s)
        ]
        s4 = float(np.mean([x[0] for x in r4]))
        u4 = float(np.mean([x[1] for x in r4]))
        l4 = float(np.mean([x[2] for x in r4]))
        c4 = int(round(float(np.mean([x[3] for x in r4]))))
        max_c4 = max(x[3] for x in r4)
        if dm == "sync_droptail":
            # Lossy drop-tail vs IETF 2%-loss BBRv3: P4 enters Cluster CUBIC and tracks single-path RFC 9438 CUBIC parity!
            sp_c = float(np.mean([
                simulate_real_rtt_coexistence("sp_cubic", "bbrv3", dm, 1, [rtts[0]], crtt, cap, buf, 45.0, 410 + k, n_comp, n_sapex)[0]
                for k in range(n_s)
            ]))
            ok = "PASS" if (abs(s4 - sp_c) <= 4.0 and s4 <= hi and u4 >= 93.0) else "FAIL"
            print(f"  {label:<42} | {u_s:4.0f}/1c{sp_c:2.0f}% | {s4:7.1f}% | {u4:5.1f}% | {l4:5.2f}% | {c4:4d} | {ok} [1c-par+-4%]")
            assert abs(s4 - sp_c) <= 4.0 and s4 <= hi and u4 >= 93.0, f"Lossy BBRv3 CUBIC-parity failed on {label}: {s4:.1f}% vs sp_cubic={sp_c:.1f}%, util={u4:.2f}%"
        else:
            u_min_b = 88.0 if (cap >= 1000.0 and buf <= 200 and "[16]" in label) else (93.0 if "[16]" in label else 95.0)
            c_ok = (max_c4 == 0) if "[16]" in label else True
            ok = "PASS" if (lo <= s4 <= hi and u4 >= u_min_b and c_ok) else "FAIL"
            print(f"  {label:<42} | {u_s:8.1f}% | {s4:7.1f}% | {u4:5.1f}% | {l4:5.2f}% | {c4:4d} | {ok} [{lo:.0f}-{hi:.0f}%]")
            assert lo <= s4 <= hi and u4 >= u_min_b and c_ok, f"Unified BBRv3 failed on {label}: share={s4:.1f}%, util={u4:.1f}%, max_c4={max_c4}"

    # Het-RTT & Equal-RTT Asym-PreFrac BBRv3 RFC 6356 Goal 1 & Fast-Peer Non-Starvation (incl. R6 S1/S2 attacks!)
    bbr3_het_cases = [
        ("BBRv3 Het [20,60] vs 20ms Deep", [20.0, 60.0], 20.0, 2500, 45.0, [0.0, 0.0]),
        ("BBRv3 Het [20,120] vs 20ms Deep", [20.0, 120.0], 20.0, 2500, 45.0, [0.0, 0.0]),
        ("BBRv3 Het [20,120] vs 120ms Deep", [20.0, 120.0], 120.0, 2500, 45.0, [0.0, 0.0]),
        ("BBRv3 Het [10,200] vs 200ms Deep [R3]", [10.0, 200.0], 200.0, 4000, 60.0, [0.0, 0.0]),
        ("BBRv3 Het [10,200] vs 200ms pf=0.5 [R4]", [10.0, 200.0], 200.0, 4000, 60.0, [0.5, 0.5]),
        ("BBRv3 Het [10,200] vs 200ms pf=0.9 [R4]", [10.0, 200.0], 200.0, 4000, 60.0, [0.9, 0.9]),
        ("BBRv3 Het [10,200] vs 10ms Deep [R4]", [10.0, 200.0], 10.0, 4000, 60.0, [0.0, 0.0]),
        ("BBRv3 Het [10,200] vs 10ms pf=0.5 [R6]", [10.0, 200.0], 10.0, 4000, 60.0, [0.5, 0.5]),
        ("BBRv3 Het [10,200] vs 10ms pf=0.9 [R6]", [10.0, 200.0], 10.0, 4000, 60.0, [0.9, 0.9]),
        ("BBRv3 Het [10,120] vs 10ms Deep [R4]", [10.0, 120.0], 10.0, 2500, 60.0, [0.0, 0.0]),
        ("BBRv3 Het [20,200] vs 20ms Deep [R4]", [20.0, 200.0], 20.0, 4000, 60.0, [0.0, 0.0]),
        ("BBRv3 Het [20,200] vs 20ms pf=0.5 [R6]", [20.0, 200.0], 20.0, 4000, 60.0, [0.5, 0.5]),
        ("BBRv3 Eq [200,200] vs 200ms a[0,.9][R6]", [200.0, 200.0], 200.0, 4000, 60.0, [0.0, 0.9]),
    ]
    for label, rtts, crtt, buf, dur, pfs in bbr3_het_cases:
        n_s = 6 if (max(rtts) >= 200.0 or (crtt <= 20.0 and max(rtts) >= 120.0)) else 4
        sp_lo = float(np.mean([simulate_real_rtt_coexistence("uncoupled_bbr3", "bbrv3", "zero_drop_deep", 1, [min(rtts)], crtt, 50.0, buf, dur, 430 + k, pre_frac=pfs[0])[0] for k in range(n_s)]))
        sp_hi = float(np.mean([simulate_real_rtt_coexistence("uncoupled_bbr3", "bbrv3", "zero_drop_deep", 1, [max(rtts)], crtt, 50.0, buf, dur, 430 + k, pre_frac=pfs[-1])[0] for k in range(n_s)]))
        r4 = [simulate_real_rtt_coexistence("v4_unified", "bbrv3", "zero_drop_deep", 2, rtts, crtt, 50.0, buf, dur, 430 + k, pre_fracs=pfs) for k in range(n_s)]
        s4 = float(np.mean([x[0] for x in r4]))
        u4 = float(np.mean([x[1] for x in r4]))
        l4 = float(np.mean([x[2] for x in r4]))
        c4 = int(round(float(np.mean([x[3] for x in r4]))))
        hi_env = max(sp_lo, sp_hi) + 5.0
        ok = "PASS" if (35.0 <= s4 <= hi_env and u4 >= 95.0) else "FAIL"
        print(f"  {label:<42} | {sp_lo:3.0f}-{sp_hi:3.0f}%* | {s4:7.1f}% | {u4:5.1f}% | {l4:5.2f}% | {c4:4d} | {ok} [35%..SP_max]")
        assert 35.0 <= s4 <= hi_env and u4 >= 95.0, f"Het-RTT BBRv3 failed on {label}: {s4:.1f}% vs SP [{sp_lo:.1f}%, {sp_hi:.1f}%]"

    # Part C: Faithful Linux BBRv1 Coexistence (Deep = exact 50% parity; Shallow = honest Ware et al. IMC 2019 boundary!)
    r_b1_deep_sp = float(np.mean([simulate_real_rtt_coexistence("sp_cubic", "bbrv1", "zero_drop_deep", 1, [40.0], 40.0, 50.0, 2500, 45.0, 500 + k)[0] for k in range(4)]))
    r_b1_deep_v4 = [simulate_real_rtt_coexistence("v4_unified", "bbrv1", "zero_drop_deep", 2, [40.0, 40.0], 40.0, 50.0, 2500, 45.0, 500 + k) for k in range(4)]
    s_b1d = float(np.mean([x[0] for x in r_b1_deep_v4]))
    u_b1d = float(np.mean([x[1] for x in r_b1_deep_v4]))
    l_b1d = float(np.mean([x[2] for x in r_b1_deep_v4]))
    c_b1d = int(round(float(np.mean([x[3] for x in r_b1_deep_v4]))))
    ok_b1d = "PASS" if (42.0 <= s_b1d <= 58.0 and u_b1d >= 95.0) else "FAIL"
    print(f"  {'Linux BBRv1 Deep (buf=2500), n_c=2 [R3]':<42} | 1c:{r_b1_deep_sp:4.1f}% | {s_b1d:7.1f}% | {u_b1d:5.1f}% | {l_b1d:5.2f}% | {c_b1d:4d} | {ok_b1d} [42-58%]")
    assert 42.0 <= s_b1d <= 58.0 and u_b1d >= 95.0

    # Honest documented boundary: Shallow-buffer legacy loss-ignoring BBRv1 (Ware et al. IMC 2019):
    # Both SP-CUBIC and SAPEX-NG P4 yield to non-yielding BBRv1 (zero self-latching/loss-explosion!).
    r_b1_sh_sp = float(np.mean([simulate_real_rtt_coexistence("sp_cubic", "bbrv1", "sync_droptail", 1, [40.0], 40.0, 50.0, 120, 45.0, 510 + k)[0] for k in range(4)]))
    r_b1_sh_v4 = [simulate_real_rtt_coexistence("v4_unified", "bbrv1", "sync_droptail", 2, [40.0, 40.0], 40.0, 50.0, 120, 45.0, 510 + k) for k in range(4)]
    s_b1s = float(np.mean([x[0] for x in r_b1_sh_v4]))
    u_b1s = float(np.mean([x[1] for x in r_b1_sh_v4]))
    l_b1s = float(np.mean([x[2] for x in r_b1_sh_v4]))
    c_b1s = int(round(float(np.mean([x[3] for x in r_b1_sh_v4]))))
    print(f"  {'Linux BBRv1 Shallow (buf=120) [BOUNDARY]':<42} | 1c:{r_b1_sh_sp:4.1f}% | {s_b1s:7.1f}% | {u_b1s:5.1f}% | {l_b1s:5.2f}% | {c_b1s:4d} | BOUNDARY (Ware19)")
    assert abs(s_b1s - r_b1_sh_sp) <= 10.0 and l_b1s <= 5.0 and u_b1s >= 95.0

    # Part D: High-BDP WAN CUBIC Non-Flapping (`S1-P0-3`, `S2-R7-P0-2`) across 10 Sync/AQM/LJ rows
    # (incl. 500M/200ms/b500 & 1000M/150ms/b500!) + Clean Zero-Bounce BBRv3 Handoff (`buf=600` & `Early depart t=3s`)!
    wan_bdp_cases = [
        ("WAN CUBIC 500M/150ms/b500  Sync [R8]", "sync_droptail", [150.0, 150.0], 150.0, 500.0, 500, 180.0, 0.0, 820),
        ("WAN CUBIC 500M/200ms/b500  Sync [R9]", "sync_droptail", [200.0, 200.0], 200.0, 500.0, 500, 180.0, 0.0, 830),
        ("WAN CUBIC 1000M/150ms/b500 Sync [R9]", "sync_droptail", [150.0, 150.0], 150.0, 1000.0, 500, 180.0, 0.0, 840),
        ("WAN CUBIC 500M/150ms/b1000 Sync [R8]", "sync_droptail", [150.0, 150.0], 150.0, 500.0, 1000, 180.0, 0.0, 800),
        ("WAN CUBIC 500M/150ms/b1000 AQM  [R8]", "indep_aqm",     [150.0, 150.0], 150.0, 500.0, 1000, 180.0, 0.0, 850),
        ("WAN CUBIC 500M/150ms/b2000 AQM  [R8]", "indep_aqm",     [150.0, 150.0], 150.0, 500.0, 2000, 180.0, 0.0, 850),
        ("WAN CUBIC 1000M/100ms/b1500 Syn [R8]", "sync_droptail", [100.0, 100.0], 100.0, 1000.0, 1500, 180.0, 0.0, 810),
        ("WAN CUBIC 1000M/100ms/b1500 AQM [R8]", "indep_aqm",     [100.0, 100.0], 100.0, 1000.0, 1500, 180.0, 0.0, 850),
        ("WAN CUBIC 1000M/150ms/b1000 Syn [R8]", "sync_droptail", [150.0, 150.0], 150.0, 1000.0, 1000, 180.0, 0.0, 850),
        ("WAN CUBIC 500M/150ms/b1000 LJ15 [R8]", "sync_droptail", [150.0, 150.0], 150.0, 500.0, 1000, 180.0, 15.0, 850),
    ]
    tot_wan_flapping_runs, tot_wan_runs = 0, 0
    for label, dm_w, rtts, crtt, cap, buf, dur, lj_w, s_base in wan_bdp_cases:
        flaps_list: list[int] = []
        r4_w = []
        for k in range(3):
            tr_w: list[str] = []
            r4_w.append(
                simulate_real_rtt_coexistence(
                    "v4_unified", "cubic", dm_w, 2, rtts, crtt, cap, buf, dur, s_base + k,
                    late_join_s=lj_w, transitions_out=tr_w,
                )
            )
            flaps_list.append(tr_w.count("P4->P5"))
        s4 = float(np.mean([x[0] for x in r4_w]))
        u4 = float(np.mean([x[1] for x in r4_w]))
        l4 = float(np.mean([x[2] for x in r4_w]))
        c4 = int(round(float(np.mean([x[3] for x in r4_w]))))
        fl_runs = sum(1 for f in flaps_list if f > 0)
        tot_wan_flapping_runs += fl_runs
        tot_wan_runs += 3
        u_min_w = 88.0 if (cap >= 1000.0 and buf <= 500) else (92.0 if dm_w == "indep_aqm" else 94.0)
        ok_w = "PASS" if (fl_runs == 0 and 38.0 <= s4 <= 58.0 and u4 >= u_min_w) else "FAIL"
        print(f"  {label:<42} | fl={fl_runs:1d}/3   | {s4:7.1f}% | {u4:5.1f}% | {l4:5.2f}% | {c4:4d} | {ok_w} [0-flap 38-58%]")
        assert fl_runs == 0 and 38.0 <= s4 <= 58.0 and u4 >= u_min_w, (
            f"High-BDP WAN CUBIC flapped/failed on {label}: flaps={flaps_list}, sh={s4:.1f}%, util={u4:.1f}%"
        )
    ub_wan = 100.0 * clopper_pearson_upper_95(tot_wan_flapping_runs, tot_wan_runs)
    print(f"  => High-BDP WAN CUBIC Total: {tot_wan_flapping_runs}/{tot_wan_runs} flapping runs (1s 95% CP UB={ub_wan:.2f}%)")

    # Dynamic P5->P4->P5 Recovery + Zero Bounce-Back + Actual 1.0s Post-Handoff `min_cwnd/pre_cwnd >= 0.95`
    # across standard (`b600` [0.45 BDP]), tight (`b400` [0.30 BDP]), early departure (`ce=3s`), `3x` release,
    # non-vacuous exiting deep-buffer `40ms b2500 50->400M`, stayed-P4 `10ms b2500`, AND sub-5ms `LowRTT 2ms` (`S2-B4`!)
    for dyn_lbl, rtt_d, ce_s, buf_d, cap2_d, dur_d, req_exit in [
        ("Dynamic P5->P4->P5 (50->400M b600) [R10]", 40.0, 20.0,  600, 400.0, 55.0, True),
        ("Early Depart t=3s  (50->400M b600) [R10]", 40.0,  3.0,  600, 400.0, 55.0, True),
        ("Dynamic P5->P4->P5 (50->400M b400) [R10]", 40.0, 20.0,  400, 400.0, 55.0, True),
        ("Dynamic 3x Release (50->150M b400) [R10]", 40.0, 20.0,  400, 150.0, 55.0, False),
        ("Dynamic Deep b2500 (10ms 50->150M) [R11]", 10.0, 20.0, 2500, 150.0, 55.0, False),
        ("Dynamic Deep b2500 (40ms 50->400M) [R12]", 40.0, 20.0, 2500, 400.0, 65.0, True),
        ("Dynamic LowRTT 2ms (50->400M b80)  [R12]",  2.0, 20.0,   80, 400.0, 55.0, False),
    ]:
        p4_to_p5_ok = 0
        zero_bounce_ok = 0
        bounce_cnt = 0
        rec_utils = []
        handoff_ratios: list[float] = []
        for k in range(4):
            tr_log: list[str] = []
            hr_log: list[float] = []
            _, u_rec, _, _ = simulate_real_rtt_coexistence(
                "v4_unified", "cubic", "sync_droptail", 2, [rtt_d, rtt_d], rtt_d, 50.0, buf_d,
                duration_s=dur_d, seed=520 + int(ce_s) * 10 + int(cap2_d) + buf_d + k, n_comp=1, n_sapex=1,
                comp_end_s=ce_s, cap_after_comp_mbps=cap2_d, transitions_out=tr_log, handoff_ratios_out=hr_log,
            )
            rec_utils.append(u_rec)
            handoff_ratios.extend(hr_log)
            if tr_log == ["P5->P4", "P4->P5"]:
                p4_to_p5_ok += 1
                zero_bounce_ok += 1
            elif ("P5->P4" in tr_log) and ("P4->P5" in tr_log):
                p4_to_p5_ok += 1
                bounce_cnt += 1
        u_rec_m = float(np.mean(rec_utils))
        has_hr = len(handoff_ratios) > 0
        min_hr = min(handoff_ratios) if has_hr else float("nan")
        hr_str = f"hr>={min_hr:.2f}" if has_hr else "N/A(0ex)"
        if req_exit:
            ok_rec = "PASS" if (p4_to_p5_ok == 4 and zero_bounce_ok == 4 and has_hr and min_hr >= 0.95) else "FAIL"
            print(
                f"  {dyn_lbl:<42} |   1c->0c  | {zero_bounce_ok}/4 cln | {u_rec_m:5.1f}% | "
                f"{hr_str:>8} |  --- | {ok_rec} [4/4 0-bnc, >=0.95x]"
            )
            assert p4_to_p5_ok == 4 and zero_bounce_ok == 4 and has_hr and min_hr >= 0.95, (
                f"{dyn_lbl} failed: rec={p4_to_p5_ok}/4, zero_bounce={zero_bounce_ok}/4, hr={hr_str}"
            )
        else:
            hr_ok = (not has_hr) or (min_hr >= 0.95)
            ok_rec = "PASS" if (bounce_cnt == 0 and u_rec_m >= 88.0 and hr_ok) else "FAIL"
            print(
                f"  {dyn_lbl:<42} |   1c->0c  | e={p4_to_p5_ok} b={bounce_cnt} | {u_rec_m:5.1f}% | "
                f"{hr_str:>8} |  --- | {ok_rec} [0-bnc, u>=88%]"
            )
            assert bounce_cnt == 0 and u_rec_m >= 88.0 and hr_ok, (
                f"{dyn_lbl} failed: ex={p4_to_p5_ok}/4, bounce={bounce_cnt}/4, util={u_rec_m:.1f}%, hr={hr_str}"
            )


def _run_empty_pipe_rate_scale_test(
    cap_mbps: float,
    jitter_ms: float,
    seed: int,
    noise_dist: str = "normal",
    duration_ms: int = 60000,
) -> tuple[int, int, int, int, float, int, int]:
    """
    FULL 60-SECOND (60,000 ms) Empty-Pipe Scale-Invariance Audit across 20 Mbps .. 10 Gbps & Student-t(5)
    with LIVE cold-start Null-Power `P3LossGuard` (starts conservative, causally exonerates wireless on
    packet-interleaved 2% loss with ZERO false revocations and >=99.9% post-exoneration suppression!).
    """
    rng = np.random.default_rng(seed)
    dt_s = 0.001
    cap_pps = (cap_mbps * 1e6) / (1500.0 * 8.0)
    pkts_per_ms = max(1, int(round(cap_pps * dt_s)))
    tr = ScaleFreeP3Tracker(init_med_fwd=10.0)
    lg = P3LossGuard()
    sup_ok, tot_w = 0, 0
    post_sup_ok, post_tot_w = 0, 0
    t5_scale = jitter_ms * math.sqrt(3.0 / 5.0)
    for ms in range(duration_ms):
        t_s = ms * dt_s
        if ms >= 1000:
            if pkts_per_ms >= 100:
                pos_list: list[int] = []
                cur = int(rng.geometric(0.02)) - 1
                while cur < pkts_per_ms:
                    pos_list.append(cur)
                    cur += int(rng.geometric(0.02))
                l_pos = pos_list
            else:
                l_pos = np.flatnonzero(rng.random(pkts_per_ms) < 0.02).tolist()
        else:
            l_pos = []
        n_ok = pkts_per_ms - len(l_pos)
        if n_ok > 0:
            if noise_dist == "student_t5":
                owds = 10.0 + rng.standard_t(5, n_ok) * t5_scale
            else:
                owds = 10.0 + rng.normal(0.0, jitter_ms, n_ok)
            if n_ok >= 10:
                tr.on_ack_batch(ms, owds)
            else:
                for v in owds:
                    tr.on_ack(ms, float(v))
        # Send timestamps are 1 RTT (40 ms) earlier; during active probe only half rate is sent, still 2% wireless!
        send_ts = t_s - 0.040
        if len(l_pos) == 0:
            lg.on_ack_n(pkts_per_ms, tr.last_med_fwd, ms, send_ts)
        else:
            prev = 0
            for pos in l_pos:
                lg.on_ack_n(pos - prev, tr.last_med_fwd, ms, send_ts)
                was_ex = lg.wireless_exonerated
                is_p4 = lg.classify_loss(ms, tr, send_s=send_ts)
                tot_w += 1
                if not is_p4:
                    sup_ok += 1
                if was_ex:
                    post_tot_w += 1
                    if not is_p4:
                        post_sup_ok += 1
                prev = pos + 1
            lg.on_ack_n(pkts_per_ms - prev, tr.last_med_fwd, ms, send_ts)
        lg.maybe_step_probe(ms, t_s, 0.040, max(100.0, pkts_per_ms * 40.0), tr)
    return sup_ok, tot_w, post_sup_ok, post_tot_w, tr.sigma_med, lg.exon_count, lg.revoke_count


def _run_shallow_wired_fifo_test(jitter_ms: float, seed: int) -> tuple[int, int, float, float]:
    """
    REAL 100 Mbps / 18-pkt Packet-Level FIFO Test A (Round-14 Zero-Oracle):
      - Uncapped greedy RFC 9438 CUBIC fills the shallow 18-pkt (2.16 ms) buffer under Gaussian jitter,
        using actual `curr_rtt_s`, zero-oracle `tr.est_pkt_ser_ms`, and exact FIFO delivery ordering.
      - Uses the EXACT SAME `ScaleFreeP3Tracker` + Null-Power `P3LossGuard` as `EmptyPipe-60s`,
        `Test A2`, & `Test B`!
    """
    rng = np.random.default_rng(seed)
    dt_s = 0.001
    cap_mbps = 100.0
    cap_pps = (cap_mbps * 1e6) / (1500.0 * 8.0)
    cap_per_tick = cap_pps * dt_s
    buf_pkts = 18

    st = CubicFlowState(cwnd=20.0, ssthresh=1e9, w_max=20.0)
    inflight = 0.0
    acc = 0.0
    q_pkts = 0.0
    tr = ScaleFreeP3Tracker(init_med_fwd=10.0)
    lg = P3LossGuard()

    cong_drops = 0
    p4_classified = 0
    fb_pipe: dict[int, list[tuple[float, bool, float]]] = {}

    for ms in range(8000):
        t_s = ms * dt_s
        evs = fb_pipe.pop(ms, [])
        if len(evs) > 1:
            evs.sort(key=lambda e: (e[0], e[1]))
        acks = 0
        for send_s, is_drop, fwd_owd in evs:
            inflight = max(0.0, inflight - 1.0)
            if not is_drop:
                acks += 1
                mf = tr.on_ack(ms, fwd_owd)
                lg.on_ack_n(1, mf, ms, send_s)
            else:
                is_p4 = lg.classify_loss(ms, tr, send_s=send_s, cwnd=st.cwnd, wmax=st.w_max, sst=st.ssthresh)
                if ms >= 1000:
                    cong_drops += 1
                    if is_p4:
                        p4_classified += 1
                if is_p4:
                    cubic_on_loss_sendts(st, t_s, send_s, beta=0.7)

        curr_rtt_s = max(0.010, (tr.last_med_fwd + 10.0) / 1000.0)
        p3_dr = lg.maybe_step_probe(ms, t_s, curr_rtt_s, st.cwnd, tr)
        if acks > 0:
            is_lim = (not p3_dr) and ((inflight + acks) >= max(1.0, 0.85 * st.cwnd - 1.0))
            cubic_on_ack_rfc9438(st, t_s, curr_rtt_s, float(acks), is_cwnd_limited=is_lim, c_cub=0.4, beta=0.7)

        room = max(0.0, st.cwnd - inflight)
        pace = (st.cwnd / curr_rtt_s) * (0.50 if p3_dr else (2.0 if st.cwnd < st.ssthresh else 1.15))
        if room >= 1.0:
            acc = min(room, acc + pace * dt_s)
        else:
            acc = min(acc, 0.999)
        n_s = min(int(acc), int(math.floor(room + 1e-6)))
        acc = max(0.0, acc - n_s)
        inflight += n_s

        for _ in range(n_s):
            enq_q_ms = (q_pkts / cap_pps) * 1000.0
            fwd_owd = 10.0 + enq_q_ms + float(rng.normal(0.0, jitter_ms))
            deliv_ms = ms + max(1, int(round(20.0 + enq_q_ms)))
            dropped = (q_pkts + 1.0) > buf_pkts
            if not dropped:
                q_pkts += 1.0
            fb_pipe.setdefault(deliv_ms, []).append((t_s, dropped, fwd_owd))

        q_pkts = max(0.0, q_pkts - cap_per_tick)

    final_thr = p3_empty_pipe_thresh(tr.est_pkt_ser_ms, tr.sigma_med)
    return p4_classified, cong_drops, tr.sigma_med, final_thr


def _run_shallow_wired_coex_test(
    cap_mbps: float,
    buf_pkts: int,
    jitter_ms: float,
    seed: int,
    duration_s: float = 60.0,
    n_comp: int = 1,
    aqm: bool = False,
    wire_p: float = 0.0,
    wire_until_s: float = 1e9,
    comp_from_s: float = 0.0,
    bdp_init: bool = False,
    use_lg: bool = True,
    base_rtt_ms: float = 40.0,
    drift_ppm: float = 0.0,
    markov_eburst: float = 1.0,
) -> tuple[float, float, float, float, int, int]:
    """
    FULL 60-SECOND Shallow & Deep Wired Drop-Tail/AQM Coexistence (`1v1..1v30`), Closed-Loop Solo Wireless
    (`20M..1000M`, `1%..3%`, `RTT=40..150 ms`), AND Mid-Flow `Wireless -> Shallow-Wired` Revocation Test A2/A3
    (Round-14 Zero-Oracle `tr.est_pkt_ser_ms`!).
    """
    rng = np.random.default_rng(seed)
    dt_s = 0.001
    cap_pps = (cap_mbps * 1e6) / (1500.0 * 8.0)
    cap_per_tick = cap_pps * dt_s
    half_rtt_ms = 0.5 * base_rtt_ms
    bdp = cap_pps * (base_rtt_ms / 1000.0)

    tr = ScaleFreeP3Tracker(init_med_fwd=half_rtt_ms)
    lg = P3LossGuard()
    init_s = 0.8 * bdp if bdp_init else 20.0
    sap = CubicFlowState(cwnd=init_s, ssthresh=(init_s if bdp_init else 1e9), w_max=init_s)
    init_c = 0.5 * bdp if bdp_init else 20.0
    comps = [CubicFlowState(cwnd=init_c, ssthresh=(init_c if bdp_init else 1e9), w_max=init_c) for _ in range(n_comp)]
    si, sa, q_pkts = 0.0, 0.0, 0.0
    ci = [0.0] * n_comp
    ca = [0.0] * n_comp
    mk_state = 0
    mk_p_stay = max(0.0, 1.0 - 1.0 / max(1.0, markov_eburst))
    s_del, c_del, s_sent, s_lost, p4_hits, drops = 0, 0, 0, 0, 0, 0
    fb_pipe: dict[int, list[tuple[int, float, bool, bool, float]]] = {}
    dur_ms = int(round(duration_s * 1000.0))
    ss_ms = dur_ms // 2

    for ms in range(dur_ms):
        t_s = ms * dt_s
        wp_cur = wire_p if t_s < wire_until_s else 0.0
        comp_on = (n_comp > 0) and (t_s >= comp_from_s)
        evs = fb_pipe.pop(ms, [])
        if len(evs) > 1:
            # Sort congestion tail drops after ACKs of the same send tick, preserving uniform wireless drop interleaving!
            evs.sort(key=lambda e: (e[1], e[2]))
        sak = 0
        caks = [0] * n_comp
        for fid, send_s, is_cong, is_wire, fwd_owd in evs:
            if fid > 0:
                j = fid - 1
                ci[j] = max(0.0, ci[j] - 1.0)
                if is_cong or is_wire:
                    cubic_on_loss_sendts(comps[j], t_s, send_s, beta=0.7)
                else:
                    caks[j] += 1
                    if ms >= ss_ms:
                        c_del += 1
            else:
                si = max(0.0, si - 1.0)
                if not is_cong and not is_wire:
                    sak += 1
                    if ms >= ss_ms:
                        s_del += 1
                    mf = tr.on_ack(ms, fwd_owd)
                    if use_lg:
                        lg.on_ack_n(1, mf, ms, send_s)
                else:
                    if ms >= ss_ms:
                        s_lost += 1
                        drops += 1
                    if use_lg:
                        is_p4 = lg.classify_loss(ms, tr, send_s=send_s, cwnd=sap.cwnd, wmax=sap.w_max, sst=sap.ssthresh)
                    else:
                        fq = max(0.0, tr.last_med_fwd - tr.min_fwd_owd) if tr.min_fwd_owd < 1e8 else 0.0
                        is_p4 = fq > p3_empty_pipe_thresh(tr.est_pkt_ser_ms, tr.sigma_med)
                    if is_p4:
                        if ms >= ss_ms:
                            p4_hits += 1
                        cubic_on_loss_sendts(sap, t_s, send_s, beta=0.7)

        rtt_s = max(half_rtt_ms / 1000.0, (tr.last_med_fwd + half_rtt_ms) / 1000.0)
        p3_dr = lg.maybe_step_probe(ms, t_s, rtt_s, sap.cwnd, tr) if use_lg else False
        if use_lg and lg.just_exonerated and lg.pre_ex_cwnd > 0.0:
            # RFC 3522 Eifel undo of spurious pre-exoneration wireless cuts (consumed & zeroed immediately!)
            u_cwnd, u_wmax, u_sst = lg.consume_eifel_undo(ms)
            sap.cwnd = max(sap.cwnd, u_cwnd)
            sap.w_max = max(sap.w_max, u_wmax)
            sap.ssthresh = max(sap.ssthresh, u_sst)
        if sak > 0:
            s_lim = (not p3_dr) and ((si + sak) >= max(1.0, 0.85 * sap.cwnd - 1.0))
            cubic_on_ack_rfc9438(sap, t_s, rtt_s, float(sak), s_lim, 0.4, 0.7)
        if comp_on:
            for j in range(n_comp):
                if caks[j] > 0:
                    cubic_on_ack_rfc9438(comps[j], t_s, rtt_s, float(caks[j]), (ci[j] + caks[j]) >= max(1.0, 0.85 * comps[j].cwnd - 1.0), 0.4, 0.7)

        rm_s = max(0.0, sap.cwnd - si)
        pc_s = (sap.cwnd / rtt_s) * (0.50 if p3_dr else (2.0 if sap.cwnd < sap.ssthresh else 1.15))
        sa = min(rm_s, sa + pc_s * dt_s) if rm_s >= 1.0 else min(sa, 0.999)
        ns_p = min(int(sa), int(math.floor(rm_s + 1e-6)))
        sa = max(0.0, sa - ns_p)
        si += ns_p
        arr = [(0, t_s)] * ns_p
        if comp_on:
            for j in range(n_comp):
                rm_c = max(0.0, comps[j].cwnd - ci[j])
                pc_c = (comps[j].cwnd / rtt_s) * (2.0 if comps[j].cwnd < comps[j].ssthresh else 1.15)
                ca[j] = min(rm_c, ca[j] + pc_c * dt_s) if rm_c >= 1.0 else min(ca[j], 0.999)
                nc_p = min(int(ca[j]), int(math.floor(rm_c + 1e-6)))
                ca[j] = max(0.0, ca[j] - nc_p)
                ci[j] += nc_p
                arr.extend([(j + 1, t_s)] * nc_p)
        if len(arr) > 1:
            rng.shuffle(arr)
        for fid, send_s in arr:
            if fid == 0 and ms >= ss_ms:
                s_sent += 1
            eq_ms = (q_pkts / cap_pps) * 1000.0
            fwd_owd = half_rtt_ms + eq_ms + drift_ppm * 1e-6 * ms + float(rng.normal(0.0, jitter_ms))
            deliv_ms = ms + max(1, int(round(base_rtt_ms + eq_ms)))
            if aqm:
                if (q_pkts + 1.0) > buf_pkts:
                    is_c = True
                elif q_pkts > 0.25 * buf_pkts:
                    is_c = rng.random() < (0.05 * ((q_pkts - 0.25 * buf_pkts) / max(1.0, 0.75 * buf_pkts)))
                else:
                    is_c = False
            else:
                is_c = (q_pkts + 1.0) > buf_pkts
            if not is_c:
                q_pkts += 1.0
            if (not is_c) and wp_cur > 0.0:
                if markov_eburst > 1.0 + 1e-6:
                    mk_p_enter = wp_cur * (1.0 - mk_p_stay) / max(1e-6, 1.0 - wp_cur)
                    mk_state = 1 if (rng.random() < (mk_p_stay if mk_state else mk_p_enter)) else 0
                    is_w = bool(mk_state)
                else:
                    is_w = rng.random() < wp_cur
            else:
                is_w = False
            fb_pipe.setdefault(deliv_ms, []).append((fid, send_s, is_c, is_w, fwd_owd))
        q_pkts = max(0.0, q_pkts - cap_per_tick)

    share_pct = 100.0 * s_del / max(1, s_del + c_del)
    util_pct = 100.0 * (s_del + c_del) / max(1.0, cap_pps * (duration_s / 2.0))
    p4_pct = 100.0 * p4_hits / max(1, drops)
    loss_pct = 100.0 * s_lost / max(1, s_sent)
    return share_pct, util_pct, p4_pct, loss_pct, lg.exon_count, lg.revoke_count


def _run_rfc8033_pie_coex_test(
    cap_mbps: float,
    buf_pkts: int,
    target_ms: float,
    jitter_ms: float,
    n_comp: int,
    seed: int,
    comp_bbr1: bool = False,
    sap_start_ms: int = 0,
    duration_s: float = 60.0,
    wire_p: float = 0.0,
    wire_until_s: float = 1e9,
    comp_from_s: float = 0.0,
    bdp_init: bool = False,
    drift_ppm: float = 0.0,
) -> tuple[float, int, int]:
    """
    RFC 8033 PIE Standing-Queue AQM Coexistence & Mid-Flow Revocation Stress Test (`S2-R12-P0-B1`, `S2-R13-B3`):
    Implements proportional-integral drop probability `p_pie` updated every `t_update = 15 ms` with
    `alpha = 0.125`, `beta = 1.25` (plus RFC 8033 low-p scaling) against `n_comp` CUBIC or Linux BBRv1
    competitors, including `sap_start_ms = 5000` Late-Join AND Mid-Flow `Wireless -> PIE` revocation!
    """
    rng = np.random.default_rng(seed)
    dt_s = 0.001
    cap_pps = (cap_mbps * 1e6) / (1500.0 * 8.0)
    cap_per_tick = cap_pps * dt_s
    bdp = cap_pps * 0.040
    tr = ScaleFreeP3Tracker(init_med_fwd=20.0)
    lg = P3LossGuard()
    init_s = 0.8 * bdp if bdp_init else 20.0
    sap = CubicFlowState(cwnd=init_s, ssthresh=(init_s if bdp_init else 1e9), w_max=init_s)
    comps: list[RealBbrState | CubicFlowState] = [
        RealBbrState(loss_aware=False) if comp_bbr1 else CubicFlowState(cwnd=20.0, ssthresh=1e9, w_max=20.0)
        for _ in range(n_comp)
    ]
    si, sa, q_pkts = 0.0, 0.0, 0.0
    ci, ca = [0.0] * n_comp, [0.0] * n_comp
    p_pie, q_old_s = 0.0, 0.0
    fb: dict[int, list[tuple[int, float, bool, float]]] = {}
    s_del, c_del = 0, 0
    total_ms = int(round(duration_s * 1000.0))
    ss_ms = total_ms // 2
    for ms in range(total_ms):
        t_s = ms * dt_s
        wp_cur = wire_p if t_s < wire_until_s else 0.0
        comp_on = (n_comp > 0) and (t_s >= comp_from_s)
        if ms % 15 == 0:
            q_cur_s = q_pkts / cap_pps
            dp = 0.125 * (q_cur_s - target_ms / 1000.0) + 1.25 * (q_cur_s - q_old_s)
            if p_pie < 0.001:
                dp /= 8.0
            elif p_pie < 0.01:
                dp /= 2.0
            p_pie = min(1.0, max(0.0, p_pie + dp))
            if q_cur_s == 0.0 and q_old_s == 0.0:
                p_pie = 0.0
            q_old_s = q_cur_s
        evs = fb.pop(ms, [])
        sak, caks, closs = 0, [0] * n_comp, [0] * n_comp
        for fid, send_s, is_drop, fwd_owd in evs:
            if fid > 0:
                j = fid - 1
                ci[j] = max(0.0, ci[j] - 1.0)
                if is_drop:
                    closs[j] += 1
                    if not comp_bbr1:
                        cubic_on_loss_sendts(comps[j], t_s, send_s, beta=0.7)  # type: ignore[arg-type]
                else:
                    caks[j] += 1
                    if ms >= ss_ms:
                        c_del += 1
            else:
                si = max(0.0, si - 1.0)
                if not is_drop:
                    sak += 1
                    if ms >= ss_ms:
                        s_del += 1
                    mf = tr.on_ack(ms, fwd_owd)
                    lg.on_ack_n(1, mf, ms, send_s)
                else:
                    is_p4 = lg.classify_loss(ms, tr, send_s=send_s, cwnd=sap.cwnd, wmax=sap.w_max, sst=sap.ssthresh)
                    if is_p4:
                        cubic_on_loss_sendts(sap, t_s, send_s, beta=0.7)
        rtt_s = max(0.020, (tr.last_med_fwd + 20.0) / 1000.0)
        p3_dr = lg.maybe_step_probe(ms, t_s, rtt_s, sap.cwnd, tr) if ms >= sap_start_ms else False
        if lg.just_exonerated and lg.pre_ex_cwnd > 0.0:
            u_cwnd, u_wmax, u_sst = lg.consume_eifel_undo(ms)
            sap.cwnd = max(sap.cwnd, u_cwnd)
            sap.w_max = max(sap.w_max, u_wmax)
            sap.ssthresh = max(sap.ssthresh, u_sst)
        if sak > 0:
            cubic_on_ack_rfc9438(
                sap, t_s, rtt_s, float(sak), is_cwnd_limited=(not p3_dr) and ((si + sak) >= max(1.0, 0.85 * sap.cwnd - 1.0))
            )
        if comp_on:
            for j in range(n_comp):
                if comp_bbr1:
                    real_bbr_update(comps[j], t_s, 0.040, 0.040 + q_pkts / cap_pps, caks[j], closs[j], ci[j], rng)  # type: ignore[arg-type]
                elif caks[j] > 0:
                    cubic_on_ack_rfc9438(
                        comps[j], t_s, 0.040 + q_pkts / cap_pps, float(caks[j]),  # type: ignore[arg-type]
                        is_cwnd_limited=(ci[j] + caks[j]) >= max(1.0, 0.85 * comps[j].cwnd - 1.0),
                    )
        arr: list[int] = []
        if ms >= sap_start_ms:
            rm = max(0.0, sap.cwnd - si)
            pc = (sap.cwnd / rtt_s) * (0.50 if p3_dr else (2.0 if sap.cwnd < sap.ssthresh else 1.15))
            sa = min(rm, sa + pc * dt_s) if rm >= 1.0 else min(sa, 0.999)
            ns = min(int(sa), int(math.floor(rm + 1e-6)))
            sa = max(0.0, sa - ns)
            si += ns
            arr.extend([0] * ns)
        if comp_on:
            for j in range(n_comp):
                rmc = max(0.0, comps[j].cwnd - ci[j])
                pcc = (
                    comps[j].pacing_pps  # type: ignore[union-attr]
                    if comp_bbr1
                    else (comps[j].cwnd / max(0.040, 0.040 + q_pkts / cap_pps))
                    * (2.0 if comps[j].cwnd < comps[j].ssthresh else 1.15)  # type: ignore[union-attr]
                )
                ca[j] = min(rmc, ca[j] + pcc * dt_s) if rmc >= 1.0 else min(ca[j], 0.999)
                ncp = min(int(ca[j]), int(math.floor(rmc + 1e-6)))
                ca[j] = max(0.0, ca[j] - ncp)
                ci[j] += ncp
                arr.extend([j + 1] * ncp)
        if len(arr) > 1:
            rng.shuffle(arr)
        for fid in arr:
            eq_ms = (q_pkts / cap_pps) * 1000.0
            c_drop = (q_pkts + 1.0 > buf_pkts) or (p_pie > 0.0 and rng.random() < p_pie)
            if not c_drop:
                q_pkts += 1.0
            w_drop = (not c_drop) and (wp_cur > 0.0) and (rng.random() < wp_cur)
            f_owd = 20.0 + eq_ms + (drift_ppm * 1e-6 * ms + float(rng.normal(0.0, jitter_ms)) if fid == 0 else 0.0)
            fb.setdefault(ms + max(1, int(round(40.0 + eq_ms))), []).append((fid, t_s, c_drop or w_drop, f_owd))
        q_pkts = max(0.0, q_pkts - cap_per_tick)
    return 100.0 * s_del / max(1, s_del + c_del), lg.exon_count, lg.revoke_count


def _fmed(xs: list[float]) -> float:
    """Fast exact median for tiny float lists (identical to `float(np.median(xs))`, ~50x faster in Python!)."""
    s = sorted(xs)
    n = len(s)
    m = n >> 1
    return s[m] if (n & 1) else 0.5 * (s[m - 1] + s[m])


def _find_reversible_changepoint(
    bins: list[tuple[int, float, float, float, float, float]],
    sigma_med: float,
) -> dict[str, float | bool] | None:
    """
    Rate-independent 1-ms time-binned local change-point detector for reversible SCION handovers.
    Each bin is `(ms, min_send_s, max_send_s, med_send_s, med_fwd_ms, med_rev_ms)`.
    Scans local split boundaries `k` (`W=8` bins before/after) for simultaneous reversible steps
    (`raw_er >= 4.5`, slope-compensated `d_ef >= 4.5`, immediate `imm_ef >= 4.5`, reversible symmetry,
    and send-gap `<= max(45 ms, 4*med_sp)` covering 20-30 ms LEO switchover blackouts), immune to
    pre-existing reverse bloat (`Rev@7.5..7.9s`) and ongoing reverse-queue sawtooths! Also tracks
    pause-coincident reverse steps (`8 ms <= gap <= 60 ms`) for post-drain flat-plateau fallback.
    """
    n = len(bins)
    if n < 8:
        return None
    w_sz = 8
    best_rev: tuple[tuple[float, float, int], dict[str, float | bool]] | None = None
    best_pause: tuple[tuple[float, int], dict[str, float | bool]] | None = None

    for k in range(4, n - 3):
        pre_b = bins[max(0, k - w_sz) : k]
        # Scale-free internal send-pause threshold relative to flow's own median bin spacing (`>= max(8 ms, 3*med_sp)`)
        # so slow flows (`med_sp ~ 9 ms`) never self-truncate while fast flows (`med_sp ~ 1 ms`) stop before CUBIC cut pauses!
        pre_raw_sp = [(pre_b[i + 1][3] - pre_b[i][3]) * 1000.0 for i in range(len(pre_b) - 1)]
        med_sp_pre = _fmed(pre_raw_sp) if pre_raw_sp else 2.0
        int_pause_thr = max(8.0, 3.0 * med_sp_pre)
        for i_p in range(len(pre_b) - 2, -1, -1):
            if (pre_b[i_p + 1][1] - pre_b[i_p][2]) * 1000.0 >= int_pause_thr:
                if (len(pre_b) - (i_p + 1)) >= 4:
                    pre_b = pre_b[i_p + 1 :]
                break
        pre_r = [b[5] for b in pre_b]
        pre_r_med = _fmed(pre_r)
        # Skip a single mid-millisecond transition bin if its reverse OWD is strictly intermediate
        p_start = k
        if k + 4 <= n:
            d0 = bins[k][5] - pre_r_med
            d1 = bins[k + 1][5] - pre_r_med
            if d1 >= 4.5 and 0.15 * d1 < d0 < 0.85 * d1:
                p_start = k + 1
        post_b = bins[p_start : min(n, p_start + w_sz)]
        for i_q in range(len(post_b) - 1):
            if (post_b[i_q + 1][1] - post_b[i_q][2]) * 1000.0 >= int_pause_thr or (post_b[i_q][2] - post_b[i_q][1]) * 1000.0 >= int_pause_thr:
                cut_q = i_q + 1
                if cut_q >= 4:
                    post_b = post_b[:cut_q]
                break
        if len(post_b) < 4:
            continue

        post_r = [b[5] for b in post_b]
        post_r_med = _fmed(post_r)
        raw_er = post_r_med - pre_r_med
        if raw_er < 4.5:
            continue

        pre_f = [b[4] for b in pre_b]
        post_f = [b[4] for b in post_b]
        pre_s = [b[3] for b in pre_b]
        post_s = [b[3] for b in post_b]
        pre_f_med = _fmed(pre_f)
        post_f_med = _fmed(post_f)
        raw_ef = post_f_med - pre_f_med
        gap_ms = (post_b[0][1] - pre_b[-1][2]) * 1000.0
        pre_sp = [(pre_s[i + 1] - pre_s[i]) * 1000.0 for i in range(len(pre_s) - 1)]
        med_sp = _fmed(pre_sp) if pre_sp else 2.0
        gap_ok = gap_ms <= max(45.0, 4.0 * med_sp)

        pre_slope = 0.0
        if len(pre_b) >= 4 and (pre_s[-1] - pre_s[0]) * 1000.0 >= 5.0:
            mid = len(pre_b) // 2
            dt_h = max(1.0, (_fmed(pre_s[mid:]) - _fmed(pre_s[:mid])) * 1000.0)
            dy = _fmed(pre_f[mid:]) - _fmed(pre_f[:mid])
            if dy > 6.0 * sigma_med:
                pre_slope = dy / dt_h
        post_slope = 0.0
        if len(post_b) >= 4 and (post_s[-1] - post_s[0]) * 1000.0 >= 5.0:
            mp = len(post_b) // 2
            dt_p = max(1.0, (_fmed(post_s[mp:]) - _fmed(post_s[:mp])) * 1000.0)
            dy_p = _fmed(post_f[mp:]) - _fmed(post_f[:mp])
            if dy_p > 6.0 * sigma_med:
                post_slope = dy_p / dt_p
        slope = max(pre_slope, post_slope)
        dt_mid_ms = max(0.0, (_fmed(post_s) - _fmed(pre_s)) * 1000.0)
        d_ef = raw_ef - slope * dt_mid_ms

        imm_pre_f = pre_f[-3:]
        imm_post_f = post_f[:3]
        dt_imm_ms = max(0.0, (_fmed(post_s[:3]) - _fmed(pre_s[-3:])) * 1000.0)
        imm_ef = (_fmed(imm_post_f) - _fmed(imm_pre_f)) - slope * dt_imm_ms

        sym_tol = max(4.0, 0.35 * max(abs(d_ef), abs(raw_er)), 6.0 * sigma_med)
        sym_ok = abs(d_ef - raw_er) <= sym_tol
        is_rev = gap_ok and (d_ef >= 4.5) and (imm_ef >= 4.5) and (raw_er >= 4.5) and sym_ok
        info: dict[str, float | bool] = {
            "is_rev": is_rev,
            "is_pause": (8.0 <= gap_ms <= 60.0) and (raw_er >= 4.5),
            "d_ef": d_ef,
            "raw_ef": raw_ef,
            "raw_er": raw_er,
            "pre_rev_med": pre_r_med,
            "pre_fwd_med": pre_f_med,
            "post_fwd_med": post_f_med,
            "gap_ms": gap_ms,
        }
        if is_rev:
            score = (min(d_ef, raw_er), -abs(d_ef - raw_er), k)
            if best_rev is None or score > best_rev[0]:
                best_rev = (score, info)
        elif bool(info["is_pause"]):
            p_score = (raw_er, k)
            if best_pause is None or p_score > best_pause[0]:
                best_pause = (p_score, info)

    if best_rev is not None:
        return best_rev[1]
    if best_pause is not None:
        return best_pause[1]
    return None


def _run_real_packet_combined_stress(
    jitter_ms: float,
    seed: int,
    rev_bloat_s: float = 10.0,
    base_owd_ms: float = 20.0,
    buf_pkts: int = 120,
    wired_coex_only: bool = False,
    loaded_ho: bool = False,
    loaded_comp: bool = False,
    ho_s: float = 8.0,
    rev_bloat_ms: float = 40.0,
    cap_mbps: float = 50.0,
    ho_delta_ms: float = 12.5,
    ho_blackout_ms: float = 0.0,
    rev_sawtooth_ms: float = 0.0,
    force_p3_probe_at_s: float = -1.0,
    fwd_burst_s: float = -1.0,
    fwd_burst_dur_s: float = 0.0,
    fwd_burst_ms: float = 0.0,
    duration_ms_override: int | None = None,
) -> dict[str, object]:
    """
    UNCAPPED REAL 1-ms-tick Packet-Level FIFO (configurable `cap_mbps`, `buf_pkts`) Simultaneous Impairment
    & Integrated Plane B + Plane C Wired-Coexistence Simulator (Round-14 Hardened, Zero-Oracle):
      - Strict Plane B > Plane C precedence: Plane B P2 monitoring is NEVER blocked by Plane C P3 probes,
        and entering a P2 handover drain immediately preempts any active P3 probe (`lg.abort_probe(ms)`).
      - Rate-independent 1-ms time-binned ring `owd_bins(maxlen=1200)` (spans >= 1.2 s at 10M..100G,
        eliminating fixed-packet `ack_hist(256)` overflow at 200M..1G!).
      - Local Change-Point Reversible-SCION P2 Verification (`_find_reversible_changepoint`): scans `owd_bins`
        passively BEFORE launching a drain probe (`FA-12`), requiring `fwd_q >= 5.5 ms`, `rev_shift >= 4.5 ms`,
        `d_ef >= 4.5 ms`, slope-compensated `imm_ef >= 4.5 ms`, `raw_er >= 4.5 ms`, `d_fwd_base >= 3.0 ms`
        (`FA-11`), `gap <= max(45 ms, 4*med_sp)`, reversible symmetry, and `min(df_med, min_fwd_owd + max(step_est, 5.0))`,
        plus strict send-pause (`8..60 ms`) drained-plateau symmetry fallback (`ho_s in [4.02..4.40s]`).
      - Unconditional `0.50x` pacing drain + frozen `is_cwnd_limited=False` in BOTH Slow Start & CA.
      - Live zero-oracle `ScaleFreeP3Tracker` + Round-14 Affirmative-Lease `P3LossGuard` wired identically to all tests!
    """
    rng = np.random.default_rng(seed)
    dt_s = 0.001
    pkt_bits = 1500.0 * 8.0
    cap_pps = (cap_mbps * 1e6) / pkt_bits
    cap_per_tick = cap_pps * dt_s

    init_w = max(40.0, 0.25 * cap_pps * (2.0 * base_owd_ms / 1000.0)) if cap_mbps > 50.0 else 40.0
    sapex = CubicFlowState(cwnd=init_w, ssthresh=1e9, w_max=init_w)
    comp = CubicFlowState(cwnd=max(25.0, 0.6 * init_w), ssthresh=1e9, w_max=max(25.0, 0.6 * init_w))
    s_inflight, c_inflight = 0.0, 0.0
    s_acc, c_acc = 0.0, 0.0
    q_pkts = 0.0

    tr = ScaleFreeP3Tracker(init_med_fwd=base_owd_ms)
    lg = P3LossGuard()
    rev_med_ring: deque[float] = deque(maxlen=5)
    rev_base_bin: list[float] = []
    rev_base_start_ms = -1
    rev_base_hist: deque[tuple[int, float]] = deque()
    min_rev_owd = 1e9
    last_med_rev = base_owd_ms
    pre_rev_win = DelayedMinWindow(min_age_ms=200, max_age_ms=1000)
    # Rate-independent 1-ms time-binned ring: (ms, min_send_s, max_send_s, med_send_s, med_fwd, med_rev)
    owd_bins: deque[tuple[int, float, float, float, float, float]] = deque(maxlen=1200)
    cp_info: dict[str, float | bool] | None = None
    last_reset_ms = -1000
    trig_pre_rev_floor = 1e9

    consec_elevated = 0
    drain_active = False
    drain_start_s = -1.0
    drain_end_ms = -1
    drain_cooldown_until = -1
    drain_backoff_ms = 500
    d_fwds: list[float] = []
    d_revs: list[float] = []
    pre_ho_cwnd = init_w
    pre_ho_wmax = init_w

    handover_resets = 0
    false_cong_resets = 0
    drain_probes = 0
    wireless_suppressed_empty = 0
    wireless_total_empty = 0
    wireless_total_all = 0
    cong_cuts = 0
    p2_fired_while_p1_gated = False
    p4_fired_while_p1_gated = False
    p4_elig_while_p1_gated = False
    max_q_phase1 = 0.0
    s_acks_p1 = 0
    s_acks_p2 = 0
    s_acks_ss = 0
    c_acks_ss = 0
    forced_p3_done = False

    fb_pipe: dict[int, list[tuple[int, float, bool, bool, float, float, bool, float]]] = {}
    dur_ms = duration_ms_override if duration_ms_override is not None else (45000 if wired_coex_only else 20000)
    ss_half = dur_ms // 2
    ho_blackout_s = ho_blackout_ms / 1000.0
    saw_phase0 = float(rng.uniform(0.0, 2.0))

    for ms in range(dur_ms):
        t_s = ms * dt_s
        leo_half = 0.0 if wired_coex_only else (ho_delta_ms if t_s >= ho_s else 0.0)
        rev_saw = (rev_sawtooth_ms * (((t_s + saw_phase0) % 2.0) / 2.0)) if (rev_sawtooth_ms > 0.0 and not wired_coex_only) else 0.0
        rev_bloat = 0.0 if wired_coex_only else ((rev_bloat_ms if t_s >= rev_bloat_s else 0.0) + rev_saw)
        comp_active = True if (wired_coex_only or loaded_comp) else (14.0 <= t_s <= 17.5)
        p1_gate_active = False if (wired_coex_only or loaded_ho) else (7.5 <= t_s <= 17.5)
        in_blackout = (not wired_coex_only) and (ho_blackout_s > 0.0) and (ho_s <= t_s < ho_s + ho_blackout_s)

        events = fb_pipe.pop(ms, [])
        if len(events) > 1:
            events.sort(key=lambda e: (e[1], e[2]))
        s_acks, c_acks = 0, 0
        tick_s: list[float] = []
        tick_f: list[float] = []
        tick_r: list[float] = []
        for fid, send_s, is_cong_drop, is_wire_drop, fwd_owd, rev_owd, comp_was_on, enq_q in events:
            if fid == -1:
                c_inflight = max(0.0, c_inflight - 1.0)
                if is_cong_drop:
                    cubic_on_loss_sendts(comp, t_s, send_s, beta=0.7)
                else:
                    c_acks += 1
                    if ms >= ss_half:
                        c_acks_ss += 1
            else:
                s_inflight = max(0.0, s_inflight - 1.0)
                if not is_cong_drop and not is_wire_drop:
                    s_acks += 1
                    if ms >= ss_half:
                        s_acks_ss += 1
                    if 1.0 <= t_s < 4.0:
                        s_acks_p1 += 1
                    elif 8.5 <= t_s < 14.0:
                        s_acks_p2 += 1
                    med_fwd = tr.on_ack(ms, fwd_owd)
                    lg.on_ack_n(1, med_fwd, ms, send_s)
                    rev_med_ring.append(rev_owd)
                    rr = sorted(rev_med_ring)
                    nr = len(rr)
                    med_rev = rr[nr >> 1] if (nr & 1) else 0.5 * (rr[(nr >> 1) - 1] + rr[nr >> 1])
                    if rev_base_start_ms < 0:
                        rev_base_start_ms = ms
                    rev_base_bin.append(rev_owd)
                    if (ms - rev_base_start_ms) >= 40 and len(rev_base_bin) >= 25:
                        rmed_b = float(np.median(rev_base_bin))
                        rev_base_bin.clear()
                        rev_base_start_ms = ms
                        rev_base_hist.append((ms, rmed_b))
                        while rev_base_hist and (ms - rev_base_hist[0][0]) > 10000:
                            rev_base_hist.popleft()
                        min_rev_owd = min(v for _, v in rev_base_hist)
                    elif min_rev_owd > 1e8 and nr >= 5:
                        min_rev_owd = med_rev
                    last_med_rev = med_rev

                    pre_rev_win.push(ms, med_rev)
                    tick_s.append(send_s)
                    tick_f.append(fwd_owd)
                    tick_r.append(rev_owd)

                    # Strictly send-timestamp-filtered drain samples (excludes pre-drain in-flight pipe!)
                    if drain_active and len(tr.fwd_ring) >= 5 and send_s >= drain_start_s:
                        d_fwds.append(med_fwd)
                        d_revs.append(med_rev)
                else:
                    # ---- PLANE C (Unified P3 + Round-14 Zero-Oracle Affirmative-Lease P3LossGuard -> P4, INDEPENDENT of Plane A!) ----
                    is_p4_loss = lg.classify_loss(
                        ms, tr, send_s=send_s, cwnd=sapex.cwnd, wmax=sapex.w_max, sst=sapex.ssthresh
                    )
                    if is_wire_drop and not is_cong_drop:
                        wireless_total_all += 1
                        is_empty_drop = (not comp_was_on) and (enq_q < 1.0)
                        if is_empty_drop:
                            wireless_total_empty += 1
                        if not is_p4_loss:
                            if is_empty_drop:
                                wireless_suppressed_empty += 1
                        else:
                            if cubic_on_loss_sendts(sapex, t_s, send_s, beta=0.7):
                                cong_cuts += 1
                                if p1_gate_active and comp_was_on:
                                    p4_fired_while_p1_gated = True
                    elif is_cong_drop:
                        if p1_gate_active:
                            p4_elig_while_p1_gated = True
                        if is_p4_loss:
                            if cubic_on_loss_sendts(sapex, t_s, send_s, beta=0.7):
                                cong_cuts += 1
                                if p1_gate_active:
                                    p4_fired_while_p1_gated = True

        if tick_s:
            owd_bins.append((
                ms,
                min(tick_s),
                max(tick_s),
                float(np.median(tick_s)),
                float(np.median(tick_f)),
                float(np.median(tick_r)),
            ))

        # Actual measured RTT (including reverse bloat & handover; 1e-4 s floor for sub-5 ms LAN/DC links!)
        curr_rtt_s = max(1e-4, (tr.last_med_fwd + last_med_rev) / 1000.0)

        # Optional test harness trigger forcing an active Plane C P3 probe right across a LEO handover!
        if (not forced_p3_done) and force_p3_probe_at_s >= 0.0 and t_s >= force_p3_probe_at_s and (not drain_active):
            forced_p3_done = True
            lg._start_probe(ms, t_s, curr_rtt_s, sapex.cwnd, tr, p_lo=0.015, target_pkts=600)

        # ---- PLANE B (Rate-Independent Time-Binned Local Change-Point Reversible-SCION P2 Handover Reset) ----
        fwd_q_cur = max(0.0, tr.last_med_fwd - tr.min_fwd_owd) if tr.min_fwd_owd < 1e8 else 0.0
        rev_shift_cur = (last_med_rev - pre_rev_win.last_floor) if pre_rev_win.last_floor < 1e8 else 0.0
        if not drain_active:
            if fwd_q_cur >= 5.5 and rev_shift_cur >= 4.5 and ms >= drain_cooldown_until:
                if consec_elevated == 0:
                    pre_ho_cwnd = max(sapex.cwnd, sapex.w_max)
                    pre_ho_wmax = max(sapex.w_max, sapex.cwnd)
                consec_elevated += 1
                # Passive local change-point scan BEFORE launching drain probe or aborting P3 (`FA-12`:
                # eliminates sawtooth backoff lockout and avoids spurious drain probes when no step exists!)
                if consec_elevated >= 80 and (consec_elevated == 80 or (consec_elevated - 80) % 20 == 0):
                    scan_lo = max(last_reset_ms + 40, ms - 950)
                    recent_bins = [b for b in owd_bins if b[0] >= scan_lo]
                    cp_cand = _find_reversible_changepoint(recent_bins, tr.sigma_med)
                    if cp_cand is not None:
                        if consec_elevated > 120:
                            pre_ho_cwnd = max(sapex.cwnd, sapex.w_max)
                            pre_ho_wmax = max(sapex.w_max, sapex.cwnd)
                        # Strict Plane B > Plane C precedence: preempt any active P3 probe immediately!
                        lg.abort_probe(ms)
                        cp_info = cp_cand
                        drain_active = True
                        drain_probes += 1
                        drain_start_s = t_s
                        drain_dur_ms = max(120, int(round(2.5 * curr_rtt_s * 1000.0)))
                        drain_end_ms = ms + drain_dur_ms
                        d_fwds.clear()
                        d_revs.clear()
                        trig_pre_rev_floor = pre_rev_win.last_floor if pre_rev_win.last_floor < 1e8 else min_rev_owd
            else:
                consec_elevated = 0
                if rev_shift_cur < 3.0:
                    drain_backoff_ms = 500
        elif ms >= drain_end_ms:
            accepted = False
            if len(d_fwds) >= 5 and cp_info is not None:
                tail_n = max(5, len(d_fwds) // 2)
                df_med = float(np.median(d_fwds[-tail_n:]))
                dr_med = float(np.median(d_revs[-tail_n:]))
                d_fwd_base = df_med - tr.min_fwd_owd
                cp_pre_rev = float(cp_info["pre_rev_med"])
                cp_d_ef = float(cp_info["d_ef"])
                cp_raw_ef = float(cp_info["raw_ef"])
                cp_raw_er = float(cp_info["raw_er"])
                cp_post_fwd = float(cp_info["post_fwd_med"])
                cp_gap_ms = float(cp_info["gap_ms"])
                d_rev_eff = max(dr_med - trig_pre_rev_floor, dr_med - cp_pre_rev)
                d_rev_abs = dr_med - min_rev_owd
                spread_fwd = float(np.percentile(d_fwds[-tail_n:], 90) - np.percentile(d_fwds[-tail_n:], 10))
                spread_rev = float(np.percentile(d_revs[-tail_n:], 90) - np.percentile(d_revs[-tail_n:], 10))
                spread_thr = max(4.0, 6.0 * tr.sigma_med)
                flat_thr = max(2.5, 4.5 * tr.sigma_med)
                sym_base_tol = max(4.0, 0.35 * max(abs(d_fwd_base), abs(cp_raw_er)), 6.0 * tr.sigma_med)

                # Strict post-drain forward baseline verification (`d_fwd_base >= 3.0`, ZERO `cp_d_ef` bypass; `FA-11`!)
                primary_ok = (
                    bool(cp_info["is_rev"])
                    and (d_fwd_base >= 3.0)
                    and (d_rev_eff >= 4.5)
                    and (d_rev_abs >= 4.5)
                    and (spread_rev <= spread_thr)
                )
                # Strict FIFO Queue-Drain Conservation & Post-Pause Floor Continuity fallback:
                # a pause of `gap_ms` can drain AT MOST `gap_ms` ms of forward queue (`raw_ef + gap >= raw_er - tol`),
                # and `post_fwd_med` must already match the post-drain floor `df_med` (blocks StandComp b400!).
                pause_fallback_ok = (
                    (not primary_ok)
                    and bool(cp_info["is_pause"])
                    and ((cp_raw_ef + cp_gap_ms) >= (cp_raw_er - sym_base_tol))
                    and (abs(cp_post_fwd - df_med) <= max(3.5, 5.0 * tr.sigma_med))
                    and (d_fwd_base >= 4.5)
                    and (d_rev_eff >= 4.5)
                    and (d_rev_abs >= 4.5)
                    and (abs(d_fwd_base - cp_raw_er) <= sym_base_tol)
                    and (spread_fwd <= flat_thr)
                    and (spread_rev <= flat_thr)
                )
                if primary_ok or pause_fallback_ok:
                    accepted = True
                    step_est = cp_d_ef if primary_ok else d_fwd_base
                    new_b = min(df_med, tr.min_fwd_owd + max(step_est, 5.0))
                    tr.reset_handover(ms, new_b)
                    lg.reset_handover(ms)
                    last_reset_ms = ms
                    min_rev_owd = dr_med
                    rev_base_bin.clear()
                    rev_base_start_ms = ms
                    rev_base_hist.clear()
                    rev_base_hist.append((ms, dr_med))
                    # Eifel-style RFC 3522 handover spurious-cut undo!
                    sapex.cwnd = max(sapex.cwnd, pre_ho_cwnd)
                    sapex.w_max = max(sapex.w_max, pre_ho_wmax)
                    sapex.ssthresh = max(sapex.ssthresh, sapex.cwnd)
                    if (not wired_coex_only) and ((ho_s - 0.2) <= t_s <= (ho_s + 1.5)):
                        handover_resets += 1
                    else:
                        false_cong_resets += 1
                    if p1_gate_active:
                        p2_fired_while_p1_gated = True
            drain_active = False
            consec_elevated = 0
            if accepted:
                drain_backoff_ms = 500
                drain_cooldown_until = ms + 500
            else:
                drain_cooldown_until = ms + drain_backoff_ms
                drain_backoff_ms = min(5000, drain_backoff_ms * 2)

        # Drive Plane C P3 causal wireless-exoneration probe (paused whenever Plane B P2 drain is active!)
        p3_draining = lg.maybe_step_probe(ms, t_s, curr_rtt_s, sapex.cwnd, tr, blocked=drain_active)
        if lg.just_exonerated and lg.pre_ex_cwnd > 0.0:
            u_cwnd, u_wmax, u_sst = lg.consume_eifel_undo(ms)
            sapex.cwnd = max(sapex.cwnd, u_cwnd)
            sapex.w_max = max(sapex.w_max, u_wmax)
            sapex.ssthresh = max(sapex.ssthresh, u_sst)

        any_drain = drain_active or p3_draining
        if s_acks > 0:
            eff_w = min(sapex.cwnd, 130.0) if p1_gate_active else sapex.cwnd
            # Freeze cwnd growth during active P2 or P3 drain probe!
            s_lim = (not any_drain) and ((s_inflight + s_acks) >= max(1.0, 0.85 * eff_w - 1.0))
            cubic_on_ack_rfc9438(sapex, t_s, curr_rtt_s, float(s_acks), is_cwnd_limited=s_lim, c_cub=0.4, beta=0.7)
        if comp_active and c_acks > 0:
            c_lim = (c_inflight + c_acks) >= max(1.0, 0.85 * comp.cwnd - 1.0)
            cubic_on_ack_rfc9438(comp, t_s, curr_rtt_s, float(c_acks), is_cwnd_limited=c_lim, c_cub=0.4, beta=0.7)

        # Unconditional 0.50x drain gain in BOTH Slow Start & CA for P2 or P3 causal probes!
        s_cap = min(sapex.cwnd, 130.0) if p1_gate_active else sapex.cwnd
        s_gain = 0.50 if any_drain else (2.0 if (sapex.cwnd < sapex.ssthresh and not p1_gate_active) else 1.15)
        base_s_pps = (s_cap / curr_rtt_s) * s_gain
        s_room = max(0.0, s_cap - s_inflight)
        if s_room >= 1.0:
            s_acc = min(s_room, s_acc + base_s_pps * dt_s)
        else:
            s_acc = min(s_acc, 0.999)
        n_s = min(int(s_acc), int(math.floor(s_room + 1e-6)))
        s_acc = max(0.0, s_acc - n_s)

        n_c_pkts = 0
        if comp_active:
            c_room = max(0.0, comp.cwnd - c_inflight)
            if c_room >= 1.0:
                c_acc = min(c_room, c_acc + (comp.cwnd / curr_rtt_s) * 1.15 * dt_s)
            else:
                c_acc = min(c_acc, 0.999)
            n_c_pkts = min(int(c_acc), int(math.floor(c_room + 1e-6)))
            c_acc = max(0.0, c_acc - n_c_pkts)

        arrivals: list[tuple[int, float]] = [(0, t_s)] * n_s + [(-1, t_s)] * n_c_pkts
        if len(arrivals) > 1:
            rng.shuffle(arrivals)
        s_inflight += n_s
        c_inflight += n_c_pkts

        for fid, send_s in arrivals:
            if in_blackout:
                # LEO switchover blackout: packets arriving during switchover window are dropped (or blackholed)!
                fb_pipe.setdefault(ms + max(1, int(round(2.0 * (base_owd_ms + leo_half)))), []).append(
                    (fid, send_s, True, False, base_owd_ms + leo_half, base_owd_ms + leo_half + rev_bloat, comp_active, q_pkts)
                )
                continue
            enq_q = q_pkts
            enq_q_ms = (enq_q / cap_pps) * 1000.0
            fb_ext = fwd_burst_ms if (fwd_burst_s >= 0.0 and fwd_burst_s <= t_s < fwd_burst_s + fwd_burst_dur_s) else 0.0
            fwd_owd_ms = base_owd_ms + leo_half + enq_q_ms + fb_ext + float(rng.normal(0.0, jitter_ms))
            rev_owd_ms = base_owd_ms + leo_half + rev_bloat + float(rng.normal(0.0, jitter_ms))
            deliv_ms = ms + max(1, int(round(fwd_owd_ms + rev_owd_ms)))
            is_cong_drop = False
            if q_pkts + 1.0 > buf_pkts:
                is_cong_drop = True
            else:
                q_pkts += 1.0
            is_wire_drop = (not wired_coex_only) and (not loaded_comp) and (fid == 0) and (not is_cong_drop) and (t_s >= 4.0) and (rng.random() < 0.02)
            fb_pipe.setdefault(deliv_ms, []).append((fid, send_s, is_cong_drop, is_wire_drop, fwd_owd_ms, rev_owd_ms, comp_active, enq_q))

        if t_s < 4.0 and q_pkts > max_q_phase1:
            max_q_phase1 = q_pkts
        q_pkts = max(0.0, q_pkts - cap_per_tick)

    return {
        "handover_resets": handover_resets,
        "false_cong_resets": false_cong_resets,
        "drain_probes": drain_probes,
        "wired_share_pct": 100.0 * s_acks_ss / max(1, s_acks_ss + c_acks_ss),
        "p2_while_p1": p2_fired_while_p1_gated,
        "p4_while_p1": p4_fired_while_p1_gated,
        "p4_elig_while_p1": p4_elig_while_p1_gated,
        "cong_cuts": cong_cuts,
        "w_sup": wireless_suppressed_empty,
        "w_empty": wireless_total_empty,
        "w_all": wireless_total_all,
        "max_q_phase1": max_q_phase1,
        "u1_pct": 100.0 * s_acks_p1 / (3.0 * cap_pps),
        "u2_pct": 100.0 * s_acks_p2 / (5.5 * cap_pps),
        "sig_med": tr.sigma_med,
        "revoke_count": lg.revoke_count,
        "exon_count": lg.exon_count,
    }


def run_dynamic_combined_impairment_audit() -> None:
    print("\n=== 2. Full-60s Zero-Oracle Scale-Free P3 + Affirmative-Lease P3LossGuard & Local Change-Point P2 REAL-FIFO Audit (R15) ===")
    # Test 2.0: FULL 60-SECOND (60,000 ms) Empty-Pipe Scale-Invariance Audit across 20M..10G + Student-t(5)!
    ep_cases = [
        ("20M jit=1.50ms Norm", 20.0, 1.50, "normal"),
        ("50M jit=0.50ms Norm", 50.0, 0.50, "normal"),
        ("50M jit=1.00ms Norm", 50.0, 1.00, "normal"),
        ("50M jit=1.00ms t(5)", 50.0, 1.00, "student_t5"),
        ("60M jit=1.00ms Norm", 60.0, 1.00, "normal"),
        ("80M jit=1.00ms Norm", 80.0, 1.00, "normal"),
        ("100M jit=1.00ms Norm", 100.0, 1.00, "normal"),
        ("200M jit=0.50ms Norm", 200.0, 0.50, "normal"),
        ("200M jit=1.00ms Norm", 200.0, 1.00, "normal"),
        ("1000M jit=0.50ms Norm", 1000.0, 0.50, "normal"),
        ("1000M jit=1.00ms Norm", 1000.0, 1.00, "normal"),
        ("10000M jit=0.50ms Norm", 10000.0, 0.50, "normal"),
        ("10000M jit=1.00ms Norm", 10000.0, 1.00, "normal"),
    ]
    tot_trials, tot_ex, tot_revs = 0, 0, 0
    for idx_e, (lbl_e, cap_m, jit, dist_e) in enumerate(ep_cases):
        sup_s, tot_s, psup_s, ptot_s, ex_ok, rv_sum = 0, 0, 0, 0, 0, 0
        sigs = []
        for k in range(20):
            so, tw, pso, ptw, sg, ex_c, rv_c = _run_empty_pipe_rate_scale_test(
                cap_m, jit, seed=20260700 + idx_e * 100 + k, noise_dist=dist_e, duration_ms=60000
            )
            sup_s += so
            tot_s += tw
            psup_s += pso
            ptot_s += ptw
            ex_ok += int(ex_c >= 1)
            rv_sum += int(rv_c > 0)
            sigs.append(sg)
        tot_ex += ex_ok
        tot_revs += rv_sum
        tot_trials += 20
        sup_p = 100.0 * sup_s / max(1, tot_s)
        psup_p = 100.0 * psup_s / max(1, ptot_s)
        print(
            f"  EmptyPipe-60s {lbl_e:<22} (n=20): ex={ex_ok:2d}/20, rv={rv_sum:2d}/20, "
            f"tot_sup={sup_p:6.2f}%, post_ex_sup={psup_p:6.2f}%, sig_med={np.mean(sigs):.3f}ms [gauss={EXACT_5MED_SD*jit:.3f}]"
        )
        assert ex_ok == 20 and rv_sum == 0 and sup_p >= 99.0 and psup_p >= 99.90, (
            f"EmptyPipe-60s failed on {lbl_e}: ex={ex_ok}, rv={rv_sum}, tot_sup={sup_p:.2f}%, post_sup={psup_p:.2f}%"
        )
    ub_ep = 100.0 * clopper_pearson_upper_95(tot_revs, tot_trials)
    print(f"  => 20M..10G + Student-t(5) FULL-60s Empty-Pipe Total: ex={tot_ex}/{tot_trials}, false_revokes={tot_revs}/{tot_trials} (1s 95% CP UB={ub_ep:.2f}%)")

    # Test 2.1: Integrated Plane B (P2) + Plane C Wired Deep-Buffer Coexistence (S2-P0-1, buf=400, 45s!)
    for bowd_w in [20.0, 50.0]:
        w_runs = [
            _run_real_packet_combined_stress(
                jitter_ms=0.25, seed=20260900 + int(bowd_w) + k, rev_bloat_s=99.0,
                base_owd_ms=bowd_w, buf_pkts=400, wired_coex_only=True,
            )
            for k in range(4)
        ]
        w_sh = float(np.mean([float(r["wired_share_pct"]) for r in w_runs]))
        w_dp = sum(int(r["drain_probes"]) for r in w_runs)
        w_fr = sum(int(r["false_cong_resets"]) for r in w_runs)
        print(
            f"  Integrated P2+P4 Wired buf=400 RTT={2*bowd_w:3.0f}ms (45s, n=4): "
            f"share={w_sh:.1f}%, drain_probes={w_dp}, f_rst={w_fr}"
        )
        assert w_dp == 0 and w_fr == 0 and 42.0 <= w_sh <= 58.0, f"Wired P2+P4 coexistence failed at RTT={2*bowd_w}ms: sh={w_sh:.1f}%, dp={w_dp}"

    # Test A: REAL 100 Mbps / 18-pkt FIFO across BOTH original R5 seeds AND fresh unseen seeds!
    for tag, seed_base in [("R5-seeds", 20260530), ("FRESH-seeds", 20260830)]:
        for jit in [0.45, 0.65]:
            p4_ok_sum, tot_d_sum = 0, 0
            sigs, thrs = [], []
            for k in range(30):
                p4_ok, tot_d, est_sig, thr = _run_shallow_wired_fifo_test(jitter_ms=jit, seed=seed_base + int(jit * 100) + k)
                p4_ok_sum += p4_ok
                tot_d_sum += tot_d
                sigs.append(est_sig)
                thrs.append(thr)
            pct = 100.0 * p4_ok_sum / max(1, tot_d_sum)
            print(
                f"  Test A {tag:<11} 100M/18p FIFO (jit={jit:.2f}ms, n=30, sig={np.mean(sigs):.3f}ms [true={EXACT_5MED_SD*jit:.3f}], "
                f"q_empty={np.mean(thrs):.2f}ms): P4 cuts = {p4_ok_sum}/{tot_d_sum} ({pct:.1f}%)"
            )
            assert tot_d_sum >= 80 and pct >= 95.0, f"Test A shallow wired FIFO failed on {tag} jit={jit}: {p4_ok_sum}/{tot_d_sum}"

    # Test A2: FULL 60-SECOND Shallow & Deep Standing-Queue Drop-Tail & AQM Coexistence (`1v1..1v30`, `R10+R13`!)
    a2_wired_cases = [
        ("100M/10p   j=0.85 DT  1v1  60s",  100.0,  10, 0.85,  1, False, 38.0, 62.0, 0.20),
        ("100M/18p   j=1.00 DT  1v1  60s",  100.0,  18, 1.00,  1, False, 38.0, 62.0, 0.20),
        ("100M/18p   j=0.85 AQM 1v1  60s",  100.0,  18, 0.85,  1, True,  38.0, 62.0, 0.20),
        ("1000M/50p  j=0.75 DT  1v1  60s", 1000.0,  50, 0.75,  1, False, 38.0, 62.0, 0.20),
        ("1000M/100p j=0.75 DT  1v1  60s", 1000.0, 100, 0.75,  1, False, 38.0, 62.0, 0.20),
        ("1000M/100p j=1.20 DT  1v1  60s", 1000.0, 100, 1.20,  1, False, 38.0, 62.0, 0.20),
        ("1000M/100p j=0.75 AQM 1v1  60s", 1000.0, 100, 0.75,  1, True,  35.0, 62.0, 0.20),
        ("100M/18p   j=0.85 DT  1v3  60s",  100.0,  18, 0.85,  3, False, 18.0, 32.0, 0.20),
        ("100M/18p   j=0.85 AQM 1v3  60s",  100.0,  18, 0.85,  3, True,  18.0, 32.0, 0.20),
        ("100M/10p   j=0.85 AQM 1v3  60s",  100.0,  10, 0.85,  3, True,  18.0, 32.0, 0.30),
        ("100M/10p   j=0.85 AQM 1v5  60s",  100.0,  10, 0.85,  5, True,  10.0, 24.0, 0.40),
        ("100M/18p   j=1.00 AQM 1v5  60s",  100.0,  18, 1.00,  5, True,  10.0, 24.0, 0.30),
        ("1000M/100p j=0.75 AQM 1v5  60s", 1000.0, 100, 0.75,  5, True,  10.0, 24.0, 0.20),
        ("100M/18p   j=1.00 DT  1v10 60s",  100.0,  18, 1.00, 10, False,  5.0, 15.0, 0.40),
        ("20M/10p    j=0.85 DT  1v3  60s",   20.0,  10, 0.85,  3, False, 18.0, 32.0, 0.85),
        ("20M/120p   j=0.50 AQM 1v10 60s",   20.0, 120, 0.50, 10, True,   4.0, 15.0, 2.50),
        ("50M/120p   j=0.50 AQM 1v20 60s",   50.0, 120, 0.50, 20, True,   2.0,  9.0, 2.50),
        ("100M/120p  j=0.50 AQM 1v20 60s",  100.0, 120, 0.50, 20, True,   2.0,  9.0, 2.50),
        ("100M/200p  j=0.50 AQM 1v30 60s",  100.0, 200, 0.50, 30, True,   1.5,  7.0, 2.50),
        ("20M/120p   j=0.50 DT  1v10 60s",   20.0, 120, 0.50, 10, False,  5.0, 15.0, 2.50),
    ]
    tot_a2_pers, tot_a2_any, tot_a2_runs = 0, 0, 0
    for idx_a2, (lbl_a2, cap_a2, buf_a2, jit_a2, nc_a2, aqm_a2, lo_sh, hi_sh, max_lo) in enumerate(a2_wired_cases):
        res_a2 = [
            _run_shallow_wired_coex_test(
                cap_a2, buf_a2, jit_a2, seed=20260950 + idx_a2 * 20 + k, duration_s=60.0, n_comp=nc_a2, aqm=aqm_a2
            )
            for k in range(3)
        ]
        sh_a2 = float(np.mean([r[0] for r in res_a2]))
        ut_a2 = float(np.mean([r[1] for r in res_a2]))
        lo_a2 = float(np.mean([r[3] for r in res_a2]))
        pers_a2 = sum(int(r[4] > r[5]) for r in res_a2)
        any_a2 = sum(int(r[4] > 0) for r in res_a2)
        tot_a2_pers += pers_a2
        tot_a2_any += any_a2
        tot_a2_runs += 3
        tag_a2 = "[R13]" if idx_a2 >= 15 else "[R10]"
        print(
            f"  Test A2 {lbl_a2} (n=3) {tag_a2}: share={sh_a2:5.1f}%, util={ut_a2:5.1f}%, loss={lo_a2:.3f}%, "
            f"persist_ex={pers_a2}/3 (any_ex={any_a2}/3)"
        )
        assert pers_a2 == 0 and any_a2 == 0 and lo_sh <= sh_a2 <= hi_sh and lo_a2 <= max_lo, (
            f"Test A2 60s wired failed on {lbl_a2}: sh={sh_a2:.1f}%, loss={lo_a2:.3f}%, pers={pers_a2}/3, any={any_a2}/3"
        )
    ub_a2_p = 100.0 * clopper_pearson_upper_95(tot_a2_pers, tot_a2_runs)
    ub_a2_a = 100.0 * clopper_pearson_upper_95(tot_a2_any, tot_a2_runs)
    print(
        f"  => Test A2 60s Shallow & Deep Wired Total: persist_unrevoked={tot_a2_pers}/{tot_a2_runs} (1s 95% CP UB={ub_a2_p:.2f}%), "
        f"any_transient_ex={tot_a2_any}/{tot_a2_runs} (1s 95% CP UB={ub_a2_a:.2f}%)"
    )

    # Test A2b: FULL 60-SECOND RFC 8033 PIE Standing-Queue Audit (`S2-R12-P0-B1`, `S2-R13-B2/B3`, `P0-A4-1`:
    # 12 rows = 65 runs covering 1v10..1v50 CUBIC, 50M..1000M 1v2 BBRv1, PIE-5ms 1v30 j=1.5/2.0, & LateJoin@5s!)
    pie_cases = [
        ("PIE-15ms 20M/b200  1v10 j=0.5",   20.0,  200, 15.0, 0.5, 10, False, 0,    5),
        ("PIE-15ms 20M/b200  1v10 j=1.5",   20.0,  200, 15.0, 1.5, 10, False, 0,    5),
        ("PIE-15ms 20M/b200  1v25 j=0.5",   20.0,  200, 15.0, 0.5, 25, False, 0,    5),
        ("PIE-15ms 50M/b400  1v25 j=1.0",   50.0,  400, 15.0, 1.0, 25, False, 0,    5),
        ("PIE-15ms 50M/b400  1v50 j=0.5",   50.0,  400, 15.0, 0.5, 50, False, 0,    5),
        ("PIE-5ms  50M/b400  1v20 j=1.0",   50.0,  400,  5.0, 1.0, 20, False, 0,    5),
        ("PIE-5ms  50M/b400  1v20 j=2.0",   50.0,  400,  5.0, 2.0, 20, False, 0,    5),
        ("PIE-5ms  50M/b400  1v30 j=1.5",   50.0,  400,  5.0, 1.5, 30, False, 0,    5),
        ("PIE-15ms 50M/b400  1v2 BBRv1 ",   50.0,  400, 15.0, 0.5,  2, True,  0,   10),
        ("PIE-15ms 100M/b800 1v2 BBRv1 ",  100.0,  800, 15.0, 0.5,  2, True,  0,    5),
        ("PIE-15ms 1000M/4k  1v2 BBRv1 ", 1000.0, 4000, 15.0, 1.0,  2, True,  0,    5),
        ("PIE-15ms 50M/b400  LJ@5s 1v20",   50.0,  400, 15.0, 1.0, 20, False, 5000, 5),
    ]
    tot_pie_pers, tot_pie_any, tot_pie_runs = 0, 0, 0
    for idx_p, (lbl_p, cap_p, buf_p, tgt_p, jit_p, nc_p, b1_p, st_p, np_runs) in enumerate(pie_cases):
        res_p = [
            _run_rfc8033_pie_coex_test(cap_p, buf_p, tgt_p, jit_p, nc_p, seed=20261300 + idx_p * 30 + k, comp_bbr1=b1_p, sap_start_ms=st_p)
            for k in range(np_runs)
        ]
        sh_p = float(np.mean([r[0] for r in res_p]))
        pers_p = sum(int(r[1] > r[2]) for r in res_p)
        any_p = sum(int(r[1] > 0) for r in res_p)
        tot_pie_pers += pers_p
        tot_pie_any += any_p
        tot_pie_runs += np_runs
        print(f"  Test A2b {lbl_p} (n={np_runs:2d}) [R14]: share={sh_p:5.1f}%, persist_ex={pers_p}/{np_runs} (any_ex={any_p}/{np_runs})")
        assert pers_p == 0 and any_p == 0, f"Test A2b RFC 8033 PIE failed on {lbl_p}: pers={pers_p}/{np_runs}, any={any_p}/{np_runs}"
    ub_pie = 100.0 * clopper_pearson_upper_95(tot_pie_any, tot_pie_runs)
    print(
        f"  => Test A2b 60s RFC 8033 PIE Total: persist_unrevoked={tot_pie_pers}/{tot_pie_runs}, "
        f"any_transient_ex={tot_pie_any}/{tot_pie_runs} (1s 95% CP UB={ub_pie:.2f}%)"
    )

    # Test A3: Eifel Undo High-Queue Safety (`FA-3`) + Finite-Lease Low-Rate Expiry (`FA-8`) +
    # Dead `q_dropped` / `d_r==0` Renewal Audit (`FA-9`) + Stale `pre_ex_*` Leak Safety (`FA-10`) +
    # Closed-Loop Solo Wireless (warm & cold-start, 1%..3% incl. 50M/1000M 60s cold 1%) + Mid-Flow Revocation!
    tr_ef = ScaleFreeP3Tracker(init_med_fwd=20.0)
    for m_e in range(50):
        tr_ef.on_ack(m_e, 20.0)
    lg_ef = P3LossGuard()
    lg_ef.classify_loss(200, tr_ef, send_s=0.16, cwnd=500.0, wmax=500.0, sst=1e9)
    assert lg_ef.pre_ex_cwnd == 500.0 and lg_ef.pre_ex_sst == 1e9
    for m_e in range(295, 305):
        tr_ef.on_ack(m_e, 35.0)
    assert lg_ef.classify_loss(305, tr_ef, send_s=0.26, cwnd=350.0, wmax=500.0, sst=1e9) is True
    assert lg_ef.pre_ex_cwnd == 0.0 and lg_ef.pre_ex_sst == 0.0
    print("  Test A3 Eifel High-Queue Cut Undo Safety (FA-3) [R11]: PASS (pre_ex cleared to 0.0 on genuine 15ms cut!)")

    # FA-8: Low-rate / idle flow (`< 200 pkts / 5 s`, 0% loss) MUST expire cleanly at 15 s lease end!
    lg_fa8 = P3LossGuard()
    lg_fa8.wireless_exonerated = True
    lg_fa8.exon_time_ms = 1000
    lg_fa8.exon_lease_end_ms = 16000
    lg_fa8.ex_cwnd = 100.0
    lg_fa8.ex_p_hi = 0.02
    lg_fa8.pre_ex_cwnd = 3000.0
    for m_i in range(15000, 16001, 50):
        lg_fa8.on_ack_n(1, 20.0, m_i, m_i * 0.001)
    lg_fa8.maybe_step_probe(16000, 16.0, 0.04, 100.0, tr_ef)
    assert (not lg_fa8.wireless_exonerated) and lg_fa8.revoke_count == 1 and lg_fa8.pre_ex_cwnd == 0.0
    # FA-9: `200 <= n_r < 400` with `d_r == 0` expires immediately; `q_dropped = True` revokes renewal even with `L_d >= 2`!
    lg_fa9 = P3LossGuard()
    lg_fa9.wireless_exonerated = True
    lg_fa9.exon_time_ms = 1000
    lg_fa9.exon_lease_end_ms = 16000
    lg_fa9.ex_cwnd = 100.0
    lg_fa9.ex_p_hi = 0.02
    for m_i in range(14000, 16001, 100):
        lg_fa9.on_ack_n(15, 20.0, m_i, m_i * 0.001)  # 315 pkts, 0 drops!
    lg_fa9.maybe_step_probe(16000, 16.0, 0.04, 100.0, tr_ef)
    assert (not lg_fa9.wireless_exonerated) and lg_fa9.revoke_count == 1
    lg_fa9q = P3LossGuard()
    lg_fa9q.wireless_exonerated = True
    lg_fa9q.probe_active = True
    lg_fa9q.probe_start_s = 16.0
    lg_fa9q.probe_end_ms = 16500
    lg_fa9q.probe_pre_med_fwd = 30.0
    lg_fa9q.probe_pre_rate_lo = 0.01
    lg_fa9q.probe_n_pkts = 800
    lg_fa9q.probe_nonburst_drops = 8
    lg_fa9q.probe_drain_fwds = [20.0] * 20  # 10 ms queue drop during 0.50x drain!
    lg_fa9q.maybe_step_probe(16500, 16.5, 0.04, 100.0, tr_ef)
    assert (not lg_fa9q.wireless_exonerated) and lg_fa9q.revoke_count == 1
    # FA-10: Stale `pre_ex_*` cleared on lease expiry & consumption -> 50M re-exoneration gets `cwnd=100`, NOT `3000`!
    tr_f10 = ScaleFreeP3Tracker(init_med_fwd=20.0)
    for m_e in range(50):
        tr_f10.on_ack(m_e, 20.0)
    lg_f10 = P3LossGuard()
    lg_f10.wireless_exonerated = True
    lg_f10.exon_time_ms = 1000
    lg_f10.exon_lease_end_ms = 16000
    lg_f10.pre_ex_cwnd, lg_f10.pre_ex_wmax, lg_f10.pre_ex_sst = 3000.0, 3000.0, 1e9
    for m_i in range(14000, 16001, 50):
        lg_f10.on_ack_n(20, 20.0, m_i, m_i * 0.001)
    lg_f10.maybe_step_probe(16000, 16.0, 0.04, 100.0, tr_f10)
    assert (not lg_f10.wireless_exonerated) and lg_f10.pre_ex_cwnd == 0.0
    lg_f10.classify_loss(22000, tr_f10, send_s=21.96, cwnd=100.0, wmax=100.0, sst=80.0)
    assert lg_f10.pre_ex_cwnd == 100.0 and lg_f10.pre_ex_sst == 80.0
    print("  Test A3 Lease/Renewal/Eifel Safety (FA-8/FA-9/FA-10) [R11]: PASS (low-rate/d=0/q_drop revoke & pre_ex zeroed!)")

    # R12 FA-5/S2-B2: High-queue congestion drops (`fq = 15..20 ms >> base_thr`) during initial or renewal
    # probes MUST NEVER be counted as wireless evidence or pass exoneration/renewal!
    tr_hq = ScaleFreeP3Tracker(init_med_fwd=20.0)
    for m_e in range(120):
        tr_hq.on_ack(m_e, 20.0)
    lg_hq_init = P3LossGuard()
    lg_hq_init._start_probe(200, 0.2, 0.04, 200.0, tr_hq, p_lo=0.01, target_pkts=150)
    for m_e in range(250, 420):
        tr_hq.on_ack(m_e, 40.0)  # +20 ms standing wired queue!
        lg_hq_init.on_ack_n(1, tr_hq.last_med_fwd, m_e, m_e * 0.001)
        if m_e >= 260 and m_e % 30 == 0:
            assert lg_hq_init.classify_loss(m_e, tr_hq, send_s=m_e * 0.001, cwnd=200.0, wmax=200.0, sst=1e9) is True
    lg_hq_init.maybe_step_probe(420, 0.42, 0.04, 200.0, tr_hq)
    assert (not lg_hq_init.wireless_exonerated) and lg_hq_init.exon_count == 0 and lg_hq_init.probe_nonburst_drops == 0
    tr_hq2 = ScaleFreeP3Tracker(init_med_fwd=20.0)
    for m_e in range(15800, 15950):
        tr_hq2.on_ack(m_e, 20.0)
    lg_hq_ren = P3LossGuard()
    lg_hq_ren.wireless_exonerated = True
    lg_hq_ren.exon_time_ms = 1000
    lg_hq_ren.exon_lease_end_ms = 16000
    lg_hq_ren._start_probe(16000, 16.0, 0.04, 200.0, tr_hq2, p_lo=0.01, target_pkts=150)
    for m_e in range(16050, 16220):
        tr_hq2.on_ack(m_e, 35.0)  # +15 ms standing wired queue!
        lg_hq_ren.on_ack_n(1, tr_hq2.last_med_fwd, m_e, m_e * 0.001)
        if m_e >= 16060 and m_e % 30 == 0:
            assert lg_hq_ren.classify_loss(m_e, tr_hq2, send_s=m_e * 0.001, cwnd=200.0, wmax=200.0, sst=1e9) is True
    lg_hq_ren.maybe_step_probe(16220, 16.22, 0.04, 200.0, tr_hq2)
    assert (not lg_hq_ren.wireless_exonerated) and lg_hq_ren.revoke_count == 1 and lg_hq_ren.probe_nonburst_drops == 0
    # Closed-loop 100M/120p AQM + 5 wired competitors at BOTH `comp_from_s=14.80s` AND `comp_from_s=4.0s` (`S2-R12-P0-B1`!)
    hq_aqm_rv = 0
    hq_aqm_early_rv = 0
    for k_hq in range(10):
        _, _, _, _, ex_hq, rv_hq = _run_shallow_wired_coex_test(
            100.0, 120, 0.50, seed=9400 + k_hq, duration_s=30.0, n_comp=5, aqm=True,
            wire_p=0.02, wire_until_s=15.10, comp_from_s=14.80, bdp_init=True, use_lg=True,
        )
        assert ex_hq >= 1 and rv_hq >= 1, f"Closed-loop high-q AQM renewal bypass on seed {9400+k_hq}: ex={ex_hq}, rv={rv_hq}"
        hq_aqm_rv += 1
        _, _, _, _, ex_e, rv_e = _run_shallow_wired_coex_test(
            100.0, 120, 0.50, seed=9400 + k_hq, duration_s=30.0, n_comp=5, aqm=True,
            wire_p=0.02, wire_until_s=15.10, comp_from_s=4.00, bdp_init=True, use_lg=True,
        )
        assert ex_e >= 1 and rv_e >= 1, f"Closed-loop high-q AQM comp@4.0s bypass on seed {9400+k_hq}: ex={ex_e}, rv={rv_e}"
        hq_aqm_early_rv += 1
    print(f"  Test A3 High-Queue Probe Rejection (FA-5/S2-B2) [R13]: PASS (init/ren unit=0, 5-comp AQM@14.8s rv={hq_aqm_rv}/10, AQM@4.0s rv={hq_aqm_early_rv}/10!)")

    # R12/R13 FA-6, S1-FA-5/6 & S2-B5: `abort_probe` clears `pre_ex_*`, 60 s orphan low-q snapshot TTL expires,
    # `reset_handover` clears `rate_hist`/`est_pkt_ser_ms`, AND single bounded +2500ms lease grace survives ONE P2
    # preemption then UNCONDITIONALLY revokes on any post-grace preemption or `blocked=True` past `exon_lease_end_ms`!
    tr_ttl = ScaleFreeP3Tracker(init_med_fwd=20.0)
    for m_e in range(120):
        tr_ttl.on_ack(m_e, 20.0)
    # S1-FA-6: 10 Gbps -> 20 Mbps handover MUST reset `rate_hist` & `est_pkt_ser_ms` immediately!
    tr_ho_r = ScaleFreeP3Tracker(init_med_fwd=10.0)
    for m_e in range(50):
        tr_ho_r.on_ack_batch(m_e, np.full(833, 10.0))  # ~10 Gbps
    assert tr_ho_r.est_pkt_ser_ms < 0.01
    tr_ho_r.reset_handover(60, 20.0)
    assert tr_ho_r.est_pkt_ser_ms == 0.50 and len(tr_ho_r.rate_hist) == 0 and tr_ho_r.min_fwd_owd == 20.0
    lg_ab = P3LossGuard()
    lg_ab.classify_loss(1000, tr_ttl, send_s=0.96, cwnd=3000.0, wmax=3000.0, sst=1e9)
    assert lg_ab.pre_ex_cwnd == 3000.0
    lg_ab._start_probe(1050, 1.05, 0.04, 3000.0, tr_ttl, p_lo=0.01, target_pkts=600)
    lg_ab.abort_probe(1100)
    assert lg_ab.pre_ex_cwnd == 0.0 and lg_ab.pre_ex_sst == 0.0
    lg_ttl = P3LossGuard()
    lg_ttl.classify_loss(1000, tr_ttl, send_s=0.96, cwnd=3000.0, wmax=3000.0, sst=1e9)
    lg_ttl.maybe_step_probe(60000, 60.0, 0.04, 100.0, tr_ttl)
    assert lg_ttl.pre_ex_cwnd == 0.0 and lg_ttl.pre_ex_sst == 0.0
    lg_ttl.classify_loss(60010, tr_ttl, send_s=59.97, cwnd=100.0, wmax=100.0, sst=80.0)
    assert lg_ttl.pre_ex_cwnd == 100.0 and lg_ttl.pre_ex_sst == 80.0
    # S2-B5 + P0-A4-3 / S3-B3: P2 preemption across 15s lease boundary grants at most ONE grace strictly
    # clamped to `lease_hard_cap_ms = t_grant + 17500` (`18500`, exact `17.500 s`!), and ANY abort or
    # `blocked=True` at/past `18500` (including slow WAN renewal aborts at `25000`) UNCONDITIONALLY revokes!
    lg_gr = P3LossGuard()
    lg_gr.wireless_exonerated = True
    lg_gr.exon_time_ms = 1000
    lg_gr.exon_lease_end_ms = 16000
    lg_gr.lease_hard_cap_ms = 18500
    for m_i in range(14000, 16000, 50):
        lg_gr.on_ack_n(15, 20.0, m_i, m_i * 0.001)
    lg_gr._start_probe(16000, 16.0, 0.04, 80.0, tr_ttl, p_lo=0.01, target_pkts=800)
    lg_gr.abort_probe(16050)
    assert lg_gr.wireless_exonerated and lg_gr.revoke_count == 0 and lg_gr.exon_lease_end_ms == 18500
    lg_gr.maybe_step_probe(16171, 16.171, 0.04, 80.0, tr_ttl)
    assert lg_gr.wireless_exonerated and lg_gr.revoke_count == 0
    for t_ab in (17000, 18000):
        lg_gr._start_probe(t_ab, t_ab * 0.001, 0.04, 80.0, tr_ttl, p_lo=0.01, target_pkts=800)
        lg_gr.abort_probe(t_ab + 50)
    assert lg_gr.exon_lease_end_ms == 18500 and lg_gr.wireless_exonerated
    # Post-grace abort at 18500/18600 MUST unconditionally revoke!
    lg_gr._start_probe(18450, 18.45, 0.04, 80.0, tr_ttl, p_lo=0.01, target_pkts=800)
    lg_gr.abort_probe(18500)
    assert (not lg_gr.wireless_exonerated) and lg_gr.revoke_count == 1
    # Slow WAN renewal aborted at `25000 >= lease_hard_cap_ms (18500)` MUST immediately revoke even on 1st abort!
    lg_wan_ab = P3LossGuard()
    lg_wan_ab.wireless_exonerated = True
    lg_wan_ab.exon_time_ms = 1000
    lg_wan_ab.exon_lease_end_ms = 16000
    lg_wan_ab.lease_hard_cap_ms = 18500
    lg_wan_ab._start_probe(16000, 16.0, 0.15, 20.0, tr_ttl, p_lo=0.01, target_pkts=800)
    lg_wan_ab.abort_probe(25000)
    assert (not lg_wan_ab.wireless_exonerated) and lg_wan_ab.revoke_count == 1
    # Continuous `blocked=True` past hard cap (without active probe): MUST clamp at 18500 then revoke!
    lg_blk = P3LossGuard()
    lg_blk.wireless_exonerated = True
    lg_blk.exon_time_ms = 1000
    lg_blk.exon_lease_end_ms = 16000
    lg_blk.lease_hard_cap_ms = 18500
    lg_blk.maybe_step_probe(16050, 16.05, 0.04, 80.0, tr_ttl, blocked=True)
    assert lg_blk.wireless_exonerated and lg_blk.exon_lease_end_ms == 18500
    lg_blk.maybe_step_probe(18500, 18.50, 0.04, 80.0, tr_ttl, blocked=True)
    assert (not lg_blk.wireless_exonerated) and lg_blk.revoke_count == 1
    # S1-R14-FA9 + P0-B5/P0-S2-6: Event-driven `classify_loss` hard-cap & stale `probe_active` revocation across idle gap!
    lg_idle = P3LossGuard()
    lg_idle.wireless_exonerated = True
    lg_idle.exon_time_ms = 1000
    lg_idle.exon_lease_end_ms = 16000
    lg_idle.lease_hard_cap_ms = 18500
    assert lg_idle.classify_loss(18500, tr_ttl, send_s=18.5) is True
    assert (not lg_idle.wireless_exonerated) and lg_idle.revoke_count == 1
    lg_idle_pr = P3LossGuard()
    lg_idle_pr.wireless_exonerated = True
    lg_idle_pr.exon_time_ms = 1000
    lg_idle_pr.exon_lease_end_ms = 16000
    lg_idle_pr.lease_hard_cap_ms = 18500
    lg_idle_pr._start_probe(16000, 16.0, 0.04, 100.0, tr_ttl, p_lo=0.01, target_pkts=600)
    assert lg_idle_pr.probe_active
    assert lg_idle_pr.classify_loss(40000, tr_ttl, send_s=39.96) is True
    assert (not lg_idle_pr.probe_active) and (not lg_idle_pr.wireless_exonerated) and lg_idle_pr.revoke_count == 1
    # S2-R13-B2: Deterministic `r_anova=8.64`, `N_d=100` `early_keep` & fail-closed `len(p_half)<12` unit test!
    tr_ek = ScaleFreeP3Tracker(init_med_fwd=20.0)
    for m_e in range(50):
        tr_ek.on_ack(m_e, 20.0)
    lg_ek = P3LossGuard()
    lg_ek.wireless_exonerated = True
    lg_ek.exon_time_ms = 1000
    lg_ek.exon_lease_end_ms = 16000
    lg_ek.lease_hard_cap_ms = 18500
    lg_ek._start_probe(16000, 16.0, 0.04, 80.0, tr_ek, p_lo=0.01, target_pkts=800)
    for k_e in range(100):
        t_m = 16060 + k_e * 2
        mf_e = tr_ek.on_ack(t_m, 20.0 + 3.5 * math.sin(2.0 * math.pi * k_e / 40.0) + 3.5)
        lg_ek.on_ack_n(1, mf_e, t_m, t_m * 0.001)
        if k_e in (20, 50, 80):
            lg_ek.classify_loss(t_m, tr_ek, send_s=t_m * 0.001, cwnd=80.0, wmax=80.0, sst=1e9)
    lg_ek.maybe_step_probe(16260, 16.26, 0.04, 80.0, tr_ek)
    assert lg_ek.probe_active, "S2-R13-B2: early_keep prematurely terminated at N_d=100!"
    lg_ek.probe_end_ms = 16260
    lg_ek.maybe_step_probe(16260, 16.26, 0.04, 80.0, tr_ek)
    assert (not lg_ek.wireless_exonerated) and lg_ek.revoke_count == 1
    # P0-A4-2: +50/+100 ppm quartz clock-drift immunity on `q_standing` (16.7 s slow probe) & closed-loop low-jitter wireless!
    rng_cd = np.random.default_rng(20261401)
    for ppm_c in (50.0, 100.0):
        for jit_c in (0.10, 0.20, 0.30, 0.50):
            tr_cd = ScaleFreeP3Tracker(init_med_fwd=20.0)
            lg_cd = P3LossGuard()
            for ms_c in range(0, 16700, 17):
                tr_cd.on_ack(ms_c, 20.0 + ppm_c * 1e-6 * ms_c + float(rng_cd.normal(0.0, jit_c)))
            lg_cd.probe_active = True
            lg_cd.probe_start_s = 0.0
            lg_cd.probe_measure_s = 0.1
            lg_cd.probe_end_ms = 16700
            lg_cd.probe_target_pkts = 1000
            lg_cd.probe_pre_rate_lo = 0.005
            lg_cd.probe_pre_med_fwd = tr_cd.min_fwd_owd
            lg_cd.probe_n_pkts = 800
            lg_cd.probe_nonburst_drops = 8
            lg_cd.probe_drain_fwds = [tr_cd.min_fwd_owd] * 20
            lg_cd.maybe_step_probe(16700, 16.7, 0.15, 30.0, tr_cd)
            assert lg_cd.wireless_exonerated, f"P0-A4-2 q_standing clock-drift false alarm at +{ppm_c}ppm jit={jit_c}"
    cd_1g = [_run_shallow_wired_coex_test(1000.0, 400, 0.15, seed=20261480 + k, duration_s=60.0, n_comp=0, wire_p=0.02, bdp_init=True, use_lg=True, base_rtt_ms=40.0, drift_ppm=50.0) for k in range(3)]
    cd_1g_0 = [_run_shallow_wired_coex_test(1000.0, 400, 0.15, seed=20261480 + k, duration_s=60.0, n_comp=0, wire_p=0.02, bdp_init=True, use_lg=True, base_rtt_ms=40.0, drift_ppm=0.0) for k in range(3)]
    cd_20m = [_run_shallow_wired_coex_test(20.0, 400, 0.20, seed=20261490 + k, duration_s=60.0, n_comp=0, wire_p=0.01, bdp_init=False, use_lg=True, base_rtt_ms=150.0, drift_ppm=100.0) for k in range(3)]
    # R15 (S2-R14-FA3): Negative quartz drift (-100 ppm) closed-loop 1000M j=0.05 ms wireless vs matched 0ppm & Wired 50M/120p AQM 1v20!
    cd_1g_neg = [_run_shallow_wired_coex_test(1000.0, 400, 0.05, seed=20261510 + k, duration_s=60.0, n_comp=0, wire_p=0.02, bdp_init=True, use_lg=True, base_rtt_ms=40.0, drift_ppm=-100.0) for k in range(5)]
    cd_1g_neg_0 = [_run_shallow_wired_coex_test(1000.0, 400, 0.05, seed=20261510 + k, duration_s=60.0, n_comp=0, wire_p=0.02, bdp_init=True, use_lg=True, base_rtt_ms=40.0, drift_ppm=0.0) for k in range(5)]
    cd_aqm_neg = [_run_shallow_wired_coex_test(50.0, 120, 0.20, seed=20261520 + k, duration_s=60.0, n_comp=20, aqm=True, wire_p=0.0, bdp_init=False, use_lg=True, base_rtt_ms=40.0, drift_ppm=-100.0) for k in range(10)]
    # R15/R16 (S1-R14-FA2, P0-B5): 10 Gbps Standing Oscillating Queue Attack across fast (60/100ms, n=20 each)
    # AND slow WAN-period post-2s-warmup (800/1000ms, amp=2.5/3.0ms, n=30 each) for BOTH init & renew = 200 runs!
    fp_10g_tot = 0
    for ren_10g in [False, True]:
        for amp_10g, t_10g, n_10g, warm_10g in [
            (3.0, 60.0, 20, 0),
            (5.0, 100.0, 20, 0),
            (2.5, 800.0, 30, 2000),
            (3.0, 1000.0, 30, 2000),
        ]:
            dur_10g = warm_10g + (2500 if t_10g >= 500.0 else 1500)
            for k10 in range(n_10g):
                r10 = np.random.default_rng(20261530 + k10 + (100 if ren_10g else 0) + int(t_10g) * 10)
                tr10 = ScaleFreeP3Tracker(10.0)
                lg10 = P3LossGuard()
                if ren_10g:
                    lg10.wireless_exonerated = True
                    lg10.exon_lease_end_ms = warm_10g + 500
                    lg10.lease_hard_cap_ms = warm_10g + 3000
                phi10 = float(r10.uniform(0.0, 2.0 * math.pi))
                for ms10 in range(dur_10g):
                    q10 = (10.0 if warm_10g > 0 else 0.0) + amp_10g * (1.0 + math.sin(2.0 * math.pi * ms10 / t_10g + phi10))
                    np10 = 416 if lg10.probe_active else 833
                    ow10 = 10.0 + q10 + r10.normal(0.0, 1.0, size=np10)
                    tr10.on_ack_batch(ms10, ow10)
                    if ms10 >= warm_10g:
                        nl10 = int(r10.binomial(np10, 0.02))
                        for _ in range(nl10):
                            lg10.classify_loss(ms10, tr10, send_s=ms10 * 0.001)
                        lg10.on_ack_n(max(0, np10 - nl10), med_fwd=tr10.last_med_fwd, ms=ms10, send_s=ms10 * 0.001)
                        pe10 = lg10.exon_lease_end_ms
                        lg10.maybe_step_probe(ms10, ms10 * 0.001, 0.04, 1000.0, tr10, blocked=False)
                        if (not ren_10g and lg10.wireless_exonerated) or (ren_10g and lg10.exon_lease_end_ms > pe10 and ms10 >= warm_10g + 500):
                            fp_10g_tot += 1
                            break
    # R16 (P0-B4): Theil-Sen drift robustness under transient 1-s +4ms spike (+100ppm 1000M) + Slow-WAN -100/-120/-150ppm!
    rng_sp = np.random.default_rng(20260801)
    tr_sp = ScaleFreeP3Tracker(20.0)
    lg_sp = P3LossGuard()
    sup_sp, tot_sp = 0, 0
    for ms_sp in range(30000):
        t_sp = ms_sp * 0.001
        spk = 4.0 if (10000 <= ms_sp < 11000) else 0.0
        np_sp = 42 if lg_sp.probe_active else 83
        nl_sp = int(rng_sp.binomial(np_sp, 0.02))
        na_sp = np_sp - nl_sp
        if na_sp > 0:
            mf_sp = tr_sp.on_ack_batch(ms_sp, 20.0 + 0.10 * t_sp + spk + rng_sp.normal(0.0, 0.05, na_sp))
            lg_sp.on_ack_n(na_sp, med_fwd=mf_sp, ms=ms_sp, send_s=t_sp - 0.04)
        for _ in range(nl_sp):
            p4_sp = lg_sp.classify_loss(ms_sp, tr_sp, send_s=t_sp - 0.04)
            if ms_sp >= 11500:
                tot_sp += 1
                sup_sp += int(not p4_sp)
        lg_sp.maybe_step_probe(ms_sp, t_sp, 0.04, 1666.0, tr_sp)
    sp_sup_pct = 100.0 * sup_sp / max(1, tot_sp)
    assert lg_sp.exon_count >= 1 and lg_sp.revoke_count == 0 and sp_sup_pct >= 99.9, (
        f"P0-B4 transient 1s +4ms spike broke drift estimator: ex={lg_sp.exon_count}, rv={lg_sp.revoke_count}, sup={sp_sup_pct:.2f}%"
    )
    sw_ok, sw_rv = 0, 0
    for ppm_sw in (-100, -120, -150):
        for jit_sw in (0.05, 0.10):
            rng_sw = np.random.default_rng(20260900 + abs(ppm_sw) + int(jit_sw * 100))
            tr_sw = ScaleFreeP3Tracker(75.0)
            lg_sw = P3LossGuard()
            for ms_sw in range(35000):
                t_sw = ms_sw * 0.001
                pps_sw = 250.0 if ms_sw < 5000 else (40.0 if lg_sw.probe_active else 80.0)
                np_sw = int(rng_sw.poisson(pps_sw * 0.001))
                if np_sw == 0:
                    lg_sw.maybe_step_probe(ms_sw, t_sw, 0.15, 24.0, tr_sw)
                    continue
                nl_sw = int(rng_sw.binomial(np_sw, 0.015))
                na_sw = np_sw - nl_sw
                if na_sw > 0:
                    mf_sw = tr_sw.on_ack_batch(ms_sw, 75.0 + (ppm_sw * 1e-3) * t_sw + rng_sw.normal(0.0, jit_sw, na_sw))
                    lg_sw.on_ack_n(na_sw, med_fwd=mf_sw, ms=ms_sw, send_s=t_sw - 0.15)
                for _ in range(nl_sw):
                    lg_sw.classify_loss(ms_sw, tr_sw, send_s=t_sw - 0.15)
                lg_sw.maybe_step_probe(ms_sw, t_sw, 0.15, 24.0, tr_sw)
            sw_ok += int(lg_sw.wireless_exonerated)
            sw_rv += int(lg_sw.revoke_count > 0)
    assert sw_ok == 6 and sw_rv == 0, f"P0-B4 Slow-WAN -100/-120/-150ppm failed: ex={sw_ok}/6, rv={sw_rv}/6"
    # R16 (P0-S2-4): Wired AQM 1v20 +100ppm (n=15) & RFC 8033 PIE-5ms 1v20 +100ppm (n=10)!
    cd_aqm_pos = [_run_shallow_wired_coex_test(50.0, 120, 0.50, seed=8500 + k, duration_s=60.0, n_comp=20, aqm=True, drift_ppm=100.0) for k in range(15)]
    cd_pie_pos = [_run_rfc8033_pie_coex_test(50.0, 400, 5.0, 1.0, 20, seed=8600 + k, duration_s=60.0, drift_ppm=100.0) for k in range(10)]
    aqm_pos_ex = sum(1 for r in cd_aqm_pos if r[4] > 0)
    pie_pos_ex = sum(1 for r in cd_pie_pos if r[1] > 0)
    assert aqm_pos_ex == 0 and pie_pos_ex == 0, f"P0-S2-4 +100ppm wired FP: AQM={aqm_pos_ex}/15, PIE={pie_pos_ex}/10"
    # R15 (S1-R14-FA4 / S3-R14-A6): Explicit logged EmptyPipe-60s 1000M j=0.05 ms signed quartz drift (+50/+100/-100/+120 ppm)!
    ep_dr_strs = []
    for dppm_ep in [50.0, 100.0, -100.0, 120.0]:
        tots_ep, exs_ep, rvs_ep = [], 0, 0
        for sd_ep in range(5):
            rep_rng = np.random.default_rng(20261580 + sd_ep + int(abs(dppm_ep)) + (500 if dppm_ep < 0 else 0))
            tr_ep = ScaleFreeP3Tracker(10.0)
            lg_ep = P3LossGuard()
            tl_ep, ts_ep = 0, 0
            for ms_ep in range(60000):
                dr_ep = (dppm_ep * 1e-3) * (ms_ep * 0.001)
                np_ep = 41 if lg_ep.probe_active else 83
                ow_ep = 10.0 + dr_ep + rep_rng.normal(0.0, 0.05, size=np_ep)
                tr_ep.on_ack_batch(ms_ep, ow_ep)
                nl_ep = int(rep_rng.binomial(np_ep, 0.02))
                for _ in range(nl_ep):
                    tl_ep += 1
                    if not lg_ep.classify_loss(ms_ep, tr_ep, send_s=ms_ep * 0.001):
                        ts_ep += 1
                lg_ep.on_ack_n(max(0, np_ep - nl_ep), med_fwd=tr_ep.last_med_fwd, ms=ms_ep, send_s=ms_ep * 0.001)
                lg_ep.maybe_step_probe(ms_ep, ms_ep * 0.001, 0.04, 1000.0, tr_ep, blocked=False)
            tots_ep.append(100.0 * ts_ep / max(1, tl_ep))
            exs_ep += int(lg_ep.exon_count >= 1)
            rvs_ep += int(lg_ep.revoke_count > 0)
        assert exs_ep == 5 and rvs_ep == 0 and float(np.mean(tots_ep)) >= 94.0, f"EmptyPipe 1000M j=0.05 {dppm_ep:+.0f}ppm failed: ex={exs_ep}/5 rv={rvs_ep}/5 tot={np.mean(tots_ep):.2f}%"
        ep_dr_strs.append(f"{dppm_ep:+.0f}ppm={np.mean(tots_ep):.2f}%[{exs_ep}/5,rv={rvs_ep}]")
    u_1g_d, u_1g_0, u_20m_d = float(np.mean([r[1] for r in cd_1g])), float(np.mean([r[1] for r in cd_1g_0])), float(np.mean([r[1] for r in cd_20m]))
    u_1g_neg = float(np.mean([r[1] for r in cd_1g_neg]))
    u_1g_neg_0 = float(np.mean([r[1] for r in cd_1g_neg_0]))
    aqm_neg_ex = sum(1 for r in cd_aqm_neg if r[4] > 0)
    ub_10g = 100.0 * clopper_pearson_upper_95(fp_10g_tot, 200)
    ub_aqm_pos = 100.0 * clopper_pearson_upper_95(aqm_pos_ex, 15)
    ub_pie_pos = 100.0 * clopper_pearson_upper_95(pie_pos_ex, 10)
    print(
        f"  Test A3 LeaseCap/EarlyKeep/ClockDrift/10G (P0-A4-2/3, R16): PASS! "
        f"(cap=18500+ev+stale_pr, early_keep=fail-closed, q_st_drift=8/8, "
        f"10G_osc_fp={fp_10g_tot}/200[60..1000ms,1s95UB={ub_10g:.2f}%], "
        f"spike1s+100ppm={sp_sup_pct:.2f}%[rv={lg_sp.revoke_count}], slowWAN_-100..-150ppm={sw_ok}/6[rv={sw_rv}], "
        f"AQM1v20+100ppm={aqm_pos_ex}/15[UB={ub_aqm_pos:.2f}%], PIE5_1v20+100ppm={pie_pos_ex}/10[UB={ub_pie_pos:.2f}%], "
        f"1000M+50ppm={u_1g_d:.1f}% vs 0ppm={u_1g_0:.1f}%[ex={sum(r[4]>=1 for r in cd_1g)}/3,rv={sum(r[5]>0 for r in cd_1g)}/3], "
        f"1000M_j.05-100ppm={u_1g_neg:.1f}% vs 0ppm={u_1g_neg_0:.1f}%[ex={sum(r[4]>=1 for r in cd_1g_neg)}/5,rv={sum(r[5]>0 for r in cd_1g_neg)}/5], "
        f"20M+100ppm={u_20m_d:.1f}%[ex={sum(r[4]>=1 for r in cd_20m)}/3,rv={sum(r[5]>0 for r in cd_20m)}/3], "
        f"AQM1v20-100ppm_ex={aqm_neg_ex}/10, EP60_1000M_j.05: {', '.join(ep_dr_strs)})"
    )
    assert fp_10g_tot == 0, f"10G standing oscillating queue false pass: {fp_10g_tot}/200"
    assert aqm_neg_ex == 0, f"Wired 50M/120p AQM 1v20 -100ppm false exon: {aqm_neg_ex}/10"
    assert all(r[4] >= 1 and r[5] == 0 for r in cd_1g) and u_1g_d >= 0.90 * u_1g_0
    assert all(r[4] >= 1 and r[5] == 0 for r in cd_1g_neg) and u_1g_neg >= 0.90 * u_1g_neg_0
    assert all(r[4] >= 1 and r[5] == 0 and r[1] >= 65.0 for r in cd_20m)

    tot_w3_ex, tot_w3_rv, tot_w3_runs = 0, 0, 0
    for idx_w, (cap_w, rtt_w, jit_w, wp_w, bi_w, dur_w, n_w, min_rat) in enumerate([
        (50.0,    40.0, 0.50, 0.02, True,  30.0, 3, 0.85),
        (200.0,   40.0, 1.00, 0.02, True,  30.0, 3, 0.85),
        (500.0,   40.0, 1.00, 0.02, True,  30.0, 3, 0.85),
        (1000.0,  40.0, 0.75, 0.02, True,  60.0, 5, 0.85),
        (1000.0,  40.0, 0.75, 0.03, True,  30.0, 3, 0.85),
        (50.0,    40.0, 0.50, 0.01, False, 60.0, 5, 0.80),
        (50.0,    40.0, 0.50, 0.02, False, 30.0, 3, 0.85),
        (200.0,   40.0, 1.00, 0.01, False, 30.0, 3, 0.80),
        (200.0,   40.0, 1.00, 0.02, False, 30.0, 3, 0.85),
        (1000.0,  40.0, 0.75, 0.01, False, 60.0, 5, 0.80),
        (1000.0,  40.0, 0.75, 0.02, False, 60.0, 5, 0.85),
        (1000.0,  40.0, 0.75, 0.03, False, 60.0, 5, 0.85),
        (20.0,   100.0, 0.75, 0.01, False, 60.0, 5, 0.75),
        (50.0,   100.0, 0.75, 0.01, False, 60.0, 5, 0.75),
        (20.0,   150.0, 0.75, 0.01, False, 60.0, 10, 0.80),
        (50.0,   150.0, 0.75, 0.01, False, 60.0, 10, 0.80),
        (100.0,  150.0, 0.75, 0.01, False, 60.0, 10, 0.80),
        (100.0,  150.0, 1.50, 0.01, False, 60.0, 10, 0.80),
        (50.0,   150.0, 0.75, 0.02, False, 60.0, 5, 0.80),
        (100.0,  150.0, 0.75, 0.02, False, 60.0, 5, 0.80),
    ]):
        on_r = [_run_shallow_wired_coex_test(cap_w, 400, jit_w, seed=20261100 + idx_w * 20 + k, duration_s=dur_w, n_comp=0, wire_p=wp_w, bdp_init=bi_w, use_lg=True, base_rtt_ms=rtt_w) for k in range(n_w)]
        off_r = [_run_shallow_wired_coex_test(cap_w, 400, jit_w, seed=20261100 + idx_w * 20 + k, duration_s=dur_w, n_comp=0, wire_p=wp_w, bdp_init=bi_w, use_lg=False, base_rtt_ms=rtt_w) for k in range(n_w)]
        u_on = float(np.mean([r[1] for r in on_r]))
        u_min = float(np.min([r[1] for r in on_r]))
        u_off = float(np.mean([r[1] for r in off_r]))
        ex_w = sum(int(r[4] >= 1) for r in on_r)
        rv_w = sum(int(r[5] > 0) for r in on_r)
        tot_w3_ex += ex_w
        tot_w3_rv += rv_w
        tot_w3_runs += n_w
        rat = u_on / max(u_off, 0.1)
        tag_bi = "warm" if bi_w else "cold"
        print(
            f"  Test A3 Wireless {cap_w:4.0f}M r={int(rtt_w):3d}ms {tag_bi} j={jit_w:.2f} w={int(wp_w*100)}% {int(dur_w)}s (n={n_w}) [R13]: "
            f"ON={u_on:5.1f}% (min={u_min:5.1f}%) vs DelayOnly={u_off:5.1f}% (ratio={rat:.2f}x, ex={ex_w}/{n_w}, rv={rv_w}/{n_w})"
        )
        assert ex_w == n_w and rv_w == 0 and rat >= min_rat and u_min >= 50.0, (
            f"Test A3 wireless failed at {cap_w}M rtt={rtt_w} {tag_bi} w={wp_w}: ON={u_on:.1f}%, min={u_min:.1f}%, DelayOnly={u_off:.1f}%, ex={ex_w}/{n_w}, rv={rv_w}/{n_w}"
        )
    ub_w3 = 100.0 * clopper_pearson_upper_95(tot_w3_rv, tot_w3_runs)
    print(f"  => Test A3 Closed-Loop Wireless Total: ex={tot_w3_ex}/{tot_w3_runs}, rv={tot_w3_rv}/{tot_w3_runs} (1s 95% CP UB={ub_w3:.2f}%)")

    # R16 (P0-S2-5): Closed-loop 1000M 2-state Markov geometric short-burst wireless (E[burst]=2.0 pkts, 2% & 3%, n=3 each)!
    for wp_mk in (0.02, 0.03):
        on_mk = [_run_shallow_wired_coex_test(1000.0, 1000, 0.50, seed=9100 + k, duration_s=60.0, n_comp=0, wire_p=wp_mk, bdp_init=True, use_lg=True, markov_eburst=2.0) for k in range(3)]
        off_mk = [_run_shallow_wired_coex_test(1000.0, 1000, 0.50, seed=9100 + k, duration_s=60.0, n_comp=0, wire_p=wp_mk, bdp_init=True, use_lg=False, markov_eburst=2.0) for k in range(3)]
        u_mk_on = float(np.mean([r[1] for r in on_mk]))
        u_mk_off = float(np.mean([r[1] for r in off_mk]))
        ex_mk = sum(int(r[4] >= 1) for r in on_mk)
        rv_mk = sum(int(r[5] > 0) for r in on_mk)
        rat_mk = u_mk_on / max(u_mk_off, 0.1)
        print(
            f"  Test A3 Markov E[b]=2 1000M w={int(wp_mk*100)}% 60s (n=3) [R16]: "
            f"ON={u_mk_on:5.1f}% vs DelayOnly={u_mk_off:5.1f}% (ratio={rat_mk:.2f}x, ex={ex_mk}/3, rv={rv_mk}/3)"
        )
        assert ex_mk == 3 and rv_mk == 0 and rat_mk >= 0.85, f"Markov E[b]=2 w={wp_mk} failed: ON={u_mk_on:.1f}%, rat={rat_mk:.2f}x, ex={ex_mk}/3, rv={rv_mk}/3"

    # Mid-Flow Wireless 2% -> Shallow Wired Automatic Affirmative-Lease Revocation across 5 non-synchronized regimes!
    tot_mf_rv, tot_mf_runs = 0, 0
    for idx_m, (mf_lbl, cap_m, buf_m, jit_m, nc_m, wt_m, lo_m, hi_m) in enumerate([
        ("100M/10p DT  1v1 t=15s", 100.0,  10, 0.85, 1, 15.0, 38.0, 62.0),
        ("100M/18p DT  1v1 t=12s", 100.0,  18, 1.00, 1, 12.0, 38.0, 62.0),
        ("100M/18p DT  1v3 t=15s", 100.0,  18, 0.85, 3, 15.0, 18.0, 34.0),
        ("1000M/50p DT 1v1 t=15s", 1000.0, 50, 0.75, 1, 15.0, 38.0, 66.0),
        ("1000M/100p DT 1v1 t=15s", 1000.0, 100, 0.75, 1, 15.0, 38.0, 66.0),
    ]):
        mf_r = [
            _run_shallow_wired_coex_test(
                cap_m, buf_m, jit_m, seed=20261200 + idx_m * 20 + k, duration_s=60.0, n_comp=nc_m,
                wire_p=0.02, wire_until_s=wt_m, comp_from_s=wt_m, bdp_init=True, use_lg=True
            )
            for k in range(3)
        ]
        mf_sh = float(np.mean([r[0] for r in mf_r]))
        mf_ut = float(np.mean([r[1] for r in mf_r]))
        mf_ex = sum(int(r[4] >= 1) for r in mf_r)
        mf_rv = sum(int(r[5] >= 1) for r in mf_r)
        tot_mf_rv += mf_rv
        tot_mf_runs += 3
        print(f"  Test A3 Mid-Flow Wire->{mf_lbl:<24} (n=3) [R10]: 2nd-half sh={mf_sh:5.1f}%, util={mf_ut:5.1f}%, ex={mf_ex}/3, rv={mf_rv}/3")
        assert mf_ex == 3 and mf_rv == 3 and lo_m <= mf_sh <= hi_m, f"Mid-flow revocation failed on {mf_lbl}: sh={mf_sh:.1f}%, rv={mf_rv}/3"
    ub_mf = 100.0 * clopper_pearson_upper_95(tot_mf_runs - tot_mf_rv, tot_mf_runs)
    print(f"  => Test A3 Mid-Flow Revocation Total: revoked={tot_mf_rv}/{tot_mf_runs}, missed={tot_mf_runs - tot_mf_rv}/{tot_mf_runs} (1s 95% CP UB={ub_mf:.2f}%)")

    # Mid-Flow Wireless 2% -> RFC 8033 PIE Standing-Queue Revocation (`S2-R13-FA4`, n=5 each!)
    tot_mfp_rv, tot_mfp_re, tot_mfp_runs = 0, 0, 0
    for idx_mp, (mp_lbl, cap_mp, buf_mp, tgt_mp, jit_mp, nc_mp, b1_mp, wt_mp, cf_mp) in enumerate([
        ("PIE-15ms 50M 1v2 BBRv1", 50.0, 400, 15.0, 0.5,  2, True,   4.0,  4.0),
        ("PIE-5ms  50M 1v20 CUB ", 50.0, 400,  5.0, 1.0, 20, False, 15.0,  4.0),
    ]):
        mp_r = [
            _run_rfc8033_pie_coex_test(
                cap_mp, buf_mp, tgt_mp, jit_mp, nc_mp, seed=20261500 + idx_mp * 20 + k,
                comp_bbr1=b1_mp, wire_p=0.02, wire_until_s=wt_mp, comp_from_s=cf_mp, bdp_init=True,
            )
            for k in range(5)
        ]
        mp_sh = float(np.mean([r[0] for r in mp_r]))
        mp_rv = sum(int(r[1] >= 1 and r[2] == r[1]) for r in mp_r)
        mp_re = sum(int(r[1] > 1) for r in mp_r)
        tot_mfp_rv += mp_rv
        tot_mfp_re += mp_re
        tot_mfp_runs += 5
        print(f"  Test A3 Mid-Flow Wire->{mp_lbl:<22} (n=5) [R14]: 2nd-half sh={mp_sh:5.1f}%, clean_revoked={mp_rv}/5, re_ex={mp_re}/5")
        assert mp_rv == 5 and mp_re == 0, f"Mid-flow Wire->PIE failed on {mp_lbl}: {mp_r}"
    ub_mfp = 100.0 * clopper_pearson_upper_95(tot_mfp_runs - tot_mfp_rv, tot_mfp_runs)
    print(f"  => Test A3 Mid-Flow Wire->PIE Total: clean_revoked={tot_mfp_rv}/{tot_mfp_runs}, re_ex={tot_mfp_re}/{tot_mfp_runs} (1s 95% CP UB={ub_mfp:.2f}%)")

    # Test B: Multi-seed (n=10 each, 30 rows = 300 runs total!) Uncapped greedy CUBIC across all R5..R11 scenarios PLUS
    # Round-12 `S2-B5` 25s closed-loop lease-boundary preemption tests (TransBurst NO-HO & LEO HO right across 15s lease!)
    # Tuple: (lbl, jit, rev_s_base, rev_span, bowd, buf_b, wrx_ceil, u2_min, u1_min, loaded_ho, loaded_comp, ho_base, ho_span, rev_ms, extra_kw)
    test_b_cases = [
        ("R5 jit=0.25 rev@10s  40ms", 0.25, 10.0, 0.0, 20.0, 120, 34.7, 20.0, 88.0, False, False, 8.0, 0.0, 40.0, {}),
        ("R5 jit=1.00 rev@10s  40ms", 1.00, 10.0, 0.0, 20.0, 120, 34.7, 20.0, 88.0, False, False, 8.0, 0.0, 40.0, {}),
        ("ATK jit=0.25 rev@3s  40ms", 0.25,  3.0, 0.0, 20.0, 120, 29.7, 18.0, 80.0, False, False, 8.0, 0.0, 40.0, {}),
        ("ATK jit=1.00 rev@5s  40ms", 1.00,  5.0, 0.0, 20.0, 120, 29.7, 18.0, 88.0, False, False, 8.0, 0.0, 40.0, {}),
        ("WAN jit=0.50 rev@3s 120ms", 0.50,  3.0, 0.0, 60.0, 120, 16.9, 10.0, 80.0, False, False, 8.0, 0.0, 40.0, {}),
        ("SS rand-rev b120     [R9]", 0.25, 0.15, 0.30, 20.0, 120, 29.7, 18.0, 72.0, False, False, 8.0, 0.0, 40.0, {}),
        ("SS rand-rev b400     [R9]", 0.25, 0.15, 0.30, 20.0, 400, 29.7, 18.0, 72.0, False, False, 8.0, 0.0, 40.0, {}),
        ("StandComp rand-r b120[R9]", 0.50, 14.2, 2.60, 20.0, 120, 48.0, 28.0, 88.0, False, False, 8.0, 0.0, 40.0, {}),
        ("StandComp rand-r b400[R9]", 0.50, 14.2, 2.60, 20.0, 400, 48.0, 28.0, 88.0, False, False, 8.0, 0.0, 40.0, {}),
        ("StandComp ADV r=15 b4[R9]", 0.50, 14.2, 2.60, 20.0, 400, 48.0, 28.0, 88.0, False, False, 8.0, 0.0, 15.0, {}),
        ("Loaded 1f buf=120 [S1-R9]", 0.25, 99.0, 0.0, 20.0, 120, 100.0, 45.0, 90.0, True, False, 7.0, 2.60, 40.0, {}),
        ("Loaded 1f buf=200 [S1-R9]", 0.25, 99.0, 0.0, 20.0, 200, 100.0, 45.0, 90.0, True, False, 7.0, 2.60, 40.0, {}),
        ("Loaded 1f buf=400 [S1-R9]", 0.25, 99.0, 0.0, 20.0, 400, 100.0, 45.0, 90.0, True, False, 7.0, 2.60, 40.0, {}),
        ("Loaded 1f b120 j=1.0 [R9]", 1.00, 99.0, 0.0, 20.0, 120, 100.0, 45.0, 90.0, True, False, 7.0, 2.60, 40.0, {}),
        ("Loaded 1v1 rand-h b120[9]", 0.50, 99.0, 0.0, 20.0, 120, 100.0, 35.0, 40.0, True, True,  7.0, 2.60, 40.0, {}),
        ("Loaded 1v1 rand-h b200[9]", 0.50, 99.0, 0.0, 20.0, 200, 100.0, 35.0, 40.0, True, True,  7.0, 2.60, 40.0, {}),
        ("Loaded 1v1 rand-h b400[9]", 0.50, 99.0, 0.0, 20.0, 400, 100.0, 35.0, 40.0, True, True,  7.0, 2.60, 40.0, {}),
        ("Rev@7.5s + HO@8.0s  [R10]", 0.50,  7.5, 0.0, 20.0, 120, 34.7, 18.0, 88.0, False, False, 8.0, 0.0, 40.0, {}),
        ("Loaded 1f + Rev@7.8s[R10]", 0.50,  7.8, 0.0, 20.0, 120, 100.0, 25.0, 88.0, True, False, 8.0, 0.0, 40.0, {}),
        ("Rev-Saw 15ms + HO   [R10]", 0.50, 99.0, 0.0, 20.0, 120, 100.0, 35.0, 85.0, True, False, 8.0, 0.0, 40.0, {"rev_sawtooth_ms": 15.0}),
        ("Smaller HO +7.5ms   [R10]", 0.50, 99.0, 0.0, 20.0, 120, 100.0, 45.0, 88.0, True, False, 8.0, 0.0, 40.0, {"ho_delta_ms": 7.5}),
        ("LEO 30ms Blackout   [R10]", 0.50, 99.0, 0.0, 20.0, 120, 100.0, 35.0, 88.0, True, False, 8.0, 0.0, 40.0, {"ho_blackout_ms": 30.0}),
        ("200M HO in P3 Probe [R10]", 0.50, 99.0, 0.0, 20.0, 400, 100.0, 40.0, 60.0, True, False, 8.0, 0.0, 40.0, {"cap_mbps": 200.0, "force_p3_probe_at_s": 7.95}),
        ("Post-cut ho=[4.02..4][10]", 0.25, 10.0, 0.0, 20.0, 120, 34.7, 18.0, 85.0, False, False, 4.02, 0.38, 40.0, {}),
        ("Loaded 1v1 b400 j=1.5[10]", 1.50, 99.0, 0.0, 20.0, 400, 100.0, 35.0, 40.0, True, True,  7.0, 2.60, 40.0, {}),
        ("Rev-Saw 15ms NO-HO  [R10]", 0.50, 99.0, 0.0, 20.0, 400, 100.0, 35.0, 35.0, True, True, 99.0, 0.0, 40.0, {"rev_sawtooth_ms": 15.0}),
        ("TransBurst 150ms NOHO[11]", 0.25,  8.0, 0.0, 20.0, 120, 34.7, 18.0, 88.0, False, False, 99.0, 0.0, 10.0, {"fwd_burst_s": 8.0, "fwd_burst_dur_s": 0.15, "fwd_burst_ms": 10.8}),
        ("Loaded 1v1 RevSaw+HO [11]", 0.50, 99.0, 0.0, 20.0, 400, 100.0, 35.0, 35.0, True, True,  8.0, 0.0, 40.0, {"rev_sawtooth_ms": 15.0}),
        ("LeaseBound TransBst  [12]", 0.25, 19.3, 0.0, 20.0, 120, 100.0, 35.0, 88.0, True, False, 99.0, 0.0, 10.0, {"fwd_burst_s": 19.3, "fwd_burst_dur_s": 0.15, "fwd_burst_ms": 10.8, "duration_ms_override": 25000}),
        ("LeaseBound LEO HO    [12]", 0.50, 99.0, 0.0, 20.0, 120, 100.0, 35.0, 88.0, True, False, 19.3, 0.0, 40.0, {"duration_ms_override": 25000}),
    ]
    tot_tb_leo, tot_tb_leo_elig, tot_tb_fr, tot_tb_runs = 0, 0, 0, 0
    for idx_b, (lbl, jit, rv0, rv_sp, bowd, buf_b, wrx_ceil, u2_min, u1_min, l_ho, l_cmp, ho0, ho_sp, rv_ms, extra_kw) in enumerate(test_b_cases):
        runs = [
            _run_real_packet_combined_stress(
                jitter_ms=jit,
                seed=20260600 + idx_b * 100 + k,
                rev_bloat_s=rv0 + (rv_sp * k / 9.0 if rv_sp > 0.0 else 0.0),
                base_owd_ms=bowd,
                buf_pkts=buf_b,
                loaded_ho=l_ho,
                loaded_comp=l_cmp,
                ho_s=ho0 + (ho_sp * k / 9.0 if ho_sp > 0.0 else 0.0),
                rev_bloat_ms=rv_ms,
                **extra_kw,
            )
            for k in range(10)
        ]
        no_ho_case = ho0 > 50.0
        leo_ok = sum(1 for r in runs if int(r["handover_resets"]) == 1)
        f_rst_runs = sum(1 for r in runs if int(r["false_cong_resets"]) > 0)
        f_rst_ev = sum(int(r["false_cong_resets"]) for r in runs)
        f_cp = 100.0 * clopper_pearson_upper_95(f_rst_runs, 10)
        if not no_ho_case:
            tot_tb_leo += leo_ok
            tot_tb_leo_elig += 10
        tot_tb_fr += f_rst_runs
        tot_tb_runs += 10
        p2p1 = sum(1 for r in runs if bool(r["p2_while_p1"]))
        p4el = sum(1 for r in runs if bool(r["p4_elig_while_p1"]))
        p4p1 = sum(1 for r in runs if bool(r["p4_elig_while_p1"]) and bool(r["p4_while_p1"]))
        min_q1 = min(float(r["max_q_phase1"]) for r in runs)
        u1 = float(np.mean([float(r["u1_pct"]) for r in runs]))
        u2 = float(np.mean([float(r["u2_pct"]) for r in runs]))
        w_sup_sum = sum(int(r["w_sup"]) for r in runs)
        w_emp_sum = sum(int(r["w_empty"]) for r in runs)
        w_all_sum = sum(int(r["w_all"]) for r in runs)
        sup_pct = 100.0 * w_sup_sum / max(1, w_emp_sum) if w_emp_sum > 0 else 100.0
        sig_m = float(np.mean([float(r["sig_med"]) for r in runs]))
        p1_str = "N/A(loaded)" if l_ho else (f"P2|P1=N/A(pre-P1), P4|P1={p4p1}/{p4el}" if (ho0 < 7.5 or no_ho_case) else f"P2|P1={p2p1}/10, P4|P1={p4p1}/{p4el}")
        sup_str = f"wire_sup={w_sup_sum}/{w_emp_sum} ({sup_pct:.1f}%, all={w_all_sum})" if w_emp_sum > 0 else f"wire_all={w_all_sum}(loaded)"
        leo_str = "N/A(noHO)" if no_ho_case else f"{leo_ok}/10"
        lb_str = f", rv={sum(int(r['revoke_count']) for r in runs)}/10" if "LeaseBound" in lbl else ""
        print(
            f"  Test B {lbl} (sig={sig_m:.3f}[{EXACT_5MED_SD*jit:.3f}]): "
            f"LEO={leo_str} (f_rst={f_rst_runs}/10[{f_rst_ev}ev], 1s95UB={f_cp:.2f}%, {p1_str}), "
            f"minQ1={min_q1:.0f}, u1={u1:.1f}%, u2={u2:.1f}%/{wrx_ceil:.1f}%, {sup_str}{lb_str}"
        )
        assert f_rst_runs == 0 and f_rst_ev == 0, f"Test B false reset on {lbl}: f_rst={f_rst_runs}/10"
        if "LeaseBound" in lbl:
            rv_lb = sum(int(r["revoke_count"]) for r in runs)
            assert rv_lb == 0, f"Test B S2-B5 lease-boundary preemption caused spurious revocation on {lbl}: rv={rv_lb}"
        if not no_ho_case:
            req_leo = 9 if jit >= 1.5 else 10
            assert leo_ok >= req_leo, f"Test B missed LEO on {lbl}: LEO={leo_ok}/10"
        if (not l_ho) and (not no_ho_case) and (ho0 >= 7.5):
            assert p2p1 == 10 and p4p1 == p4el
            if buf_b == 120:
                assert p4el >= 8 and min_q1 >= 100.0
            else:
                assert min_q1 >= 300.0
            assert w_emp_sum >= 800 and sup_pct >= 93.0
        elif l_ho and extra_kw.get("cap_mbps", 50.0) <= 50.0:
            assert min_q1 >= 0.8 * buf_b
        assert u1 >= u1_min and u2 >= u2_min
    ub_tb = 100.0 * clopper_pearson_upper_95(tot_tb_fr, tot_tb_runs)
    print(f"  => Test B Total ({tot_tb_runs} runs): LEO={tot_tb_leo}/{tot_tb_leo_elig}, f_rst={tot_tb_fr}/{tot_tb_runs} (1s 95% CP UB={ub_tb:.2f}%)")


if __name__ == "__main__":
    run_departure_conservation_audit()
    run_unified_fairness_and_bbr_audit()
    run_dynamic_combined_impairment_audit()
    print("\nALL A4 ROUND-16 PROTOTYPE ASSERTIONS PASSED!")
