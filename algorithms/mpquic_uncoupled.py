# algorithms/mpquic_uncoupled.py
"""
Uncoupled Multipath AIMD Baseline.

Opens up to K independent AIMD subflows over the top-K lowest-latency paths
with no congestion-control coupling (unlike OLIA) and no interface-level
shared-bottleneck detection (unlike SAPEX-2 + UMCC). Serves as the classic
unfairness control in shared-bottleneck TCP-friendliness experiments.
"""

from path_selection import PathSelectionAlgorithm


class MpquicUncoupledAlgorithm(PathSelectionAlgorithm):
    """Top-K uncoupled AIMD multipath baseline."""

    def __init__(self, topology, use_beaconing=True, num_subflows_k=3, t_round_ms=500):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)
        self.K = int(num_subflows_k)
        self.T_round = t_round_ms
        self.epoch_desync_fraction = 0.20
        self.cc_mode = "aimd"
        self.single_path_mode = False
        self.probe_weight_cap_threshold = 0.0  # never cap subflows

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        host_id = self._extract_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return {}

        ordered = sorted(candidates, key=self.topology_path_latency)[: self.K]
        w = 1.0 / len(ordered)
        return {tuple(p): w for p in ordered}

    def select_path(self, source_as, destination_as, app_instance=None):
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None
        return list(next(iter(weights.keys())))
