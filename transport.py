# transport.py
"""
Closed-Loop Multipath Congestion Control, Competing Transport Models,
and Heterogeneous-RTT Packet Schedulers.

Provides:
  - SubflowCC: Per-path congestion controller supporting:
      * 'aimd': Standard AIMD / NewReno
      * 'olia': Coupled OLIA (Khalili et al., ACM CoNEXT 2012) plus non-transitive
        pairwise weighted coupling for causal shared-bottleneck pairs
      * 'cubic': RFC 8312 TCP CUBIC
      * 'bbr': BBR-style bottleneck-bandwidth / min-RTT pacing with ProbeBW & ProbeRTT
      * 'direct': External window/rate control (used by unified water-filling control)
    Tracks RFC 9002 SRTT/RTTVAR/PTO, clock-skew-free relative forward OWD,
    windowed delivery rate, and optional lock-in pacing modulation.
  - WeightedPathScheduler: Smooth deficit weighted round-robin scheduler.
  - ArrivalHorizonScheduler: Pluggable reliable multipath schedulers
    ('min_rtt', 'blest', 'ecf', 'deskew').
"""

from collections import deque
import math


class SubflowCC:
    """Per-path congestion controller supporting AIMD, OLIA, CUBIC, BBR, and direct pacing."""

    _BBR_PROBE_GAINS = (1.25, 0.75, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0)

    def __init__(
        self,
        path_tuple,
        base_rtt_ms,
        cc_mode="aimd",
        init_cwnd=10.0,
        min_cwnd=2.0,
        max_cwnd=200000.0,
        packet_size_bytes=1500,
    ):
        self.path_tuple = tuple(path_tuple)
        self.base_rtt_ms = max(float(base_rtt_ms), 2.0)
        self.cc_mode = str(cc_mode)
        self.cwnd = float(init_cwnd)
        # RFC 5681 / RFC 9002: unbounded initial slow-start threshold until first congestion event.
        self.ssthresh = float(max_cwnd)
        self.min_cwnd = float(min_cwnd)
        self.max_cwnd = float(max_cwnd)
        self.packet_size_bytes = packet_size_bytes

        self.inflight = 0
        self.srtt_ms = self.base_rtt_ms
        self.rttvar_ms = self.base_rtt_ms * 0.25
        self.latest_rtt_ms = self.base_rtt_ms
        self.min_rtt_ms = self.base_rtt_ms
        self.min_rtt_ts_ms = -1e9
        self.last_reduction_ms = -1e9
        self.next_send_ms = 0.0

        # Clock-skew-free relative forward OWD tracking (rx_time - tx_time)
        self.rel_owd_ms = self.base_rtt_ms * 0.5
        self.min_rel_owd_ms = None
        self.min_rel_owd_ts_ms = -1e9
        self.owd_var_ms = 2.0
        self.fwd_queue_ms = 0.0

        # Windowed delivery rate estimator (bytes/ms)
        self._ack_window = deque()  # (now_ms, bytes)
        self._ack_window_bytes = 0
        self.delivery_rate_bytes_per_ms = max(
            1.0, (init_cwnd * packet_size_bytes) / max(self.base_rtt_ms, 1.0)
        )

        # OLIA state (Khalili et al., CoNEXT 2012)
        self.bytes_since_loss = 0
        self.prev_bytes_between_losses = 0
        self.total_acked = 0
        self.total_lost = 0

        # RFC 8312 CUBIC state
        self._cubic_w_max = float(init_cwnd)
        self._cubic_epoch_start_ms = None
        self._cubic_k = 0.0
        self._cubic_origin_point = float(init_cwnd)
        self._cubic_w_tcp = float(init_cwnd)
        self._cubic_ack_cnt = 0

        # BBR state
        self._bbr_bw_samples = deque()  # (now_ms, rate_bytes_per_ms)
        self._bbr_btl_bw = self.delivery_rate_bytes_per_ms
        self._bbr_cycle_idx = 0
        self._bbr_cycle_ts_ms = 0.0
        self._bbr_in_startup = True
        self._bbr_full_bw = 0.0
        self._bbr_full_bw_cnt = 0
        self._bbr_probe_rtt_until_ms = -1e9
        self._bbr_last_probe_rtt_ms = 0.0

        # Direct/external rate control & active lock-in pacing modulation hooks
        self.cwnd_cap = None
        self.rate_scale = 1.0
        self.direct_pacing_bytes_per_ms = None  # optional override for 'direct' mode
        self.pacing_mod_factor = 1.0            # lock-in modulation multiplier (1 +/- eps)

    @property
    def effective_cwnd(self):
        mod = max(0.5, min(1.5, float(self.pacing_mod_factor)))
        base = self.cwnd * max(0.05, min(1.0, float(self.rate_scale)))
        if self.cwnd_cap is None:
            base = base * mod
        base = max(self.min_cwnd, base)
        if self.cwnd_cap is not None:
            return min(base, self.cwnd_cap)
        return base

    def pto_ms(self):
        """RFC 9002 Probe Timeout (ms)."""
        return max(40.0, self.srtt_ms + max(4.0 * self.rttvar_ms, 10.0) + 20.0)

    def pacing_interval_ms(self):
        """Inter-packet pacing interval (ms) with optional lock-in modulation."""
        mod = max(0.5, min(1.5, float(self.pacing_mod_factor)))
        if self.cc_mode == "direct" and self.direct_pacing_bytes_per_ms is not None:
            rate = max(0.05, self.direct_pacing_bytes_per_ms * mod)
            return max(0.0005, self.packet_size_bytes / rate)
        if self.cc_mode == "bbr":
            gain = 2.77 if self._bbr_in_startup else self._BBR_PROBE_GAINS[self._bbr_cycle_idx]
            rate = max(0.1, self._bbr_btl_bw * gain * mod)
            return max(0.0005, self.packet_size_bytes / rate)
        # Note: effective_cwnd already incorporates pacing_mod_factor when uncapped.
        eff = max(self.effective_cwnd, 1.0)
        return max(0.0005, self.srtt_ms / eff)

    def can_send(self, now_ms):
        return (self.inflight < max(1, int(self.effective_cwnd))) and (now_ms >= self.next_send_ms - 1e-9)

    def time_until_ready(self, now_ms):
        if self.inflight >= max(1, int(self.effective_cwnd)):
            return float("inf")
        return max(0.0, self.next_send_ms - now_ms)

    def on_send(self, now_ms):
        self.inflight += 1
        self.next_send_ms = max(now_ms, self.next_send_ms) + self.pacing_interval_ms()

    def _update_delivery_rate(self, now_ms, packet_size):
        win_ms = max(2.0 * self.min_rtt_ms, 200.0)
        self._ack_window.append((now_ms, packet_size))
        self._ack_window_bytes += packet_size
        cutoff = now_ms - win_ms
        while len(self._ack_window) > 1 and self._ack_window[0][0] < cutoff:
            _, old_b = self._ack_window.popleft()
            self._ack_window_bytes -= old_b
        if len(self._ack_window) >= 2:
            span = max(1.0, now_ms - self._ack_window[0][0])
            if span >= 0.5 * self.min_rtt_ms or len(self._ack_window) >= 6:
                inst = self._ack_window_bytes / span
                self.delivery_rate_bytes_per_ms = 0.7 * self.delivery_rate_bytes_per_ms + 0.3 * inst

    def _update_rel_owd(self, now_ms, rel_owd_ms, min_window_ms=10000.0):
        if rel_owd_ms is None:
            self.fwd_queue_ms = max(0.0, self.srtt_ms - self.min_rtt_ms)
            return
        val = float(rel_owd_ms)
        if self.min_rel_owd_ms is None:
            self.min_rel_owd_ms = val
            self.min_rel_owd_ts_ms = now_ms
            self.rel_owd_ms = val
            self.owd_var_ms = 1.0
        else:
            if val <= self.min_rel_owd_ms or (now_ms - self.min_rel_owd_ts_ms) > min_window_ms:
                self.min_rel_owd_ms = val
                self.min_rel_owd_ts_ms = now_ms
            diff = abs(val - self.rel_owd_ms)
            self.owd_var_ms = 0.75 * self.owd_var_ms + 0.25 * diff
            self.rel_owd_ms = 0.8 * self.rel_owd_ms + 0.2 * val
        self.fwd_queue_ms = max(0.0, self.rel_owd_ms - self.min_rel_owd_ms)

    def on_ack(
        self,
        now_ms,
        rtt_ms,
        ecn_marked=False,
        packet_size=1500,
        all_subflows=None,
        coupled_subflows=None,
        coupling_weights=None,
        rel_owd_ms=None,
    ):
        self.inflight = max(0, self.inflight - 1)
        self.total_acked += 1
        self.bytes_since_loss += packet_size

        rtt_ms = max(float(rtt_ms), 1.0)
        self.latest_rtt_ms = rtt_ms
        if self.total_acked == 1:
            self.srtt_ms = rtt_ms
            self.rttvar_ms = rtt_ms * 0.25
            self.min_rtt_ms = min(self.min_rtt_ms, rtt_ms)
            self.min_rtt_ts_ms = now_ms
        else:
            self.rttvar_ms = 0.75 * self.rttvar_ms + 0.25 * abs(self.srtt_ms - rtt_ms)
            self.srtt_ms = 0.875 * self.srtt_ms + 0.125 * rtt_ms
            if rtt_ms <= self.min_rtt_ms or (now_ms - self.min_rtt_ts_ms) > 10000.0:
                self.min_rtt_ms = rtt_ms
                self.min_rtt_ts_ms = now_ms

        self._update_rel_owd(now_ms, rel_owd_ms)
        self._update_delivery_rate(now_ms, packet_size)

        if self.cc_mode == "direct":
            # External controller manages cwnd / pacing directly
            return

        if self.cc_mode == "bbr":
            self._bbr_on_ack(now_ms)
            return

        if ecn_marked:
            beta = 0.7 if self.cc_mode == "cubic" else 0.7
            self._reduce_cwnd(now_ms, beta=beta)
            return

        if self.cwnd < self.ssthresh:
            # Slow Start
            self.cwnd = min(self.max_cwnd, self.cwnd + 1.0)
            return

        if self.cc_mode == "cubic":
            self._cubic_on_ack(now_ms)
            return

        # Congestion Avoidance:
        # 1. Full OLIA coupling (cc_mode == 'olia')
        # 2. Non-transitive weighted pairwise coupling (Lock-In Tomography)
        # 3. Legacy selective OLIA component coupling (coupled_subflows)
        # 4. Uncoupled AIMD
        if self.cc_mode == "olia" and all_subflows and len(all_subflows) > 1:
            delta = self._olia_increase(all_subflows)
        elif coupling_weights and all_subflows:
            sf_map = {sf.path_tuple: sf for sf in all_subflows}
            peers = [self]
            max_c = 0.0
            for pt, w in coupling_weights.items():
                if pt != self.path_tuple and pt in sf_map and w > 0.0:
                    peers.append(sf_map[pt])
                    max_c = max(max_c, min(1.0, float(w)))
            if len(peers) > 1 and max_c > 0.0:
                olia_d = self._olia_increase(peers)
                aimd_d = 1.0 / max(self.cwnd, 1.0)
                delta = max_c * olia_d + (1.0 - max_c) * aimd_d
            else:
                delta = 1.0 / max(self.cwnd, 1.0)
        elif coupled_subflows and len(coupled_subflows) > 1:
            delta = self._olia_increase(coupled_subflows)
        else:
            delta = 1.0 / max(self.cwnd, 1.0)

        self.cwnd = min(self.max_cwnd, max(self.min_cwnd, self.cwnd + delta))

    def _cubic_on_ack(self, now_ms):
        """RFC 8312 TCP CUBIC congestion avoidance."""
        C_cubic = 0.4
        beta = 0.7
        if self._cubic_epoch_start_ms is None:
            self._cubic_epoch_start_ms = now_ms
            if self.cwnd < self._cubic_w_max:
                self._cubic_k = ((self._cubic_w_max - self.cwnd) / C_cubic) ** (1.0 / 3.0)
                self._cubic_origin_point = self._cubic_w_max
            else:
                self._cubic_k = 0.0
                self._cubic_origin_point = self.cwnd
            self._cubic_w_tcp = self.cwnd
            self._cubic_ack_cnt = 0

        self._cubic_ack_cnt += 1
        t_s = max(0.0, (now_ms - self._cubic_epoch_start_ms) / 1000.0)
        rtt_s = max(self.srtt_ms / 1000.0, 0.001)

        w_cubic_target = C_cubic * ((t_s + rtt_s - self._cubic_k) ** 3) + self._cubic_origin_point
        # TCP-friendly Reno-equivalent estimate
        alpha_tcp = 3.0 * (1.0 - beta) / (1.0 + beta)
        self._cubic_w_tcp += alpha_tcp / max(self.cwnd, 1.0)

        if w_cubic_target > self._cubic_w_tcp:
            cnt = (w_cubic_target - self.cwnd) / max(self.cwnd, 1.0)
            delta = max(0.0, min(0.5, cnt))
        else:
            delta = max(0.0, (self._cubic_w_tcp - self.cwnd) / max(self.cwnd, 1.0))
        self.cwnd = min(self.max_cwnd, max(self.min_cwnd, self.cwnd + max(delta, 0.01 / max(self.cwnd, 1.0))))

    def _bbr_on_ack(self, now_ms):
        """BBR bottleneck-bandwidth & min-RTT pacing controller."""
        # Maintain 10-RTT windowed maximum bottleneck bandwidth
        bw_win_ms = max(10.0 * self.min_rtt_ms, 1500.0)
        self._bbr_bw_samples.append((now_ms, self.delivery_rate_bytes_per_ms))
        cutoff = now_ms - bw_win_ms
        while len(self._bbr_bw_samples) > 1 and self._bbr_bw_samples[0][0] < cutoff:
            self._bbr_bw_samples.popleft()
        self._bbr_btl_bw = max(x[1] for x in self._bbr_bw_samples)

        # Startup exit check (3 RTT rounds without >=25% bw growth)
        if self._bbr_in_startup and (now_ms - self._bbr_cycle_ts_ms) >= max(self.min_rtt_ms, 20.0):
            self._bbr_cycle_ts_ms = now_ms
            if self._bbr_btl_bw >= 1.25 * self._bbr_full_bw:
                self._bbr_full_bw = self._bbr_btl_bw
                self._bbr_full_bw_cnt = 0
            else:
                self._bbr_full_bw_cnt += 1
                if self._bbr_full_bw_cnt >= 3:
                    self._bbr_in_startup = False
                    self._bbr_cycle_idx = 1  # drain phase
        elif not self._bbr_in_startup:
            if (now_ms - self._bbr_cycle_ts_ms) >= max(self.min_rtt_ms, 20.0):
                self._bbr_cycle_ts_ms = now_ms
                self._bbr_cycle_idx = (self._bbr_cycle_idx + 1) % len(self._BBR_PROBE_GAINS)

        # Periodic ProbeRTT (200 ms every 10 s)
        if now_ms < self._bbr_probe_rtt_until_ms:
            self.cwnd = max(4.0, self.min_cwnd)
            return
        if (now_ms - self._bbr_last_probe_rtt_ms) > 10000.0 and (now_ms - self.min_rtt_ts_ms) > 10000.0:
            self._bbr_probe_rtt_until_ms = now_ms + 200.0
            self._bbr_last_probe_rtt_ms = now_ms
            self.cwnd = max(4.0, self.min_cwnd)
            return

        bdp_pkts = (self._bbr_btl_bw * self.min_rtt_ms) / max(self.packet_size_bytes, 1)
        cwnd_gain = 2.89 if self._bbr_in_startup else 2.0
        self.cwnd = min(self.max_cwnd, max(4.0, cwnd_gain * bdp_pkts))

    def on_loss(self, now_ms):
        self.inflight = max(0, self.inflight - 1)
        self.total_lost += 1
        if self.cc_mode in ("direct", "bbr"):
            return
        beta = 0.7 if self.cc_mode == "cubic" else 0.5
        self._reduce_cwnd(now_ms, beta=beta)

    def _reduce_cwnd(self, now_ms, beta=0.5):
        # Guard: at most one multiplicative decrease per RTT window.
        if (now_ms - self.last_reduction_ms) >= max(self.srtt_ms, 10.0):
            if self.cc_mode == "cubic":
                if self.cwnd < self._cubic_w_max:
                    # Fast convergence (RFC 8312 Section 4.6)
                    self._cubic_w_max = self.cwnd * (1.0 + beta) / 2.0
                else:
                    self._cubic_w_max = self.cwnd
                self._cubic_epoch_start_ms = None
            self.ssthresh = max(self.min_cwnd, self.cwnd * beta)
            self.cwnd = self.ssthresh
            self.last_reduction_ms = now_ms
            self.prev_bytes_between_losses = self.bytes_since_loss
            self.bytes_since_loss = 0

    def _olia_increase(self, all_subflows):
        """
        Exact OLIA congestion-avoidance increment per ACK (Khalili et al., CoNEXT 2012):
            delta_w_r = (w_r / rtt_r^2) / (sum_p (w_p / rtt_p))^2  +  alpha_r / w_r
        """
        active = [sf for sf in all_subflows if sf.cwnd_cap is None or sf.cwnd_cap > 2.0]
        if not active:
            active = list(all_subflows)
        if len(active) <= 1:
            return 1.0 / max(self.cwnd, 1.0)

        denom_sum = sum(sf.cwnd / max(sf.srtt_ms / 1000.0, 0.001) for sf in active)
        rtt_s = max(self.srtt_ms / 1000.0, 0.001)
        base_term = (self.cwnd / (rtt_s * rtt_s)) / max(denom_sum * denom_sum, 1e-9)

        max_w = max(sf.cwnd for sf in active)
        M = [sf for sf in active if sf.cwnd >= max_w - 1e-6]

        def _score(sf):
            l_r = max(sf.bytes_since_loss, sf.prev_bytes_between_losses, sf.packet_size_bytes)
            r_s = max(sf.srtt_ms / 1000.0, 0.001)
            return l_r / (r_s * r_s)

        scores = {sf.path_tuple: _score(sf) for sf in active}
        max_s = max(scores.values())
        B = [sf for sf in active if scores[sf.path_tuple] >= max_s * 0.999]
        M_keys = {sf.path_tuple for sf in M}
        W = [sf for sf in B if sf.path_tuple not in M_keys]
        W_keys = {sf.path_tuple for sf in W}

        n_paths = len(active)
        if W:
            if self.path_tuple in W_keys:
                alpha_r = (1.0 / n_paths) / len(W)
            elif self.path_tuple in M_keys:
                alpha_r = -(1.0 / n_paths) / len(M)
            else:
                alpha_r = 0.0
        else:
            alpha_r = 0.0

        return base_term + alpha_r / max(self.cwnd, 1.0)


class WeightedPathScheduler:
    """
    Smooth Deficit Weighted Round-Robin scheduler with optional burst/flowlet
    granularity across a weighted active path set.
    """

    def __init__(self, burst_packets=1):
        self._credits = {}  # path_tuple -> float
        self.burst_packets = max(1, int(burst_packets))
        self._current_burst_path = None
        self._burst_remaining = 0

    def select_next(self, weights, eligible_paths=None):
        if not weights:
            return None

        if eligible_paths is None:
            pool = {p: w for p, w in weights.items() if w > 0}
        else:
            elig_set = set(eligible_paths)
            pool = {p: w for p, w in weights.items() if p in elig_set and w > 0}

        if not pool:
            return None
        if len(pool) == 1:
            self._current_burst_path = next(iter(pool))
            self._burst_remaining = 0
            return self._current_burst_path

        for k in list(self._credits.keys()):
            if k not in weights:
                del self._credits[k]

        total_w = sum(pool.values())
        for p, w in pool.items():
            self._credits[p] = self._credits.get(p, 0.0) + w

        if (
            self.burst_packets > 1
            and self._burst_remaining > 0
            and self._current_burst_path in pool
        ):
            best_p = self._current_burst_path
            self._burst_remaining -= 1
        else:
            best_p = max(pool.keys(), key=lambda p: self._credits[p])
            frac = pool[best_p] / total_w
            turn_burst = 1 if frac <= 0.02 else max(1, int(round(self.burst_packets * frac)))
            self._current_burst_path = best_p
            self._burst_remaining = max(0, turn_burst - 1)

        self._credits[best_p] -= total_w
        return best_p


class ArrivalHorizonScheduler:
    """
    Heterogeneous-RTT reliable multipath packet scheduler supporting:
      - 'min_rtt': Standard MPQUIC lowest-SRTT ready subflow
      - 'blest':   Blocking Estimation (Ferlin et al., IFIP Networking 2016)
      - 'ecf':     Earliest Completion First (Lim et al., ACM CoNEXT 2017)
      - 'deskew':  Quantile-Guarded Arrival-Horizon TX-Deskew Lookahead
    """

    def __init__(self, mode="min_rtt", quantile_z=0.0, rwnd_alpha=0.65, blest_lambda=1.2):
        self.mode = str(mode)
        self.quantile_z = float(quantile_z)
        self.rwnd_alpha = float(rwnd_alpha)
        self.blest_lambda = float(blest_lambda)
        self._ecf_waiting = False

    def arrival_horizon_ms(self, sf, now_ms):
        """Causal upper-quantile expected one-way arrival time T_arr(p) in ms."""
        fwd_d = max(1.0, sf.srtt_ms * 0.5)
        if sf.min_rel_owd_ms is not None:
            # Use base propagation (half min-RTT) + pure forward queuing + quantile jitter guard
            fwd_d = max(1.0, sf.min_rtt_ms * 0.5 + sf.fwd_queue_ms)
        rate_pkts_per_ms = max(0.01, sf.delivery_rate_bytes_per_ms / max(sf.packet_size_bytes, 1))
        bdp_pkts = rate_pkts_per_ms * sf.min_rtt_ms
        backlog_pkts = max(0.0, sf.inflight - bdp_pkts)
        drain_ms = backlog_pkts / rate_pkts_per_ms
        jitter_guard = self.quantile_z * min(sf.owd_var_ms, sf.srtt_ms * 0.25)
        return now_ms + drain_ms + fwd_d + jitter_guard

    def choose_subflow_and_offset(
        self,
        now_ms,
        active_subflows,
        ready_paths,
        remaining_unsent,
        rwnd_avail_pkts=None,
    ):
        """
        Return (chosen_path_tuple, lookahead_offset_pkts) or (None, 0) if the
        scheduler decides to wait for a faster subflow.
        """
        if not ready_paths:
            return None, 0

        sf_map = {sf.path_tuple: sf for sf in active_subflows}
        # Always identify the globally fastest active subflow (even if cwnd-full)
        uncapped = [sf for sf in active_subflows if sf.cwnd_cap is None or sf.cwnd_cap > 2.0]
        pool_all = uncapped if uncapped else list(active_subflows)
        fastest = min(pool_all, key=lambda sf: sf.srtt_ms)

        if self.mode == "min_rtt":
            chosen = min(ready_paths, key=lambda p: sf_map[p].srtt_ms)
            return chosen, 0

        if self.mode == "blest":
            chosen = min(ready_paths, key=lambda p: sf_map[p].srtt_ms)
            if chosen == fastest.path_tuple or rwnd_avail_pkts is None:
                return chosen, 0
            sf_s = sf_map[chosen]
            ratio = sf_s.srtt_ms / max(fastest.srtt_ms, 1.0)
            # Predicted packets fastest subflow would send during sf_s's RTT
            x_pkts = fastest.effective_cwnd * ratio + 0.5 * (ratio * ratio)
            if self.blest_lambda * x_pkts > max(1.0, float(rwnd_avail_pkts)):
                return None, 0
            return chosen, 0

        if self.mode == "ecf":
            chosen = min(ready_paths, key=lambda p: sf_map[p].srtt_ms)
            if chosen == fastest.path_tuple:
                self._ecf_waiting = False
                return chosen, 0
            sf_s = sf_map[chosen]
            k_rem = max(1, int(remaining_unsent))
            n_fast = 1.0 + k_rem / max(fastest.effective_cwnd, 1.0)
            lhs = n_fast * fastest.srtt_ms
            margin = (1.0 + 0.25) if self._ecf_waiting else 1.0
            if lhs * margin < sf_s.srtt_ms + sf_s.rttvar_ms:
                self._ecf_waiting = True
                return None, 0
            self._ecf_waiting = False
            return chosen, 0

        if self.mode == "deskew":
            # Compute arrival horizons across all uncapped active subflows
            horizons = {sf.path_tuple: self.arrival_horizon_ms(sf, now_ms) for sf in pool_all}
            # Include any capped probe path if it is ready (probe sends head/probe only)
            for p in ready_paths:
                if p not in horizons:
                    horizons[p] = self.arrival_horizon_ms(sf_map[p], now_ms)

            chosen = min(ready_paths, key=lambda p: horizons[p])
            sf_c = sf_map[chosen]
            t_c = horizons[chosen]
            min_t = min(horizons.values())

            # Fastest-arriving path pulls head-of-line seq (offset 0)
            if t_c <= min_t + 1.0:
                return chosen, 0

            # Slower ready path computes exact lookahead offset ahead of faster peers
            lookahead = 0.0
            for sf_q in pool_all:
                if sf_q.path_tuple == chosen:
                    continue
                t_q = horizons[sf_q.path_tuple]
                if t_q < t_c:
                    rate_q = max(
                        sf_q.delivery_rate_bytes_per_ms / max(sf_q.packet_size_bytes, 1),
                        sf_q.effective_cwnd / max(sf_q.srtt_ms, 1.0),
                    )
                    lookahead += rate_q * (t_c - t_q)

            offset = int(round(lookahead))
            # Tail guard (ECF-style): don't strand the end of the flow on a slow path
            if offset >= remaining_unsent:
                # Only send if fastest path cannot beat t_c
                fast_finish_ms = (
                    (remaining_unsent / max(fastest.effective_cwnd, 1.0)) * fastest.srtt_ms
                    + fastest.srtt_ms * 0.5
                )
                if fast_finish_ms < (t_c - now_ms):
                    return None, 0
                offset = max(0, remaining_unsent - 1)

            if rwnd_avail_pkts is not None:
                max_off = int(self.rwnd_alpha * max(0, int(rwnd_avail_pkts) - 1))
                if offset > max_off:
                    # Wait rather than overflowing rwnd slack with late slow-path data
                    if max_off <= 0:
                        return None, 0
                    offset = max_off

            return chosen, max(0, offset)

        # Default fallback
        return min(ready_paths, key=lambda p: sf_map[p].srtt_ms), 0

