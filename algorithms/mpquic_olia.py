# algorithms/mpquic_olia.py
"""
MPQUIC-OLIA: Coupled Multipath Congestion Control Baseline.

Selects the top-K lowest base-latency paths (without SCION interface-disjoint
submodular curation or interface-level UMCC SBD) and delegates packet scheduling
and coupled congestion control to Application's OLIA subflow engine (Khalili et al.,
ACM CoNEXT 2012, "MPTCP Is Not Pareto-Optimal: Performance Issues and a Possible Solution").
"""

from path_selection import PathSelectionAlgorithm


class MpquicOliaAlgorithm(PathSelectionAlgorithm):
    """Top-K multipath selector paired with coupled OLIA congestion control."""

    def __init__(self, topology, use_beaconing=True, num_subflows_k=3, t_round_ms=500):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)
        self.K = int(num_subflows_k)
        self.T_round = t_round_ms
        self.epoch_desync_fraction = 0.20
        self.cc_mode = "olia"
        self.single_path_mode = False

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
