# algorithms/dynamic_min_rtt.py
"""
Per-Host Reactive Greedy Min-RTT Path Selection Baseline.

Models an uncoordinated, performance-chasing SCION end-host that greedily picks
the path with lowest estimated effective latency from its own passive data-plane
feedback (EWMA RTT + loss penalty), with exponential staleness decay toward base
propagation latency for unmeasured paths.

Unlike static LowestLatencyAlgorithm (which falls back to fixed topology weights
when active probing is disabled), DynamicMinRttAlgorithm reacts to queuing delay
and packet drops, reproducing authentic thundering-herd oscillations under load.
"""

import math
from path_selection import PathSelectionAlgorithm


class _PathTelemetry:
    """Per-host, per-path EWMA latency and loss tracker."""

    def __init__(self, base_rtt_ms):
        self.base_rtt_ms = max(float(base_rtt_ms), 1.0)
        self.ewma_rtt_ms = self.base_rtt_ms
        self.ewma_loss = 0.0
        self.last_update_ms = None
        self.samples = 0

    def update(self, now_ms, latency_ms, is_loss, alpha_rtt=0.2, alpha_loss=0.1):
        self.last_update_ms = now_ms
        self.samples += 1
        if is_loss:
            self.ewma_loss = (1.0 - alpha_loss) * self.ewma_loss + alpha_loss * 1.0
        else:
            self.ewma_loss = (1.0 - alpha_loss) * self.ewma_loss
            if self.samples == 1:
                self.ewma_rtt_ms = float(latency_ms)
            else:
                self.ewma_rtt_ms = (1.0 - alpha_rtt) * self.ewma_rtt_ms + alpha_rtt * float(latency_ms)

    def effective_cost(self, now_ms, decay_ms=10000.0, loss_weight=5.0):
        """Return effective latency (ms) with staleness relaxation toward base RTT."""
        if self.last_update_ms is None:
            return self.base_rtt_ms
        age_ms = max(0.0, now_ms - self.last_update_ms)
        if decay_ms > 0 and age_ms > 0:
            decay = math.exp(-age_ms / decay_ms)
            rtt = self.base_rtt_ms + decay * (self.ewma_rtt_ms - self.base_rtt_ms)
            loss = decay * self.ewma_loss
        else:
            rtt = self.ewma_rtt_ms
            loss = self.ewma_loss
        return rtt * (1.0 + loss_weight * loss)


class PerHostFeedbackBaseline(PathSelectionAlgorithm):
    """Shared per-host decentralized telemetry mixin for dynamic baselines."""

    def __init__(self, topology, use_beaconing=True, t_round_ms=500, decay_ms=10000.0, loss_weight=5.0):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)
        self.T_round = t_round_ms
        self.epoch_desync_fraction = 0.20
        self.decay_ms = decay_ms
        self.loss_weight = loss_weight
        # host_id -> {tuple(path): _PathTelemetry}
        self._host_telemetry = {}

    def _get_host_id(self, app_instance, source_as):
        if app_instance is not None and getattr(app_instance, "source", None) is not None:
            return app_instance.source.node_id
        return source_as

    def _now_ms(self):
        if self.env is not None:
            return self.env.now
        if self.topology is not None and getattr(self.topology, "env", None) is not None:
            return self.topology.env.now
        return 0.0

    def _get_telemetry(self, host_id, router_path):
        host_map = self._host_telemetry.setdefault(host_id, {})
        key = tuple(router_path)
        if key not in host_map:
            host_map[key] = _PathTelemetry(self.topology_path_latency(router_path))
        return host_map[key]

    def _path_cost(self, host_id, router_path):
        now_ms = self._now_ms()
        return self._get_telemetry(host_id, router_path).effective_cost(
            now_ms, decay_ms=self.decay_ms, loss_weight=self.loss_weight
        )

    def update_path_feedback(self, router_path, latency_sample, is_loss, packet_size=1500, host=None):
        if not router_path:
            return
        host_id = host if host is not None else self.extract_as_from_router_id(router_path[0])
        telem = self._get_telemetry(host_id, router_path)
        telem.update(self._now_ms(), latency_sample, is_loss)


class DynamicMinRttAlgorithm(PerHostFeedbackBaseline):
    """Per-host greedy Min-RTT selector driven by live passive RTT/loss feedback."""

    def select_path(self, source_as, destination_as, app_instance=None):
        host_id = self._get_host_id(app_instance, source_as)
        candidates = self.path_store.get((source_as, destination_as), [])
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return None

        return min(candidates, key=lambda p: self._path_cost(host_id, p))
