# algorithms/cross.py
"""
CROSS: Switching-Cost Stabilized Path Selection Baseline.

Adapted from Scherrer, Legner, Perrig, & Schmid (IFIP PERFORMANCE 2020,
"Incentivizing Stable Path Selection in Future Internet Architectures"):
Stabilizes greedy path selection by imposing an explicit switching cost gamma
(hysteresis penalty): a host switches from its current path p_curr to p_best
only if cost(p_best) + gamma < cost(p_curr).
"""

from algorithms.dynamic_min_rtt import PerHostFeedbackBaseline


class CrossAlgorithm(PerHostFeedbackBaseline):
    """Switching-cost stabilized path selection (CROSS, Scherrer et al. 2020)."""

    def __init__(
        self,
        topology,
        use_beaconing=True,
        t_round_ms=500,
        switching_cost_ratio=0.35,
    ):
        super().__init__(topology, use_beaconing=use_beaconing, t_round_ms=t_round_ms)
        self.switching_cost_ratio = float(switching_cost_ratio)
        self._flow_current = {}  # flow_key -> tuple(path)

    def select_path(self, source_as, destination_as, app_instance=None):
        host_id = self._get_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return None
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{host_id}:{source_as}->{destination_as}"
        )

        best = min(candidates, key=lambda p: self._path_cost(host_id, p))
        curr = self._flow_current.get(flow_key)

        if curr is None or list(curr) not in candidates:
            self._flow_current[flow_key] = tuple(best)
            return best

        curr_list = list(curr)
        if best == curr_list:
            return curr_list

        c_curr = self._path_cost(host_id, curr_list)
        c_best = self._path_cost(host_id, best)
        gamma = self.switching_cost_ratio * c_curr
        if c_best + gamma < c_curr:
            self._flow_current[flow_key] = tuple(best)
            return best

        return curr_list
