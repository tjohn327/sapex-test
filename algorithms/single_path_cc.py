# algorithms/single_path_cc.py
"""
Single-Path Realistic Transport Competitors:
  - LowestLatencyCubicAlgorithm: Standard single-path TCP CUBIC (RFC 8312).
  - LowestLatencyBbrAlgorithm:   Standard single-path BBR pacing.
"""

from algorithms.lowest_latency import LowestLatencyAlgorithm


class LowestLatencyCubicAlgorithm(LowestLatencyAlgorithm):
    """Single-path lowest-latency selector using RFC 8312 TCP CUBIC."""

    def __init__(self, topology, **kwargs):
        super().__init__(topology, **kwargs)
        self.cc_mode = "cubic"


class LowestLatencyBbrAlgorithm(LowestLatencyAlgorithm):
    """Single-path lowest-latency selector using BBR congestion control."""

    def __init__(self, topology, **kwargs):
        super().__init__(topology, **kwargs)
        self.cc_mode = "bbr"
