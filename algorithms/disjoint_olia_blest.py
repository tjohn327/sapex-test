# algorithms/disjoint_olia_blest.py
"""
Strong Heterogeneous-RTT Multipath Compositional Baselines:
  - DisjointOliaBlestAlgorithm: Min-overlap curation + coupled OLIA + BLEST scheduler.
  - DisjointOliaEcfAlgorithm:   Min-overlap curation + coupled OLIA + ECF scheduler.
  - SimpleCompositionalAlgorithm: Reviewer §3.1/§3.7 simplified closed-loop baseline
    combining min-overlap curation, simple detour gating, coupled OLIA, and standard
    data-plane PTO failover—without continuous MW or active lock-in tomography.
"""

from algorithms.disjoint_olia import DisjointOliaAlgorithm


class DisjointOliaBlestAlgorithm(DisjointOliaAlgorithm):
    """Interface-diverse selection + OLIA + BLEST heterogeneous-RTT scheduler."""

    def __init__(self, topology, **kwargs):
        super().__init__(topology, **kwargs)
        self.scheduler_mode = "blest"


class DisjointOliaEcfAlgorithm(DisjointOliaAlgorithm):
    """Interface-diverse selection + OLIA + ECF heterogeneous-RTT scheduler."""

    def __init__(self, topology, **kwargs):
        super().__init__(topology, **kwargs)
        self.scheduler_mode = "ecf"


class SimpleCompositionalAlgorithm(DisjointOliaAlgorithm):
    """
    Simplified closed-loop compositional baseline (no continuous MW, no tomography):
    interface-diverse min-overlap selection + static detour gate (cap detours >1.2x
    shortest RTT until primary backs off) + global coupled OLIA + PTO silence failover.
    """

    def __init__(self, topology, **kwargs):
        super().__init__(topology, **kwargs)
        self.scheduler_mode = "min_rtt"
        self._quarantined = {}  # (host_id, path_tuple) -> expiry_ms

    def on_path_silence(self, host_id, path_tuple, now_ms, app_instance=None):
        self._quarantined[(host_id, tuple(path_tuple))] = now_ms + 5000.0

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        host_id = self._extract_host_id(app_instance, source_as)
        now = self._current_sim_time()
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [
            p for p in candidates
            if self.is_path_available(p, host_id=host_id)
            and now >= self._quarantined.get((host_id, tuple(p)), 0.0)
        ]
        if not candidates:
            candidates = [p for p in self.path_store.get((source_as, destination_as), [])
                          if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return {}
        from algorithms.disjoint_olia import select_min_overlap_paths
        chosen = select_min_overlap_paths(self, candidates, self.K)
        w = 1.0 / len(chosen)
        return {tuple(p): w for p in chosen}

    def should_cap_subflow(self, path_tuple, weight, app_instance=None):
        if app_instance is None or not getattr(app_instance, "_subflows", None):
            return False
        pts = list(getattr(app_instance, "active_weights", {}).keys())
        if len(pts) <= 1:
            return False
        min_lat = min(self.topology_path_latency(list(p)) for p in pts)
        my_lat = self.topology_path_latency(list(path_tuple))
        if my_lat <= min_lat * 1.2 + 5.0:
            return False
        # Uncap detour once any fast path has backed off
        for p in pts:
            if self.topology_path_latency(list(p)) <= min_lat * 1.2 + 5.0:
                sf = app_instance._subflows.get(p)
                if sf is not None and sf.ssthresh < sf.max_cwnd:
                    return False
        return True
