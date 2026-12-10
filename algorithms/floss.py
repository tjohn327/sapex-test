# algorithms/floss.py
"""
FLOSS: Flow-Rate-Limited Stable Path Selection Baseline.

Adapted from Scherrer, Legner, Perrig, & Schmid (IFIP PERFORMANCE 2020,
"Incentivizing Stable Path Selection in Future Internet Architectures"):
Limits the migration rate of end-hosts away from their current path by allowing
a flow to switch toward the lowest-cost path with bounded migration probability
p_mig per epoch (only when the cost improvement exceeds a small noise floor).
"""

import random
from algorithms.dynamic_min_rtt import PerHostFeedbackBaseline


class FlossAlgorithm(PerHostFeedbackBaseline):
    """Migration-rate-limited stable path selection (FLOSS, Scherrer et al. 2020)."""

    def __init__(
        self,
        topology,
        use_beaconing=True,
        t_round_ms=500,
        migration_prob=0.25,
        min_improvement_ratio=0.10,
    ):
        super().__init__(topology, use_beaconing=use_beaconing, t_round_ms=t_round_ms)
        self.migration_prob = float(migration_prob)
        self.min_improvement_ratio = float(min_improvement_ratio)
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
        if c_best < c_curr * (1.0 - self.min_improvement_ratio):
            if random.random() < self.migration_prob:
                self._flow_current[flow_key] = tuple(best)
                return best

        return curr_list
