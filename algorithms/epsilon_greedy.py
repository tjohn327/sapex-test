# algorithms/epsilon_greedy.py
"""
Per-Host Epsilon-Greedy Path Selection Baseline.

Implements the decentralized hybrid exploration-exploitation baseline studied
for SCION path-aware networks (cf. Baumeister & Keshvadi, arXiv:2509.05938, 2025):
with probability (1 - epsilon), exploits the path with minimum per-host measured
effective latency; with probability epsilon, explores a uniformly random
alternative path to mitigate herding and keep non-primary path telemetry fresh.
"""

import random
from algorithms.dynamic_min_rtt import PerHostFeedbackBaseline


class EpsilonGreedyAlgorithm(PerHostFeedbackBaseline):
    """Decentralized per-host epsilon-greedy path selection."""

    def __init__(self, topology, use_beaconing=True, t_round_ms=500, epsilon=0.15):
        super().__init__(topology, use_beaconing=use_beaconing, t_round_ms=t_round_ms)
        self.epsilon = epsilon

    def select_path(self, source_as, destination_as, app_instance=None):
        host_id = self._get_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        best = min(candidates, key=lambda p: self._path_cost(host_id, p))

        if random.random() < self.epsilon:
            others = [p for p in candidates if p != best]
            return random.choice(others) if others else best
        return best
