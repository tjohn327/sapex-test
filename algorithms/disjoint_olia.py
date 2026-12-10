# algorithms/disjoint_olia.py
"""
Disjoint-OLIA: Interface-Diverse Path Selection + Coupled OLIA Multipath CC Baseline.

Combines a simple greedy minimum inter-AS interface-overlap path selection heuristic
(anchoring on the lowest static-RTT path and iteratively selecting candidates with
minimum maximum Jaccard inter-AS interface overlap, breaking ties by static RTT)
with coupled OLIA multipath congestion control (Khalili et al., ACM CoNEXT 2012).
Serves as the strong combination baseline testing whether simple interface-aware
selection paired with coupled CC suffices without SAPEX's three-timescale control.
"""

from path_selection import PathSelectionAlgorithm


def select_min_overlap_paths(selector, candidates, k):
    """Simple greedy minimum inter-AS interface-overlap heuristic up to K paths."""
    if len(candidates) <= k:
        return sorted(candidates, key=selector.topology_path_latency)

    ordered = sorted(candidates, key=selector.topology_path_latency)
    edge_map = {tuple(p): set(selector.get_inter_as_links(p)) for p in ordered}
    selected = [ordered[0]]
    remaining = ordered[1:]

    while len(selected) < k and remaining:
        sel_edges = [edge_map[tuple(s)] for s in selected]

        def _score(p):
            ep = edge_map[tuple(p)]
            if not ep:
                max_ov = 0.0
            else:
                max_ov = max(
                    (len(ep & se) / max(1, len(ep | se))) for se in sel_edges
                )
            return (max_ov, selector.topology_path_latency(p))

        best = min(remaining, key=_score)
        selected.append(best)
        remaining.remove(best)
    return selected


class DisjointOliaAlgorithm(PathSelectionAlgorithm):
    """Simple greedy min-overlap interface-diverse selection paired with OLIA."""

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

        chosen = select_min_overlap_paths(self, candidates, self.K)
        w = 1.0 / len(chosen)
        return {tuple(p): w for p in chosen}

    def select_path(self, source_as, destination_as, app_instance=None):
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None
        return list(next(iter(weights.keys())))
