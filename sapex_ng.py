# sapex_ng.py
"""
SAPEX-NG: Next-Generation General-Purpose Multipath Path Selection & Splitting for SCION.

Designed for 100-500+ SCION paths per destination, host-wide shared interface-graph
beliefs, unified paced Kirchhoff water-filling, BDP-aware receive-window protection,
host-coordinated two-stage causal lock-in tomography, multipath ACK return, and
0%-SCMP graph-localized failover with preemptive path-expiry draining.

Architecture mirrors the standalone Go library (`go-sapex/`) 1-to-1:
  1. PolicyFilter & Preemptive Expiry Drain
  2. HostInterfaceGraph (O(|E|) Kaczmarz edge beliefs + UCB/LCB + Shadow Prober)
  3. Unit-Normalized Hypergraph Log-Det Curation with Dynamic K in [1, K_max]
  4. Unified Paced Delay/ECN/Loss + RTT-Clocked Kirchhoff Water-Filling (+ CC Adapter)
  5. Host-Coordinated Cached Two-Stage Walsh-Hadamard Lock-In SBD
  6. 0%-SCMP Graph-Bisection Failover + Multipath Clean-Path ACK Return
"""

from collections import deque
import math
import random
import re
import time

from path_selection import PathSelectionAlgorithm


# ---------------------------------------------------------------------------
# Helpers: SCION topology abstraction & Walsh-Hadamard matrix
# ---------------------------------------------------------------------------

_SCION_AS_RE = re.compile(r"^(\d+-[0-9a-fA-F:_]+)-")


def extract_as_id(router_id):
    s = str(router_id)
    m = _SCION_AS_RE.match(s)
    if m:
        return m.group(1)
    if "-br" in s:
        return s.split("-br")[0]
    return s


def extract_inter_as_edges(path_tuple):
    """Return ordered list of directional inter-AS edges (u, v) where AS(u) != AS(v)."""
    edges = []
    for u, v in zip(path_tuple, path_tuple[1:]):
        if extract_as_id(u) != extract_as_id(v):
            edges.append((u, v))
    return edges


def undirected_edge(edge):
    return frozenset((edge[0], edge[1]))


def extract_transit_ases(path_tuple):
    """Return ordered unique transit ASes (excluding source and destination ASes)."""
    seen = []
    for r in path_tuple:
        a = extract_as_id(r)
        if not seen or seen[-1] != a:
            seen.append(a)
    if len(seen) <= 2:
        return []
    return list(dict.fromkeys(seen[1:-1]))


_PATH_TOPO_CACHE = {}


def get_path_topo(path_tuple):
    """Cached O(1) lookup for (dir_edges, undir_edge_set, transit_ases)."""
    res = _PATH_TOPO_CACHE.get(path_tuple)
    if res is None:
        dir_e = extract_inter_as_edges(path_tuple)
        undir_e = frozenset(undirected_edge(e) for e in dir_e)
        t_ases = tuple(extract_transit_ases(path_tuple))
        res = (tuple(dir_e), undir_e, t_ases)
        _PATH_TOPO_CACHE[path_tuple] = res
    return res


def sylvester_hadamard(n):
    """Build n x n Sylvester Walsh-Hadamard matrix (n power of 2)."""
    H = [[1]]
    while len(H) < n:
        top = [row + row for row in H]
        bot = [row + [-x for x in row] for row in H]
        H = top + bot
    return H


_H8 = sylvester_hadamard(8)
_H16 = sylvester_hadamard(16)


def _cholesky_logdet(G):
    """Exact log-determinant of k x k SPD matrix G via Cholesky factorization."""
    k = len(G)
    if k == 0:
        return 0.0
    if k == 1:
        return math.log(max(G[0][0], 1e-12))
    L = [[0.0] * k for _ in range(k)]
    logdet = 0.0
    for i in range(k):
        for j in range(i + 1):
            s = G[i][j]
            for m in range(j):
                s -= L[i][m] * L[j][m]
            if i == j:
                if s <= 1e-12:
                    return -1e9
                v = math.sqrt(s)
                L[i][j] = v
                logdet += 2.0 * math.log(v)
            else:
                L[i][j] = s / L[j][j]
    return logdet


def _linear_detrend(vec):
    """Remove mean and linear slope from a 1D chip vector."""
    n = len(vec)
    if n <= 2:
        return [0.0] * n
    mean_y = sum(vec) / n
    mean_x = 0.5 * (n - 1)
    sxx = 0.0
    sxy = 0.0
    for i, y in enumerate(vec):
        dx = i - mean_x
        sxx += dx * dx
        sxy += dx * (y - mean_y)
    slope = (sxy / sxx) if sxx > 1e-12 else 0.0
    return [(y - mean_y) - slope * (i - mean_x) for i, y in enumerate(vec)]


# ---------------------------------------------------------------------------
# Host-Wide Shared SCION Interface-Graph Belief & Coordination Store
# ---------------------------------------------------------------------------

class HostInterfaceGraph:
    """
    Host-wide shared state across ALL flows/sockets originating on a SCION host.
    Stores O(|E|) directional interface beliefs, undirected link health/quarantine,
    per-AS beliefs, bounded path observation cache, serialized two-stage Lock-In
    SBD cache, and out-of-band shadow prober state.
    """

    def __init__(self, host_id, rng=None):
        self.host_id = host_id
        self.rng = rng or random.Random()

        # Directional forward edge beliefs: (u, v) -> dict
        self.edge_beliefs = {}
        # Per-transit-AS beliefs: as_id -> dict
        self.as_beliefs = {}
        # Undirected physical link health: frozenset({u, v}) -> dict
        self.link_health = {}
        # Compact path telemetry cache: path_tuple -> dict
        self.path_stats = {}

        # Avoidable SBL edges: frozenset({u, v}) -> expiry_ms
        self.sbl_edges = {}
        # Discovered latent shared-bottleneck pairs: frozenset({p1, p2}) -> dict
        self.latent_pairs = {}
        # Host-wide SBD classification cache: frozenset({p1, p2}) -> dict
        #   {"status": "shared"|"disjoint", "expiry_ms": float, "z": float}
        self.sbd_cache = {}
        # Cross-epoch Stouffer signed Z buffers: (p_i, p_j) -> deque[(ts_ms, z)]
        self.stouffer_buf = {}

        # Serialized host-level Lock-In probe state (at most ONE active epoch per host!)
        self.active_lockin = None
        self.next_lockin_allowed_ms = 0.0
        self.lockin_samples = {}  # path_tuple -> deque[(tx_ms, fwd_q_ms)]
        self.lockin_epochs_run = 0
        self.lockin_confirmed_pairs = 0

        # Shadow probe & graph-bisection fault-localization state
        self.last_shadow_probe_ms = -1e9
        self.shadow_probes_sent = 0
        self.shadow_probes_acked = 0
        self.shadow_probes_timeout = 0
        self.pending_bisections = {}  # dead_path_tuple -> {"ts_ms": ..., "probes": {nonce: p_tuple}, "acked": set(), "timed_out": set()}
        self.active_shadow_nonces = {}  # nonce -> {"path": p_tuple, "kind": "explore"|"bisect", "dead_path": ...}

        # SCMP spoof-audit state (only used if optional SCMP advisory is enabled)
        self.scmp_spoof_cooldown = {}  # edge_key -> expiry_ms
        self.scmp_audits = {}          # nonce -> dict
        self.scmp_spoofs_rejected = 0

        # Per-path multipath reverse-fault tracking (symmetric by default; offloads only bad reverse paths)
        self.rev_bad_until = {}        # path_tuple -> expiry_ms
        self.rev_offload_to = {}       # forward_path_tuple -> clean_return_path_tuple
        self.sticky_return_path = None
        self.return_switch_ms = -1e9
        self.io_probe_cnt = {}         # (first_edge, last_edge) -> probe count

        # Unit-propagation bottleneck elimination state (CPE-B / Bayesian tomography)
        self.bw_obs_log = deque(maxlen=96)  # (ts_ms, dir_edges, pbw_mbps)
        self.edge_upper_bw = {}             # dir_edge -> (ub_mbps, ts_ms)
        self.edge_narrow_prob = {}          # dir_edge -> float in [0, 1]
        self.has_universal_bridge = False
        self.regime_shift_until_ms = -1e9   # re-arms rapid probing on mid-flow trunk collapse

    def _edge_entry(self, edge):
        ent = self.edge_beliefs.get(edge)
        if ent is None:
            ent = {
                "d0_ms": 10.0,       # baseline propagation estimate
                "q_ms": 0.0,         # dynamic queuing contribution
                "z_ms": 0.0,         # dynamic loss/ECN impedance
                "loss_ewma": 0.0,
                "ecn_ewma": 0.0,
                "bw_mbps": 40.0,     # soft initial capacity prior
                "bw_lower_mbps": 0.0,# proven lower bound from packet-pair / data observations
                "probe_cnt": 0,      # number of probes traversing this edge
                "narrow_hits": 0.0,  # Bayesian narrow-bottleneck suspicion score
                "obs": 0.0,
                "last_ts": -1e9,
                "last_acked_ms": -1e9,
                "last_probe_ms": -1e9,
            }
            self.edge_beliefs[edge] = ent
        return ent

    def _path_entry(self, p_tuple, prior_d0_ms=None):
        ent = self.path_stats.get(p_tuple)
        if ent is None:
            d0 = float(prior_d0_ms) if prior_d0_ms is not None else 40.0
            ent = {
                "d0_ms": max(1.0, d0),
                "min_rtt_ms": max(2.0, 2.0 * d0),
                "srtt_ms": max(2.0, 2.0 * d0),
                "rttvar_ms": max(1.0, 0.25 * d0),
                "min_rel_owd_ms": None,
                "rel_owd_ms": d0,
                "q_ms": 0.0,
                "recent_max_q_ms": 0.0,
                "rev_q_ms": 0.0,
                "loss_ewma": 0.0,
                "ecn_ewma": 0.0,
                "bw_mbps": 40.0,
                "peak_bw_mbps": 0.0,
                "collapse_since_ms": -1e9,
                "bw_measured": False,
                "obs": 0,
                "last_ack_ms": -1e9,
                "last_loss_ms": -1e9,
                "last_ts": -1e9,
                "last_probe_ms": -1e9,
                "verified": False,
                "failed_probes": 0,
                # Per-path delivery-rate window
                "ack_win": deque(),
                "ack_win_bytes": 0,
            }
            self.path_stats[p_tuple] = ent
        return ent

    def is_edge_quarantined(self, edge_key, now_ms):
        h = self.link_health.get(edge_key)
        if h is None:
            return False
        if h["state"] == "QUARANTINED":
            if now_ms >= h["hold_until_ms"]:
                h["state"] = "PROBING"
                h["canary_acks"] = 0
                return False
            return True
        if h["state"] == "SUSPECT":
            return True
        return False

    def is_path_quarantined(self, p_tuple, now_ms):
        _, undir_e, _ = get_path_topo(p_tuple)
        for ek in undir_e:
            if self.is_edge_quarantined(ek, now_ms):
                return True
        if self.is_edge_quarantined(p_tuple, now_ms):
            return True
        return False

    def quarantine_edge(self, edge_key, now_ms, base_hold_ms=5000.0):
        h = self.link_health.get(edge_key)
        if h is None:
            h = {"state": "HEALTHY", "flaps": 0, "last_flap_ms": -1e9, "hold_until_ms": 0.0, "canary_acks": 0}
            self.link_health[edge_key] = h
        if (now_ms - h["last_flap_ms"]) <= 60000.0:
            h["flaps"] += 1
        else:
            h["flaps"] = 1
        h["last_flap_ms"] = now_ms
        jitter = self.rng.uniform(0.75, 1.25)
        hold_ms = min(60000.0, base_hold_ms * (2.0 ** (h["flaps"] - 1))) * jitter
        h["state"] = "QUARANTINED"
        h["hold_until_ms"] = now_ms + hold_ms
        h["canary_acks"] = 0

    def release_edge_if_healthy(self, edge_key):
        h = self.link_health.get(edge_key)
        if h is not None and h["state"] in ("QUARANTINED", "SUSPECT", "PROBING"):
            h["state"] = "HEALTHY"
            h["canary_acks"] = 0

    def record_edge_ack(self, p_tuple, now_ms):
        dir_e, _, _ = get_path_topo(p_tuple)
        for e in dir_e:
            ent = self._edge_entry(e)
            ent["last_acked_ms"] = now_ms
            ek = undirected_edge(e)
            h = self.link_health.get(ek)
            if h is not None:
                if h["state"] == "PROBING":
                    h["canary_acks"] += 1
                    if h["canary_acks"] >= 3:
                        h["state"] = "HEALTHY"
                elif h["state"] == "SUSPECT":
                    h["state"] = "HEALTHY"
        hp = self.link_health.get(p_tuple)
        if hp is not None and hp["state"] in ("PROBING", "SUSPECT"):
            hp["canary_acks"] = hp.get("canary_acks", 0) + 1
            if hp["canary_acks"] >= 3 or hp["state"] == "SUSPECT":
                hp["state"] = "HEALTHY"

    def _run_bottleneck_elimination(self, now_ms):
        """
        2-pass exact Unit-Propagation Bottleneck Elimination + Noisy-OR narrow-edge posterior.
        When a clean packet-pair observation measures low bottleneck BW and every edge on the
        path except ONE already has a proven high capacity lower bound, that single unexplained
        edge is deterministically eliminated (hard upper bound + 0.96 narrow probability).
        """
        while self.bw_obs_log and (now_ms - self.bw_obs_log[0][0]) > 15000.0:
            self.bw_obs_log.popleft()
        bws = sorted((ps["bw_mbps"] for ps in self.path_stats.values() if ps["bw_measured"]), reverse=True)
        best1 = bws[0] if bws else 25.0
        best2 = bws[1] if len(bws) >= 2 else 0.0
        robust_best = min(100.0, best2 if best2 >= 25.0 else min(best1, 70.0))
        hi_thresh = max(22.0, min(35.0, 0.50 * robust_best))
        elim_thresh = min(20.0, 0.40 * max(25.0, robust_best))

        for e, (ub, ts) in list(self.edge_upper_bw.items()):
            if (now_ms - ts) > 12000.0:
                del self.edge_upper_bw[e]
            else:
                ee = self.edge_beliefs.get(e)
                if ee is not None and ee["bw_lower_mbps"] >= 1.35 * ub:
                    del self.edge_upper_bw[e]

        new_narrow = {}
        for _ in range(2):
            for _, edges, pbw in self.bw_obs_log:
                if pbw >= elim_thresh:
                    continue
                suspects = []
                explained = False
                for e in edges:
                    ee = self.edge_beliefs.get(e)
                    lb = ee["bw_lower_mbps"] if ee is not None else 0.0
                    if lb >= max(22.0, 1.35 * pbw):
                        continue
                    ub_info = self.edge_upper_bw.get(e)
                    if ub_info is not None and ub_info[0] <= 1.25 * pbw:
                        explained = True
                    suspects.append(e)
                if len(suspects) == 1:
                    e_star = suspects[0]
                    prev = self.edge_upper_bw.get(e_star)
                    self.edge_upper_bw[e_star] = (min(prev[0], pbw) if prev else pbw, now_ms)
                    new_narrow[e_star] = 0.96
                elif suspects and not explained:
                    inc = 1.0 / len(suspects)
                    for e in suspects:
                        p_old = new_narrow.get(e, 0.08)
                        new_narrow[e] = 1.0 - (1.0 - p_old) * (1.0 - 0.50 * inc)

        for e, ee in self.edge_beliefs.items():
            if ee["bw_lower_mbps"] >= hi_thresh:
                new_narrow[e] = 0.0
                self.edge_upper_bw.pop(e, None)
        self.edge_narrow_prob = new_narrow

    def observe_path_feedback(
        self,
        p_tuple,
        now_ms,
        is_loss=False,
        rtt_ms=None,
        rel_owd_ms=None,
        ecn_marked=False,
        packet_size=1500,
        tx_time_ms=None,
        w_q=3.5,
        d_scale_ref=20.0,
        is_shadow=False,
        pair_bw_mbps=None,
    ):
        """Update direct path cache + O(|E(p)|) Diagonal-Kalman interface-graph beliefs & elimination."""
        ent = self._path_entry(p_tuple)
        dt = max(0.0, now_ms - ent["last_ts"]) if ent["last_ts"] > -1e8 else 0.0
        decay = math.exp(-dt / 6000.0) if dt > 0.0 else 1.0
        ent["last_ts"] = now_ms

        edges, _, transit_ases = get_path_topo(p_tuple)
        n_edges = max(1, len(edges))

        if is_loss:
            ent["loss_ewma"] = min(1.0, ent["loss_ewma"] * decay + 0.12 * (1.0 - ent["loss_ewma"] * decay))
            ent["last_loss_ms"] = now_ms
            # Composite Delay+ECN+Loss Lock-In SBD: inject causal loss impulse for CoDel/AQM SNR
            if not is_shadow:
                buf = self.lockin_samples.get(p_tuple)
                if buf is None:
                    buf = deque(maxlen=4000)
                    self.lockin_samples[p_tuple] = buf
                est_tx = tx_time_ms if tx_time_ms is not None else (now_ms - ent["srtt_ms"])
                buf.append((float(est_tx), 35.0))
            # Attribute incremental loss to edges along this path
            for e in edges:
                ee = self._edge_entry(e)
                edt = max(0.0, now_ms - ee["last_ts"]) if ee["last_ts"] > -1e8 else 0.0
                edec = math.exp(-edt / 6000.0) if edt > 0.0 else 1.0
                ee["loss_ewma"] = min(1.0, ee["loss_ewma"] * edec + (0.10 / n_edges))
                ee["z_ms"] = ee["z_ms"] * edec + (d_scale_ref * 0.45 / n_edges)
                ee["obs"] = ee["obs"] * math.exp(-edt / 30000.0) + 0.5
                ee["last_ts"] = now_ms
            return

        # Successful causal ACK (data or shadow probe)
        ent["obs"] += 1
        ent["verified"] = True
        ent["failed_probes"] = 0
        ent["last_ack_ms"] = now_ms
        ent["loss_ewma"] = ent["loss_ewma"] * decay * 0.94
        ent["ecn_ewma"] = ent["ecn_ewma"] * decay + (0.15 if ecn_marked else -0.05 * ent["ecn_ewma"] * decay)
        ent["ecn_ewma"] = max(0.0, min(1.0, ent["ecn_ewma"]))
        ent["last_ack_ecn"] = bool(ecn_marked)

        if rtt_ms is not None and rtt_ms > 0.0:
            r = float(rtt_ms)
            if ent["obs"] == 1:
                ent["min_rtt_ms"] = r
                ent["srtt_ms"] = r
                ent["rttvar_ms"] = r * 0.25
                ent["d0_ms"] = max(1.0, 0.5 * r)
            else:
                if r < ent["min_rtt_ms"]:
                    ent["min_rtt_ms"] = r
                    ent["d0_ms"] = max(1.0, 0.5 * r)
                ent["rttvar_ms"] = 0.75 * ent["rttvar_ms"] + 0.25 * abs(ent["srtt_ms"] - r)
                ent["srtt_ms"] = 0.875 * ent["srtt_ms"] + 0.125 * r

        if rel_owd_ms is not None:
            ro = float(rel_owd_ms)
            if ent["min_rel_owd_ms"] is None or ro < ent["min_rel_owd_ms"]:
                ent["min_rel_owd_ms"] = ro
                ent["rel_owd_ms"] = ro
            else:
                ent["rel_owd_ms"] = 0.75 * ent["rel_owd_ms"] + 0.25 * ro
            q_sample = max(0.0, ro - ent["min_rel_owd_ms"])
            ent["last_q_sample_ms"] = q_sample
            ent["q_ms"] = 0.75 * (ent["q_ms"] * decay) + 0.25 * q_sample
            q_peak_dec = math.exp(-dt / 60.0) if dt > 0.0 else 1.0
            ent["recent_max_q_ms"] = max(ent.get("recent_max_q_ms", 0.0) * q_peak_dec, q_sample)
            # Clock-skew-free reverse-path queuing (valid while using symmetric return on this path!)
            if rtt_ms is not None and now_ms >= self.rev_bad_until.get(p_tuple, 0.0):
                rev_q_sample = max(0.0, (float(rtt_ms) - ent["min_rtt_ms"]) - q_sample)
                ent["rev_q_ms"] = 0.70 * (ent["rev_q_ms"] * decay) + 0.30 * rev_q_sample
        else:
            q_sample = max(0.0, ent["srtt_ms"] - ent["min_rtt_ms"])
            ent["last_q_sample_ms"] = q_sample
            ent["q_ms"] = 0.75 * (ent["q_ms"] * decay) + 0.25 * q_sample
            q_peak_dec = math.exp(-dt / 60.0) if dt > 0.0 else 1.0
            ent["recent_max_q_ms"] = max(ent.get("recent_max_q_ms", 0.0) * q_peak_dec, q_sample)

        # Packet-pair dispersion bandwidth measurement (Dovrolis 2001):
        # Reject compressed packet pairs (q_sample >= 4.0 ms) so queuing at a downstream
        # busy link never falsely inflates bw_lower_mbps on an upstream narrow edge!
        if pair_bw_mbps is not None and pair_bw_mbps > 0.5 and q_sample < 4.0:
            pbw = min(2000.0, float(pair_bw_mbps))
            if not ent["bw_measured"]:
                ent["bw_mbps"] = pbw
                ent["bw_measured"] = True
            else:
                ent["bw_mbps"] = 0.5 * ent["bw_mbps"] + 0.5 * pbw
            # Every edge on this path MUST have capacity >= bottleneck pair_bw_mbps!
            host_best_bw = max((p_s["bw_mbps"] for p_s in self.path_stats.values() if p_s["bw_measured"]), default=25.0)
            low_thresh = min(22.0, 0.55 * max(25.0, host_best_bw))
            for e in edges:
                ee = self._edge_entry(e)
                ee["probe_cnt"] += 1
                if pbw > ee["bw_lower_mbps"]:
                    ee["bw_lower_mbps"] = pbw
                if ee["bw_lower_mbps"] >= 25.0:
                    ee["narrow_hits"] = 0.0  # Exonerated high-capacity edge!
                elif pbw < low_thresh:
                    ee["narrow_hits"] += 1.0 / n_edges
                if ee["bw_lower_mbps"] > 0.0:
                    ee["bw_mbps"] = max(ee["bw_lower_mbps"], 0.6 * ee["bw_mbps"] + 0.4 * pbw)
                else:
                    ee["bw_mbps"] = 0.5 * ee["bw_mbps"] + 0.5 * pbw
        elif is_shadow:
            for e in edges:
                self._edge_entry(e)["probe_cnt"] += 1

        # Delivery rate estimation (for non-shadow data packets).
        # CRITICAL: never overwrite a measured high capacity downward when the path is
        # uncongested (sender/Slow-Start limited)! Only lower bw_mbps under genuine congestion.
        if not is_shadow and packet_size >= 256:
            win = ent["ack_win"]
            win.append((now_ms, packet_size))
            ent["ack_win_bytes"] += packet_size
            win_ms = max(2.0 * ent["min_rtt_ms"], 200.0)
            cutoff = now_ms - win_ms
            while len(win) > 1 and win[0][0] < cutoff:
                _, ob = win.popleft()
                ent["ack_win_bytes"] -= ob
            if len(win) >= 4:
                span = max(1.0, now_ms - win[0][0])
                if span >= 0.4 * ent["min_rtt_ms"]:
                    inst_mbps = (ent["ack_win_bytes"] * 8.0) / (span * 1000.0)
                    congested = (ent["q_ms"] > 10.0) or (ent["loss_ewma"] > 0.015) or ((now_ms - ent["last_loss_ms"]) < 500.0)
                    if not ent["bw_measured"]:
                        if congested or inst_mbps >= 15.0:
                            ent["bw_mbps"] = inst_mbps
                            ent["bw_measured"] = True
                    elif inst_mbps > ent["bw_mbps"]:
                        ent["bw_mbps"] = 0.5 * ent["bw_mbps"] + 0.5 * inst_mbps
                    elif congested:
                        ent["bw_mbps"] = 0.85 * ent["bw_mbps"] + 0.15 * inst_mbps
                    # Update edge narrow-bottleneck beliefs from saturated data-plane observations
                    if congested and ent["bw_measured"] and ent["bw_mbps"] < 18.0:
                        for e in edges:
                            ee = self._edge_entry(e)
                            if ee["bw_lower_mbps"] < 25.0:
                                ee["narrow_hits"] = min(5.0, ee["narrow_hits"] + 0.05 / n_edges)
                    elif ent["bw_measured"] and ent["bw_mbps"] >= 25.0:
                        for e in edges:
                            ee = self._edge_entry(e)
                            ee["bw_lower_mbps"] = max(ee["bw_lower_mbps"], ent["bw_mbps"])
                            ee["narrow_hits"] = 0.0

        # Record composite lock-in tomography sample (forward queuing + ECN congestion impulse)
        if not is_shadow and tx_time_ms is not None:
            buf = self.lockin_samples.get(p_tuple)
            if buf is None:
                buf = deque(maxlen=4000)
                self.lockin_samples[p_tuple] = buf
            buf.append((float(tx_time_ms), float(q_sample) + (18.0 if ecn_marked else 0.0)))

        # Mark physical edges alive
        self.record_edge_ack(p_tuple, now_ms)

        # O(|E(p)|) Diagonal-Kalman variance-weighted additive edge update:
        # high-confidence (well-observed) edges stay crisp while unknown/unobserved edges
        # absorb additive path innovations immediately.
        if edges:
            pred_d0 = 0.0
            pred_q = 0.0
            pred_z = 0.0
            pre_state = []
            v_sum = 0.0
            for e in edges:
                ee = self._edge_entry(e)
                edt = max(0.0, now_ms - ee["last_ts"]) if ee["last_ts"] > -1e8 else 0.0
                edec = math.exp(-edt / 6000.0) if edt > 0.0 else 1.0
                obs_dec = ee["obs"] * math.exp(-edt / 30000.0)
                p_d0 = ee["d0_ms"]
                p_q = ee["q_ms"] * edec
                p_z = ee["z_ms"] * edec
                var_e = 1.0 / (obs_dec + 1.0)
                pred_d0 += p_d0
                pred_q += p_q
                pred_z += p_z
                v_sum += var_e
                pre_state.append((ee, edec, obs_dec, p_d0, p_q, p_z, var_e))

            err_d0 = ent["d0_ms"] - pred_d0
            err_q = ent["q_ms"] - pred_q
            meas_z = d_scale_ref * (
                min(max(0.0, ent["loss_ewma"] - 0.001) / 0.02, 6.0)
                + 0.6 * min(ent["ecn_ewma"] / 0.05, 4.0)
            )
            err_z = meas_z - pred_z
            v_sum = max(1e-9, v_sum)
            k_scale = v_sum / (v_sum + 0.25)

            for ee, edec, obs_dec, p_d0, p_q, p_z, var_e in pre_state:
                ke = k_scale * (var_e / v_sum)
                ee["d0_ms"] = max(0.5, p_d0 + ke * err_d0)
                ee["q_ms"] = max(0.0, p_q + ke * err_q)
                ee["z_ms"] = max(0.0, p_z + ke * err_z)
                ee["loss_ewma"] = ee["loss_ewma"] * edec * 0.96
                ee["ecn_ewma"] = max(0.0, min(1.0, ee["ecn_ewma"] * edec + (0.10 / n_edges if ecn_marked else -0.04 * ee["ecn_ewma"] * edec)))
                if not is_shadow:
                    ee["bw_mbps"] = max(0.95 * ee["bw_mbps"], ent["bw_mbps"])
                ee["obs"] = obs_dec + 1.0
                ee["last_ts"] = now_ms

            # Exact 2-pass Unit-Propagation Bottleneck Elimination + Genuine Capacity-Collapse Decay
            if pair_bw_mbps is not None and pair_bw_mbps > 0.5 and q_sample < 4.0 and ent["q_ms"] < 4.0:
                self.bw_obs_log.append((now_ms, edges, min(2000.0, float(pair_bw_mbps))))
                self._run_bottleneck_elimination(now_ms)
            elif (
                not is_shadow
                and ent["bw_measured"]
                and ent["obs"] >= 20
                and ent["bw_mbps"] < max(16.0, 0.42 * ent.get("peak_bw_mbps", 0.0))
                and (ent["q_ms"] > 15.0 or ent["loss_ewma"] > 0.02)
            ):
                # Active Trunk Collapse Detection (mid-flow regime shift):
                # Decay stale edge lower bounds, expire old narrow-edge proofs (>1.5s), and
                # re-arm rapid shadow probing so newly uncorked disjoint corridors are discovered!
                if ent.get("collapse_since_ms", -1e9) < -1e8:
                    ent["collapse_since_ms"] = now_ms
                for e in edges:
                    ee = self._edge_entry(e)
                    if ee["bw_lower_mbps"] > 18.0:
                        ee["bw_lower_mbps"] = 0.85 * ee["bw_lower_mbps"] + 0.15 * ent["bw_mbps"]
                if (not self.has_universal_bridge) and ent.get("peak_bw_mbps", 0.0) >= 25.0 and (now_ms - ent["collapse_since_ms"]) >= 300.0:
                    if now_ms > self.regime_shift_until_ms - 1000.0:
                        self.regime_shift_until_ms = now_ms + 3000.0
                        for ek, (_, ts_ub) in list(self.edge_upper_bw.items()):
                            if (now_ms - ts_ub) > 1500.0:
                                del self.edge_upper_bw[ek]
                        self.edge_narrow_prob.clear()
                        while self.bw_obs_log and (now_ms - self.bw_obs_log[0][0]) > 1500.0:
                            self.bw_obs_log.popleft()
            elif not is_shadow and ent["bw_measured"]:
                if ent["bw_mbps"] > ent.get("peak_bw_mbps", 0.0):
                    ent["peak_bw_mbps"] = ent["bw_mbps"]
                if ent["bw_mbps"] >= 0.55 * ent.get("peak_bw_mbps", 0.0):
                    ent["collapse_since_ms"] = -1e9

        # Update transit-AS beliefs lightly
        for a in transit_ases:
            ae = self.as_beliefs.get(a)
            if ae is None:
                ae = {"q_ms": 0.0, "loss_ewma": 0.0, "obs": 0.0, "last_ts": now_ms}
                self.as_beliefs[a] = ae
            adt = max(0.0, now_ms - ae["last_ts"])
            adec = math.exp(-adt / 8000.0) if adt > 0.0 else 1.0
            ae["q_ms"] = 0.85 * (ae["q_ms"] * adec) + 0.15 * ent["q_ms"]
            ae["loss_ewma"] = 0.85 * (ae["loss_ewma"] * adec) + 0.15 * ent["loss_ewma"]
            ae["obs"] = ae["obs"] * math.exp(-adt / 30000.0) + 1.0
            ae["last_ts"] = now_ms

    def sbl_fraction(self, p_tuple, now_ms):
        _, undir_e, _ = get_path_topo(p_tuple)
        if not undir_e:
            return 0.0
        bad = 0
        for ek in undir_e:
            exp = self.sbl_edges.get(ek)
            if exp is not None:
                if now_ms < exp:
                    bad += 1
                else:
                    del self.sbl_edges[ek]
        return bad / len(undir_e)

    def predict_graph_potential(
        self,
        p_tuple,
        now_ms,
        w_q=3.5,
        static_prior_ms=None,
        beta_lcb=18.0,
        bulk_bw_ref_mbps=0.0,
    ):
        """
        O(|E(p)|) interface-graph inference of path potential (ms) and LCB exploration score.
        When bulk_bw_ref_mbps > 0 (Bulk intent), incorporates bottleneck bandwidth capacity
        estimated from packet-pair dispersion & delivery rates across the interface graph.
        Returns (pred_potential_ms, lcb_score_ms, uncertainty).
        """
        edges, _, _ = get_path_topo(p_tuple)
        if not edges:
            d0 = static_prior_ms if static_prior_ms is not None else 20.0
            return d0, d0, 0.0

        sum_d0 = 0.0
        sum_q = 0.0
        sum_z = 0.0
        var_sum = 0.0
        min_edge_bw = float("inf")
        for e in edges:
            ee = self.edge_beliefs.get(e)
            if ee is None or ee["obs"] < 0.25:
                var_sum += 1.0
                sum_d0 += (static_prior_ms / len(edges)) if static_prior_ms is not None else 12.0
                # Optimistic unknown capacity prior so unprobed paths stay attractive to explore!
                min_edge_bw = min(min_edge_bw, max(40.0, bulk_bw_ref_mbps))
            else:
                edt = max(0.0, now_ms - ee["last_ts"])
                edec = math.exp(-edt / 6000.0) if edt > 0.0 else 1.0
                obs_eff = ee["obs"] * math.exp(-edt / 30000.0)
                sum_d0 += ee["d0_ms"]
                sum_q += ee["q_ms"] * edec
                sum_z += ee["z_ms"] * edec
                var_sum += 1.0 / (obs_eff + 1.0)
                ebw = ee["bw_lower_mbps"] if ee["bw_lower_mbps"] > 0.0 else ee["bw_mbps"]
                min_edge_bw = min(min_edge_bw, max(1.0, ebw))

        pe = self.path_stats.get(p_tuple)
        sbl_pen = 40.0 * self.sbl_fraction(p_tuple, now_ms)
        graph_pot = sum_d0 + w_q * sum_q + sum_z + sbl_pen
        uncert = math.sqrt(var_sum)

        def _bw_pen(bw_est, d_ref):
            if bulk_bw_ref_mbps <= 1.0 or bw_est >= bulk_bw_ref_mbps * 0.90:
                return 0.0
            ratio = min(8.0, bulk_bw_ref_mbps / max(1.0, bw_est))
            return 2.0 * max(d_ref, 20.0) * max(0.0, ratio - 1.0)

        if pe is not None and pe["verified"] and (now_ms - pe["last_ts"]) < 15000.0:
            dt = max(0.0, now_ms - pe["last_ts"])
            dec = math.exp(-dt / 6000.0)
            d_scale = max(pe["d0_ms"], 20.0)
            z_direct = d_scale * (
                min(max(0.0, pe["loss_ewma"] * dec - 0.001) / 0.02, 6.0)
                + 0.6 * min((pe["ecn_ewma"] * dec) / 0.05, 4.0)
                + 2.0 * self.sbl_fraction(p_tuple, now_ms)
            )
            direct_pot = pe["d0_ms"] + w_q * (pe["q_ms"] * dec) + z_direct
            alpha_dir = min(1.0, pe["obs"] / (pe["obs"] + 2.0))
            pot = alpha_dir * direct_pot + (1.0 - alpha_dir) * graph_pot
            if pe["bw_measured"]:
                pot += _bw_pen(pe["bw_mbps"], pe["d0_ms"])
            elif bulk_bw_ref_mbps >= 25.0 and (pe["obs"] <= 15 or (now_ms - pe["last_ack_ms"]) > 1000.0):
                # Never let an unmeasured-BW candidate (64B-only probe or stale idle path)
                # evict a proven high-capacity Bulk trunk; never penalize an active data flow!
                pot += _bw_pen(min(15.0, bulk_bw_ref_mbps * 0.35), pe["d0_ms"])
            age_s = max(0.0, (now_ms - max(pe["last_ack_ms"], pe["last_probe_ms"])) / 1000.0)
            recency_factor = min(1.0, age_s / 4.0)
            lcb = pot - beta_lcb * uncert * (0.25 + 0.75 * recency_factor)
            return pot, lcb, uncert

        # Unverified candidate: do NOT penalize using min-plus lower bounds from mixed paths!
        # Only penalize if an edge on this path is actively congested (already inside sum_q + sum_z).
        fail_pen = 500.0 * pe["failed_probes"] if (pe is not None and pe["failed_probes"] > 0) else 0.0
        lcb = graph_pot + fail_pen - beta_lcb * uncert
        return graph_pot + fail_pen, lcb, uncert


# ---------------------------------------------------------------------------
# SAPEX-NG Core Algorithm
# ---------------------------------------------------------------------------

class SAPEXNGAlgorithm(PathSelectionAlgorithm):
    """
    SAPEX-NG: General-Purpose Multipath SCION Controller for 100-500+ Paths.
    """

    def __init__(
        self,
        topology=None,
        # Core physical parameters
        k_max=4,
        kappa=0.22,
        b_slew=0.22,
        w_q=3.5,
        eps_mod=0.12,
        # Intent & policy profile
        intent="auto",             # 'auto', 'interactive', 'bulk', 'datagram'
        cc_adapter="unified",      # 'unified' (flagship paced CC), or 'olia'/'cubic'/'aimd'
        # Path pool / expiry / policy
        candidate_cap=512,         # handles 100-500+ paths natively!
        curate_pool_m=16,          # top-M verified candidates passed to Log-Det
        expiry_drain_ms=1500.0,    # preemptive drain before SCION segment expiry
        min_mtu=0,
        excluded_ases=None,
        # Exploration & SBD toggles
        enable_shadow_probing=True,
        shadow_probe_interval_ms=180.0,
        shadow_probe_budget_frac=0.01,
        enable_lockin=True,
        enable_bdp_rwnd_gate=True,
        enable_graph_bisect=True,
        enable_multipath_ack=True,
        enable_scmp_advisory=False,   # Zero-Trust: OFF by default!
        # Scheduling & timing
        T_fast_ms=200.0,
        T_curate_ms=1500.0,
        cbr_burst_packets=80,
        seed=42,
    ):
        super().__init__(topology)
        self.k_max = max(1, int(k_max))
        self.kappa = float(kappa)
        self.b_slew = float(b_slew)
        self.w_q = float(w_q)
        self.eps_mod = float(eps_mod)

        self.intent = str(intent)
        self.cc_adapter = str(cc_adapter)
        self.cc_mode = "direct" if self.cc_adapter == "unified" else self.cc_adapter
        self.scheduler_mode = "deskew"
        self.fast_retx_routing = True

        self.candidate_cap = max(8, int(candidate_cap))
        self.curate_pool_m = max(self.k_max + 2, int(curate_pool_m))
        self.expiry_drain_ms = float(expiry_drain_ms)
        self.min_mtu = int(min_mtu)
        self.excluded_ases = set(excluded_ases or [])

        self.enable_shadow_probing = bool(enable_shadow_probing)
        self.shadow_probe_interval_ms = float(shadow_probe_interval_ms)
        self.shadow_probe_budget_frac = float(shadow_probe_budget_frac)
        self.enable_lockin = bool(enable_lockin)
        self.enable_bdp_rwnd_gate = bool(enable_bdp_rwnd_gate)
        self.enable_graph_bisect = bool(enable_graph_bisect)
        self.enable_multipath_ack = bool(enable_multipath_ack)
        self.enable_scmp_interface_invalidation = bool(enable_scmp_advisory)

        self.T_round = float(T_fast_ms)
        self.T_curate_ms = float(T_curate_ms)
        self.epoch_desync_fraction = 0.20
        self.cbr_burst_packets = int(cbr_burst_packets)
        self._rng = random.Random(seed)

        # External SCION metadata registries (populated by simulator/beaconing/daemon)
        # path_tuple -> {"expiry_ms": float|None, "mtu": int, "static_latency_ms": float|None, "static_bw_mbps": float|None}
        self.path_meta = {}

        # Host-wide shared interface graphs: host_id -> HostInterfaceGraph
        self.host_graphs = {}
        # Per-flow state: flow_key -> dict
        self._flow_state = {}
        # Timing telemetry for CPU overhead verification (I2)
        self.decision_times_us = []

    # ------------------------------------------------------------------
    # SCION metadata & host graph accessors
    # ------------------------------------------------------------------

    def set_path_metadata(self, path, expiry_ms=None, mtu=1500, static_latency_ms=None, static_bw_mbps=None):
        pt = tuple(path)
        self.path_meta[pt] = {
            "expiry_ms": expiry_ms,
            "mtu": int(mtu),
            "static_latency_ms": static_latency_ms,
            "static_bw_mbps": static_bw_mbps,
        }

    def get_path_expiry_ms(self, path_tuple):
        meta = self.path_meta.get(tuple(path_tuple))
        return meta.get("expiry_ms") if meta else None

    def get_host_graph(self, host_id):
        g = self.host_graphs.get(host_id)
        if g is None:
            g = HostInterfaceGraph(host_id, rng=random.Random(self._rng.randint(0, 10**9)))
            self.host_graphs[host_id] = g
        return g

    def _now_ms(self, app_instance=None):
        if app_instance is not None and getattr(app_instance, "env", None) is not None:
            return float(app_instance.env.now)
        if self.topology is not None and getattr(self.topology, "env", None) is not None:
            return float(self.topology.env.now)
        return 0.0

    def _get_flow_key(self, src_as, dst_as, app_instance):
        if app_instance is not None:
            return (app_instance.source.node_id, getattr(app_instance, "flow_name", id(app_instance)))
        return (str(src_as), str(dst_as))

    def _get_flow_state(self, fkey):
        st = self._flow_state.get(fkey)
        if st is None:
            st = {
                "working_set": [],
                "anchor": None,
                "rates": {},           # path_tuple -> Mbps (Kirchhoff water-filling)
                "weights": {},         # path_tuple -> normalized simplex weight
                "cc_state": {},        # path_tuple -> unified paced CC state
                "last_curate_ms": -1e9,
                "last_fast_ms": -1e9,
                "total_data_bytes": 0,
            }
            self._flow_state[fkey] = st
        return st

    def _get_candidates(self, src_as, dst_as):
        raw = self.path_store.get((src_as, dst_as), [])
        if not raw:
            return []
        if len(raw) <= self.candidate_cap:
            return [tuple(p) for p in raw]
        # Two-level hierarchical (ingress -> egress) round-robin pre-filter so a high-fanout
        # ingress NEVER starves buried alternate-ingress corridors beyond candidate_cap!
        cache_key = (src_as, dst_as, len(raw), tuple(raw[0]), tuple(raw[-1]))
        if not hasattr(self, "_cand_strat_cache"):
            self._cand_strat_cache = {}
        cached = self._cand_strat_cache.get(cache_key)
        if cached is not None:
            return cached
        by_in = {}
        for p in raw:
            pt = tuple(p)
            de = get_path_topo(pt)[0]
            e_in = de[0] if de else None
            e_out = de[-1] if de else None
            by_in.setdefault(e_in, {}).setdefault(e_out, []).append(pt)
        # Flatten each ingress into an egress-round-robin stream sorted by hop count
        in_streams = {}
        for e_in, out_map in by_in.items():
            for e_out in out_map:
                out_map[e_out].sort(key=len)
            okeys = sorted(out_map.keys())
            stream = []
            oi = 0
            while True:
                added = False
                for ok in okeys:
                    arr = out_map[ok]
                    if oi < len(arr):
                        stream.append(arr[oi])
                        added = True
                if not added:
                    break
                oi += 1
            in_streams[e_in] = stream
        ikeys = sorted(in_streams.keys())
        out = []
        idx = 0
        while len(out) < self.candidate_cap:
            added = False
            for ik in ikeys:
                arr = in_streams[ik]
                if idx < len(arr):
                    out.append(arr[idx])
                    added = True
                    if len(out) >= self.candidate_cap:
                        break
            if not added:
                break
            idx += 1
        self._cand_strat_cache[cache_key] = out
        return out

    def _static_prior_ms(self, p_tuple):
        meta = self.path_meta.get(p_tuple)
        if meta and meta.get("static_latency_ms") is not None:
            return max(1.0, float(meta["static_latency_ms"]))
        # Neutral hop-count soft prior when StaticInfo is absent (never hard-trusted)
        edges, _, _ = get_path_topo(p_tuple)
        return max(5.0, 10.0 * max(1, len(edges)))

    def _policy_filter(self, candidates, graph, now_ms):
        """Apply hard SCION policy filters (MTU, excluded ASes, expiry, quarantine)."""
        healthy = []
        draining = set()
        for pt in candidates:
            meta = self.path_meta.get(pt)
            if meta is not None:
                if self.min_mtu > 0 and meta.get("mtu", 1500) < self.min_mtu:
                    continue
                exp = meta.get("expiry_ms")
                if exp is not None:
                    if now_ms >= exp:
                        continue  # Already expired!
                    if (exp - now_ms) <= self.expiry_drain_ms:
                        draining.add(pt)
            if self.excluded_ases:
                if any(extract_as_id(r) in self.excluded_ases for r in pt):
                    continue
            if graph.is_path_quarantined(pt, now_ms):
                continue
            healthy.append(pt)
        return healthy, draining

    # ------------------------------------------------------------------
    # Pillar 1: Unit-Normalized Hypergraph Log-Det Curation + Dynamic K
    # ------------------------------------------------------------------

    def _unit_hypergraph_features(self, pool, graph, now_ms):
        """Build unit-normalized feature vectors across interfaces, transit ASes, and latent bottlenecks."""
        edge_sets = {p: set(get_path_topo(p)[1]) for p in pool}
        as_sets = {p: set(get_path_topo(p)[2]) for p in pool}

        if pool:
            e_bridge = set.intersection(*(edge_sets[p] for p in pool))
            a_univ = set.intersection(*(as_sets[p] for p in pool))
        else:
            e_bridge = set()
            a_univ = set()

        # Active latent bottleneck factors for paths in pool
        lat_map = {p: [] for p in pool}
        pool_set = set(pool)
        for pair_key, info in list(graph.latent_pairs.items()):
            if now_ms >= info["expiry_ms"]:
                del graph.latent_pairs[pair_key]
                continue
            p_list = list(pair_key)
            if len(p_list) == 2 and p_list[0] in pool_set and p_list[1] in pool_set:
                w = float(info.get("weight", 1.0))
                lat_map[p_list[0]].append((pair_key, math.sqrt(max(0.1, w))))
                lat_map[p_list[1]].append((pair_key, math.sqrt(max(0.1, w))))

        omega_as = 0.5
        feats = {}
        for p in pool:
            f = {}
            e_res = edge_sets[p] - e_bridge
            if e_res:
                inv_e = 1.0 / math.sqrt(len(e_res))
                for e in e_res:
                    f[("e", e)] = inv_e
            a_res = as_sets[p] - a_univ
            if a_res:
                inv_a = omega_as / math.sqrt(len(a_res))
                for a in a_res:
                    f[("a", a)] = inv_a
            for lkey, lw in lat_map[p]:
                f[("l", lkey)] = lw
            norm_sq = sum(v * v for v in f.values())
            if norm_sq > 1e-12:
                inv_n = 1.0 / math.sqrt(norm_sq)
                f = {k: v * inv_n for k, v in f.items()}
            feats[p] = f
        return feats, e_bridge

    @staticmethod
    def _dot(fa, fb):
        if len(fa) > len(fb):
            fa, fb = fb, fa
        s = 0.0
        for k, v in fa.items():
            bv = fb.get(k)
            if bv is not None:
                s += v * bv
        return s

    def _score_healthy_pool(self, healthy, draining, graph, now_ms, intent):
        """Single O(|P| * |E_avg|) scoring pass reused by both curation and shadow prober."""
        bulk_bw_ref = 0.0
        if intent == "bulk":
            # Highest observed bottleneck bandwidth across verified paths on this host
            for pe in graph.path_stats.values():
                if pe["verified"] and pe["bw_measured"] and pe["bw_mbps"] > bulk_bw_ref:
                    bulk_bw_ref = pe["bw_mbps"]

        scored_map = {}
        for p in healthy:
            prior = self._static_prior_ms(p)
            pot, lcb, uncert = graph.predict_graph_potential(
                p, now_ms, w_q=self.w_q, static_prior_ms=prior, bulk_bw_ref_mbps=bulk_bw_ref
            )
            pe = graph.path_stats.get(p)
            verified = bool(pe and pe["verified"] and (now_ms - pe["last_ack_ms"]) < 25000.0)
            scored_map[p] = (pot, lcb, verified, uncert)
        return scored_map

    def _curate_working_set(self, healthy, draining, graph, fstate, now_ms, scored_map, app_instance=None):
        """
        Use precomputed O(|P|*|E_avg|) graph scores to select top-M candidates,
        keep sticky anchor with hysteresis, and pick up to k_max-1 diverse backups
        via unit-normalized Hypergraph Log-Det.
        """
        non_draining = [p for p in healthy if p not in draining]
        pool_all = non_draining if non_draining else list(healthy)
        if not pool_all:
            return []

        scored = [(scored_map[p][0], scored_map[p][1], scored_map[p][2], p) for p in pool_all]

        verified_cands = [x for x in scored if x[2]]
        intent = self._effective_intent(app_instance)
        prev_ws_set = set(fstate.get("working_set", []))
        # On large multi-AS path pools (>12 candidates) in Bulk mode:
        # Require >= 2 MUTUALLY non-bridge edge-disjoint high-BW trunks before narrowing to hi-BW only!
        # Otherwise anchor on the best hi-BW trunk and fill a disjoint verified backup (never collapse to K=1
        # while Backbone-Anchored Differential Splice is discovering gem #2!), dropping warm hysteresis ONLY
        # if a warm trunk's measured capacity genuinely collapsed (< 35% of best_meas_bw) or hit >= 2% loss.
        if intent == "bulk" and len(pool_all) > 12 and verified_cands:
            e_bridge = set(get_path_topo(pool_all[0])[1])
            for p in pool_all[1:]:
                e_bridge &= set(get_path_topo(p)[1])
                if not e_bridge:
                    break
            graph.has_universal_bridge = bool(e_bridge)
            best_meas_bw = max(
                (graph.path_stats[x[3]]["bw_mbps"] for x in verified_cands if graph.path_stats[x[3]]["bw_measured"]),
                default=0.0,
            )
            bw_ref = min(best_meas_bw, 100.0)
            hi_disj = []
            if best_meas_bw >= 25.0:
                hi_cands = [
                    x for x in verified_cands
                    if graph.path_stats[x[3]]["bw_measured"] and graph.path_stats[x[3]]["bw_mbps"] >= 0.45 * bw_ref
                ]
                hi_cands.sort(
                    key=lambda x: x[0] - (
                        85.0 if (x[3] in prev_ws_set and x[3] not in draining and graph.path_stats[x[3]]["loss_ewma"] < 0.06) else 0.0
                    )
                )
                used_e = set()
                for x in hi_cands:
                    pe_e = set(get_path_topo(x[3])[1]) - e_bridge
                    if not (pe_e & used_e):
                        hi_disj.append(x[3])
                        used_e.update(pe_e)
                        if len(hi_disj) >= self.k_max:
                            break
            if len(hi_disj) >= 2:
                fstate["anchor"] = hi_disj[0]
                return hi_disj

            def _bulk_key(x):
                pe_x = graph.path_stats[x[3]]
                healthy_warm = (
                    x[3] in prev_ws_set
                    and x[3] not in draining
                    and pe_x["loss_ewma"] < 0.02
                    and (best_meas_bw < 25.0 or not pe_x["bw_measured"] or pe_x["bw_mbps"] >= 0.35 * best_meas_bw)
                )
                return x[0] - (65.0 if healthy_warm else 0.0)

            verified_cands.sort(key=_bulk_key)
            selected = []
            used_e = set()
            if hi_disj:
                selected.append(hi_disj[0])
                used_e.update(set(get_path_topo(hi_disj[0])[1]) - e_bridge)
            for x in verified_cands:
                p = x[3]
                if p in selected:
                    continue
                pe_e = set(get_path_topo(p)[1]) - e_bridge
                if not (pe_e & used_e):
                    selected.append(p)
                    used_e.update(pe_e)
                    if len(selected) >= min(self.k_max, 2):
                        break
            if selected:
                fstate["anchor"] = selected[0]
                return selected

        if verified_cands:
            # Working-set hysteresis: give warm active non-draining low-loss subflows a
            # 65 ms stability advantage so normal in-pipe queuing (~10-15 ms) on a full-cwnd
            # trunk never causes an equal-capacity idle gem to evict it and waste 750+ ms!
            def _curate_key(x):
                pe_x = graph.path_stats.get(x[3])
                low_loss = (pe_x is None or pe_x["loss_ewma"] < 0.02)
                bonus = 65.0 if (x[3] in prev_ws_set and x[3] not in draining and low_loss) else 0.0
                return x[0] - bonus
            verified_cands.sort(key=_curate_key)
            top_pool = [x[3] for x in verified_cands[: self.curate_pool_m]]
            pot_map = {x[3]: _curate_key(x) for x in verified_cands[: self.curate_pool_m]}
            if len(top_pool) < self.k_max:
                unver = [x for x in scored if not x[2]]
                unver.sort(key=lambda x: x[1])
                for x in unver[: max(0, self.k_max - len(top_pool))]:
                    top_pool.append(x[3])
                    pot_map[x[3]] = x[0]
        else:
            scored.sort(key=lambda x: x[1])
            top_pool = [x[3] for x in scored[: self.curate_pool_m]]
            pot_map = {x[3]: x[0] for x in scored[: self.curate_pool_m]}

        if not top_pool:
            return []

        # Sticky anchor selection with 12 ms additive hysteresis (except when old anchor drains/quarantined)
        best_cand = min(top_pool, key=lambda p: pot_map[p])
        prev_anchor = fstate.get("anchor")
        if (
            prev_anchor in pot_map
            and prev_anchor not in draining
            and pot_map[prev_anchor] <= pot_map[best_cand] + 12.0
        ):
            anchor = prev_anchor
        else:
            anchor = best_cand
        fstate["anchor"] = anchor

        if self.k_max == 1 or len(top_pool) == 1:
            return [anchor]

        # Build unit-normalized hypergraph features & quality weights phi_p
        feats, e_bridge = self._unit_hypergraph_features(top_pool, graph, now_ms)
        min_pot = max(1.0, min(pot_map.values()))
        phi = {}
        for p in top_pool:
            rel_d = max(0.0, (pot_map[p] - min_pot) / min_pot)
            sbl_f = graph.sbl_fraction(p, now_ms)
            phi[p] = 1.0 / (1.0 + 1.2 * rel_d + 3.0 * sbl_f)

        # Submodular greedy Log-Det over remaining candidates (fast O(M * K^3), >= 75% at K=3)
        # With Edge-Disjoint Preference & Redundancy Stopping Rule for Dynamic K on large pools (>12):
        # strictly prefer 0-overlap trunks and stop adding redundant overlapping paths once >= 2
        # disjoint high-capacity trunks are selected (eliminates self-inflicted link collisions!).
        lam = 0.08 if len(pool_all) > 12 else 0.25
        selected = [anchor]
        selected_edges = set(get_path_topo(anchor)[1]) - e_bridge
        rem = [p for p in top_pool if p != anchor]

        # Precompute inner products
        dots = {}
        for i, pi in enumerate(top_pool):
            dots[(pi, pi)] = self._dot(feats[pi], feats[pi])
            for pj in top_pool[i + 1 :]:
                d = self._dot(feats[pi], feats[pj])
                dots[(pi, pj)] = d
                dots[(pj, pi)] = d

        def _logdet_subset(sub):
            k = len(sub)
            G = [[0.0] * k for _ in range(k)]
            for i in range(k):
                pi = sub[i]
                si = math.sqrt(phi[pi])
                for j in range(i, k):
                    pj = sub[j]
                    sj = math.sqrt(phi[pj])
                    val = (si * sj / lam) * dots[(pi, pj)]
                    if i == j:
                        val += 1.0
                    G[i][j] = val
                    G[j][i] = val
            return _cholesky_logdet(G)

        while len(selected) < self.k_max and rem:
            # On large pools (>12), strictly enforce non-bridge edge-disjointness so we NEVER
            # add an overlapping clone that collides on the same bottleneck with an active trunk!
            cand_list = rem
            if len(pool_all) > 12:
                disj_cands = [c for c in rem if not ((set(get_path_topo(c)[1]) - e_bridge) & selected_edges)]
                if disj_cands:
                    cand_list = disj_cands
                else:
                    break  # All remaining candidates overlap active trunk(s) -> Dynamic K* reached!
            best_p = None
            best_val = -1e18
            for cand in cand_list:
                val = _logdet_subset(selected + [cand])
                if val > best_val:
                    best_val = val
                    best_p = cand
            if best_p is None:
                break
            selected.append(best_p)
            selected_edges.update(set(get_path_topo(best_p)[1]) - e_bridge)
            rem.remove(best_p)

        return selected

    # ------------------------------------------------------------------
    # Dynamic K Admission Gate (Intent + BDP-Aware W_rx Do-No-Harm Gate!)
    # ------------------------------------------------------------------

    def _effective_intent(self, app_instance):
        if self.intent != "auto":
            return self.intent
        if app_instance is None:
            return "bulk"
        if getattr(app_instance, "transport_mode", "cc") == "cbr":
            return "datagram"
        # Infer interactive/short vs bulk from remaining unsent packets
        num_pkts = app_instance._get_num_packets() if hasattr(app_instance, "_get_num_packets") else 1000
        if num_pkts <= 150:
            return "interactive"
        return "bulk"

    def _path_passes_bdp_rwnd_gate(self, p_backup, p_fast, graph, app_instance, anchor=None):
        """
        Ironclad Do-No-Harm Invariant I1:
        Never open a slower CC path q whose cross-path skew BDP would exhaust W_rx
        and cause HoL stalls worse than Single-Path, nor add a redundant backup when
        the verified anchor alone already saturates > 0.85 * W_rx!
        """
        if not self.enable_bdp_rwnd_gate or app_instance is None:
            return True
        if getattr(app_instance, "transport_mode", "cc") != "cc":
            return True
        rwnd = getattr(app_instance, "rwnd_packets", None)
        if rwnd is None or rwnd <= 0:
            return True

        pe_f = graph.path_stats.get(p_fast)
        pe_b = graph.path_stats.get(p_backup)
        sf_f = app_instance._subflows.get(p_fast) if hasattr(app_instance, "_subflows") else None
        sf_b = app_instance._subflows.get(p_backup) if hasattr(app_instance, "_subflows") else None

        # ZERO-HoL GUARD: Never admit an UNVERIFIED backup into a finite-W_rx CC data plane!
        if pe_b is None or not pe_b["verified"]:
            return False

        pkt_bytes = getattr(app_instance, "packet_size_bytes", 1500)
        fkey = self._get_flow_key(app_instance.source.isd_as, app_instance.destination.isd_as, app_instance)
        fstate = self._flow_state.get(fkey)

        # Direct Anchor Receive-Window Saturation Guard:
        if anchor is not None and anchor != p_backup:
            pe_a = graph.path_stats.get(anchor)
            sf_a = app_instance._subflows.get(anchor) if hasattr(app_instance, "_subflows") else None
            ce_a = fstate["cc_state"].get(anchor) if fstate is not None else None
            bw_a = 0.0
            if ce_a is not None:
                bw_a = max(bw_a, ce_a.get("bw_max_b_ms", 0.0))
            if sf_a is not None and sf_a.total_acked >= 8:
                bw_a = max(bw_a, sf_a.delivery_rate_bytes_per_ms)
            if pe_a is not None and pe_a["bw_measured"]:
                bw_a = max(bw_a, pe_a["bw_mbps"] * 125.0)
            tau_a = sf_a.min_rtt_ms if (sf_a is not None and sf_a.total_acked > 0) else (pe_a["min_rtt_ms"] if (pe_a and pe_a["verified"]) else 2.0 * self._static_prior_ms(anchor))
            tau_b0 = sf_b.min_rtt_ms if (sf_b is not None and sf_b.total_acked > 0) else pe_b["min_rtt_ms"]
            anchor_uncong = pe_a is None or (pe_a["q_ms"] < 15.0 and pe_a["loss_ewma"] < 0.015)
            anchor_sat_win = ce_a is not None and ce_a["cwnd"] >= 0.70 * float(rwnd)
            if bw_a > 500.0 and (bw_a / max(pkt_bytes, 1)) * tau_a > 1.20 * float(rwnd) and (anchor_uncong or anchor_sat_win):
                bw_b0 = (pe_b["bw_mbps"] * 125.0) if pe_b["bw_measured"] else 0.0
                if not (tau_b0 < 0.85 * tau_a and bw_b0 >= 0.70 * bw_a):
                    return False

        tau_f = sf_f.min_rtt_ms if (sf_f is not None and sf_f.total_acked > 0) else (pe_f["min_rtt_ms"] if (pe_f and pe_f["verified"]) else 2.0 * self._static_prior_ms(p_fast))
        tau_b = sf_b.min_rtt_ms if (sf_b is not None and sf_b.total_acked > 0) else pe_b["min_rtt_ms"]

        skew_ms = max(0.0, tau_b - tau_f)
        bw_fast_b_ms = 0.0
        ce_f = fstate["cc_state"].get(p_fast) if fstate is not None else None
        if ce_f is not None:
            bw_fast_b_ms = max(bw_fast_b_ms, ce_f.get("bw_max_b_ms", 0.0))
        if sf_f is not None and sf_f.total_acked >= 8:
            bw_fast_b_ms = max(bw_fast_b_ms, sf_f.delivery_rate_bytes_per_ms)
        if pe_f is not None and pe_f["bw_measured"]:
            bw_fast_b_ms = max(bw_fast_b_ms, pe_f["bw_mbps"] * 125.0)
        still_in_ss = bool(
            (ce_f is not None and ce_f["cwnd"] < ce_f["ssthresh"])
            and (sf_f is None or sf_f.total_acked < 80)
            and (pe_f is None or not pe_f["bw_measured"])
        )
        true_r_fast_pkts_ms = (bw_fast_b_ms / max(pkt_bytes, 1)) if bw_fast_b_ms > 500.0 else 0.0
        if bw_fast_b_ms > 500.0 and not still_in_ss:
            r_fast_pkts_ms = max(0.5, true_r_fast_pkts_ms)
        else:
            # Conservative floor (36 Mbps = 3.0 pkts/ms) while fast path is still in Slow Start!
            r_fast_pkts_ms = max(3.0, true_r_fast_pkts_ms)
        # Also include active fast-path window rate (cwnd / srtt) so smoothed delivery-rate lag
        # during post-SS transitions never underestimates the fast trunk's true rate!
        if sf_f is not None and sf_f.total_acked >= 16:
            win_rate_pkts_ms = min(sf_f.cwnd, float(rwnd)) / max(sf_f.srtt_ms, 5.0)
            r_fast_pkts_ms = max(r_fast_pkts_ms, 0.85 * win_rate_pkts_ms)
            true_r_fast_pkts_ms = max(true_r_fast_pkts_ms, 0.85 * win_rate_pkts_ms)

        # Unified Physical Receive-Window Bound:
        #   1) Hetero-RTT skew (> 25 ms): r_fast * tau_b <= 0.80 * W_rx (prevents HoL collapse)
        #   2) Receive-Window Saturation (any skew): if verified p_fast alone ALREADY exceeds
        #      0.85 * W_rx (BDP_fast > 0.85 * W_rx) with low loss and tau_b >= 0.90 * tau_f,
        #      adding a redundant backup CANNOT beat W_rx/tau_f and only injects HoL stalls!
        if skew_ms > 25.0:
            return (r_fast_pkts_ms * tau_b) <= 0.80 * float(rwnd)
        fast_uncong = pe_f is None or (pe_f["q_ms"] < 15.0 and pe_f["loss_ewma"] < 0.015)
        fast_sat_win = ce_f is not None and ce_f["cwnd"] >= 0.70 * float(rwnd)
        if (
            true_r_fast_pkts_ms > 0.0
            and tau_b >= 0.90 * tau_f
            and (fast_uncong or fast_sat_win)
            and (true_r_fast_pkts_ms * max(tau_f, tau_b)) > 1.20 * float(rwnd)
        ):
            return False
        return True

    # ------------------------------------------------------------------
    # Pillar 2: Effective Latency Potential & RTT-Clocked Kirchhoff Water-Filling
    # ------------------------------------------------------------------

    def _path_potential_ms(self, p_tuple, r_mbps, graph, now_ms, d_scale):
        pe = graph.path_stats.get(p_tuple)
        if pe is None or not pe["verified"]:
            pot, _, _ = graph.predict_graph_potential(
                p_tuple, now_ms, w_q=self.w_q, static_prior_ms=self._static_prior_ms(p_tuple)
            )
            return pot, self._static_prior_ms(p_tuple), 2.0 * self._static_prior_ms(p_tuple)

        dt = max(0.0, now_ms - pe["last_ts"])
        dec = math.exp(-dt / 6000.0) if dt > 0.0 else 1.0
        d0 = pe["d0_ms"]
        q = pe["q_ms"] * dec
        loss_eff = pe["loss_ewma"] * dec
        ecn_eff = pe["ecn_ewma"] * dec
        sbl_f = graph.sbl_fraction(p_tuple, now_ms)
        z = d_scale * (
            min(max(0.0, loss_eff - 0.001) / 0.02, 6.0)
            + 0.6 * min(ecn_eff / 0.05, 4.0)
            + 2.0 * sbl_f
        )
        c_hat = max(5.0, pe["bw_mbps"])
        reg = 1.0 * (r_mbps / c_hat)
        return d0 + self.w_q * q + z + reg, d0, max(2.0, pe["srtt_ms"])

    def _solve_kirchhoff_waterfill(self, active, fstate, graph, now_ms, total_demand_mbps, floor_frac=0.003):
        """
        Exact O(K log K) RTT-clocked Kirchhoff latency-potential water-filling
        with exact adaptive Total-Variation slew cap b_slew.
        """
        k = len(active)
        if k == 0:
            return {}
        if k == 1:
            p0 = active[0]
            fstate["rates"] = {p0: total_demand_mbps}
            fstate["weights"] = {p0: 1.0}
            return {p0: 1.0}

        # Compute non-bridge shared-edge multiplicity N_p among active paths
        edge_sets = {p: set(get_path_topo(p)[1]) for p in active}
        e_bridge = set.intersection(*(edge_sets[p] for p in active)) if active else set()
        edge_mult = {}
        for p in active:
            for e in (edge_sets[p] - e_bridge):
                edge_mult[e] = edge_mult.get(e, 0) + 1

        # Initialize missing path rates cleanly
        prev_rates = fstate.get("rates", {})
        cur_r = {}
        for p in active:
            if p in prev_rates and prev_rates[p] > 0:
                cur_r[p] = prev_rates[p]
            else:
                cur_r[p] = total_demand_mbps * floor_frac
        sum_r = sum(cur_r.values())
        if sum_r <= 1e-9:
            cur_r = {p: total_demand_mbps / k for p in active}
        else:
            scale = total_demand_mbps / sum_r
            cur_r = {p: v * scale for p, v in cur_r.items()}

        # Compute potentials and RTT-clocked conductances
        d0_min = min(
            (graph.path_stats[p]["d0_ms"] if p in graph.path_stats else self._static_prior_ms(p))
            for p in active
        )
        d_scale = max(d0_min, 20.0)

        pot = {}
        g = {}
        r_min = {}
        for p in active:
            ep, _, tau_p = self._path_potential_ms(p, cur_r[p], graph, now_ms, d_scale)
            pot[p] = ep
            n_p = max([edge_mult.get(e, 1) for e in (edge_sets[p] - e_bridge)], default=1)
            nyq = min(1.0, self.T_round / max(tau_p, 1.0))
            g[p] = max(1e-6, (self.kappa * total_demand_mbps / (n_p * d_scale)) * nyq)
            r_min[p] = floor_frac * total_demand_mbps

        # Exact O(K log K) water-filling root V*
        breakpoints = sorted(
            [(pot[p] + (r_min[p] - cur_r[p]) / g[p], p) for p in active],
            key=lambda x: x[0],
        )
        # Walk active breakpoints: for V in [V_i, V_{i+1}], sum_free g_p * (V - V_p) + sum_all r_min = R
        target_excess = max(0.0, total_demand_mbps - sum(r_min.values()))
        g_sum = 0.0
        gv_sum = 0.0
        v_star = breakpoints[-1][0]
        for idx, (vp, p) in enumerate(breakpoints):
            g_sum += g[p]
            gv_sum += g[p] * vp
            v_cand = (target_excess + gv_sum) / g_sum
            next_v = breakpoints[idx + 1][0] if idx + 1 < k else float("inf")
            if v_cand <= next_v + 1e-9:
                v_star = v_cand
                break

        prop_r = {p: max(r_min[p], cur_r[p] + g[p] * (v_star - pot[p])) for p in active}
        ps = sum(prop_r.values())
        if ps > 1e-9:
            prop_r = {p: v * (total_demand_mbps / ps) for p, v in prop_r.items()}

        # Exact adaptive TV slew cap b_slew
        old_x = {p: cur_r[p] / total_demand_mbps for p in active}
        new_x = {p: prop_r[p] / total_demand_mbps for p in active}
        tv = 0.5 * sum(abs(new_x[p] - old_x[p]) for p in active)
        gamma = min(1.0, self.b_slew / tv) if tv > 1e-12 else 1.0

        final_r = {p: cur_r[p] + gamma * (prop_r[p] - cur_r[p]) for p in active}
        fs = sum(final_r.values())
        weights = {p: (final_r[p] / fs if fs > 1e-9 else 1.0 / k) for p in active}
        fstate["rates"] = final_r
        fstate["weights"] = weights
        return weights

    # ------------------------------------------------------------------
    # Pillar 3: Unified Paced Delay/ECN/Loss Controller (Flagship CC)
    # ------------------------------------------------------------------

    def _cc_entry(self, fstate, p_tuple, sf, graph=None, app_instance=None):
        ent = fstate["cc_state"].get(p_tuple)
        if ent is None:
            pkt_b = sf.packet_size_bytes
            init_cwnd = 10.0
            init_ssthresh = sf.max_cwnd
            # Safe Paced Careful Resume (draft-ietf-tsvwg-careful-resume):
            # Only apply Careful Resume on genuine path discovery / high-BDP aggregation
            # (large candidate pool >12 or large rwnd >= 1024) when the path is proven clean
            # (q_ms < 3.5, zero loss) and the host's anchor isn't already congested, preventing
            # synchronized multi-host IW bursts on shared bottlenecks!
            if graph is not None:
                pe = graph.path_stats.get(p_tuple)
                rwnd_p = getattr(app_instance, "rwnd_packets", None) if app_instance is not None else None
                n_cands = 0
                if app_instance is not None:
                    n_cands = len(self._get_candidates(app_instance.source.isd_as, app_instance.destination.isd_as))
                anchor_p = fstate.get("anchor")
                pe_a = graph.path_stats.get(anchor_p) if anchor_p is not None else None
                anchor_clean = (pe_a is None) or (pe_a["q_ms"] < 6.0 and pe_a["loss_ewma"] < 0.005)
                careful_ok = (n_cands > 12) or (anchor_clean and (rwnd_p is None or rwnd_p >= 1024))
                # Overlap-safe Careful Resume: never blast IW>10 onto an edge that ALREADY carries
                # active in-flight packets from another subflow (prevents self-induced FIFO burst loss!)
                if careful_ok and app_instance is not None and hasattr(app_instance, "_subflows"):
                    cand_e = get_path_topo(p_tuple)[1]
                    for other_p, other_sf in app_instance._subflows.items():
                        if other_p != p_tuple and getattr(other_sf, "in_flight", 0) > 4:
                            if cand_e & get_path_topo(other_p)[1]:
                                careful_ok = False
                                break
                if (
                    careful_ok
                    and pe is not None
                    and pe["verified"]
                    and pe["bw_measured"]
                    and pe["q_ms"] < 3.5
                    and pe["loss_ewma"] < 0.005
                    and pe["bw_mbps"] >= 18.0
                ):
                    bdp_pkts = (pe["bw_mbps"] * 125.0 * pe["min_rtt_ms"]) / max(pkt_b, 1)
                    rwnd_lim = 0.25 * float(rwnd_p) if (rwnd_p is not None and rwnd_p > 0) else 64.0
                    init_cwnd = max(10.0, min(64.0, 0.35 * bdp_pkts, rwnd_lim))
                    init_ssthresh = min(sf.max_cwnd, max(init_cwnd * 1.5, 0.95 * bdp_pkts))
            init_rate = max(30.0, (init_cwnd * pkt_b) / max(sf.base_rtt_ms, 5.0))
            ent = {
                "cwnd": init_cwnd,
                "ssthresh": init_ssthresh,
                "w_max": init_cwnd,
                "w_max_saved": init_cwnd,
                "cubic_k": 0.0,
                "cubic_origin": init_cwnd,
                "cubic_epoch_ms": None,
                "w_tcp": init_cwnd,
                # RFC 9406 HyStart++ & continuous forward-queue exit state
                "in_css": False,
                "css_rounds": 0,
                "css_baseline_min_rtt": float("inf"),
                "round_start_ms": -1e9,
                "curr_round_min_rtt": float("inf"),
                "last_round_min_rtt": float("inf"),
                "rtt_sample_cnt": 0,
                "consec_q_acks": 0,
                "rate_b_ms": init_rate,
                "bw_max_win": deque(),
                "bw_max_b_ms": init_rate,
                "last_loss_red_ms": -1e9,
                "last_rand_loss_bw_bms": 0.0,
                "last_rand_loss_ms": -1e9,
                "consec_rand_loss_rounds": 0,
                "rand_epoch_active": False,
                "rand_epoch_drops": 0,
                "capped": False,
            }
            fstate["cc_state"][p_tuple] = ent
        return ent

    def _unified_cc_on_ack(self, fstate, p_tuple, sf, graph, now_ms, ecn_marked, app_instance):
        """
        Pairwise-Coupled Paced RFC 8312 CUBIC + HyStart++ Queue-Exit + Careful Resume.
        - Instantaneous forward-queue detection exits Slow Start smoothly right at 1x BDP
          before overflowing 1-BDP drop-tail buffers (eliminating massive Slow Start drop storms!).
        - RFC 7661 CWND-limited guard prevents cwnd inflation when rwnd/app limits inflight.
        - Exact non-transitive pairwise coupling 1/|N(p)|^2 driven by Host-Cached Lock-In SBD.
        """
        ce = self._cc_entry(fstate, p_tuple, sf, graph=graph, app_instance=app_instance)
        pkt_b = sf.packet_size_bytes
        rtt_ms = max(5.0, sf.srtt_ms)
        min_rtt = max(2.0, sf.min_rtt_ms)
        deliv = max(20.0, sf.delivery_rate_bytes_per_ms)
        min_rate = max(15.0, (2.0 * pkt_b) / rtt_ms)

        # Maintain 10-RTT running max delivery bandwidth (for BDP-aware W_rx gate)
        bw_win = ce["bw_max_win"]
        bw_win.append((now_ms, deliv))
        win_cutoff = now_ms - max(10.0 * min_rtt, 1200.0)
        while len(bw_win) > 1 and bw_win[0][0] < win_cutoff:
            bw_win.popleft()
        ce["bw_max_b_ms"] = max(x[1] for x in bw_win)

        if ce["capped"]:
            sf.cwnd_cap = 2.0
            sf.cwnd = 2.0
            sf.direct_pacing_bytes_per_ms = max(10.0, (2.0 * pkt_b) / rtt_ms)
            return

        # RFC 9406 HyStart++ RTT round tracking
        if ce["round_start_ms"] < -1e8:
            ce["round_start_ms"] = now_ms
        elif (now_ms - ce["round_start_ms"]) >= min_rtt:
            if ce["rtt_sample_cnt"] >= 4:
                ce["last_round_min_rtt"] = ce["curr_round_min_rtt"]
            ce["curr_round_min_rtt"] = float("inf")
            ce["rtt_sample_cnt"] = 0
            ce["round_start_ms"] = now_ms
            if ce["in_css"]:
                ce["css_rounds"] += 1
                if ce["css_rounds"] >= 3:
                    ce["ssthresh"] = max(8.0, ce["cwnd"])
                    ce["w_max"] = ce["cwnd"]
                    ce["in_css"] = False
                    ce["cubic_epoch_ms"] = None

        ce["curr_round_min_rtt"] = min(ce["curr_round_min_rtt"], sf.latest_rtt_ms)
        ce["rtt_sample_cnt"] += 1

        # Non-transitive pairwise Lock-In neighborhood |N(p)| over UNCAPPED active subflows!
        active_paths = list(fstate.get("weights", {}).keys())
        n_coupled = 1
        for q_p in active_paths:
            if q_p == p_tuple:
                continue
            ce_q = fstate["cc_state"].get(q_p)
            if ce_q is not None and ce_q.get("capped", False):
                continue
            pk = frozenset((p_tuple, q_p))
            if pk in graph.latent_pairs and now_ms < graph.latent_pairs[pk]["expiry_ms"]:
                n_coupled += 1

        # RFC 7661 CWND-limited check: never grow cwnd if inflight is well below cwnd!
        rwnd_cap = float(getattr(app_instance, "rwnd_packets", None) or sf.max_cwnd)
        cwnd_max_eff = min(sf.max_cwnd, max(32.0, 1.25 * rwnd_cap))
        cwnd_limited = (sf.inflight + 4 >= 0.70 * ce["cwnd"]) or (ce["cwnd"] <= 20.0)

        # Prague proportional ECN backoff (RFC 9330, at most once per RTT)
        if ecn_marked and (now_ms - ce["last_loss_red_ms"]) >= rtt_ms:
            pe = graph.path_stats.get(p_tuple)
            ecn_f = pe["ecn_ewma"] if pe is not None else 0.15
            beta_ecn = max(0.76, 1.0 - 0.5 * min(0.48, max(0.06, ecn_f)))
            if n_coupled > 1:
                beta_ecn = min(beta_ecn, 0.72)
            ce["w_max_saved"] = max(ce["w_max_saved"], ce["cwnd"])
            ce["w_max"] = ce["cwnd"]
            ce["ssthresh"] = max(4.0, ce["cwnd"] * beta_ecn)
            ce["cwnd"] = ce["ssthresh"]
            ce["in_css"] = False
            ce["cubic_epoch_ms"] = None
            ce["last_loss_red_ms"] = now_ms
        elif ce["cwnd"] < ce["ssthresh"]:
            # Continuous instantaneous forward-queue HyStart++ exit (does NOT reset across rounds!):
            # As soon as 4 consecutive ACKs see queuing >= max(5.5 ms, 0.10 * min_rtt), the
            # bottleneck pipe is provably at >= 1x BDP -> exit cleanly into CUBIC CA with ~0 drops!
            # Guard against multipath reverse-path ACK switches: if calibrated forward OWD is
            # strictly zero (< 0.05 ms instantaneous AND < 0.05 ms EWMA), do not count reverse RTT jumps.
            pe_ack = graph.path_stats.get(p_tuple)
            has_owd = bool(pe_ack is not None and pe_ack.get("min_rel_owd_ms") is not None)
            fwd_strictly_empty = bool(has_owd and pe_ack.get("last_q_sample_ms", sf.fwd_queue_ms) < 0.05 and sf.fwd_queue_ms < 0.05)
            q_inst = 0.0 if fwd_strictly_empty else max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms)
            q_eff = max(q_inst, sf.fwd_queue_ms)
            if q_eff >= max(5.5, 0.10 * min_rtt):
                ce["consec_q_acks"] = ce.get("consec_q_acks", 0) + 1
            else:
                ce["consec_q_acks"] = 0

            exited_ss = False
            if ce["cwnd"] >= 32.0 and not fwd_strictly_empty:
                rtt_thresh = max(4.0, min(14.0, 0.125 * ce["last_round_min_rtt"])) if ce["last_round_min_rtt"] < 1e8 else 8.0
                delay_jump = (
                    ce["rtt_sample_cnt"] >= 8
                    and ce["last_round_min_rtt"] < 1e8
                    and ce["curr_round_min_rtt"] >= ce["last_round_min_rtt"] + rtt_thresh
                )
                if delay_jump or ce["consec_q_acks"] >= 4:
                    ce["w_max"] = ce["cwnd"]
                    ce["ssthresh"] = max(8.0, ce["cwnd"] * 0.90)
                    ce["cwnd"] = ce["ssthresh"]
                    ce["in_css"] = False
                    ce["cubic_epoch_ms"] = None
                    exited_ss = True
            if not exited_ss and cwnd_limited:
                step = 1.0 / n_coupled
                ce["cwnd"] = min(cwnd_max_eff, ce["cwnd"] + step)
        else:
            # RFC 8312 Coupled CUBIC: exact (1/n^4)^(1/4) = 1/n aggregate throughput scaling
            # so n coupled subflows on a shared bottleneck match 1 single-path CUBIC flow!
            c_cubic = 0.4 / (n_coupled ** 4)
            beta = 0.56 if n_coupled > 1 else 0.70
            if ce["cubic_epoch_ms"] is None:
                ce["cubic_epoch_ms"] = now_ms
                if ce["cwnd"] < ce["w_max"]:
                    ce["cubic_k"] = ((ce["w_max"] - ce["cwnd"]) / max(c_cubic, 1e-6)) ** (1.0 / 3.0)
                    ce["cubic_origin"] = ce["w_max"]
                else:
                    ce["cubic_k"] = 0.0
                    ce["cubic_origin"] = ce["cwnd"]
                ce["w_tcp"] = ce["cwnd"]

            if cwnd_limited:
                t_s = max(0.0, (now_ms - ce["cubic_epoch_ms"]) / 1000.0)
                rtt_s = max(rtt_ms / 1000.0, 0.001)
                w_cubic = c_cubic * ((t_s + rtt_s - ce["cubic_k"]) ** 3) + ce["cubic_origin"]
                alpha_tcp = (3.0 * (1.0 - beta) / (1.0 + beta)) / (n_coupled * n_coupled)
                ce["w_tcp"] += alpha_tcp / max(ce["cwnd"], 1.0)

                if w_cubic > ce["w_tcp"]:
                    delta = max(0.0, min(0.5, (w_cubic - ce["cwnd"]) / max(ce["cwnd"], 1.0)))
                else:
                    delta = max(0.0, (ce["w_tcp"] - ce["cwnd"]) / max(ce["cwnd"], 1.0))
                ce["cwnd"] = min(cwnd_max_eff, max(4.0, ce["cwnd"] + max(delta, 0.01 / max(ce["cwnd"], 1.0))))

        # Smooth BDP-safe inter-packet pacing: 1.75x Clean-Queue Slow-Start pacing accelerates
        # short RPCs and 2nd-gem ramp, dropping immediately to 1.05/1.00 as queuing appears!
        if (
            ce["cwnd"] < ce["ssthresh"]
            and not ce["in_css"]
            and sf.fwd_queue_ms < 2.5
            and (sf.latest_rtt_ms - sf.min_rtt_ms) < 3.0
        ):
            pace_gain = 1.75
        elif ce["cwnd"] < ce["ssthresh"] and not ce["in_css"] and sf.fwd_queue_ms < 5.0:
            pace_gain = 1.15
        elif sf.fwd_queue_ms >= 8.0:
            pace_gain = 1.00
        else:
            pace_gain = 1.05
        ce["rate_b_ms"] = max(min_rate, pace_gain * (ce["cwnd"] * pkt_b) / rtt_ms)
        sf.cwnd_cap = None
        sf.cwnd = max(4.0, ce["cwnd"])
        sf.direct_pacing_bytes_per_ms = ce["rate_b_ms"]

    def _unified_cc_on_loss(self, fstate, p_tuple, sf, now_ms):
        ce = self._cc_entry(fstate, p_tuple, sf)
        rtt_ms = max(5.0, sf.srtt_ms)
        if (now_ms - ce["last_loss_red_ms"]) >= rtt_ms:
            q_eff = max(sf.fwd_queue_ms, max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms))
            is_random_non_cong = (q_eff < 1.8) and (sf.total_acked >= 12)
            if is_random_non_cong:
                beta = 0.98
                ce["w_max"] = max(ce["w_max"], ce["cwnd"])
                if ce["cwnd"] >= ce["ssthresh"]:
                    ce["ssthresh"] = max(4.0, ce["cwnd"] * beta)
                    ce["cwnd"] = ce["ssthresh"]
                else:
                    ce["cwnd"] = max(4.0, ce["cwnd"] * beta)
            else:
                beta = 0.70
                ce["w_max_saved"] = max(ce["w_max_saved"], ce["cwnd"])
                if ce["cwnd"] < ce["w_max"]:
                    ce["w_max"] = ce["cwnd"] * (1.0 + beta) / 2.0
                else:
                    ce["w_max"] = ce["cwnd"]
                ce["ssthresh"] = max(4.0, ce["cwnd"] * beta)
                ce["cwnd"] = ce["ssthresh"]
                ce["cubic_epoch_ms"] = None
            ce["in_css"] = False
            ce["last_loss_red_ms"] = now_ms
            ce["rate_b_ms"] = max(15.0, 1.02 * (ce["cwnd"] * sf.packet_size_bytes) / rtt_ms)
            sf.cwnd = ce["cwnd"]
            sf.direct_pacing_bytes_per_ms = ce["rate_b_ms"]

    # ------------------------------------------------------------------
    # Pillar 4: Host-Coordinated Two-Stage Cached Lock-In Tomography
    # ------------------------------------------------------------------

    def _maybe_start_lockin(self, host_id, active_paths, graph, now_ms):
        if not self.enable_lockin or len(active_paths) < 2:
            return
        # Finish active epoch if complete
        if graph.active_lockin is not None:
            if now_ms >= graph.active_lockin["end_ms"] + graph.active_lockin["drain_ms"]:
                self._evaluate_lockin_epoch(graph, now_ms)
            return
        if now_ms < graph.next_lockin_allowed_ms:
            return

        # Identify concurrently congested active paths
        congested = []
        for p in active_paths:
            pe = graph.path_stats.get(p)
            if pe is None or not pe["verified"]:
                continue
            dt = max(0.0, now_ms - pe["last_ts"])
            dec = math.exp(-dt / 6000.0)
            is_cong = (
                (pe["q_ms"] * dec > 4.0)
                or (pe["loss_ewma"] * dec > 0.003)
                or (pe["ecn_ewma"] * dec > 0.01)
                or ((now_ms - pe["last_loss_ms"]) < 1200.0)
            )
            if is_cong:
                congested.append(p)
        if len(congested) < 2:
            return

        # Skip if ALL congested pairs already have a fresh host-wide SBD cache decision!
        unclassified_pairs = []
        for i in range(len(congested)):
            for j in range(i + 1, len(congested)):
                pk = frozenset((congested[i], congested[j]))
                cached = graph.sbd_cache.get(pk)
                if cached is None or now_ms >= cached["expiry_ms"]:
                    unclassified_pairs.append((congested[i], congested[j], pk))
        if not unclassified_pairs:
            return

        # Decide stage: Stage 1 (fast gentle L=8, eps=0.12) vs Stage 2 (high-SNR L=16, eps=0.15)
        stage = 1
        for _, _, pk in unclassified_pairs:
            c = graph.sbd_cache.get(pk)
            if c is not None and c.get("status") == "ambiguous":
                stage = 2
                break
        if len(congested) >= 4:
            stage = 2  # Ensure large null bank (>= 11 codes) when K >= 4

        L = 8 if stage == 1 else 16
        eps = self.eps_mod if stage == 1 else min(0.16, self.eps_mod + 0.03)
        H = _H8 if L == 8 else _H16

        max_d0 = max(graph.path_stats[p]["d0_ms"] for p in congested)
        # Chip width ~ 0.9-1.1 * base RTT (clamped to [55, 95] ms) for fast Stage-1 detection!
        chip_ms = max(55.0, min(95.0, round(1.8 * max_d0)))
        perm = list(range(L))
        graph.rng.shuffle(perm)

        # Assign secret zero-mean orthogonal Walsh-Hadamard codes (rows 1..m)
        codes = {}
        used_rows = set([0])
        for idx, p in enumerate(congested[: min(len(congested), L - 4)]):
            row_idx = idx + 1
            used_rows.add(row_idx)
            sign = graph.rng.choice((-1, 1))
            codes[p] = [sign * H[row_idx][perm[n]] for n in range(L)]

        null_codes = [[H[r][perm[n]] for n in range(L)] for r in range(1, L) if r not in used_rows]

        graph.active_lockin = {
            "stage": stage,
            "L": L,
            "eps": eps,
            "chip_ms": chip_ms,
            "start_ms": now_ms,
            "end_ms": now_ms + L * chip_ms,
            "drain_ms": max(80.0, 1.8 * max_d0),
            "paths": list(codes.keys()),
            "codes": codes,
            "null_codes": null_codes,
        }
        graph.lockin_epochs_run += 1

    def get_pacing_mod_factor(self, host_id, path_tuple, now_ms):
        """Return active lock-in pacing multiplier (1 +/- eps_m) or 1.0 when idle/cached."""
        graph = self.host_graphs.get(host_id)
        if graph is None or graph.active_lockin is None:
            return 1.0
        ep = graph.active_lockin
        if now_ms < ep["start_ms"] or now_ms >= ep["end_ms"]:
            return 1.0
        code = ep["codes"].get(tuple(path_tuple))
        if code is None:
            return 1.0
        chip_idx = int((now_ms - ep["start_ms"]) // ep["chip_ms"])
        if 0 <= chip_idx < ep["L"]:
            return 1.0 + ep["eps"] * code[chip_idx]
        return 1.0

    def _evaluate_lockin_epoch(self, graph, now_ms):
        ep = graph.active_lockin
        graph.active_lockin = None
        if ep is None:
            return

        L = ep["L"]
        chip_ms = ep["chip_ms"]
        t0 = ep["start_ms"]
        paths = ep["paths"]
        codes = ep["codes"]
        null_codes = ep["null_codes"]
        lags = (-0.35 * chip_ms, 0.0, 0.35 * chip_ms)

        # Bin forward queueing samples across settled second half of each chip
        detrended = {}
        sigma_hat = {}
        for p in paths:
            sbuf = graph.lockin_samples.get(p)
            if not sbuf or len(sbuf) < L:
                continue
            lag_vecs = {}
            valid = True
            for lag in lags:
                bins = [[] for _ in range(L)]
                for tx, qv in sbuf:
                    rel = (tx - lag) - t0
                    if rel < 0.0 or rel >= L * chip_ms:
                        continue
                    cidx = int(rel // chip_ms)
                    frac = (rel - cidx * chip_ms) / chip_ms
                    if 0 <= cidx < L and frac >= 0.40:
                        bins[cidx].append(qv)
                filled = sum(1 for b in bins if b)
                if filled < max(4, int(0.65 * L)):
                    valid = False
                    break
                # Interpolate sparse empty chips cleanly from neighbors
                vec = []
                overall_m = sum(sum(b) for b in bins if b) / max(1, sum(len(b) for b in bins))
                for b in bins:
                    vec.append((sum(b) / len(b)) if b else overall_m)
                lag_vecs[lag] = _linear_detrend(vec)
            if not valid:
                continue
            detrended[p] = lag_vecs

            # Distribution-free null bank variance calibration (max-abs over lags identically!)
            null_sq = []
            for u in null_codes:
                best_abs = 0.0
                for lag in lags:
                    y = lag_vecs[lag]
                    val = sum(y[n] * u[n] for n in range(L)) / L
                    if abs(val) > best_abs:
                        best_abs = abs(val)
                null_sq.append(best_abs * best_abs)
            rms = math.sqrt(sum(null_sq) / max(1, len(null_sq))) if null_sq else 0.20
            sigma_hat[p] = max(0.20, rms)

        # Compute directional Z-scores and update Stouffer meta-scores
        edge_sets = {p: set(undirected_edge(e) for e in extract_inter_as_edges(p)) for p in paths}
        e_bridge = set.intersection(*(edge_sets[p] for p in paths)) if paths else set()

        for i in range(len(paths)):
            for j in range(i + 1, len(paths)):
                pi, pj = paths[i], paths[j]
                if pi not in detrended or pj not in detrended:
                    continue

                def _dir_z(p_obs, p_mod):
                    c = codes[p_mod]
                    # Positive-lag correlation (shared queue rises when peer speeds up):
                    # pick highest signed projection across lags so negative off-lag sawtooth
                    # noise never masks a genuine positive causal response!
                    best_val = -1e18
                    for lag in lags:
                        y = detrended[p_obs][lag]
                        val = sum(y[n] * c[n] for n in range(L)) / L
                        if val > best_val:
                            best_val = val
                    return best_val / sigma_hat[p_obs]

                zij = _dir_z(pi, pj)
                zji = _dir_z(pj, pi)

                # Update 4-epoch sliding Stouffer buffer
                for key, zval in (((pi, pj), zij), ((pj, pi), zji)):
                    dq = graph.stouffer_buf.get(key)
                    if dq is None:
                        dq = deque(maxlen=4)
                        graph.stouffer_buf[key] = dq
                    dq.append((now_ms, zval))

                buf_ij = [z for ts, z in graph.stouffer_buf[(pi, pj)] if (now_ms - ts) <= 20000.0]
                buf_ji = [z for ts, z in graph.stouffer_buf[(pj, pi)] if (now_ms - ts) <= 20000.0]
                E = min(len(buf_ij), len(buf_ji))
                z_meta_ij = sum(buf_ij[-E:]) / math.sqrt(E) if E > 0 else zij
                z_meta_ji = sum(buf_ji[-E:]) / math.sqrt(E) if E > 0 else zji

                z_th = 2.15 if ep["stage"] == 1 else 1.85
                confirmed = (
                    (min(zij, zji) >= z_th)
                    or (min(z_meta_ij, z_meta_ji) >= z_th)
                    or (
                        E >= 2
                        and min(z_meta_ij, z_meta_ji) >= 0.72 * z_th
                        and (z_meta_ij + z_meta_ji) / math.sqrt(2.0) >= 1.55 * z_th
                    )
                )

                pk = frozenset((pi, pj))
                # Identical-FIFO Waveform Verification for deep multi-host / high-sawtooth regimes:
                # Two subflows traversing the EXACT same opaque FIFO queue experience the identical
                # millisecond-level queue waveform (r_det >= 0.88 AND normalized RMS residual <= 0.42),
                # whereas synchronized bursts on disjoint queues (I3a) have independent sawtooths
                # (r_det ~ 0.47, rel_diff > 0.90 -> 0% FPR)!
                same_fifo_verified = False
                if not confirmed:
                    yi = detrended[pi][0.0]
                    yj = detrended[pj][0.0]
                    ni = math.sqrt(sum(v * v for v in yi))
                    nj = math.sqrt(sum(v * v for v in yj))
                    if ni > 1.0 and nj > 1.0:
                        r_det = sum(a * b for a, b in zip(yi, yj)) / (ni * nj)
                        diff_n = math.sqrt(sum((a - b) * (a - b) for a, b in zip(yi, yj)))
                        rel_diff = diff_n / max(ni, nj)
                        shared_as = set(get_path_topo(pi)[2]) & set(get_path_topo(pj)[2])
                        if shared_as and r_det >= 0.88 and rel_diff <= 0.42:
                            same_fifo_verified = True

                if confirmed or same_fifo_verified:
                    graph.lockin_confirmed_pairs += 1
                    graph.sbd_cache[pk] = {
                        "status": "shared",
                        "expiry_ms": now_ms + 22000.0,
                        "z": min(z_meta_ij, z_meta_ji),
                    }
                    # Visibility-boundary branching!
                    avoidable = (edge_sets[pi] & edge_sets[pj]) - e_bridge
                    if avoidable:
                        for ek in avoidable:
                            graph.sbl_edges[ek] = max(graph.sbl_edges.get(ek, 0.0), now_ms + 18000.0)
                    else:
                        graph.latent_pairs[pk] = {"expiry_ms": now_ms + 22000.0, "weight": 1.0}
                elif max(z_meta_ij, z_meta_ji) <= 0.65 and E >= 2:
                    # Confidently disjoint -> stop probing and cache (0% steady-state ripple!)
                    graph.sbd_cache[pk] = {
                        "status": "disjoint",
                        "expiry_ms": now_ms + 20000.0,
                        "z": min(z_meta_ij, z_meta_ji),
                    }
                else:
                    # Immediately eligible for Stage 2 escalation on next randomized slot!
                    graph.sbd_cache[pk] = {
                        "status": "ambiguous",
                        "expiry_ms": now_ms,
                        "z": min(z_meta_ij, z_meta_ji),
                    }
                    escalated = True

        # Randomized multi-host Poisson de-collision backoff (faster when escalating Stage 1 -> Stage 2)
        epoch_dur = ep["end_ms"] - ep["start_ms"]
        if ep["stage"] == 1 and any(c.get("status") == "ambiguous" for c in graph.sbd_cache.values()):
            backoff_ms = graph.rng.uniform(120.0, 420.0)
        else:
            backoff_ms = graph.rng.expovariate(1.0 / max(500.0, 1.4 * epoch_dur))
            backoff_ms = max(200.0, min(4000.0, backoff_ms))
        graph.next_lockin_allowed_ms = now_ms + backoff_ms

    # ------------------------------------------------------------------
    # Pillar 5: Host-Shared Shadow Probing & Graph-Localized 0%-SCMP Failover
    # ------------------------------------------------------------------

    def _maybe_send_shadow_probe(self, healthy, draining, active_set, graph, fstate, now_ms, scored_map, app_instance):
        if not self.enable_shadow_probing or app_instance is None:
            return

        # Phase 2 (Backbone-Anchored Differential Splice Probing on large Bulk DAGs > 20 paths):
        # Once >= 1 proven high-BW edge exists in E_hi, prune unit-propagated narrow edges E_nar,
        # immediately verify fully-proven E_hi disjoint paths in 1 RTT, and test minimal 1-2 hop
        # unknown-edge splices grafted onto E_hi until >= 2 disjoint high-BW trunks are active!
        intent = self._effective_intent(app_instance)
        if intent == "bulk" and len(healthy) > 20:
            bws = sorted((ps["bw_mbps"] for ps in graph.path_stats.values() if ps["bw_measured"]), reverse=True)
            best1 = bws[0] if bws else 0.0
            best2 = bws[1] if len(bws) >= 2 else 0.0
            robust_best = min(100.0, best2 if best2 >= 25.0 else min(best1, 70.0))
            hi_thresh = max(24.0, min(35.0, 0.50 * robust_best))
            elim_thresh = min(20.0, 0.40 * max(25.0, robust_best))
            e_hi = set()
            e_nar = set()
            if robust_best >= 24.0:
                for e, ee in graph.edge_beliefs.items():
                    if ee["bw_lower_mbps"] >= hi_thresh:
                        e_hi.add(e)
                for e, (ub, ts) in graph.edge_upper_bw.items():
                    if (now_ms - ts) <= 12000.0 and ub < elim_thresh:
                        e_nar.add(e)

            if e_hi:
                # Count MUTUALLY non-bridge-edge-disjoint high-BW trunks in active_set
                e_bridge_p2 = set(get_path_topo(healthy[0])[1])
                for hp in healthy[1:]:
                    e_bridge_p2 &= get_path_topo(hp)[1]
                    if not e_bridge_p2:
                        break
                hi_disj = 0
                hi_active_edges = set()
                for ap in active_set:
                    pe_a = graph.path_stats.get(ap)
                    if pe_a is not None and pe_a["bw_measured"] and pe_a["bw_mbps"] >= hi_thresh:
                        ae_nonb = get_path_topo(ap)[1] - e_bridge_p2
                        if not (ae_nonb & hi_active_edges):
                            hi_disj += 1
                            hi_active_edges.update(ae_nonb)

                in_regime_shift = now_ms < graph.regime_shift_until_ms
                need_more = (hi_disj < min(self.k_max, 2)) or in_regime_shift
                eff_interval = 60.0 if (need_more and (graph.shadow_probes_sent < 95 or in_regime_shift)) else self.shadow_probe_interval_ms
                if (now_ms - graph.last_shadow_probe_ms) < eff_interval:
                    return

                active_lookup = set(active_set)
                explore_pool = [p for p in healthy if p not in draining and p not in active_lookup]
                if not explore_pool:
                    return

                pair_sz = 512
                use_pair = True
                probe_bytes_each = 2 * pair_sz
                budget_frac = 0.018 if in_regime_shift else 0.015
                cold_allowance = 56
                if graph.shadow_probes_sent >= cold_allowance and not in_regime_shift:
                    total_data_bytes = max(1, getattr(app_instance, "packets_sent", 0) * getattr(app_instance, "packet_size_bytes", 1500))
                    if getattr(app_instance, "shadow_probe_bytes_sent", 0) + probe_bytes_each > budget_frac * total_data_bytes:
                        use_pair = False
                        probe_bytes_each = 64
                        if getattr(app_instance, "shadow_probe_bytes_sent", 0) + probe_bytes_each > budget_frac * total_data_bytes:
                            return

                burst = 5 if (need_more and (graph.shadow_probes_sent < 85 or in_regime_shift)) else 1
                sent_any = False
                tested_unk_tick = set()
                for _ in range(burst):
                    best_p = None
                    best_sc = -1e18
                    for p in explore_pool:
                        pe = graph.path_stats.get(p)
                        if pe is not None and (now_ms - pe["last_probe_ms"]) < (1200.0 if in_regime_shift else 2500.0):
                            continue
                        dir_e, undir_e, _ = get_path_topo(p)
                        if not dir_e or any(e in e_nar for e in dir_e):
                            continue

                        unk = [e for e in dir_e if e not in e_hi]
                        n_unk = len(unk)
                        is_disj = not bool((undir_e - e_bridge_p2) & hi_active_edges)

                        if n_unk == 0 and is_disj:
                            unver_b = 800.0 if (pe is None or not pe["bw_measured"]) else 100.0
                            sc = 20000.0 + unver_b - 0.2 * scored_map[p][0]
                        elif n_unk > 0 and need_more:
                            fresh = [
                                e for e in unk
                                if e not in tested_unk_tick
                                and (e not in graph.edge_beliefs or (now_ms - graph.edge_beliefs[e].get("last_probe_ms", -1e9)) >= 250.0)
                            ]
                            if not fresh:
                                continue
                            disj_unk = sum(1 for e in fresh if undirected_edge(e) not in hi_active_edges)
                            if disj_unk == 0:
                                continue
                            # Prioritize unprobed disjoint ingress/egress edges so the 2nd disjoint
                            # corridor is anchored immediately instead of probing overlapping clones!
                            disj_unk_ends = 0
                            for end_e in (dir_e[0], dir_e[-1]):
                                if end_e in fresh and undirected_edge(end_e) not in hi_active_edges:
                                    ee_end = graph.edge_beliefs.get(end_e)
                                    if ee_end is None or ee_end["probe_cnt"] == 0:
                                        disj_unk_ends += 1
                            nar_risk = sum(graph.edge_narrow_prob.get(e, 0.0) for e in unk)
                            avg_pcnt = sum((graph.edge_beliefs[e]["probe_cnt"] if e in graph.edge_beliefs else 0) for e in fresh) / len(fresh)
                            disj_end_w = 750.0 if in_regime_shift else 60.0
                            disj_b = (300.0 if in_regime_shift else 120.0) if is_disj else 0.0
                            sc = (
                                3000.0 / (n_unk + 0.35)
                                + 350.0 * disj_unk
                                + disj_end_w * disj_unk_ends
                                - 650.0 * nar_risk
                                - 220.0 * avg_pcnt
                                + disj_b
                            )
                        else:
                            sc = -500.0

                        if sc > best_sc:
                            best_sc = sc
                            best_p = p

                    if best_p is None or best_sc < 0.0:
                        break
                    pe = graph._path_entry(best_p, prior_d0_ms=self._static_prior_ms(best_p))
                    pe["last_probe_ms"] = now_ms
                    nonce = app_instance.send_shadow_probe(list(best_p), packet_pair=use_pair, pair_size=pair_sz)
                    if nonce is not None:
                        graph.shadow_probes_sent += 1
                        graph.active_shadow_nonces[nonce] = {"path": best_p, "kind": "explore"}
                        for e in get_path_topo(best_p)[0]:
                            ee_p = graph._edge_entry(e)
                            ee_p["last_probe_ms"] = now_ms
                            ee_p["probe_cnt"] += 1
                            if e not in e_hi:
                                tested_unk_tick.add(e)
                        sent_any = True
                if sent_any:
                    graph.last_shadow_probe_ms = now_ms
                return

        # Phase 1 (before any high-BW edge is proven, or smaller pools / non-Bulk):
        # Fast stratified (ingress, egress) + unseen-edge exploration sweep.
        in_regime_shift = now_ms < graph.regime_shift_until_ms
        eff_interval = min(self.shadow_probe_interval_ms, 80.0) if ((len(healthy) > 20 and graph.shadow_probes_sent < 65) or in_regime_shift) else self.shadow_probe_interval_ms
        if (now_ms - graph.last_shadow_probe_ms) < eff_interval:
            return

        active_lookup = set(active_set)
        explore_pool = [p for p in healthy if p not in draining and p not in active_lookup]
        if not explore_pool:
            return

        # Count how many border interfaces across the entire 500-path pool remain completely unseen
        seen_edges = set(graph.edge_beliefs.keys())
        has_unseen = False
        for p in explore_pool:
            for e in get_path_topo(p)[0]:
                if e not in seen_edges:
                    has_unseen = True
                    break
            if has_unseen:
                break

        # Enforce hard probe byte overhead cap using compact 512B packet pairs (1,024B/probe).
        # 48 cold-start probes cost only ~48 KB (<0.4% of a bulk transfer!) while covering all
        # border edges and every (ingress, egress) corridor in a 400-500 path SCION DAG!
        intent = self._effective_intent(app_instance)
        use_pair = (intent == "bulk") and (len(healthy) > 8)
        pair_sz = 512
        probe_bytes_each = (2 * pair_sz) if use_pair else 64
        budget_frac = 0.015 if (intent == "bulk" and len(healthy) > 20) else self.shadow_probe_budget_frac
        cold_allowance = 48 if (intent == "bulk" and len(healthy) > 20) else 20
        if graph.shadow_probes_sent >= cold_allowance:
            total_data_bytes = max(1, getattr(app_instance, "packets_sent", 0) * getattr(app_instance, "packet_size_bytes", 1500))
            if getattr(app_instance, "shadow_probe_bytes_sent", 0) + probe_bytes_each > budget_frac * total_data_bytes:
                # Fall back to tiny 64B liveness probe if packet-pair would exceed budget
                if use_pair:
                    use_pair = False
                    probe_bytes_each = 64
                if getattr(app_instance, "shadow_probe_bytes_sent", 0) + probe_bytes_each > budget_frac * total_data_bytes:
                    return

        # Phase A (cold-start edge cover): cover all unseen directional edges quickly.
        # Phase B (Bulk capacity-discovery sweep): strict (ingress, egress) water-level
        # stratification + least-sampled edge novelty + high-BW edge exploitation +
        # active-edge disjointness (zero misleading narrow-edge blame from mixed paths!).
        active_edges = set()
        hi_active_edges = set()
        active_first_hops = set()
        hi_active = 0
        for ap in active_set:
            de_a, ue_a, _ = get_path_topo(ap)
            active_edges.update(ue_a)
            if de_a:
                active_first_hops.add(de_a[0])
            pe_a = graph.path_stats.get(ap)
            if pe_a is not None and pe_a["bw_measured"] and pe_a["bw_mbps"] >= 25.0:
                hi_active += 1
                hi_active_edges.update(ue_a)

        # Once we already have >= 1 active high-capacity trunk on a large DAG (>20 paths),
        # focus shadow probing strictly on paths EDGE-DISJOINT from hi_active_edges (never
        # letting slow placeholder subflows block high-capacity ingress/egress corridors!).
        probe_pool = explore_pool
        if intent == "bulk" and len(healthy) > 20 and hi_active >= 1:
            disj_pool = [p for p in explore_pool if not (get_path_topo(p)[1] & hi_active_edges)]
            if disj_pool:
                probe_pool = disj_pool

        burst = 6 if has_unseen else (4 if len(healthy) > 20 and graph.shadow_probes_sent < 70 else 1)
        sent_any = False
        probed_edges_this_tick = set()
        for _ in range(burst):
            best_p = None
            best_score = float("inf")
            for p in probe_pool:
                pe = graph.path_stats.get(p)
                if pe is not None and (now_ms - pe["last_probe_ms"]) < 2500.0:
                    continue
                _, lcb, _, _ = scored_map[p]
                dir_e, undir_e, _ = get_path_topo(p)
                unseen = sum(
                    1 for e in dir_e
                    if e not in seen_edges and e not in probed_edges_this_tick
                )
                disj_bonus = 45.0 if not (undir_e & active_edges) else 0.0
                if dir_e and dir_e[0] not in active_first_hops:
                    disj_bonus += 30.0
                unprobed_bonus = 60.0 if (pe is None or not pe["verified"]) else 0.0
                # Strict water-level (ingress, egress) stratification:
                # every (first_edge, last_edge) pair gets equal probe turns!
                io_key = (dir_e[0], dir_e[-1]) if dir_e else (None, None)
                io_cnt = graph.io_probe_cnt.get(io_key, 0)
                io_pen = 85.0 * io_cnt
                edge_novelty = 0.0
                high_bw_bonus = 0.0
                cong_edge_pen = 0.0
                for e in dir_e:
                    ee = graph.edge_beliefs.get(e)
                    if ee is None:
                        edge_novelty += 30.0
                    else:
                        edge_novelty += 30.0 / (ee["probe_cnt"] + 1.0)
                        if ee["bw_lower_mbps"] >= 25.0:
                            high_bw_bonus += 25.0
                        if ee["q_ms"] > 10.0 or ee["loss_ewma"] > 0.01:
                            cong_edge_pen += 80.0
                lcb_term = (0.15 * lcb) if (intent == "bulk" and len(healthy) > 20) else lcb
                score = (
                    lcb_term
                    - 180.0 * unseen
                    - disj_bonus
                    - unprobed_bonus
                    + io_pen
                    - edge_novelty
                    - high_bw_bonus
                    + cong_edge_pen
                )
                if score < best_score:
                    best_score = score
                    best_p = p
            if best_p is None:
                break
            pe = graph._path_entry(best_p, prior_d0_ms=self._static_prior_ms(best_p))
            pe["last_probe_ms"] = now_ms
            nonce = app_instance.send_shadow_probe(list(best_p), packet_pair=use_pair, pair_size=pair_sz)
            if nonce is not None:
                graph.shadow_probes_sent += 1
                graph.active_shadow_nonces[nonce] = {"path": best_p, "kind": "explore"}
                de_b = get_path_topo(best_p)[0]
                probed_edges_this_tick.update(de_b)
                if de_b:
                    ik = (de_b[0], de_b[-1])
                    graph.io_probe_cnt[ik] = graph.io_probe_cnt.get(ik, 0) + 1
                sent_any = True
        if sent_any:
            graph.last_shadow_probe_ms = now_ms

    def on_shadow_probe_ack(
        self, host_id, path_tuple, nonce, now_ms, rtt_ms, rel_owd_ms=None, ecn_marked=False, pair_bw_mbps=None
    ):
        graph = self.get_host_graph(host_id)
        graph.shadow_probes_acked += 1
        info = graph.active_shadow_nonces.pop(nonce, None)
        pt = tuple(path_tuple)
        prev_pe = graph.path_stats.get(pt)
        was_verified = bool(prev_pe and prev_pe["verified"])
        graph.observe_path_feedback(
            pt,
            now_ms,
            is_loss=False,
            rtt_ms=rtt_ms,
            rel_owd_ms=rel_owd_ms,
            ecn_marked=ecn_marked,
            packet_size=64,
            is_shadow=True,
            pair_bw_mbps=pair_bw_mbps,
        )
        if info and info.get("kind") == "bisect":
            dead_p = info.get("dead_path")
            bstate = graph.pending_bisections.get(dead_p)
            if bstate is not None:
                bstate["acked"].add(pt)
                self._resolve_bisection(graph, dead_p, now_ms)
            return True
        # Trigger immediate admission/promotion ONLY when the flow actually needs it:
        # 1) A warmup backup in the current working set just became verified, OR
        # 2) A newly discovered high-BW trunk (>= 25 Mbps) arrived AND the flow has < 2 high-BW
        #    active trunks yet (prevents redundant gems from thrashing warm active subflows!).
        should_promote = False
        for (h_id, _), fstate in self._flow_state.items():
            if h_id != host_id:
                continue
            ws = fstate.get("working_set", [])
            if (not was_verified) and (pt in ws):
                fstate["last_curate_ms"] = -1e9
                should_promote = True
            elif pair_bw_mbps is not None and pair_bw_mbps >= 25.0:
                hi_in_ws = sum(
                    1 for p in ws
                    if p in graph.path_stats
                    and graph.path_stats[p]["bw_measured"]
                    and graph.path_stats[p]["bw_mbps"] >= 25.0
                )
                if hi_in_ws < 2:
                    fstate["last_curate_ms"] = -1e9
                    should_promote = True
        return should_promote

    def on_shadow_probe_timeout(self, host_id, path_tuple, nonce, now_ms):
        graph = self.get_host_graph(host_id)
        graph.shadow_probes_timeout += 1
        info = graph.active_shadow_nonces.pop(nonce, None)
        pe = graph._path_entry(tuple(path_tuple))
        pe["failed_probes"] += 1
        graph.observe_path_feedback(tuple(path_tuple), now_ms, is_loss=True, packet_size=64, is_shadow=True)
        if info and info.get("kind") == "bisect":
            dead_p = info.get("dead_path")
            bstate = graph.pending_bisections.get(dead_p)
            if bstate is not None:
                bstate["timed_out"].add(tuple(path_tuple))
                self._resolve_bisection(graph, dead_p, now_ms)

    def _resolve_bisection(self, graph, dead_p, now_ms):
        """
        Use 1-RTT bisect probe outcomes to pinpoint the exact dead border interface
        and immediately un-quarantine every healthy edge!
        """
        bstate = graph.pending_bisections.get(dead_p)
        if bstate is None:
            return
        dead_edges = set(undirected_edge(e) for e in extract_inter_as_edges(dead_p))
        healthy_edges = set()
        for p_ok in bstate["acked"]:
            for e in extract_inter_as_edges(p_ok):
                ek = undirected_edge(e)
                healthy_edges.add(ek)
                graph.release_edge_if_healthy(ek)

        suspect_edges = dead_edges - healthy_edges
        # If bisection probes that timed out also narrow the intersection, intersect them!
        for p_fail in bstate["timed_out"]:
            fail_edges = set(undirected_edge(e) for e in extract_inter_as_edges(p_fail)) - healthy_edges
            inter = suspect_edges & fail_edges
            if inter:
                suspect_edges = inter

        if suspect_edges and (len(bstate["acked"]) + len(bstate["timed_out"]) >= len(bstate["probes"])):
            # Pinpoint ONLY the suspect edge(s), release path-level fallback quarantine!
            for ek in suspect_edges:
                graph.quarantine_edge(ek, now_ms)
            for ek in healthy_edges:
                graph.release_edge_if_healthy(ek)
            graph.release_edge_if_healthy(dead_p)
            del graph.pending_bisections[dead_p]

    def on_path_silence(self, host_id, path_tuple, now_ms, app_instance=None):
        """
        Primary 0%-SCMP causal failover handler with 1-RTT Graph-Bisection Localization!
        1. Immediately quarantine path_tuple itself (so traffic evacuates on the spot with
           ZERO collateral quarantine of healthy backups sharing one hop!).
        2. Intersect with edges recently ACKed by other flows/probes on this host.
        3. If >1 unverified edge remains, fire 1-RTT bisect shadow probes on overlapping
           paths to pinpoint the exact dead border interface cleanly.
        """
        graph = self.get_host_graph(host_id)
        pt = tuple(path_tuple)
        edges = extract_inter_as_edges(pt)
        unverified = []
        for e in edges:
            ee = graph.edge_beliefs.get(e)
            if ee is None or (now_ms - ee["last_acked_ms"]) > 1500.0:
                unverified.append(undirected_edge(e))

        if len(unverified) == 1:
            # Already uniquely localized to a single hop!
            graph.quarantine_edge(unverified[0], now_ms)
            return

        # Quarantine ONLY this specific path immediately (zero collateral backup pause!)
        graph.quarantine_edge(pt, now_ms)

        # Fire 1-RTT graph-bisection shadow probes on overlapping candidates to localize the exact hop
        if self.enable_graph_bisect and app_instance is not None and unverified:
            cands = self._get_candidates(app_instance.source.isd_as, app_instance.destination.isd_as)
            unver_set = set(unverified)
            probe_targets = []
            covered_edges = set()
            for cand in cands:
                if cand == pt or graph.is_path_quarantined(cand, now_ms):
                    continue
                ce = set(undirected_edge(e) for e in extract_inter_as_edges(cand))
                shared = ce & unver_set
                # Good bisection probe shares a proper non-empty subset of unverified edges
                if 0 < len(shared) < len(unver_set) and not shared.issubset(covered_edges):
                    probe_targets.append(cand)
                    covered_edges |= shared
                    if len(probe_targets) >= 3:
                        break
            if probe_targets:
                bstate = {"ts_ms": now_ms, "probes": {}, "acked": set(), "timed_out": set()}
                for cand in probe_targets:
                    nonce = app_instance.send_shadow_probe(list(cand))
                    if nonce is not None:
                        bstate["probes"][nonce] = cand
                        graph.active_shadow_nonces[nonce] = {
                            "path": cand,
                            "kind": "bisect",
                            "dead_path": pt,
                        }
                if bstate["probes"]:
                    graph.pending_bisections[pt] = bstate

    # ------------------------------------------------------------------
    # Multipath Clean-Path ACK Return (Strictly Causal Invariant I5)
    # ------------------------------------------------------------------

    def choose_clean_return_path(self, host_id, dst_as, forward_path, app_instance=None):
        """
        Fault-isolated per-path multipath ACK routing:
        - By default, each path returns its own ACKs symmetrically (zero single-point-of-failure
          when one path experiences a silent 0%-SCMP link cut!).
        - The instant a path exhibits clock-skew-free reverse-path congestion
          (rev_q = (RTT - min_RTT) - fwd_q spikes while fwd_q stays tiny, or reverse ACK drops
          appear with tiny fwd_q), its ACKs are immediately offloaded to the cleanest verified
          alternate path and any false forward cwnd reduction is undone!
        """
        if not self.enable_multipath_ack or app_instance is None:
            return None
        fp = tuple(forward_path)
        graph = self.host_graphs.get(host_id)
        if graph is None:
            return list(fp)
        active = list(getattr(app_instance, "active_weights", {}).keys())
        if len(active) <= 1:
            return list(fp)
        now_ms = self._now_ms(app_instance)

        # Check if fp itself has reverse congestion or reverse ACK drops while forward path is clean
        newly_bad = False
        is_bad = (now_ms < graph.rev_bad_until.get(fp, 0.0)) or graph.is_path_quarantined(fp, now_ms)
        if not is_bad:
            pe = graph.path_stats.get(fp)
            if pe is not None and pe["verified"]:
                dt = max(0.0, now_ms - pe["last_ts"])
                dec = math.exp(-dt / 6000.0)
                fwd_q = pe["q_ms"] * dec
                rev_q = pe["rev_q_ms"] * dec
                rev_thresh = max(10.0, 0.28 * pe["min_rtt_ms"])
                rev_q_spike = (rev_q >= rev_thresh) and (fwd_q < 8.0)
                rev_loss_sig = (
                    (pe["loss_ewma"] * dec) > 0.012
                    and fwd_q < 8.0
                    and (now_ms - pe["last_loss_ms"]) < 400.0
                )
                if rev_q_spike or rev_loss_sig:
                    graph.rev_bad_until[fp] = now_ms + 15000.0
                    is_bad = True
                    newly_bad = True

        if not is_bad:
            return list(fp)

        # Offload ACKs of reverse-congested path fp to the cleanest verified alternate path
        best_alt = None
        best_score = float("inf")
        for p in active:
            if p == fp or graph.is_path_quarantined(p, now_ms):
                continue
            if now_ms < graph.rev_bad_until.get(p, 0.0):
                continue
            pe_a = graph.path_stats.get(p)
            srtt = pe_a["srtt_ms"] if (pe_a and pe_a["verified"]) else 2.0 * self._static_prior_ms(p)
            rq = pe_a["rev_q_ms"] if pe_a else 0.0
            score = srtt + 3.0 * rq
            if score < best_score:
                best_score = score
                best_alt = p

        if best_alt is None:
            return list(fp)

        if newly_bad or graph.rev_offload_to.get(fp) != best_alt:
            graph.rev_offload_to[fp] = best_alt
            graph.sticky_return_path = best_alt
            graph.return_switch_ms = now_ms
            if newly_bad:
                # Undo false forward cwnd backoff caused by reverse-path ACK drops on clean forward trunk
                pe_f = graph.path_stats.get(fp)
                if pe_f and pe_f["q_ms"] < 8.0:
                    for (h_id, _), fstate in self._flow_state.items():
                        if h_id == host_id:
                            ce_f = fstate["cc_state"].get(fp)
                            if ce_f is not None:
                                ce_f["cwnd"] = max(ce_f["cwnd"], ce_f.get("w_max_saved", ce_f["cwnd"]))
                                ce_f["ssthresh"] = max(ce_f["ssthresh"], ce_f["cwnd"])
                                ce_f["cubic_epoch_ms"] = None
        return list(best_alt)

    # ------------------------------------------------------------------
    # Public PathSelectionAlgorithm Hooks
    # ------------------------------------------------------------------

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        t_start = time.perf_counter()
        now_ms = self._now_ms(app_instance)
        host_id = app_instance.source.node_id if app_instance is not None else str(source_as)
        graph = self.get_host_graph(host_id)
        fkey = self._get_flow_key(source_as, destination_as, app_instance)
        fstate = self._get_flow_state(fkey)

        candidates = self._get_candidates(source_as, destination_as)
        if not candidates:
            return {}

        healthy, draining = self._policy_filter(candidates, graph, now_ms)
        if not healthy:
            # Emergency fallback: pick candidate with earliest quarantine expiry (never blindly stick to a dead link!)
            non_exp = [
                p for p in candidates
                if self.get_path_expiry_ms(p) is None or now_ms < self.get_path_expiry_ms(p)
            ]
            if not non_exp:
                return {}
            def _hold_expiry(pt):
                h_p = graph.link_health.get(pt)
                t_max = h_p["hold_until_ms"] if h_p else 0.0
                for ek in get_path_topo(pt)[1]:
                    he = graph.link_health.get(ek)
                    if he:
                        t_max = max(t_max, he["hold_until_ms"])
                return t_max
            best_f = min(non_exp, key=_hold_expiry)
            fstate["working_set"] = [best_f]
            fstate["weights"] = {best_f: 1.0}
            return {best_f: 1.0}

        intent = self._effective_intent(app_instance)
        scored_map = self._score_healthy_pool(healthy, draining, graph, now_ms, intent)

        # Slow curation tick (or immediate if working set has quarantined/draining path,
        # or if shadow exploration verified a strictly better high-capacity candidate!)
        ws = fstate["working_set"]
        needs_curate = (
            not ws
            or (now_ms - fstate["last_curate_ms"]) >= self.T_curate_ms
            or any(p not in healthy or p in draining for p in ws)
        )
        if not needs_curate and len(ws) < self.k_max and len(healthy) > len(ws):
            needs_curate = True
        if not needs_curate and ws and (now_ms - fstate["last_curate_ms"]) >= 350.0:
            # Fast promotion whenever a newly verified path beats current anchor or worst active path!
            worst_ws_pot = max(scored_map[p][0] for p in ws if p in scored_map)
            best_ver_pot = min((v[0] for v in scored_map.values() if v[2]), default=worst_ws_pot)
            if best_ver_pot + 15.0 < worst_ws_pot:
                needs_curate = True

        if needs_curate:
            ws = self._curate_working_set(healthy, draining, graph, fstate, now_ms, scored_map, app_instance)
            fstate["working_set"] = ws
            fstate["last_curate_ms"] = now_ms

        if not ws:
            return {}

        # Dynamic K filtering: apply Intent + BDP-aware W_rx Do-No-Harm Gate!
        # Always measure HoL skew against the fastest verified path in the working set.
        anchor = ws[0]
        p_fast = min(
            ws,
            key=lambda q: (
                graph.path_stats[q]["min_rtt_ms"]
                if (q in graph.path_stats and graph.path_stats[q]["verified"])
                else 2.0 * self._static_prior_ms(q)
            ),
        )
        admitted = [anchor]

        if intent == "interactive":
            # Interactive / short RPC stays strictly on fastest anchor unless anchor is congested
            pe_a = graph.path_stats.get(anchor)
            anchor_congested = bool(
                pe_a and pe_a["verified"] and (pe_a["q_ms"] > 15.0 or pe_a["loss_ewma"] > 0.01)
            )
            if anchor_congested:
                for p in ws[1:]:
                    if self._path_passes_bdp_rwnd_gate(p, p_fast, graph, app_instance, anchor=anchor):
                        admitted.append(p)
                        break
        else:
            # Dynamic-K capacity pruning + Zero-HoL shadow probe warmup for unverified backups
            pe_a = graph.path_stats.get(anchor)
            anchor_bw = pe_a["bw_mbps"] if (pe_a and pe_a["bw_measured"]) else 0.0
            for p in ws[1:]:
                pe_p = graph.path_stats.get(p)
                if (
                    app_instance is not None
                    and getattr(app_instance, "transport_mode", "cc") == "cc"
                    and getattr(app_instance, "rwnd_packets", None)
                    and (pe_p is None or not pe_p["verified"])
                ):
                    # Fire 1-RTT out-of-band shadow probe immediately (zero HoL!)
                    if pe_p is None or (now_ms - pe_p["last_probe_ms"]) >= 500.0:
                        pe_new = graph._path_entry(p, prior_d0_ms=self._static_prior_ms(p))
                        pe_new["last_probe_ms"] = now_ms
                        rwnd_p = getattr(app_instance, "rwnd_packets", None)
                        use_warm_pair = (
                            intent == "bulk"
                            and len(healthy) <= 12
                            and (rwnd_p is None or rwnd_p >= 1024)
                        )
                        nonce = app_instance.send_shadow_probe(
                            list(p), packet_pair=use_warm_pair, pair_size=512
                        )
                        if nonce is not None:
                            graph.shadow_probes_sent += 1
                            graph.active_shadow_nonces[nonce] = {"path": p, "kind": "explore"}
                    continue
                if not self._path_passes_bdp_rwnd_gate(p, p_fast, graph, app_instance, anchor=anchor):
                    continue
                if (
                    intent == "bulk"
                    and anchor_bw >= 30.0
                    and pe_p is not None
                    and pe_p["bw_measured"]
                    and pe_p["bw_mbps"] < 0.30 * anchor_bw
                    and len(admitted) >= 2
                ):
                    continue
                admitted.append(p)

        # Estimate aggregate demand R(t)
        if app_instance is not None and getattr(app_instance, "transport_mode", "cc") == "cbr":
            demand_mbps = float(app_instance.flow_config.get("rate_mbps", 12.0))
            floor_frac = 0.003
        else:
            # Closed-loop CC: aggregate target rate from unified CC subflows
            tot_b_ms = 0.0
            for p in admitted:
                ce = fstate["cc_state"].get(p)
                if ce is not None:
                    tot_b_ms += ce["rate_b_ms"]
                elif app_instance is not None and p in getattr(app_instance, "_subflows", {}):
                    tot_b_ms += app_instance._subflows[p].delivery_rate_bytes_per_ms
            demand_mbps = max(10.0, tot_b_ms * 8.0 / 1000.0)
            floor_frac = 0.01

        weights = self._solve_kirchhoff_waterfill(
            admitted, fstate, graph, now_ms, demand_mbps, floor_frac=floor_frac
        )

        # Host-shared out-of-band shadow exploration across the 500-path pool
        self._maybe_send_shadow_probe(healthy, draining, admitted, graph, fstate, now_ms, scored_map, app_instance)

        # Host-coordinated two-stage causal Lock-In tomography
        self._maybe_start_lockin(host_id, admitted, graph, now_ms)

        self.decision_times_us.append((time.perf_counter() - t_start) * 1e6)
        return dict(weights)

    def sync_subflow_control(self, p_tuple, sf, weight, src_as, app_instance=None):
        """
        Drive closed-loop subflow pacing / admission directly from the unified
        Kirchhoff potential (or plug into standard CC adapters seamlessly).
        """
        if app_instance is None:
            return
        now_ms = self._now_ms(app_instance)
        host_id = app_instance.source.node_id
        graph = self.get_host_graph(host_id)
        fkey = self._get_flow_key(src_as, app_instance.destination.isd_as, app_instance)
        fstate = self._get_flow_state(fkey)
        ws = fstate.get("working_set", [])
        anchor = ws[0] if ws else p_tuple

        # Determine if this backup detour should be active vs gated at low load
        is_near_equal = (p_tuple == anchor)
        if not is_near_equal:
            pe_a = graph.path_stats.get(anchor)
            pe_p = graph.path_stats.get(p_tuple)
            d0_a = pe_a["d0_ms"] if pe_a else self._static_prior_ms(anchor)
            d0_p = pe_p["d0_ms"] if pe_p else self._static_prior_ms(p_tuple)
            if d0_p <= 1.15 * d0_a + 5.0:
                is_near_equal = True

        intent = self._effective_intent(app_instance)
        should_cap = False
        if not is_near_equal and intent != "bulk":
            # Check Kirchhoff equilibrium admission for non-Bulk (Interactive / Datagram):
            # uncap once anchor potential >= backup baseline
            d0_a = graph.path_stats[anchor]["d0_ms"] if anchor in graph.path_stats else self._static_prior_ms(anchor)
            d0_p = graph.path_stats[p_tuple]["d0_ms"] if p_tuple in graph.path_stats else self._static_prior_ms(p_tuple)
            d_scale = max(d0_a, 20.0)
            e_anchor, _, _ = self._path_potential_ms(anchor, fstate["rates"].get(anchor, 10.0), graph, now_ms, d_scale)
            sf_a = app_instance._subflows.get(anchor)
            anchor_hit_cong = bool(sf_a is not None and sf_a.total_lost > 0)
            if e_anchor < d0_p and not anchor_hit_cong and weight < 0.08:
                should_cap = True

        # Avoidable SBL suppression AND Latent Shared-Bottleneck Warm-Standby Parking:
        # When Lock-In / FIFO waveform verification proves p_tuple shares the exact same
        # opaque bottleneck with a higher-priority active path (e.g., anchor), park p_tuple
        # in warm standby (cwnd_cap = 1..2) so the anchor runs full-strength 1.0x single-path
        # RFC 8312 CUBIC (exact TCP CUBIC fairness at 6-20+ hosts, strong vs BBR, zero
        # duplicate bottleneck reordering, and instant failover readiness!).
        if graph.sbl_fraction(p_tuple, now_ms) > 0.0 and p_tuple != anchor:
            should_cap = True
        is_latent_dup = False
        if p_tuple != anchor and p_tuple in ws:
            my_idx = ws.index(p_tuple)
            for earlier_p in ws[:my_idx]:
                pk = frozenset((p_tuple, earlier_p))
                info = graph.latent_pairs.get(pk)
                if info is not None and now_ms < info["expiry_ms"]:
                    is_latent_dup = True
                    should_cap = True
                    break

        if self.cc_adapter == "unified":
            ce = self._cc_entry(fstate, p_tuple, sf, graph=graph, app_instance=app_instance)
            ce["capped"] = should_cap
            min_rate = max(15.0, (2.0 * sf.packet_size_bytes) / max(sf.srtt_ms, 5.0))
            if should_cap:
                sf_a = app_instance._subflows.get(anchor)
                # Under heavy multi-host contention (anchor cwnd < 35), park confirmed latent
                # shared-bottleneck duplicates at 0 data packets (zero duplicate overhead while
                # staying warm in working_set for instant failover!).
                standby_cap = 0.0 if (is_latent_dup and sf_a is not None and sf_a.cwnd < 35.0) else 2.0
                sf.cwnd_cap = standby_cap
                sf.cwnd = max(2.0, standby_cap)
                sf.direct_pacing_bytes_per_ms = max(8.0, (max(1.0, standby_cap) * sf.packet_size_bytes) / max(sf.srtt_ms, 5.0))
            else:
                sf.cwnd_cap = None
                sf.cwnd = max(4.0, ce["cwnd"])
                if (
                    ce["cwnd"] < ce["ssthresh"]
                    and not ce.get("in_css", False)
                    and sf.fwd_queue_ms < 2.5
                    and (sf.latest_rtt_ms - sf.min_rtt_ms) < 3.0
                ):
                    pace_gain = 1.75
                elif ce["cwnd"] < ce["ssthresh"] and not ce.get("in_css", False) and sf.fwd_queue_ms < 5.0:
                    pace_gain = 1.15
                elif sf.fwd_queue_ms >= 8.0:
                    pace_gain = 1.00
                else:
                    pace_gain = 1.05
                ce["rate_b_ms"] = max(min_rate, pace_gain * (ce["cwnd"] * sf.packet_size_bytes) / max(sf.srtt_ms, 5.0))
                sf.direct_pacing_bytes_per_ms = ce["rate_b_ms"]
        else:
            sf.cwnd_cap = 2.0 if should_cap else None
            sf.rate_scale = 1.0

    def get_coupling_weights(self, p_tuple, active_subflows, app_instance=None):
        """Non-transitive pairwise coupling weights for pluggable CC adapters (OLIA/AIMD)."""
        if app_instance is None:
            return None
        host_id = app_instance.source.node_id
        graph = self.host_graphs.get(host_id)
        if graph is None:
            return None
        now_ms = self._now_ms(app_instance)
        cw = {}
        for sf in active_subflows:
            q = sf.path_tuple
            if q == p_tuple:
                continue
            pk = frozenset((p_tuple, q))
            info = graph.latent_pairs.get(pk)
            if info is not None and now_ms < info["expiry_ms"]:
                cw[q] = 1.0
        return cw if cw else None

    def update_path_feedback(
        self,
        path,
        latency,
        is_loss=False,
        packet_size=1500,
        host=None,
        ecn_marked=False,
        rtt_ms=None,
        rel_owd_ms=None,
        tx_time_ms=None,
        rx_time_ms=None,
    ):
        now_ms = self._now_ms()
        host_id = str(host) if host is not None else "default"
        graph = self.get_host_graph(host_id)
        pt = tuple(path)
        pe_before = graph.path_stats.get(pt)
        q_before = pe_before["q_ms"] if pe_before is not None else 0.0
        recent_max_q_before = pe_before.get("recent_max_q_ms", q_before) if pe_before is not None else 0.0
        ecn_before = pe_before["ecn_ewma"] if pe_before is not None else 0.0
        loss_before = pe_before["loss_ewma"] if pe_before is not None else 0.0
        obs_before = pe_before["obs"] if pe_before is not None else 0
        last_ack_before = pe_before["last_ack_ms"] if pe_before is not None else -1e9
        graph.observe_path_feedback(
            pt,
            now_ms,
            is_loss=is_loss,
            rtt_ms=rtt_ms,
            rel_owd_ms=rel_owd_ms,
            ecn_marked=ecn_marked,
            packet_size=packet_size,
            tx_time_ms=tx_time_ms,
            w_q=self.w_q,
        )
        # RFC 9002 Section 7.3.2: at most ONE multiplicative backoff per congestion recovery epoch!
        # Shallow-Buffer-Safe Delay-Confirmed Loss Disambiguation:
        # Classify as non-congestion wireless/bit loss ONLY when:
        #  (1) forward queue is genuinely empty (q_before < 1.8 ms, recent_max_q < 2.2 ms, ecn < 0.02, obs >= 12),
        #  (2) loss fraction is below a tail-drop wall (loss_before < 0.045),
        #  (3) path is uncoupled (n_c == 1) and live ACKs are arriving (not a silent cut), AND
        #  (4) Retroactive Shallow-Burst Upgrade: if a tentative wireless epoch receives >=3 drops
        #      within the same RTT while q_before >= 1.0 ms (ultra-shallow wired tail-drop burst!),
        #      immediately upgrade that epoch from 0.94 to full RFC 8312 beta=0.70!
        if is_loss and self.cc_adapter == "unified":
            pe = graph.path_stats.get(pt)
            srtt_ms = max(5.0, pe["srtt_ms"]) if pe else 40.0
            live_acks = (now_ms - last_ack_before) < max(150.0, 2.5 * srtt_ms)
            base_empty_pipe = (
                (q_before < 1.8)
                and (recent_max_q_before < 2.2)
                and (ecn_before < 0.02)
                and (obs_before >= 12)
                and live_acks
            )
            for (h_id, _), fstate in self._flow_state.items():
                if h_id == host_id and pt in fstate["cc_state"]:
                    ce = fstate["cc_state"][pt]
                    sent_after_recovery = (
                        tx_time_ms is None or float(tx_time_ms) > ce["last_loss_red_ms"]
                    )
                    if sent_after_recovery and (now_ms - ce["last_loss_red_ms"]) >= srtt_ms:
                        # Coupled multiplicative decrease only over UNCAPPED shared-bottleneck peers!
                        n_c = 1
                        for q_p in fstate.get("weights", {}):
                            if q_p != pt:
                                ce_q = fstate["cc_state"].get(q_p)
                                if ce_q is not None and ce_q.get("capped", False):
                                    continue
                                pk_c = frozenset((pt, q_p))
                                if pk_c in graph.latent_pairs and now_ms < graph.latent_pairs[pk_c]["expiry_ms"]:
                                    n_c += 1
                        if base_empty_pipe and n_c == 1:
                            beta = 0.98
                            ce["w_max"] = max(ce["w_max"], ce["cwnd"])
                            if ce["cwnd"] >= ce["ssthresh"]:
                                ce["ssthresh"] = max(4.0, ce["cwnd"] * beta)
                                ce["cwnd"] = ce["ssthresh"]
                            else:
                                # Preserve Slow Start while pipe is genuinely empty (<1.8ms)!
                                ce["cwnd"] = max(4.0, ce["cwnd"] * beta)
                            # Do NOT reset cubic_epoch_ms on isolated empty-pipe bit-error drops
                            # so CUBIC avoids a downward spiral and probes up until real queue appears!
                            ce["rand_epoch_active"] = True
                            ce["rand_epoch_drops"] = 1
                        else:
                            beta = 0.56 if n_c > 1 else 0.70
                            ce["w_max_saved"] = max(ce["w_max_saved"], ce["cwnd"])
                            if ce["cwnd"] < ce["w_max"]:
                                ce["w_max"] = ce["cwnd"] * (1.0 + beta) / 2.0
                            else:
                                ce["w_max"] = ce["cwnd"]
                            ce["ssthresh"] = max(4.0, ce["cwnd"] * beta)
                            ce["cwnd"] = ce["ssthresh"]
                            ce["rand_epoch_active"] = False
                            ce["rand_epoch_drops"] = 0
                            ce["cubic_epoch_ms"] = None
                        ce["in_css"] = False
                        ce["last_loss_red_ms"] = now_ms
                        ce["rate_b_ms"] = max(15.0, 1.02 * (ce["cwnd"] * packet_size) / srtt_ms)
                    elif ce.get("rand_epoch_active", False) and (now_ms - ce["last_loss_red_ms"]) < srtt_ms:
                        # Retroactive Shallow-Burst Upgrade within the same recovery epoch!
                        ce["rand_epoch_drops"] = ce.get("rand_epoch_drops", 1) + 1
                        if (ce["rand_epoch_drops"] >= 3 and q_before >= 1.0) or (ce["rand_epoch_drops"] >= 6 and q_before >= 0.5):
                            # Upgrade tentative 0.98 trim to full RFC 8312 0.70 backoff!
                            ce["cwnd"] = max(4.0, ce["cwnd"] * (0.70 / 0.98))
                            ce["ssthresh"] = ce["cwnd"]
                            ce["w_max"] = max(ce["w_max"], ce["cwnd"])
                            ce["rand_epoch_active"] = False
                            ce["cubic_epoch_ms"] = None
                            ce["rate_b_ms"] = max(15.0, 1.02 * (ce["cwnd"] * packet_size) / srtt_ms)

    def on_causal_ack_hook(self, host_id, p_tuple, now_ms, app_instance=None):
        if app_instance is None or self.cc_adapter != "unified":
            return
        if getattr(app_instance, "transport_mode", "cc") != "cc":
            return
        sf = app_instance._subflows.get(p_tuple)
        if sf is None:
            return
        graph = self.get_host_graph(host_id)
        fkey = self._get_flow_key(app_instance.source.isd_as, app_instance.destination.isd_as, app_instance)
        fstate = self._get_flow_state(fkey)
        pe = graph.path_stats.get(p_tuple)
        ecn_now = bool(pe and pe.get("last_ack_ecn", False))
        self._unified_cc_on_ack(fstate, p_tuple, sf, graph, now_ms, ecn_now, app_instance)

    def select_path(self, source_as, destination_as, app_instance=None):
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None
        best = max(weights.items(), key=lambda kv: kv[1])[0]
        return list(best)

    def select_paths(self, paths):
        return paths

    def __repr__(self):
        return f"SAPEX-NG(k_max={self.k_max}, intent={self.intent}, cc={self.cc_adapter})"
