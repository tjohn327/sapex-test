# algorithms/power_of_two.py
"""
Per-Host Power-of-2-Choices (Po2C) Path Selection Baseline.

Implements Mitzenmacher's classic randomized load-balancing strategy adapted to
decentralized SCION path selection: sample d=2 available candidate paths at
random and select the one with lower per-host measured effective latency.
"""

import random
from algorithms.dynamic_min_rtt import PerHostFeedbackBaseline


class PowerOfTwoChoicesAlgorithm(PerHostFeedbackBaseline):
    """Per-host Power-of-d-Choices (default d=2) path selection."""

    def __init__(self, topology, use_beaconing=True, t_round_ms=500, d=2):
        super().__init__(topology, use_beaconing=use_beaconing, t_round_ms=t_round_ms)
        self.d = d

    def select_path(self, source_as, destination_as, app_instance=None):
        host_id = self._get_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        sample = random.sample(candidates, min(self.d, len(candidates)))
        return min(sample, key=lambda p: self._path_cost(host_id, p))
