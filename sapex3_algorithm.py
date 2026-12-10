# sapex3_algorithm.py
r"""
SAPEX-v3: Active-Causal Multipath Path Selection and Traffic Distribution in SCION.

Unifies four minimal, mathematically grounded end-host primitives requiring zero
router modifications, zero inter-host coordination, and zero reliance on SCMP:

  1. SCION Hypergraph Log-Det Curation:
     Represents each candidate path p by its incidence vector m_p over SCION
     non-bridge border interfaces E'(p), non-universal transit ASes A'(p), and
     empirically discovered opaque bottleneck factors. Maximizes the monotone
     submodular ridge-leverage / D-optimal objective
         F(A) = log det(lambda * I + sum_{p in A} phi(p) m_p m_p^T)
     via exact K x K Gram determinant enumeration for C(|P|-1, K-1) <= 256
     (lazy-greedy fallback for larger pools), penalizing both backup-to-backup
     and transit-AS collinearity.

  2. Unified Latency-Potential Water-Filling Control (Kirchhoff Delay Clamp V):
     Assigns each path a physical effective latency potential (in ms)
         e_p(t) = d_{0,p} + q_p(t) + z_p(t) + delta_0 * (r_p(t) / C_hat_p)
     using clock-skew-free relative forward OWD so asymmetric reverse-path
     queuing never corrupts q_p. Integrates per-path rate/window states strictly
     in each path's own RTT clock domain against a single scalar potential V(t):
       - Low load (V < d_{0,backup}): high-RTT detours clamp naturally to zero
         traffic (sparse keep-alive probes only), giving zero detour latency.
       - Overload / partial deployment: traffic spills smoothly once primary
         queuing meets the detour RTT gap while holding non-retreating parity
         on the primary against greedy CUBIC/BBR/single-path peers.
       - Open-loop CBR solves sum_p r_p(V*) = R exactly in O(K log K) per epoch;
         closed-loop CC drives V from congestion-controlled demand + deskewed
         arrival-horizon scheduling.

  3. On-Demand Causal Active Lock-In Bottleneck Tomography:
     Dormant at low load (0% overhead). When >= 2 active paths concurrently
     exhibit queuing/ECN/loss, superimposes zero-mean +/-eps_m host-secret
     column-permuted Walsh-Hadamard pacing chirps c_j[n] across L chips and
     cross-correlates transmit-aligned within-chip relative OWD slopes (and
     AQM ECN/loss rates) against both active codes and the L - |A| - 1 unused
     orthogonal codes (distribution-free in-band noise floor).
     Bidirectional significance estimates C_hat_{ij} ~ sum_{b in p_i cap p_j} mu_b^{-1}:
       - Independent synchronized congestion & uncongested bridges: E[C_hat_{ij}] = 0.
       - Avoidable inter-AS bottleneck: up-weights shared edges in M and re-curates.
       - Congested bridge or opaque intra-AS bottleneck: appends latent factor to M
         and engages non-transitive pairwise OLIA coupling weighted by rho_{ij}.

  4. Data-Plane-First Causal Failover & Optional Zero-Trust SCMP Audit:
     Primary failure detection uses causal data-plane silence (PTO watchdog),
     quarantining failing interfaces with jittered exponential backoff and
     canary-burst acceptance probes before restoration (works at 0% SCMP).
     Unauthenticated SCMP (if enabled) acts purely as a 1-RTT advisory trigger
     for a continuity audit probe, guarded by an anti-pinning spoof budget.
"""

import itertools
import math
import random
import sys
from collections import deque

from path_selection import PathSelectionAlgorithm


def _hadamard_matrix(n):
    """Return Sylvester Hadamard matrix of power-of-two order *n* as list[list[int]]."""
    if n == 1:
        return [[1]]
    half = _hadamard_matrix(n // 2)
    top = [row + row for row in half]
    bot = [row + [-x for x in row] for row in half]
    return top + bot


def _det_small_spd(mat):
    """Exact Cholesky log-determinant for a small K x K SPD matrix (pure Python, <1 us)."""
    k = len(mat)
    if k == 0:
        return 0.0
    if k == 1:
        return math.log(max(mat[0][0], 1e-12))
    if k == 2:
        d = mat[0][0] * mat[1][1] - mat[0][1] * mat[1][0]
        return math.log(max(d, 1e-12))
    if k == 3:
        a, b, c = mat[0]
        d, e, f = mat[1]
        g, h, i = mat[2]
        det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
        return math.log(max(det, 1e-12))
    # General K >= 4 Cholesky
    L = [[0.0] * k for _ in range(k)]
    log_det = 0.0
    for i in range(k):
        for j in range(i + 1):
            s = sum(L[i][m] * L[j][m] for m in range(j))
            if i == j:
                val = mat[i][i] - s
                if val <= 1e-12:
                    return -27.6
                L[i][j] = math.sqrt(val)
                log_det += 2.0 * math.log(L[i][j])
            else:
                L[i][j] = (mat[i][j] - s) / L[j][j]
    return log_det


class _PathTelemetry:
    """Strictly causal per-path telemetry with clock-skew-free relative OWD."""

    def __init__(self, base_owd_ms, min_win_ms=10000.0):
        self.base_owd_ms = max(float(base_owd_ms), 1.0)
        self.min_win_ms = float(min_win_ms)
        self.min_owd_ts_ms = -1e9
        self.ewma_owd_ms = self.base_owd_ms
        # Relative forward OWD (rx_time - tx_time): immune to clock offset & reverse queuing
        self.rel_owd_ms = None
        self.min_rel_owd_ms = None
        self.min_rel_owd_ts_ms = -1e9
        self.ewma_rtt_ms = 2.0 * self.base_owd_ms
        self.min_rtt_ms = 2.0 * self.base_owd_ms
        self.ewma_loss = 0.0
        self.ewma_ecn = 0.0
        self.last_update_ms = None
        self.last_ack_ms = -1e9
        self.last_loss_ms = -1e9
        self.last_ecn_ms = -1e9
        self.samples_total = 0
        # Windowed delivery rate estimator (Mbps)
        self._ack_win = deque()
        self._ack_bytes = 0
        self.est_cap_mbps = 40.0  # conservative initial conductance estimate
        # Transmit-time-aligned recent OWD & ECN samples for lock-in tomography
        # (sized for >= 2 s at 90 Mbps = ~15,000 packets so full L=16 epochs never truncate)
        self.tomo_samples = deque(maxlen=16000)  # (tx_ms, q_ms, ecn_or_loss_float)

    def update(
        self,
        now_ms,
        fwd_latency_ms,
        is_loss,
        packet_size=1500,
        ecn_marked=False,
        rtt_ms=None,
        rel_owd_ms=None,
        tx_time_ms=None,
    ):
        self.last_update_ms = now_ms
        self.samples_total += 1
        tx_t = (now_ms - self.ewma_rtt_ms) if tx_time_ms is None else float(tx_time_ms)

        if is_loss:
            self.ewma_loss = 0.90 * self.ewma_loss + 0.10 * 1.0
            self.last_loss_ms = now_ms
            q_cur = self.current_queue_ms(now_ms, decay_ms=0.0)
            self.tomo_samples.append((tx_t, q_cur, 1.0))
            return

        self.last_ack_ms = now_ms
        self.ewma_loss = 0.90 * self.ewma_loss
        ecn_v = 1.0 if ecn_marked else 0.0
        self.ewma_ecn = 0.90 * self.ewma_ecn + 0.10 * ecn_v
        if ecn_marked:
            self.last_ecn_ms = now_ms

        if rtt_ms is not None and rtt_ms > 0:
            r_v = float(rtt_ms)
            if self.samples_total == 1:
                self.ewma_rtt_ms = r_v
                self.min_rtt_ms = min(self.min_rtt_ms, r_v)
            else:
                self.ewma_rtt_ms = 0.8 * self.ewma_rtt_ms + 0.2 * r_v
                if r_v <= self.min_rtt_ms:
                    self.min_rtt_ms = r_v

        if rel_owd_ms is not None:
            v = float(rel_owd_ms)
            if self.min_rel_owd_ms is None:
                self.min_rel_owd_ms = v
                self.min_rel_owd_ts_ms = now_ms
                self.rel_owd_ms = v
            else:
                if v <= self.min_rel_owd_ms or (now_ms - self.min_rel_owd_ts_ms) > self.min_win_ms:
                    self.min_rel_owd_ms = v
                    self.min_rel_owd_ts_ms = now_ms
                self.rel_owd_ms = 0.8 * self.rel_owd_ms + 0.2 * v
            q_sample = max(0.0, v - self.min_rel_owd_ms)
        else:
            val = max(float(fwd_latency_ms), 1.0)
            if self.samples_total == 1:
                self.ewma_owd_ms = val
                self.base_owd_ms = min(self.base_owd_ms, val)
                self.min_owd_ts_ms = now_ms
            else:
                self.ewma_owd_ms = 0.8 * self.ewma_owd_ms + 0.2 * val
                if val <= self.base_owd_ms or (now_ms - self.min_owd_ts_ms) > self.min_win_ms:
                    self.base_owd_ms = val
                    self.min_owd_ts_ms = now_ms
            q_sample = max(0.0, val - self.base_owd_ms)

        self.tomo_samples.append((tx_t, q_sample, ecn_v))

        # Delivery rate estimate (Mbps) over 400 ms sliding ACK window
        self._ack_win.append((now_ms, packet_size))
        self._ack_bytes += packet_size
        cutoff = now_ms - 400.0
        while len(self._ack_win) > 1 and self._ack_win[0][0] < cutoff:
            _, ob = self._ack_win.popleft()
            self._ack_bytes -= ob
        if len(self._ack_win) >= 4:
            span = max(10.0, now_ms - self._ack_win[0][0])
            rate_mbps = (self._ack_bytes * 8.0) / (span * 1000.0)
            if rate_mbps > 0.5:
                self.est_cap_mbps = max(self.est_cap_mbps * 0.95, 0.7 * self.est_cap_mbps + 0.3 * rate_mbps)

    def current_queue_ms(self, now_ms, decay_ms=8000.0):
        if self.last_update_ms is None:
            return 0.0
        raw_q = (
            max(0.0, self.rel_owd_ms - self.min_rel_owd_ms)
            if (self.rel_owd_ms is not None and self.min_rel_owd_ms is not None)
            else max(0.0, self.ewma_owd_ms - self.base_owd_ms)
        )
        age = max(0.0, now_ms - self.last_update_ms)
        if decay_ms > 0 and age > 0:
            return raw_q * math.exp(-age / decay_ms)
        return raw_q

    def decayed_state(self, now_ms, decay_ms=8000.0):
        """Return (base_owd_ms, q_ms, loss, ecn)."""
        if self.last_update_ms is None:
            return self.base_owd_ms, 0.0, 0.0, 0.0
        age = max(0.0, now_ms - self.last_update_ms)
        dec = math.exp(-age / decay_ms) if (decay_ms > 0 and age > 0) else 1.0
        q_ms = self.current_queue_ms(now_ms, decay_ms=decay_ms)
        return self.base_owd_ms, q_ms, dec * self.ewma_loss, dec * self.ewma_ecn


class _LockInTomographer:
    """
    On-demand Causal Active Lock-In Bottleneck Tomographer.

    Superimposes zero-mean host-secret column-permuted Walsh-Hadamard pacing chirps
    c_j[n] in {-1, +1} across L chips whenever >= 2 active paths show elevated
    queuing/ECN/loss, then cross-correlates transmit-aligned within-chip queue
    slopes (and ECN/loss rates) against active and unused orthogonal codes.
    """

    def __init__(
        self,
        num_chips=16,
        mod_eps=0.15,
        z_thresh=1.85,
        coupling_ttl_ms=12000.0,
    ):
        # Ensure power-of-two chip length >= 8
        L = 8
        while L < int(num_chips):
            L *= 2
        self.L = L
        self.H = _hadamard_matrix(L)
        self.mod_eps = float(mod_eps)
        self.z_thresh = float(z_thresh)
        self.coupling_ttl_ms = float(coupling_ttl_ms)

        self.active = False
        self.epoch_start_ms = -1e9
        self.chip_ms = 100.0
        self.paths = []               # ordered active paths in current epoch
        self.codes = {}               # path_tuple -> list[int] of length L
        self.unused_codes = []        # list[list[int]] for in-band null distribution
        self._last_epoch_end_ms = -1e9

        # Coherent signed cross-epoch Stouffer Z-score buffers (sliding window up to 4 epochs)
        # Under the null (independent external congestion), signed z_{ij} has E[z]=0 so
        # random signs cancel; under a true shared bottleneck, positive z_{ij} accumulates ~ sqrt(E)!
        self.pair_z_hist = {}         # (p_i, p_j) -> deque[float] of signed per-epoch z-scores
        self.pair_coupling = {}       # frozenset({p_i, p_j}) -> (rho_ij, expiry_ms, c_hat_ij)
        self.avoidable_sbl = {}       # (r_out, r_in) -> expiry_ms
        self.sbl_ever_detected = set()
        self.coupled_ever_detected = set()
        self.first_detect_ms = {}     # key -> sim_ms
        # Diagnostics for ROC / confusion-matrix reporting
        self.last_z_matrix = {}       # (p_i, p_j) -> z_ij
        self.last_c_matrix = {}       # (p_i, p_j) -> C_hat_{ij}

    def maybe_start_epoch(self, now_ms, active_paths, metrics_map, congested_paths):
        """Start a new L-chip lock-in epoch if >= 2 paths are congested and idle."""
        if self.active:
            return
        if len(congested_paths) < 2 or len(active_paths) < 2:
            return
        # Small guard between epochs so previous chip ACKs finish draining
        if (now_ms - self._last_epoch_end_ms) < self.chip_ms:
            return

        # Choose chip width ~ 1.2x max path base RTT (clamped to [60, 120] ms) so
        # window-modulated steps settle cleanly within each chip (~1.5s for L=16).
        max_owd = max(
            (metrics_map[p].base_owd_ms for p in active_paths if p in metrics_map),
            default=40.0,
        )
        self.chip_ms = max(60.0, min(120.0, round(max_owd * 1.4)))
        self.epoch_start_ms = now_ms
        self.paths = list(active_paths[: self.L - 3])

        # Host-secret column permutation + random per-row sign flip:
        # strictly preserves exact zero mean and exact mutual orthogonality!
        perm = list(range(self.L))
        random.shuffle(perm)
        self.codes = {}
        for idx, pt in enumerate(self.paths):
            row = self.H[idx + 1]  # skip all-ones row 0
            sgn = random.choice((-1, 1))
            self.codes[pt] = [sgn * row[perm[n]] for n in range(self.L)]
        self.unused_codes = []
        for r_idx in range(len(self.paths) + 1, self.L):
            row = self.H[r_idx]
            self.unused_codes.append([row[perm[n]] for n in range(self.L)])
        self.active = True

    def get_mod_factor(self, path_tuple, now_ms):
        """Return instantaneous multiplicative pacing modulation 1 + eps * c_p[n]."""
        if not self.active or path_tuple not in self.codes:
            return 1.0
        elapsed = now_ms - self.epoch_start_ms
        if elapsed < 0.0:
            return 1.0
        chip_idx = int(elapsed // self.chip_ms)
        if chip_idx >= self.L:
            return 1.0
        return 1.0 + self.mod_eps * self.codes[path_tuple][chip_idx]

    @staticmethod
    def _linear_detrend(vec):
        """Remove mean and linear slope across n = 0..L-1 (isolates chip oscillations from slow drift)."""
        L = len(vec)
        if L < 3:
            return list(vec)
        mx = 0.5 * (L - 1)
        my = sum(vec) / L
        num = sum((n - mx) * (vec[n] - my) for n in range(L))
        den = sum((n - mx) ** 2 for n in range(L))
        slope = (num / den) if den > 1e-12 else 0.0
        return [vec[n] - (my + slope * (n - mx)) for n in range(L)]

    def _extract_chip_signal(self, samples, t0, chip_ms, L, lag_ms=0.0, is_cc=True):
        """
        Extract transmit-time-aligned per-chip observables over n = 0..L-1:
          - Window-modulated CC (is_cc=True): linearly detrended chip-mean relative OWD
            q_bar[n] (since queue level q = (sum W_k - BDP)/C steps directly with W_j[n]).
          - Rate-modulated CBR (is_cc=False): within-chip queue slope delta_q[n]
            (since dq/dt = (sum r_k - C)/C integrates rate modulation r_j[n]).
          - Plus chip-mean ECN/loss rate e_bar[n] for shallow-AQM regimes.
        """
        first_half = [[] for _ in range(L)]
        second_half = [[] for _ in range(L)]
        all_q = [[] for _ in range(L)]
        ecn_bins = [[] for _ in range(L)]
        t_end = t0 + L * chip_ms
        for tx_ms, q_ms, ev in samples:
            t_adj = tx_ms - lag_ms
            if t_adj < t0 or t_adj >= t_end:
                continue
            rel = t_adj - t0
            n = int(rel // chip_ms)
            if 0 <= n < L:
                pos_in_chip = rel - n * chip_ms
                if pos_in_chip < 0.5 * chip_ms:
                    first_half[n].append(q_ms)
                else:
                    second_half[n].append(q_ms)
                all_q[n].append(q_ms)
                ecn_bins[n].append(ev)

        dq = []
        de = []
        valid_q = 0
        valid_e = 0
        for n in range(L):
            if is_cc:
                # Use second-half settled chip mean when available (after ~0.5 chip settling time)
                vals = second_half[n] if second_half[n] else all_q[n]
                if vals:
                    dq.append(sum(vals) / len(vals))
                    valid_q += 1
                else:
                    dq.append(dq[-1] if dq else 0.0)
            else:
                if first_half[n] and second_half[n]:
                    dq.append((sum(second_half[n]) / len(second_half[n])) - (sum(first_half[n]) / len(first_half[n])))
                    valid_q += 1
                else:
                    dq.append(0.0)
            if ecn_bins[n]:
                de.append(sum(ecn_bins[n]) / len(ecn_bins[n]))
                valid_e += 1
            else:
                de.append(0.0)

        if valid_q > 0:
            dq = self._linear_detrend(dq)
        if valid_e > 0:
            de = self._linear_detrend(de)
        return dq, de, valid_q, valid_e

    def maybe_finish_epoch(
        self, now_ms, metrics_map, edge_map, bridges, get_inter_as_links, is_cc=True
    ):
        """
        Once the L chips plus 1-RTT drain complete, correlate returned OWD levels/slopes
        and ECN/loss signals against active and unused orthogonal codes.
        """
        if not self.active:
            return
        max_rtt = max(
            (metrics_map[p].ewma_rtt_ms for p in self.paths if p in metrics_map),
            default=120.0,
        )
        epoch_end = self.epoch_start_ms + self.L * self.chip_ms
        if now_ms < epoch_end + min(max_rtt * 1.1, 250.0):
            return

        L = self.L
        t0 = self.epoch_start_ms
        chip_ms = self.chip_ms
        # Search bounded forward-delay skew lags identically for active & unused codes
        lags = (-0.35 * chip_ms, 0.0, 0.35 * chip_ms)

        sig_q = {}
        sig_e = {}
        has_q = {}
        has_e = {}
        for pi in self.paths:
            m = metrics_map.get(pi)
            if m is None or len(m.tomo_samples) < L:
                continue
            samples = list(m.tomo_samples)
            sig_q[pi] = {}
            sig_e[pi] = {}
            vq_max = 0
            ve_max = 0
            for lg in lags:
                dq, de, vq, ve = self._extract_chip_signal(
                    samples, t0, chip_ms, L, lag_ms=lg, is_cc=is_cc
                )
                sig_q[pi][lg] = dq
                sig_e[pi][lg] = de
                vq_max = max(vq_max, vq)
                ve_max = max(ve_max, ve)
            has_q[pi] = vq_max >= max(6, L // 2)
            has_e[pi] = ve_max >= max(6, L // 2) and any(
                abs(x) > 1e-4 for x in sig_e[pi][0.0]
            )

        def _corr_signed(sig_by_lag, code):
            # Signed matched-filter correlation at 0-lag (primary) or peak-magnitude skew lag
            best_mag = -1.0
            best_signed = 0.0
            for lg, vec in sig_by_lag.items():
                val = sum(vec[n] * code[n] for n in range(L)) / L
                if abs(val) > best_mag:
                    best_mag = abs(val)
                    best_signed = val
            return best_signed

        def _corr_abs_max_lag(sig_by_lag, code):
            best_abs = 0.0
            for lg, vec in sig_by_lag.items():
                val = abs(sum(vec[n] * code[n] for n in range(L)) / L)
                if val > best_abs:
                    best_abs = val
            return best_abs

        # Per-path null standard error from the L - |A| - 1 unused orthogonal codes
        sigma_q = {}
        sigma_e = {}
        for pi in self.paths:
            if pi in sig_q and has_q.get(pi):
                nulls = [_corr_abs_max_lag(sig_q[pi], u) for u in self.unused_codes]
                rms = math.sqrt(sum(v * v for v in nulls) / max(1, len(nulls))) if nulls else 0.5
                sigma_q[pi] = max(rms, 0.20)
            if pi in sig_e and has_e.get(pi):
                nulls = [_corr_abs_max_lag(sig_e[pi], u) for u in self.unused_codes]
                rms = math.sqrt(sum(v * v for v in nulls) / max(1, len(nulls))) if nulls else 0.01
                sigma_e[pi] = max(rms, 0.005)

        # Estimate SIGNED directional z-scores and inverse-capacity coupling C_hat_{ij}
        z_dir = {}
        c_dir = {}
        for pi in self.paths:
            for pj in self.paths:
                code_j = self.codes[pj]
                zq = 0.0
                ze = 0.0
                c_hat = 0.0
                if pi in sigma_q:
                    t_ij = _corr_signed(sig_q[pi], code_j)
                    zq = t_ij / sigma_q[pi]
                    r_j = max(metrics_map[pj].est_cap_mbps, 1.0)
                    denom = (
                        max(self.mod_eps * r_j * metrics_map[pj].ewma_rtt_ms, 1e-6)
                        if is_cc
                        else max(0.5 * self.mod_eps * r_j * chip_ms, 1e-6)
                    )
                    c_hat = max(0.0, t_ij / denom)
                if pi in sigma_e:
                    te_ij = _corr_signed(sig_e[pi], code_j)
                    ze = te_ij / sigma_e[pi]
                # Pick dominant signed channel (preserving symmetry around 0 under null!)
                z_val = zq if abs(zq) >= abs(ze) else ze
                z_dir[(pi, pj)] = z_val
                c_dir[(pi, pj)] = c_hat
                self.last_z_matrix[(pi, pj)] = z_val
                self.last_c_matrix[(pi, pj)] = c_hat

        # Evaluate unordered pairs (pi, pj) with coherent cross-epoch Stouffer Z-accumulation
        for idx_i in range(len(self.paths)):
            pi = self.paths[idx_i]
            for idx_j in range(idx_i + 1, len(self.paths)):
                pj = self.paths[idx_j]
                z_ij = z_dir.get((pi, pj), 0.0)
                z_ji = z_dir.get((pj, pi), 0.0)

                h_ij = self.pair_z_hist.setdefault((pi, pj), deque(maxlen=4))
                h_ji = self.pair_z_hist.setdefault((pj, pi), deque(maxlen=4))
                h_ij.append(z_ij)
                h_ji.append(z_ji)

                # Stouffer coherent meta-Z per direction: sum(z_e) / sqrt(E)
                n_ep = len(h_ij)
                z_meta_ij = sum(h_ij) / math.sqrt(n_ep)
                z_meta_ji = sum(h_ji) / math.sqrt(n_ep)
                z_bi_now = min(z_ij, z_ji)
                z_bi_meta = min(z_meta_ij, z_meta_ji)
                z_joint_meta = (z_meta_ij + z_meta_ji) / math.sqrt(2.0)

                # Confirm bidirectional causal coupling:
                #   Single-epoch strong hit OR multi-epoch coherent Stouffer confirmation
                #   (both directions strictly positive so external/asymmetric noise cancels!)
                detected = (
                    (z_bi_now >= self.z_thresh)
                    or (z_bi_meta >= self.z_thresh)
                    or (n_ep >= 2 and z_bi_meta >= 0.72 * self.z_thresh and z_joint_meta >= 1.55 * self.z_thresh)
                )
                if detected:
                    pair_key = frozenset((pi, pj))
                    c_ij = max(c_dir.get((pi, pj), 0.0), 0.0)
                    c_ji = max(c_dir.get((pj, pi), 0.0), 0.0)
                    c_geom = math.sqrt(max(0.0, c_ij * c_ji))
                    rho = 1.0

                    ei = edge_map.get(pi, set(get_inter_as_links(list(pi))))
                    ej = edge_map.get(pj, set(get_inter_as_links(list(pj))))
                    avoidable = (ei & ej) - bridges
                    if avoidable:
                        for edge in avoidable:
                            self.avoidable_sbl[edge] = now_ms + self.coupling_ttl_ms
                            if edge not in self.sbl_ever_detected:
                                self.sbl_ever_detected.add(edge)
                                self.first_detect_ms[edge] = now_ms
                    else:
                        self.pair_coupling[pair_key] = (rho, now_ms + self.coupling_ttl_ms, c_geom)
                        if pair_key not in self.coupled_ever_detected:
                            self.coupled_ever_detected.add(pair_key)
                            self.first_detect_ms[pair_key] = now_ms

        self.active = False
        self._last_epoch_end_ms = now_ms

    def active_avoidable_sbl(self, now_ms):
        expired = [k for k, exp in self.avoidable_sbl.items() if now_ms >= exp]
        for k in expired:
            del self.avoidable_sbl[k]
        return set(self.avoidable_sbl.keys())

    def active_pair_couplings(self, now_ms):
        expired = [k for k, (_, exp, _) in self.pair_coupling.items() if now_ms >= exp]
        for k in expired:
            del self.pair_coupling[k]
        return {k: v[0] for k, v in self.pair_coupling.items()}


class _InterfaceHealthState:
    """
    Data-plane-first 4-state interface health tracker:
      HEALTHY -> SUSPECT -> QUARANTINED -> PROBING -> HEALTHY
    Zero reliance on SCMP; optional unauthenticated SCMP is strictly audited
    and protected by an anti-pinning spoof budget.
    """

    def __init__(self):
        self.state = "HEALTHY"
        self.quarantine_until_ms = 0.0
        self.flap_count = 0
        self.last_fail_ms = -1e9
        self.canary_successes = 0
        self.pending_audit_nonce = None
        self.spoof_strikes = 0
        self.spoof_cooldown_until_ms = 0.0


class _Sapex3HostState:
    """Per-host decentralized state."""

    def __init__(self, num_chips=8, mod_eps=0.08, z_thresh=2.2, coupling_ttl_ms=12000.0):
        self.metrics = {}                # path_tuple -> _PathTelemetry
        self.tomo = _LockInTomographer(
            num_chips=num_chips,
            mod_eps=mod_eps,
            z_thresh=z_thresh,
            coupling_ttl_ms=coupling_ttl_ms,
        )
        self.if_health = {}              # frozenset({a, b}) -> _InterfaceHealthState
        self.path_quarantine = {}        # path_tuple -> (until_ms, flap_count, last_fail_ms)
        self.flow_states = {}            # flow_key -> _Sapex3FlowState
        self.spoofs_rejected = 0
        self.causal_quarantines = 0


class _Sapex3FlowState:
    def __init__(self):
        self.active_set = []
        self.weights = {}                # path_tuple -> weight in Delta(A)
        self.rates_mbps = {}             # path_tuple -> virtual rate for water-filling
        self.last_curation_ms = -1e9
        self.last_update_ms = -1e9
        self.potential_v_ms = 0.0        # scalar Kirchhoff latency potential V(t)
        self.sticky_path = None


class Sapex3Algorithm(PathSelectionAlgorithm):
    """
    SAPEX-v3: Unified Latency-Potential Water-Filling + Log-Det Curation +
    Causal Active Lock-In Tomography + Data-Plane-First Failover.
    """

    def __init__(
        self,
        topology,
        use_beaconing=True,
        active_set_size_k=3,
        t_round_ms=250,                  # responsive fast tick (normalized by per-path RTT)
        curation_interval_ms=5000.0,
        # Minimal physical parameters (only 5 core controller constants!)
        kappa=0.22,                      # dimensionless RTT-clocked water-filling gain (Theorem 1)
        b_slew=0.22,                     # per-epoch TV slew cap (Theorem 1 Part 1)
        w_q=3.5,                         # queueing-to-propagation impedance ratio (spills before 1-BDP drop!)
        delta0_ms=1.0,                   # series regularizer for equal-RTT tie-breaking (ms)
        loss_ref=0.02,                   # TCP/AQM reference loss rate for virtual impedance z_p
        ecn_ref=0.05,                    # AQM ECN reference rate
        probe_floor=0.003,               # sparse keep-alive floor on clamped CBR backups
        logdet_lambda=0.25,              # ridge regularization for log-det hypergraph curation
        as_weight=0.5,                   # transit-AS shared-risk weight in hypergraph M
        # Lock-in tomography parameters
        tomo_chips=16,
        tomo_eps=0.15,
        tomo_z_thresh=1.85,
        # Failover & scheduling parameters
        base_quarantine_ms=5000.0,
        canary_required=3,
        scheduler_mode="deskew",         # 'deskew', 'min_rtt', 'blest', 'ecf'
        enable_logdet_curation=True,
        enable_lockin_tomography=True,
        enable_scmp_advisory=False,      # OFF by default: zero reliance on unauthenticated SCMP!
        enable_waterfilling_gate=True,
        cc_mode="aimd",                  # 'aimd' (with selective non-transitive OLIA on coupled pairs)
        single_path_mode=False,
        v_max_ms=None,                   # optional application latency SLO clamp (ms)
    ):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)

        self.K = int(active_set_size_k)
        self.T_round = int(t_round_ms)
        self.curation_interval_ms = float(curation_interval_ms)
        self.kappa = float(kappa)
        self.b_slew = float(b_slew)
        self.w_q = float(w_q)
        self.delta0_ms = float(delta0_ms)
        self.loss_ref = float(loss_ref)
        self.ecn_ref = float(ecn_ref)
        self.probe_floor = float(probe_floor)
        self.logdet_lambda = float(logdet_lambda)
        self.as_weight = float(as_weight)
        self.tomo_chips = int(tomo_chips)
        self.tomo_eps = float(tomo_eps)
        self.tomo_z_thresh = float(tomo_z_thresh)
        self.base_quarantine_ms = float(base_quarantine_ms)
        self.canary_required = int(canary_required)
        self.scheduler_mode = str(scheduler_mode)

        self.enable_logdet_curation = bool(enable_logdet_curation)
        self.enable_lockin_tomography = bool(enable_lockin_tomography)
        self.enable_scmp_advisory = bool(enable_scmp_advisory)
        self.enable_scmp_interface_invalidation = bool(enable_scmp_advisory)
        self.enable_waterfilling_gate = bool(enable_waterfilling_gate)
        self.cc_mode = str(cc_mode)
        self.single_path_mode = bool(single_path_mode)
        self.v_max_ms = float(v_max_ms) if v_max_ms is not None else None

        self.epoch_desync_fraction = 0.20
        self.cbr_burst_packets = 80      # tighter burst for lower reorder depth while preserving balance
        self._host_states = {}
        self._last_suppressed_paths = {}
        self._audit_index = {}           # (host_id, nonce) -> edge_key
        self.record_weight_history = False
        self.weight_history = []

    def _now_ms(self):
        if self.env is not None:
            return self.env.now
        if self.topology is not None and getattr(self.topology, "env", None) is not None:
            return self.topology.env.now
        return 0.0

    def _host_state(self, host_id):
        if host_id not in self._host_states:
            self._host_states[host_id] = _Sapex3HostState(
                num_chips=self.tomo_chips,
                mod_eps=self.tomo_eps,
                z_thresh=self.tomo_z_thresh,
            )
        return self._host_states[host_id]

    def _flow_state(self, host_state, flow_key):
        if flow_key not in host_state.flow_states:
            host_state.flow_states[flow_key] = _Sapex3FlowState()
        return host_state.flow_states[flow_key]

    def _metric(self, host_state, path_tuple):
        if path_tuple not in host_state.metrics:
            base = self.topology_path_latency(list(path_tuple)) + 2.0
            host_state.metrics[path_tuple] = _PathTelemetry(base)
        return host_state.metrics[path_tuple]

    def _get_transit_ases(self, router_path):
        ases = []
        seen = set()
        for r in router_path:
            a = self.extract_as_from_router_id(r)
            if a not in seen:
                seen.add(a)
                ases.append(a)
        # Strip source and destination ASes (universal across all paths)
        return set(ases[1:-1]) if len(ases) > 2 else set()

    def estimate_host_state_bytes(self):
        def _deep_size(obj, seen):
            oid = id(obj)
            if oid in seen:
                return 0
            seen.add(oid)
            sz = sys.getsizeof(obj)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    sz += _deep_size(k, seen) + _deep_size(v, seen)
            elif isinstance(obj, (list, tuple, set, frozenset, deque)):
                for item in obj:
                    sz += _deep_size(item, seen)
            elif hasattr(obj, "__dict__"):
                sz += _deep_size(obj.__dict__, seen)
            return sz
        return [_deep_size(hs, set()) for hs in self._host_states.values()]

    # ------------------------------------------------------------------
    # Pillar 4: Data-Plane-First Causal Failover & Optional Zero-Trust SCMP
    # ------------------------------------------------------------------

    def _if_state(self, host_state, edge_key):
        if edge_key not in host_state.if_health:
            host_state.if_health[edge_key] = _InterfaceHealthState()
        return host_state.if_health[edge_key]

    def _is_path_quarantined(self, host_state, path_tuple, now_ms):
        # Check path-level quarantine
        pq = host_state.path_quarantine.get(path_tuple)
        if pq is not None and now_ms < pq[0]:
            return True
        # Check interface-level health
        for a, b in zip(path_tuple, path_tuple[1:]):
            ek = frozenset((a, b))
            st = host_state.if_health.get(ek)
            if st is None:
                continue
            if st.state == "SUSPECT":
                return True
            if st.state == "QUARANTINED":
                if now_ms < st.quarantine_until_ms:
                    return True
                # Quarantine expired -> transition to PROBING (canary required)
                st.state = "PROBING"
                st.canary_successes = 0
        return False

    def _quarantine_edge(self, host_state, edge_key, now_ms):
        st = self._if_state(host_state, edge_key)
        if st.state == "QUARANTINED" and now_ms < st.quarantine_until_ms:
            return
        if (now_ms - st.last_fail_ms) <= 60000.0:
            st.flap_count = min(st.flap_count + 1, 5)
        else:
            st.flap_count = 1
        st.last_fail_ms = now_ms
        jitter = random.uniform(0.75, 1.25)
        hold_ms = min(60000.0, self.base_quarantine_ms * (2 ** (st.flap_count - 1))) * jitter
        st.quarantine_until_ms = now_ms + hold_ms
        st.state = "QUARANTINED"
        st.canary_successes = 0
        host_state.causal_quarantines += 1

    def on_path_silence(self, host_id, path_tuple, now_ms, app_instance=None):
        """
        Primary data-plane causal failure handler (requires ZERO SCMP).
        Called when a path suffers sustained causal PTO silence while traffic is active.
        Quarantines interfaces unique to the failing path (relative to currently ACKed
        healthy paths), or the path itself if all edges are shared.
        """
        h_state = self._host_state(host_id)
        p_tuple = tuple(path_tuple)
        # Identify edges NOT traversed by recently-ACKed healthy active paths
        healthy_edges = set()
        for pt, m in h_state.metrics.items():
            if pt != p_tuple and (now_ms - m.last_ack_ms) <= 1000.0:
                for a, b in zip(pt, pt[1:]):
                    healthy_edges.add(frozenset((a, b)))

        inter_edges = [frozenset((a, b)) for a, b in self.get_inter_as_links(list(p_tuple))]
        suspect_edges = [ek for ek in inter_edges if ek not in healthy_edges]

        if suspect_edges:
            for ek in suspect_edges:
                self._quarantine_edge(h_state, ek, now_ms)
        else:
            prev = h_state.path_quarantine.get(p_tuple)
            fc = (prev[1] + 1) if (prev and (now_ms - prev[2]) <= 60000.0) else 1
            hold = min(60000.0, self.base_quarantine_ms * (2 ** (fc - 1))) * random.uniform(0.75, 1.25)
            h_state.path_quarantine[p_tuple] = (now_ms + hold, fc, now_ms)
            h_state.causal_quarantines += 1

        # Immediately strip the dead path from all flow states on this host
        for f_state in h_state.flow_states.values():
            if p_tuple in f_state.active_set:
                f_state.active_set.remove(p_tuple)
            f_state.weights.pop(p_tuple, None)
            f_state.rates_mbps.pop(p_tuple, None)
            if f_state.weights:
                tot = sum(f_state.weights.values())
                if tot > 0:
                    f_state.weights = {k: v / tot for k, v in f_state.weights.items()}

    def on_scmp_advisory(self, host_id, a, b, now_ms, app_instance=None):
        """
        Optional zero-trust SCMP ExternalInterfaceDown handler.
        Never blindly quarantines an interface:
          1. If the interface already caught a recent spoof (anti-pinning budget),
             ignore preemptive diversion and only run a passive audit probe.
          2. Otherwise mark SUSPECT, shift traffic to a warm disjoint backup,
             and dispatch one continuity audit probe to verify the outage causally.
        Returns True if the application should immediately refresh selection.
        """
        if not self.enable_scmp_advisory:
            return False
        h_state = self._host_state(host_id)
        ek = frozenset((a, b))
        st = self._if_state(h_state, ek)

        if st.state == "QUARANTINED" and now_ms < st.quarantine_until_ms:
            return False

        # Find an active path traversing (a, b) to audit
        audit_path = None
        if app_instance is not None:
            for pt in getattr(app_instance, "active_weights", {}):
                if any(frozenset(pair) == ek for pair in zip(pt, pt[1:])):
                    audit_path = list(pt)
                    break

        # Anti-pinning spoof guard: if already caught spoofing recently, do NOT divert traffic!
        if st.spoof_strikes >= 1 and now_ms < st.spoof_cooldown_until_ms:
            if audit_path is not None and app_instance is not None and st.pending_audit_nonce is None:
                nonce = app_instance.send_audit_packet(audit_path)
                st.pending_audit_nonce = nonce
                self._audit_index[(host_id, nonce)] = ek
            return False

        # First-time untrusted advisory: mark SUSPECT for 1 RTT and dispatch continuity audit
        if st.state == "HEALTHY":
            st.state = "SUSPECT"
            if audit_path is not None and app_instance is not None:
                nonce = app_instance.send_audit_packet(audit_path)
                st.pending_audit_nonce = nonce
                self._audit_index[(host_id, nonce)] = ek
            return True
        return False

    def on_audit_ack(self, host_id, path_tuple, nonce, now_ms, rtt_ms):
        """Continuity audit returned cleanly -> SCMP was spoofed (or link recovered)!"""
        ek = self._audit_index.pop((host_id, nonce), None)
        if ek is None:
            return
        h_state = self._host_state(host_id)
        st = self._if_state(h_state, ek)
        st.pending_audit_nonce = None
        if st.state == "SUSPECT":
            # Spoofed unauthenticated SCMP detected! Restore immediately & arm anti-pinning guard.
            st.state = "HEALTHY"
            st.spoof_strikes += 1
            st.spoof_cooldown_until_ms = now_ms + 60000.0
            h_state.spoofs_rejected += 1
        elif st.state == "PROBING":
            st.canary_successes += 1
            if st.canary_successes >= self.canary_required:
                st.state = "HEALTHY"
                st.canary_successes = 0

    def on_audit_timeout(self, host_id, path_tuple, nonce, now_ms):
        """Continuity audit timed out -> causal outage confirmed -> QUARANTINED!"""
        ek = self._audit_index.pop((host_id, nonce), None)
        if ek is None:
            return
        h_state = self._host_state(host_id)
        st = self._if_state(h_state, ek)
        st.pending_audit_nonce = None
        self._quarantine_edge(h_state, ek, now_ms)

    def on_causal_ack_hook(self, host_id, path_tuple, now_ms, app_instance=None):
        """Advance PROBING canary counters upon verified data-plane ACK delivery."""
        h_state = self._host_state(host_id)
        if not h_state.if_health:
            return
        for a, b in zip(path_tuple, path_tuple[1:]):
            st = h_state.if_health.get(frozenset((a, b)))
            if st is not None and st.state == "PROBING":
                st.canary_successes += 1
                if st.canary_successes >= self.canary_required:
                    st.state = "HEALTHY"
                    st.canary_successes = 0

    # ------------------------------------------------------------------
    # Causal Telemetry & Lock-In Modulation Hooks
    # ------------------------------------------------------------------

    def update_path_feedback(
        self,
        router_path,
        latency_sample,
        is_loss,
        packet_size=1500,
        host=None,
        ecn_marked=False,
        rtt_ms=None,
        rel_owd_ms=None,
        tx_time_ms=None,
        rx_time_ms=None,
    ):
        if not router_path:
            return
        host_id = host if host is not None else self.extract_as_from_router_id(router_path[0])
        h_state = self._host_state(host_id)
        p_tuple = tuple(router_path)
        now = self._now_ms()
        m = self._metric(h_state, p_tuple)
        m.update(
            now,
            latency_sample,
            is_loss,
            packet_size=packet_size,
            ecn_marked=ecn_marked,
            rtt_ms=rtt_ms,
            rel_owd_ms=rel_owd_ms,
            tx_time_ms=tx_time_ms,
        )

    def get_pacing_mod_factor(self, host_id, path_tuple, now_ms):
        if not self.enable_lockin_tomography:
            return 1.0
        h_state = self._host_states.get(host_id)
        if h_state is None:
            return 1.0
        return h_state.tomo.get_mod_factor(path_tuple, now_ms)

    def get_coupling_weights(self, path_tuple, active_subflows, app_instance=None):
        """Return non-transitive pairwise coupling weights {peer_path: rho_ij}."""
        if not self.enable_lockin_tomography:
            return None
        if app_instance is None or getattr(app_instance, "source", None) is None:
            return None
        host_id = app_instance.source.node_id
        h_state = self._host_states.get(host_id)
        if h_state is None:
            return None
        now = self._now_ms()
        active_pairs = h_state.tomo.active_pair_couplings(now)
        if not active_pairs:
            return None
        weights = {}
        for pair_key, rho in active_pairs.items():
            if path_tuple in pair_key:
                for other in pair_key:
                    if other != path_tuple:
                        weights[other] = max(weights.get(other, 0.0), rho)
        return weights if weights else None

    # ------------------------------------------------------------------
    # Pillar 2: Physical Effective Latency Potential e_p(t) (in ms)
    # ------------------------------------------------------------------

    def _host_clk_offset(self, host_state, paths):
        """Estimate shared endpoint clock offset (rx_clk - tx_clk) for unmeasured paths."""
        offsets = []
        for p in paths:
            m = host_state.metrics.get(p)
            if m is not None and m.min_rel_owd_ms is not None:
                offsets.append(m.min_rel_owd_ms - m.base_owd_ms)
        return min(offsets) if offsets else 0.0

    def _effective_potential_ms(
        self, host_state, path_tuple, min_base_owd, sbl_set, rate_mbps, now_ms, clk_offset=0.0
    ):
        """
        Compute clock-offset-invariant physical effective latency potential (ms):
            e_p(t) = d_hat_rel(p, t) + z_p(t) + delta_0 * (r_p / C_hat_p) + sb_penalty
        Because all paths between a host pair share the identical endpoint clock
        offset Delta_clk, Delta_clk shifts V*(t) identically and cancels strictly
        from V*(t) - e_p(t)—working even when a flow joins an already-full queue!
        """
        m = self._metric(host_state, path_tuple)
        d0, q_raw, loss, ecn = m.decayed_state(now_ms, decay_ms=8000.0)
        if m.rel_owd_ms is not None and m.last_update_ms is not None:
            age = max(0.0, now_ms - m.last_update_ms)
            dec = math.exp(-age / 8000.0) if age > 0 else 1.0
            # Clock-offset-invariant pure forward queuing delay (works even on late flow arrival!)
            q_ms = max(0.0, dec * (m.rel_owd_ms - (d0 + clk_offset)))
        else:
            q_ms = q_raw

        # Self-calibrating virtual loss/ECN delay impedance scaled by baseline RTT scale
        scale_ms = max(min_base_owd, 20.0)
        z_loss = scale_ms * min(max(0.0, loss - 0.001) / self.loss_ref, 6.0)
        z_ecn = 0.6 * scale_ms * min(ecn / self.ecn_ref, 4.0)
        z_p = z_loss + z_ecn

        # Series tie-breaking regularizer proportional to r_p / C_hat_p
        reg_ms = self.delta0_ms * (max(0.0, rate_mbps) / max(m.est_cap_mbps, 5.0))

        # Avoidable causally confirmed inter-AS bottleneck penalty
        sb_ms = 0.0
        if sbl_set:
            ep = set(self.get_inter_as_links(list(path_tuple)))
            if ep & sbl_set:
                sb_ms = 2.0 * scale_ms * (len(ep & sbl_set) / max(len(ep), 1))

        # Effective latency potential (ms): w_q > 1 ensures overflow onto longer-RTT
        # detours begins cleanly before 1-BDP drop-tail buffer exhaustion while keeping
        # low-load (q_ms = 0) traffic 100% on the shortest trunk!
        return d0 + self.w_q * q_ms + z_p + reg_ms + sb_ms

    @staticmethod
    def _waterfill_step(rates, potentials, conductances, target_rate, floor_rates):
        """
        Exact O(K log K) closed-form solution of the Kirchhoff water-filling step:
            r_p^{new}(V) = max(r_{min,p}, r_p + g_p * (V - e_p))
        finding the unique scalar potential V* such that sum_p r_p^{new}(V*) = target_rate.
        """
        paths = list(rates.keys())
        if len(paths) == 1:
            p0 = paths[0]
            return {p0: target_rate}, potentials[p0]

        # Breakpoint V_p where path p hits its floor r_{min,p}:
        # r_p + g_p * (V_p - e_p) = r_{min,p}  =>  V_p = e_p + (r_{min,p} - r_p) / g_p
        bps = []
        for p in paths:
            g = max(conductances[p], 1e-6)
            vp = potentials[p] + (floor_rates[p] - rates[p]) / g
            bps.append((vp, p))
        bps.sort(key=lambda x: x[0])

        # Sweep V upward across breakpoints to locate exact active set {p : V* >= V_p}
        floor_sum = sum(floor_rates.values())
        if target_rate <= floor_sum + 1e-9:
            return dict(floor_rates), bps[0][0]

        sum_g = 0.0
        sum_ge_minus_r = 0.0  # sum_{active} (g_p * e_p - r_p)
        rem_floor = floor_sum
        v_star = bps[-1][0]

        for idx, (vp, p) in enumerate(bps):
            g = max(conductances[p], 1e-6)
            sum_g += g
            sum_ge_minus_r += g * potentials[p] - rates[p]
            rem_floor -= floor_rates[p]
            # Candidate V assuming paths bps[0..idx] are active and bps[idx+1..] are clamped
            v_cand = (target_rate - rem_floor + sum_ge_minus_r) / sum_g
            next_vp = bps[idx + 1][0] if idx + 1 < len(bps) else float("inf")
            if v_cand <= next_vp + 1e-12:
                v_star = max(v_cand, vp)
                break

        new_rates = {}
        for p in paths:
            g = max(conductances[p], 1e-6)
            r_new = max(floor_rates[p], rates[p] + g * (v_star - potentials[p]))
            new_rates[p] = r_new
        # Exact normalization guard against floating-point rounding
        tot = sum(new_rates.values())
        if tot > 0:
            scale = target_rate / tot
            new_rates = {p: r * scale for p, r in new_rates.items()}
        return new_rates, v_star

    # ------------------------------------------------------------------
    # Pillar 1: SCION Hypergraph Log-Det Curation
    # ------------------------------------------------------------------

    def _curate_logdet(
        self, host_state, candidates, min_base_owd, sbl_set, coupled_pairs, now_ms,
        anchor_hint=None, keep_existing=False, existing_active=None,
    ):
        cand_tuples = [tuple(p) for p in candidates]
        if len(cand_tuples) <= self.K:
            return sorted(
                cand_tuples,
                key=lambda p: self._effective_potential_ms(host_state, p, min_base_owd, sbl_set, 0.0, now_ms),
            )

        if not self.enable_logdet_curation:
            return sorted(cand_tuples, key=lambda p: self._metric(host_state, p).base_owd_ms)[: self.K]

        if (
            keep_existing
            and existing_active
            and len(existing_active) == self.K
            and all(p in cand_tuples for p in existing_active)
        ):
            return list(existing_active)

        # Anchor on lowest current effective potential (sticky if healthy)
        if anchor_hint is not None and anchor_hint in cand_tuples:
            first = anchor_hint
        else:
            first = min(
                cand_tuples,
                key=lambda p: self._effective_potential_ms(host_state, p, min_base_owd, sbl_set, 0.0, now_ms),
            )
        remaining = [p for p in cand_tuples if p != first]
        k_backups = min(self.K - 1, len(remaining))
        if k_backups <= 0:
            return [first]

        # Build sparse feature incidence vectors over non-bridge border interfaces,
        # non-universal transit ASes, and causally discovered opaque bottlenecks.
        edge_map = {p: set(self.get_inter_as_links(list(p))) for p in cand_tuples}
        bridges = set(edge_map[cand_tuples[0]])
        for p in cand_tuples[1:]:
            bridges &= edge_map[p]

        as_map = {p: self._get_transit_ases(list(p)) for p in cand_tuples}
        common_ases = set(as_map[cand_tuples[0]])
        for p in cand_tuples[1:]:
            common_ases &= as_map[p]

        # Normalized sparse feature dict {feature_key: weight} per path
        feat_vecs = {}
        phi = {}
        for p in cand_tuples:
            m = self._metric(host_state, p)
            rho0 = max(0.0, (m.base_owd_ms - min_base_owd) / max(min_base_owd, 1.0))
            ep = edge_map[p]
            ep_nb = ep - bridges
            sb_frac = (len(ep & sbl_set) / max(len(ep), 1)) if (ep and sbl_set) else 0.0
            phi[p] = 1.0 / (1.0 + 1.2 * rho0 + 3.0 * sb_frac)

            fv = {}
            # Unit-normalized non-bridge interface incidence (so longer paths aren't unfairly inflated!)
            n_if = max(1, len(ep_nb))
            w_if = 1.0 / math.sqrt(n_if)
            for e in ep_nb:
                # Up-weight causally confirmed avoidable bottleneck edges to penalize sharing them
                fv[("if", e)] = w_if * (0.2 if e in sbl_set else 1.0)
            # Transit-AS shared-risk features (penalizes opaque intra-AS co-location)
            tas = as_map[p] - common_ases
            if tas:
                w_as = self.as_weight / math.sqrt(len(tas))
                for a in tas:
                    fv[("as", a)] = w_as
            # Empirically discovered opaque/latent bottleneck factors from Lock-In Tomography
            for pair_key, rho_ij in coupled_pairs.items():
                if p in pair_key:
                    fv[("lat", pair_key)] = math.sqrt(max(0.1, rho_ij))
            # Unit L2-normalize combined feature vector so adding latent factors never
            # inflates standalone Gram diagonal norm (Proposition 1 Part 3).
            norm_fv = math.sqrt(sum(val * val for val in fv.values()))
            if norm_fv > 1e-12:
                fv = {k: val / norm_fv for k, val in fv.items()}
            feat_vecs[p] = fv

        # Precompute symmetric weighted Gram inner products K_{pq} = sqrt(phi_p * phi_q) * <m_p, m_q>
        def _dot(u, v):
            if len(u) > len(v):
                u, v = v, u
            return sum(val * v[k] for k, val in u.items() if k in v)

        gram_cache = {}
        for i in range(len(cand_tuples)):
            pi = cand_tuples[i]
            si = math.sqrt(phi[pi])
            gram_cache[(pi, pi)] = phi[pi] * _dot(feat_vecs[pi], feat_vecs[pi])
            for j in range(i + 1, len(cand_tuples)):
                pj = cand_tuples[j]
                val = si * math.sqrt(phi[pj]) * _dot(feat_vecs[pi], feat_vecs[pj])
                gram_cache[(pi, pj)] = val
                gram_cache[(pj, pi)] = val

        lam = self.logdet_lambda

        def _score_subset(path_list):
            k = len(path_list)
            G = [
                [
                    gram_cache[(path_list[i], path_list[j])] + (lam if i == j else 0.0)
                    for j in range(k)
                ]
                for i in range(k)
            ]
            # Exact log det(lambda I_K + Phi^{1/2} M M^T Phi^{1/2})
            return _det_small_spd(G)

        # Exact subset enumeration when C(|remaining|, k_backups) <= 256
        if math.comb(len(remaining), k_backups) <= 256:
            best_sub = None
            best_val = -1e18
            for sub in itertools.combinations(remaining, k_backups):
                val = _score_subset([first] + list(sub))
                if val > best_val:
                    best_val = val
                    best_sub = sub
            return [first] + list(best_sub)

        # Submodular greedy fallback for large candidate pools
        selected = [first]
        rem = list(remaining)
        while len(selected) < self.K and rem:
            best_p = max(rem, key=lambda p: _score_subset(selected + [p]))
            selected.append(best_p)
            rem.remove(best_p)
        return selected

    # ------------------------------------------------------------------
    # Public Selection & Transport Synchronization API
    # ------------------------------------------------------------------

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        raw_paths = self.path_store.get((source_as, destination_as), [])
        if not raw_paths:
            return {}

        now = self._now_ms()
        host_id = self._extract_host_id(app_instance, source_as)
        h_state = self._host_state(host_id)

        # Filter physically/globally available paths, then apply data-plane quarantine
        avail = [p for p in raw_paths if self.is_path_available(p, host_id=None)]
        if not avail:
            return {}
        healthy = [p for p in avail if not self._is_path_quarantined(h_state, tuple(p), now)]
        candidates = healthy if healthy else avail

        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )
        f_state = self._flow_state(h_state, flow_key)

        min_base_owd = min(self._metric(h_state, tuple(p)).base_owd_ms for p in candidates)

        # Pillar 3: Run on-demand Causal Active Lock-In Tomography over active paths
        edge_map = {tuple(p): set(self.get_inter_as_links(p)) for p in candidates}
        bridges = set()
        if len(candidates) >= 2:
            bridges = set(edge_map[tuple(candidates[0])])
            for p in candidates[1:]:
                bridges &= edge_map[tuple(p)]

        is_cc = (getattr(app_instance, "transport_mode", "cc") == "cc") if app_instance is not None else True
        if self.enable_lockin_tomography and len(f_state.active_set) >= 2:
            h_state.tomo.maybe_finish_epoch(
                now, h_state.metrics, edge_map, bridges, self.get_inter_as_links, is_cc=is_cc
            )
            # Trigger lock-in only when >= 2 active paths show elevated queuing / ECN / loss
            congested_active = []
            for pt in f_state.active_set:
                m = h_state.metrics.get(pt)
                if m is None or m.last_update_ms is None or (now - m.last_update_ms) > 1500.0:
                    continue
                _, q_ms, loss, ecn = m.decayed_state(now, decay_ms=4000.0)
                if (
                    q_ms > 5.0
                    or loss > 0.003
                    or ecn > 0.01
                    or (now - m.last_loss_ms) <= 1000.0
                    or (now - m.last_ecn_ms) <= 1000.0
                ):
                    congested_active.append(pt)
            h_state.tomo.maybe_start_epoch(now, f_state.active_set, h_state.metrics, congested_active)

        sbl_set = h_state.tomo.active_avoidable_sbl(now)
        coupled_pairs = h_state.tomo.active_pair_couplings(now)

        # Pillar 1: Slow-plane Log-Det Curation
        avail_set = {tuple(p) for p in candidates}
        active_has_sbl = bool(
            sbl_set and any(set(self.get_inter_as_links(list(p))) & sbl_set for p in f_state.active_set)
        )
        urgent = (
            not f_state.active_set
            or len(f_state.active_set) < min(self.K, len(candidates))
            or any(p not in avail_set for p in f_state.active_set)
            or active_has_sbl
        )
        periodic = (now - f_state.last_curation_ms) >= self.curation_interval_ms
        if urgent or periodic:
            anchor_hint = None
            if not urgent and f_state.active_set:
                curr_a = f_state.active_set[0]
                curr_e = self._effective_potential_ms(h_state, curr_a, min_base_owd, sbl_set, 0.0, now)
                # Keep anchor sticky unless a freshly measured candidate is > 15 ms cheaper
                fresh_better = [
                    tuple(c) for c in candidates
                    if tuple(c) != curr_a
                    and h_state.metrics.get(tuple(c)) is not None
                    and h_state.metrics[tuple(c)].last_update_ms is not None
                    and (now - h_state.metrics[tuple(c)].last_update_ms) <= 8000.0
                    and self._effective_potential_ms(h_state, tuple(c), min_base_owd, sbl_set, 0.0, now) + 15.0 < curr_e
                ]
                if not fresh_better:
                    anchor_hint = curr_a
            new_active = self._curate_logdet(
                h_state, candidates, min_base_owd, sbl_set, coupled_pairs, now,
                anchor_hint=anchor_hint,
                keep_existing=(not urgent and anchor_hint is not None),
                existing_active=f_state.active_set,
            )
            f_state.active_set = new_active
            f_state.last_curation_ms = now

        # Pillar 2: Unified RTT-Clocked Latency-Potential Water-Filling Update
        target_rate = float(
            getattr(app_instance, "flow_config", {}).get("rate_mbps", 12.0)
            if app_instance is not None else 12.0
        )
        dt_ms = (
            float(self.T_round)
            if f_state.last_update_ms < -1e8
            else max(20.0, min(2.0 * self.T_round, now - f_state.last_update_ms))
        )
        f_state.last_update_ms = now

        # Initialize or carry forward per-path virtual rates
        clk_off = self._host_clk_offset(h_state, f_state.active_set)
        if not f_state.rates_mbps or not any(p in f_state.rates_mbps for p in f_state.active_set):
            # Seed from host's live causal effective potentials (equals base_owd_ms at low load,
            # and immediately avoids already-congested trunks when new waves start on the host!).
            init_e = {
                p: self._effective_potential_ms(h_state, p, min_base_owd, sbl_set, 0.0, now, clk_offset=clk_off)
                for p in f_state.active_set
            }
            min_e = min(init_e.values())
            near_min = [p for p in f_state.active_set if init_e[p] <= min_e + 10.0]
            f_state.rates_mbps = {}
            rem_r = target_rate * (1.0 - self.probe_floor * (len(f_state.active_set) - len(near_min)))
            for p in f_state.active_set:
                if p in near_min:
                    f_state.rates_mbps[p] = rem_r / len(near_min)
                else:
                    f_state.rates_mbps[p] = target_rate * self.probe_floor
        else:
            carried = {}
            for p in f_state.active_set:
                carried[p] = f_state.rates_mbps.get(p, target_rate * self.probe_floor)
            tot_c = sum(carried.values())
            if tot_c > 0:
                carried = {p: r * (target_rate / tot_c) for p, r in carried.items()}
            f_state.rates_mbps = carried

        # Compute physical potentials e_p (ms) and RTT-clocked conductances g_p (Mbps / ms)
        potentials = {}
        conductances = {}
        floors = {}
        # Count active paths sharing each inter-AS edge (Nyquist multiplicity scaling m_p)
        edge_counts = {}
        for p in f_state.active_set:
            for e in edge_map.get(p, set()) - bridges:
                edge_counts[e] = edge_counts.get(e, 0) + 1

        d_scale = max(min_base_owd, 20.0)
        for p in f_state.active_set:
            m = self._metric(h_state, p)
            r_cur = f_state.rates_mbps[p]
            potentials[p] = self._effective_potential_ms(
                h_state, p, min_base_owd, sbl_set, r_cur, now, clk_offset=clk_off
            )
            tau_ms = max(10.0, m.ewma_rtt_ms)
            # Multiplicity m_p for Nyquist gain scaling across shared visible interfaces
            non_br = edge_map.get(p, set()) - bridges
            m_p = max((edge_counts.get(e, 1) for e in non_br), default=1)
            kappa_p = self.kappa / m_p
            # Scale-free RTT-clocked conductance (Mbps / ms) with Nyquist dt/tau <= 1 clamp:
            # Prevents multi-RTT discrete-time gain overshoot when T_round > tau_p.
            dt_ratio = min(1.0, dt_ms / tau_ms)
            conductances[p] = max(1e-4, kappa_p * target_rate * dt_ratio / d_scale)
            # Apply optional application latency SLO clamp V_max
            if self.v_max_ms is not None and m.base_owd_ms > self.v_max_ms:
                floors[p] = 1e-6 * target_rate
                potentials[p] += 1000.0
            else:
                floors[p] = self.probe_floor * target_rate

        wf_rates, v_star = self._waterfill_step(
            f_state.rates_mbps, potentials, conductances, target_rate, floors
        )
        # Slew-Bounded Kirchhoff Water-Filling: cap per-epoch total variation by b_slew
        # while remaining gamma = 1 locally near equilibrium (preserving exact KKT fixed point!).
        tv_wf = 0.5 * sum(abs(wf_rates[p] - f_state.rates_mbps[p]) for p in f_state.active_set) / max(target_rate, 1e-9)
        gamma = min(1.0, self.b_slew / tv_wf) if tv_wf > 1e-12 else 1.0
        new_rates = {
            p: f_state.rates_mbps[p] + gamma * (wf_rates[p] - f_state.rates_mbps[p])
            for p in f_state.active_set
        }
        f_state.rates_mbps = new_rates
        f_state.potential_v_ms = v_star

        tot_r = sum(new_rates.values())
        weights = {p: r / tot_r for p, r in new_rates.items()} if tot_r > 0 else {
            p: 1.0 / len(f_state.active_set) for p in f_state.active_set
        }

        # Tier-1 avoidable bottleneck suppression: keep lowest-potential path uncapped
        suppressed = set()
        if sbl_set and len(weights) > 1:
            for sb_edge in sbl_set:
                sharing = [
                    p for p, w in weights.items()
                    if w > self.probe_floor * 1.5 and sb_edge in edge_map.get(p, set())
                ]
                if len(sharing) > 1:
                    keeper = min(sharing, key=lambda p: potentials[p])
                    for p in sharing:
                        if p != keeper:
                            weights[p] = self.probe_floor
                            suppressed.add(p)
            tot_w = sum(weights.values())
            if tot_w > 0:
                weights = {p: w / tot_w for p, w in weights.items()}

        self._last_suppressed_paths[flow_key] = suppressed
        f_state.weights = weights
        if self.record_weight_history:
            self.weight_history.append((now, flow_key, dict(weights)))
        return dict(weights)

    def sync_subflow_control(self, path_tuple, sf, weight, source_as, app_instance=None):
        """
        Translate unified Kirchhoff Latency-Potential V(t) cleanly into closed-loop
        reliable subflow control (zero arbitrary binary threshold hacks!):
          - Avoidable SBD-suppressed paths: capped at 2-pkt probe window.
          - High-RTT detours whose base delay exceeds the primary's effective potential
            e_primary(t) (i.e. primary is uncongested and below the detour RTT gap):
            held at 2-pkt warm keep-alive probe so short/low-load flows suffer ZERO
            detour latency, while near-equal-RTT parallel trunks open immediately!
          - The instant primary queuing/loss pushes e_primary(t) >= d_{0,detour} (or
            primary experiences loss/ECN), the detour opens smoothly without waiting
            for ssthresh collapse!
        """
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
        )
        suppressed = self._last_suppressed_paths.get(flow_key, set())
        if path_tuple in suppressed:
            sf.cwnd_cap = 2.0
            return

        if not self.enable_waterfilling_gate or app_instance is None:
            sf.cwnd_cap = None
            return

        host_id = app_instance.source.node_id if getattr(app_instance, "source", None) else source_as
        h_state = self._host_states.get(host_id)
        if h_state is None:
            sf.cwnd_cap = None
            return
        now = self._now_ms()
        active_pts = list(getattr(app_instance, "active_weights", {}).keys())
        if len(active_pts) <= 1:
            sf.cwnd_cap = None
            return

        # Identify fastest non-suppressed active trunk(s)
        non_sup = [p for p in active_pts if p not in suppressed]
        if not non_sup:
            sf.cwnd_cap = None
            return
        min_d0 = min(self._metric(h_state, p).base_owd_ms for p in non_sup)
        m_self = self._metric(h_state, path_tuple)

        # Near-equal-RTT parallel trunks (within 15% of shortest) are NEVER gated!
        # Only genuinely longer-RTT detours (e.g., transpacific vs. transatlantic) are gated
        # while the fast trunk(s) stay strictly below the detour's propagation delay.
        if m_self.base_owd_ms <= min_d0 * 1.15 + 5.0:
            sf.cwnd_cap = None
            return

        # Compute max effective potential across fast primary trunks
        sbl_set = h_state.tomo.active_avoidable_sbl(now)
        fast_trunks = [p for p in non_sup if self._metric(h_state, p).base_owd_ms <= min_d0 * 1.15 + 5.0]
        max_fast_e = max(
            self._effective_potential_ms(h_state, p, min_d0, sbl_set, 0.0, now)
            for p in fast_trunks
        )
        # Also check if any fast subflow already suffered congestion backoff
        fast_congested = any(
            (p in app_instance._subflows and app_instance._subflows[p].ssthresh < app_instance._subflows[p].max_cwnd)
            for p in fast_trunks
        )
        # Kirchhoff water-filling threshold: open detour iff primary potential crosses detour base delay
        if max_fast_e >= m_self.base_owd_ms or fast_congested:
            sf.cwnd_cap = None
        else:
            sf.cwnd_cap = 2.0

    def should_cap_subflow(self, path_tuple, weight, app_instance=None):
        """Compatibility hook for _recheck_overflow_caps on ACK/loss events."""
        if app_instance is None or path_tuple not in getattr(app_instance, "_subflows", {}):
            return False
        sf = app_instance._subflows[path_tuple]
        old_cap = sf.cwnd_cap
        src_as = app_instance.source.isd_as if getattr(app_instance, "source", None) else ""
        self.sync_subflow_control(path_tuple, sf, weight, src_as, app_instance=app_instance)
        new_cap = sf.cwnd_cap
        sf.cwnd_cap = old_cap
        return new_cap is not None

    def select_path(self, source_as, destination_as, app_instance=None):
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None
        host_id = self._extract_host_id(app_instance, source_as)
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )
        h_state = self._host_state(host_id)
        f_state = self._flow_state(h_state, flow_key)
        if f_state.sticky_path is None or f_state.sticky_path not in weights:
            best = max(weights.keys(), key=lambda p: weights[p])
            f_state.sticky_path = best
            return list(best)
        best = max(weights.keys(), key=lambda p: weights[p])
        if best != f_state.sticky_path and weights[best] > weights[f_state.sticky_path] + 0.15:
            if random.random() < 0.35:
                f_state.sticky_path = best
        return list(f_state.sticky_path)


class Sapex3SinglePathAlgorithm(Sapex3Algorithm):
    def __init__(self, topology, **kwargs):
        kwargs["single_path_mode"] = True
        super().__init__(topology, **kwargs)
