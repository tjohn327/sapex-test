# algorithms/static_ecmp.py
"""
Static Per-Flow ECMP Path Selection Baseline.

Assigns each flow deterministically via a hash of its flow identity onto the
available SCION paths and keeps the flow pinned to that path unless the path
becomes unavailable (link failure), yielding zero mid-flow oscillation or
reordering under steady state.
"""

import hashlib
from path_selection import PathSelectionAlgorithm


class StaticEcmpAlgorithm(PathSelectionAlgorithm):
    """Per-flow sticky ECMP hash over available SCION paths."""

    def __init__(self, topology, use_beaconing=True, t_round_ms=2000):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)
        self.T_round = t_round_ms
        self._flow_pin = {}  # flow_key -> tuple(path)

    def select_path(self, source_as, destination_as, app_instance=None):
        candidates = self.path_store.get((source_as, destination_as), [])
        host_id = self._extract_host_id(app_instance, source_as)
        candidates = [p for p in candidates if self.is_path_available(p, host_id=host_id)]
        if not candidates:
            return None

        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )

        # Keep pinned path if still available (zero unnecessary switching).
        pinned = self._flow_pin.get(flow_key)
        if pinned is not None and list(pinned) in candidates:
            return list(pinned)

        # Deterministic hash across canonicalized candidate ordering.
        ordered = sorted(candidates, key=tuple)
        src_id = getattr(getattr(app_instance, "source", None), "node_id", source_as)
        dst_id = getattr(getattr(app_instance, "destination", None), "node_id", destination_as)
        digest = hashlib.blake2b(f"{flow_key}|{src_id}|{dst_id}".encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest, "big") % len(ordered)
        chosen = ordered[idx]
        self._flow_pin[flow_key] = tuple(chosen)
        return chosen
