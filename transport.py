# transport.py
"""
Closed-Loop Multipath Congestion Control & Weighted Path Scheduling.

Provides:
  - SubflowCC: Per-path congestion window controller supporting standard
    AIMD/NewReno pacing and coupled OLIA (Khalili et al., ACM CoNEXT 2012),
    with 1-reduction-per-RTT recovery guard, slow start, ECN response, and
    probe-only cwnd capping for low-weight exploration paths.
  - WeightedPathScheduler: Smooth deficit weighted scheduler for both open-loop
    CBR multipath flows and weighted closed-loop multipath subflows.
"""


class SubflowCC:
    """Per-path congestion controller (AIMD/NewReno or coupled OLIA)."""

    def __init__(
        self,
        path_tuple,
        base_rtt_ms,
        cc_mode="aimd",
        init_cwnd=10.0,
        min_cwnd=2.0,
        max_cwnd=2000.0,
        packet_size_bytes=1500,
    ):
        self.path_tuple = tuple(path_tuple)
        self.base_rtt_ms = max(float(base_rtt_ms), 2.0)
        self.cc_mode = cc_mode
        self.cwnd = float(init_cwnd)
        # RFC 5681 / RFC 9002: unbounded initial slow-start threshold until first congestion event.
        self.ssthresh = float(max_cwnd)
        self.min_cwnd = float(min_cwnd)
        self.max_cwnd = float(max_cwnd)
        self.packet_size_bytes = packet_size_bytes

        self.inflight = 0
        self.srtt_ms = self.base_rtt_ms
        self.min_rtt_ms = self.base_rtt_ms
        self.last_reduction_ms = -1e9
        self.next_send_ms = 0.0

        # OLIA state (Khalili et al., CoNEXT 2012): bytes acked between last two losses
        self.bytes_since_loss = 0
        self.prev_bytes_between_losses = 0
        self.total_acked = 0
        self.total_lost = 0

        # Optional hard cap (e.g., probe-only backup path or UMCC-suppressed subflow)
        # and optional continuous rate scale in (0, 1] (e.g., AS-local Path Oracle egress weight).
        self.cwnd_cap = None
        self.rate_scale = 1.0

    @property
    def effective_cwnd(self):
        base = self.cwnd * max(0.05, min(1.0, float(self.rate_scale)))
        base = max(self.min_cwnd, base)
        if self.cwnd_cap is not None:
            return min(base, self.cwnd_cap)
        return base

    def pacing_interval_ms(self):
        """Inter-packet pacing interval (ms) matching cwnd / srtt."""
        eff = max(self.effective_cwnd, 1.0)
        return max(0.05, self.srtt_ms / eff)

    def can_send(self, now_ms):
        return (self.inflight < max(1, int(self.effective_cwnd))) and (now_ms >= self.next_send_ms - 1e-9)

    def time_until_ready(self, now_ms):
        if self.inflight >= max(1, int(self.effective_cwnd)):
            return float("inf")
        return max(0.0, self.next_send_ms - now_ms)

    def on_send(self, now_ms):
        self.inflight += 1
        self.next_send_ms = max(now_ms, self.next_send_ms) + self.pacing_interval_ms()

    def on_ack(self, now_ms, rtt_ms, ecn_marked=False, packet_size=1500,
               all_subflows=None, coupled_subflows=None):
        self.inflight = max(0, self.inflight - 1)
        self.total_acked += 1
        self.bytes_since_loss += packet_size

        rtt_ms = max(float(rtt_ms), 1.0)
        if self.total_acked == 1:
            self.srtt_ms = rtt_ms
            self.min_rtt_ms = min(self.min_rtt_ms, rtt_ms)
        else:
            self.srtt_ms = 0.875 * self.srtt_ms + 0.125 * rtt_ms
            self.min_rtt_ms = min(self.min_rtt_ms, rtt_ms)

        if ecn_marked:
            self._reduce_cwnd(now_ms, beta=0.7)
            return

        if self.cwnd < self.ssthresh:
            # Slow Start
            self.cwnd = min(self.max_cwnd, self.cwnd + 1.0)
            return

        # Congestion Avoidance: full OLIA coupling (when cc_mode == 'olia') OR
        # selective OLIA coupling across a correlated subflow group (Tier-2 SBD).
        if self.cc_mode == "olia" and all_subflows and len(all_subflows) > 1:
            delta = self._olia_increase(all_subflows)
        elif coupled_subflows and len(coupled_subflows) > 1:
            delta = self._olia_increase(coupled_subflows)
        else:
            delta = 1.0 / max(self.cwnd, 1.0)

        self.cwnd = min(self.max_cwnd, max(self.min_cwnd, self.cwnd + delta))

    def on_loss(self, now_ms):
        self.inflight = max(0, self.inflight - 1)
        self.total_lost += 1
        self._reduce_cwnd(now_ms, beta=0.5)

    def _reduce_cwnd(self, now_ms, beta=0.5):
        # Guard: at most one multiplicative decrease per RTT window.
        if (now_ms - self.last_reduction_ms) >= max(self.srtt_ms, 10.0):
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

        # Denominator: (sum_p w_p / rtt_p)^2 (RTT in seconds for numerical conditioning)
        denom_sum = sum(sf.cwnd / max(sf.srtt_ms / 1000.0, 0.001) for sf in active)
        rtt_s = max(self.srtt_ms / 1000.0, 0.001)
        base_term = (self.cwnd / (rtt_s * rtt_s)) / max(denom_sum * denom_sum, 1e-9)

        # Set M: paths with maximum cwnd; Set B: paths with best L_r / rtt_r^2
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

    When *burst_packets* > 1 (used for single-sequence-space CBR/UDP streams),
    the scheduler dispatches contiguous bursts of packets per turn before
    re-evaluating weighted credits, eliminating per-packet heterogeneous-RTT
    reordering while preserving sub-BDP load balance.
    """

    def __init__(self, burst_packets=1):
        self._credits = {}  # path_tuple -> float
        self.burst_packets = max(1, int(burst_packets))
        self._current_burst_path = None
        self._burst_remaining = 0

    def select_next(self, weights, eligible_paths=None):
        """
        Choose the next path_tuple among *eligible_paths* (defaults to all keys in *weights*)
        using smooth weighted round-robin (Nginx SWRR algorithm).
        """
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

        # Prune stale keys not in current active set
        for k in list(self._credits.keys()):
            if k not in weights:
                del self._credits[k]

        # Exact credit conservation: every dispatched packet adds w_p to every
        # eligible path and subtracts total_w from the chosen path, guaranteeing
        # exact long-run proportion w_p / total_w for all weights including probes.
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
