# algorithms/disjoint_umcc.py
"""
Disjoint-UMCC: Interface-Diverse Selection + Vanilla UMCC Shared-Bottleneck Detection.

Combines the simple greedy minimum inter-AS interface-overlap path selection heuristic
with vanilla interface-intersection UMCC SBD (Gartner & Hausheer, IEEE LCN 2024)
and uncoupled per-subflow AIMD—without SAPEX's simplex-damped MW, without E_bridge
exclusion / Tier-2 selective OLIA coupling, and without flap-persistent backoff.
"""

from algorithms.disjoint_olia import select_min_overlap_paths
from path_selection import PathSelectionAlgorithm


class DisjointUmccAlgorithm(PathSelectionAlgorithm):
    """Simple interface-disjoint heuristic + vanilla UMCC interface intersection."""

    def __init__(self, topology, use_beaconing=True, num_subflows_k=3, t_round_ms=500, sbl_ttl_ms=10000.0):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)
        self.K = int(num_subflows_k)
        self.T_round = t_round_ms
        self.epoch_desync_fraction = 0.20
        self.sbl_ttl_ms = float(sbl_ttl_ms)
        self.cc_mode = "aimd"
        self.single_path_mode = False
        self.probe_weight_cap_threshold = 0.0  # only cap UMCC-suppressed paths

        # Per-host passive telemetry and vanilla SBD state
        self._host_cong = {}          # host_id -> {path_tuple: last_cong_ms}
        self._host_sbl = {}           # host_id -> {edge: expiry_ms}
        self._host_sbl_ever = {}      # host_id -> set[edge]
        self._last_suppressed = {}    # flow_key -> set[path_tuple]

    def update_path_feedback(
        self, router_path, latency_sample, is_loss, packet_size=1500, host=None, ecn_marked=False
    ):
        if not router_path:
            return
        host_id = host if host is not None else self.extract_as_from_router_id(router_path[0])
        now = self._current_sim_time()
        p_tuple = tuple(router_path)
        cong_map = self._host_cong.setdefault(host_id, {})
        base = max(1.0, self.topology_path_latency(list(router_path)))
        if is_loss or ecn_marked or (latency_sample - base) > 0.25 * base:
            cong_map[p_tuple] = now

    def _active_sbl(self, host_id, now_ms):
        sbl_map = self._host_sbl.setdefault(host_id, {})
        for k in [e for e, exp in sbl_map.items() if now_ms >= exp]:
            del sbl_map[k]
        return set(sbl_map.keys())

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        host_id = self._extract_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return {}

        chosen = [tuple(p) for p in select_min_overlap_paths(self, candidates, self.K)]
        now = self._current_sim_time()
        cong_map = self._host_cong.setdefault(host_id, {})
        sbl_map = self._host_sbl.setdefault(host_id, {})
        sbl_ever = self._host_sbl_ever.setdefault(host_id, set())

        # Vanilla UMCC: intersect inter-AS edges across concurrently congested active paths
        # (no E_bridge exclusion, no Tier-2 selective OLIA coupling)
        congested = [p for p in chosen if (now - cong_map.get(p, -1e9)) <= max(float(self.T_round), 500.0)]
        uncongested = [p for p in chosen if p not in congested]
        if len(congested) >= 2:
            common = set(self.get_inter_as_links(list(congested[0])))
            for p in congested[1:]:
                common &= set(self.get_inter_as_links(list(p)))
            for p in uncongested:
                common -= set(self.get_inter_as_links(list(p)))
            for edge in common:
                sbl_map[edge] = now + self.sbl_ttl_ms
                sbl_ever.add(edge)

        sbl_set = self._active_sbl(host_id, now)
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )

        w_eq = 1.0 / len(chosen)
        weights = {p: w_eq for p in chosen}
        suppressed = set()
        if sbl_set and len(chosen) > 1:
            for sb_edge in sbl_set:
                sharing = [
                    p for p in chosen
                    if p not in suppressed and sb_edge in self.get_inter_as_links(list(p))
                ]
                if len(sharing) > 1:
                    keeper = min(sharing, key=lambda p: self.topology_path_latency(list(p)))
                    for p in sharing:
                        if p != keeper:
                            weights[p] = 0.003
                            suppressed.add(p)
            tot = sum(weights.values())
            if tot > 0:
                weights = {p: w / tot for p, w in weights.items()}

        self._last_suppressed[flow_key] = suppressed
        return weights

    def should_cap_subflow(self, path_tuple, weight, app_instance=None):
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
        )
        return path_tuple in self._last_suppressed.get(flow_key, set())

    def select_path(self, source_as, destination_as, app_instance=None):
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None
        return list(next(iter(weights.keys())))
