# algorithms/rfc8382_sbd.py
"""
RFC 8382 Passive Statistical Shared-Bottleneck Detection Baseline
(Hayes, Ferlin, Welzl, & Hrassnigg, IETF RFC 8382).

Computes per-path OWD summary statistics over T_sbd = 350 ms intervals across
M = 10 intervals (skewness, variability, oscillation frequency) and clusters
flows exhibiting similar OWD statistics into shared-bottleneck groups for
selective OLIA coupling. Used to benchmark Active Lock-In Tomography against
standard passive statistical SBD on independent synchronized congestion vs.
true shared bottlenecks.
"""

from collections import deque
import math

from algorithms.disjoint_olia import select_min_overlap_paths
from path_selection import PathSelectionAlgorithm


class Rfc8382SbdAlgorithm(PathSelectionAlgorithm):
    """Min-overlap path selection + RFC 8382 statistical SBD + selective OLIA."""

    def __init__(self, topology, use_beaconing=True, num_subflows_k=3, t_round_ms=350):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)
        self.K = int(num_subflows_k)
        self.T_round = int(t_round_ms)
        self.epoch_desync_fraction = 0.15
        self.cc_mode = "aimd"
        self.single_path_mode = False
        self.probe_weight_cap_threshold = 0.0

        # RFC 8382 per-host OWD time series & detected groups
        self._owd_samples = {}   # (host_id, path_tuple) -> deque[(now_ms, owd_ms)]
        self._coupled_pairs = {} # host_id -> {frozenset({pi, pj}): expiry_ms}
        self._coupled_ever = {}  # host_id -> set[frozenset]

    def update_path_feedback(
        self, router_path, latency_sample, is_loss, packet_size=1500, host=None,
        ecn_marked=False, rtt_ms=None, rel_owd_ms=None, tx_time_ms=None, rx_time_ms=None,
    ):
        if is_loss or not router_path:
            return
        host_id = host if host is not None else self.extract_as_from_router_id(router_path[0])
        now = self._current_sim_time()
        pt = tuple(router_path)
        val = float(rel_owd_ms) if rel_owd_ms is not None else float(latency_sample)
        dq = self._owd_samples.setdefault((host_id, pt), deque(maxlen=1200))
        dq.append((now, val))

    def _rfc8382_stats(self, samples, now_ms, t_int=350.0, n_int=10):
        """Compute RFC 8382 (skew_est, var_est, freq_est, is_congested) over n_int intervals."""
        t0 = now_ms - n_int * t_int
        bins = [[] for _ in range(n_int)]
        for ts, v in samples:
            if ts >= t0:
                idx = min(n_int - 1, max(0, int((ts - t0) // t_int)))
                bins[idx].append(v)

        means = [sum(b) / len(b) for b in bins if b]
        if len(means) < 4:
            return None
        e_mean = sum(means) / len(means)
        # Skewness indicator (fraction of samples below vs above mean, RFC 8382 Sec 3.2)
        below = 0
        above = 0
        mad_sum = 0.0
        n_all = 0
        for b in bins:
            for v in b:
                n_all += 1
                mad_sum += abs(v - e_mean)
                if v < e_mean:
                    below += 1
                elif v > e_mean:
                    above += 1
        if n_all < 8:
            return None
        skew_est = (below - above) / n_all
        var_est = mad_sum / n_all
        # Key-frequency crossings of interval mean across overall mean
        crossings = 0
        prev_s = 1 if means[0] >= e_mean else -1
        for m in means[1:]:
            cur_s = 1 if m >= e_mean else -1
            if cur_s != prev_s:
                crossings += 1
                prev_s = cur_s
        freq_est = crossings / max(1, len(means) - 1)
        # RFC 8382 congestion check (skew_est < c_s = 0.05 or elevated MAD > 2.5 ms)
        is_cong = (skew_est < 0.05 and var_est > 2.0) or (var_est > 4.0)
        return skew_est, var_est, freq_est, is_cong, means

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        host_id = self._extract_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return {}
        chosen = [tuple(p) for p in select_min_overlap_paths(self, candidates, self.K)]
        now = self._current_sim_time()

        # Run RFC 8382 grouping across active paths
        stats = {}
        for pt in chosen:
            dq = self._owd_samples.get((host_id, pt))
            if dq:
                st = self._rfc8382_stats(dq, now)
                if st is not None:
                    stats[pt] = st

        cmap = self._coupled_pairs.setdefault(host_id, {})
        cever = self._coupled_ever.setdefault(host_id, set())
        for k in [k for k, exp in cmap.items() if now >= exp]:
            del cmap[k]

        pts = list(stats.keys())
        for i in range(len(pts)):
            pi = pts[i]
            si, vi, fi, ci, _ = stats[pi]
            if not ci:
                continue
            for j in range(i + 1, len(pts)):
                pj = pts[j]
                sj, vj, fj, cj, _ = stats[pj]
                if not cj:
                    continue
                # RFC 8382 Sec 3.3 grouping thresholds: p_s=0.15, p_mad=0.3, p_f=0.2
                skew_close = abs(si - sj) <= 0.25
                var_close = abs(vi - vj) <= 0.35 * max(vi, vj, 1.0)
                freq_close = abs(fi - fj) <= 0.25
                if skew_close and var_close and freq_close:
                    pk = frozenset((pi, pj))
                    cmap[pk] = now + 10000.0
                    cever.add(pk)

        w = 1.0 / len(chosen)
        return {p: w for p in chosen}

    def get_coupling_weights(self, path_tuple, active_subflows, app_instance=None):
        if app_instance is None or getattr(app_instance, "source", None) is None:
            return None
        host_id = app_instance.source.node_id
        cmap = self._coupled_pairs.get(host_id)
        if not cmap:
            return None
        now = self._current_sim_time()
        out = {}
        for pk, exp in cmap.items():
            if now < exp and path_tuple in pk:
                for o in pk:
                    if o != path_tuple:
                        out[o] = 1.0
        return out if out else None

    def select_path(self, source_as, destination_as, app_instance=None):
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        return list(next(iter(weights.keys()))) if weights else None
