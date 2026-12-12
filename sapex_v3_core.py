"""SAPEX-NG v3.2 Clean-Sheet Python Reference Core (Zero External Dependencies).

Exact formula-for-formula reference implementation matching:
  - Canonical C++20 core: ns3/sapex_v3_core.h
  - Production Go v3.2 core: go-sapex/pkg/v3core

Active production engines:
  - P1+ (MP-BBRv3-Q+): Flagship self-adapting default
  - V3_ExtOliaAdapter: Validated external-CC adapter seam (quic-go / MPTCP OLIA)
  - MPQUIC_OLIA: Static diverse OLIA baseline (for controlled ablations)

Strict SCION visibility guarantee:
  - Sees ONLY inter-AS border interfaces (as_u, if_u, as_v, if_v), expiry, MTU,
    and optional soft StaticInfo priors.
  - Zero intra-AS router IDs, zero hidden hop counts, zero oracle RTT/capacity.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

MASK64 = 0xFFFFFFFFFFFFFFFF
INF = float("inf")


def _cbrt(x: float) -> float:
    if hasattr(math, "cbrt"):
        return math.cbrt(x)
    if x >= 0.0:
        return x ** (1.0 / 3.0)
    return -((-x) ** (1.0 / 3.0))


def _round_half_away_pos(x: float) -> float:
    """Matches C++ std::round / Go math.Round for non-negative floats."""
    return float(math.floor(x + 0.5))


# ---------------------------------------------------------------------------
# 0. Cross-Language Deterministic SplitMix64 PRNG
# ---------------------------------------------------------------------------


class SplitMix64:
    """Exact 64-bit SplitMix64 PRNG matching C++ and Go bit-for-bit."""

    __slots__ = ("state",)

    def __init__(self, seed: int = 42) -> None:
        self.state: int = seed & MASK64

    def next_u64(self) -> int:
        self.state = (self.state + 0x9E3779B97F4A7C15) & MASK64
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
        return (z ^ (z >> 31)) & MASK64

    def next_unit(self) -> float:
        return float(self.next_u64() >> 11) * (1.0 / 9007199254740992.0)

    def uniform(self, lo: float, hi: float) -> float:
        return lo + (hi - lo) * self.next_unit()

    def coin_sign(self) -> int:
        return 1 if (self.next_u64() & 1) else -1

    def shuffle(self, v: List[int]) -> None:
        for i in range(len(v), 1, -1):
            j = self.next_u64() % i
            v[i - 1], v[j] = v[j], v[i - 1]


# ---------------------------------------------------------------------------
# 1. SCION Inter-AS Interface Primitives
# ---------------------------------------------------------------------------


class ScionEdge(NamedTuple):
    as_u: int = 0
    if_u: int = 0
    as_v: int = 0
    if_v: int = 0


def edge_key64(e: ScionEdge) -> int:
    h1 = (((e.as_u & 0xFFFFFFFF) << 16) | (e.if_u & 0xFFFF)) & MASK64
    h2 = (((e.as_v & 0xFFFFFFFF) << 16) | (e.if_v & 0xFFFF)) & MASK64
    rhs = (
        ((h2 * 0x9E3779B97F4A7C15) & MASK64)
        + 0x9E3779B9
        + ((h1 << 6) & MASK64)
        + (h1 >> 2)
    ) & MASK64
    return (h1 ^ rhs) & MASK64


def undirected_edge(e: ScionEdge) -> ScionEdge:
    if e.as_u < e.as_v or (e.as_u == e.as_v and e.if_u <= e.if_v):
        return e
    return ScionEdge(e.as_v, e.if_v, e.as_u, e.if_u)


def make_pair_key(x: int, y: int) -> Tuple[int, int]:
    return (x, y) if x <= y else (y, x)


@dataclass
class ScionPathInfo:
    path_id: int = 0
    dst_as: int = 0
    dir_edges: List[ScionEdge] = field(default_factory=list)
    undir_edges: List[ScionEdge] = field(default_factory=list)
    ases: List[int] = field(default_factory=list)
    expiry_ms: float = INF
    static_latency_ms: float = -1.0
    static_bw_mbps: float = -1.0
    mtu: int = 1500

    def finalize(self) -> None:
        u_set = {undirected_edge(de) for de in self.dir_edges}
        self.undir_edges = sorted(u_set)
        a_set: Set[int] = set()
        for de in self.dir_edges:
            a_set.add(de.as_u)
            a_set.add(de.as_v)
        self.ases = sorted(a_set)


# ---------------------------------------------------------------------------
# 2. Researched 5-Class Traffic Taxonomy
# ---------------------------------------------------------------------------


class DeliveryMode(Enum):
    RELIABLE_ORDERED = 0
    DEADLINE_PARTIAL = 1
    UNRELIABLE_EQUALIZED = 2


class TrafficClass(Enum):
    AUTO = 0
    INTERACTIVE = 1
    REALTIME_MEDIA = 2
    BULK = 3
    SCAVENGER = 4
    CONSTANT_RATE = 5


@dataclass(frozen=True)
class TrafficProfile:
    name: str
    w_delay: float = 1.0
    w_jitter: float = 0.5
    yield_target_ms: float = INF
    delivery_mode: DeliveryMode = DeliveryMode.RELIABLE_ORDERED
    max_k_cap: int = 4
    ledbat_slowdown: bool = False
    media_smooth_alpha: float = 0.0
    circuit_breaker: bool = False


def get_traffic_profile(tc: TrafficClass) -> TrafficProfile:
    if tc == TrafficClass.INTERACTIVE:
        return TrafficProfile("interactive", 3.0, 1.5, INF, DeliveryMode.RELIABLE_ORDERED, 2, False, 0.0, False)
    if tc == TrafficClass.REALTIME_MEDIA:
        return TrafficProfile("realtime_media", 2.5, 4.0, 25.0, DeliveryMode.DEADLINE_PARTIAL, 2, False, 0.18, False)
    if tc == TrafficClass.SCAVENGER:
        return TrafficProfile("scavenger", 1.0, 0.5, 25.0, DeliveryMode.RELIABLE_ORDERED, 3, True, 0.0, False)
    if tc == TrafficClass.CONSTANT_RATE:
        return TrafficProfile("constant_rate", 0.25, 2.5, INF, DeliveryMode.UNRELIABLE_EQUALIZED, 4, False, 0.0, True)
    return TrafficProfile("bulk", 1.0, 0.5, INF, DeliveryMode.RELIABLE_ORDERED, 4, False, 0.0, False)


# ---------------------------------------------------------------------------
# 3. O(1) Scale-Free Filters & Lock-In Ring
# ---------------------------------------------------------------------------


class SlidingMin:
    __slots__ = ("half_win", "cur_start", "cur_min", "prev_min", "has_val")

    def __init__(self, window_ms: float = 10000.0) -> None:
        self.half_win: float = max(5.0, 0.5 * window_ms)
        self.cur_start: float = -1e12
        self.cur_min: float = INF
        self.prev_min: float = INF
        self.has_val: bool = False

    def reset(self, val: float, now_ms: float) -> None:
        self.cur_start = now_ms
        self.cur_min = val
        self.prev_min = val
        self.has_val = True

    def update(self, val: float, now_ms: float, window_ms: float = -1.0) -> float:
        if window_ms > 0.0:
            self.half_win = max(5.0, 0.5 * window_ms)
        if not self.has_val:
            self.reset(val, now_ms)
            return val
        elapsed = now_ms - self.cur_start
        if elapsed >= 2.0 * self.half_win:
            self.prev_min = val
            self.cur_min = val
            self.cur_start = now_ms
        elif elapsed >= self.half_win:
            self.prev_min = self.cur_min
            self.cur_min = val
            self.cur_start = now_ms
        elif val < self.cur_min:
            self.cur_min = val
        return self.cur_min if self.cur_min < self.prev_min else self.prev_min

    def value(self, fallback: float = 0.0) -> float:
        if not self.has_val:
            return fallback
        return self.cur_min if self.cur_min < self.prev_min else self.prev_min


class SlidingMax:
    __slots__ = ("half_win", "cur_start", "cur_max", "prev_max", "has_val")

    def __init__(self, window_ms: float = 30.0) -> None:
        self.half_win: float = max(5.0, 0.5 * window_ms)
        self.cur_start: float = -1e12
        self.cur_max: float = 0.0
        self.prev_max: float = 0.0
        self.has_val: bool = False

    def reset(self, val: float, now_ms: float) -> None:
        self.cur_start = now_ms
        self.cur_max = val
        self.prev_max = val
        self.has_val = True

    def update(self, val: float, now_ms: float, window_ms: float = -1.0) -> float:
        if window_ms > 0.0:
            self.half_win = max(5.0, 0.5 * window_ms)
        if not self.has_val:
            self.reset(val, now_ms)
            return val
        elapsed = now_ms - self.cur_start
        if elapsed >= 2.0 * self.half_win:
            self.prev_max = val
            self.cur_max = val
            self.cur_start = now_ms
        elif elapsed >= self.half_win:
            self.prev_max = self.cur_max
            self.cur_max = val
            self.cur_start = now_ms
        elif val > self.cur_max:
            self.cur_max = val
        return self.cur_max if self.cur_max > self.prev_max else self.prev_max

    def value(self) -> float:
        if not self.has_val:
            return 0.0
        return self.cur_max if self.cur_max > self.prev_max else self.prev_max


class WindowedMaxRate:
    __slots__ = ("win_rounds", "samples")

    def __init__(self, win_rounds: int = 10) -> None:
        self.win_rounds: int = max(2, win_rounds)
        self.samples: deque[List[float]] = deque()  # [round_id, rate_mbps]

    def update(self, rate_mbps: float, round_id: int) -> None:
        r = max(0.01, rate_mbps)
        if self.samples and self.samples[-1][0] == round_id:
            if r > self.samples[-1][1]:
                self.samples[-1][1] = r
        else:
            self.samples.append([round_id, r])
            if len(self.samples) > self.win_rounds + 2:
                self.samples.popleft()
        cutoff = round_id - self.win_rounds
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()

    def decay_toward(self, target_mbps: float, alpha: float = 0.35) -> None:
        t = max(0.01, target_mbps)
        for kv in self.samples:
            if kv[1] > t:
                kv[1] = (1.0 - alpha) * kv[1] + alpha * t

    def reset(self, rate_mbps: float, round_id: int) -> None:
        self.samples.clear()
        self.samples.append([round_id, max(0.01, rate_mbps)])

    def max_val(self, fallback: float = 0.0) -> float:
        if not self.samples:
            return fallback
        m = self.samples[0][1]
        for kv in self.samples:
            if kv[1] > m:
                m = kv[1]
        return m


class TimeBucketDeliveryEstimator:
    __slots__ = ("cum_bytes", "cum_pkts", "buckets", "last_bucket_ts")

    def __init__(self) -> None:
        self.cum_bytes: int = 0
        self.cum_pkts: int = 0
        self.buckets: deque[Tuple[float, int, int]] = deque()
        self.last_bucket_ts: float = -1e12

    def on_ack(self, now_ms: float, pkt_bytes: int, min_rtt_ms: float, pkts_acked: int = 1) -> float:
        self.cum_bytes += pkt_bytes * pkts_acked
        self.cum_pkts += pkts_acked
        mr = max(0.5, min_rtt_ms)
        step_ms = max(0.25, 0.12 * mr)
        if not self.buckets or (now_ms - self.last_bucket_ts) >= step_ms:
            if len(self.buckets) >= 32:
                self.buckets.popleft()
            self.buckets.append((now_ms, self.cum_bytes, self.cum_pkts))
            self.last_bucket_ts = now_ms
        target_span = max(2.0, 1.0 * mr)
        min_span = max(0.8, 0.40 * mr)
        max_span = max(4.0, 2.4 * target_span)
        best: Optional[Tuple[float, int, int]] = None
        for b in self.buckets:
            span = now_ms - b[0]
            if min_span <= span <= max_span:
                best = b
                if span <= 1.6 * target_span:
                    break
        if best is None:
            return -1.0
        span_ms = now_ms - best[0]
        dp = self.cum_pkts - best[2]
        db = self.cum_bytes - best[1]
        if span_ms < min_span or dp < 3 or db == 0:
            return -1.0
        return (float(db) * 8.0) / (span_ms * 1000.0)


class LockInBucketRing:
    __slots__ = ("bucket_ms", "maxlen", "buckets")

    def __init__(self, bucket_ms: float = 10.0, maxlen: int = 320) -> None:
        self.bucket_ms: float = bucket_ms
        self.maxlen: int = maxlen
        self.buckets: deque[List[float]] = deque()  # [bid, sum_val, cnt]

    def add(self, ts_ms: float, val: float) -> None:
        bid = int(math.floor(ts_ms / self.bucket_ms))
        if self.buckets and self.buckets[-1][0] == bid:
            self.buckets[-1][1] += val
            self.buckets[-1][2] += 1
        elif self.buckets and bid < self.buckets[-1][0]:
            if bid < self.buckets[0][0]:
                return
            stop = max(0, len(self.buckets) - 32)
            for i in range(len(self.buckets) - 1, stop - 1, -1):
                if self.buckets[i][0] == bid:
                    self.buckets[i][1] += val
                    self.buckets[i][2] += 1
                    return
        else:
            if len(self.buckets) >= self.maxlen:
                self.buckets.popleft()
            self.buckets.append([bid, val, 1])


# ---------------------------------------------------------------------------
# 4. Math Helpers
# ---------------------------------------------------------------------------


def sylvester_hadamard(n: int) -> List[List[int]]:
    h: List[List[int]] = [[1]]
    while len(h) < n:
        m = len(h)
        nxt = [[0] * (2 * m) for _ in range(2 * m)]
        for i in range(m):
            for j in range(m):
                v = h[i][j]
                nxt[i][j] = v
                nxt[i][j + m] = v
                nxt[i + m][j] = v
                nxt[i + m][j + m] = -v
        h = nxt
    return h


def linear_detrend(y: List[float]) -> List[float]:
    n = len(y)
    if n <= 2:
        return list(y)
    mean_x = 0.5 * (n - 1)
    mean_y = sum(y) / n
    num = 0.0
    den = 0.0
    for i, v in enumerate(y):
        dx = i - mean_x
        num += dx * (v - mean_y)
        den += dx * dx
    slope = (num / den) if den > 1e-12 else 0.0
    return [y[i] - (mean_y + slope * (i - mean_x)) for i in range(n)]


def cholesky_logdet(G: List[List[float]]) -> float:
    m = len(G)
    if m == 0:
        return 0.0
    L = [[0.0] * m for _ in range(m)]
    ld = 0.0
    for i in range(m):
        for j in range(i + 1):
            s = G[i][j]
            for k in range(j):
                s -= L[i][k] * L[j][k]
            if i == j:
                if s <= 1e-12:
                    s = 1e-12
                L[i][j] = math.sqrt(s)
                ld += 2.0 * math.log(L[i][j])
            else:
                L[i][j] = s / L[j][j]
    return ld


def pkt_ser_ms(bw_mbps: float, pkt_bytes: int) -> float:
    if bw_mbps <= 0.01:
        return 0.5
    return (float(pkt_bytes) * 8.0) / (bw_mbps * 1000.0)


def get_wireless_thresholds(bw_mbps: float, pkt_bytes: int, jit_ms: float) -> Tuple[float, float, float, bool]:
    tp = pkt_ser_ms(bw_mbps, pkt_bytes)
    return (tp, max(2.0 * tp, 0.75 * jit_ms), max(6.0 * tp, 1.8 * jit_ms), False)


# ---------------------------------------------------------------------------
# 5. Host-Wide Scale-Free Interface Graph & Causal Telemetry State
# ---------------------------------------------------------------------------


@dataclass
class EdgeBelief:
    d0_ms: float = 10.0
    q_ms: float = 0.0
    z_ms: float = 0.0
    bw_lower: float = 0.0
    bw_lower_ts: float = -1e9
    obs: float = 0.0
    probe_cnt: int = 0
    last_ts: float = -1e9
    last_probe_ms: float = -1e9
    last_acked_ms: float = -1e9


@dataclass
class QuarantineEntry:
    expiry_ms: float = -1e9
    flaps: int = 0
    last_fail_ms: float = -1e9


@dataclass
class PathStats:
    d0_ms: float = 25.0
    min_rtt_win: SlidingMin = field(default_factory=lambda: SlidingMin(10000.0))
    min_owd_win: SlidingMin = field(default_factory=lambda: SlidingMin(10000.0))
    srtt_ms: float = 50.0
    rttvar_ms: float = 5.0
    latest_rtt_ms: float = 50.0
    q_inst_ms: float = 0.0
    q_ewma_ms: float = 0.0
    q_stand_win: SlidingMin = field(default_factory=lambda: SlidingMin(25.0))
    q_peak_win: SlidingMax = field(default_factory=lambda: SlidingMax(25.0))
    q_stand_ms: float = 0.0
    q_recent_max_ms: float = 0.0
    jitter_ms: float = 0.5
    rev_q_ms: float = 0.0
    loss_ewma: float = 0.0
    ecn_ewma: float = 0.0
    last_ack_ecn: bool = False
    has_rx_ts: bool = False
    has_ecn_obs: bool = False

    deliv_est: TimeBucketDeliveryEstimator = field(default_factory=TimeBucketDeliveryEstimator)
    bw_max_filter: WindowedMaxRate = field(default_factory=lambda: WindowedMaxRate(10))
    pair_bw_mbps: float = 0.0
    pair_bw_ts: float = -1e9
    bw_mbps: float = 0.0
    bw_cur_mbps: float = 0.0
    bw_measured: bool = False
    bw_from_data: bool = False
    cwnd_capped_flag: bool = False
    consec_shrunk_rounds: int = 0

    round_id: int = 0
    round_start_ms: float = -1e9
    round_min_q: float = INF
    round_max_q: float = 0.0
    round_min_raw_rtt: float = INF
    round_min_raw_owd: float = INF
    round_delivered: int = 0
    round_losses: int = 0
    round_ecn: int = 0
    round_loss_ewma: float = 0.0

    loss_lo_ewma: float = 0.0
    loss_lo_ts: float = -1e9
    last_round_loss_r: float = 0.0

    shift_consec_rounds: int = 0
    has_shift_prev_floor: bool = False
    shift_prev_floor: float = 0.0
    leocc_drain_active: bool = False
    leocc_drain_until_ms: float = -1e9
    leocc_drain_min_rtt: float = INF
    leocc_drain_max_rtt: float = 0.0
    leocc_drain_min_owd: float = INF
    leocc_old_min_rtt: float = 0.0
    leocc_old_min_owd: float = 0.0
    has_leocc_old_owd: bool = False
    shift_detected_ms: float = -1e9
    last_leocc_probe_ms: float = -1e9

    obs: int = 0
    last_ts: float = -1e9
    last_ack_ms: float = -1e9
    last_loss_ms: float = -1e9
    last_probe_ms: float = -1e9
    failed_probes: int = 0
    verified: bool = False


@dataclass
class LockInEpoch:
    stage: int = 1
    L: int = 8
    eps: float = 0.16
    chip_ms: float = 50.0
    start_ms: float = 0.0
    end_ms: float = 0.0
    drain_ms: float = 100.0
    paths: List[int] = field(default_factory=list)
    codes: Dict[int, List[int]] = field(default_factory=dict)
    null_codes: List[List[int]] = field(default_factory=list)
    e_bridge: Set[ScionEdge] = field(default_factory=set)


@dataclass
class SbdCacheEntry:
    status: int = 0
    expiry_ms: float = -1e9


class PotentialResult(NamedTuple):
    pot: float
    lcb: float
    uncert: float


class ScaleFreeInterfaceGraph:
    def __init__(self, seed: int = 42, allow_rx_ts: bool = True, allow_ecn: bool = True, allow_peer_coop: bool = True) -> None:
        self.allow_rx_ts: bool = allow_rx_ts
        self.allow_ecn: bool = allow_ecn
        self.allow_peer_coop: bool = allow_peer_coop
        self.rng: SplitMix64 = SplitMix64(seed)

        self.edge_beliefs: Dict[ScionEdge, EdgeBelief] = {}
        self.path_stats: Dict[int, PathStats] = {}
        self.quarantined_edges: Dict[ScionEdge, QuarantineEntry] = {}
        self.sbl_edges: Dict[ScionEdge, float] = {}
        self.latent_pairs: Dict[Tuple[int, int], float] = {}
        self.sbd_cache: Dict[Tuple[int, int], SbdCacheEntry] = {}
        self.lockin_rings: Dict[int, LockInBucketRing] = {}
        self.lockin_z_hist: Dict[Tuple[int, int], deque[Tuple[float, float]]] = {}

        self.has_active_lockin: bool = False
        self.active_lockin: Optional[LockInEpoch] = None
        self.next_lockin_allowed_ms: float = 0.0
        self.last_lockin_step_ms: float = -1e9
        self.lockin_epochs_run: int = 0
        self.lockin_confirmed_pairs: int = 0
        self.lockin_sbl_detections: int = 0
        self.first_sbd_confirm_ms: float = -1.0

        self.bw_obs_log: deque[Tuple[float, List[ScionEdge], float]] = deque()
        self.edge_upper_bw: Dict[ScionEdge, Tuple[float, float]] = {}
        self.edge_narrow_prob: Dict[ScionEdge, float] = {}
        self.rev_bad_until: Dict[int, float] = {}

        self.dst_shadow_probes_sent: Dict[int, int] = {}
        self.shadow_probes_sent: int = 0
        self.last_shadow_probe_ms: float = -1e9
        self.next_probe_allowed_ms: float = 0.0
        self.io_probe_cnt: Dict[Tuple[ScionEdge, ScionEdge], int] = {}

    def get_edge(self, e: ScionEdge) -> EdgeBelief:
        eb = self.edge_beliefs.get(e)
        if eb is None:
            eb = EdgeBelief()
            self.edge_beliefs[e] = eb
        return eb

    def get_path(self, pid: int, prior_d0: float = 25.0) -> PathStats:
        ps = self.path_stats.get(pid)
        if ps is not None:
            return ps
        d0 = max(1.0, prior_d0)
        ps = PathStats(
            d0_ms=d0,
            srtt_ms=2.0 * d0,
            rttvar_ms=0.2 * d0,
            latest_rtt_ms=2.0 * d0,
            q_stand_win=SlidingMin(max(15.0, d0)),
            q_peak_win=SlidingMax(max(15.0, d0)),
        )
        self.path_stats[pid] = ps
        return ps

    def reference_bw_mbps(self, now_ms: float, cand_ids: Optional[List[int]] = None) -> float:
        bws: List[float] = []
        if cand_ids is not None:
            for pid in cand_ids:
                ps = self.path_stats.get(pid)
                if ps is not None and ps.bw_measured and ps.bw_mbps > 0.01 and (now_ms - ps.last_ts) < 20000.0:
                    bws.append(ps.bw_mbps)
        else:
            for ps in self.path_stats.values():
                if ps.bw_measured and ps.bw_mbps > 0.01 and (now_ms - ps.last_ts) < 20000.0:
                    bws.append(ps.bw_mbps)
        if not bws:
            return 0.0
        bws.sort(reverse=True)
        if len(bws) >= 2 and bws[1] >= 0.45 * bws[0]:
            return bws[1]
        return bws[0]

    def has_bw_differentiation(self, now_ms: float, cand_ids: Optional[List[int]] = None) -> bool:
        bws: List[float] = []
        if cand_ids is not None:
            for pid in cand_ids:
                ps = self.path_stats.get(pid)
                if ps is not None and ps.bw_measured and ps.bw_mbps > 0.01 and (now_ms - ps.last_ts) < 20000.0:
                    bws.append(ps.bw_mbps)
        else:
            for ps in self.path_stats.values():
                if ps.bw_measured and ps.bw_mbps > 0.01 and (now_ms - ps.last_ts) < 20000.0:
                    bws.append(ps.bw_mbps)
        if len(bws) < 2:
            return False
        bws.sort()
        med = bws[len(bws) // 2]
        return bws[-1] >= 1.85 * max(0.01, med)

    def is_edge_quarantined(self, ue: ScionEdge, now_ms: float) -> bool:
        if not self.quarantined_edges:
            return False
        qe = self.quarantined_edges.get(ue)
        return qe is not None and now_ms < qe.expiry_ms

    def is_path_quarantined(self, p: ScionPathInfo, now_ms: float) -> bool:
        if not self.quarantined_edges:
            return False
        for ue in p.undir_edges:
            if self.is_edge_quarantined(ue, now_ms):
                return True
        return False

    def path_quarantine_expiry(self, p: ScionPathInfo, now_ms: float) -> float:
        exp = -1e9
        for ue in p.undir_edges:
            qe = self.quarantined_edges.get(ue)
            if qe is not None and qe.expiry_ms > exp:
                exp = qe.expiry_ms
        return exp

    def quarantine_edge(self, ue: ScionEdge, now_ms: float, base_hold_ms: float = 5000.0) -> None:
        prev = self.quarantined_edges.get(ue)
        flaps = 1
        if prev is not None and (now_ms - prev.last_fail_ms) < 60000.0:
            flaps = prev.flaps + 1
        hold = min(60000.0, base_hold_ms * (2.0 ** min(flaps - 1, 4))) * self.rng.uniform(0.8, 1.2)
        self.quarantined_edges[ue] = QuarantineEntry(now_ms + hold, flaps, now_ms)

    def record_edge_ack(self, p: ScionPathInfo, now_ms: float) -> None:
        for de in p.dir_edges:
            self.get_edge(de).last_acked_ms = now_ms
        for ue in p.undir_edges:
            qe = self.quarantined_edges.get(ue)
            if qe is not None and now_ms >= qe.expiry_ms:
                del self.quarantined_edges[ue]

    def run_unit_propagation(self, now_ms: float) -> None:
        while self.bw_obs_log and (now_ms - self.bw_obs_log[0][0]) > 12000.0:
            self.bw_obs_log.popleft()
        bw_ref = self.reference_bw_mbps(now_ms)
        if bw_ref <= 0.01 or not self.has_bw_differentiation(now_ms):
            self.edge_narrow_prob.clear()
            return
        hi_thresh = 0.55 * bw_ref
        elim_thresh = 0.40 * bw_ref

        to_del: List[ScionEdge] = []
        for e, (ubw, uts) in self.edge_upper_bw.items():
            erase = (now_ms - uts) > 10000.0
            if not erase:
                eb = self.edge_beliefs.get(e)
                if eb is not None and (now_ms - eb.bw_lower_ts) < 10000.0 and eb.bw_lower >= max(hi_thresh, 1.35 * ubw):
                    erase = True
            if erase:
                to_del.append(e)
        for e in to_del:
            del self.edge_upper_bw[e]

        new_nar: Dict[ScionEdge, float] = {}
        for _ in range(2):
            new_nar.clear()
            for _, edges, pbw in self.bw_obs_log:
                if pbw >= elim_thresh:
                    continue
                suspects: List[ScionEdge] = []
                explained = False
                for e in edges:
                    eb = self.edge_beliefs.get(e)
                    if eb is not None and (now_ms - eb.bw_lower_ts) < 10000.0 and eb.bw_lower >= max(hi_thresh, 1.35 * pbw):
                        continue
                    ub = self.edge_upper_bw.get(e)
                    if ub is not None and ub[0] <= 1.25 * pbw:
                        explained = True
                        break
                    suspects.append(e)
                if explained or not suspects:
                    continue
                if len(suspects) == 1:
                    s0 = suspects[0]
                    ub = self.edge_upper_bw.get(s0)
                    if ub is None or pbw < ub[0]:
                        self.edge_upper_bw[s0] = (pbw, now_ms)
                    new_nar[s0] = 0.96
                else:
                    pe = 0.50 / float(len(suspects))
                    for se in suspects:
                        cur = new_nar.get(se, 0.08)
                        new_nar[se] = min(0.85, 1.0 - (1.0 - cur) * (1.0 - pe))
        self.edge_narrow_prob = new_nar

    def sbl_fraction(self, p: ScionPathInfo, now_ms: float) -> float:
        if not p.undir_edges:
            return 0.0
        hits = 0
        for ue in p.undir_edges:
            exp = self.sbl_edges.get(ue)
            if exp is not None and now_ms < exp:
                hits += 1
        return float(hits) / float(len(p.undir_edges))

    def _close_round(self, ent: PathStats, now_ms: float, min_rtt_now: float) -> None:
        if ent.bw_from_data and ent.bw_cur_mbps > 0.01 and not ent.cwnd_capped_flag:
            wmax = ent.bw_max_filter.max_val(ent.bw_cur_mbps)
            if ent.q_stand_ms > max(8.0, 2.0 * ent.jitter_ms, 0.25 * min_rtt_now) and ent.bw_cur_mbps < 0.80 * wmax:
                ent.consec_shrunk_rounds += 1
                if ent.consec_shrunk_rounds >= 3:
                    ent.bw_max_filter.decay_toward(ent.bw_cur_mbps, 0.40)
                    ent.bw_mbps = ent.bw_max_filter.max_val(ent.bw_cur_mbps)
                    if ent.pair_bw_mbps > 0.0:
                        ent.pair_bw_mbps = min(ent.pair_bw_mbps, ent.bw_mbps)
            else:
                ent.consec_shrunk_rounds = 0

        rmq = ent.round_min_q
        tot_r = max(1, ent.round_delivered + ent.round_losses)
        loss_r = float(ent.round_losses) / tot_r
        if tot_r >= 4:
            ent.round_loss_ewma = 0.60 * ent.round_loss_ewma + 0.40 * loss_r
        jump_thresh = max(10.0, 0.25 * min_rtt_now)
        spread = max(0.0, ent.round_max_q - rmq) if math.isfinite(rmq) else 1e9
        rx_rev_shifted_r = True
        if (
            ent.has_rx_ts
            and ent.min_owd_win.has_val
            and math.isfinite(ent.round_min_raw_rtt)
            and math.isfinite(ent.round_min_raw_owd)
        ):
            d_rtt_r = ent.round_min_raw_rtt - min_rtt_now
            d_owd_r = ent.round_min_raw_owd - ent.min_owd_win.value()
            rx_rev_shifted_r = (d_rtt_r - d_owd_r) >= 5.0

        if (
            not ent.leocc_drain_active
            and rx_rev_shifted_r
            and math.isfinite(rmq)
            and rmq >= jump_thresh
            and spread <= max(4.0, 0.20 * rmq)
            and loss_r < 0.08
            and ent.round_ecn == 0
            and ent.ecn_ewma < 0.005
        ):
            if not ent.has_shift_prev_floor or abs(rmq - ent.shift_prev_floor) <= max(4.0, 0.20 * rmq):
                ent.shift_consec_rounds += 1
                ent.shift_prev_floor = (0.5 * ent.shift_prev_floor + 0.5 * rmq) if ent.has_shift_prev_floor else rmq
                ent.has_shift_prev_floor = True
            else:
                ent.shift_consec_rounds = 1
                ent.shift_prev_floor = rmq
                ent.has_shift_prev_floor = True
            if (
                ent.shift_consec_rounds >= 3
                and (now_ms - ent.shift_detected_ms) >= 3000.0
                and (now_ms - ent.last_leocc_probe_ms) >= 4000.0
            ):
                ent.leocc_drain_active = True
                ent.leocc_drain_until_ms = now_ms + max(40.0, 1.5 * ent.srtt_ms)
                ent.leocc_drain_min_rtt = INF
                ent.leocc_drain_max_rtt = 0.0
                ent.leocc_drain_min_owd = INF
                ent.leocc_old_min_rtt = min_rtt_now
                ent.has_leocc_old_owd = ent.min_owd_win.has_val
                ent.leocc_old_min_owd = ent.min_owd_win.value() if ent.has_leocc_old_owd else 0.0
        elif not ent.leocc_drain_active:
            ent.shift_consec_rounds = 0
            ent.has_shift_prev_floor = False

        ent.round_id += 1
        ent.round_start_ms = now_ms
        ent.round_min_q = INF
        ent.round_max_q = 0.0
        ent.round_min_raw_rtt = INF
        ent.round_min_raw_owd = INF
        ent.round_delivered = 0
        ent.round_losses = 0
        ent.round_ecn = 0

    def observe(
        self,
        pinfo: ScionPathInfo,
        now_ms: float,
        is_loss: bool,
        rtt_ms: float,
        rel_owd_ms: float,
        ecn_marked: bool,
        pkt_bytes: int,
        pair_bw_mbps: float,
        tx_time_ms: float,
        is_shadow: bool,
        prior_d0: float = 25.0,
        acked_pkts: int = 1,
    ) -> PathStats:
        eff_owd = rel_owd_ms if self.allow_rx_ts else math.nan
        eff_ecn = self.allow_ecn and ecn_marked
        eff_pair = pair_bw_mbps if self.allow_peer_coop else -1.0

        ent = self.get_path(pinfo.path_id, prior_d0)
        dt = max(0.0, now_ms - ent.last_ts) if ent.last_ts > -1e8 else 0.0
        dec = math.exp(-dt / 6000.0) if dt > 0.0 else 1.0
        n_edges = max(1, len(pinfo.dir_edges))

        if is_loss:
            ent.loss_ewma = min(1.0, ent.loss_ewma * dec + 0.05)
            ent.round_losses += 1
            ent.last_loss_ms = now_ms
            ent.last_ts = now_ms
            ring = self.lockin_rings.get(pinfo.path_id)
            if ring is None:
                ring = LockInBucketRing()
                self.lockin_rings[pinfo.path_id] = ring
            imp = max(12.0, min(40.0, 0.5 * ent.srtt_ms))
            ring.add(tx_time_ms if tx_time_ms >= 0.0 else now_ms, imp)
            return ent

        ent.verified = True
        ent.failed_probes = 0
        ent.obs += 1
        ent.last_ack_ms = now_ms
        ent.last_ts = now_ms
        ent.loss_ewma *= 0.96 * dec
        ent.last_ack_ecn = eff_ecn
        if eff_ecn:
            ent.has_ecn_obs = True
            ent.ecn_ewma = min(1.0, 0.88 * (ent.ecn_ewma * dec) + 0.12)
            ent.round_ecn += 1
        else:
            ent.ecn_ewma = 0.95 * (ent.ecn_ewma * dec)

        min_rtt_now = ent.min_rtt_win.value() if ent.min_rtt_win.has_val else ent.srtt_ms
        if ent.round_start_ms < -1e8:
            ent.round_start_ms = now_ms
        elif (now_ms - ent.round_start_ms) >= max(10.0, min_rtt_now):
            self._close_round(ent, now_ms, min_rtt_now)

        if rtt_ms > 0.2:
            ent.latest_rtt_ms = rtt_ms
            min_r = ent.min_rtt_win.update(rtt_ms, now_ms)
            ent.d0_ms = max(0.5, 0.5 * min_r)
            if ent.obs <= 1:
                ent.srtt_ms = rtt_ms
                ent.rttvar_ms = 0.15 * rtt_ms
            else:
                ent.rttvar_ms = 0.75 * ent.rttvar_ms + 0.25 * abs(ent.srtt_ms - rtt_ms)
                ent.srtt_ms = 0.875 * ent.srtt_ms + 0.125 * rtt_ms
            if rtt_ms < ent.round_min_raw_rtt:
                ent.round_min_raw_rtt = rtt_ms
            if ent.leocc_drain_active:
                if rtt_ms < ent.leocc_drain_min_rtt:
                    ent.leocc_drain_min_rtt = rtt_ms
                if rtt_ms > ent.leocc_drain_max_rtt:
                    ent.leocc_drain_max_rtt = rtt_ms

        q_inst = 0.0
        if not math.isnan(eff_owd):
            ent.has_rx_ts = True
            min_ro = ent.min_owd_win.update(eff_owd, now_ms)
            q_inst = max(0.0, eff_owd - min_ro)
            if eff_owd < ent.round_min_raw_owd:
                ent.round_min_raw_owd = eff_owd
            if ent.leocc_drain_active and eff_owd < ent.leocc_drain_min_owd:
                ent.leocc_drain_min_owd = eff_owd
            rb_until = self.rev_bad_until.get(pinfo.path_id, 0.0)
            if rtt_ms > 0.2 and ent.min_rtt_win.has_val and now_ms >= rb_until:
                rev_q = max(0.0, (rtt_ms - ent.min_rtt_win.value()) - q_inst)
                ent.rev_q_ms = 0.75 * (ent.rev_q_ms * dec) + 0.25 * rev_q
        else:
            min_r = ent.min_rtt_win.value() if ent.min_rtt_win.has_val else ent.srtt_ms
            q_inst = max(0.0, ent.latest_rtt_ms - min_r)

        if ent.leocc_drain_active and now_ms >= ent.leocc_drain_until_ms:
            old_m = ent.leocc_old_min_rtt
            d_rtt = (ent.leocc_drain_min_rtt - old_m) if math.isfinite(ent.leocc_drain_min_rtt) else 0.0
            drain_spread = (
                (ent.leocc_drain_max_rtt - ent.leocc_drain_min_rtt)
                if (math.isfinite(ent.leocc_drain_min_rtt) and ent.leocc_drain_max_rtt > 0.0)
                else 1e9
            )
            if ent.has_rx_ts and ent.has_leocc_old_owd and math.isfinite(ent.leocc_drain_min_owd):
                d_owd = ent.leocc_drain_min_owd - ent.leocc_old_min_owd
                d_rev = d_rtt - d_owd
                rev_shifted = d_rev >= 5.0
            else:
                rev_shifted = (drain_spread <= 3.0) and (
                    ent.loss_lo_ewma >= 0.004 or (now_ms - ent.last_loss_ms) >= 3000.0
                )
            r_tot = float(max(1, ent.round_delivered + ent.round_losses))
            r_lr = float(ent.round_losses) / r_tot
            loss_ok = (ent.round_losses == 0) or (r_lr <= max(0.005, 2.5 * ent.loss_lo_ewma + 0.015))
            if (
                loss_ok
                and ent.ecn_ewma < 0.005
                and rev_shifted
                and d_rtt >= max(8.0, 0.20 * old_m)
                and drain_spread <= max(6.0, 0.25 * d_rtt)
            ):
                ent.min_rtt_win.reset(ent.leocc_drain_min_rtt, now_ms)
                ent.d0_ms = max(0.5, 0.5 * ent.leocc_drain_min_rtt)
                if math.isfinite(ent.leocc_drain_min_owd):
                    ent.min_owd_win.reset(ent.leocc_drain_min_owd, now_ms)
                ent.q_stand_win.reset(0.0, now_ms)
                ent.q_peak_win.reset(0.0, now_ms)
                ent.q_stand_ms = 0.0
                ent.q_recent_max_ms = 0.0
                ent.q_ewma_ms = 0.0
                ent.shift_detected_ms = now_ms
                q_inst = 0.0
            ent.last_leocc_probe_ms = now_ms
            ent.leocc_drain_active = False
            ent.shift_consec_rounds = 0
            ent.has_shift_prev_floor = False

        ent.q_inst_ms = q_inst
        ent.q_ewma_ms = 0.75 * (ent.q_ewma_ms * dec) + 0.25 * q_inst
        if q_inst < ent.round_min_q:
            ent.round_min_q = q_inst
        if q_inst > ent.round_max_q:
            ent.round_max_q = q_inst

        stand_span = max(1.0, 0.5 * ent.srtt_ms)
        peak_span = max(4.0, 2.0 * ent.srtt_ms)
        q_stand = ent.q_stand_win.update(q_inst, now_ms, stand_span)
        q_peak = ent.q_peak_win.update(q_inst, now_ms, peak_span)
        ent.q_stand_ms = q_stand
        ent.q_recent_max_ms = q_peak
        jit_s = max(0.0, q_inst - q_stand)
        if jit_s >= ent.jitter_ms:
            ent.jitter_ms = 0.75 * ent.jitter_ms + 0.25 * jit_s
        else:
            ent.jitter_ms = 0.94 * ent.jitter_ms + 0.06 * jit_s

        if not is_shadow and pkt_bytes >= 256 and acked_pkts > 0:
            ent.round_delivered += acked_pkts
            inst_mbps = ent.deliv_est.on_ack(now_ms, pkt_bytes, min_rtt_now, acked_pkts)
            if inst_mbps > 0.01:
                ent.bw_max_filter.update(inst_mbps, ent.round_id)
                ent.bw_cur_mbps = (0.65 * ent.bw_cur_mbps + 0.35 * inst_mbps) if ent.bw_cur_mbps > 0.0 else inst_mbps
                wmax = ent.bw_max_filter.max_val(inst_mbps)
                pair_fresh = ent.pair_bw_mbps > 0.0 and (now_ms - ent.pair_bw_ts) < 10000.0
                congested = ent.q_stand_ms > max(4.0, 1.5 * ent.jitter_ms) or ent.loss_ewma > 0.008
                ent.bw_mbps = ent.pair_bw_mbps if (pair_fresh and not congested and ent.pair_bw_mbps > wmax) else wmax
                ent.bw_measured = True
                ent.bw_from_data = True
                for e in pinfo.dir_edges:
                    ee = self.get_edge(e)
                    if (now_ms - ee.bw_lower_ts) > 8000.0 or wmax >= ee.bw_lower:
                        ee.bw_lower = wmax
                        ee.bw_lower_ts = now_ms
                    elif congested and inst_mbps < 0.55 * ee.bw_lower:
                        ee.bw_lower = 0.85 * ee.bw_lower + 0.15 * inst_mbps
                        ee.bw_lower_ts = now_ms

        if eff_pair > 0.05 and q_inst < max(4.0, 1.5 * ent.jitter_ms):
            pbw = min(100000.0, eff_pair)
            ent.pair_bw_mbps = pbw if ent.pair_bw_mbps <= 0.0 else (0.5 * ent.pair_bw_mbps + 0.5 * pbw)
            ent.pair_bw_ts = now_ms
            if not ent.bw_from_data or pbw > ent.bw_mbps:
                ent.bw_mbps = pbw if not ent.bw_measured else max(ent.bw_mbps, pbw)
                ent.bw_measured = True
            for e in pinfo.dir_edges:
                ee = self.get_edge(e)
                if (now_ms - ee.bw_lower_ts) > 8000.0 or pbw >= ee.bw_lower:
                    ee.bw_lower = pbw
                    ee.bw_lower_ts = now_ms
            if len(self.bw_obs_log) >= 96:
                self.bw_obs_log.popleft()
            self.bw_obs_log.append((now_ms, list(pinfo.dir_edges), pbw))
            self.run_unit_propagation(now_ms)

        ring = self.lockin_rings.get(pinfo.path_id)
        if ring is None:
            ring = LockInBucketRing()
            self.lockin_rings[pinfo.path_id] = ring
        ecn_imp = max(8.0, min(25.0, 0.35 * ent.srtt_ms)) if eff_ecn else 0.0
        ring.add(tx_time_ms if tx_time_ms >= 0.0 else now_ms, q_inst + ecn_imp)

        # O(|E|) Diagonal-Kalman edge belief update
        d_scale = max(ent.d0_ms, 15.0)
        z_imp = d_scale * (
            min(max(0.0, ent.loss_ewma - 0.002) / 0.025, 5.0) + 0.6 * min(ent.ecn_ewma / 0.05, 4.0)
        )
        sum_d0 = 0.0
        sum_q = 0.0
        sum_z = 0.0
        v_sum = 0.0
        vars_e: List[float] = []
        for e in pinfo.dir_edges:
            ee = self.get_edge(e)
            edt = max(0.0, now_ms - ee.last_ts) if ee.last_ts > -1e8 else 0.0
            edec = math.exp(-edt / 6000.0) if ee.last_ts > -1e8 else 0.0
            sum_d0 += ee.d0_ms
            sum_q += ee.q_ms * edec
            sum_z += ee.z_ms * edec
            ve = (1.0 / (ee.obs * math.exp(-edt / 30000.0) + 1.0)) if ee.last_ts > -1e8 else 1.0
            vars_e.append(ve)
            v_sum += ve
        v_sum = max(v_sum, 1e-6)
        k_scale = v_sum / (v_sum + 0.25)
        for i, e in enumerate(pinfo.dir_edges):
            ee = self.get_edge(e)
            w_e = k_scale * (vars_e[i] / v_sum)
            edt = max(0.0, now_ms - ee.last_ts) if ee.last_ts > -1e8 else 0.0
            edec = math.exp(-edt / 6000.0) if edt > 0.0 else 1.0
            ee.d0_ms = max(0.5, ee.d0_ms + w_e * (ent.d0_ms - sum_d0))
            ee.q_ms = max(0.0, ee.q_ms * edec + w_e * (ent.q_ewma_ms - sum_q))
            ee.z_ms = max(0.0, ee.z_ms * edec + w_e * (z_imp - sum_z))
            ee.obs = (ee.obs * math.exp(-edt / 30000.0) if edt > 0.0 else ee.obs) + (1.0 / n_edges)
            ee.last_ts = now_ms

        self.record_edge_ack(pinfo, now_ms)
        return ent

    def predict_potential(
        self,
        pinfo: ScionPathInfo,
        now_ms: float,
        profile: TrafficProfile,
        prior_d0: float,
        bw_ref: float,
        has_diff: bool,
    ) -> PotentialResult:
        sbl_f = self.sbl_fraction(pinfo, now_ms)
        sum_d0 = 0.0
        sum_q = 0.0
        sum_z = 0.0
        var_sum = 0.0
        n_e = max(1, len(pinfo.dir_edges))
        for e in pinfo.dir_edges:
            ee = self.edge_beliefs.get(e)
            if ee is None or ee.last_ts < -1e8:
                sum_d0 += max(4.0, prior_d0 / n_e)
                var_sum += 1.0
            else:
                edt = max(0.0, now_ms - ee.last_ts)
                edec = math.exp(-edt / 6000.0)
                sum_d0 += ee.d0_ms
                sum_q += ee.q_ms * edec
                sum_z += ee.z_ms * edec
                var_sum += 1.0 / (ee.obs * math.exp(-edt / 30000.0) + 1.0)
        uncert = math.sqrt(var_sum)
        graph_pot = profile.w_delay * sum_d0 + 3.0 * sum_q + sum_z + 60.0 * sbl_f

        def bw_pen(bw_val: float, d_ref: float) -> float:
            if not has_diff or bw_ref <= 0.01 or bw_val <= 0.0 or profile.w_delay >= 2.8:
                return 0.0
            if bw_val >= 0.85 * bw_ref:
                return 0.0
            ratio = min(8.0, bw_ref / max(0.01, bw_val))
            return 1.8 * max(d_ref, 15.0) * (ratio - 1.0)

        pe = self.path_stats.get(pinfo.path_id)
        if pe is not None and pe.verified and (now_ms - pe.last_ts) < 15000.0:
            dt = max(0.0, now_ms - pe.last_ts)
            dec = math.exp(-dt / 6000.0)
            d_sc = max(pe.d0_ms, 15.0)
            z_dir = d_sc * (
                min(max(0.0, pe.loss_ewma * dec - 0.002) / 0.025, 5.0)
                + 0.6 * min((pe.ecn_ewma * dec) / 0.05, 4.0)
                + 2.5 * sbl_f
            )
            jit_pen = profile.w_jitter * pe.jitter_ms
            dir_pot = profile.w_delay * pe.d0_ms + 3.0 * (pe.q_ewma_ms * dec) + jit_pen + z_dir
            alpha_dir = min(1.0, float(pe.obs) / (pe.obs + 2.0))
            pot = alpha_dir * dir_pot + (1.0 - alpha_dir) * graph_pot
            if pe.bw_measured:
                pot += bw_pen(pe.bw_mbps, pe.d0_ms)
            elif self.allow_peer_coop and has_diff and (pe.obs <= 12 or (now_ms - pe.last_ack_ms) > 1500.0):
                pot += bw_pen(0.35 * bw_ref, pe.d0_ms)
            age_s = max(0.0, (now_ms - max(pe.last_ack_ms, pe.last_probe_ms)) / 1000.0)
            lcb = pot - 16.0 * uncert * (0.25 + 0.75 * min(1.0, age_s / 4.0))
            return PotentialResult(pot, lcb, uncert)

        fail_pen = (500.0 * pe.failed_probes) if (pe is not None and pe.failed_probes > 0) else 0.0
        return PotentialResult(graph_pot + fail_pen, graph_pot + fail_pen - 16.0 * uncert, uncert)


# ---------------------------------------------------------------------------
# 6. Active v3.2 Congestion Control Engines (P1+, External-OLIA, LEDBAT++)
# ---------------------------------------------------------------------------


class CcEngineType(Enum):
    P1_MPBBRv3Q = 0
    V3_EXT_OLIA_ADAPTER = 1
    MPQUIC_OLIA = 2


class CoexistenceProfile(Enum):
    AUTO = 0
    CUBIC_STRICT = 1
    BBR_COMPETITIVE = 2


class BbrMode(Enum):
    STARTUP = 0
    DRAIN = 1
    PROBE_BW_DOWN = 2
    PROBE_BW_CRUISE = 3
    PROBE_BW_REFILL = 4
    PROBE_BW_UP = 5
    PROBE_RTT = 6


@dataclass
class SubflowCcState:
    cwnd: float = 10.0
    ssthresh: float = INF
    w_max: float = 10.0
    cubic_epoch_ms: float = -1.0
    cubic_k: float = 0.0
    cubic_origin: float = 10.0
    w_tcp: float = 10.0
    rate_b_ms: float = 250.0
    last_loss_red_ms: float = -1e9
    last_loss_tick_ms: float = -1e9
    last_ecn_red_ms: float = -1e9
    last_media_red_ms: float = -1e9

    bbr_mode: BbrMode = BbrMode.STARTUP
    bbr_phase_start_ms: float = -1e9
    bbr_phase_round: int = 0
    bbr_full_bw: float = 0.0
    bbr_full_bw_cnt: int = 0
    bbr_inflight_hi: float = INF
    bbr_bw_lo: float = INF
    bbr_next_probe_rtt_ms: float = -1.0
    bbr_last_round_id: int = -1
    bbr_round_acked: int = 0
    bbr_round_lost: int = 0
    bbr_round_raw_lost: int = 0
    bbr_round_ecn: int = 0
    bbr_round_reduced: bool = False
    bbr_consec_q_rounds: int = 0
    bbr_clean_up_cycles: int = 0
    bbr_cubic_epoch_ms: float = -1.0
    bbr_cubic_wmax: float = 10.0
    bbr_cubic_k: float = 0.0
    bbr_cubic_wtcp: float = 10.0
    bbr_non_yielding_rounds: int = 0

    causal_probe_active: bool = False
    causal_probe_tx_after_ms: float = -1e9
    causal_probe_end_ms: float = -1e9
    causal_probe_acked: int = 0
    causal_probe_lost: int = 0
    causal_probe_max_q: float = 0.0
    causal_probe_consec_hits: int = 0

    bbr_prev_cut_w: float = 0.0
    bbr_starve_ratchet: int = 0
    bbr_ny_hold_until_ms: float = -1e9
    last_nc: int = 1
    handback_applied_nc: int = 1
    nc1_consec_rounds: int = 0

    has_leocc_saved_cwnd: bool = False
    leocc_saved_cwnd: float = 10.0
    media_cwnd_cap: float = INF
    l4s_capable: bool = False
    l4s_fallback: bool = False
    l4s_classic_rounds: int = 0
    bbr_bw_lo_clean_cycles: int = 0
    policer_hits: int = 0
    policer_until_ms: float = -1e9

    olia_bytes_since_loss: int = 0
    olia_prev_loss_bytes: int = 0

    ledbat_slowdown_until_ms: float = -1e9
    ledbat_next_slowdown_ms: float = -1.0
    ledbat_ramp_start_ms: float = -1e9
    ledbat_saved_ssthresh: float = 0.0

    target_media_bps: float = 0.0

    def init(self, base_rtt_ms: float, pkt_bytes: int, l4s: bool = False) -> None:
        r = max(4.0, base_rtt_ms)
        self.cwnd = 10.0
        self.ssthresh = INF
        self.w_max = 10.0
        self.cubic_origin = 10.0
        self.w_tcp = 10.0
        self.rate_b_ms = (10.0 * pkt_bytes) / r
        self.l4s_capable = l4s


@dataclass
class SubflowRuntime:
    inflight: int = 0
    max_cwnd: int = 200000
    pkt_bytes: int = 1400
    srtt_ms: float = 100.0
    min_rtt_ms: float = 100.0
    latest_rtt_ms: float = 100.0
    total_acked: int = 0
    delivery_rate_b_ms: float = 0.0


class MPBBRv3QEngine:
    @staticmethod
    def loss_thresh(pe: Optional[PathStats], q_stand: float, bw_mbps: float, pkt_b: int, jit: float) -> float:
        tp, _, _, _ = get_wireless_thresholds(bw_mbps, pkt_b, jit)
        loss_lo = pe.loss_lo_ewma if pe is not None else 0.0
        q_pk = pe.q_recent_max_ms if pe is not None else q_stand
        truly_empty = (q_stand <= max(1.5 * tp, 0.60 * jit)) and (q_pk <= max(3.0 * tp, 1.20 * jit))
        if truly_empty:
            return max(0.04, min(0.09, 2.2 * loss_lo + 0.04))
        if loss_lo >= 0.004 and (
            q_stand <= max(3.5 * tp, 1.25 * jit)
            or (pe is not None and pe.has_ecn_obs and pe.ecn_ewma < 0.15 and q_stand < 25.0)
        ):
            return min(0.08, max(0.04, 2.5 * loss_lo + 0.015))
        return min(0.08, max(0.005, 2.2 * loss_lo + 0.005))

    @staticmethod
    def apply_loss_bound(
        ce: SubflowCcState,
        ref_in: float,
        bw_eff_mbps: float,
        n_c: int,
        now_ms: float,
        rid: int,
        q_stand: float,
        rtt_ms: float,
        from_ecn: bool,
        ecn_ewma: float,
        bdp_pkts: float,
        pkt_b: int = 1400,
        coex: CoexistenceProfile = CoexistenceProfile.AUTO,
    ) -> None:
        if ce.bbr_mode == BbrMode.STARTUP and not from_ecn:
            ce.cwnd = max(4.0, 0.78 * ref_in)
            ce.bbr_mode = BbrMode.DRAIN
            ce.bbr_phase_start_ms = now_ms
            ce.bbr_phase_round = rid
            ce.bbr_round_reduced = True
            ce.last_loss_red_ms = now_ms
            ce.causal_probe_active = True
            ce.causal_probe_tx_after_ms = now_ms + 0.6 * rtt_ms
            ce.causal_probe_end_ms = now_ms + 2.4 * rtt_ms
            ce.causal_probe_acked = 0
            ce.causal_probe_lost = 0
            ce.causal_probe_max_q = 0.0
            return

        beta = 0.70 / (1.0 + 0.16 * max(0, n_c - 1))
        prev_hi = ce.bbr_inflight_hi if math.isfinite(ce.bbr_inflight_hi) else ref_in
        cur_w = min(ref_in, prev_hi)

        min_rtt_s = max(2.0, min(rtt_ms, rtt_ms - q_stand))
        severe_bloat = q_stand >= max(10.0, 0.55 * min_rtt_s)
        if severe_bloat and coex != CoexistenceProfile.CUBIC_STRICT:
            ratch_win = max(15.0 * rtt_ms, 1000.0)
            pinned_starved = cur_w <= 6.0 and ce.bbr_prev_cut_w <= 7.5
            starve_ceil = 80.0 if (from_ecn or coex == CoexistenceProfile.BBR_COMPETITIVE) else 25.0
            ratch_need = 2 if coex == CoexistenceProfile.BBR_COMPETITIVE else 3
            shrunk = (ce.bbr_prev_cut_w > 0.0 and cur_w <= starve_ceil and cur_w < 0.85 * ce.bbr_prev_cut_w) or pinned_starved
            if shrunk and (now_ms - ce.last_loss_red_ms) <= ratch_win:
                ce.bbr_starve_ratchet += 1
            else:
                ce.bbr_starve_ratchet = 0
            ce.bbr_prev_cut_w = cur_w
            if ce.bbr_starve_ratchet >= ratch_need:
                ce.bbr_ny_hold_until_ms = now_ms + max(50.0 * min_rtt_s, 4000.0)
                ce.bbr_inflight_hi = INF
                ce.bbr_bw_lo = INF
                ce.bbr_cubic_epoch_ms = -1.0
                ce.bbr_starve_ratchet = 0
                ce.bbr_non_yielding_rounds = 0
                ce.bbr_round_reduced = True
                ce.last_loss_red_ms = now_ms
                ce.bbr_mode = BbrMode.PROBE_BW_UP
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid
                return
        else:
            ce.bbr_starve_ratchet = 0
            ce.bbr_prev_cut_w = cur_w

        if cur_w < ce.bbr_cubic_wmax:
            ce.bbr_cubic_wmax = cur_w * (1.0 + beta) / 2.0
        else:
            ce.bbr_cubic_wmax = cur_w
        new_hi = max(4.0, cur_w * beta)
        ce.bbr_inflight_hi = new_hi
        ce.bbr_cubic_epoch_ms = now_ms
        c_cub = 0.4 / (float(n_c) ** 2.4)
        ce.bbr_cubic_k = _cbrt(max(0.0, ce.bbr_cubic_wmax - new_hi) / max(c_cub, 1e-6))
        ce.bbr_cubic_wtcp = new_hi
        ce.bbr_bw_lo = max(0.02, min(ce.bbr_bw_lo, bw_eff_mbps * (0.85 if n_c == 1 else 0.72)))
        ce.bbr_bw_lo_clean_cycles = 0
        ce.bbr_clean_up_cycles = 0
        ce.bbr_round_reduced = True
        ce.last_loss_red_ms = now_ms
        if not from_ecn:
            ce.causal_probe_active = True
            ce.causal_probe_tx_after_ms = now_ms + 0.6 * rtt_ms
            ce.causal_probe_end_ms = now_ms + 2.6 * rtt_ms
            ce.causal_probe_acked = 0
            ce.causal_probe_lost = 0
            ce.causal_probe_max_q = 0.0
        ce.bbr_non_yielding_rounds = 0
        if ce.bbr_mode in (BbrMode.STARTUP, BbrMode.PROBE_BW_UP):
            ce.bbr_mode = BbrMode.PROBE_BW_DOWN
            ce.bbr_phase_start_ms = now_ms
            ce.bbr_phase_round = rid

    @staticmethod
    def on_ack(
        ce: SubflowCcState,
        sf: SubflowRuntime,
        pe: Optional[PathStats],
        now_ms: float,
        pkt_b: int,
        ecn_marked: bool,
        n_c: int,
        rwnd_cap: float,
        profile: TrafficProfile,
        coex: CoexistenceProfile = CoexistenceProfile.AUTO,
    ) -> None:
        if now_ms <= ce.last_loss_red_ms:
            return
        rtt_ms = max(2.0, pe.srtt_ms if pe is not None else sf.srtt_ms)
        min_rtt = max(2.0, pe.min_rtt_win.value() if (pe is not None and pe.min_rtt_win.has_val) else sf.min_rtt_ms)
        q_stand = pe.q_stand_ms if pe is not None else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
        jit = pe.jitter_ms if pe is not None else 0.5
        rid = pe.round_id if pe is not None else 0
        data_bw = pe.bw_max_filter.max_val(0.0) if (pe is not None and pe.bw_from_data) else 0.0
        bw_cur = pe.bw_cur_mbps if (pe is not None and pe.bw_cur_mbps > 0.0) else data_bw
        cwnd_max = min(float(sf.max_cwnd), max(32.0, 1.25 * rwnd_cap))

        if ce.bbr_next_probe_rtt_ms < 0.0:
            ce.bbr_next_probe_rtt_ms = now_ms + 10000.0

        if pe is not None and pe.leocc_drain_active:
            if not ce.has_leocc_saved_cwnd:
                ce.leocc_saved_cwnd = ce.cwnd
                ce.has_leocc_saved_cwnd = True
            bw_d = max(0.02, data_bw if data_bw > 0.0 else (ce.leocc_saved_cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0))
            ce.cwnd = max(4.0, 0.60 * ce.leocc_saved_cwnd)
            ce.rate_b_ms = max((2.0 * pkt_b) / rtt_ms, 0.60 * bw_d * 125.0)
            return
        elif ce.has_leocc_saved_cwnd:
            if pe is None or (now_ms - pe.shift_detected_ms) >= 200.0:
                ce.cwnd = max(ce.cwnd, ce.leocc_saved_cwnd)
            ce.has_leocc_saved_cwnd = False

        if (
            pe is not None
            and (now_ms - pe.shift_detected_ms) < 100.0
            and ce.bbr_mode != BbrMode.STARTUP
            and (pe.loss_lo_ewma >= 0.004 or (now_ms - ce.last_loss_red_ms) >= 2000.0)
        ):
            ce.bbr_inflight_hi = INF
            ce.bbr_bw_lo = INF
            ce.bbr_cubic_epoch_ms = -1.0
            ce.bbr_mode = BbrMode.PROBE_BW_REFILL
            ce.bbr_phase_start_ms = now_ms
            ce.bbr_phase_round = rid

        ce.bbr_round_acked += 1
        if ecn_marked:
            ce.bbr_round_ecn += 1

        est_mbps = data_bw if data_bw > 0.01 else (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0)
        bw_eff_mbps = max(0.02, min(est_mbps, ce.bbr_bw_lo))
        bw_b_ms = bw_eff_mbps * 125.0
        bdp_pkts = max(4.0, (bw_b_ms * min_rtt) / max(float(pkt_b), 1.0))

        if pe is not None:
            pe.cwnd_capped_flag = math.isfinite(ce.bbr_inflight_hi) and (ce.cwnd < 0.75 * bdp_pkts)

        t_pkt_ack = pkt_ser_ms(est_mbps, pkt_b)
        if now_ms < ce.bbr_ny_hold_until_ms and (ce.bbr_ny_hold_until_ms - now_ms) <= 800.0 and q_stand >= max(10.0, 0.55 * min_rtt):
            ce.bbr_ny_hold_until_ms = now_ms + max(50.0 * min_rtt, 4000.0)

        ny_active_now = now_ms < ce.bbr_ny_hold_until_ms
        if n_c > ce.handback_applied_nc and not ny_active_now and ce.bbr_mode != BbrMode.STARTUP:
            scale = (float(ce.handback_applied_nc) / float(n_c)) ** 0.90
            ce.cwnd = max(4.0, ce.cwnd * scale)
            if math.isfinite(ce.bbr_inflight_hi):
                ce.bbr_inflight_hi = max(4.0, ce.bbr_inflight_hi * scale)
            else:
                ce.bbr_inflight_hi = ce.cwnd
            ce.bbr_cubic_wmax = max(ce.cwnd, ce.bbr_cubic_wmax * scale)
            ce.bbr_cubic_wtcp = ce.bbr_inflight_hi
            if not ce.l4s_capable or ce.l4s_fallback:
                ce.bbr_cubic_epoch_ms = now_ms
                c_cub_h = 0.4 / (float(n_c) ** 2.4)
                ce.bbr_cubic_k = _cbrt(max(0.0, ce.bbr_cubic_wmax - ce.bbr_inflight_hi) / max(c_cub_h, 1e-6))
            ce.handback_applied_nc = n_c
        if n_c != ce.last_nc:
            if ce.bbr_cubic_epoch_ms >= 0.0 and math.isfinite(ce.bbr_inflight_hi):
                c_cub_h = 0.4 / (float(n_c) ** 2.4)
                ce.bbr_cubic_k = _cbrt(max(0.0, ce.bbr_cubic_wmax - ce.bbr_inflight_hi) / max(c_cub_h, 1e-6))
                ce.bbr_cubic_epoch_ms = now_ms
            ce.last_nc = n_c

        if ecn_marked and (now_ms - ce.last_ecn_red_ms) >= rtt_ms:
            ecn_f = pe.ecn_ewma if pe is not None else 0.10
            if ce.l4s_capable and not ce.l4s_fallback and ce.bbr_mode not in (BbrMode.STARTUP, BbrMode.DRAIN):
                deep_classic_q = q_stand >= max(8.0, 0.25 * min_rtt)
                shared_ce_bloat = ecn_f >= 0.35 and q_stand >= 3.5
                if deep_classic_q or shared_ce_bloat:
                    ce.l4s_classic_rounds += 1
                    if ce.l4s_classic_rounds >= 3:
                        ce.l4s_fallback = True
                elif q_stand < 2.5:
                    ce.l4s_classic_rounds = 0

            if ny_active_now:
                min_e = min(12, max(4, int(0.5 * bdp_pkts)))
                tot_e = max(min_e, ce.bbr_round_acked + ce.bbr_round_lost)
                ecn_r = float(ce.bbr_round_ecn) / tot_e
                ny_min_cw = min(cwnd_max, max(4.0, min(12.0, 0.45 * bdp_pkts / n_c)))
                if ecn_r >= 0.70 and q_stand >= max(10.0, 0.80 * min_rtt) and ce.cwnd > ny_min_cw:
                    ce.bbr_inflight_hi = max(ny_min_cw, min(ce.bbr_inflight_hi, max(float(sf.inflight), ce.cwnd)) * 0.80)
                    ce.cwnd = max(ny_min_cw, min(ce.cwnd, ce.bbr_inflight_hi))
            elif not ce.l4s_capable or ce.l4s_fallback:
                MPBBRv3QEngine.apply_loss_bound(
                    ce, max(float(sf.inflight), ce.cwnd), bw_eff_mbps, n_c, now_ms, rid,
                    q_stand, rtt_ms, True, ecn_f, bdp_pkts, pkt_b, coex,
                )
                ce.cwnd = max(4.0, min(ce.cwnd, ce.bbr_inflight_hi))
            else:
                beta_ecn = max(0.50, 1.0 - 0.50 * ecn_f)
                cur_cap = min(max(float(sf.inflight), ce.cwnd), ce.bbr_inflight_hi)
                ce.bbr_inflight_hi = max(4.0, cur_cap * beta_ecn)
                ce.bbr_bw_lo = max(0.02, min(ce.bbr_bw_lo, bw_eff_mbps) * max(0.75, beta_ecn))
                ce.cwnd = max(4.0, min(ce.cwnd, ce.bbr_inflight_hi))
                ce.bbr_clean_up_cycles = 0
                ce.bbr_non_yielding_rounds = 0
                ce.bbr_ny_hold_until_ms = -1e9
            ce.last_ecn_red_ms = now_ms
            if ce.bbr_mode == BbrMode.STARTUP:
                ce.bbr_mode = BbrMode.DRAIN
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid

        lat_rtt = pe.latest_rtt_ms if pe is not None else rtt_ms
        tx_est = now_ms - lat_rtt
        q_inst_now = pe.q_inst_ms if pe is not None else q_stand
        if ce.causal_probe_active:
            if tx_est >= ce.causal_probe_tx_after_ms:
                ce.causal_probe_acked += 1
                if q_inst_now > ce.causal_probe_max_q:
                    ce.causal_probe_max_q = q_inst_now
            if now_ms >= ce.causal_probe_end_ms:
                post_tot = ce.causal_probe_acked + ce.causal_probe_lost
                if pe is not None and post_tot >= 8:
                    tp_p, _, _, _ = get_wireless_thresholds(est_mbps, pkt_b, jit)
                    post_lr = float(ce.causal_probe_lost) / post_tot
                    q_lim_p = max(4.0 * tp_p, 1.5 * jit)
                    ecn_clean_wireless = pe.has_ecn_obs and pe.ecn_ewma < 0.15 and q_stand < 25.0
                    pipe_quiet = ((ce.causal_probe_max_q <= q_lim_p) and (q_stand <= max(2.0 * tp_p, 0.75 * jit))) or ecn_clean_wireless
                    if ce.causal_probe_lost == 0:
                        ce.causal_probe_consec_hits = 0
                        if post_tot >= 35:
                            dec_w = 0.70 if post_tot >= 120 else 0.88
                            pe.loss_lo_ewma *= dec_w
                            pe.loss_lo_ts = now_ms
                    elif pipe_quiet and 0.003 <= post_lr < 0.12:
                        ce.causal_probe_consec_hits += 1
                        w_lr = 0.50 if ce.causal_probe_lost >= 2 else 0.30
                        est_lr = post_lr if ce.causal_probe_lost >= 2 else min(post_lr, 0.05)
                        pe.loss_lo_ewma = (1.0 - w_lr) * pe.loss_lo_ewma + w_lr * est_lr
                        pe.loss_lo_ts = now_ms
                    else:
                        ce.causal_probe_consec_hits = 0
                        pe.loss_lo_ewma *= 0.60
                        pe.loss_lo_ts = now_ms
                ce.causal_probe_active = False

        loss_lo_now = pe.loss_lo_ewma if pe is not None else 0.0
        ny_active = now_ms < ce.bbr_ny_hold_until_ms
        if math.isfinite(ce.bbr_inflight_hi) and ce.bbr_mode != BbrMode.STARTUP:
            if loss_lo_now >= 0.004 and now_ms >= ce.policer_until_ms:
                ce.bbr_inflight_hi = INF
                ce.bbr_bw_lo = INF
                ce.bbr_cubic_epoch_ms = -1.0
            elif ny_active:
                ce.bbr_cubic_epoch_ms = -1.0
                ce.bbr_bw_lo = INF
            elif ce.l4s_capable and not ce.l4s_fallback and ce.bbr_cubic_epoch_ms < 0.0 and not ecn_marked:
                ce.bbr_inflight_hi = min(cwnd_max, ce.bbr_inflight_hi + 1.0 / (max(ce.bbr_inflight_hi, 1.0) * n_c * n_c))
            elif ce.bbr_cubic_epoch_ms >= 0.0 and (
                sf.inflight + 4 >= 0.70 * ce.bbr_inflight_hi or ce.bbr_inflight_hi <= min(20.0, 0.5 * bdp_pkts)
            ):
                c_cub = 0.4 / (float(n_c) ** 2.4)
                beta_c = 0.70 / (1.0 + 0.16 * max(0, n_c - 1))
                t_s = max(0.0, (now_ms - ce.bbr_cubic_epoch_ms) / 1000.0)
                rtt_s = max(0.002, rtt_ms / 1000.0)
                dt_k = t_s + rtt_s - ce.bbr_cubic_k
                w_cub = c_cub * (dt_k * dt_k * dt_k) + ce.bbr_cubic_wmax
                alpha_tcp = (3.0 * (1.0 - beta_c) / (1.0 + beta_c)) / (float(n_c) ** 2.3)
                ce.bbr_cubic_wtcp += alpha_tcp / max(ce.bbr_inflight_hi, 1.0)
                target_hi = max(w_cub, ce.bbr_cubic_wtcp)
                d_hi = max(0.0, min(0.5, (target_hi - ce.bbr_inflight_hi) / max(ce.bbr_inflight_hi, 1.0)))
                ce.bbr_inflight_hi = min(cwnd_max, ce.bbr_inflight_hi + max(d_hi, 0.01 / max(ce.bbr_inflight_hi, 1.0)))
                if (
                    ce.bbr_inflight_hi > max(2.2 * bdp_pkts, 2.5 * ce.bbr_cubic_wmax)
                    and q_stand < max(2.0 * t_pkt_ack, jit)
                    and (pe is None or pe.loss_ewma < 0.001)
                ):
                    ce.bbr_inflight_hi = INF
                    ce.bbr_cubic_epoch_ms = -1.0

        new_round = rid != ce.bbr_last_round_id
        loss_thresh = MPBBRv3QEngine.loss_thresh(pe, q_stand, est_mbps, pkt_b, jit)
        if new_round:
            tot_r = max(1, ce.bbr_round_acked + ce.bbr_round_lost)
            loss_r = float(ce.bbr_round_lost) / tot_r
            min_r_pkts = min(16, max(4, int(0.5 * bdp_pkts)))

            if n_c == 1:
                ce.nc1_consec_rounds += 1
                if ce.nc1_consec_rounds >= 8:
                    ce.handback_applied_nc = 1
            else:
                ce.nc1_consec_rounds = 0

            if ny_active:
                if q_stand < max(4.0 * t_pkt_ack, 0.25 * min_rtt):
                    ce.bbr_non_yielding_rounds += 1
                    if ce.bbr_non_yielding_rounds >= 4:
                        ce.bbr_ny_hold_until_ms = -1e9
                        ce.bbr_non_yielding_rounds = 0
                        ny_active = False
                else:
                    ce.bbr_non_yielding_rounds = 0

            if pe is not None and tot_r >= min(8, min_r_pkts):
                if (
                    pe.loss_lo_ewma > 0.0
                    and q_stand >= max(10.0, 0.30 * min_rtt)
                    and loss_r >= 0.02
                    and (not pe.has_ecn_obs or pe.ecn_ewma >= 0.05)
                ):
                    pe.loss_lo_ewma *= 0.45
                    pe.loss_lo_ts = now_ms
                elif ce.bbr_mode in (BbrMode.DRAIN, BbrMode.PROBE_BW_DOWN, BbrMode.PROBE_RTT) and loss_r == 0.0 and tot_r >= 35:
                    pe.loss_lo_ewma *= 0.68 if tot_r >= 120 else 0.85
                    pe.loss_lo_ts = now_ms
                elif (now_ms - pe.loss_lo_ts) > 8000.0:
                    pe.loss_lo_ewma *= 0.80
                pe.last_round_loss_r = loss_r

            tp_r, _, _, _ = get_wireless_thresholds(est_mbps, pkt_b, jit)
            q_pk_r = pe.q_recent_max_ms if pe is not None else q_stand
            empty_r = (q_stand <= max(1.5 * tp_r, 0.60 * jit)) and (q_pk_r <= max(2.5 * tp_r, 1.20 * jit))
            policer_q = (q_stand <= max(2.5 * tp_r, 0.80 * jit)) and (q_pk_r <= max(3.5 * tp_r, 1.50 * jit))
            raw_tot_r = max(1, ce.bbr_round_acked + ce.bbr_round_raw_lost)
            raw_loss_r = float(ce.bbr_round_raw_lost) / raw_tot_r
            if policer_q and raw_tot_r >= 24 and ce.bbr_round_raw_lost >= 3 and raw_loss_r >= 0.08 and bw_cur > 0.05:
                if raw_tot_r >= 40 and ce.bbr_round_raw_lost >= 8 and raw_loss_r >= 0.12:
                    ce.policer_hits = 2
                else:
                    ce.policer_hits += 1
                if ce.policer_hits >= 2:
                    if pe is not None:
                        pe.loss_lo_ewma = 0.0
                        pe.bw_max_filter.decay_toward(bw_cur, 0.70)
                        pe.bw_mbps = pe.bw_max_filter.max_val(bw_cur)
                    ce.bbr_bw_lo = min(ce.bbr_bw_lo, 0.96 * bw_cur)
                    ce.bbr_inflight_hi = min(
                        ce.bbr_inflight_hi, max(4.0, 1.02 * (bw_cur * 125.0 * min_rtt) / max(float(pkt_b), 1.0))
                    )
                    ce.bbr_cubic_epoch_ms = -1.0
                    ce.policer_until_ms = now_ms + 8000.0
                    ce.bbr_bw_lo_clean_cycles = 0
                    ce.bbr_mode = BbrMode.PROBE_BW_CRUISE
                    ce.bbr_phase_start_ms = now_ms
                    ce.bbr_phase_round = rid
                    ce.bbr_round_reduced = True
            else:
                if raw_loss_r < 0.04 and ce.bbr_mode not in (BbrMode.PROBE_BW_DOWN, BbrMode.DRAIN):
                    ce.policer_hits = max(0, ce.policer_hits - 1)
                if not policer_q and q_stand > max(4.0 * tp_r, 1.5 * jit):
                    ce.policer_until_ms = -1e9

            loss_thresh = MPBBRv3QEngine.loss_thresh(pe, q_stand, est_mbps, pkt_b, jit)

            if ce.bbr_round_lost > 0 and loss_r >= loss_thresh and not ce.bbr_round_reduced:
                if not empty_r:
                    if not ny_active:
                        MPBBRv3QEngine.apply_loss_bound(
                            ce, max(float(sf.inflight), ce.cwnd), bw_eff_mbps, n_c, now_ms, rid,
                            q_stand, rtt_ms, False, pe.ecn_ewma if pe is not None else 0.0, bdp_pkts, pkt_b, coex,
                        )
                    elif tot_r >= min_r_pkts and (
                        (ce.bbr_mode == BbrMode.PROBE_BW_UP and loss_r >= 0.02 and ce.bbr_round_lost >= 2)
                        or (loss_r >= 0.12 and ce.bbr_round_lost >= 4)
                    ):
                        cur_in = max(float(sf.inflight), ce.cwnd)
                        ny_beta = (0.78 / (1.0 + 0.14 * max(0, n_c - 1))) if ce.bbr_mode == BbrMode.PROBE_BW_UP else 0.85
                        ny_min_cw = min(cwnd_max, max(10.0, 0.45 * bdp_pkts / n_c))
                        ce.bbr_inflight_hi = max(ny_min_cw, min(ce.bbr_inflight_hi, cur_in) * ny_beta)
                        ce.cwnd = max(ny_min_cw, min(ce.cwnd, ce.bbr_inflight_hi))
                        ce.bbr_round_reduced = True
                        ce.last_loss_red_ms = now_ms
                        if ce.bbr_mode == BbrMode.PROBE_BW_UP:
                            ce.bbr_mode = BbrMode.PROBE_BW_DOWN
                            ce.bbr_phase_start_ms = now_ms
                            ce.bbr_phase_round = rid
            elif ce.bbr_mode == BbrMode.PROBE_BW_UP and loss_r < (0.02 if ny_active else loss_thresh) and (
                ce.bbr_round_ecn == 0 or ny_active
            ):
                if ce.bbr_cubic_epoch_ms < 0.0 and math.isfinite(ce.bbr_inflight_hi):
                    ce.bbr_inflight_hi += max(3.0 if ny_active else 2.0, ((0.30 if ny_active else 0.25) * bdp_pkts) / n_c)
                elif (
                    math.isfinite(ce.bbr_inflight_hi)
                    and q_stand <= 2.0 * tp_r
                    and q_pk_r <= 2.0 * tp_r
                    and (now_ms - ce.last_loss_red_ms) >= 2500.0
                    and (pe is None or (pe.loss_ewma < 0.002 and pe.ecn_ewma < 0.005))
                ):
                    ce.bbr_clean_up_cycles += 1
                    if ce.bbr_clean_up_cycles >= 2:
                        ce.bbr_inflight_hi = INF
                        ce.bbr_bw_lo = INF
                        ce.bbr_cubic_epoch_ms = -1.0
                        ce.bbr_clean_up_cycles = 0

            if ce.bbr_mode == BbrMode.STARTUP:
                if data_bw >= 1.25 * ce.bbr_full_bw and data_bw > 0.01:
                    ce.bbr_full_bw = data_bw
                    ce.bbr_full_bw_cnt = 0
                elif data_bw > 0.01:
                    ce.bbr_full_bw_cnt += 1
                if ce.cwnd >= max(10.0, 0.5 * bdp_pkts) and q_stand >= max(8.0, 2.2 * jit, 0.20 * min_rtt):
                    ce.bbr_consec_q_rounds += 1
                else:
                    ce.bbr_consec_q_rounds = 0
                if ce.bbr_full_bw_cnt >= 3 or ce.bbr_consec_q_rounds >= 2:
                    ce.bbr_mode = BbrMode.DRAIN
                    ce.bbr_phase_start_ms = now_ms
                    ce.bbr_phase_round = rid

            ce.bbr_last_round_id = rid
            ce.bbr_round_acked = 0
            ce.bbr_round_lost = 0
            ce.bbr_round_raw_lost = 0
            ce.bbr_round_ecn = 0
            ce.bbr_round_reduced = False

        if ce.bbr_mode == BbrMode.DRAIN:
            if sf.inflight <= 1.00 * bdp_pkts or (now_ms - ce.bbr_phase_start_ms) >= 1.5 * min_rtt:
                ce.bbr_mode = BbrMode.PROBE_BW_CRUISE
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid
        elif ce.bbr_mode == BbrMode.PROBE_BW_DOWN:
            if sf.inflight <= 0.95 * bdp_pkts or (now_ms - ce.bbr_phase_start_ms) >= max(min_rtt, 15.0):
                ce.bbr_mode = BbrMode.PROBE_BW_CRUISE
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid
                if math.isfinite(ce.bbr_bw_lo):
                    if now_ms < ce.policer_until_ms:
                        ce.bbr_bw_lo *= 1.03
                    else:
                        ce.bbr_bw_lo_clean_cycles += 1
                        if ce.bbr_bw_lo_clean_cycles >= 2:
                            ce.bbr_bw_lo = INF
                        else:
                            ce.bbr_bw_lo *= 1.18
        elif ce.bbr_mode == BbrMode.PROBE_BW_CRUISE:
            policer_active_c = now_ms < ce.policer_until_ms
            cruise_ms = max(4.0 * min_rtt, 180.0) * n_c * (2.5 if policer_active_c else 1.0)
            if (now_ms - ce.bbr_phase_start_ms) >= cruise_ms:
                ce.bbr_mode = BbrMode.PROBE_BW_REFILL
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid
        elif ce.bbr_mode == BbrMode.PROBE_BW_REFILL:
            if (rid - ce.bbr_phase_round) >= 1 or (now_ms - ce.bbr_phase_start_ms) >= min_rtt:
                ce.bbr_mode = BbrMode.PROBE_BW_UP
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid
                ce.bbr_full_bw = max(0.01, bw_cur)
                if ny_active and math.isfinite(ce.bbr_inflight_hi):
                    ce.bbr_inflight_hi += max(3.0, (0.25 * bdp_pkts) / n_c)
        elif ce.bbr_mode == BbrMode.PROBE_BW_UP:
            up_elapsed = now_ms - ce.bbr_phase_start_ms
            up_target = min(1.25 * bdp_pkts, ce.bbr_inflight_hi)
            t_pkt_up = pkt_ser_ms(est_mbps, pkt_b)
            if not math.isfinite(ce.bbr_inflight_hi) and q_stand <= 2.5 * t_pkt_up and bw_cur >= 1.15 * max(0.01, ce.bbr_full_bw):
                ce.bbr_full_bw = bw_cur
                ce.bbr_phase_start_ms = now_ms
            elif up_elapsed >= min_rtt and (sf.inflight >= up_target or up_elapsed >= 2.0 * min_rtt):
                ce.bbr_mode = BbrMode.PROBE_BW_DOWN
                ce.bbr_phase_start_ms = now_ms
                ce.bbr_phase_round = rid

        if ce.bbr_mode not in (BbrMode.STARTUP, BbrMode.PROBE_RTT) and now_ms >= ce.bbr_next_probe_rtt_ms:
            ce.bbr_mode = BbrMode.PROBE_RTT
            ce.bbr_phase_start_ms = now_ms
        elif ce.bbr_mode == BbrMode.PROBE_RTT and (now_ms - ce.bbr_phase_start_ms) >= max(150.0, min_rtt):
            ce.bbr_mode = BbrMode.PROBE_BW_CRUISE
            ce.bbr_phase_start_ms = now_ms
            ce.bbr_next_probe_rtt_ms = now_ms + 10000.0

        t_pkt_c = pkt_ser_ms(est_mbps, pkt_b)
        policer_active = now_ms < ce.policer_until_ms
        clean_pipe = (not policer_active) and (q_stand <= 2.5 * t_pkt_c) and (not math.isfinite(ce.bbr_inflight_hi))
        p_gain = 1.0
        c_gain = 1.75
        if ce.bbr_mode == BbrMode.STARTUP:
            p_gain = 2.0 / math.sqrt(float(n_c))
            c_gain = 2.0
        elif ce.bbr_mode == BbrMode.DRAIN:
            p_gain = 0.75
            c_gain = 2.0
        elif ce.bbr_mode == BbrMode.PROBE_BW_DOWN:
            p_gain = 0.94 if clean_pipe else 0.88
            c_gain = 2.0
        elif ce.bbr_mode == BbrMode.PROBE_BW_CRUISE:
            p_gain = 0.98 if policer_active else (1.02 if (ny_active or clean_pipe) else 1.00)
            c_gain = min(3.2, max(2.0, 1.35 * rtt_ms / min_rtt)) if ny_active else 1.75
        elif ce.bbr_mode == BbrMode.PROBE_BW_REFILL:
            p_gain = 0.98 if policer_active else (1.02 if clean_pipe else 1.00)
            c_gain = min(3.2, max(2.0, 1.35 * rtt_ms / min_rtt)) if ny_active else 1.85
        elif ce.bbr_mode == BbrMode.PROBE_BW_UP:
            p_gain = (1.0 + 0.06 / n_c) if policer_active else (1.0 + 0.25 / n_c)
            c_gain = min(3.5, max(2.0, 1.45 * rtt_ms / min_rtt)) if ny_active else 2.0
        elif ce.bbr_mode == BbrMode.PROBE_RTT:
            p_gain = 0.75
            c_gain = 0.5
        if profile.media_smooth_alpha > 0.0:
            p_gain = min(p_gain, 1.02)

        min_rate = max(1.0, (2.0 * pkt_b) / rtt_ms)
        if ce.bbr_mode == BbrMode.STARTUP:
            if (sf.inflight + 4 >= 0.70 * ce.cwnd) or ce.cwnd <= max(12.0, 0.5 * bdp_pkts):
                ce.cwnd = min(cwnd_max, ce.cwnd + 1.0 / n_c)
            if math.isfinite(ce.bbr_inflight_hi):
                ce.cwnd = min(ce.cwnd, ce.bbr_inflight_hi)
            if math.isfinite(ce.media_cwnd_cap):
                ce.cwnd = min(ce.cwnd, ce.media_cwnd_cap)
            rate_b_ms = max(bw_b_ms * p_gain, (ce.cwnd * pkt_b) / rtt_ms * min(1.5, p_gain))
        else:
            target_cwnd = max(4.0, c_gain * bdp_pkts)
            if ce.bbr_cubic_epoch_ms >= 0.0 and math.isfinite(ce.bbr_inflight_hi):
                target_cwnd = max(4.0, min(cwnd_max, ce.bbr_inflight_hi))
            else:
                if ny_active and ce.bbr_mode == BbrMode.PROBE_BW_UP:
                    target_cwnd = max(target_cwnd, min(cwnd_max, ce.cwnd + max(6.0, 0.35 * bdp_pkts) / n_c))
                if math.isfinite(ce.bbr_inflight_hi):
                    target_cwnd = min(target_cwnd, max(4.0, ce.bbr_inflight_hi))
            if math.isfinite(ce.media_cwnd_cap):
                target_cwnd = min(target_cwnd, max(4.0, ce.media_cwnd_cap))
            if ce.bbr_mode == BbrMode.PROBE_RTT:
                target_cwnd = max(4.0, 0.5 * bdp_pkts)
            if ce.cwnd < target_cwnd:
                ce.cwnd = min(cwnd_max, ce.cwnd + min(2.0, max(0.35, (target_cwnd - ce.cwnd) / max(ce.cwnd, 4.0))))
            else:
                ce.cwnd = max(4.0, 0.85 * ce.cwnd + 0.15 * target_cwnd)
            if math.isfinite(ce.media_cwnd_cap):
                rate_b_ms = max(min_rate, (ce.media_cwnd_cap * pkt_b) / rtt_ms)
            elif policer_active and data_bw > 0.01:
                rate_b_ms = max(min_rate, p_gain * bw_b_ms)
            elif math.isfinite(ce.bbr_inflight_hi):
                rate_b_ms = max(min_rate, 1.00 * (ce.cwnd * pkt_b) / rtt_ms)
            elif ny_active and ce.bbr_mode == BbrMode.PROBE_BW_UP:
                rate_b_ms = max(min_rate, p_gain * bw_b_ms, 1.20 * (ce.cwnd * pkt_b) / rtt_ms)
            elif data_bw > 0.01:
                rate_b_ms = max(min_rate, p_gain * bw_b_ms)
            else:
                rate_b_ms = max(min_rate, (ce.cwnd * pkt_b) / rtt_ms)
        ce.rate_b_ms = max(min_rate, rate_b_ms)
        ce.target_media_bps = min(bw_eff_mbps, bw_cur if bw_cur > 0.0 else bw_eff_mbps) * 1e6

    @staticmethod
    def on_loss(
        ce: SubflowCcState,
        pe: Optional[PathStats],
        now_ms: float,
        tx_ms: float,
        pkt_b: int,
        n_c: int,
        coex: CoexistenceProfile = CoexistenceProfile.AUTO,
    ) -> None:
        ce.bbr_round_raw_lost += 1
        sent_after = tx_ms < 0.0 or tx_ms > ce.last_loss_red_ms
        if sent_after:
            ce.bbr_round_lost += 1
        ce.last_loss_tick_ms = now_ms
        if ce.causal_probe_active and tx_ms >= 0.0 and tx_ms >= ce.causal_probe_tx_after_ms:
            ce.causal_probe_lost += 1
        if ce.bbr_round_reduced or not sent_after:
            return

        rtt_ms = max(2.0, pe.srtt_ms if pe is not None else 40.0)
        q_stand = pe.q_stand_ms if pe is not None else 0.0
        jit = pe.jitter_ms if pe is not None else 0.5
        data_bw = pe.bw_max_filter.max_val(0.0) if (pe is not None and pe.bw_from_data) else 0.0
        est_mbps = data_bw if data_bw > 0.01 else (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0)
        rid = pe.round_id if pe is not None else 0
        loss_lo = pe.loss_lo_ewma if pe is not None else 0.0
        loss_thresh = MPBBRv3QEngine.loss_thresh(pe, q_stand, est_mbps, pkt_b, jit)
        denom = max(24, ce.bbr_round_acked + ce.bbr_round_lost)
        round_lr = float(ce.bbr_round_lost) / denom

        tp, _, _, _ = get_wireless_thresholds(est_mbps, pkt_b, jit)
        q_peak_2rtt = pe.q_recent_max_ms if pe is not None else q_stand
        empty_pipe_2rtt = (q_stand <= max(1.5 * tp, 0.60 * jit)) and (q_peak_2rtt <= max(2.5 * tp, 1.20 * jit))

        ecn_clean_wireless = (
            pe is not None
            and pe.has_ecn_obs
            and pe.ecn_ewma < 0.02
            and q_stand < 8.0
            and q_peak_2rtt < 12.0
            and ce.bbr_round_lost <= 2
        )
        if (empty_pipe_2rtt and (ce.bbr_round_lost <= 2 or round_lr < 0.08)) or ecn_clean_wireless:
            if pe is not None and now_ms >= ce.policer_until_ms:
                pe.loss_lo_ewma = min(0.10, 0.75 * pe.loss_lo_ewma + 0.25 * max(0.018, round_lr))
                pe.loss_lo_ts = now_ms
            return

        ny_active = now_ms < ce.bbr_ny_hold_until_ms
        wired_drop = (loss_lo < 0.004) and (not ny_active)
        burst_breach = (not ny_active) and ce.bbr_round_lost >= 2 and round_lr >= loss_thresh
        if (wired_drop or burst_breach) and (now_ms - ce.last_loss_red_ms) >= rtt_ms:
            bw_eff = max(0.02, min(est_mbps, ce.bbr_bw_lo))
            min_r = pe.min_rtt_win.value() if (pe is not None and pe.min_rtt_win.has_val) else rtt_ms
            bdp_p = max(4.0, (bw_eff * 125.0 * min_r) / max(float(pkt_b), 1.0))
            MPBBRv3QEngine.apply_loss_bound(
                ce, ce.cwnd, bw_eff, n_c, now_ms, rid, q_stand, rtt_ms, False,
                pe.ecn_ewma if pe is not None else 0.0, bdp_p, pkt_b, coex,
            )
            ce.cwnd = max(4.0, min(ce.cwnd, ce.bbr_inflight_hi))
            ce.rate_b_ms = max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms)


class OliaEngine:
    @staticmethod
    def on_ack(
        pid: int,
        ce: SubflowCcState,
        sf: SubflowRuntime,
        coupled_group: List[int],
        all_cc: Dict[int, SubflowCcState],
        all_rtts: Dict[int, float],
        now_ms: float,
        pkt_b: int,
        ecn_marked: bool,
        rwnd_cap: float,
    ) -> None:
        if now_ms <= ce.last_loss_tick_ms:
            return
        ce.olia_bytes_since_loss += pkt_b
        rtt_ms = max(2.0, sf.srtt_ms)
        cwnd_max = min(float(sf.max_cwnd), max(32.0, 1.25 * rwnd_cap))
        if ecn_marked and (now_ms - ce.last_ecn_red_ms) >= rtt_ms:
            ce.olia_prev_loss_bytes = max(pkt_b, ce.olia_bytes_since_loss)
            ce.olia_bytes_since_loss = 0
            ce.ssthresh = max(4.0, 0.5 * ce.cwnd)
            ce.cwnd = ce.ssthresh
            ce.last_ecn_red_ms = now_ms
            ce.rate_b_ms = max((2.0 * pkt_b) / rtt_ms, 1.05 * (ce.cwnd * pkt_b) / rtt_ms)
            return
        cwnd_lim = (sf.inflight + 4 >= 0.70 * ce.cwnd) or ce.cwnd <= 16.0
        if ce.cwnd < ce.ssthresh:
            if cwnd_lim:
                ce.cwnd = min(cwnd_max, ce.cwnd + 1.0)
        elif cwnd_lim:
            sum_w_over_r = 0.0
            max_w = ce.cwnd
            best_metric = -1.0
            best_p = pid
            for q in coupled_group:
                oq = all_cc.get(q)
                if oq is None:
                    continue
                wq = max(2.0, oq.cwnd)
                rq = max(0.002, all_rtts.get(q, rtt_ms) / 1000.0)
                sum_w_over_r += wq / rq
                if wq > max_w:
                    max_w = wq
                lq = float(max(pkt_b, max(oq.olia_bytes_since_loss, oq.olia_prev_loss_bytes)))
                m = (lq * lq) / rq
                if m > best_metric:
                    best_metric = m
                    best_p = q
            r_s = max(0.002, rtt_ms / 1000.0)
            denom = max(1e-6, sum_w_over_r * sum_w_over_r)
            term1 = (ce.cwnd / (r_s * r_s)) / denom
            alpha = 0.0
            n_g = len(coupled_group)
            if n_g > 1:
                if pid == best_p and ce.cwnd < max_w:
                    alpha = 1.0 / n_g
                elif pid != best_p and ce.cwnd >= 0.98 * max_w:
                    alpha = -1.0 / n_g
            inc = max(0.0, term1 + alpha / max(ce.cwnd, 1.0))
            ce.cwnd = min(cwnd_max, ce.cwnd + min(1.0, inc))
        ce.rate_b_ms = max((2.0 * pkt_b) / rtt_ms, 1.08 * (ce.cwnd * pkt_b) / rtt_ms)

    @staticmethod
    def on_loss(ce: SubflowCcState, rtt_ms: float, now_ms: float, tx_ms: float, pkt_b: int) -> None:
        ce.last_loss_tick_ms = now_ms
        r = max(2.0, rtt_ms)
        if (tx_ms >= 0.0 and tx_ms <= ce.last_loss_red_ms) or (now_ms - ce.last_loss_red_ms) < r:
            return
        ce.olia_prev_loss_bytes = max(pkt_b, ce.olia_bytes_since_loss)
        ce.olia_bytes_since_loss = 0
        ce.ssthresh = max(4.0, 0.5 * ce.cwnd)
        ce.cwnd = ce.ssthresh
        ce.last_loss_red_ms = now_ms
        ce.rate_b_ms = max((2.0 * pkt_b) / r, (ce.cwnd * pkt_b) / r)


def apply_ledbat_ack(
    ce: SubflowCcState,
    sf: SubflowRuntime,
    pe: Optional[PathStats],
    now_ms: float,
    pkt_b: int,
    n_c: int,
    rwnd_cap: float,
    profile: TrafficProfile,
) -> None:
    if now_ms <= ce.last_loss_tick_ms:
        return
    rtt_ms = max(2.0, pe.srtt_ms if pe is not None else sf.srtt_ms)
    base_rtt = max(2.0, pe.min_rtt_win.value() if (pe is not None and pe.min_rtt_win.has_val) else sf.min_rtt_ms)
    qd = pe.q_stand_ms if pe is not None else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
    jit = pe.jitter_ms if pe is not None else 0.5
    ecn_now = pe is not None and pe.last_ack_ecn
    data_bw = pe.bw_max_filter.max_val(0.0) if (pe is not None and pe.bw_from_data) else 0.0
    t_pkt_l = pkt_ser_ms(data_bw if data_bw > 0.01 else 50.0, pkt_b)
    target = min(profile.yield_target_ms, max(3.0 * t_pkt_l, 1.5 * jit, 0.14 * base_rtt))
    cwnd_max = min(float(sf.max_cwnd), max(16.0, 1.1 * rwnd_cap))
    min_rate = max(1.0, (2.0 * pkt_b) / rtt_ms)

    if ce.ledbat_next_slowdown_ms < 0.0:
        ce.ledbat_next_slowdown_ms = now_ms + 4500.0
    if now_ms >= ce.ledbat_next_slowdown_ms and now_ms >= ce.ledbat_slowdown_until_ms:
        ce.ledbat_saved_ssthresh = max(4.0, ce.cwnd)
        ce.cwnd = 2.0
        ce.ledbat_slowdown_until_ms = now_ms + 2.0 * rtt_ms
        ce.ledbat_ramp_start_ms = ce.ledbat_slowdown_until_ms
        ce.ledbat_next_slowdown_ms = now_ms + 12000.0
        ce.rate_b_ms = min_rate
        return
    if now_ms < ce.ledbat_slowdown_until_ms:
        ce.cwnd = 2.0
        ce.rate_b_ms = min_rate
        return
    if ce.ledbat_saved_ssthresh > 0.0 and ce.cwnd >= ce.ledbat_saved_ssthresh:
        ramp_dur = max(300.0, now_ms - ce.ledbat_ramp_start_ms)
        ce.ledbat_next_slowdown_ms = now_ms + 9.0 * ramp_dur
        ce.ledbat_saved_ssthresh = 0.0

    if ecn_now and (now_ms - ce.last_ecn_red_ms) >= rtt_ms:
        ce.cwnd = max(2.0, ce.cwnd * 0.50)
        ce.ssthresh = ce.cwnd
        ce.last_ecn_red_ms = now_ms
        ce.rate_b_ms = max(min_rate, (ce.cwnd * pkt_b) / rtt_ms)
        return

    gain = min(0.50, 1.0 / min(16.0, max(2.0, float(math.ceil(2.0 * target / base_rtt)))))
    cwnd_lim = (sf.inflight + 4 >= 0.70 * ce.cwnd) or ce.cwnd <= 12.0
    off_target = (target - qd) / max(1.0, target)
    if off_target > 0.0:
        if cwnd_lim:
            in_ss = (ce.cwnd < max(ce.ssthresh, ce.ledbat_saved_ssthresh)) and (qd < 0.72 * target)
            if in_ss:
                ce.cwnd = min(cwnd_max, ce.cwnd + (0.85 * off_target) / n_c)
            else:
                if ce.cwnd < ce.ssthresh:
                    ce.ssthresh = ce.cwnd
                ce.cwnd = min(cwnd_max, ce.cwnd + (gain * off_target / max(ce.cwnd, 1.0)) / n_c)
    else:
        if ce.cwnd < ce.ssthresh:
            ce.ssthresh = ce.cwnd
        f_dec = min(2.0, 2.0 * (-off_target))
        dec_step = max(f_dec / max(ce.cwnd, 1.0), 0.04 * (-off_target))
        ce.cwnd = max(2.0, ce.cwnd - min(0.25 * ce.cwnd, dec_step))
    ce.rate_b_ms = max(min_rate, (ce.cwnd * pkt_b) / rtt_ms)


def apply_ledbat_loss(ce: SubflowCcState, pe: Optional[PathStats], now_ms: float, tx_ms: float, pkt_b: int) -> None:
    ce.last_loss_tick_ms = now_ms
    sent_after = tx_ms < 0.0 or tx_ms > ce.last_loss_red_ms
    rtt_ms = max(2.0, pe.srtt_ms if pe is not None else 40.0)
    if sent_after and (now_ms - ce.last_loss_red_ms) >= rtt_ms:
        ce.cwnd = max(2.0, ce.cwnd * 0.50)
        ce.ssthresh = ce.cwnd
        ce.last_loss_red_ms = now_ms
        ce.rate_b_ms = max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms)


# ---------------------------------------------------------------------------
# 7. Unified SAPEX-NG v3.2 Controller (Path-Count Agnostic, N=1..2880+)
# ---------------------------------------------------------------------------


class ProbeOrder(NamedTuple):
    path_id: int
    packet_pair: bool
    pair_size: int = 512


@dataclass
class ControllerConfig:
    cc_engine: CcEngineType = CcEngineType.P1_MPBBRv3Q
    traffic_class: TrafficClass = TrafficClass.AUTO
    coex_profile: CoexistenceProfile = CoexistenceProfile.AUTO
    k_max: int = 4
    candidate_cap: int = 512
    allow_rx_ts: bool = True
    allow_ecn: bool = True
    allow_peer_coop: bool = True
    l4s_capable: bool = False
    enable_lockin: bool = True
    enable_scmp: bool = False
    t_curate_ms: float = 1500.0
    expiry_drain_ms: float = 1500.0
    kappa: float = 0.22
    b_slew: float = 0.22
    seed: int = 42


def _has_intersection_sorted(a: List[ScionEdge], b: List[ScionEdge]) -> bool:
    i = 0
    j = 0
    la = len(a)
    lb = len(b)
    while i < la and j < lb:
        if a[i] == b[j]:
            return True
        if a[i] < b[j]:
            i += 1
        else:
            j += 1
    return False


class SapexV3Controller:
    def __init__(self, cfg: Optional[ControllerConfig] = None) -> None:
        self.cfg: ControllerConfig = cfg if cfg is not None else ControllerConfig()
        self.graph: ScaleFreeInterfaceGraph = ScaleFreeInterfaceGraph(
            self.cfg.seed, self.cfg.allow_rx_ts, self.cfg.allow_ecn, self.cfg.allow_peer_coop
        )
        self.path_catalog: Dict[int, ScionPathInfo] = {}
        self.all_candidate_ids: List[int] = []
        self.stratified_ids: List[int] = []
        self.cached_all_edges: List[ScionEdge] = []
        self.cached_e_bridge: Set[ScionEdge] = set()
        self.stratified_valid: bool = False

        self.working_set: List[int] = []
        self.anchor_id: int = -1
        self.weights: Dict[int, float] = {}
        self.rates: Dict[int, float] = {}
        self.cc_state: Dict[int, SubflowCcState] = {}
        self.e_bridge: Set[ScionEdge] = set()

        self.last_curate_ms: float = -1e9
        self.last_wf_ms: float = -1e9
        self.n_cands: int = 1
        self.cb_scale: float = 1.0
        self.cb_overload_since_ms: float = -1.0
        self.cb_last_step_ms: float = -1e9

        self.H8: List[List[int]] = sylvester_hadamard(8)
        self.H16: List[List[int]] = sylvester_hadamard(16)

    def set_paths(self, paths: List[ScionPathInfo]) -> None:
        self.path_catalog.clear()
        self.all_candidate_ids.clear()
        edge_set: Set[ScionEdge] = set()
        for p in paths:
            pc = ScionPathInfo(
                path_id=p.path_id,
                dst_as=p.dst_as,
                dir_edges=list(p.dir_edges),
                expiry_ms=p.expiry_ms,
                static_latency_ms=p.static_latency_ms,
                static_bw_mbps=p.static_bw_mbps,
                mtu=p.mtu,
            )
            pc.finalize()
            for de in pc.dir_edges:
                edge_set.add(de)
            self.all_candidate_ids.append(pc.path_id)
            self.path_catalog[pc.path_id] = pc
        self.cached_all_edges = list(edge_set)
        self.cached_e_bridge.clear()
        if self.all_candidate_ids:
            eb = set(self.path_catalog[self.all_candidate_ids[0]].undir_edges)
            for pid in self.all_candidate_ids[1:]:
                if not eb:
                    break
                eb &= set(self.path_catalog[pid].undir_edges)
        self.cached_e_bridge = eb if self.all_candidate_ids else set()
        self.e_bridge = set(self.cached_e_bridge)
        self.stratified_valid = False
        self.n_cands = len(self.all_candidate_ids)

        # Prune removed PathIDs from active state (matches Go & C++ SetPaths)
        if self.working_set:
            self.working_set = [wp for wp in self.working_set if wp in self.path_catalog]
        if self.anchor_id not in self.path_catalog:
            self.anchor_id = self.working_set[0] if self.working_set else -1
        for pid in [p for p in self.weights if p not in self.path_catalog]:
            del self.weights[pid]
        for pid in [p for p in self.rates if p not in self.path_catalog]:
            del self.rates[pid]
        if self.graph.has_active_lockin and self.graph.active_lockin is not None:
            if any(lp not in self.path_catalog for lp in self.graph.active_lockin.paths):
                self.graph.has_active_lockin = False
                self.graph.active_lockin = None

    def prior_d0(self, p: ScionPathInfo) -> float:
        if p.static_latency_ms > 0.0:
            return max(1.0, p.static_latency_ms)
        return max(5.0, 8.0 * max(1, len(p.dir_edges)))

    def resolve_profile(self, is_cbr: bool, has_deadline: bool, rem_pkts: int, sent_pkts: int, pkt_bytes: int) -> TrafficProfile:
        if self.cfg.traffic_class != TrafficClass.AUTO:
            return get_traffic_profile(self.cfg.traffic_class)
        if is_cbr:
            return get_traffic_profile(TrafficClass.CONSTANT_RATE)
        if has_deadline:
            return get_traffic_profile(TrafficClass.REALTIME_MEDIA)
        bdp_est = 60.0
        if self.anchor_id >= 0:
            ps = self.graph.path_stats.get(self.anchor_id)
            if ps is not None and ps.bw_measured:
                rtt_e = ps.min_rtt_win.value() if ps.min_rtt_win.has_val else ps.srtt_ms
                bdp_est = max(20.0, (ps.bw_mbps * 125.0 * rtt_e) / max(pkt_bytes, 1))
        if rem_pkts > 0 and rem_pkts <= int(max(80.0, 1.5 * bdp_est)) and sent_pkts < int(2.0 * bdp_est):
            return get_traffic_profile(TrafficClass.INTERACTIVE)
        return get_traffic_profile(TrafficClass.BULK)

    def select_path_weights(
        self,
        now_ms: float,
        is_cbr: bool,
        has_deadline: bool,
        cbr_demand_mbps: float,
        rwnd_pkts: int,
        pkt_bytes: int,
        sent_pkts: int,
        rem_pkts: int,
        shadow_bytes_sent: int,
        sfs: Dict[int, SubflowRuntime],
    ) -> List[ProbeOrder]:
        probes: List[ProbeOrder] = []
        if not self.all_candidate_ids:
            self.weights.clear()
            return probes

        if len(self.all_candidate_ids) == 1:
            p0 = self.all_candidate_ids[0]
            pi = self.path_catalog[p0]
            if now_ms >= pi.expiry_ms:
                self.weights.clear()
                return probes
            if self.anchor_id != p0 or len(self.weights) != 1 or self.weights.get(p0) != 1.0:
                self.anchor_id = p0
                self.working_set = [p0]
                self.weights = {p0: 1.0}
                self.n_cands = 1
            return probes

        if self.cfg.cc_engine == CcEngineType.MPQUIC_OLIA:
            if not self.working_set and self.all_candidate_ids:
                k = min(self.cfg.k_max, len(self.all_candidate_ids))
                self.working_set = [self.all_candidate_ids[0]]
                used_e: Set[ScionEdge] = {
                    ue for ue in self.path_catalog[self.all_candidate_ids[0]].undir_edges if ue not in self.cached_e_bridge
                }
                while len(self.working_set) < k:
                    best_p = -1
                    best_ov = 10**9
                    for pid in self.all_candidate_ids:
                        if pid in self.working_set:
                            continue
                        ov = sum(
                            1 for ue in self.path_catalog[pid].undir_edges if ue not in self.cached_e_bridge and ue in used_e
                        )
                        if ov < best_ov:
                            best_ov = ov
                            best_p = pid
                            if ov == 0:
                                break
                    if best_p < 0:
                        break
                    self.working_set.append(best_p)
                    for ue in self.path_catalog[best_p].undir_edges:
                        if ue not in self.cached_e_bridge:
                            used_e.add(ue)
                self.anchor_id = self.working_set[0]
            self.weights.clear()
            live_cnt = 0
            for pid in self.working_set:
                pi = self.path_catalog[pid]
                if now_ms < pi.expiry_ms and not self.graph.is_path_quarantined(pi, now_ms):
                    live_cnt += 1
            for pid in self.working_set:
                pi = self.path_catalog[pid]
                if now_ms < pi.expiry_ms and not self.graph.is_path_quarantined(pi, now_ms):
                    self.weights[pid] = 1.0 / max(1, live_cnt)
            return probes

        cands = self._get_stratified()
        self.n_cands = len(cands)
        profile = self.resolve_profile(is_cbr, has_deadline, rem_pkts, sent_pkts, pkt_bytes)

        ws_healthy = bool(self.working_set)
        if ws_healthy:
            for wp in self.working_set:
                pi = self.path_catalog[wp]
                if (
                    now_ms >= pi.expiry_ms
                    or (pi.expiry_ms - now_ms) <= self.cfg.expiry_drain_ms
                    or self.graph.is_path_quarantined(pi, now_ms)
                ):
                    ws_healthy = False
                    break
        curate_due = (not ws_healthy) or ((now_ms - self.last_curate_ms) >= self.cfg.t_curate_ms)
        probe_due = (len(cands) > len(self.working_set)) and (now_ms >= self.graph.next_probe_allowed_ms)

        if not curate_due and not probe_due:
            bw_ref_ws = self.graph.reference_bw_mbps(now_ms, self.working_set)
            has_diff_ws = self.graph.has_bw_differentiation(now_ms, self.working_set)
            anc = self.working_set[0]
            admitted = [anc]
            if profile.name == "interactive":
                ps_a = self.graph.path_stats.get(anc)
                if ps_a is not None and ps_a.verified and (ps_a.q_stand_ms > 15.0 or ps_a.loss_ewma > 0.01):
                    for pid in self.working_set[1:]:
                        lat_exp = self.graph.latent_pairs.get(make_pair_key(anc, pid))
                        if lat_exp is not None and now_ms < lat_exp:
                            continue
                        if self.passes_rwnd_gate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs):
                            admitted.append(pid)
                            break
            else:
                for pid in self.working_set[1:]:
                    ps_p = self.graph.path_stats.get(pid)
                    if not is_cbr and rwnd_pkts > 0 and (ps_p is None or not ps_p.verified):
                        continue
                    if self.passes_rwnd_gate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs):
                        admitted.append(pid)
            demand = cbr_demand_mbps
            floor_f = 0.003
            if not is_cbr:
                tot_bms = sum(self.cc_state[pid].rate_b_ms for pid in admitted if pid in self.cc_state)
                demand = max(0.5, tot_bms * 8.0 / 1000.0)
                floor_f = 0.01
            self._solve_waterfill(admitted, now_ms, demand, floor_f, profile, bw_ref_ws, has_diff_ws)
            self._step_lockin(admitted, now_ms)
            return probes

        non_expired: List[int] = []
        healthy: List[int] = []
        draining: Set[int] = set()
        for pid in cands:
            pi = self.path_catalog[pid]
            if now_ms >= pi.expiry_ms:
                continue
            if (pi.expiry_ms - now_ms) <= self.cfg.expiry_drain_ms:
                draining.add(pid)
            non_expired.append(pid)
            if not self.graph.is_path_quarantined(pi, now_ms):
                healthy.append(pid)
        if not healthy:
            if not non_expired:
                self.weights.clear()
                return probes
            best_p = non_expired[0]
            best_exp = self.graph.path_quarantine_expiry(self.path_catalog[best_p], now_ms)
            for p_ne in non_expired[1:]:
                ex = self.graph.path_quarantine_expiry(self.path_catalog[p_ne], now_ms)
                if ex < best_exp:
                    best_exp = ex
                    best_p = p_ne
            healthy.append(best_p)

        bw_ref = self.graph.reference_bw_mbps(now_ms, healthy)
        has_diff = self.graph.has_bw_differentiation(now_ms, healthy)

        scored: Dict[int, PotentialResult] = {}
        needs_curate = curate_due
        if not needs_curate:
            for wp in self.working_set:
                if wp in draining:
                    needs_curate = True
                    break
        if needs_curate:
            k_eff_chk = min(self.cfg.k_max, profile.max_k_cap)
            non_drain_cnt = 0
            any_ver_nd = False
            for pid in healthy:
                if pid not in draining:
                    non_drain_cnt += 1
                    ps = self.graph.path_stats.get(pid)
                    if ps is not None and ps.verified:
                        any_ver_nd = True
            skip_unver = any_ver_nd and (non_drain_cnt > k_eff_chk)
            for pid in healthy:
                if skip_unver:
                    ps = self.graph.path_stats.get(pid)
                    if ps is None or not ps.verified:
                        continue
                pi = self.path_catalog[pid]
                scored[pid] = self.graph.predict_potential(pi, now_ms, profile, self.prior_d0(pi), bw_ref, has_diff)
            self.working_set = self._curate(healthy, draining, now_ms, scored, profile, bw_ref, has_diff)
            self.anchor_id = self.working_set[0] if self.working_set else -1
            self.last_curate_ms = now_ms

        anc = self.working_set[0]
        admitted = [anc]
        if profile.name == "interactive":
            ps_a = self.graph.path_stats.get(anc)
            if ps_a is not None and ps_a.verified and (ps_a.q_stand_ms > 15.0 or ps_a.loss_ewma > 0.01):
                for pid in self.working_set[1:]:
                    lat_exp = self.graph.latent_pairs.get(make_pair_key(anc, pid))
                    if lat_exp is not None and now_ms < lat_exp:
                        continue
                    if self.passes_rwnd_gate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs):
                        admitted.append(pid)
                        break
        else:
            for pid in self.working_set[1:]:
                ps_p = self.graph.path_stats.get(pid)
                if not is_cbr and rwnd_pkts > 0 and (ps_p is None or not ps_p.verified):
                    if ps_p is None or (now_ms - ps_p.last_probe_ms) >= 500.0:
                        pe_n = self.graph.get_path(pid, self.prior_d0(self.path_catalog[pid]))
                        pe_n.last_probe_ms = now_ms
                        probes.append(ProbeOrder(pid, self.cfg.allow_peer_coop, 512))
                        self.graph.shadow_probes_sent += 1
                    continue
                if self.passes_rwnd_gate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs):
                    admitted.append(pid)

        demand = cbr_demand_mbps
        floor_f = 0.003
        if not is_cbr:
            tot_bms = sum(self.cc_state[pid].rate_b_ms for pid in admitted if pid in self.cc_state)
            demand = max(0.5, tot_bms * 8.0 / 1000.0)
            floor_f = 0.01
        self._solve_waterfill(admitted, now_ms, demand, floor_f, profile, bw_ref, has_diff)

        dst_as = self.path_catalog[anc].dst_as
        self._maybe_probe(
            healthy, draining, admitted, now_ms, scored, profile, dst_as,
            sent_pkts * pkt_bytes, shadow_bytes_sent, bw_ref, has_diff, probes,
        )
        self._step_lockin(admitted, now_ms)
        return probes

    def get_pacing_mod_factor(self, pid: int, now_ms: float) -> float:
        if not self.graph.has_active_lockin or self.graph.active_lockin is None:
            return 1.0
        ep = self.graph.active_lockin
        if now_ms < ep.start_ms or now_ms >= ep.end_ms:
            return 1.0
        code = ep.codes.get(pid)
        if code is None:
            return 1.0
        idx = min(ep.L - 1, int((now_ms - ep.start_ms) / ep.chip_ms))
        return 1.0 + ep.eps * code[idx]

    def get_cbr_rate_scale(self, now_ms: float, is_cbr: bool, has_deadline: bool) -> float:
        if not is_cbr or not self.weights:
            return 1.0
        profile = self.resolve_profile(True, has_deadline, 0, 0, 1400)
        if not profile.circuit_breaker:
            return 1.0
        w_sum = 0.0
        l_sum = 0.0
        for pid, w in self.weights.items():
            ps = self.graph.path_stats.get(pid)
            if ps is not None and w > 0.0:
                w_sum += w
                l_sum += w * max(ps.loss_ewma, ps.round_loss_ewma)
        if w_sum <= 0.0:
            return self.cb_scale
        agg_loss = l_sum / w_sum
        if agg_loss > 0.05:
            if self.cb_overload_since_ms < 0.0:
                self.cb_overload_since_ms = now_ms
            elif (now_ms - self.cb_overload_since_ms) >= 500.0 and (now_ms - self.cb_last_step_ms) >= 500.0:
                self.cb_scale = max(0.25, self.cb_scale * 0.80)
                self.cb_last_step_ms = now_ms
        else:
            self.cb_overload_since_ms = -1.0
            if self.cb_scale < 1.0 and agg_loss < 0.01 and (now_ms - self.cb_last_step_ms) >= 1000.0:
                self.cb_scale = min(1.0, self.cb_scale * 1.08)
                self.cb_last_step_ms = now_ms
        return self.cb_scale

    def choose_clean_return_path(self, fwd_pid: int, now_ms: float) -> int:
        if not self.cfg.allow_rx_ts or not self.cfg.allow_peer_coop:
            return fwd_pid
        ps_f = self.graph.path_stats.get(fwd_pid)
        if ps_f is None or not ps_f.verified:
            return fwd_pid
        min_r = ps_f.min_rtt_win.value() if ps_f.min_rtt_win.has_val else ps_f.srtt_ms
        rev_th = max(10.0, 0.28 * min_r)
        rb_exp = self.graph.rev_bad_until.get(fwd_pid)
        in_hold = rb_exp is not None and now_ms < rb_exp
        if not in_hold:
            if rb_exp is not None:
                ps_f.rev_q_ms *= 0.25
                del self.graph.rev_bad_until[fwd_pid]
            if ps_f.rev_q_ms < rev_th:
                return fwd_pid
            self.graph.rev_bad_until[fwd_pid] = now_ms + 15000.0
        dst_as = self.path_catalog[fwd_pid].dst_as
        best_alt = fwd_pid
        best_sc = INF
        for p, ps in self.graph.path_stats.items():
            if p == fwd_pid or not ps.verified:
                continue
            ci = self.path_catalog.get(p)
            if ci is None or ci.dst_as != dst_as:
                continue
            if self.graph.is_path_quarantined(ci, now_ms):
                continue
            sc = ps.srtt_ms + 3.0 * ps.rev_q_ms
            if sc < best_sc or (sc == best_sc and p < best_alt):
                best_sc = sc
                best_alt = p
        return best_alt

    def ensure_cc_state(self, pid: int, sf: SubflowRuntime, rwnd_pkts: int, all_sfs: Dict[int, SubflowRuntime]) -> SubflowCcState:
        ce = self.cc_state.get(pid)
        if ce is not None:
            return ce
        ce = SubflowCcState()
        ce.init(sf.min_rtt_ms, sf.pkt_bytes, self.cfg.l4s_capable)
        ps = self.graph.path_stats.get(pid)
        if (
            ps is not None
            and ps.verified
            and ps.bw_measured
            and ps.q_stand_ms < max(3.5, 1.5 * ps.jitter_ms)
            and ps.loss_ewma < 0.005
        ):
            disj_ok = True
            cand_ue = self.path_catalog[pid].undir_edges
            for opid, osf in all_sfs.items():
                if opid == pid or osf.inflight <= 4:
                    continue
                if _has_intersection_sorted(cand_ue, self.path_catalog[opid].undir_edges):
                    disj_ok = False
                    break
            if disj_ok:
                min_r = ps.min_rtt_win.value() if ps.min_rtt_win.has_val else sf.min_rtt_ms
                bdp_p = (ps.bw_mbps * 125.0 * max(4.0, min_r)) / max(sf.pkt_bytes, 1)
                rw_lim = (0.25 * rwnd_pkts) if rwnd_pkts > 0 else 64.0
                iw = max(10.0, min(64.0, 0.35 * bdp_p, rw_lim))
                ce.cwnd = iw
                ce.w_max = iw
                ce.rate_b_ms = max((2.0 * sf.pkt_bytes) / max(4.0, min_r), (iw * sf.pkt_bytes) / max(4.0, min_r))
        self.cc_state[pid] = ce
        return ce

    def on_ack(
        self,
        pid: int,
        now_ms: float,
        rtt_ms: float,
        rel_owd_ms: float,
        ecn_marked: bool,
        pkt_bytes: int,
        pair_bw_mbps: float,
        tx_time_ms: float,
        is_shadow: bool,
        is_cbr: bool,
        has_deadline: bool,
        rwnd_pkts: int,
        sent_pkts: int,
        rem_pkts: int,
        sf: SubflowRuntime,
        all_sfs: Dict[int, SubflowRuntime],
        acked_pkts: int = 1,
    ) -> None:
        pi = self.path_catalog[pid]
        pe = self.graph.observe(
            pi, now_ms, False, rtt_ms, rel_owd_ms, ecn_marked, pkt_bytes,
            pair_bw_mbps, tx_time_ms, is_shadow, self.prior_d0(pi), acked_pkts,
        )
        if is_shadow:
            bw_ref = self.graph.reference_bw_mbps(now_ms)
            has_diff = self.graph.has_bw_differentiation(now_ms)
            in_ws = pid in self.working_set
            if in_ws or len(self.working_set) < min(self.cfg.k_max, 2):
                self.last_curate_ms = -1e9
            elif has_diff and self.cfg.allow_peer_coop and pair_bw_mbps > 0.0 and bw_ref > 0.01 and pair_bw_mbps >= 0.55 * bw_ref:
                hi_ws = sum(
                    1
                    for wp in self.working_set
                    if wp in self.graph.path_stats
                    and self.graph.path_stats[wp].bw_measured
                    and self.graph.path_stats[wp].bw_mbps >= 0.45 * bw_ref
                )
                if hi_ws < min(self.cfg.k_max, 2):
                    self.last_curate_ms = -1e9
            return
        if is_cbr:
            return

        ce = self.ensure_cc_state(pid, sf, rwnd_pkts, all_sfs)
        if acked_pkts > 1:
            ce.bbr_round_acked += acked_pkts - 1
        profile = self.resolve_profile(False, has_deadline, rem_pkts, sent_pkts, pkt_bytes)

        if len(self.weights) >= 2 and (now_ms - self.graph.last_lockin_step_ms) >= 30.0 and self.cfg.cc_engine != CcEngineType.MPQUIC_OLIA:
            self.graph.last_lockin_step_ms = now_ms
            act = sorted(self.weights.keys())
            self._step_lockin(act, now_ms)

        n_c = self.n_coupled(pid, now_ms)
        rw_cap = float(rwnd_pkts) if rwnd_pkts > 0 else float(sf.max_cwnd)
        ecn_now = pe.last_ack_ecn

        if profile.ledbat_slowdown:
            apply_ledbat_ack(ce, sf, pe, now_ms, pkt_bytes, n_c, rw_cap, profile)
            return

        if self.cfg.cc_engine == CcEngineType.P1_MPBBRv3Q:
            MPBBRv3QEngine.on_ack(ce, sf, pe, now_ms, pkt_bytes, ecn_now, n_c, rw_cap, profile, self.cfg.coex_profile)
        else:
            grp = [pid]
            rtts: Dict[int, float] = {}
            for q in self.weights:
                osf = all_sfs.get(q)
                rtts[q] = osf.srtt_ms if osf is not None else sf.srtt_ms
                if q == pid:
                    continue
                if self.cfg.cc_engine == CcEngineType.MPQUIC_OLIA:
                    grp.append(q)
                else:
                    lat_exp = self.graph.latent_pairs.get(make_pair_key(pid, q))
                    if lat_exp is not None and now_ms < lat_exp:
                        grp.append(q)
            grp.sort()
            OliaEngine.on_ack(pid, ce, sf, grp, self.cc_state, rtts, now_ms, pkt_bytes, ecn_now, rw_cap)

        if profile.media_smooth_alpha > 0.0:
            if now_ms < ce.bbr_ny_hold_until_ms:
                ce.media_cwnd_cap = INF
            else:
                base_r = pe.min_rtt_win.value() if pe.min_rtt_win.has_val else sf.min_rtt_ms
                bw_m = max(0.5, pe.bw_mbps) if pe.bw_measured else 10.0
                bdp_m = max(16.0, (bw_m * 125.0 * base_r) / max(pkt_bytes, 1))
                floor_m = max(20.0, 0.75 * bdp_m)
                m_target = profile.yield_target_ms
                q_rising_or_ecn = (pe.q_ewma_ms > pe.q_stand_ms + 2.0) or ecn_now
                if pe.q_stand_ms >= m_target and q_rising_or_ecn and (now_ms - ce.last_media_red_ms) >= max(10.0, sf.srtt_ms):
                    fac = 1.0 - profile.media_smooth_alpha
                    cur_cap = min(ce.cwnd, ce.media_cwnd_cap)
                    ce.media_cwnd_cap = max(floor_m, cur_cap * fac)
                    ce.cwnd = min(ce.cwnd, ce.media_cwnd_cap)
                    ce.last_media_red_ms = now_ms
                elif pe.q_stand_ms < m_target and math.isfinite(ce.media_cwnd_cap):
                    ce.media_cwnd_cap = min(rw_cap, ce.media_cwnd_cap + 1.0 / max(ce.media_cwnd_cap, 4.0))
                    if ce.media_cwnd_cap >= 1.5 * bdp_m:
                        ce.media_cwnd_cap = INF
                if math.isfinite(ce.media_cwnd_cap):
                    ce.cwnd = min(ce.cwnd, ce.media_cwnd_cap)
                    ce.rate_b_ms = min(
                        ce.rate_b_ms,
                        max((2.0 * pkt_bytes) / max(4.0, sf.srtt_ms), (ce.media_cwnd_cap * pkt_bytes) / max(4.0, sf.srtt_ms)),
                    )

    def on_loss(
        self,
        pid: int,
        now_ms: float,
        tx_time_ms: float,
        pkt_bytes: int,
        is_cbr: bool,
        has_deadline: bool,
        sent_pkts: int,
        rem_pkts: int,
    ) -> None:
        pi = self.path_catalog[pid]
        pe = self.graph.observe(pi, now_ms, True, -1.0, math.nan, False, pkt_bytes, -1.0, tx_time_ms, False, self.prior_d0(pi))
        if is_cbr:
            return
        ce = self.cc_state.get(pid)
        if ce is None:
            return
        profile = self.resolve_profile(False, has_deadline, rem_pkts, sent_pkts, pkt_bytes)
        if profile.ledbat_slowdown:
            apply_ledbat_loss(ce, pe, now_ms, tx_time_ms, pkt_bytes)
            return
        n_c = self.n_coupled(pid, now_ms)
        if self.cfg.cc_engine == CcEngineType.P1_MPBBRv3Q:
            MPBBRv3QEngine.on_loss(ce, pe, now_ms, tx_time_ms, pkt_bytes, n_c, self.cfg.coex_profile)
        else:
            OliaEngine.on_loss(ce, pe.srtt_ms, now_ms, tx_time_ms, pkt_bytes)

    def on_scmp_interface_down(self, ue: ScionEdge, now_ms: float) -> None:
        if not self.cfg.enable_scmp:
            return
        self.graph.quarantine_edge(ue, now_ms)
        self.last_curate_ms = -1e9

    def on_path_silence(self, pid: int, now_ms: float, pkt_bytes: int) -> bool:
        if self.n_cands <= 1:
            ce = self.cc_state.get(pid)
            if ce is not None:
                ce.cwnd = max(4.0, 0.5 * ce.cwnd)
                ce.ssthresh = ce.cwnd
                ps = self.graph.path_stats.get(pid)
                rtt = max(4.0, ps.srtt_ms) if ps is not None else 40.0
                ce.rate_b_ms = max((2.0 * pkt_bytes) / rtt, (ce.cwnd * pkt_bytes) / rtt)
            return False
        pi = self.path_catalog[pid]
        suspects: List[ScionEdge] = []
        for de in pi.dir_edges:
            if (now_ms - self.graph.get_edge(de).last_acked_ms) >= 50.0:
                suspects.append(undirected_edge(de))
        to_q = suspects if suspects else pi.undir_edges
        for ue in to_q:
            self.graph.quarantine_edge(ue, now_ms)
        self.last_curate_ms = -1e9
        return True

    def on_shadow_probe_timeout(self, pid: int) -> None:
        pe = self.graph.get_path(pid, self.prior_d0(self.path_catalog[pid]))
        pe.failed_probes += 1

    def n_coupled(self, pid: int, now_ms: float) -> int:
        if self.cfg.cc_engine == CcEngineType.MPQUIC_OLIA:
            return max(1, len(self.weights))
        n = 1
        for q in self.weights:
            if q == pid:
                continue
            lat_exp = self.graph.latent_pairs.get(make_pair_key(pid, q))
            if lat_exp is not None and now_ms < lat_exp:
                n += 1
        return n

    def _get_stratified(self) -> List[int]:
        if self.stratified_valid:
            return self.stratified_ids
        self.stratified_ids.clear()
        if len(self.all_candidate_ids) <= self.cfg.candidate_cap:
            self.stratified_ids = list(self.all_candidate_ids)
            self.stratified_valid = True
            return self.stratified_ids
        by_in: Dict[ScionEdge, Dict[ScionEdge, List[int]]] = {}
        for pid in self.all_candidate_ids:
            de = self.path_catalog[pid].dir_edges
            ein = de[0] if de else ScionEdge()
            eout = de[-1] if de else ScionEdge()
            by_in.setdefault(ein, {}).setdefault(eout, []).append(pid)
        in_streams: List[List[int]] = []
        for ein in sorted(by_in.keys()):
            out_map = by_in[ein]
            out_b: List[List[int]] = []
            for eout in sorted(out_map.keys()):
                v = sorted(out_map[eout], key=lambda p: (len(self.path_catalog[p].dir_edges), p))
                out_b.append(v)
            st: List[int] = []
            idx = 0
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
        idx = 0
        while len(self.stratified_ids) < self.cfg.candidate_cap:
            added = False
            for st in in_streams:
                if idx < len(st):
                    self.stratified_ids.append(st[idx])
                    added = True
                    if len(self.stratified_ids) >= self.cfg.candidate_cap:
                        break
            if not added:
                break
            idx += 1
        self.stratified_valid = True
        return self.stratified_ids

    def passes_rwnd_gate(
        self, pb: int, anc: int, is_cbr: bool, rwnd_pkts: int, pkt_b: int, sfs: Dict[int, SubflowRuntime]
    ) -> bool:
        if is_cbr or rwnd_pkts == 0:
            return True
        ps_b = self.graph.path_stats.get(pb)
        if ps_b is None or not ps_b.verified:
            return False
        ps_a = self.graph.path_stats.get(anc)
        sfa = sfs.get(anc)
        cea = self.cc_state.get(anc)

        tau_a = ps_a.min_rtt_win.value() if (ps_a is not None and ps_a.min_rtt_win.has_val) else (2.0 * self.prior_d0(self.path_catalog[anc]))
        tau_b = ps_b.min_rtt_win.value() if ps_b.min_rtt_win.has_val else (2.0 * self.prior_d0(self.path_catalog[pb]))
        bw_a = 0.0
        if ps_a is not None and ps_a.bw_measured:
            bw_a = max(bw_a, ps_a.bw_mbps)
        if sfa is not None and sfa.total_acked >= 8:
            bw_a = max(bw_a, sfa.delivery_rate_b_ms * 8.0 / 1000.0)
        r_a_pkts_ms = 10.0 / max(4.0, tau_a)
        if bw_a > 0.01:
            r_a_pkts_ms = (bw_a * 125.0) / max(pkt_b, 1)
        elif cea is not None:
            r_a_pkts_ms = max(0.05, cea.cwnd / max(4.0, tau_a))

        if tau_b > tau_a + 15.0:
            return (r_a_pkts_ms * tau_b) <= 0.80 * float(rwnd_pkts)
        anc_uncong = (ps_a is None) or (ps_a.q_stand_ms < 15.0 and ps_a.loss_ewma < 0.015)
        anc_sat = cea is not None and cea.cwnd >= 0.70 * rwnd_pkts
        if bw_a > 0.01 and (r_a_pkts_ms * tau_a) > 1.20 * rwnd_pkts and (anc_uncong or anc_sat):
            bw_b = ps_b.bw_mbps if ps_b.bw_measured else 0.0
            if not (tau_b < 0.85 * tau_a and bw_b >= 0.70 * bw_a):
                return False
        return True

    def _curate(
        self,
        healthy: List[int],
        draining: Set[int],
        now_ms: float,
        scored: Dict[int, PotentialResult],
        profile: TrafficProfile,
        bw_ref: float,
        has_diff: bool,
    ) -> List[int]:
        k_eff = min(self.cfg.k_max, profile.max_k_cap)
        pool = [p for p in healthy if p not in draining]
        if not pool:
            pool = list(healthy)

        def safe_pot(p: int) -> float:
            sr = scored.get(p)
            if sr is not None:
                return sr.pot
            pi = self.path_catalog[p]
            return self.graph.predict_potential(pi, now_ms, profile, self.prior_d0(pi), bw_ref, has_diff).pot

        def safe_lcb(p: int) -> float:
            sr = scored.get(p)
            if sr is not None:
                return sr.lcb
            pi = self.path_catalog[p]
            return self.graph.predict_potential(pi, now_ms, profile, self.prior_d0(pi), bw_ref, has_diff).lcb

        if len(healthy) == len(self.all_candidate_ids):
            self.e_bridge = set(self.cached_e_bridge)
        else:
            eb = set(self.path_catalog[healthy[0]].undir_edges)
            for hp in healthy[1:]:
                if not eb:
                    break
                eb &= set(self.path_catalog[hp].undir_edges)
            self.e_bridge = eb

        if len(pool) <= k_eff:
            pool.sort(key=lambda p: (safe_pot(p), p))
            return pool

        prev_ws = set(self.working_set)
        verified = [p for p in pool if p in self.graph.path_stats and self.graph.path_stats[p].verified]
        score_pool = verified if verified else pool
        best_pot = 1e18
        for p in score_pool:
            sr = scored.get(p)
            if sr is not None and sr.pot < best_pot:
                best_pot = sr.pot
        if best_pot > 1e17:
            best_pot = 25.0
        hyst = max(18.0, 0.45 * best_pot)

        def eff_pot(p: int) -> float:
            sr = scored.get(p)
            pot = sr.pot if sr is not None else 1e6
            if p in prev_ws:
                ps = self.graph.path_stats.get(p)
                if ps is not None and ps.loss_ewma < 0.06 and self.graph.sbl_fraction(self.path_catalog[p], now_ms) == 0.0:
                    cap_ok = (not has_diff) or (ps.bw_measured and ps.bw_mbps >= 0.45 * bw_ref)
                    if cap_ok:
                        q_disc = 3.0 * min(20.0, ps.q_ewma_ms)
                        return max(1.0, pot - q_disc - hyst)
            return pot

        cand_m: List[int] = []
        if verified:
            verified.sort(key=lambda p: (eff_pot(p), p))
            if has_diff and bw_ref > 0.01 and profile.w_delay < 2.8:
                hi_v = [p for p in verified if self.graph.path_stats[p].bw_measured and self.graph.path_stats[p].bw_mbps >= 0.45 * bw_ref]
                lo_v = [p for p in verified if not (self.graph.path_stats[p].bw_measured and self.graph.path_stats[p].bw_mbps >= 0.45 * bw_ref)]
                for p in hi_v:
                    if len(cand_m) < 16:
                        cand_m.append(p)
                for p in lo_v:
                    if len(cand_m) < 16:
                        cand_m.append(p)
            else:
                cand_m = verified[:16]
        else:
            tmp = sorted(pool, key=lambda p: (safe_lcb(p), p))
            cand_m = tmp[:16]

        anc = cand_m[0]
        if self.anchor_id >= 0 and self.anchor_id != anc and self.anchor_id in cand_m:
            pso = self.graph.path_stats.get(self.anchor_id)
            psn = self.graph.path_stats.get(anc)
            if pso is not None and pso.loss_ewma < 0.06 and self.graph.sbl_fraction(self.path_catalog[self.anchor_id], now_ms) == 0.0:
                if eff_pot(self.anchor_id) <= eff_pot(anc) + max(12.0, 0.15 * best_pot):
                    new_much_faster = (
                        psn is not None
                        and psn.bw_measured
                        and pso.bw_measured
                        and psn.bw_mbps >= 1.8 * pso.bw_mbps
                    )
                    if not new_much_faster:
                        anc = self.anchor_id

        ep_map: Dict[int, float] = {}
        min_ep = 1e18
        for p in cand_m:
            v = eff_pot(p)
            ep_map[p] = v
            if v < min_ep:
                min_ep = v
        min_ep = max(1.0, min_ep)

        feats: Dict[int, Dict[Tuple[int, int], float]] = {}
        for p in cand_m:
            pi = self.path_catalog[p]
            rel_d = max(0.0, (ep_map[p] - min_ep) / min_ep)
            phi = 1.0 / (1.0 + 1.2 * rel_d + 4.0 * self.graph.sbl_fraction(pi, now_ms))
            fv: Dict[Tuple[int, int], float] = {}
            sq = 0.0
            for ue in pi.undir_edges:
                if ue in self.e_bridge:
                    continue
                fv[(0, edge_key64(ue))] = 1.0
                sq += 1.0
            for a in pi.ases:
                fv[(1, a)] = 0.5
                sq += 0.25
            fv[(2, p)] = 0.25
            sq += 0.0625
            nrm = max(1e-9, math.sqrt(sq))
            for k_f in fv:
                fv[k_f] = phi * fv[k_f] / nrm
            feats[p] = dict(sorted(fv.items()))

        def dot(pa: int, pb: int) -> float:
            fa = feats[pa]
            fb = feats[pb]
            s = 0.0
            for k_f, v_a in fa.items():
                v_b = fb.get(k_f)
                if v_b is not None:
                    s += v_a * v_b
            return s

        def logdet(sub: List[int]) -> float:
            m = len(sub)
            G = [[0.0] * m for _ in range(m)]
            for i in range(m):
                for j in range(i, m):
                    v = dot(sub[i], sub[j]) + (0.15 if i == j else 0.0)
                    G[i][j] = v
                    G[j][i] = v
            return cholesky_logdet(G)

        def is_hi(p: int) -> bool:
            ps = self.graph.path_stats.get(p)
            return has_diff and ps is not None and ps.bw_measured and ps.bw_mbps >= 0.45 * bw_ref

        selected = [anc]
        used_nonb: Set[ScionEdge] = {ue for ue in self.path_catalog[anc].undir_edges if ue not in self.e_bridge}
        hi_count = 1 if is_hi(anc) else 0

        while len(selected) < k_eff:
            rem = [p for p in cand_m if p not in selected]
            if not rem:
                break
            if has_diff and hi_count >= 2:
                hi_rem = []
                sec_rem = []
                for p in rem:
                    if is_hi(p):
                        hi_rem.append(p)
                    else:
                        ps = self.graph.path_stats.get(p)
                        if ps is not None and ps.bw_measured and ps.bw_mbps >= 0.25 * bw_ref:
                            sec_rem.append(p)
                rem = hi_rem if hi_rem else sec_rem
                if not rem:
                    break
            elif has_diff and hi_count >= 1:
                hi_r = [p for p in rem if is_hi(p)]
                if hi_r:
                    rem = hi_r

            if has_diff and hi_count >= 2:
                eval_cands = [
                    p
                    for p in rem
                    if not any((ue not in self.e_bridge and ue in used_nonb) for ue in self.path_catalog[p].undir_edges)
                ]
                if not eval_cands:
                    break
            else:
                eval_cands = rem

            base_ld = logdet(selected)
            best_p = -1
            best_gain = -1e18
            for p in eval_cands:
                g = logdet(selected + [p]) - base_ld
                if g > best_gain:
                    best_gain = g
                    best_p = p
            if best_p < 0:
                break
            selected.append(best_p)
            for ue in self.path_catalog[best_p].undir_edges:
                if ue not in self.e_bridge:
                    used_nonb.add(ue)
            if is_hi(best_p):
                hi_count += 1
        return selected

    def _maybe_probe(
        self,
        healthy: List[int],
        draining: Set[int],
        active: List[int],
        now_ms: float,
        scored: Dict[int, PotentialResult],
        profile: TrafficProfile,
        dst_as: int,
        data_bytes_sent: int,
        shadow_bytes_sent: int,
        bw_ref: float,
        bw_diff: bool,
        out_probes: List[ProbeOrder],
    ) -> None:
        if len(healthy) <= 1 or (now_ms - self.graph.last_shadow_probe_ms) < 60.0:
            return
        act_set = set(active)
        explore = [p for p in healthy if p not in draining and p not in act_set]
        if not explore:
            return

        hi_thresh = (0.55 * bw_ref) if (bw_ref > 0.01 and bw_diff) else 0.0
        elim_thresh = (0.40 * bw_ref) if (bw_ref > 0.01 and bw_diff) else 0.0
        dst_sent = self.graph.dst_shadow_probes_sent.get(dst_as, 0)

        unseen_edges: Set[ScionEdge] = set()
        for e in self.cached_all_edges:
            eb = self.graph.edge_beliefs.get(e)
            if eb is None or (eb.probe_cnt == 0 and eb.obs < 0.5):
                unseen_edges.add(e)
        unseen_frac = float(len(unseen_edges)) / max(1, len(self.cached_all_edges))

        hi_edges: Set[ScionEdge] = set()
        hi_disj = 0
        if hi_thresh > 0.0:
            for ap in active:
                ps = self.graph.path_stats.get(ap)
                if ps is not None and ps.bw_measured and ps.bw_mbps >= hi_thresh:
                    ov = any((ue not in self.e_bridge and ue in hi_edges) for ue in self.path_catalog[ap].undir_edges)
                    if not ov:
                        hi_disj += 1
                        for ue in self.path_catalog[ap].undir_edges:
                            if ue not in self.e_bridge:
                                hi_edges.add(ue)

        edge_cap = min(96, max(28, len(self.cached_all_edges)))
        any_unseen_small = (len(explore) <= 4) and any(p not in self.graph.path_stats for p in explore)
        need_more = (
            ((not bw_diff) and len(explore) >= 6 and dst_sent < edge_cap)
            or (unseen_frac > 0.10 and dst_sent < max(24, edge_cap))
            or (bw_diff and hi_disj < min(self.cfg.k_max, profile.max_k_cap, 2))
            or any_unseen_small
        )
        interval = 60.0 if (need_more and dst_sent < 96) else 250.0
        if (now_ms - self.graph.last_shadow_probe_ms) < interval:
            return

        if hi_thresh > 0.0 and not need_more and hi_disj >= min(self.cfg.k_max, profile.max_k_cap, 2):
            self.graph.last_shadow_probe_ms = now_ms
            self.graph.next_probe_allowed_ms = now_ms + 1200.0
            return
        if dst_sent >= 96 and not need_more:
            self.graph.last_shadow_probe_ms = now_ms
            self.graph.next_probe_allowed_ms = now_ms + 1200.0
            return
        self.graph.next_probe_allowed_ms = now_ms + interval

        use_pair = self.cfg.allow_peer_coop and (profile.name in ("bulk", "scavenger", "constant_rate")) and (len(healthy) > 2)
        pair_sz = 512
        bytes_each = (2 * pair_sz) if use_pair else 64
        budget_frac = 0.005 if len(healthy) <= 5 else 0.012
        cold_cap = min(len(explore) * 2, max(56, min(96, len(self.cached_all_edges))))
        if dst_sent >= cold_cap:
            db = max(1, data_bytes_sent)
            if float(shadow_bytes_sent + bytes_each) > budget_frac * db:
                use_pair = False
                bytes_each = 64
                if float(shadow_bytes_sent + bytes_each) > budget_frac * db:
                    return

        e_hi: Set[ScionEdge] = set()
        if hi_thresh > 0.0:
            for e, eb in self.graph.edge_beliefs.items():
                if (now_ms - eb.bw_lower_ts) < 10000.0 and eb.bw_lower >= hi_thresh:
                    e_hi.add(e)
        e_nar: Set[ScionEdge] = set()
        if elim_thresh > 0.0:
            for e, (ubw, uts) in self.graph.edge_upper_bw.items():
                if (now_ms - uts) < 10000.0 and ubw < elim_thresh:
                    e_nar.add(e)

        burst = 5 if (need_more and len(explore) >= 6 and dst_sent < 85) else 1
        elig: List[List[object]] = []  # [pid, is_disj, cached_lcb, cached_pot, ps]
        for p in explore:
            ps = self.graph.path_stats.get(p)
            if ps is not None and (now_ms - ps.last_probe_ms) < 2000.0:
                continue
            pi = self.path_catalog[p]
            if not pi.dir_edges:
                continue
            if e_nar and any(de in e_nar for de in pi.dir_edges):
                continue
            any_nonb = False
            ov_hi = False
            for ue in pi.undir_edges:
                if ue in self.e_bridge:
                    continue
                any_nonb = True
                if ue in hi_edges:
                    ov_hi = True
                    break
            sr = scored.get(p)
            if sr is not None:
                lcb_v, pot_v = sr.lcb, sr.pot
            elif ps is not None:
                est_d = ps.d0_ms + ps.q_ewma_ms
                lcb_v = pot_v = est_d
            else:
                pd0 = self.prior_d0(pi)
                lcb_v = pot_v = pd0
            elig.append([p, any_nonb and (not ov_hi), lcb_v, pot_v, ps])

        tested_tick: Set[ScionEdge] = set()
        sent = 0
        for _ in range(burst):
            best_p = -1
            best_sc = -1e18
            for ec in elig:
                p = int(ec[0])  # type: ignore[arg-type]
                ps = ec[4]  # type: ignore[assignment]
                if ps is not None and (now_ms - ps.last_probe_ms) < 2000.0:
                    continue
                pi = self.path_catalog[p]
                is_disj = bool(ec[1])
                cached_lcb = float(ec[2])  # type: ignore[arg-type]
                cached_pot = float(ec[3])  # type: ignore[arg-type]

                unk: List[ScionEdge] = []
                fresh: List[ScionEdge] = []
                for de in pi.dir_edges:
                    if de not in e_hi:
                        unk.append(de)
                        if de not in tested_tick:
                            eb = self.graph.edge_beliefs.get(de)
                            if eb is None or (now_ms - eb.last_probe_ms) >= 250.0:
                                fresh.append(de)

                sc = -1e18
                if e_hi:
                    if not unk and is_disj:
                        unver = 900.0 if (ps is None or not ps.bw_measured) else 100.0
                        sc = 25000.0 + unver - 0.2 * cached_pot
                    elif unk and need_more and fresh:
                        disj_unk = sum(1 for e in fresh if undirected_edge(e) not in hi_edges)
                        if disj_unk == 0:
                            continue
                        disj_ends = 0
                        for end_e in (pi.dir_edges[0], pi.dir_edges[-1]):
                            eb = self.graph.edge_beliefs.get(end_e)
                            if (
                                end_e in fresh
                                and undirected_edge(end_e) not in hi_edges
                                and (eb is None or eb.probe_cnt == 0)
                            ):
                                disj_ends += 1
                        nar_risk = sum(self.graph.edge_narrow_prob.get(e, 0.0) for e in unk)
                        sum_pc = sum(
                            self.graph.edge_beliefs[e].probe_cnt for e in fresh if e in self.graph.edge_beliefs
                        )
                        avg_pc = float(sum_pc) / len(fresh)
                        sc = (
                            3000.0 / (len(unk) + 0.35)
                            + 450.0 * disj_unk
                            + 600.0 * disj_ends
                            - 700.0 * nar_risk
                            - 240.0 * avg_pc
                            + (700.0 if is_disj else 0.0)
                        )
                    else:
                        continue
                else:
                    unseen_now = 0
                    edge_nov = 0.0
                    for de in pi.dir_edges:
                        if de in unseen_edges and de not in tested_tick:
                            unseen_now += 1
                        eb = self.graph.edge_beliefs.get(de)
                        pc = eb.probe_cnt if eb is not None else 0
                        edge_nov += 30.0 / (pc + 1.0)
                    io_cnt = self.graph.io_probe_cnt.get((pi.dir_edges[0], pi.dir_edges[-1]), 0)
                    unver_b = 60.0 if (ps is None or not ps.verified) else 0.0
                    sc = (
                        220.0 * unseen_now
                        + edge_nov
                        + unver_b
                        - 90.0 * io_cnt
                        + (60.0 if is_disj else 0.0)
                        - 0.10 * cached_lcb
                    )
                if sc > best_sc:
                    best_sc = sc
                    best_p = p
            if best_p < 0:
                break
            pe = self.graph.get_path(best_p, self.prior_d0(self.path_catalog[best_p]))
            pe.last_probe_ms = now_ms
            for ec in elig:
                if ec[0] == best_p:
                    ec[4] = pe
                    break
            out_probes.append(ProbeOrder(best_p, use_pair, pair_sz))
            self.graph.shadow_probes_sent += 1
            self.graph.dst_shadow_probes_sent[dst_as] = self.graph.dst_shadow_probes_sent.get(dst_as, 0) + 1
            des = self.path_catalog[best_p].dir_edges
            if des:
                iok = (des[0], des[-1])
                self.graph.io_probe_cnt[iok] = self.graph.io_probe_cnt.get(iok, 0) + 1
            for e in des:
                ee = self.graph.get_edge(e)
                ee.last_probe_ms = now_ms
                ee.probe_cnt += 1
                unseen_edges.discard(e)
                if e not in e_hi:
                    tested_tick.add(e)
            sent += 1
        if sent == 0:
            self.graph.next_probe_allowed_ms = now_ms + 1200.0
        if sent > 0:
            self.graph.last_shadow_probe_ms = now_ms

    def _solve_waterfill(
        self,
        active: List[int],
        now_ms: float,
        demand_mbps: float,
        floor_frac: float,
        profile: TrafficProfile,
        bw_ref: float,
        has_diff: bool,
    ) -> None:
        k = len(active)
        if k == 0:
            self.weights.clear()
            return
        if k == 1:
            self.weights = {active[0]: 1.0}
            self.rates = {active[0]: demand_mbps}
            return
        pots: Dict[int, float] = {}
        min_pot = 1e18
        min_d0 = 1e18
        srtt_max = 10.0
        for p in active:
            pi = self.path_catalog[p]
            pot = self.graph.predict_potential(pi, now_ms, profile, self.prior_d0(pi), bw_ref, has_diff).pot
            ps = self.graph.path_stats.get(p)
            c_hat = max(0.05, ps.bw_mbps) if (ps is not None and ps.bw_measured) else max(1.0, demand_mbps / k)
            prev_r = self.rates.get(p, demand_mbps / k)
            util = prev_r / c_hat
            cbr_barrier = 0.0
            if (
                profile.name == "constant_rate"
                and ps is not None
                and ps.bw_measured
                and (ps.pair_bw_mbps > 0.0 or ps.q_ewma_ms > 0.4)
                and util > 0.78
            ):
                exc = util - 0.78
                cbr_barrier = 80.0 * (exc * exc) / 0.04
            pots[p] = pot + prev_r / c_hat + cbr_barrier
            d0 = ps.d0_ms if ps is not None else self.prior_d0(pi)
            if pots[p] < min_pot:
                min_pot = pots[p]
            if d0 < min_d0:
                min_d0 = d0
            sr = ps.srtt_ms if ps is not None else (2.0 * d0)
            if sr > srtt_max:
                srtt_max = sr

        x_old: Dict[int, float] = {}
        s_old = 0.0
        for p in active:
            v = self.weights.get(p, 1.0 / k)
            x_old[p] = v
            s_old += v
        if s_old <= 0.0:
            s_old = 1.0
        for p in active:
            x_old[p] /= s_old

        dt_ms = max(10.0, now_ms - self.last_wf_ms) if self.last_wf_ms > -1e8 else 200.0
        eta = self.cfg.kappa * min(1.0, dt_ms / max(srtt_max, 10.0))
        d_sc = max(15.0, min_d0)

        y: Dict[int, float] = {}
        sy = 0.0
        for p in active:
            arg = max(-4.0, min(4.0, eta * (pots[p] - min_pot) / d_sc))
            v = x_old[p] * math.exp(-arg)
            y[p] = v
            sy += v
        if sy <= 0.0:
            sy = 1.0
        tv = 0.0
        for p in active:
            y[p] /= sy
            tv += 0.5 * abs(y[p] - x_old[p])
        gam = min(1.0, self.cfg.b_slew / tv) if tv > 1e-12 else 1.0
        rem = max(0.0, 1.0 - float(k) * floor_frac)
        x: Dict[int, float] = {}
        sx = 0.0
        for p in active:
            v = rem * (x_old[p] + gam * (y[p] - x_old[p])) + floor_frac
            x[p] = v
            sx += v
        if sx <= 0.0:
            sx = 1.0
        self.weights.clear()
        self.rates.clear()
        for p in active:
            self.weights[p] = x[p] / sx
            self.rates[p] = demand_mbps * self.weights[p]
        self.last_wf_ms = now_ms

    def _step_lockin(self, active: List[int], now_ms: float) -> None:
        if not self.cfg.enable_lockin or len(active) < 2:
            return
        if self.graph.has_active_lockin and self.graph.active_lockin is not None:
            if now_ms >= self.graph.active_lockin.end_ms + self.graph.active_lockin.drain_ms:
                self._eval_lockin(now_ms)
            return
        if now_ms < self.graph.next_lockin_allowed_ms:
            return

        cong: List[int] = []
        for p in active:
            pe = self.graph.path_stats.get(p)
            if pe is None or not pe.verified:
                continue
            dec = math.exp(-max(0.0, now_ms - pe.last_ts) / 6000.0)
            tp = pkt_ser_ms(pe.bw_mbps if pe.bw_measured else 50.0, 1500)
            q_trig = max(3.0 * tp, 1.2 * pe.jitter_ms)
            if (
                pe.q_stand_ms * dec > q_trig
                or pe.loss_ewma * dec > 0.003
                or pe.ecn_ewma * dec > 0.01
                or (now_ms - pe.last_loss_ms) < 1200.0
            ):
                cong.append(p)
        if len(cong) < 2:
            return

        any_unclass = False
        any_ambig_prev = False
        for i in range(len(cong)):
            for j in range(i + 1, len(cong)):
                pk = make_pair_key(cong[i], cong[j])
                ce = self.graph.sbd_cache.get(pk)
                if ce is None or now_ms >= ce.expiry_ms:
                    any_unclass = True
                    if ce is not None and ce.status == 0:
                        any_ambig_prev = True
        if not any_unclass:
            return

        stage = 2 if (len(cong) >= 3 or any_ambig_prev) else 1
        L = 8 if stage == 1 else 16
        eps = 0.16 if stage == 1 else 0.18
        H = self.H8 if L == 8 else self.H16
        max_srtt = 20.0
        max_d0 = 10.0
        for p in cong:
            pe = self.graph.path_stats[p]
            if pe.srtt_ms > max_srtt:
                max_srtt = pe.srtt_ms
            if pe.d0_ms > max_d0:
                max_d0 = pe.d0_ms
        chip_ms = max(45.0, min(85.0, _round_half_away_pos(1.5 * max_d0)))

        perm = list(range(L))
        self.graph.rng.shuffle(perm)

        ep = LockInEpoch(
            stage=stage,
            L=L,
            eps=eps,
            chip_ms=chip_ms,
            start_ms=now_ms,
            end_ms=now_ms + L * chip_ms,
            drain_ms=max(80.0, 1.3 * max_srtt),
            e_bridge=set(self.e_bridge),
        )
        used = {0}
        max_p = min(len(cong), L - 4)
        for idx in range(max_p):
            p = cong[idx]
            r = idx + 1
            used.add(r)
            sgn = self.graph.rng.coin_sign()
            code = [sgn * H[r][perm[n]] for n in range(L)]
            ep.paths.append(p)
            ep.codes[p] = code
        for r in range(1, L):
            if r not in used:
                ep.null_codes.append([H[r][perm[n]] for n in range(L)])

        self.graph.active_lockin = ep
        self.graph.has_active_lockin = True
        self.graph.lockin_epochs_run += 1

    def _extract_series(self, p: int, t0_shifted: float, L: int, chip_ms: float) -> Tuple[bool, List[float], List[float]]:
        ring = self.graph.lockin_rings.get(p)
        if ring is None or not ring.buckets:
            return (False, [], [])
        b_ms = ring.bucket_ms
        se = [0.0] * L
        sl = [0.0] * L
        ce = [0] * L
        cl = [0] * L
        for bk in ring.buckets:
            ts = (bk[0] + 0.5) * b_ms
            rel = (ts - t0_shifted) / chip_ms
            if 0.0 <= rel < L:
                n = int(rel)
                frac = rel - n
                if frac < 0.50:
                    se[n] += bk[1]
                    ce[n] += int(bk[2])
                else:
                    sl[n] += bk[1]
                    cl[n] += int(bk[2])
        filled = 0
        tot_cnt = 0
        tot_sum = 0.0
        for n in range(L):
            tc = ce[n] + cl[n]
            if tc > 0:
                filled += 1
            tot_cnt += tc
            tot_sum += se[n] + sl[n]
        if filled < max(4, int(0.60 * L)):
            return (False, [], [])
        m_all = tot_sum / max(1, tot_cnt)
        lvl = [((se[n] + sl[n]) / (ce[n] + cl[n])) if (ce[n] + cl[n]) > 0 else m_all for n in range(L)]
        slp = [((sl[n] / cl[n]) - (se[n] / ce[n])) if (ce[n] > 0 and cl[n] > 0) else 0.0 for n in range(L)]
        return (True, linear_detrend(lvl), linear_detrend(slp))

    @staticmethod
    def _compute_dir_z(
        cs: Tuple[bool, List[float], List[float]],
        c_mod: List[int],
        nulls: List[List[int]],
        L: int,
        sig_floor: float = 0.08,
    ) -> float:
        if not cs[0]:
            return 0.0
        best_z = -1e9
        for ser in (cs[1], cs[2]):
            s_obs = sum(ser[n] * c_mod[n] for n in range(L)) / L
            ns2 = 0.0
            for nc in nulls:
                nv = sum(ser[n] * nc[n] for n in range(L)) / L
                ns2 += nv * nv
            sig = max(sig_floor, math.sqrt(ns2 / max(1, len(nulls))))
            z = s_obs / sig
            if z > best_z:
                best_z = z
        return best_z if best_z > -1e8 else 0.0

    def _eval_lockin(self, now_ms: float) -> None:
        if not self.graph.has_active_lockin or self.graph.active_lockin is None:
            return
        ep = self.graph.active_lockin
        self.graph.has_active_lockin = False
        self.graph.active_lockin = None
        L = ep.L
        chip_ms = ep.chip_ms
        t0 = ep.start_ms

        ser0 = {p: self._extract_series(p, t0, L, chip_ms) for p in ep.paths}
        n_p = len(ep.paths)
        m_pairs = float((n_p * (n_p - 1)) // 2) if n_p >= 2 else 1.0
        base_z_th = (2.75 if ep.stage == 1 else 2.25) + (0.15 * math.log(m_pairs) if m_pairs > 1.0 else 0.0)
        any_ambig = False
        re_curate = False

        for i in range(len(ep.paths)):
            for j in range(i + 1, len(ep.paths)):
                pi = ep.paths[i]
                pj = ep.paths[j]
                pk = make_pair_key(pi, pj)
                cit = self.graph.sbd_cache.get(pk)
                if cit is not None and cit.status != 0 and now_ms < cit.expiry_ms:
                    continue
                if not ser0[pi][0] or not ser0[pj][0]:
                    self.graph.sbd_cache[pk] = SbdCacheEntry(0, now_ms + 40.0)
                    any_ambig = True
                    continue

                ps_i = self.graph.path_stats.get(pi)
                ps_j = self.graph.path_stats.get(pj)
                d0_i = ps_i.d0_ms if ps_i is not None else 20.0
                d0_j = ps_j.d0_ms if ps_j is not None else 20.0
                d_diff = abs(d0_i - d0_j)

                bw_i = ps_i.bw_mbps if (ps_i is not None and ps_i.bw_measured) else 40.0
                bw_j = ps_j.bw_mbps if (ps_j is not None and ps_j.bw_measured) else 40.0
                sig_f_i = max(0.05, 0.25 * pkt_ser_ms(bw_i, 1400))
                sig_f_j = max(0.05, 0.25 * pkt_ser_ms(bw_j, 1400))

                zij = self._compute_dir_z(ser0[pi], ep.codes[pj], ep.null_codes, L, sig_f_i)
                zji = self._compute_dir_z(ser0[pj], ep.codes[pi], ep.null_codes, L, sig_f_j)
                z_th = base_z_th

                if d_diff >= 15.0:
                    max_sh = min(0.65 * chip_ms, d_diff)
                    best_pair_min = min(zij, zji)
                    best_ij, best_ji = zij, zji
                    for sh in (-max_sh, -0.5 * max_sh, 0.5 * max_sh, max_sh):
                        si_s = self._extract_series(pi, t0 + sh, L, chip_ms)
                        sj_s = self._extract_series(pj, t0 - sh, L, chip_ms)
                        if not si_s[0] or not sj_s[0]:
                            continue
                        a = self._compute_dir_z(si_s, ep.codes[pj], ep.null_codes, L, sig_f_i)
                        b = self._compute_dir_z(sj_s, ep.codes[pi], ep.null_codes, L, sig_f_j)
                        if min(a, b) > best_pair_min:
                            best_pair_min = min(a, b)
                            best_ij, best_ji = a, b
                    zij, zji = best_ij, best_ji
                    z_th = base_z_th + 0.30

                z_sym = ((zij + zji) / math.sqrt(2.0)) if (zij >= 0.5 and zji >= 0.5) else min(0.0, (zij + zji) / math.sqrt(2.0))
                hist = self.graph.lockin_z_hist.setdefault(pk, deque())
                if len(hist) >= 4:
                    hist.popleft()
                hist.append((now_ms, z_sym))
                sum_v = 0.0
                cnt_v = 0
                for h_ts, h_z in hist:
                    if (now_ms - h_ts) <= 20000.0:
                        sum_v += h_z
                        cnt_v += 1
                z_st = (sum_v / math.sqrt(float(cnt_v))) if cnt_v > 0 else 0.0
                confirmed = (zij >= z_th and zji >= z_th) or (
                    cnt_v >= 2 and min(zij, zji) >= 0.72 * z_th and z_st >= 1.65 * z_th
                )
                if confirmed:
                    self.graph.lockin_confirmed_pairs += 1
                    if self.graph.first_sbd_confirm_ms < 0.0:
                        self.graph.first_sbd_confirm_ms = now_ms
                    self.graph.sbd_cache[pk] = SbdCacheEntry(1, now_ms + 24000.0)
                    ui = self.path_catalog[pi].undir_edges
                    uj_set = set(self.path_catalog[pj].undir_edges)
                    shared_u = [ue for ue in ui if ue not in ep.e_bridge and ue in uj_set]
                    if shared_u:
                        for ue in shared_u:
                            self.graph.sbl_edges[ue] = now_ms + 24000.0
                        self.graph.lockin_sbl_detections += 1
                        re_curate = True
                    self.graph.latent_pairs[pk] = now_ms + 24000.0
                elif max(zij, zji) <= 0.90 and (ep.stage == 2 or cnt_v >= 2):
                    self.graph.sbd_cache[pk] = SbdCacheEntry(-1, now_ms + 22000.0)
                    self.graph.latent_pairs.pop(pk, None)
                else:
                    self.graph.sbd_cache[pk] = SbdCacheEntry(0, now_ms + 40.0)
                    any_ambig = True
        if re_curate:
            self.last_curate_ms = -1e9
        self.graph.next_lockin_allowed_ms = now_ms + (40.0 if any_ambig else self.graph.rng.uniform(250.0, 750.0))
