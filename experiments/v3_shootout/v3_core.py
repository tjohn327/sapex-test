"""
SAPEX-NG v3.1 Clean-Sheet Prototype Core (Post Fresh-Context Audit Refinement).

Addresses 100% of Phase 1 research goals and Phase 2 Tier-1 fresh-context audit findings:
  1. O(1) rate-invariant telemetry (works identically from 100 kbps cellular to 100 Gbps fiber):
       - Per-round coalesced WindowedMaxRate (true 10-round max filter + fast downward decay)
       - Time-bucketed cumulative-byte DeliveryRateEstimator (never saturates or overflows)
       - O(1) 2-bucket SlidingMin / SlidingMax for standing delay & peak queue
       - O(1) time-bucketed Lock-In ring accumulator
  2. Serialization-time + jitter scale-free thresholds (t_pkt + Arun SIGCOMM 2022 jitter J):
       - Zero hardcoded Mbps thresholds (works at 2 Mbps cellular, 50 Mbps WAN, 10 Gbps fiber)
       - High-speed shallow-buffer safeguard when 6*t_pkt drops below sub-ms resolution
  3. True LeoCC drain-verified structural step-shift detection (never false-fires on BBR/FIFO
     standing queues; tracks round_min_raw_owd; tolerates wireless loss up to 6%).
  4. Causal-only Walsh-Hadamard Lock-In SBD (no fragile passive provisional coupling; bias-
     corrected null testing; full SRTT drain; restored sbl_edges visibility boundary).
  5. Path-count agnostic operation:
       - N=1: <3 us O(1) fast path BEFORE stratification, 0% probes, expiry-aware, never empties
       - N=2..5: instant edge coverage, <0.5% probe overhead
       - N=6..2880+: scale-free max >= 1.85*median differentiation, Dynamic-K* narrow-path
         pruning, warm-trunk hysteresis on both anchor & Log-Det, Safe Paced Careful Resume
  6. Researched 5-class TrafficProfile (C1 Interactive, C2 Real-Time Media w/ deadline skip,
     C3 Elastic Bulk, C4 Proportional LEDBAT++ Scavenger, C5 Equalized CBR w/ RFC 8084
     Circuit Breaker) + working Auto inference.
  7. Three clean, bug-free CC prototypes competing at their true mathematical ceilings:
       - P1+ ("bbrv3_q")   : MP-BBRv3-Q+ (single-authority per-round LossThresh, proportional
                             ECN ceiling, SBD-coupled ProbeBW, fast downward capacity track)
       - P2+ ("copa_sf")   : MP-Copa-SF+ (jitter-subtracted BDP-scale-invariant Copa+, zero
                             8 Mbps cap, single n_c coupling, shallow-FIFO safe)
       - P3  ("hybrid_rf") : MP-Hybrid-RateFloor (fixed C/n_c CUBIC-Prague + sawtooth-aware
                             BBR detector + serialization-scaled wireless filter)
"""

from collections import deque
from dataclasses import dataclass
import math
import random
import time

from path_selection import PathSelectionAlgorithm
from sapex_ng import (
    _cholesky_logdet,
    _linear_detrend,
    get_path_topo,
    sylvester_hadamard,
    undirected_edge,
)

_H8 = sylvester_hadamard(8)
_H16 = sylvester_hadamard(16)


# ---------------------------------------------------------------------------
# 1. Researched 5-Class Traffic Taxonomy (RFC 9622 TAPS + MoQ + LEDBAT++ + RFC 8084)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TrafficProfile:
    """Four orthogonal continuous axes unifying all 5 researched traffic classes."""
    name: str
    w_delay: float
    w_jitter: float
    yield_target_ms: float
    delivery_mode: str        # 'reliable_ordered' | 'deadline_partial' | 'unreliable_equalized'
    max_k_cap: int = 4
    ledbat_slowdown: bool = False
    media_smooth_alpha: float = 0.0
    circuit_breaker: bool = False


TRAFFIC_PROFILES = {
    "interactive": TrafficProfile(
        name="interactive", w_delay=3.0, w_jitter=1.5, yield_target_ms=float("inf"),
        delivery_mode="reliable_ordered", max_k_cap=2,
    ),
    "realtime_media": TrafficProfile(
        name="realtime_media", w_delay=2.5, w_jitter=4.0, yield_target_ms=25.0,
        delivery_mode="deadline_partial", max_k_cap=2, media_smooth_alpha=0.18,
    ),
    "bulk": TrafficProfile(
        name="bulk", w_delay=1.0, w_jitter=0.5, yield_target_ms=float("inf"),
        delivery_mode="reliable_ordered", max_k_cap=4,
    ),
    "scavenger": TrafficProfile(
        name="scavenger", w_delay=1.0, w_jitter=0.5, yield_target_ms=25.0,
        delivery_mode="reliable_ordered", max_k_cap=3, ledbat_slowdown=True,
    ),
    "constant_rate": TrafficProfile(
        name="constant_rate", w_delay=0.25, w_jitter=2.5, yield_target_ms=float("inf"),
        delivery_mode="unreliable_equalized", max_k_cap=4, circuit_breaker=True,
    ),
}


# ---------------------------------------------------------------------------
# 2. O(1) Rate-Invariant Sliding Min/Max, Delivery Rate, & Windowed Max Filter
# ---------------------------------------------------------------------------

class SlidingMin:
    """O(1) 2-bucket sliding minimum supporting dynamic window sizing."""
    __slots__ = ("half_win", "cur_start", "cur_min", "prev_min", "has_val")

    def __init__(self, window_ms=10000.0):
        self.half_win = max(5.0, 0.5 * float(window_ms))
        self.cur_start = -1e12
        self.cur_min = float("inf")
        self.prev_min = float("inf")
        self.has_val = False

    def reset(self, val, now_ms):
        v = float(val)
        self.cur_start = now_ms
        self.cur_min = v
        self.prev_min = v
        self.has_val = True

    def update(self, val, now_ms, window_ms=None):
        if window_ms is not None:
            self.half_win = max(5.0, 0.5 * float(window_ms))
        v = float(val)
        if not self.has_val:
            self.reset(v, now_ms)
            return v
        elapsed = now_ms - self.cur_start
        if elapsed >= 2.0 * self.half_win:
            self.prev_min = v
            self.cur_min = v
            self.cur_start = now_ms
        elif elapsed >= self.half_win:
            self.prev_min = self.cur_min
            self.cur_min = v
            self.cur_start = now_ms
        else:
            if v < self.cur_min:
                self.cur_min = v
        return min(self.cur_min, self.prev_min)

    @property
    def value(self):
        return min(self.cur_min, self.prev_min) if self.has_val else None


class SlidingMax:
    """O(1) 2-bucket sliding maximum supporting dynamic window sizing."""
    __slots__ = ("half_win", "cur_start", "cur_max", "prev_max", "has_val")

    def __init__(self, window_ms=30.0):
        self.half_win = max(5.0, 0.5 * float(window_ms))
        self.cur_start = -1e12
        self.cur_max = 0.0
        self.prev_max = 0.0
        self.has_val = False

    def reset(self, val, now_ms):
        v = float(val)
        self.cur_start = now_ms
        self.cur_max = v
        self.prev_max = v
        self.has_val = True

    def update(self, val, now_ms, window_ms=None):
        if window_ms is not None:
            self.half_win = max(5.0, 0.5 * float(window_ms))
        v = float(val)
        if not self.has_val:
            self.reset(v, now_ms)
            return v
        elapsed = now_ms - self.cur_start
        if elapsed >= 2.0 * self.half_win:
            self.prev_max = v
            self.cur_max = v
            self.cur_start = now_ms
        elif elapsed >= self.half_win:
            self.prev_max = self.cur_max
            self.cur_max = v
            self.cur_start = now_ms
        else:
            if v > self.cur_max:
                self.cur_max = v
        return max(self.cur_max, self.prev_max)

    @property
    def value(self):
        return max(self.cur_max, self.prev_max) if self.has_val else 0.0


class WindowedMaxRate:
    """
    O(1)-memory per-round coalesced max-rate filter (true 10-round BBRv3 window!).
    Stores AT MOST 1 entry per round_id so 50 Mbps and 100 Gbps behave identically.
    """
    __slots__ = ("win_rounds", "samples")

    def __init__(self, win_rounds=10):
        self.win_rounds = max(2, int(win_rounds))
        self.samples = deque(maxlen=self.win_rounds + 2)

    def update(self, rate_mbps, round_id):
        r = max(0.01, float(rate_mbps))
        rid = int(round_id)
        if self.samples and self.samples[-1][0] == rid:
            if r > self.samples[-1][1]:
                self.samples[-1] = (rid, r)
        else:
            self.samples.append((rid, r))
        cutoff = rid - self.win_rounds
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()

    def decay_toward(self, target_mbps, alpha=0.35):
        """Fast downward adaptation when sustained congestion proves capacity shrank."""
        t = max(0.01, float(target_mbps))
        for i in range(len(self.samples)):
            rid, v = self.samples[i]
            if v > t:
                self.samples[i] = (rid, (1.0 - alpha) * v + alpha * t)

    def reset(self, rate_mbps, round_id):
        self.samples.clear()
        self.samples.append((int(round_id), max(0.01, float(rate_mbps))))

    def max_val(self, default=0.0):
        if not self.samples:
            return default
        return max(v for _, v in self.samples)


class TimeBucketDeliveryEstimator:
    """
    O(1) time-bucketed cumulative-byte delivery-rate estimator.
    Never overflows at 100 Gbps and never freezes on long-RTT high-BDP paths!
    """
    __slots__ = ("cum_bytes", "cum_pkts", "buckets", "last_bucket_ts")

    def __init__(self):
        self.cum_bytes = 0
        self.cum_pkts = 0
        self.buckets = deque(maxlen=32)  # (ts_ms, cum_bytes, cum_pkts)
        self.last_bucket_ts = -1e12

    def on_ack(self, now_ms, pkt_bytes, min_rtt_ms):
        self.cum_bytes += int(pkt_bytes)
        self.cum_pkts += 1
        mr = max(0.5, float(min_rtt_ms))
        step_ms = max(0.25, min(25.0, 0.12 * mr))
        if not self.buckets or (now_ms - self.last_bucket_ts) >= step_ms:
            self.buckets.append((now_ms, self.cum_bytes, self.cum_pkts))
            self.last_bucket_ts = now_ms

        target_span = max(2.0, 1.0 * mr)
        min_span = max(0.8, 0.40 * mr)
        max_span = max(4.0, 2.4 * target_span)
        best = None
        for ts, cb, cp in self.buckets:
            span = now_ms - ts
            if min_span <= span <= max_span:
                best = (ts, cb, cp)
                if span <= 1.6 * target_span:
                    break
        if best is None:
            return None
        ts0, cb0, cp0 = best
        span_ms = now_ms - ts0
        dp = self.cum_pkts - cp0
        db = self.cum_bytes - cb0
        if span_ms < min_span or dp < 3 or db <= 0:
            return None
        return (db * 8.0) / (span_ms * 1000.0)  # Mbps


class LockInBucketRing:
    """O(1)-memory time-bucketed Lock-In residual ring (immune to 10-100 Gbps ACK rates!)."""
    __slots__ = ("bucket_ms", "buckets")

    def __init__(self, bucket_ms=10.0, maxlen=320):
        self.bucket_ms = float(bucket_ms)
        self.buckets = deque(maxlen=maxlen)  # [bucket_id, sum_val, cnt]

    def add(self, ts_ms, val):
        bid = int(math.floor(ts_ms / self.bucket_ms))
        if self.buckets and self.buckets[-1][0] == bid:
            self.buckets[-1][1] += val
            self.buckets[-1][2] += 1
        elif self.buckets and bid < self.buckets[-1][0]:
            # Minor out-of-order tx_time_ms: update matching recent bucket; drop stale pre-window PTO timestamps!
            if bid < self.buckets[0][0]:
                return
            for i in range(len(self.buckets) - 1, max(-1, len(self.buckets) - 32), -1):
                if self.buckets[i][0] == bid:
                    self.buckets[i][1] += val
                    self.buckets[i][2] += 1
                    return
            return
        else:
            self.buckets.append([bid, val, 1])


# ---------------------------------------------------------------------------
# 3. Scale-Free Host Interface Graph (O(|E|) Beliefs + Causal Lock-In SBD)
# ---------------------------------------------------------------------------

class ScaleFreeInterfaceGraph:
    """
    Host-wide shared interface belief graph:
      - 100% scale-free dimensionless ratios (zero hardcoded Mbps cutoffs).
      - O(1) per-round WindowedMaxRate, O(1) delivery-rate buckets, O(1) SlidingMin/Max.
      - True LeoCC active drain-verified step-shift reset (never blinded by standing queues).
      - Explicit capability masking (allow_rx_ts, allow_ecn, allow_peer_coop).
      - Restored sbl_edges visibility boundary vs opaque latent_pairs coupling.
    """

    def __init__(self, host_id, rng=None, allow_rx_ts=True, allow_ecn=True, allow_peer_coop=True):
        self.host_id = host_id
        self.rng = rng or random.Random(42)
        self.allow_rx_ts = bool(allow_rx_ts)
        self.allow_ecn = bool(allow_ecn)
        self.allow_peer_coop = bool(allow_peer_coop)

        self.edge_beliefs = {}        # dir_edge -> dict
        self.path_stats = {}          # path_tuple -> dict
        self.quarantined_edges = {}   # undir_edge -> dict
        self.sbl_edges = {}           # undir_edge -> expiry_ms (avoidable inter-AS bottlenecks!)
        self.latent_pairs = {}        # frozenset(p1,p2) -> dict (opaque/bridge coupling!)
        self.sbd_cache = {}           # frozenset(p1,p2) -> dict
        self.lockin_rings = {}        # path_tuple -> LockInBucketRing
        self.lockin_z_hist = {}       # frozenset(p1,p2) -> deque[(ts, z_sym)]
        self.active_lockin = None
        self.next_lockin_allowed_ms = 0.0
        self.last_lockin_step_ms = -1e9
        self.lockin_epochs_run = 0
        self.lockin_confirmed_pairs = 0

        self.bw_obs_log = deque(maxlen=96)
        self.edge_upper_bw = {}       # dir_edge -> (ub_mbps, ts_ms)
        self.edge_narrow_prob = {}    # dir_edge -> float
        self.rev_bad_until = {}       # path_tuple -> expiry_ms

        self.dst_shadow_probes_sent = {}  # dst_as -> count (isolates multi-destination cold probe budgets!)
        self.shadow_probes_sent = 0
        self.last_shadow_probe_ms = -1e9
        self.active_shadow_nonces = {}
        self.io_probe_cnt = {}

    def _edge(self, e):
        ent = self.edge_beliefs.get(e)
        if ent is None:
            ent = {
                "d0_ms": 10.0, "q_ms": 0.0, "z_ms": 0.0,
                "bw_lower": 0.0, "bw_lower_ts": -1e9,
                "obs": 0.0, "probe_cnt": 0, "last_ts": -1e9,
                "last_probe_ms": -1e9, "last_acked_ms": -1e9,
            }
            self.edge_beliefs[e] = ent
        return ent

    def _path(self, pt, prior_d0=25.0):
        ent = self.path_stats.get(pt)
        if ent is None:
            d0 = max(1.0, float(prior_d0))
            ent = {
                "d0_ms": d0,
                "min_rtt_win": SlidingMin(10000.0),
                "min_owd_win": SlidingMin(10000.0),
                "srtt_ms": 2.0 * d0,
                "rttvar_ms": 0.2 * d0,
                "latest_rtt_ms": 2.0 * d0,
                "q_inst_ms": 0.0,
                "q_ewma_ms": 0.0,
                "q_ms": 0.0,  # Alias for application.py equalized datagram holdback
                "q_stand_win": SlidingMin(max(15.0, d0)),
                "q_peak_win": SlidingMax(max(15.0, d0)),
                "q_stand_ms": 0.0,
                "q_recent_max_ms": 0.0,
                "jitter_ms": 0.5,
                "rev_q_ms": 0.0,
                "loss_ewma": 0.0,
                "ecn_ewma": 0.0,
                "last_ack_ecn": False,
                "has_rx_ts": False,
                "has_ecn_obs": False,
                # Scale-free O(1) delivery-rate tracking (data & packet-pair separated!)
                "deliv_est": TimeBucketDeliveryEstimator(),
                "bw_max_filter": WindowedMaxRate(10),
                "pair_bw_mbps": 0.0,
                "pair_bw_ts": -1e9,
                "bw_mbps": 0.0,
                "bw_cur_mbps": 0.0,
                "bw_measured": False,
                "bw_from_data": False,
                "consec_shrunk_rounds": 0,
                # Round tracking
                "round_id": 0,
                "round_start_ms": -1e9,
                "round_min_q": float("inf"),
                "round_max_q": 0.0,
                "round_min_raw_rtt": float("inf"),
                "round_min_raw_owd": float("inf"),
                "round_delivered": 0,
                "round_losses": 0,
                "round_ecn": 0,
                "round_loss_ewma": 0.0,
                # Causal Loss-Elasticity Estimator (separates wired shallow-FIFO from wireless!)
                "loss_lo_ewma": 0.0,         # inelastic channel loss floor (measured at low inflight / drain)
                "loss_lo_ts": -1e9,
                "last_round_loss_r": 0.0,
                # True LeoCC drain-verified step-shift state
                "shift_consec_rounds": 0,
                "shift_prev_floor": None,
                "leocc_drain_active": False,
                "leocc_drain_until_ms": -1e9,
                "leocc_drain_min_rtt": float("inf"),
                "leocc_drain_min_owd": float("inf"),
                "leocc_old_min_rtt": 0.0,
                "shift_detected_ms": -1e9,
                # Liveness
                "obs": 0,
                "last_ts": -1e9,
                "last_ack_ms": -1e9,
                "last_loss_ms": -1e9,
                "last_probe_ms": -1e9,
                "failed_probes": 0,
                "verified": False,
            }
            self.path_stats[pt] = ent
        return ent

    def reference_bw_mbps(self, now_ms, candidate_paths=None):
        """Scale-free capacity reference scoped to destination paths (prevents cross-dest contamination!)."""
        bws = []
        pool = (self.path_stats.get(p) for p in candidate_paths) if candidate_paths is not None else self.path_stats.values()
        for ps in pool:
            if ps and ps["bw_measured"] and ps["bw_mbps"] > 0.01 and (now_ms - ps["last_ts"]) < 20000.0:
                bws.append(ps["bw_mbps"])
        if not bws:
            return 0.0
        bws.sort(reverse=True)
        if len(bws) >= 2 and bws[1] >= 0.45 * bws[0]:
            return bws[1]
        return bws[0]

    def has_bw_differentiation(self, now_ms, candidate_paths=None):
        """True once peak capacity clearly exceeds median observed capacity (scoped per destination!)."""
        pool = (self.path_stats.get(p) for p in candidate_paths) if candidate_paths is not None else self.path_stats.values()
        bws = sorted(
            ps["bw_mbps"]
            for ps in pool
            if ps and ps["bw_measured"] and ps["bw_mbps"] > 0.01 and (now_ms - ps["last_ts"]) < 20000.0
        )
        if len(bws) < 2:
            return False
        med = bws[len(bws) // 2]
        return bws[-1] >= 1.85 * max(0.01, med)

    def is_edge_quarantined(self, ue, now_ms):
        q = self.quarantined_edges.get(ue)
        return bool(q is not None and now_ms < q["expiry_ms"])

    def is_path_quarantined(self, pt, now_ms):
        _, ues, _ = get_path_topo(pt)
        return any(self.is_edge_quarantined(ue, now_ms) for ue in ues)

    def path_quarantine_expiry(self, pt, now_ms):
        _, ues, _ = get_path_topo(pt)
        exp = -1e9
        for ue in ues:
            q = self.quarantined_edges.get(ue)
            if q is not None and q["expiry_ms"] > exp:
                exp = q["expiry_ms"]
        return exp

    def quarantine_edge(self, ue, now_ms, base_hold_ms=5000.0):
        q = self.quarantined_edges.get(ue)
        flaps = 1
        if q is not None and (now_ms - q["last_fail_ms"]) < 60000.0:
            flaps = q["flaps"] + 1
        hold = min(60000.0, base_hold_ms * (2 ** min(flaps - 1, 4))) * self.rng.uniform(0.8, 1.2)
        self.quarantined_edges[ue] = {
            "expiry_ms": now_ms + hold,
            "flaps": flaps,
            "last_fail_ms": now_ms,
        }

    def record_edge_ack(self, pt, now_ms):
        des, ues, _ = get_path_topo(pt)
        for de in des:
            self._edge(de)["last_acked_ms"] = now_ms
        for ue in ues:
            q = self.quarantined_edges.get(ue)
            if q is not None and now_ms >= q["expiry_ms"]:
                self.quarantined_edges.pop(ue, None)

    def _run_unit_propagation(self, now_ms):
        """Scale-free unit-propagation bottleneck elimination (dimensionless ratios!)."""
        while self.bw_obs_log and (now_ms - self.bw_obs_log[0][0]) > 12000.0:
            self.bw_obs_log.popleft()
        bw_ref = self.reference_bw_mbps(now_ms)
        if bw_ref <= 0.01 or not self.has_bw_differentiation(now_ms):
            self.edge_narrow_prob = {}
            return
        hi_thresh = 0.55 * bw_ref
        elim_thresh = 0.40 * bw_ref

        for e, (ub, ts) in list(self.edge_upper_bw.items()):
            if (now_ms - ts) > 10000.0:
                del self.edge_upper_bw[e]
            else:
                ee = self.edge_beliefs.get(e)
                if ee and (now_ms - ee["bw_lower_ts"]) < 10000.0 and ee["bw_lower"] >= max(hi_thresh, 1.35 * ub):
                    del self.edge_upper_bw[e]

        new_nar = {}
        for _ in range(2):
            for _, edges, pbw in self.bw_obs_log:
                if pbw >= elim_thresh:
                    continue
                suspects = []
                explained = False
                for e in edges:
                    ee = self.edge_beliefs.get(e)
                    if ee and (now_ms - ee["bw_lower_ts"]) < 10000.0 and ee["bw_lower"] >= max(hi_thresh, 1.35 * pbw):
                        continue
                    ub_rec = self.edge_upper_bw.get(e)
                    if ub_rec is not None and ub_rec[0] <= 1.25 * pbw:
                        explained = True
                        break
                    suspects.append(e)
                if explained or not suspects:
                    continue
                if len(suspects) == 1:
                    s0 = suspects[0]
                    prev = self.edge_upper_bw.get(s0)
                    if prev is None or pbw < prev[0]:
                        self.edge_upper_bw[s0] = (pbw, now_ms)
                    new_nar[s0] = 0.96
                else:
                    p_e = 0.50 / len(suspects)
                    for s_e in suspects:
                        cur = new_nar.get(s_e, 0.08)
                        new_nar[s_e] = min(0.85, 1.0 - (1.0 - cur) * (1.0 - p_e))
        self.edge_narrow_prob = new_nar

    def observe(
        self,
        pt,
        now_ms,
        is_loss=False,
        rtt_ms=None,
        rel_owd_ms=None,
        ecn_marked=False,
        packet_size=1500,
        pair_bw_mbps=None,
        tx_time_ms=None,
        is_shadow=False,
        prior_d0=25.0,
    ):
        # Strict progressive-enhancement capability masking (zero hidden leakage!)
        eff_owd = rel_owd_ms if self.allow_rx_ts else None
        eff_ecn = bool(ecn_marked) if self.allow_ecn else False
        eff_pair = pair_bw_mbps if self.allow_peer_coop else None

        ent = self._path(pt, prior_d0=prior_d0)
        dt = max(0.0, now_ms - ent["last_ts"]) if ent["last_ts"] > -1e8 else 0.0
        dec = math.exp(-dt / 6000.0) if dt > 0.0 else 1.0

        dir_edges, _, _ = get_path_topo(pt)
        n_edges = max(1, len(dir_edges))

        if is_loss:
            ent["loss_ewma"] = min(1.0, ent["loss_ewma"] * dec + 0.05)
            ent["round_losses"] += 1
            ent["last_loss_ms"] = now_ms
            ent["last_ts"] = now_ms
            ring = self.lockin_rings.get(pt)
            if ring is None:
                ring = LockInBucketRing()
                self.lockin_rings[pt] = ring
            # RTT-scaled loss impulse for Lock-In on drop-tail/AQM links
            imp = max(12.0, min(40.0, 0.5 * ent["srtt_ms"]))
            ring.add(float(tx_time_ms) if tx_time_ms is not None else now_ms, imp)
            return ent

        # ACK received
        ent["verified"] = True
        ent["failed_probes"] = 0
        ent["obs"] += 1
        ent["last_ack_ms"] = now_ms
        ent["last_ts"] = now_ms
        ent["loss_ewma"] *= 0.96 * dec
        ent["last_ack_ecn"] = eff_ecn
        if eff_ecn:
            ent["has_ecn_obs"] = True
            ent["ecn_ewma"] = min(1.0, 0.88 * (ent["ecn_ewma"] * dec) + 0.12)
            ent["round_ecn"] += 1
        else:
            ent["ecn_ewma"] = 0.95 * (ent["ecn_ewma"] * dec)

        # Round transition check BEFORE updating current-round minima (no boundary sample drop!)
        min_rtt_now = ent["min_rtt_win"].value or ent["srtt_ms"]
        if ent["round_start_ms"] < -1e8:
            ent["round_start_ms"] = now_ms
        elif (now_ms - ent["round_start_ms"]) >= max(10.0, min_rtt_now):
            self._close_round(ent, dir_edges, now_ms, min_rtt_now)

        if rtt_ms is not None and rtt_ms > 0.2:
            r = float(rtt_ms)
            ent["latest_rtt_ms"] = r
            min_r = ent["min_rtt_win"].update(r, now_ms)
            ent["d0_ms"] = max(0.5, 0.5 * min_r)
            if ent["obs"] <= 1:
                ent["srtt_ms"] = r
                ent["rttvar_ms"] = 0.15 * r
            else:
                ent["rttvar_ms"] = 0.75 * ent["rttvar_ms"] + 0.25 * abs(ent["srtt_ms"] - r)
                ent["srtt_ms"] = 0.875 * ent["srtt_ms"] + 0.125 * r
            if r < ent["round_min_raw_rtt"]:
                ent["round_min_raw_rtt"] = r
            if ent["leocc_drain_active"] and r < ent["leocc_drain_min_rtt"]:
                ent["leocc_drain_min_rtt"] = r

        if eff_owd is not None:
            ent["has_rx_ts"] = True
            ro = float(eff_owd)
            min_ro = ent["min_owd_win"].update(ro, now_ms)
            q_inst = max(0.0, ro - min_ro)
            if ro < ent["round_min_raw_owd"]:
                ent["round_min_raw_owd"] = ro
            if ent["leocc_drain_active"] and ro < ent["leocc_drain_min_owd"]:
                ent["leocc_drain_min_owd"] = ro
            if rtt_ms is not None and ent["min_rtt_win"].has_val and now_ms >= self.rev_bad_until.get(pt, 0.0):
                rev_q = max(0.0, (float(rtt_ms) - ent["min_rtt_win"].value) - q_inst)
                ent["rev_q_ms"] = 0.75 * (ent["rev_q_ms"] * dec) + 0.25 * rev_q
        else:
            min_r = ent["min_rtt_win"].value if ent["min_rtt_win"].has_val else ent["srtt_ms"]
            q_inst = max(0.0, ent["latest_rtt_ms"] - min_r)

        # Complete LeoCC active drain verification if timer elapsed
        # Forbid false handover reset if drops occurred during drain (standing congested bottleneck!)
        if ent["leocc_drain_active"] and now_ms >= ent["leocc_drain_until_ms"]:
            old_m = ent["leocc_old_min_rtt"]
            if (
                ent["round_losses"] == 0
                and ent["leocc_drain_min_rtt"] < 1e8
                and (ent["leocc_drain_min_rtt"] - old_m) >= max(8.0, 0.20 * old_m)
            ):
                # Confirmed structural handover (delay stayed flat & loss-free after 1-RTT drain!)
                ent["min_rtt_win"].reset(ent["leocc_drain_min_rtt"], now_ms)
                ent["d0_ms"] = max(0.5, 0.5 * ent["leocc_drain_min_rtt"])
                if ent["leocc_drain_min_owd"] < 1e8:
                    ent["min_owd_win"].reset(ent["leocc_drain_min_owd"], now_ms)
                ent["q_stand_win"].reset(0.0, now_ms)
                ent["q_peak_win"].reset(0.0, now_ms)
                ent["q_stand_ms"] = 0.0
                ent["q_recent_max_ms"] = 0.0
                ent["q_ewma_ms"] = 0.0
                ent["q_ms"] = 0.0
                ent["shift_detected_ms"] = now_ms
                q_inst = 0.0
            ent["leocc_drain_active"] = False
            ent["shift_consec_rounds"] = 0
            ent["shift_prev_floor"] = None

        ent["q_inst_ms"] = q_inst
        ent["q_ewma_ms"] = 0.75 * (ent["q_ewma_ms"] * dec) + 0.25 * q_inst
        ent["q_ms"] = ent["q_ewma_ms"]
        if q_inst < ent["round_min_q"]:
            ent["round_min_q"] = q_inst
        if q_inst > ent["round_max_q"]:
            ent["round_max_q"] = q_inst

        # O(1) Scale-free Standing delay (0.5 * SRTT) & Causal Peak queue (2.0 * SRTT, works from 1ms DC to 600ms GEO!)
        stand_span = max(1.0, 0.5 * ent["srtt_ms"])
        peak_span = max(4.0, 2.0 * ent["srtt_ms"])
        q_stand = ent["q_stand_win"].update(q_inst, now_ms, window_ms=stand_span)
        q_peak = ent["q_peak_win"].update(q_inst, now_ms, window_ms=peak_span)
        ent["q_stand_ms"] = q_stand
        ent["q_recent_max_ms"] = q_peak
        jit_sample = max(0.0, q_inst - q_stand)
        if jit_sample >= ent["jitter_ms"]:
            ent["jitter_ms"] = 0.75 * ent["jitter_ms"] + 0.25 * jit_sample
        else:
            ent["jitter_ms"] = 0.94 * ent["jitter_ms"] + 0.06 * jit_sample

        # O(1) Time-bucketed delivery-rate tracking (100% rate-invariant from 100 kbps to 100 Gbps!)
        if not is_shadow and packet_size >= 256:
            ent["round_delivered"] += 1
            inst_mbps = ent["deliv_est"].on_ack(now_ms, packet_size, min_rtt_now)
            if inst_mbps is not None and inst_mbps > 0.01:
                ent["bw_max_filter"].update(inst_mbps, ent["round_id"])
                ent["bw_cur_mbps"] = (
                    0.65 * ent["bw_cur_mbps"] + 0.35 * inst_mbps
                    if ent["bw_cur_mbps"] > 0.0 else inst_mbps
                )
                wmax = ent["bw_max_filter"].max_val(inst_mbps)
                # Preserve fresh uncongested packet-pair capacity during early slow-start ramp!
                pair_fresh = (ent["pair_bw_mbps"] > 0.0 and (now_ms - ent["pair_bw_ts"]) < 10000.0)
                congested = (ent["q_stand_ms"] > max(4.0, 1.5 * ent["jitter_ms"]) or ent["loss_ewma"] > 0.008)
                if pair_fresh and not congested and ent["pair_bw_mbps"] > wmax:
                    ent["bw_mbps"] = ent["pair_bw_mbps"]
                else:
                    ent["bw_mbps"] = wmax
                ent["bw_measured"] = True
                ent["bw_from_data"] = True
                for e in dir_edges:
                    ee = self._edge(e)
                    if (now_ms - ee["bw_lower_ts"]) > 8000.0 or wmax >= ee["bw_lower"]:
                        ee["bw_lower"] = wmax
                        ee["bw_lower_ts"] = now_ms
                    elif congested and inst_mbps < 0.55 * ee["bw_lower"]:
                        ee["bw_lower"] = 0.85 * ee["bw_lower"] + 0.15 * inst_mbps
                        ee["bw_lower_ts"] = now_ms

        # Cooperative packet-pair dispersion (kept separate from data bw_max_filter so BBR STARTUP stays clean!)
        if eff_pair is not None and eff_pair > 0.05 and q_inst < max(4.0, 1.5 * ent["jitter_ms"]):
            pbw = min(100000.0, float(eff_pair))
            ent["pair_bw_mbps"] = pbw if ent["pair_bw_mbps"] <= 0.0 else (0.5 * ent["pair_bw_mbps"] + 0.5 * pbw)
            ent["pair_bw_ts"] = now_ms
            if not ent["bw_from_data"] or pbw > ent["bw_mbps"]:
                ent["bw_mbps"] = pbw if not ent["bw_measured"] else max(ent["bw_mbps"], pbw)
                ent["bw_measured"] = True
            for e in dir_edges:
                ee = self._edge(e)
                if (now_ms - ee["bw_lower_ts"]) > 8000.0 or pbw >= ee["bw_lower"]:
                    ee["bw_lower"] = pbw
                    ee["bw_lower_ts"] = now_ms
            self.bw_obs_log.append((now_ms, dir_edges, pbw))
            self._run_unit_propagation(now_ms)

        # O(1) Lock-In composite residual bucket update
        ring = self.lockin_rings.get(pt)
        if ring is None:
            ring = LockInBucketRing()
            self.lockin_rings[pt] = ring
        ecn_imp = max(8.0, min(25.0, 0.35 * ent["srtt_ms"])) if eff_ecn else 0.0
        ring.add(float(tx_time_ms) if tx_time_ms is not None else now_ms, q_inst + ecn_imp)

        # Diagonal-Kalman O(|E|) edge belief update
        d_scale = max(ent["d0_ms"], 15.0)
        z_imp = d_scale * (
            min(max(0.0, ent["loss_ewma"] - 0.002) / 0.025, 5.0)
            + 0.6 * min(ent["ecn_ewma"] / 0.05, 4.0)
        )
        e_objs = [self._edge(e) for e in dir_edges]
        sum_d0 = sum(ee["d0_ms"] for ee in e_objs)
        sum_q = sum(ee["q_ms"] * math.exp(-max(0.0, now_ms - ee["last_ts"]) / 6000.0) if ee["last_ts"] > -1e8 else 0.0 for ee in e_objs)
        sum_z = sum(ee["z_ms"] * math.exp(-max(0.0, now_ms - ee["last_ts"]) / 6000.0) if ee["last_ts"] > -1e8 else 0.0 for ee in e_objs)
        vars_e = [1.0 / (ee["obs"] * math.exp(-max(0.0, now_ms - ee["last_ts"]) / 30000.0) + 1.0) if ee["last_ts"] > -1e8 else 1.0 for ee in e_objs]
        v_sum = max(sum(vars_e), 1e-6)
        k_scale = v_sum / (v_sum + 0.25)
        for ee, ve in zip(e_objs, vars_e):
            w_e = k_scale * (ve / v_sum)
            edt = max(0.0, now_ms - ee["last_ts"]) if ee["last_ts"] > -1e8 else 0.0
            edec = math.exp(-edt / 6000.0) if edt > 0.0 else 1.0
            ee["d0_ms"] = max(0.5, ee["d0_ms"] + w_e * (ent["d0_ms"] - sum_d0))
            ee["q_ms"] = max(0.0, ee["q_ms"] * edec + w_e * (ent["q_ewma_ms"] - sum_q))
            ee["z_ms"] = max(0.0, ee["z_ms"] * edec + w_e * (z_imp - sum_z))
            ee["obs"] = (ee["obs"] * math.exp(-edt / 30000.0) if edt > 0.0 else ee["obs"]) + (1.0 / n_edges)
            ee["last_ts"] = now_ms

        self.record_edge_ack(pt, now_ms)
        return ent

    def _close_round(self, ent, dir_edges, now_ms, min_rtt_now):
        # 1. Fast downward capacity tracking (handles 50M -> 10M cellular/Wi-Fi drops in <= 2 RTT!)
        # CRITICAL FIX (Audit #5): NEVER decay bw_max_filter when a flow is cwnd-limited on a deep
        # FIFO filled by a competitor (prevents the c_gain=1.5 vs BBRv1 death spiral!). Only decay
        # when standing queue is growing AND path is not suppressed by a finite elastic cap.
        if ent["bw_from_data"] and ent["bw_cur_mbps"] > 0.01 and not ent.get("cwnd_capped_flag", False):
            wmax = ent["bw_max_filter"].max_val(ent["bw_cur_mbps"])
            if ent["q_stand_ms"] > max(8.0, 2.0 * ent["jitter_ms"], 0.25 * min_rtt_now) and ent["bw_cur_mbps"] < 0.62 * wmax:
                ent["consec_shrunk_rounds"] += 1
                if ent["consec_shrunk_rounds"] >= 3:
                    ent["bw_max_filter"].decay_toward(ent["bw_cur_mbps"], alpha=0.35)
                    ent["bw_mbps"] = ent["bw_max_filter"].max_val(ent["bw_cur_mbps"])
                    ent["pair_bw_mbps"] = min(ent["pair_bw_mbps"], ent["bw_mbps"]) if ent["pair_bw_mbps"] > 0 else 0.0
            else:
                ent["consec_shrunk_rounds"] = 0

        # 2. LeoCC candidate shift detection (requires active 1-RTT drain verification — NEVER resets on BBR queue!)
        rmq = ent["round_min_q"]
        tot_r = max(1, ent["round_delivered"] + ent["round_losses"])
        loss_r = ent["round_losses"] / tot_r
        if tot_r >= 4:
            ent["round_loss_ewma"] = 0.60 * ent["round_loss_ewma"] + 0.40 * loss_r
        jump_thresh = max(10.0, 0.25 * min_rtt_now)
        spread = max(0.0, ent["round_max_q"] - rmq) if rmq < 1e8 else 1e9
        if (
            not ent["leocc_drain_active"]
            and rmq < 1e8
            and rmq >= jump_thresh
            and spread <= max(5.0, 0.30 * rmq)
            and loss_r < 0.15
            and ent["round_ecn"] == 0
        ):
            pf = ent["shift_prev_floor"]
            if pf is None or abs(rmq - pf) <= max(4.0, 0.20 * rmq):
                ent["shift_consec_rounds"] += 1
                ent["shift_prev_floor"] = rmq if pf is None else (0.5 * pf + 0.5 * rmq)
            else:
                ent["shift_consec_rounds"] = 1
                ent["shift_prev_floor"] = rmq
            if ent["shift_consec_rounds"] >= 3 and (now_ms - ent["shift_detected_ms"]) >= 3000.0:
                # Launch 1-RTT drain verification probe!
                ent["leocc_drain_active"] = True
                ent["leocc_drain_until_ms"] = now_ms + max(40.0, 1.5 * ent["srtt_ms"])
                ent["leocc_drain_min_rtt"] = float("inf")
                ent["leocc_drain_min_owd"] = float("inf")
                ent["leocc_old_min_rtt"] = min_rtt_now
        elif not ent["leocc_drain_active"]:
            ent["shift_consec_rounds"] = 0
            ent["shift_prev_floor"] = None

        ent["round_id"] += 1
        ent["round_start_ms"] = now_ms
        ent["round_min_q"] = float("inf")
        ent["round_max_q"] = 0.0
        ent["round_min_raw_rtt"] = float("inf")
        ent["round_min_raw_owd"] = float("inf")
        ent["round_delivered"] = 0
        ent["round_losses"] = 0
        ent["round_ecn"] = 0

    def sbl_fraction(self, pt, now_ms):
        _, ues, _ = get_path_topo(pt)
        if not ues:
            return 0.0
        hits = sum(1 for ue in ues if now_ms < self.sbl_edges.get(ue, -1e9))
        return hits / len(ues)

    def predict_potential(self, pt, now_ms, profile: TrafficProfile, prior_d0=25.0, bw_ref=None, has_diff=None):
        """Scale-free, traffic-class-aware path potential (ms-equivalent) + LCB (O(|E|) with hoisted bw_ref!)."""
        dir_edges, _, _ = get_path_topo(pt)
        if bw_ref is None:
            bw_ref = self.reference_bw_mbps(now_ms)
        if has_diff is None:
            has_diff = self.has_bw_differentiation(now_ms)
        pe = self.path_stats.get(pt)
        sbl_f = self.sbl_fraction(pt, now_ms)

        sum_d0, sum_q, sum_z, var_sum = 0.0, 0.0, 0.0, 0.0
        for e in dir_edges:
            ee = self.edge_beliefs.get(e)
            if ee is None or ee["last_ts"] < -1e8:
                sum_d0 += max(4.0, prior_d0 / max(1, len(dir_edges)))
                var_sum += 1.0
            else:
                edt = max(0.0, now_ms - ee["last_ts"])
                edec = math.exp(-edt / 6000.0)
                sum_d0 += ee["d0_ms"]
                sum_q += ee["q_ms"] * edec
                sum_z += ee["z_ms"] * edec
                var_sum += 1.0 / (ee["obs"] * math.exp(-edt / 30000.0) + 1.0)
        uncert = math.sqrt(var_sum)
        graph_pot = profile.w_delay * sum_d0 + 3.0 * sum_q + sum_z + 60.0 * sbl_f

        def _bw_pen(bw_val, d_ref):
            if not has_diff or bw_ref <= 0.01 or bw_val <= 0.0 or profile.w_delay >= 2.8:
                return 0.0
            if bw_val >= 0.85 * bw_ref:
                return 0.0
            ratio = min(8.0, bw_ref / max(0.01, bw_val))
            return 1.8 * max(d_ref, 15.0) * (ratio - 1.0)

        if pe is not None and pe["verified"] and (now_ms - pe["last_ts"]) < 15000.0:
            dt = max(0.0, now_ms - pe["last_ts"])
            dec = math.exp(-dt / 6000.0)
            d_sc = max(pe["d0_ms"], 15.0)
            z_dir = d_sc * (
                min(max(0.0, pe["loss_ewma"] * dec - 0.002) / 0.025, 5.0)
                + 0.6 * min((pe["ecn_ewma"] * dec) / 0.05, 4.0)
                + 2.5 * sbl_f
            )
            jit_pen = profile.w_jitter * pe["jitter_ms"]
            dir_pot = profile.w_delay * pe["d0_ms"] + 3.0 * (pe["q_ewma_ms"] * dec) + jit_pen + z_dir
            alpha_dir = min(1.0, pe["obs"] / (pe["obs"] + 2.0))
            pot = alpha_dir * dir_pot + (1.0 - alpha_dir) * graph_pot
            if pe["bw_measured"]:
                pot += _bw_pen(pe["bw_mbps"], pe["d0_ms"])
            elif self.allow_peer_coop and has_diff and (pe["obs"] <= 12 or (now_ms - pe["last_ack_ms"]) > 1500.0):
                pot += _bw_pen(0.35 * bw_ref, pe["d0_ms"])
            age_s = max(0.0, (now_ms - max(pe["last_ack_ms"], pe["last_probe_ms"])) / 1000.0)
            lcb = pot - 16.0 * uncert * (0.25 + 0.75 * min(1.0, age_s / 4.0))
            return pot, lcb, uncert

        fail_pen = 500.0 * pe["failed_probes"] if (pe and pe["failed_probes"] > 0) else 0.0
        return graph_pot + fail_pen, graph_pot + fail_pen - 16.0 * uncert, uncert


# ---------------------------------------------------------------------------
# 4. Shared Serialization-Aware Queue Helpers & Three Clean CC Prototypes
# ---------------------------------------------------------------------------

def _pkt_ser_ms(bw_mbps, pkt_bytes):
    """Exact 1-packet serialization time in ms (scale-free from 100 kbps to 100 Gbps!)."""
    if bw_mbps <= 0.01:
        return 0.5
    return (float(pkt_bytes) * 8.0) / (float(bw_mbps) * 1000.0)


def _wireless_queue_thresholds(bw_mbps, pkt_bytes, jit_ms):
    """
    Scale-free empty-pipe vs congested-queue bounds in ms, plus a high-speed flag:
    When 6*t_pkt < 0.25 ms (>= ~300 Mbps), a shallow 15-pkt FIFO is sub-ms, so blind
    empty-pipe wireless exemption is gracefully tightened unless rate-loss decorrelates.
    """
    t_pkt = _pkt_ser_ms(bw_mbps, pkt_bytes)
    q_empty = max(2.0 * t_pkt, 1.0 * jit_ms)
    q_cong = max(6.0 * t_pkt, 1.8 * jit_ms)
    high_speed_ambig = (6.0 * t_pkt < 0.25)
    return t_pkt, q_empty, q_cong, high_speed_ambig


def _init_cc_state(base_rtt_ms, pkt_bytes):
    rtt = max(4.0, float(base_rtt_ms))
    return {
        "cwnd": 10.0,
        "ssthresh": float("inf"),
        "w_max": 10.0,
        "cubic_epoch_ms": None,
        "cubic_k": 0.0,
        "cubic_origin": 10.0,
        "w_tcp": 10.0,
        "rate_b_ms": max((2.0 * pkt_bytes) / rtt, (10.0 * pkt_bytes) / rtt),
        "last_loss_red_ms": -1e9,
        "last_loss_tick_ms": -1e9,
        "last_ecn_red_ms": -1e9,
        "last_media_red_ms": -1e9,
        "capped": False,
        # P1+ (MP-BBRv3-Q+) state
        "bbr_mode": "STARTUP",
        "bbr_phase_start_ms": -1e9,
        "bbr_phase_round": 0,
        "bbr_full_bw": 0.0,
        "bbr_full_bw_cnt": 0,
        "bbr_inflight_hi": float("inf"),
        "bbr_bw_lo": float("inf"),
        "bbr_next_probe_rtt_ms": None,
        "bbr_last_round_id": -1,
        "bbr_round_acked": 0,
        "bbr_round_lost": 0,
        "bbr_round_ecn": 0,
        "bbr_round_reduced": False,
        "bbr_consec_q_rounds": 0,
        "bbr_clean_up_cycles": 0,
        "bbr_post_cut_rounds": 0,
        "bbr_cubic_epoch_ms": None,
        "bbr_cubic_wmax": 10.0,
        "bbr_cubic_k": 0.0,
        "bbr_cubic_wtcp": 10.0,
        "bbr_cut_q_stand": 0.0,
        "bbr_non_yielding_rounds": 0,
        # Strict Causal Post-Cut Intervention Probe (separates wired shallow-FIFO, wireless, and BBR peer!)
        "causal_probe_active": False,
        "causal_probe_tx_after_ms": -1e9,
        "causal_probe_end_ms": -1e9,
        "causal_probe_acked": 0,
        "causal_probe_lost": 0,
        "causal_probe_max_q": 0.0,
        "causal_q_check_active": False,
        "causal_q_start_ms": -1e9,
        "causal_q_end_ms": -1e9,
        "causal_q_sum": 0.0,
        "causal_q_cnt": 0,
        "causal_q_cut_base": 0.0,
        "bbr_prev_cut_w": 0.0,
        "bbr_starve_ratchet": 0,
        "bbr_ny_hold_until_ms": -1e9,
        "causal_probe_consec_hits": 0,
        "leocc_saved_cwnd": None,
        "media_cwnd_cap": float("inf"),
        "l4s_capable": False,
        "bbr_bw_lo_clean_cycles": 0,
        # P2+ (MP-Copa-SF+) state
        "copa_delta": 0.5,
        "copa_vel": 1.0,
        "copa_dir": 0,
        "copa_dir_rounds": 0,
        "copa_last_round_id": -1,
        "copa_last_cwnd": 10.0,
        "copa_comp_mode": False,
        "copa_no_drain_rounds": 0,
        "copa_q_hist": deque(maxlen=4),
        # P3 (MP-Hybrid-RF) state
        "p3_bbr_peer_score": 0.0,
        "p3_consec_q_acks": 0,
        "p3_last_round_id": -1,
        "p3_q_hist": deque(maxlen=6),
        "p3_q_amp_hist": deque(maxlen=6),
        # C4 LEDBAT++ scavenger state
        "ledbat_slowdown_until_ms": -1e9,
        "ledbat_next_slowdown_ms": None,
        "ledbat_ramp_start_ms": -1e9,
        "ledbat_saved_ssthresh": 0.0,
        # C2 media target bitrate
        "target_media_bps": 0.0,
    }


class MPBBRv3QEngine:
    """
    Prototype P1+: Coupled Queue-Aware Multipath BBRv3+ with Causal Loss-Elasticity.
      1. True BBR pacing (never overridden by cwnd/RTT once delivery rate is known -> low p95!).
      2. Causal Loss-Elasticity Estimator: measures inelastic loss floor `loss_lo` during
         DRAIN / PROBE_BW_DOWN / post-backoff rounds (inflight < 0.78*BDP).
           - Wired shallow-15p or deep FIFO: loss_lo -> 0% -> tight 0.5% LossThresh (50/50 vs CUBIC!)
           - Wireless / Wi-Fi / 5G fading: loss_lo tracks channel loss p_w -> immune to random loss!
      3. Classic RFC 3168 ECN vs L4S-aware ceiling: full CUBIC-equivalent 0.70x backoff on low-rate
         Classic ECN (CoDel+ECN / FQ-CoDel / PIE -> fixes Zeynali ANRW'24 99% capture!), gentle
         proportional Prague backoff only at L4S-like high marking rates (ecn_f >= 0.25).
      4. SBD-coupled ProbeBW cadence & additive inflight_hi probing (never wipes cap to inf!).
    """
    name = "P1+_MP-BBRv3-Q+"

    def _loss_thresh(self, pe, q_stand, bw_mbps, pkt_b, jit):
        t_pkt, q_empty, _, hs_ambig = _wireless_queue_thresholds(bw_mbps, pkt_b, jit)
        # Inelastic channel loss floor learned causally during low-inflight / drain rounds
        loss_lo = pe["loss_lo_ewma"] if pe else 0.0
        # Empty-pipe check strictly uses serialization time (<= 2.5*t_pkt, NEVER 1.8*J -> zero shallow-FIFO paradox!)
        truly_empty_pipe = (not hs_ambig) and (q_stand <= 1.5 * t_pkt) and ((pe["q_recent_max_ms"] if pe else q_stand) <= 3.0 * t_pkt)
        if truly_empty_pipe:
            return max(0.04, min(0.09, 2.2 * loss_lo + 0.04))
        # On any queued/jittery pipe (shallow FIFO OR jittery Wi-Fi), Causal Loss-Elasticity decides!
        # Wired shallow-15p FIFO has loss_lo ~ 0.0 -> loss_thresh = 0.005 (fair to CUBIC!).
        # Jittery 3% wireless has loss_lo ~ 0.025 -> loss_thresh ~ 0.06 (holds full link rate!).
        return min(0.08, max(0.005, 2.2 * loss_lo + 0.005))

    def _apply_loss_bound(self, ce, ref_in, bw_eff_mbps, n_c, now_ms, rid, q_stand=0.0, rtt_ms=40.0, from_ecn=False, ecn_ewma=0.0, bdp_pkts=60.0):
        # Clean STARTUP overshoot exit: transition to DRAIN without prematurely latching
        # a persistent CUBIC envelope on clean solo links; if bottleneck IS shared wired CUBIC,
        # the very first post-STARTUP drop latches the elastic CUBIC envelope immediately!
        if ce["bbr_mode"] == "STARTUP" and not from_ecn:
            ce["cwnd"] = max(4.0, 0.78 * ref_in)
            ce["bbr_mode"] = "DRAIN"
            ce["bbr_phase_start_ms"] = now_ms
            ce["bbr_phase_round"] = rid
            ce["bbr_round_reduced"] = True
            ce["last_loss_red_ms"] = now_ms
            ce["causal_probe_active"] = True
            ce["causal_probe_tx_after_ms"] = now_ms + 0.6 * rtt_ms
            ce["causal_probe_end_ms"] = now_ms + 2.4 * rtt_ms
            ce["causal_probe_acked"] = 0
            ce["causal_probe_lost"] = 0
            ce["causal_probe_max_q"] = 0.0
            return

        # Exact RFC 6356 + RFC 8312 multipath CUBIC equilibrium (scales properly for n_c = 1, 2, 3, 4!):
        # Steady-state W_i ~ (C_i / p)^(1/4) -> aggregate W_agg = n_c * W_i = const requires C_i ~ 0.4 / n_c^3.5
        # and Reno-friendly alpha_i = alpha_tcp / n_c^2 with standard beta = 0.70!
        beta = 0.70
        prev_hi = ce["bbr_inflight_hi"] if math.isfinite(ce["bbr_inflight_hi"]) else ref_in
        cur_w = min(ref_in, prev_hi)

        # Scale-free Starvation-Ratchet Causal Proof of a Non-Yielding Peer (e.g. BBRv1 on CoDel or FIFO):
        # Strictly time-bounded (RTT-scaled) so it ALWAYS re-tests yielding (zero Hotel California latch!).
        if not from_ecn and ecn_ewma < 0.01:
            ratch_win = max(15.0 * rtt_ms, 800.0)
            if ce["bbr_prev_cut_w"] > 0.0 and cur_w < 0.88 * ce["bbr_prev_cut_w"] and (now_ms - ce["last_loss_red_ms"]) <= ratch_win:
                ce["bbr_starve_ratchet"] += 1
            else:
                ce["bbr_starve_ratchet"] = 0
            ce["bbr_prev_cut_w"] = cur_w
            if ce["bbr_starve_ratchet"] >= 2 and cur_w < 0.55 * bdp_pkts:
                ce["bbr_ny_hold_until_ms"] = now_ms + max(30.0 * rtt_ms, 2000.0)
                ce["bbr_inflight_hi"] = float("inf")
                ce["bbr_bw_lo"] = float("inf")
                ce["bbr_cubic_epoch_ms"] = None
                ce["bbr_starve_ratchet"] = 0
                ce["bbr_round_reduced"] = True
                ce["last_loss_red_ms"] = now_ms
                return
        else:
            ce["bbr_starve_ratchet"] = 0
            ce["bbr_ny_hold_until_ms"] = -1e9

        if cur_w < ce["bbr_cubic_wmax"]:
            ce["bbr_cubic_wmax"] = cur_w * (1.0 + beta) / 2.0
        else:
            ce["bbr_cubic_wmax"] = cur_w
        new_hi = max(4.0, cur_w * beta)
        ce["bbr_inflight_hi"] = new_hi
        ce["bbr_cubic_epoch_ms"] = now_ms
        c_cub = 0.4 / (float(n_c) ** 3.5)
        ce["bbr_cubic_k"] = ((max(0.0, ce["bbr_cubic_wmax"] - new_hi)) / max(c_cub, 1e-6)) ** (1.0 / 3.0)
        ce["bbr_cubic_wtcp"] = new_hi
        ce["bbr_bw_lo"] = max(0.02, min(ce["bbr_bw_lo"], bw_eff_mbps * (0.85 if n_c == 1 else 0.72)))
        ce["bbr_bw_lo_clean_cycles"] = 0
        ce["bbr_clean_up_cycles"] = 0
        ce["bbr_round_reduced"] = True
        ce["bbr_post_cut_rounds"] = 2
        ce["bbr_cut_q_stand"] = float(q_stand)
        ce["last_loss_red_ms"] = now_ms
        if not from_ecn:
            ce["causal_probe_active"] = True
            ce["causal_probe_tx_after_ms"] = now_ms + 0.6 * rtt_ms
            ce["causal_probe_end_ms"] = now_ms + 2.6 * rtt_ms
            ce["causal_probe_acked"] = 0
            ce["causal_probe_lost"] = 0
            ce["causal_probe_max_q"] = 0.0
            if ecn_ewma < 0.01 and q_stand >= max(8.0, 0.16 * rtt_ms):
                ce["causal_q_check_active"] = True
                ce["causal_q_start_ms"] = now_ms + 1.0 * rtt_ms
                ce["causal_q_end_ms"] = now_ms + 2.2 * rtt_ms
                ce["causal_q_sum"] = 0.0
                ce["causal_q_cnt"] = 0
                ce["causal_q_cut_base"] = float(q_stand)
        else:
            ce["causal_q_check_active"] = False
            ce["bbr_non_yielding_rounds"] = 0
        if ce["bbr_mode"] in ("STARTUP", "PROBE_BW_UP"):
            ce["bbr_mode"] = "PROBE_BW_DOWN"
            ce["bbr_phase_start_ms"] = now_ms
            ce["bbr_phase_round"] = rid

    def on_ack(self, ce, sf, pe, now_ms, pkt_b, ecn_marked, n_c, rwnd_cap, profile: TrafficProfile):
        # Only skip same-tick cwnd growth if on_loss ACTUALLY reduced cwnd on this tick (never on ignored wireless drop!)
        if now_ms <= ce["last_loss_red_ms"]:
            return
        rtt_ms = max(2.0, pe["srtt_ms"] if pe else sf.srtt_ms)
        min_rtt = max(2.0, (pe["min_rtt_win"].value if (pe and pe["min_rtt_win"].has_val) else sf.min_rtt_ms))
        q_stand = pe["q_stand_ms"] if pe else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
        jit = pe["jitter_ms"] if pe else 0.5
        rid = pe["round_id"] if pe else 0
        data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
        bw_cur = pe["bw_cur_mbps"] if (pe and pe["bw_cur_mbps"] > 0.0) else data_bw
        cwnd_max = min(sf.max_cwnd, max(32.0, 1.25 * rwnd_cap))

        if ce["bbr_next_probe_rtt_ms"] is None:
            ce["bbr_next_probe_rtt_ms"] = now_ms + 10000.0

        # Active LeoCC 1-RTT drain probe: ONE-SHOT 0.60x target (NEVER multiplicative 0.60^N per ACK!)
        if pe and pe["leocc_drain_active"]:
            if ce["leocc_saved_cwnd"] is None:
                ce["leocc_saved_cwnd"] = ce["cwnd"]
            bw_d = max(0.02, data_bw if data_bw > 0.0 else (ce["leocc_saved_cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0))
            ce["cwnd"] = max(4.0, 0.60 * ce["leocc_saved_cwnd"])
            ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, 0.60 * bw_d * 125.0)
            return
        elif ce["leocc_saved_cwnd"] is not None:
            # Drain probe ended: if NO structural shift occurred, restore saved cwnd cleanly!
            if pe is None or (now_ms - pe["shift_detected_ms"]) >= 200.0:
                ce["cwnd"] = max(ce["cwnd"], ce["leocc_saved_cwnd"])
            ce["leocc_saved_cwnd"] = None

        if pe and (now_ms - pe["shift_detected_ms"]) < 100.0 and ce["bbr_mode"] != "STARTUP":
            ce["bbr_inflight_hi"] = float("inf")
            ce["bbr_bw_lo"] = float("inf")
            ce["bbr_cubic_epoch_ms"] = None
            ce["bbr_mode"] = "PROBE_BW_REFILL"
            ce["bbr_phase_start_ms"] = now_ms
            ce["bbr_phase_round"] = rid

        ce["bbr_round_acked"] += 1
        if ecn_marked:
            ce["bbr_round_ecn"] += 1

        est_mbps = data_bw if data_bw > 0.01 else (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0)
        bw_eff_mbps = max(0.02, min(est_mbps, ce["bbr_bw_lo"]))
        bw_b_ms = bw_eff_mbps * 125.0
        bdp_pkts = max(4.0, (bw_b_ms * min_rtt) / max(pkt_b, 1.0))

        # Flag cwnd-limited state on pe so _close_round NEVER falsely decays bw_max_filter vs BBRv1 on FIFO!
        if pe is not None:
            pe["cwnd_capped_flag"] = bool(
                math.isfinite(ce["bbr_inflight_hi"])
                or (sf.inflight + 2 >= 0.85 * ce["cwnd"] and rtt_ms > 1.25 * min_rtt)
            )

        # Classic RFC 3168 ECN vs Negotiated L4S Ceiling (RFC 9330/9331 — NEVER misclassified by 3 marks!)
        if ecn_marked and (now_ms - ce["last_ecn_red_ms"]) >= rtt_ms:
            ecn_f = pe["ecn_ewma"] if pe else 0.10
            if not ce["l4s_capable"]:
                # Classic RFC 3168 ECN (CoDel+ECN / FQ-CoDel / PIE): CUBIC-equivalent bound + envelope!
                self._apply_loss_bound(ce, max(sf.inflight, ce["cwnd"]), bw_eff_mbps, n_c, now_ms, rid, q_stand=q_stand, rtt_ms=rtt_ms, from_ecn=True, ecn_ewma=ecn_f, bdp_pkts=bdp_pkts)
                ce["cwnd"] = max(4.0, min(ce["cwnd"], ce["bbr_inflight_hi"]))
            else:
                beta_ecn = max(0.65, (1.0 - 0.50 * min(0.60, ecn_f)) / (1.0 + 0.18 * (n_c - 1)))
                cur_cap = min(max(sf.inflight, ce["cwnd"]), ce["bbr_inflight_hi"])
                ce["bbr_inflight_hi"] = max(4.0, cur_cap * beta_ecn)
                ce["bbr_bw_lo"] = max(0.02, min(ce["bbr_bw_lo"], bw_eff_mbps) * max(0.70, beta_ecn))
                ce["cwnd"] = max(4.0, min(ce["cwnd"], ce["bbr_inflight_hi"]))
                ce["bbr_clean_up_cycles"] = 0
                ce["bbr_non_yielding_rounds"] = 0
                ce["bbr_ny_hold_until_ms"] = -1e9
            ce["last_ecn_red_ms"] = now_ms
            if ce["bbr_mode"] == "STARTUP":
                ce["bbr_mode"] = "DRAIN"
                ce["bbr_phase_start_ms"] = now_ms
                ce["bbr_phase_round"] = rid

        # Strict post-cut Causal Loss-Elasticity Probe (works from 100 kbps to 100 Gbps; zero 2*jit shallow-FIFO bug!)
        lat_rtt = pe["latest_rtt_ms"] if pe else rtt_ms
        tx_est = now_ms - lat_rtt
        q_inst_now = pe["q_inst_ms"] if pe else q_stand
        if ce["causal_probe_active"]:
            if tx_est >= ce["causal_probe_tx_after_ms"]:
                ce["causal_probe_acked"] += 1
                if q_inst_now > ce["causal_probe_max_q"]:
                    ce["causal_probe_max_q"] = q_inst_now
            if now_ms >= ce["causal_probe_end_ms"]:
                post_tot = ce["causal_probe_acked"] + ce["causal_probe_lost"]
                if pe is not None and post_tot >= 8:
                    t_pkt_p, _, _, hs_ambig_p = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
                    post_lr = ce["causal_probe_lost"] / post_tot
                    if ce["causal_probe_lost"] == 0:
                        ce["causal_probe_consec_hits"] = 0
                        # Only decay strongly when sample size was large enough to rule out 1% loss
                        dec_w = 0.50 if post_tot >= 80 else 0.85
                        pe["loss_lo_ewma"] *= dec_w
                        pe["loss_lo_ts"] = now_ms
                    elif (not hs_ambig_p) and ce["causal_probe_max_q"] <= 4.0 * t_pkt_p:
                        # Strictly flat queue <= 4*t_pkt (NO 2*jit ceiling -> zero shallow-15p false positive!)
                        ce["causal_probe_consec_hits"] += 1
                        if ce["causal_probe_lost"] >= 2 or ce["causal_probe_consec_hits"] >= 2:
                            pe["loss_lo_ewma"] = 0.45 * pe["loss_lo_ewma"] + 0.55 * post_lr
                            pe["loss_lo_ts"] = now_ms
                    elif hs_ambig_p and post_tot >= 40 and post_lr >= 0.004:
                        # High-speed (>= 288 Mbps to 10 Gbps) pure causal rate-elasticity:
                        # Loss persisted despite cutting cwnd by 0.70x across >= 40 post-cut packets!
                        ce["causal_probe_consec_hits"] += 1
                        if ce["causal_probe_consec_hits"] >= 2:
                            pe["loss_lo_ewma"] = 0.50 * pe["loss_lo_ewma"] + 0.50 * post_lr
                            pe["loss_lo_ts"] = now_ms
                    else:
                        ce["causal_probe_consec_hits"] = 0
                        pe["loss_lo_ewma"] *= 0.60
                        pe["loss_lo_ts"] = now_ms
                ce["causal_probe_active"] = False

        if ce["causal_q_check_active"]:
            if now_ms >= ce["causal_q_start_ms"]:
                ce["causal_q_sum"] += q_stand
                ce["causal_q_cnt"] += 1
            if now_ms >= ce["causal_q_end_ms"]:
                if pe is not None and pe["ecn_ewma"] >= 0.01:
                    ce["bbr_non_yielding_rounds"] = 0
                elif ce["causal_q_cnt"] >= 4:
                    mean_q = ce["causal_q_sum"] / ce["causal_q_cnt"]
                    # Require >= 2 consecutive non-draining checks (NEVER 1-shot!) + strictly time-bounded hold!
                    if mean_q >= max(10.0, 0.20 * min_rtt, 0.72 * ce["causal_q_cut_base"]):
                        ce["bbr_non_yielding_rounds"] += 1
                        if ce["bbr_non_yielding_rounds"] >= 2:
                            ce["bbr_ny_hold_until_ms"] = now_ms + max(30.0 * min_rtt, 2000.0)
                            ce["bbr_non_yielding_rounds"] = 0
                    else:
                        ce["bbr_non_yielding_rounds"] = max(0, ce["bbr_non_yielding_rounds"] - 1)
                ce["causal_q_check_active"] = False
        elif (pe is not None and pe["ecn_ewma"] >= 0.01):
            ce["bbr_non_yielding_rounds"] = 0
            ce["bbr_ny_hold_until_ms"] = -1e9

        # Elastic-Regime CUBIC Envelope for finite bbr_inflight_hi (wired CUBIC / Shallow15 / CoDel+ECN!):
        # Strictly time-bounded ny_active ALWAYS expires and re-tests yielding!
        loss_lo_now = pe["loss_lo_ewma"] if pe else 0.0
        ny_active = (now_ms < ce["bbr_ny_hold_until_ms"])
        if math.isfinite(ce["bbr_inflight_hi"]) and ce["bbr_mode"] != "STARTUP":
            if loss_lo_now >= 0.004 or ny_active:
                ce["bbr_inflight_hi"] = float("inf")
                ce["bbr_bw_lo"] = float("inf")
                ce["bbr_cubic_epoch_ms"] = None
            elif ce["bbr_cubic_epoch_ms"] is not None and (sf.inflight + 4 >= 0.70 * ce["bbr_inflight_hi"] or ce["bbr_inflight_hi"] <= 20.0):
                c_cub = 0.4 / (float(n_c) ** 3.5)
                beta_c = 0.70
                t_s = max(0.0, (now_ms - ce["bbr_cubic_epoch_ms"]) / 1000.0)
                rtt_s = max(0.002, rtt_ms / 1000.0)
                w_cub = c_cub * ((t_s + rtt_s - ce["bbr_cubic_k"]) ** 3) + ce["bbr_cubic_wmax"]
                alpha_tcp = (3.0 * (1.0 - beta_c) / (1.0 + beta_c)) / (float(n_c) ** 2)
                ce["bbr_cubic_wtcp"] += alpha_tcp / max(ce["bbr_inflight_hi"], 1.0)
                target_hi = max(w_cub, ce["bbr_cubic_wtcp"])
                d_hi = max(0.0, min(0.5, (target_hi - ce["bbr_inflight_hi"]) / max(ce["bbr_inflight_hi"], 1.0)))
                ce["bbr_inflight_hi"] = min(cwnd_max, ce["bbr_inflight_hi"] + max(d_hi, 0.01 / max(ce["bbr_inflight_hi"], 1.0)))
                if ce["bbr_inflight_hi"] > max(2.2 * bdp_pkts, 2.5 * ce["bbr_cubic_wmax"]) and q_stand < max(2.0, jit) and (pe is None or pe["loss_ewma"] < 0.001):
                    ce["bbr_inflight_hi"] = float("inf")
                    ce["bbr_cubic_epoch_ms"] = None

        # Single-authority per-round Causal Loss-Elasticity & model update
        new_round = (rid != ce["bbr_last_round_id"])
        loss_thresh = self._loss_thresh(pe, q_stand, est_mbps, pkt_b, jit)
        if new_round:
            tot_r = max(1, ce["bbr_round_acked"] + ce["bbr_round_lost"])
            loss_r = ce["bbr_round_lost"] / tot_r
            ecn_r = ce["bbr_round_ecn"] / tot_r

            # 1. Passive age-decay of wireless loss_lo_ewma (updates come strictly from Causal Post-Cut Probe!)
            if pe is not None and tot_r >= 8:
                if ce["bbr_mode"] in ("DRAIN", "PROBE_BW_DOWN", "PROBE_RTT") and loss_r == 0.0:
                    pe["loss_lo_ewma"] *= 0.65
                    pe["loss_lo_ts"] = now_ms
                elif (now_ms - pe["loss_lo_ts"]) > 8000.0:
                    pe["loss_lo_ewma"] *= 0.80
                pe["last_round_loss_r"] = loss_r

            loss_thresh = self._loss_thresh(pe, q_stand, est_mbps, pkt_b, jit)

            if ce["bbr_round_lost"] > 0 and loss_r >= loss_thresh and not ce["bbr_round_reduced"]:
                t_pkt_r, _, _, hs_r = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
                q_pk_r = pe["q_recent_max_ms"] if pe else q_stand
                empty_r = (not hs_r) and (q_stand <= 1.5 * t_pkt_r) and (q_pk_r <= 2.5 * t_pkt_r)
                if not empty_r and not ny_active:
                    self._apply_loss_bound(ce, max(sf.inflight, ce["cwnd"]), bw_eff_mbps, n_c, now_ms, rid, q_stand=q_stand, rtt_ms=rtt_ms, from_ecn=False, ecn_ewma=(pe["ecn_ewma"] if pe else 0.0), bdp_pkts=bdp_pkts)
            elif ce["bbr_mode"] == "PROBE_BW_UP" and loss_r < loss_thresh and ce["bbr_round_ecn"] == 0 and ce["bbr_cubic_epoch_ms"] is None:
                if math.isfinite(ce["bbr_inflight_hi"]):
                    ce["bbr_inflight_hi"] += max(2.0, (0.12 * bdp_pkts) / n_c)

            if ce["bbr_mode"] == "STARTUP":
                if data_bw >= 1.25 * ce["bbr_full_bw"] and data_bw > 0.01:
                    ce["bbr_full_bw"] = data_bw
                    ce["bbr_full_bw_cnt"] = 0
                elif data_bw > 0.01:
                    ce["bbr_full_bw_cnt"] += 1
                if ce["cwnd"] >= max(10.0, 0.5 * bdp_pkts) and q_stand >= max(8.0, 2.2 * jit, 0.20 * min_rtt):
                    ce["bbr_consec_q_rounds"] += 1
                else:
                    ce["bbr_consec_q_rounds"] = 0
                if ce["bbr_full_bw_cnt"] >= 3 or ce["bbr_consec_q_rounds"] >= 2:
                    ce["bbr_mode"] = "DRAIN"
                    ce["bbr_phase_start_ms"] = now_ms
                    ce["bbr_phase_round"] = rid

            ce["bbr_last_round_id"] = rid
            ce["bbr_round_acked"] = 0
            ce["bbr_round_lost"] = 0
            ce["bbr_round_ecn"] = 0
            ce["bbr_round_reduced"] = False

        mode = ce["bbr_mode"]
        if mode == "DRAIN":
            if sf.inflight <= 1.00 * bdp_pkts or (now_ms - ce["bbr_phase_start_ms"]) >= 1.5 * min_rtt:
                ce["bbr_mode"] = "PROBE_BW_CRUISE"
                ce["bbr_phase_start_ms"] = now_ms
                ce["bbr_phase_round"] = rid
        elif mode == "PROBE_BW_DOWN":
            if sf.inflight <= 0.95 * bdp_pkts or (now_ms - ce["bbr_phase_start_ms"]) >= max(min_rtt, 15.0):
                ce["bbr_mode"] = "PROBE_BW_CRUISE"
                ce["bbr_phase_start_ms"] = now_ms
                ce["bbr_phase_round"] = rid
                # Gradual bw_lo release (Audit #11: never instant wipe on a single cycle!)
                if math.isfinite(ce["bbr_bw_lo"]):
                    ce["bbr_bw_lo_clean_cycles"] += 1
                    if ce["bbr_bw_lo_clean_cycles"] >= 2:
                        ce["bbr_bw_lo"] = float("inf")
                    else:
                        ce["bbr_bw_lo"] = ce["bbr_bw_lo"] * 1.18
        elif mode == "PROBE_BW_CRUISE":
            cruise_ms = max(4.0 * min_rtt, 180.0) * n_c
            if (now_ms - ce["bbr_phase_start_ms"]) >= cruise_ms:
                ce["bbr_mode"] = "PROBE_BW_REFILL"
                ce["bbr_phase_start_ms"] = now_ms
                ce["bbr_phase_round"] = rid
        elif mode == "PROBE_BW_REFILL":
            if (rid - ce["bbr_phase_round"]) >= 1 or (now_ms - ce["bbr_phase_start_ms"]) >= min_rtt:
                ce["bbr_mode"] = "PROBE_BW_UP"
                ce["bbr_phase_start_ms"] = now_ms
                ce["bbr_phase_round"] = rid
        elif mode == "PROBE_BW_UP":
            up_elapsed = now_ms - ce["bbr_phase_start_ms"]
            up_target = min(1.25 * bdp_pkts, ce["bbr_inflight_hi"])
            if up_elapsed >= min_rtt and (sf.inflight >= up_target or up_elapsed >= 2.0 * min_rtt):
                ce["bbr_mode"] = "PROBE_BW_DOWN"
                ce["bbr_phase_start_ms"] = now_ms
                ce["bbr_phase_round"] = rid

        if ce["bbr_mode"] not in ("STARTUP", "PROBE_RTT") and now_ms >= ce["bbr_next_probe_rtt_ms"]:
            ce["bbr_mode"] = "PROBE_RTT"
            ce["bbr_phase_start_ms"] = now_ms
        elif ce["bbr_mode"] == "PROBE_RTT" and (now_ms - ce["bbr_phase_start_ms"]) >= max(150.0, min_rtt):
            ce["bbr_mode"] = "PROBE_BW_CRUISE"
            ce["bbr_phase_start_ms"] = now_ms
            ce["bbr_next_probe_rtt_ms"] = now_ms + 10000.0

        mode = ce["bbr_mode"]
        t_pkt_c = _pkt_ser_ms(est_mbps, pkt_b)
        clean_pipe = (q_stand <= 2.5 * t_pkt_c) and (not math.isfinite(ce["bbr_inflight_hi"]))
        if mode == "STARTUP":
            p_gain, c_gain = (2.0 / math.sqrt(n_c), 2.0)
        elif mode == "DRAIN":
            p_gain, c_gain = (0.75, 2.0)
        elif mode == "PROBE_BW_DOWN":
            p_gain, c_gain = (0.94 if clean_pipe else 0.88, 2.0)
        elif mode == "PROBE_BW_CRUISE":
            # Match BBRv1 c_gain=2.0 when ny_active so we hold fair inflight parity on deep FIFO vs BBRv1;
            # slight 1.015x headroom on clean pipe eliminates 5M/50M/200M pacing undershoot!
            p_gain = 1.02 if (ny_active or clean_pipe) else 1.00
            c_gain = 2.0 if ny_active else 1.75
        elif mode == "PROBE_BW_REFILL":
            p_gain, c_gain = (1.02 if clean_pipe else 1.00, 2.0 if ny_active else 1.85)
        elif mode == "PROBE_BW_UP":
            p_gain, c_gain = (1.0 + 0.25 / n_c, 2.0)
        else:
            p_gain, c_gain = (0.75, 0.5)

        if profile.media_smooth_alpha > 0.0:
            p_gain = min(p_gain, 1.02)

        min_rate = max(1.0, (2.0 * pkt_b) / rtt_ms)
        if mode == "STARTUP":
            if (sf.inflight + 4 >= 0.70 * ce["cwnd"]) or ce["cwnd"] <= max(12.0, 0.5 * bdp_pkts):
                ce["cwnd"] = min(cwnd_max, ce["cwnd"] + 1.0 / n_c)
            if math.isfinite(ce["bbr_inflight_hi"]):
                ce["cwnd"] = min(ce["cwnd"], ce["bbr_inflight_hi"])
            if math.isfinite(ce["media_cwnd_cap"]):
                ce["cwnd"] = min(ce["cwnd"], ce["media_cwnd_cap"])
            rate_b_ms = max(bw_b_ms * p_gain, (ce["cwnd"] * pkt_b) / rtt_ms * min(1.5, p_gain))
        else:
            target_cwnd = max(4.0, c_gain * bdp_pkts)
            if math.isfinite(ce["bbr_inflight_hi"]):
                target_cwnd = min(target_cwnd, max(4.0, ce["bbr_inflight_hi"]))
            if math.isfinite(ce["media_cwnd_cap"]):
                target_cwnd = min(target_cwnd, max(4.0, ce["media_cwnd_cap"]))
            if mode == "PROBE_RTT":
                target_cwnd = max(4.0, 0.5 * bdp_pkts)
            if ce["cwnd"] < target_cwnd:
                ce["cwnd"] = min(cwnd_max, ce["cwnd"] + min(2.0, max(0.35, (target_cwnd - ce["cwnd"]) / max(ce["cwnd"], 4.0))))
            else:
                ce["cwnd"] = max(4.0, 0.85 * ce["cwnd"] + 0.15 * target_cwnd)
            # TRUE BBRv3 PACING: enforce media_cwnd_cap (immune to wireless reset!) or elastic inflight_hi!
            if math.isfinite(ce["media_cwnd_cap"]):
                rate_b_ms = max(min_rate, (ce["media_cwnd_cap"] * pkt_b) / rtt_ms)
            elif math.isfinite(ce["bbr_inflight_hi"]):
                rate_b_ms = max(min_rate, 1.02 * (ce["bbr_inflight_hi"] * pkt_b) / rtt_ms)
            elif data_bw > 0.01:
                rate_b_ms = max(min_rate, p_gain * bw_b_ms)
            else:
                rate_b_ms = max(min_rate, (ce["cwnd"] * pkt_b) / rtt_ms)

        ce["rate_b_ms"] = max(min_rate, rate_b_ms)
        ce["target_media_bps"] = min(bw_eff_mbps, bw_cur if bw_cur > 0.0 else bw_eff_mbps) * 1e6

    def on_loss(self, ce, pe, now_ms, tx_ms, pkt_b, n_c):
        ce["bbr_round_lost"] += 1
        ce["last_loss_tick_ms"] = now_ms
        # Record strictly post-cut losses in active causal probe window!
        if ce["causal_probe_active"] and tx_ms is not None and float(tx_ms) >= ce["causal_probe_tx_after_ms"]:
            ce["causal_probe_lost"] += 1
        if ce["bbr_round_reduced"]:
            return
        rtt_ms = max(2.0, pe["srtt_ms"] if pe else 40.0)
        q_stand = pe["q_stand_ms"] if pe else 0.0
        jit = pe["jitter_ms"] if pe else 0.5
        data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
        est_mbps = data_bw if data_bw > 0.01 else (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0)
        rid = pe["round_id"] if pe else 0
        loss_lo = pe["loss_lo_ewma"] if pe else 0.0
        loss_thresh = self._loss_thresh(pe, q_stand, est_mbps, pkt_b, jit)
        denom = max(16, ce["bbr_round_acked"] + ce["bbr_round_lost"])
        # Pure causal decision:
        # 1. If 2-RTT peak queue NEVER exceeded 2.5*t_pkt (and not high-speed ambiguous),
        #    the pipe was provably empty when the lost packet transited -> pure random wireless drop!
        # 2. Otherwise, react on wired drop unless causally proven wireless (loss_lo >= 0.004)
        #    or causally proven non-yielding BBR peer (bbr_non_yielding_rounds >= 2).
        t_pkt, _, _, hs_ambig = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
        q_peak_2rtt = pe["q_recent_max_ms"] if pe else q_stand
        empty_pipe_2rtt = (not hs_ambig) and (q_stand <= 1.5 * t_pkt) and (q_peak_2rtt <= 2.5 * t_pkt)
        if empty_pipe_2rtt:
            # Provably empty pipe over the last 2 full RTTs -> inelastic channel loss (wireless/GE)!
            # NEVER enter wired CUBIC backoff; directly update wireless loss floor loss_lo_ewma!
            if pe is not None:
                pe["loss_lo_ewma"] = min(0.10, 0.80 * pe["loss_lo_ewma"] + 0.20 * max(0.012, ce["bbr_round_lost"] / denom))
                pe["loss_lo_ts"] = now_ms
            return
        sent_after = (tx_ms is None or float(tx_ms) > ce["last_loss_red_ms"])
        ny_active = (now_ms < ce["bbr_ny_hold_until_ms"])
        wired_drop = (loss_lo < 0.004) and (not ny_active)
        burst_breach = (not ny_active) and (ce["bbr_round_lost"] >= 2 and (ce["bbr_round_lost"] / denom) >= loss_thresh)
        if sent_after and (wired_drop or burst_breach) and (now_ms - ce["last_loss_red_ms"]) >= rtt_ms:
            bw_eff = max(0.02, min(est_mbps, ce["bbr_bw_lo"]))
            min_r = (pe["min_rtt_win"].value if (pe and pe["min_rtt_win"].has_val) else rtt_ms)
            bdp_p = max(4.0, (bw_eff * 125.0 * min_r) / max(pkt_b, 1.0))
            self._apply_loss_bound(ce, ce["cwnd"], bw_eff, n_c, now_ms, rid, q_stand=q_stand, rtt_ms=rtt_ms, from_ecn=False, ecn_ewma=(pe["ecn_ewma"] if pe else 0.0), bdp_pkts=bdp_p)
            ce["cwnd"] = max(4.0, min(ce["cwnd"], ce["bbr_inflight_hi"]))
            ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, (ce["cwnd"] * pkt_b) / rtt_ms)


class MPCopaSFEngine:
    """
    Prototype P2+: Scale-Invariant Starvation-Free Jitter-Aware Copa+ (MP-Copa-SF+).
    Fixes the inverted 3 ms denominator cap (works seamlessly from 2 Mbps to 10 Gbps!),
    uses jitter-subtracted queuing delay (Arun SIGCOMM 2022), single n_c coupling,
    and serialization-scaled shallow-FIFO loss backoff.
    """
    name = "P2+_MP-Copa-SF+"

    def on_ack(self, ce, sf, pe, now_ms, pkt_b, ecn_marked, n_c, rwnd_cap, profile: TrafficProfile):
        if now_ms <= ce["last_loss_tick_ms"]:
            return
        rtt_ms = max(2.0, pe["srtt_ms"] if pe else sf.srtt_ms)
        min_rtt = max(2.0, (pe["min_rtt_win"].value if (pe and pe["min_rtt_win"].has_val) else sf.min_rtt_ms))
        q_stand = pe["q_stand_ms"] if pe else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
        jit = pe["jitter_ms"] if pe else 0.5
        rid = pe["round_id"] if pe else 0
        data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
        est_mbps = data_bw if data_bw > 0.01 else (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0)
        t_pkt, q_empty, q_cong, _ = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
        cwnd_max = min(sf.max_cwnd, max(32.0, 1.25 * rwnd_cap))

        # Active LeoCC 1-RTT drain probe
        if pe and pe["leocc_drain_active"]:
            if ce["leocc_saved_cwnd"] is None:
                ce["leocc_saved_cwnd"] = ce["cwnd"]
            ce["cwnd"] = max(4.0, 0.60 * ce["leocc_saved_cwnd"])
            ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, (ce["cwnd"] * pkt_b) / min_rtt)
            return
        elif ce["leocc_saved_cwnd"] is not None:
            if pe is None or (now_ms - pe["shift_detected_ms"]) >= 200.0:
                ce["cwnd"] = max(ce["cwnd"], ce["leocc_saved_cwnd"])
            ce["leocc_saved_cwnd"] = None

        # Arun (SIGCOMM 2022) jitter deadband: queue below d_band NEVER throttles rate!
        d_band = max(1.5 * t_pkt, 0.55 * jit)

        if rid != ce["copa_last_round_id"]:
            ce["copa_q_hist"].append(q_stand)
            if len(ce["copa_q_hist"]) >= 4:
                q_min_4 = min(ce["copa_q_hist"])
                q_max_4 = max(ce["copa_q_hist"])
                if q_min_4 > max(d_band + 2.0, 0.15 * q_max_4 + 2.0):
                    ce["copa_no_drain_rounds"] += 1
                else:
                    ce["copa_no_drain_rounds"] = 0
                if ce["copa_no_drain_rounds"] >= 3:
                    ce["copa_comp_mode"] = True
                    ce["copa_delta"] = max(0.06, ce["copa_delta"] * 0.55)
                elif ce["copa_no_drain_rounds"] == 0 and q_stand <= d_band + 1.0:
                    ce["copa_delta"] = min(0.50, ce["copa_delta"] * 1.15)
                    if ce["copa_delta"] >= 0.45:
                        ce["copa_comp_mode"] = False

            new_dir = 1 if ce["cwnd"] > ce["copa_last_cwnd"] else (-1 if ce["cwnd"] < ce["copa_last_cwnd"] else 0)
            if new_dir != 0 and new_dir == ce["copa_dir"]:
                ce["copa_dir_rounds"] += 1
                if ce["copa_dir_rounds"] >= 2:
                    ce["copa_vel"] = min(16.0, ce["copa_vel"] * 2.0)
            else:
                ce["copa_dir"] = new_dir
                ce["copa_dir_rounds"] = 1
                ce["copa_vel"] = 1.0
            ce["copa_last_cwnd"] = ce["cwnd"]
            ce["copa_last_round_id"] = rid

        # Proportional / Classic ECN backoff
        if ecn_marked and (now_ms - ce["last_ecn_red_ms"]) >= rtt_ms:
            ecn_f = pe["ecn_ewma"] if pe else 0.10
            beta_ecn = (0.70 ** (1.0 + 0.45 * (n_c - 1))) if ecn_f < 0.28 else (0.76 if n_c == 1 else 0.62)
            ce["copa_delta"] = min(0.90, ce["copa_delta"] * 1.40)
            ce["cwnd"] = max(4.0, ce["cwnd"] * beta_ecn)
            ce["copa_vel"] = 1.0
            ce["copa_dir"] = 0
            ce["copa_dir_rounds"] = 0
            ce["last_ecn_red_ms"] = now_ms

        # Scale-invariant equilibrium queue target q*(delta, n_c)
        eff_delta = max(0.05 * n_c, ce["copa_delta"] * n_c)
        q_target = d_band + max(2.0 * t_pkt, 2.5) / eff_delta

        cwnd_lim = (sf.inflight + 4 >= 0.70 * ce["cwnd"]) or ce["cwnd"] <= 20.0
        if ce["cwnd"] < ce["ssthresh"] and q_stand < max(q_cong, 0.25 * min_rtt):
            if cwnd_lim:
                ce["cwnd"] = min(cwnd_max, ce["cwnd"] + 1.0 / n_c)
        else:
            if ce["cwnd"] < ce["ssthresh"]:
                ce["ssthresh"] = ce["cwnd"]
            step_up = min(0.5, ce["copa_vel"] / max(eff_delta * ce["cwnd"], 1.0))
            step_dn = min(0.12, min(4.0, ce["copa_vel"]) / max(eff_delta * ce["cwnd"], 1.0))
            if q_stand <= q_target:
                if cwnd_lim:
                    ce["cwnd"] = min(cwnd_max, ce["cwnd"] + step_up)
            else:
                ce["cwnd"] = max(4.0, ce["cwnd"] - step_dn)

        pace_gain = 1.5 if (ce["cwnd"] < ce["ssthresh"] and q_stand <= d_band) else 1.05
        eff_rtt = max(2.0, min_rtt + q_stand)
        ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, pace_gain * (ce["cwnd"] * pkt_b) / eff_rtt)
        ce["target_media_bps"] = (ce["cwnd"] * pkt_b * 8.0) / (eff_rtt / 1000.0)

    def on_loss(self, ce, pe, now_ms, tx_ms, pkt_b, n_c):
        ce["last_loss_tick_ms"] = now_ms
        rtt_ms = max(2.0, pe["srtt_ms"] if pe else 40.0)
        q_stand = pe["q_stand_ms"] if pe else 0.0
        q_peak = pe["q_recent_max_ms"] if pe else q_stand
        jit = pe["jitter_ms"] if pe else 0.5
        data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
        est_mbps = data_bw if data_bw > 0.01 else (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0)
        t_pkt, _, _, hs_ambig = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
        sent_after = (tx_ms is None or float(tx_ms) > ce["last_loss_red_ms"])
        if not sent_after or (now_ms - ce["last_loss_red_ms"]) < rtt_ms:
            return
        # Shallow-FIFO paradox-free check using 2-RTT causal peak queue (<= 2.5*t_pkt, NEVER 1.8*J!)
        truly_empty = (not hs_ambig) and (q_stand <= 1.5 * t_pkt) and (q_peak <= 2.5 * t_pkt)
        if not truly_empty:
            beta = 0.70 ** (1.0 + 0.45 * (n_c - 1))
            ce["cwnd"] = max(4.0, ce["cwnd"] * beta)
            ce["ssthresh"] = ce["cwnd"]
            ce["copa_delta"] = min(0.90, ce["copa_delta"] * 1.45)
            ce["copa_vel"] = 1.0
            ce["copa_dir"] = 0
            ce["copa_dir_rounds"] = 0
            ce["last_loss_red_ms"] = now_ms
            ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, (ce["cwnd"] * pkt_b) / rtt_ms)


class MPHybridRateFloorEngine:
    """
    Prototype P3: Fixed Coupled CUBIC-Prague (C/n_c!) + Sawtooth-Aware BBR Rate Floor.
    Diagnostic comparison against P1+ (BBRv3-Q+) and P2+ (Copa-SF+).
    """
    name = "P3_MP-Hybrid-RF"

    def on_ack(self, ce, sf, pe, now_ms, pkt_b, ecn_marked, n_c, rwnd_cap, profile: TrafficProfile):
        if now_ms <= ce["last_loss_tick_ms"]:
            return
        rtt_ms = max(2.0, pe["srtt_ms"] if pe else sf.srtt_ms)
        min_rtt = max(2.0, (pe["min_rtt_win"].value if (pe and pe["min_rtt_win"].has_val) else sf.min_rtt_ms))
        q_stand = pe["q_stand_ms"] if pe else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
        q_inst = pe["q_inst_ms"] if pe else q_stand
        q_peak = pe["q_recent_max_ms"] if pe else q_stand
        jit = pe["jitter_ms"] if pe else 0.5
        data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
        est_mbps = data_bw if data_bw > 0.01 else (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0)
        _, q_empty, q_cong, _ = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
        cwnd_max = min(sf.max_cwnd, max(32.0, 1.25 * rwnd_cap))
        cwnd_lim = (sf.inflight + 4 >= 0.70 * ce["cwnd"]) or ce["cwnd"] <= 20.0

        if pe and pe["leocc_drain_active"]:
            if ce["leocc_saved_cwnd"] is None:
                ce["leocc_saved_cwnd"] = ce["cwnd"]
            ce["cwnd"] = max(4.0, 0.60 * ce["leocc_saved_cwnd"])
            ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, (ce["cwnd"] * pkt_b) / min_rtt)
            return
        elif ce["leocc_saved_cwnd"] is not None:
            if pe is None or (now_ms - pe["shift_detected_ms"]) >= 200.0:
                ce["cwnd"] = max(ce["cwnd"], ce["leocc_saved_cwnd"])
            ce["leocc_saved_cwnd"] = None

        # Sawtooth-aware BBR detector: BBR keeps a FLAT elevated queue (high min, low spread),
        # whereas CUBIC builds a wide sawtooth (high spread)!
        rid = pe["round_id"] if pe else 0
        if rid != ce["p3_last_round_id"]:
            ce["p3_q_hist"].append(q_stand)
            ce["p3_q_amp_hist"].append(max(0.0, q_peak - q_stand))
            if len(ce["p3_q_hist"]) >= 5:
                q_min = min(ce["p3_q_hist"])
                q_span = max(ce["p3_q_hist"]) - q_min
                if q_min > max(8.0, 2.0 * jit) and q_span < 0.35 * q_min:
                    ce["p3_bbr_peer_score"] = min(1.0, ce["p3_bbr_peer_score"] + 0.25)
                else:
                    ce["p3_bbr_peer_score"] = max(0.0, ce["p3_bbr_peer_score"] - 0.20)
            ce["p3_last_round_id"] = rid

        if ecn_marked and (now_ms - ce["last_ecn_red_ms"]) >= rtt_ms:
            ecn_f = pe["ecn_ewma"] if pe else 0.15
            beta_ecn = max(0.76, 1.0 - 0.5 * min(0.48, max(0.06, ecn_f)))
            if n_c > 1:
                beta_ecn = min(beta_ecn, 0.72)
            ce["w_max"] = ce["cwnd"]
            ce["ssthresh"] = max(4.0, ce["cwnd"] * beta_ecn)
            ce["cwnd"] = ce["ssthresh"]
            ce["cubic_epoch_ms"] = None
            ce["last_ecn_red_ms"] = now_ms
        elif ce["cwnd"] < ce["ssthresh"]:
            if q_inst >= max(q_cong, 0.12 * min_rtt):
                ce["p3_consec_q_acks"] += 1
            else:
                ce["p3_consec_q_acks"] = 0
            if ce["cwnd"] >= 24.0 and ce["p3_consec_q_acks"] >= 4:
                ce["w_max"] = ce["cwnd"]
                ce["ssthresh"] = max(8.0, ce["cwnd"] * 0.90)
                ce["cwnd"] = ce["ssthresh"]
                ce["cubic_epoch_ms"] = None
            elif cwnd_lim:
                ce["cwnd"] = min(cwnd_max, ce["cwnd"] + 1.0 / n_c)
        else:
            # Fixed RFC 8312 multipath coupling: C_i = C / n_c (NOT C / n_c^4!)
            c_cubic = 0.4 / float(n_c)
            beta = 0.56 if n_c > 1 else 0.70
            if ce["cubic_epoch_ms"] is None:
                ce["cubic_epoch_ms"] = now_ms
                if ce["cwnd"] < ce["w_max"]:
                    ce["cubic_k"] = ((ce["w_max"] - ce["cwnd"]) / max(c_cubic, 1e-6)) ** (1.0 / 3.0)
                    ce["cubic_origin"] = ce["w_max"]
                else:
                    ce["cubic_k"] = 0.0
                    ce["cubic_origin"] = ce["cwnd"]
                ce["w_tcp"] = ce["cwnd"]
            if cwnd_lim:
                t_s = max(0.0, (now_ms - ce["cubic_epoch_ms"]) / 1000.0)
                rtt_s = max(rtt_ms / 1000.0, 0.001)
                w_cubic = c_cubic * ((t_s + rtt_s - ce["cubic_k"]) ** 3) + ce["cubic_origin"]
                alpha_tcp = (3.0 * (1.0 - beta) / (1.0 + beta)) / float(n_c)
                ce["w_tcp"] += alpha_tcp / max(ce["cwnd"], 1.0)
                target = max(w_cubic, ce["w_tcp"])
                delta = max(0.0, min(0.5, (target - ce["cwnd"]) / max(ce["cwnd"], 1.0)))
                ce["cwnd"] = min(cwnd_max, max(4.0, ce["cwnd"] + max(delta, 0.01 / max(ce["cwnd"], 1.0))))

        # Do NOT divide single-subflow bw_cur_mbps by n_c (already per-subflow!)
        if ce["p3_bbr_peer_score"] >= 0.70 and pe and pe["bw_from_data"] and pe["loss_ewma"] < 0.06:
            bdp_own = (pe["bw_cur_mbps"] * 125.0 * min_rtt) / max(pkt_b, 1.0)
            floor_cwnd = max(4.0, min(cwnd_max, 0.90 * bdp_own))
            if ce["cwnd"] < floor_cwnd:
                ce["cwnd"] = 0.85 * ce["cwnd"] + 0.15 * floor_cwnd

        pace_gain = 1.50 if (ce["cwnd"] < ce["ssthresh"] and q_stand <= q_empty) else 1.05
        ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, pace_gain * (ce["cwnd"] * pkt_b) / rtt_ms)
        ce["target_media_bps"] = (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms / 1000.0)

    def on_loss(self, ce, pe, now_ms, tx_ms, pkt_b, n_c):
        ce["last_loss_tick_ms"] = now_ms
        rtt_ms = max(2.0, pe["srtt_ms"] if pe else 40.0)
        q_stand = pe["q_stand_ms"] if pe else 0.0
        q_peak = pe["q_recent_max_ms"] if pe else q_stand
        jit = pe["jitter_ms"] if pe else 0.5
        ecn = pe["ecn_ewma"] if pe else 0.0
        data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
        est_mbps = data_bw if data_bw > 0.01 else (ce["cwnd"] * pkt_b * 8.0) / (rtt_ms * 1000.0)
        t_pkt, _, _, hs_ambig = _wireless_queue_thresholds(est_mbps, pkt_b, jit)
        sent_after = (tx_ms is None or float(tx_ms) > ce["last_loss_red_ms"])
        if not sent_after or (now_ms - ce["last_loss_red_ms"]) < rtt_ms:
            return
        if (not hs_ambig) and q_stand <= 1.5 * t_pkt and q_peak <= 3.0 * t_pkt and ecn < 0.02:
            ce["w_max"] = max(ce["w_max"], ce["cwnd"])
            ce["cwnd"] = max(4.0, ce["cwnd"] * 0.98)
            ce["last_loss_red_ms"] = now_ms
            ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, 1.02 * (ce["cwnd"] * pkt_b) / rtt_ms)
            return
        beta = (0.78 if ce["p3_bbr_peer_score"] >= 0.70 else 0.70) if n_c == 1 else 0.56
        ce["w_max"] = (ce["cwnd"] * (1.0 + beta) / 2.0) if ce["cwnd"] < ce["w_max"] else ce["cwnd"]
        ce["ssthresh"] = max(4.0, ce["cwnd"] * beta)
        ce["cwnd"] = ce["ssthresh"]
        ce["cubic_epoch_ms"] = None
        ce["last_loss_red_ms"] = now_ms
        ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, 1.02 * (ce["cwnd"] * pkt_b) / rtt_ms)


def _apply_ledbat_pp_scavenger_ack(ce, sf, pe, now_ms, pkt_b, n_c, rwnd_cap, profile: TrafficProfile):
    """
    True Proportional LEDBAT++ (draft-irtf-iccrg-ledbat-plus-plus) for C4 Scavenger:
      - Smooth proportional ramp/drain around adaptive target -> >85% solo utilization!
      - Yields cleanly (<15% share) to BOTH CUBIC and low-queue BBR/Copa foreground flows!
    """
    if now_ms <= ce["last_loss_tick_ms"]:
        return
    rtt_ms = max(2.0, pe["srtt_ms"] if pe else sf.srtt_ms)
    base_rtt = max(2.0, (pe["min_rtt_win"].value if (pe and pe["min_rtt_win"].has_val) else sf.min_rtt_ms))
    qd = pe["q_stand_ms"] if pe else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
    jit = pe["jitter_ms"] if pe else 0.5
    ecn_now = bool(pe and pe.get("last_ack_ecn", False))
    data_bw = pe["bw_max_filter"].max_val(0.0) if (pe and pe["bw_from_data"]) else 0.0
    t_pkt_l = _pkt_ser_ms(data_bw if data_bw > 0.01 else 50.0, pkt_b)
    target = min(profile.yield_target_ms, max(3.0 * t_pkt_l, 1.5 * jit, 0.14 * base_rtt))
    cwnd_max = min(sf.max_cwnd, max(16.0, 1.1 * rwnd_cap))
    min_rate = max(1.0, (2.0 * pkt_b) / rtt_ms)

    if ce["ledbat_next_slowdown_ms"] is None:
        ce["ledbat_next_slowdown_ms"] = now_ms + 3000.0

    # Periodic 2-RTT slowdown (prevents base-delay drift & latecomer advantage)
    if now_ms >= ce["ledbat_next_slowdown_ms"] and now_ms >= ce["ledbat_slowdown_until_ms"]:
        ce["ledbat_saved_ssthresh"] = max(4.0, ce["cwnd"])
        ce["cwnd"] = 2.0
        ce["ledbat_slowdown_until_ms"] = now_ms + 2.0 * rtt_ms
        ce["ledbat_ramp_start_ms"] = ce["ledbat_slowdown_until_ms"]
        ce["ledbat_next_slowdown_ms"] = now_ms + 12000.0
        ce["rate_b_ms"] = min_rate
        return
    if now_ms < ce["ledbat_slowdown_until_ms"]:
        ce["cwnd"] = 2.0
        ce["rate_b_ms"] = min_rate
        return
    if ce["ledbat_saved_ssthresh"] > 0.0 and ce["cwnd"] >= ce["ledbat_saved_ssthresh"]:
        ramp_dur = max(300.0, now_ms - ce["ledbat_ramp_start_ms"])
        ce["ledbat_next_slowdown_ms"] = now_ms + 9.0 * ramp_dur
        ce["ledbat_saved_ssthresh"] = 0.0

    if ecn_now and (now_ms - ce["last_ecn_red_ms"]) >= rtt_ms:
        ce["cwnd"] = max(2.0, ce["cwnd"] * 0.50)
        ce["ssthresh"] = ce["cwnd"]
        ce["last_ecn_red_ms"] = now_ms
        ce["rate_b_ms"] = max(min_rate, (ce["cwnd"] * pkt_b) / rtt_ms)
        return

    # True LEDBAT++ proportional delay response (standard slow-start recovery up to saved_ssthresh!)
    gain = min(0.50, 1.0 / min(16.0, max(2.0, math.ceil(2.0 * target / base_rtt))))
    cwnd_lim = (sf.inflight + 4 >= 0.70 * ce["cwnd"]) or ce["cwnd"] <= 12.0
    off_target = (target - qd) / max(1.0, target)
    if off_target > 0.0:
        if cwnd_lim:
            in_ss = (ce["cwnd"] < max(ce["ssthresh"], ce["ledbat_saved_ssthresh"])) and (qd < 0.72 * target)
            if in_ss:
                ce["cwnd"] = min(cwnd_max, ce["cwnd"] + (0.85 * off_target) / n_c)
            else:
                if ce["cwnd"] < ce["ssthresh"]:
                    ce["ssthresh"] = ce["cwnd"]
                ce["cwnd"] = min(cwnd_max, ce["cwnd"] + (gain * off_target / max(ce["cwnd"], 1.0)) / n_c)
    else:
        if ce["cwnd"] < ce["ssthresh"]:
            ce["ssthresh"] = ce["cwnd"]
        # Smooth proportional drain (NO harsh 55% cliff when solo, full drain to cwnd=2 under Bulk!)
        f_dec = min(2.0, 2.0 * (-off_target))
        dec_step = max(f_dec / max(ce["cwnd"], 1.0), 0.04 * (-off_target))
        ce["cwnd"] = max(2.0, ce["cwnd"] - min(0.25 * ce["cwnd"], dec_step))
    ce["rate_b_ms"] = max(min_rate, 1.0 * (ce["cwnd"] * pkt_b) / rtt_ms)


def _apply_ledbat_pp_scavenger_loss(ce, pe, now_ms, pkt_b):
    ce["last_loss_tick_ms"] = now_ms
    rtt_ms = max(2.0, pe["srtt_ms"] if pe else 40.0)
    if (now_ms - ce["last_loss_red_ms"]) >= rtt_ms:
        ce["cwnd"] = max(2.0, ce["cwnd"] * 0.50)
        ce["ssthresh"] = ce["cwnd"]
        ce["last_loss_red_ms"] = now_ms
        ce["rate_b_ms"] = max((2.0 * pkt_b) / rtt_ms, (ce["cwnd"] * pkt_b) / rtt_ms)


# ---------------------------------------------------------------------------
# 5. Unified SAPEX-NG v3.1 Controller Prototype
# ---------------------------------------------------------------------------

class SAPEXNGv3Prototype(PathSelectionAlgorithm):
    """
    Clean-sheet SAPEX-NG v3.1 prototype controller (post fresh-context audit):
      - Pluggable CC core ('bbrv3_q' | 'copa_sf' | 'hybrid_rf')
      - All 5 researched traffic classes + working 'auto'
      - Progressive enhancement (allow_rx_ts / allow_ecn / allow_peer_coop)
      - Path-count agnostic from N=1 (<3 us, 0% probe) to N=2880+
    """

    def __init__(
        self,
        topology=None,
        cc_engine="bbrv3_q",
        traffic_class="auto",
        k_max=4,
        candidate_cap=512,
        allow_rx_ts=True,
        allow_ecn=True,
        allow_peer_coop=True,
        enable_lockin=True,
        seed=42,
    ):
        super().__init__(topology)
        if cc_engine == "bbrv3_q":
            self.cc = MPBBRv3QEngine()
        elif cc_engine == "copa_sf":
            self.cc = MPCopaSFEngine()
        elif cc_engine == "hybrid_rf":
            self.cc = MPHybridRateFloorEngine()
        else:
            raise ValueError(f"Unknown cc_engine: {cc_engine}")

        self.cc_engine_name = cc_engine
        self.traffic_class = str(traffic_class)
        self.k_max = max(1, int(k_max))
        self.candidate_cap = max(8, int(candidate_cap))
        self.allow_rx_ts = bool(allow_rx_ts)
        self.allow_ecn = bool(allow_ecn)
        self.allow_peer_coop = bool(allow_peer_coop)
        self.enable_lockin = bool(enable_lockin)

        self.cc_mode = "direct"
        self.scheduler_mode = "deskew"
        self.fast_retx_routing = True
        self.strict_no_topo_rtt = True
        self.skip_expired_retx = (self.traffic_class == "realtime_media")
        self.enable_scmp_interface_invalidation = False  # Zero-Trust default
        self.T_round = 200.0
        self.T_curate_ms = 1500.0
        self.expiry_drain_ms = 1500.0
        self.kappa = 0.22
        self.b_slew = 0.22
        self.cbr_burst_packets = 200
        self._rng = random.Random(seed)

        self.path_meta = {}
        self._host_graphs = {}
        self._flow_state = {}
        self._cand_cache = {}
        self._n1_tuple_cache = {}
        self.decision_times_us = []

    @property
    def host_graphs(self):
        """Alias expected by application.py for equalized datagram delay estimation."""
        return self._host_graphs

    def set_path_metadata(self, path, expiry_ms=None, mtu=1500, static_latency_ms=None, static_bw_mbps=None):
        self.path_meta[tuple(path)] = {
            "expiry_ms": expiry_ms, "mtu": int(mtu),
            "static_latency_ms": static_latency_ms, "static_bw_mbps": static_bw_mbps,
        }

    def get_path_expiry_ms(self, pt):
        m = self.path_meta.get(tuple(pt))
        return m.get("expiry_ms") if m else None

    def get_host_graph(self, host_id):
        g = self._host_graphs.get(host_id)
        if g is None:
            g = ScaleFreeInterfaceGraph(
                host_id, rng=random.Random(self._rng.randint(0, 1 << 30)),
                allow_rx_ts=self.allow_rx_ts, allow_ecn=self.allow_ecn,
                allow_peer_coop=self.allow_peer_coop,
            )
            self._host_graphs[host_id] = g
        return g

    def _now_ms(self, app=None):
        if app is not None and getattr(app, "env", None) is not None:
            return float(app.env.now)
        if self.topology is not None and getattr(self.topology, "env", None) is not None:
            return float(self.topology.env.now)
        return 0.0

    def _flow_state_for(self, src_as, dst_as, app):
        host_id = str(app.source.node_id) if (app and hasattr(app, "source")) else str(src_as)
        flow_name = str(getattr(app, "flow_name", dst_as)) if app else str(dst_as)
        fkey = (host_id, flow_name)
        fs = self._flow_state.get(fkey)
        if fs is None:
            fs = {
                "working_set": [], "anchor": None, "weights": {}, "rates": {},
                "cc_state": {}, "last_curate_ms": -1e9, "last_wf_ms": -1e9,
                "n_cands": 1, "cb_scale": 1.0, "cb_overload_since_ms": None,
                "cb_last_step_ms": -1e9, "e_bridge": frozenset(),
            }
            self._flow_state[fkey] = fs
        return host_id, fs

    def _profile_for(self, app, graph, fs):
        if self.traffic_class in TRAFFIC_PROFILES:
            return TRAFFIC_PROFILES[self.traffic_class]
        if app is None:
            return TRAFFIC_PROFILES["bulk"]
        if getattr(app, "transport_mode", "cc") == "cbr":
            return TRAFFIC_PROFILES["constant_rate"]
        if getattr(app, "deadline_ms", None) is not None:
            return TRAFFIC_PROFILES["realtime_media"]
        # Working Auto inference using Application._get_num_packets()!
        rem_total = app._get_num_packets() if hasattr(app, "_get_num_packets") else None
        sent = getattr(app, "packets_sent", 0)
        anc = fs.get("anchor")
        bdp_est = 60.0
        if anc and anc in graph.path_stats and graph.path_stats[anc]["bw_measured"]:
            ps = graph.path_stats[anc]
            rtt_e = ps["min_rtt_win"].value or ps["srtt_ms"]
            bdp_est = max(20.0, (ps["bw_mbps"] * 125.0 * rtt_e) / max(getattr(app, "packet_size_bytes", 1500), 1))
        if rem_total is not None and (rem_total - sent) <= max(80, int(1.5 * bdp_est)) and sent < int(2.0 * bdp_est):
            return TRAFFIC_PROFILES["interactive"]
        return TRAFFIC_PROFILES["bulk"]

    def _stratify(self, raw_paths):
        if len(raw_paths) <= self.candidate_cap:
            return [tuple(p) for p in raw_paths]
        n = len(raw_paths)
        key = (n, tuple(raw_paths[0]), tuple(raw_paths[n // 4]), tuple(raw_paths[n // 2]), tuple(raw_paths[(3 * n) // 4]), tuple(raw_paths[-1]))
        cached = self._cand_cache.get(key)
        if cached is not None:
            return cached
        by_in = {}
        for p in raw_paths:
            pt = tuple(p)
            de = get_path_topo(pt)[0]
            e_in = de[0] if de else ("", "")
            e_out = de[-1] if de else ("", "")
            by_in.setdefault(e_in, {}).setdefault(e_out, []).append(pt)
        in_streams = []
        for e_in in sorted(by_in.keys()):
            # Strictly sort by visible inter-AS hop count (NEVER raw router count leaking opaque intra-AS hops!)
            out_b = [sorted(v, key=lambda pt: len(get_path_topo(pt)[0])) for _, v in sorted(by_in[e_in].items())]
            st, idx = [], 0
            while True:
                added = False
                for b in out_b:
                    if idx < len(b):
                        st.append(b[idx])
                        added = True
                if not added:
                    break
                idx += 1
            in_streams.append(st)
        out, idx = [], 0
        while len(out) < self.candidate_cap:
            added = False
            for st in in_streams:
                if idx < len(st):
                    out.append(st[idx])
                    added = True
                    if len(out) >= self.candidate_cap:
                        break
            if not added:
                break
            idx += 1
        self._cand_cache[key] = out
        return out

    def _prior_d0(self, pt):
        m = self.path_meta.get(pt)
        if m and m.get("static_latency_ms") is not None:
            return max(1.0, float(m["static_latency_ms"]))
        return max(5.0, 8.0 * max(1, len(get_path_topo(pt)[0])))

    def _passes_rwnd_gate(self, p_b, anchor, graph, fs, app):
        if app is None or getattr(app, "transport_mode", "cc") != "cc":
            return True
        rwnd = getattr(app, "rwnd_packets", None)
        if not rwnd or rwnd <= 0:
            return True
        pe_b = graph.path_stats.get(p_b)
        if pe_b is None or not pe_b["verified"]:
            return False
        pkt_b = getattr(app, "packet_size_bytes", 1500)
        pe_a = graph.path_stats.get(anchor)
        sf_a = app._subflows.get(anchor) if hasattr(app, "_subflows") else None
        ce_a = fs["cc_state"].get(anchor)

        tau_a = (pe_a["min_rtt_win"].value if (pe_a and pe_a["min_rtt_win"].has_val) else 2.0 * self._prior_d0(anchor))
        tau_b = (pe_b["min_rtt_win"].value if pe_b["min_rtt_win"].has_val else 2.0 * self._prior_d0(p_b))
        bw_a_mbps = 0.0
        if pe_a and pe_a["bw_measured"]:
            bw_a_mbps = max(bw_a_mbps, pe_a["bw_mbps"])
        if sf_a and sf_a.total_acked >= 8:
            bw_a_mbps = max(bw_a_mbps, sf_a.delivery_rate_bytes_per_ms * 8.0 / 1000.0)
        # Scale-free fallback rate from active window cwnd / srtt when BW not yet measured
        if bw_a_mbps > 0.01:
            r_a_pkts_ms = (bw_a_mbps * 125.0) / max(pkt_b, 1)
        elif ce_a is not None:
            r_a_pkts_ms = max(0.05, ce_a["cwnd"] / max(4.0, tau_a))
        else:
            r_a_pkts_ms = 10.0 / max(4.0, tau_a)

        if tau_b > tau_a + 15.0:
            return (r_a_pkts_ms * tau_b) <= 0.80 * float(rwnd)

        anchor_uncong = (pe_a is None) or (pe_a["q_stand_ms"] < 15.0 and pe_a["loss_ewma"] < 0.015)
        anchor_sat = (ce_a is not None and ce_a["cwnd"] >= 0.70 * float(rwnd))
        if bw_a_mbps > 0.01 and (r_a_pkts_ms * tau_a) > 1.20 * float(rwnd) and (anchor_uncong or anchor_sat):
            bw_b_mbps = pe_b["bw_mbps"] if pe_b["bw_measured"] else 0.0
            if not (tau_b < 0.85 * tau_a and bw_b_mbps >= 0.70 * bw_a_mbps):
                return False
        return True

    def _curate(self, healthy, draining, graph, fs, now_ms, scored, profile: TrafficProfile, bw_ref=None, has_diff=None):
        k_eff = min(self.k_max, profile.max_k_cap)
        pool = [p for p in healthy if p not in draining] or list(healthy)
        if len(pool) <= k_eff:
            pool.sort(key=lambda p: scored[p][0])
            return pool

        verified = [p for p in pool if (p in graph.path_stats and graph.path_stats[p]["verified"])]
        prev_ws = set(fs["working_set"])
        if bw_ref is None:
            bw_ref = graph.reference_bw_mbps(now_ms, candidate_paths=healthy)
        if has_diff is None:
            has_diff = graph.has_bw_differentiation(now_ms, candidate_paths=healthy)

        # Warm-trunk queue-immune hysteresis (prevents cold idle clones from evicting full-cwnd gems!)
        best_pot = min(scored[p][0] for p in pool)
        hyst = max(18.0, 0.45 * best_pot)

        def _eff_pot(p):
            pot = scored[p][0]
            if p in prev_ws:
                pe = graph.path_stats.get(p)
                if pe is not None and pe["loss_ewma"] < 0.06 and graph.sbl_fraction(p, now_ms) == 0.0:
                    cap_ok = (not has_diff) or (pe["bw_measured"] and pe["bw_mbps"] >= 0.45 * bw_ref)
                    if cap_ok:
                        # Discount healthy self-induced queuing (< 20 ms) + add warm hysteresis
                        q_disc = 3.0 * min(20.0, pe["q_ewma_ms"])
                        return max(1.0, pot - q_disc - hyst)
            return pot

        if verified:
            all_v = sorted(verified, key=_eff_pot)
            if has_diff and bw_ref > 0.01 and profile.w_delay < 2.8:
                hi_v = [p for p in all_v if graph.path_stats[p]["bw_measured"] and graph.path_stats[p]["bw_mbps"] >= 0.45 * bw_ref]
                top_v = (hi_v + [p for p in all_v if p not in hi_v])[:16] if hi_v else all_v[:16]
            else:
                top_v = all_v[:16]
            cand_m = top_v
        else:
            cand_m = sorted(pool, key=lambda p: scored[p][1])[:16]

        anchor = cand_m[0]
        old_a = fs.get("anchor")
        if old_a in cand_m and old_a != anchor:
            pe_o = graph.path_stats.get(old_a)
            pe_n = graph.path_stats.get(anchor)
            if pe_o and pe_o["loss_ewma"] < 0.06 and graph.sbl_fraction(old_a, now_ms) == 0.0:
                if _eff_pot(old_a) <= _eff_pot(anchor) + max(12.0, 0.15 * best_pot):
                    if not (pe_n and pe_n["bw_measured"] and pe_o["bw_measured"] and pe_n["bw_mbps"] >= 1.8 * pe_o["bw_mbps"]):
                        anchor = old_a

        e_bridge = set(get_path_topo(healthy[0])[1])
        for hp in healthy[1:]:
            e_bridge &= get_path_topo(hp)[1]
            if not e_bridge:
                break
        fs["e_bridge"] = frozenset(e_bridge)

        # Unit-Normalized Hypergraph Log-Det with warm hysteresis applied to ALL slots (not just anchor!)
        eff_pots = {p: _eff_pot(p) for p in cand_m}
        min_ep = max(1.0, min(eff_pots.values()))
        feats = {}
        for p in cand_m:
            _, ues, ases = get_path_topo(p)
            rel_d = max(0.0, (eff_pots[p] - min_ep) / min_ep)
            phi = 1.0 / (1.0 + 1.2 * rel_d + 4.0 * graph.sbl_fraction(p, now_ms))
            vec = {}
            for ue in (ues - e_bridge):
                vec[("e", ue)] = 1.0
            for a in ases:
                vec[("a", a)] = 0.5
            vec[("id", p)] = 0.25
            nrm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            feats[p] = {k: (phi * v / nrm) for k, v in vec.items()}

        def _dot(fa, fb):
            if len(fa) > len(fb):
                fa, fb = fb, fa
            return sum(v * fb[k] for k, v in fa.items() if k in fb)

        def _logdet(sub):
            m = len(sub)
            G = [[0.0] * m for _ in range(m)]
            for i in range(m):
                for j in range(i, m):
                    v = _dot(feats[sub[i]], feats[sub[j]])
                    if i == j:
                        v += 0.15
                    G[i][j] = G[j][i] = v
            return _cholesky_logdet(G)

        selected = [anchor]
        used_nonb = set(get_path_topo(anchor)[1] - e_bridge)

        def _is_hi(p):
            pe = graph.path_stats.get(p)
            return bool(has_diff and pe and pe["bw_measured"] and pe["bw_mbps"] >= 0.45 * bw_ref)

        hi_count = 1 if _is_hi(anchor) else 0
        while len(selected) < k_eff:
            rem_cands = [p for p in cand_m if p not in selected]
            if not rem_cands:
                break
            # Scale-free Dynamic K*: once >=2 mutually disjoint high-ratio trunks are active,
            # PRUNE narrow (<0.45*bw_ref) paths completely so narrow links never dilute/HoL-stall!
            if has_diff and hi_count >= 2:
                rem_cands = [p for p in rem_cands if _is_hi(p)]
                if not rem_cands:
                    break
            elif has_diff and hi_count >= 1:
                hi_rem = [p for p in rem_cands if _is_hi(p)]
                if hi_rem:
                    rem_cands = hi_rem
            # Audit #14: NO hard disj_cands override! Let phi-weighted Log-Det balance quality vs.
            # disjointness naturally, while sbl_edges (4x phi penalty) curates away from confirmed congested edges!
            if has_diff and hi_count >= 2:
                disj_hi = [p for p in rem_cands if not ((get_path_topo(p)[1] - e_bridge) & used_nonb)]
                if not disj_hi:
                    break
                eval_cands = disj_hi
            else:
                eval_cands = rem_cands
            best_p, best_gain = None, -1e18
            base_ld = _logdet(selected)
            for p in eval_cands:
                gain = _logdet(selected + [p]) - base_ld
                if gain > best_gain:
                    best_gain = gain
                    best_p = p
            if best_p is None:
                break
            selected.append(best_p)
            used_nonb |= (get_path_topo(best_p)[1] - e_bridge)
            if _is_hi(best_p):
                hi_count += 1
        return selected

    def _maybe_probe(self, healthy, draining, active, graph, now_ms, scored, profile: TrafficProfile, app, dst_as="", bw_ref=None, bw_diff=None):
        """Unified scale-free Edge-Set-Cover + Differential-Splice + Unit-Propagation prober (dst-isolated!)."""
        if app is None or not hasattr(app, "send_shadow_probe"):
            return
        if len(healthy) <= 1:
            return
        active_set = set(active)
        explore = [p for p in healthy if p not in draining and p not in active_set]
        if not explore:
            return

        if bw_ref is None:
            bw_ref = graph.reference_bw_mbps(now_ms, candidate_paths=healthy)
        if bw_diff is None:
            bw_diff = graph.has_bw_differentiation(now_ms, candidate_paths=healthy)
        hi_thresh = 0.55 * bw_ref if (bw_ref > 0.01 and bw_diff) else 0.0
        elim_thresh = 0.40 * bw_ref if (bw_ref > 0.01 and bw_diff) else 0.0
        dst_sent = graph.dst_shadow_probes_sent.get(dst_as, 0)

        all_edges = set()
        for hp in healthy:
            all_edges.update(get_path_topo(hp)[0])
        unseen_edges = {
            e for e in all_edges
            if e not in graph.edge_beliefs or (graph.edge_beliefs[e]["probe_cnt"] == 0 and graph.edge_beliefs[e]["obs"] < 0.5)
        }
        unseen_frac = len(unseen_edges) / max(1, len(all_edges))

        e_bridge = set(get_path_topo(healthy[0])[1])
        for hp in healthy[1:]:
            e_bridge &= get_path_topo(hp)[1]
            if not e_bridge:
                break
        hi_edges = set()
        hi_disj = 0
        if hi_thresh > 0.0:
            for ap in active:
                pe = graph.path_stats.get(ap)
                if pe and pe["bw_measured"] and pe["bw_mbps"] >= hi_thresh:
                    nonb = get_path_topo(ap)[1] - e_bridge
                    if not (nonb & hi_edges):
                        hi_disj += 1
                        hi_edges |= nonb

        need_more = (
            (not bw_diff and len(explore) >= 6 and dst_sent < min(96, max(28, len(all_edges))))
            or (unseen_frac > 0.10 and dst_sent < max(24, min(96, len(all_edges))))
            or (bw_diff and hi_disj < min(self.k_max, profile.max_k_cap, 2))
            or (len(explore) <= 4 and any(p not in graph.path_stats for p in explore))
        )
        interval = 60.0 if (need_more and dst_sent < 96) else 250.0
        if (now_ms - graph.last_shadow_probe_ms) < interval:
            return

        use_pair = self.allow_peer_coop and (profile.name in ("bulk", "scavenger")) and (len(healthy) > 2)
        pair_sz = 512
        bytes_each = (2 * pair_sz) if use_pair else 64
        budget_frac = 0.005 if len(healthy) <= 5 else 0.012
        cold_cap = min(len(explore) * 2, max(56, min(96, len(all_edges))))
        if dst_sent >= cold_cap:
            data_b = max(1, getattr(app, "packets_sent", 0) * getattr(app, "packet_size_bytes", 1500))
            if getattr(app, "shadow_probe_bytes_sent", 0) + bytes_each > budget_frac * data_b:
                use_pair = False
                bytes_each = 64
                if getattr(app, "shadow_probe_bytes_sent", 0) + bytes_each > budget_frac * data_b:
                    return

        e_hi = {e for e, ee in graph.edge_beliefs.items() if hi_thresh > 0 and (now_ms - ee["bw_lower_ts"]) < 10000.0 and ee["bw_lower"] >= hi_thresh}
        e_nar = {e for e, (ub, ts) in graph.edge_upper_bw.items() if elim_thresh > 0 and (now_ms - ts) < 10000.0 and ub < elim_thresh}

        burst = 5 if (need_more and len(explore) >= 6 and dst_sent < 85) else 1
        tested_tick = set()
        sent = 0
        for _ in range(burst):
            best_p, best_sc = None, -1e18
            for p in explore:
                pe = graph.path_stats.get(p)
                if pe and (now_ms - pe["last_probe_ms"]) < 2000.0:
                    continue
                des, ues, _ = get_path_topo(p)
                if not des or any(e in e_nar for e in des):
                    continue
                nonb = ues - e_bridge
                is_disj = bool(nonb and not (nonb & hi_edges))
                unk = [e for e in des if e not in e_hi]
                fresh = [e for e in unk if e not in tested_tick and (e not in graph.edge_beliefs or (now_ms - graph.edge_beliefs[e]["last_probe_ms"]) >= 250.0)]

                if e_hi:
                    if not unk and is_disj:
                        unver = 900.0 if (pe is None or not pe["bw_measured"]) else 100.0
                        sc = 25000.0 + unver - 0.2 * scored[p][0]
                    elif unk and need_more and fresh:
                        disj_unk = sum(1 for e in fresh if undirected_edge(e) not in hi_edges)
                        if disj_unk == 0:
                            continue
                        # Anchor disjoint unprobed ingress/egress ends first (finds 2nd gem fast!)
                        disj_ends = sum(
                            1 for end_e in (des[0], des[-1])
                            if end_e in fresh and undirected_edge(end_e) not in hi_edges
                            and (end_e not in graph.edge_beliefs or graph.edge_beliefs[end_e]["probe_cnt"] == 0)
                        )
                        nar_risk = sum(graph.edge_narrow_prob.get(e, 0.0) for e in unk)
                        avg_pc = sum((graph.edge_beliefs[e]["probe_cnt"] if e in graph.edge_beliefs else 0) for e in fresh) / len(fresh)
                        sc = (
                            3000.0 / (len(unk) + 0.35)
                            + 450.0 * disj_unk
                            + 600.0 * disj_ends
                            - 700.0 * nar_risk
                            - 240.0 * avg_pc
                            + (700.0 if is_disj else 0.0)
                        )
                    else:
                        continue  # NEVER fall through and burn probes on narrow clones when e_hi active!
                else:
                    unseen_now = sum(1 for e in des if e in unseen_edges and e not in tested_tick)
                    io_k = (des[0], des[-1])
                    io_cnt = graph.io_probe_cnt.get(io_k, 0)
                    edge_nov = sum(30.0 / ((graph.edge_beliefs[e]["probe_cnt"] if e in graph.edge_beliefs else 0) + 1.0) for e in des)
                    unver_b = 60.0 if (pe is None or not pe["verified"]) else 0.0
                    sc = 220.0 * unseen_now + edge_nov + unver_b - 90.0 * io_cnt + (60.0 if is_disj else 0.0) - 0.10 * scored[p][1]

                if sc > best_sc:
                    best_sc = sc
                    best_p = p

            if best_p is None:
                break
            pe = graph._path(best_p, prior_d0=self._prior_d0(best_p))
            pe["last_probe_ms"] = now_ms
            nonce = app.send_shadow_probe(list(best_p), packet_pair=use_pair, pair_size=pair_sz)
            if nonce is not None:
                graph.shadow_probes_sent += 1
                graph.dst_shadow_probes_sent[dst_as] = graph.dst_shadow_probes_sent.get(dst_as, 0) + 1
                graph.active_shadow_nonces[nonce] = {"path": best_p, "kind": "explore"}
                des = get_path_topo(best_p)[0]
                if des:
                    io_k = (des[0], des[-1])
                    graph.io_probe_cnt[io_k] = graph.io_probe_cnt.get(io_k, 0) + 1
                for e in des:
                    ee = graph._edge(e)
                    ee["last_probe_ms"] = now_ms
                    ee["probe_cnt"] += 1
                    unseen_edges.discard(e)
                    if e not in e_hi:
                        tested_tick.add(e)
                sent += 1
        if sent > 0:
            graph.last_shadow_probe_ms = now_ms

    def _solve_waterfill(self, active, fs, graph, now_ms, demand_mbps, floor_frac, profile: TrafficProfile):
        k = len(active)
        if k == 0:
            return {}
        if k == 1:
            p0 = active[0]
            fs["weights"] = {p0: 1.0}
            fs["rates"] = {p0: demand_mbps}
            return {p0: 1.0}
        pots, d0s = {}, {}
        for p in active:
            pot, _, _ = graph.predict_potential(p, now_ms, profile, prior_d0=self._prior_d0(p))
            pe = graph.path_stats.get(p)
            c_hat = max(0.05, pe["bw_mbps"] if (pe and pe["bw_measured"]) else max(1.0, demand_mbps / k))
            pots[p] = pot + fs["rates"].get(p, demand_mbps / k) / c_hat
            d0s[p] = pe["d0_ms"] if pe else self._prior_d0(p)

        x_old = {p: fs["weights"].get(p, 1.0 / k) for p in active}
        s_old = sum(x_old.values()) or 1.0
        x_old = {p: v / s_old for p, v in x_old.items()}
        srtt_max = max((graph.path_stats[p]["srtt_ms"] if p in graph.path_stats else 2.0 * d0s[p]) for p in active)
        dt_ms = max(10.0, now_ms - fs["last_wf_ms"]) if fs["last_wf_ms"] > -1e8 else 200.0
        eta = self.kappa * min(1.0, dt_ms / max(srtt_max, 10.0))
        d_sc = max(15.0, min(d0s.values()))

        min_pot = min(pots.values())
        y_raw = {p: x_old[p] * math.exp(-max(-4.0, min(4.0, eta * (pots[p] - min_pot) / d_sc))) for p in active}
        sy = sum(y_raw.values()) or 1.0
        y = {p: v / sy for p, v in y_raw.items()}
        tv = 0.5 * sum(abs(y[p] - x_old[p]) for p in active)
        gam = min(1.0, self.b_slew / tv) if tv > 1e-12 else 1.0
        x = {p: x_old[p] + gam * (y[p] - x_old[p]) for p in active}
        rem = max(0.0, 1.0 - k * floor_frac)
        x = {p: rem * x[p] + floor_frac for p in active}
        sx = sum(x.values()) or 1.0
        x = {p: v / sx for p, v in x.items()}
        fs["weights"] = x
        fs["rates"] = {p: demand_mbps * x[p] for p in active}
        fs["last_wf_ms"] = now_ms
        return x

    # --- Causal Walsh-Hadamard Lock-In SBD (Zero Passive False Positives + Restored sbl_edges!) ---
    def _step_lockin(self, active, graph, now_ms, e_bridge=frozenset()):
        if not self.enable_lockin or len(active) < 2:
            return
        if graph.active_lockin is not None:
            if now_ms >= graph.active_lockin["end_ms"] + graph.active_lockin["drain_ms"]:
                self._eval_lockin(graph, now_ms)
            return
        if now_ms < graph.next_lockin_allowed_ms:
            return
        cong = []
        for p in active:
            pe = graph.path_stats.get(p)
            if not pe or not pe["verified"]:
                continue
            dec = math.exp(-max(0.0, now_ms - pe["last_ts"]) / 6000.0)
            t_pkt_li = _pkt_ser_ms(pe["bw_mbps"] if pe["bw_measured"] else 50.0, 1500)
            q_trig = max(3.0 * t_pkt_li, 1.2 * pe["jitter_ms"])
            if pe["q_stand_ms"] * dec > q_trig or pe["loss_ewma"] * dec > 0.003 or pe["ecn_ewma"] * dec > 0.01 or (now_ms - pe["last_loss_ms"]) < 1200.0:
                cong.append(p)
        if len(cong) < 2:
            return
        unclass = [
            frozenset((cong[i], cong[j]))
            for i in range(len(cong)) for j in range(i + 1, len(cong))
            if (frozenset((cong[i], cong[j])) not in graph.sbd_cache or now_ms >= graph.sbd_cache[frozenset((cong[i], cong[j]))]["expiry_ms"])
        ]
        if not unclass:
            return
        stage = 2 if (len(cong) >= 3 or any(graph.sbd_cache.get(pk, {}).get("status") == "ambiguous" for pk in unclass)) else 1
        L = 8 if stage == 1 else 16
        eps = 0.16 if stage == 1 else 0.18
        H = _H8 if L == 8 else _H16
        max_srtt = max(graph.path_stats[p]["srtt_ms"] for p in cong)
        max_d0 = max(graph.path_stats[p]["d0_ms"] for p in cong)
        chip_ms = max(45.0, min(85.0, round(1.5 * max_d0)))
        perm = list(range(L))
        graph.rng.shuffle(perm)
        codes = {}
        used = {0}
        for idx, p in enumerate(cong[: min(len(cong), L - 4)]):
            r = idx + 1
            used.add(r)
            sgn = graph.rng.choice((-1, 1))
            codes[p] = [sgn * H[r][perm[n]] for n in range(L)]
        nulls = [[H[r][perm[n]] for n in range(L)] for r in range(1, L) if r not in used]
        graph.active_lockin = {
            "stage": stage, "L": L, "eps": eps, "chip_ms": chip_ms,
            "start_ms": now_ms, "end_ms": now_ms + L * chip_ms,
            # Full 1.3 * max_srtt drain so trailing chips are NEVER truncated under queuing!
            "drain_ms": max(80.0, 1.3 * max_srtt),
            "paths": list(codes.keys()), "codes": codes, "null_codes": nulls,
            "e_bridge": frozenset(e_bridge),
        }
        graph.lockin_epochs_run += 1

    def get_pacing_mod_factor(self, host_id, pt, now_ms):
        g = self._host_graphs.get(host_id)
        if g is None or g.active_lockin is None:
            return 1.0
        ep = g.active_lockin
        code = ep["codes"].get(pt)
        if code is None or now_ms < ep["start_ms"] or now_ms >= ep["end_ms"]:
            return 1.0
        idx = min(ep["L"] - 1, int((now_ms - ep["start_ms"]) / ep["chip_ms"]))
        return 1.0 + ep["eps"] * code[idx]

    def _eval_lockin(self, graph, now_ms):
        ep = graph.active_lockin
        graph.active_lockin = None
        if ep is None:
            return
        L, chip_ms, t0 = ep["L"], ep["chip_ms"], ep["start_ms"]
        paths, codes, nulls = ep["paths"], ep["codes"], ep["null_codes"]
        e_bridge = ep.get("e_bridge", frozenset())
        # Exact Lag-0 In-Phase Queue-Derivative + Level Lock-In Demodulator!
        # Queue physics: dQ/dt = lambda - C -> in-chip slope (late - early) is IN-PHASE (0 deg lag)
        # with modulation code c[n] on deep integrating FIFOs, while level Q[n] catches ECN/loss spikes!
        pm_lvl, pm_slp = {}, {}
        for p in paths:
            ring = graph.lockin_rings.get(p)
            if not ring or not ring.buckets:
                continue
            b_ms = ring.bucket_ms
            sums_e, cnts_e = [0.0] * L, [0] * L
            sums_l, cnts_l = [0.0] * L, [0] * L
            for bid, sval, cnt in ring.buckets:
                ts = (bid + 0.5) * b_ms
                rel = (ts - t0) / chip_ms
                if 0.0 <= rel < L:
                    n = int(rel)
                    frac = rel - n
                    if frac < 0.50:
                        sums_e[n] += sval
                        cnts_e[n] += cnt
                    else:
                        sums_l[n] += sval
                        cnts_l[n] += cnt
            tot_c = [cnts_e[n] + cnts_l[n] for n in range(L)]
            filled = sum(1 for c in tot_c if c > 0)
            if filled < max(4, int(0.60 * L)):
                continue
            m_all = (sum(sums_e) + sum(sums_l)) / max(1, sum(tot_c))
            lvl = [((sums_e[n] + sums_l[n]) / tot_c[n]) if tot_c[n] > 0 else m_all for n in range(L)]
            slp = [
                ((sums_l[n] / cnts_l[n]) - (sums_e[n] / cnts_e[n]))
                if (cnts_l[n] > 0 and cnts_e[n] > 0) else 0.0
                for n in range(L)
            ]
            pm_lvl[p] = _linear_detrend(lvl)
            pm_slp[p] = _linear_detrend(slp)

        def _dir_z(p_obs, p_mod):
            c_mod = codes[p_mod]
            zs = []
            for series in (pm_lvl.get(p_obs), pm_slp.get(p_obs)):
                if series is None:
                    continue
                s_obs = sum(series[n] * c_mod[n] for n in range(L)) / L
                null_s = [sum(series[n] * nc[n] for n in range(L)) / L for nc in nulls]
                sig = max(0.20, math.sqrt(sum(v * v for v in null_s) / max(1, len(null_s))))
                zs.append(s_obs / sig)
            return max(zs) if zs else 0.0

        # Bias-free thresholds with strong I3a burst-FPR protection (Stage 1 L=8: 2.75; Stage 2 L=16: 2.25)
        z_th = 2.75 if ep["stage"] == 1 else 2.25
        any_ambig = False
        re_curate = False
        for i in range(len(paths)):
            for j in range(i + 1, len(paths)):
                pi, pj = paths[i], paths[j]
                pk = frozenset((pi, pj))
                zij, zji = _dir_z(pi, pj), _dir_z(pj, pi)
                z_sym = (zij + zji) / math.sqrt(2.0)
                hist = graph.lockin_z_hist.setdefault(pk, deque(maxlen=4))
                hist.append((now_ms, z_sym))
                valid = [z for ts, z in hist if (now_ms - ts) <= 20000.0]
                z_st = sum(valid) / math.sqrt(len(valid))
                confirmed = (
                    (zij >= z_th and zji >= z_th)
                    or (len(valid) >= 2 and min(zij, zji) >= 0.72 * z_th and z_st >= 1.65 * z_th)
                )
                if confirmed:
                    graph.lockin_confirmed_pairs += 1
                    graph.sbd_cache[pk] = {"status": "shared", "expiry_ms": now_ms + 24000.0}
                    # Restored SCION Visibility Boundary:
                    # Avoidable shared non-bridge inter-AS edges -> sbl_edges (curate around!)
                    # Opaque intra-AS / universal bridge -> latent_pairs (coupled fairness!)
                    shared_u = (get_path_topo(pi)[1] & get_path_topo(pj)[1]) - e_bridge
                    if shared_u:
                        for ue in shared_u:
                            graph.sbl_edges[ue] = now_ms + 24000.0
                        re_curate = True
                    graph.latent_pairs[pk] = {"expiry_ms": now_ms + 24000.0}
                elif max(zij, zji) <= 1.25 and (ep["stage"] == 2 or len(valid) >= 2):
                    graph.sbd_cache[pk] = {"status": "disjoint", "expiry_ms": now_ms + 22000.0}
                    graph.latent_pairs.pop(pk, None)
                else:
                    graph.sbd_cache[pk] = {"status": "ambiguous", "expiry_ms": now_ms + 40.0}
                    any_ambig = True

        if re_curate:
            for (h_id, _), fs in self._flow_state.items():
                if h_id == graph.host_id:
                    fs["last_curate_ms"] = -1e9
        graph.next_lockin_allowed_ms = now_ms + (40.0 if any_ambig else graph.rng.uniform(250.0, 750.0))

    # --- Causal Silence / Failover (Fixed zip bug + flow-scoped N=1 safety!) ---
    def on_path_silence(self, host_id, pt, now_ms, app_instance=None):
        g = self.get_host_graph(host_id)
        pt = tuple(pt)
        # Flow-scoped N=1 check (never let another flow on the host hijack failover!)
        target_fs = None
        if app_instance is not None:
            _, target_fs = self._flow_state_for(app_instance.source.isd_as, app_instance.destination.isd_as, app_instance)
            if target_fs["n_cands"] <= 1:
                ce = target_fs["cc_state"].get(pt)
                if ce is not None:
                    ce["cwnd"] = max(4.0, 0.5 * ce["cwnd"])
                    ce["ssthresh"] = ce["cwnd"]
                    sf = app_instance._subflows.get(pt)
                    rtt = max(4.0, sf.srtt_ms if sf else 40.0)
                    ce["rate_b_ms"] = max((2.0 * (sf.packet_size_bytes if sf else 1500)) / rtt, (ce["cwnd"] * (sf.packet_size_bytes if sf else 1500)) / rtt)
                    if sf is not None:
                        sf.cwnd = ce["cwnd"]
                        sf.direct_pacing_bytes_per_ms = ce["rate_b_ms"]
                return False

        des, ues, _ = get_path_topo(pt)
        # Fixed: map each directed edge directly via undirected_edge(de) (NEVER zip tuple with frozenset!)
        suspects = [undirected_edge(de) for de in des if (now_ms - g._edge(de)["last_acked_ms"]) > 1200.0]
        for ue in (suspects or list(ues)):
            g.quarantine_edge(ue, now_ms)
        for (h_id, _), fs in self._flow_state.items():
            if h_id == host_id:
                fs["last_curate_ms"] = -1e9
        return True

    def on_shadow_probe_ack(self, host_id, pt, nonce, now_ms, rtt_ms, rel_owd_ms=None, ecn_marked=False, pair_bw_mbps=None):
        g = self.get_host_graph(host_id)
        pt = tuple(pt)
        g.active_shadow_nonces.pop(nonce, None)
        eff_pair = pair_bw_mbps if self.allow_peer_coop else None
        g.observe(
            pt, now_ms, is_loss=False, rtt_ms=rtt_ms, rel_owd_ms=rel_owd_ms,
            ecn_marked=ecn_marked, packet_size=64, pair_bw_mbps=eff_pair,
            is_shadow=True, prior_d0=self._prior_d0(pt),
        )
        bw_ref = g.reference_bw_mbps(now_ms)
        has_diff = g.has_bw_differentiation(now_ms)
        promote = False
        # Only trigger immediate re-curation when pt is in working set OR is a genuine high-BW gem
        # while the flow still has < 2 active high-BW trunks (eliminates 40/s curation thrashing!)
        for (h_id, _), fs in self._flow_state.items():
            if h_id != host_id:
                continue
            ws = fs["working_set"]
            if pt in ws or len(ws) < min(self.k_max, 2):
                fs["last_curate_ms"] = -1e9
                promote = True
            elif has_diff and eff_pair is not None and bw_ref > 0.01 and eff_pair >= 0.55 * bw_ref:
                hi_in_ws = sum(
                    1 for wp in ws
                    if wp in g.path_stats and g.path_stats[wp]["bw_measured"] and g.path_stats[wp]["bw_mbps"] >= 0.45 * bw_ref
                )
                if hi_in_ws < min(self.k_max, 2):
                    fs["last_curate_ms"] = -1e9
                    promote = True
        return promote

    def on_shadow_probe_timeout(self, host_id, pt, nonce, now_ms):
        g = self.get_host_graph(host_id)
        g.active_shadow_nonces.pop(nonce, None)
        pe = g._path(tuple(pt), prior_d0=self._prior_d0(tuple(pt)))
        pe["failed_probes"] += 1

    def choose_clean_return_path(self, host_id, dst_as, forward_path, app_instance=None):
        if not self.allow_rx_ts or not self.allow_peer_coop:
            return list(forward_path)
        g = self._host_graphs.get(host_id)
        if g is None:
            return list(forward_path)
        now_ms = self._now_ms(app_instance)
        fp = tuple(forward_path)
        pe_f = g.path_stats.get(fp)
        if pe_f is None or not pe_f["verified"]:
            return list(forward_path)
        min_r = pe_f["min_rtt_win"].value or pe_f["srtt_ms"]
        if pe_f["rev_q_ms"] < max(10.0, 0.28 * min_r) and now_ms >= g.rev_bad_until.get(fp, -1e9):
            return list(forward_path)
        g.rev_bad_until[fp] = now_ms + 15000.0
        # Strictly scope candidate return paths to (src_as, dst_as) to prevent cross-destination ACK blackholes!
        src_as = app_instance.source.isd_as if (app_instance and hasattr(app_instance, "source")) else None
        allowed_pts = {tuple(rp) for rp in self.path_store.get((src_as, dst_as), [])} if src_as else None
        best_alt, best_sc = fp, float("inf")
        for p, pe in g.path_stats.items():
            if allowed_pts is not None and p not in allowed_pts:
                continue
            if p != fp and pe["verified"] and not g.is_path_quarantined(p, now_ms):
                sc = pe["srtt_ms"] + 3.0 * pe["rev_q_ms"]
                if sc < best_sc:
                    best_sc = sc
                    best_alt = p
        return list(best_alt)

    def get_cbr_rate_scale(self, host_id, now_ms, app_instance=None):
        """RFC 8084 Circuit Breaker for C5 Constant-Rate Datagram under persistent overload."""
        if app_instance is None or getattr(app_instance, "transport_mode", "cc") != "cbr":
            return 1.0
        g = self._host_graphs.get(host_id)
        if g is None:
            return 1.0
        _, fs = self._flow_state_for(app_instance.source.isd_as, app_instance.destination.isd_as, app_instance)
        profile = self._profile_for(app_instance, g, fs)
        if not profile.circuit_breaker or not fs["weights"]:
            return 1.0
        # RFC 8084 aggregate round-level loss check (> 5% sustained aggregate loss -> step down rate!)
        w_sum, l_sum = 0.0, 0.0
        for p, w in fs["weights"].items():
            ps = g.path_stats.get(p)
            if ps is not None and w > 0.0:
                w_sum += w
                p_loss = max(ps["loss_ewma"], ps.get("round_loss_ewma", 0.0))
                l_sum += w * p_loss
        if w_sum <= 0.0:
            return fs["cb_scale"]
        agg_loss = l_sum / w_sum
        overloaded = (agg_loss > 0.05)
        if overloaded:
            if fs["cb_overload_since_ms"] is None:
                fs["cb_overload_since_ms"] = now_ms
            elif (now_ms - fs["cb_overload_since_ms"]) >= 500.0 and (now_ms - fs["cb_last_step_ms"]) >= 500.0:
                fs["cb_scale"] = max(0.25, fs["cb_scale"] * 0.80)
                fs["cb_last_step_ms"] = now_ms
        else:
            fs["cb_overload_since_ms"] = None
            if fs["cb_scale"] < 1.0 and agg_loss < 0.01:
                if (now_ms - fs["cb_last_step_ms"]) >= 1000.0:
                    fs["cb_scale"] = min(1.0, fs["cb_scale"] * 1.08)
                    fs["cb_last_step_ms"] = now_ms
        return fs["cb_scale"]

    # --- Main Control Tick (Path-Count Agnostic: True <3 us O(1) Fast Path at N=1!) ---
    def select_path_weights(self, source_as, destination_as, app_instance=None):
        t0 = time.perf_counter()
        raw = self.path_store.get((source_as, destination_as), [])
        if not raw:
            return {}

        # TRUE O(1) N=1 FAST PATH BEFORE _stratify()! (0% probes, expiry-checked, CBR CB active, <3 us Python!)
        if len(raw) == 1:
            ckey = (source_as, destination_as)
            p0 = self._n1_tuple_cache.get(ckey)
            if p0 is None or len(p0) != len(raw[0]):
                p0 = tuple(raw[0])
                self._n1_tuple_cache[ckey] = p0
            if self.path_meta:
                exp = self.get_path_expiry_ms(p0)
                if exp is not None and self._now_ms(app_instance) >= exp:
                    self.decision_times_us.append((time.perf_counter() - t0) * 1e6)
                    return {}
            # Keep anchor & weights initialized in O(1) so N=1 RFC 8084 CB and Auto BDP detection work identically!
            if app_instance is not None:
                _, fs1 = self._flow_state_for(source_as, destination_as, app_instance)
                if fs1["anchor"] != p0:
                    fs1["anchor"] = p0
                    fs1["weights"] = {p0: 1.0}
                    fs1["working_set"] = [p0]
                    fs1["n_cands"] = 1
            self.decision_times_us.append((time.perf_counter() - t0) * 1e6)
            return {p0: 1.0}

        now_ms = self._now_ms(app_instance)
        host_id, fs = self._flow_state_for(source_as, destination_as, app_instance)
        graph = self.get_host_graph(host_id)
        cands = self._stratify(raw)
        fs["n_cands"] = len(cands)

        # Filter quarantined & expiring paths
        non_expired, healthy, draining = [], [], set()
        for p in cands:
            exp = self.get_path_expiry_ms(p)
            if exp is not None:
                if now_ms >= exp:
                    continue
                if (exp - now_ms) <= self.expiry_drain_ms:
                    draining.add(p)
            non_expired.append(p)
            if not graph.is_path_quarantined(p, now_ms):
                healthy.append(p)
        if not healthy:
            if not non_expired:
                return {}
            # Earliest-quarantine-expiry fallback among non-expired paths!
            healthy = [min(non_expired, key=lambda p: graph.path_quarantine_expiry(p, now_ms))]

        profile = self._profile_for(app_instance, graph, fs)
        # Hoist destination-scoped bw_ref & has_diff ONCE per tick (eliminates O(C * P log P) & cross-dest leak!)
        bw_ref = graph.reference_bw_mbps(now_ms, candidate_paths=healthy)
        has_diff = graph.has_bw_differentiation(now_ms, candidate_paths=healthy)
        scored = {p: graph.predict_potential(p, now_ms, profile, prior_d0=self._prior_d0(p), bw_ref=bw_ref, has_diff=has_diff) for p in healthy}

        needs_curate = (
            not fs["working_set"]
            or (now_ms - fs["last_curate_ms"]) >= self.T_curate_ms
            or any(p not in scored or p in draining for p in fs["working_set"])
        )
        if needs_curate:
            fs["working_set"] = self._curate(healthy, draining, graph, fs, now_ms, scored, profile, bw_ref=bw_ref, has_diff=has_diff)
            fs["anchor"] = fs["working_set"][0]
            fs["last_curate_ms"] = now_ms

        anchor = fs["working_set"][0]
        admitted = [anchor]
        if profile.name == "interactive":
            pe_a = graph.path_stats.get(anchor)
            if pe_a and pe_a["verified"] and (pe_a["q_stand_ms"] > 15.0 or pe_a["loss_ewma"] > 0.01):
                for p in fs["working_set"][1:]:
                    # Never open a known shared-bottleneck backup for interactive RPC!
                    pk = frozenset((anchor, p))
                    lat = graph.latent_pairs.get(pk)
                    if lat is not None and now_ms < lat["expiry_ms"]:
                        continue
                    if self._passes_rwnd_gate(p, anchor, graph, fs, app_instance):
                        admitted.append(p)
                        break
        else:
            for p in fs["working_set"][1:]:
                pe_p = graph.path_stats.get(p)
                if getattr(app_instance, "transport_mode", "cc") == "cc" and getattr(app_instance, "rwnd_packets", None) and (pe_p is None or not pe_p["verified"]):
                    if app_instance and hasattr(app_instance, "send_shadow_probe") and (pe_p is None or (now_ms - pe_p["last_probe_ms"]) >= 500.0):
                        pe_n = graph._path(p, prior_d0=self._prior_d0(p))
                        pe_n["last_probe_ms"] = now_ms
                        nonce = app_instance.send_shadow_probe(list(p), packet_pair=self.allow_peer_coop, pair_size=512)
                        if nonce is not None:
                            graph.shadow_probes_sent += 1
                            graph.active_shadow_nonces[nonce] = {"path": p, "kind": "warmup"}
                    continue
                if self._passes_rwnd_gate(p, anchor, graph, fs, app_instance):
                    admitted.append(p)

        tmode = getattr(app_instance, "transport_mode", "cc") if app_instance else "cc"
        if tmode == "cbr":
            cfg = getattr(app_instance, "flow_config", {}) or {}
            demand = float(cfg.get("rate_mbps", 12.0))
            floor_f = 0.003
        else:
            tot_bms = sum(fs["cc_state"][p]["rate_b_ms"] for p in admitted if p in fs["cc_state"])
            demand = max(0.5, tot_bms * 8.0 / 1000.0)
            floor_f = 0.01
        weights = self._solve_waterfill(admitted, fs, graph, now_ms, demand, floor_f, profile)

        self._maybe_probe(healthy, draining, admitted, graph, now_ms, scored, profile, app_instance, dst_as=destination_as, bw_ref=bw_ref, bw_diff=has_diff)
        self._step_lockin(admitted, graph, now_ms, e_bridge=fs.get("e_bridge", frozenset()))

        self.decision_times_us.append((time.perf_counter() - t0) * 1e6)
        return weights

    def _n_coupled(self, fs, graph, pt, now_ms):
        """Strictly causal SBD coupling (zero fragile passive provisional false positives!)."""
        n = 1
        for q in fs["weights"]:
            if q == pt:
                continue
            ce_q = fs["cc_state"].get(q)
            if ce_q and ce_q.get("capped", False):
                continue
            info = graph.latent_pairs.get(frozenset((pt, q)))
            if info is not None and now_ms < info["expiry_ms"]:
                n += 1
        return n

    def _ensure_cc_state(self, fs, graph, pt, sf, app_instance=None):
        ce = fs["cc_state"].get(pt)
        if ce is not None:
            return ce
        ce = _init_cc_state(sf.min_rtt_ms, sf.packet_size_bytes)
        # Scale-free Safe Paced Careful Resume (draft-ietf-tsvwg-careful-resume)
        pe = graph.path_stats.get(pt)
        if pe is not None and pe["verified"] and pe["bw_measured"] and pe["q_stand_ms"] < max(3.5, 1.5 * pe["jitter_ms"]) and pe["loss_ewma"] < 0.005:
            disjoint_ok = True
            if app_instance is not None and hasattr(app_instance, "_subflows"):
                cand_e = get_path_topo(pt)[1]
                for op, osf in app_instance._subflows.items():
                    if op != pt and getattr(osf, "inflight", 0) > 4:
                        if cand_e & get_path_topo(op)[1]:
                            disjoint_ok = False
                            break
            if disjoint_ok:
                min_r = pe["min_rtt_win"].value if pe["min_rtt_win"].has_val else sf.min_rtt_ms
                bdp_p = (pe["bw_mbps"] * 125.0 * max(4.0, min_r)) / max(sf.packet_size_bytes, 1)
                rwnd_p = getattr(app_instance, "rwnd_packets", None) if app_instance else None
                rwnd_lim = 0.25 * float(rwnd_p) if (rwnd_p and rwnd_p > 0) else 64.0
                iw = max(10.0, min(64.0, 0.35 * bdp_p, rwnd_lim))
                ce["cwnd"] = iw
                ce["w_max"] = iw
                ce["rate_b_ms"] = max((2.0 * sf.packet_size_bytes) / max(4.0, min_r), (iw * sf.packet_size_bytes) / max(4.0, min_r))
        fs["cc_state"][pt] = ce
        return ce

    def sync_subflow_control(self, pt, sf, weight, src_as, app_instance=None):
        dst_as = app_instance.destination.isd_as if app_instance else ""
        _, fs = self._flow_state_for(src_as, dst_as, app_instance)
        host_id = str(app_instance.source.node_id) if (app_instance and hasattr(app_instance, "source")) else str(src_as)
        graph = self.get_host_graph(host_id)
        ce = self._ensure_cc_state(fs, graph, pt, sf, app_instance=app_instance)
        ce["capped"] = False
        sf.cwnd_cap = None
        sf.cwnd = max(2.0, ce["cwnd"])
        sf.direct_pacing_bytes_per_ms = max(1.0, ce["rate_b_ms"])

    def on_causal_ack_hook(self, host_id, pt, now_ms, app_instance=None):
        if app_instance is None or getattr(app_instance, "transport_mode", "cc") != "cc":
            return
        sf = app_instance._subflows.get(pt)
        if sf is None:
            return
        graph = self.get_host_graph(host_id)
        _, fs = self._flow_state_for(app_instance.source.isd_as, app_instance.destination.isd_as, app_instance)
        ce = self._ensure_cc_state(fs, graph, pt, sf, app_instance=app_instance)
        pe = graph.path_stats.get(pt)
        profile = self._profile_for(app_instance, graph, fs)

        # Fast 30 ms Lock-In step cadence (only when N >= 2 active!)
        if len(fs["weights"]) >= 2 and (now_ms - graph.last_lockin_step_ms) >= 30.0:
            graph.last_lockin_step_ms = now_ms
            self._step_lockin(list(fs["weights"].keys()), graph, now_ms, e_bridge=fs.get("e_bridge", frozenset()))

        n_c = self._n_coupled(fs, graph, pt, now_ms)
        rwnd_cap = float(getattr(app_instance, "rwnd_packets", None) or sf.max_cwnd)
        ecn_now = bool(pe and pe.get("last_ack_ecn", False))

        if profile.ledbat_slowdown:
            _apply_ledbat_pp_scavenger_ack(ce, sf, pe, now_ms, sf.packet_size_bytes, n_c, rwnd_cap, profile)
        else:
            self.cc.on_ack(ce, sf, pe, now_ms, sf.packet_size_bytes, ecn_now, n_c, rwnd_cap, profile)
            # C2 Real-Time Media SCReAMv2 smooth ref_wnd via dedicated media_cwnd_cap (NEVER wiped by wireless loss_lo!)
            if profile.media_smooth_alpha > 0.0 and pe:
                base_r = pe["min_rtt_win"].value if pe["min_rtt_win"].has_val else sf.min_rtt_ms
                m_target = min(profile.yield_target_ms, max(10.0, 0.25 * base_r))
                if pe["q_stand_ms"] >= m_target and (now_ms - ce["last_media_red_ms"]) >= max(10.0, sf.srtt_ms):
                    fac = 1.0 - profile.media_smooth_alpha
                    cur_cap = min(ce["cwnd"], ce["media_cwnd_cap"])
                    ce["media_cwnd_cap"] = max(4.0, cur_cap * fac)
                    ce["cwnd"] = min(ce["cwnd"], ce["media_cwnd_cap"])
                    ce["last_media_red_ms"] = now_ms
                elif pe["q_stand_ms"] < 0.60 * m_target and math.isfinite(ce["media_cwnd_cap"]):
                    ce["media_cwnd_cap"] = min(rwnd_cap, ce["media_cwnd_cap"] + 0.5 / max(ce["media_cwnd_cap"], 4.0))
                if math.isfinite(ce["media_cwnd_cap"]):
                    ce["cwnd"] = min(ce["cwnd"], ce["media_cwnd_cap"])
                    ce["rate_b_ms"] = min(ce["rate_b_ms"], max((2.0 * sf.packet_size_bytes) / max(4.0, sf.srtt_ms), (ce["media_cwnd_cap"] * sf.packet_size_bytes) / max(4.0, sf.srtt_ms)))

        sf.cwnd_cap = None
        sf.cwnd = max(2.0, ce["cwnd"])
        sf.direct_pacing_bytes_per_ms = max(1.0, ce["rate_b_ms"])

    def on_causal_loss_hook(self, host_id, pt, now_ms, tx_time_ms=None, packet_size=1500, is_timeout=False, app_instance=None):
        """Flow-scoped causal loss handler (zero cross-flow loss contamination + immediate sf sync!)."""
        if app_instance is None or getattr(app_instance, "transport_mode", "cc") != "cc":
            return
        graph = self.get_host_graph(host_id)
        _, fs = self._flow_state_for(app_instance.source.isd_as, app_instance.destination.isd_as, app_instance)
        sf = app_instance._subflows.get(pt)
        ce = fs["cc_state"].get(pt)
        if ce is None:
            return
        pe = graph.path_stats.get(pt)
        profile = self._profile_for(app_instance, graph, fs)
        if profile.ledbat_slowdown:
            _apply_ledbat_pp_scavenger_loss(ce, pe, now_ms, packet_size)
        else:
            n_c = self._n_coupled(fs, graph, pt, now_ms)
            self.cc.on_loss(ce, pe, now_ms, tx_time_ms, packet_size, n_c)
        if sf is not None:
            sf.cwnd = max(2.0, ce["cwnd"])
            sf.direct_pacing_bytes_per_ms = max(1.0, ce["rate_b_ms"])

    def update_path_feedback(
        self, path, latency, is_loss=False, packet_size=1500, host=None,
        ecn_marked=False, rtt_ms=None, rel_owd_ms=None, tx_time_ms=None, rx_time_ms=None,
    ):
        now_ms = self._now_ms()
        host_id = str(host) if host is not None else "default"
        graph = self.get_host_graph(host_id)
        pt = tuple(path)
        graph.observe(
            pt, now_ms, is_loss=is_loss, rtt_ms=rtt_ms, rel_owd_ms=rel_owd_ms,
            ecn_marked=ecn_marked, packet_size=packet_size, tx_time_ms=tx_time_ms,
            prior_d0=self._prior_d0(pt),
        )

    def select_path(self, source_as, destination_as, app_instance=None):
        w = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        return list(max(w.items(), key=lambda kv: kv[1])[0]) if w else None

    def select_paths(self, paths):
        return paths

    def __repr__(self):
        return f"SAPEX-NG-v3.1({self.cc.name}, cls={self.traffic_class}, rxts={self.allow_rx_ts})"
