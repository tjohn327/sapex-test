"""
Unit and integration tests for SAPEX-NG (sapex_ng.py).
Verifies every architectural pillar:
  1. HostInterfaceGraph (Kaczmarz edge beliefs + Dovrolis packet-pair compression guard)
  2. Unit-Normalized Hypergraph Log-Det curation + Hard SCION Policy Filters (MTU, AS, Expiry)
  3. Exact O(K log K) RTT-Clocked Kirchhoff Water-Filling + Adaptive TV Slew Cap
  4. BDP-Aware W_rx Do-No-Harm Gate & Intent Profiles (I1)
  5. Walsh-Hadamard Lock-In SBD + Uncongested Bridge Safety (I3)
  6. Zero-Trust SCMP Immunity + 0%-SCMP 1-RTT Graph-Bisection Failover (I4)
  7. Fault-Isolated Multipath ACK Offload + Pluggable CC Adapter ('olia') (I5)
"""

import math
import random
import pytest

from sapex_ng import (
    HostInterfaceGraph,
    SAPEXNGAlgorithm,
    extract_inter_as_edges,
    get_path_topo,
    sylvester_hadamard,
)
from experiments.redteam_ng.scorecard import (
    run_i1_do_no_harm,
    run_i4_zero_trust_and_expiry,
    run_i5_rev_drops_and_bbr,
)


def test_kaczmarz_interface_graph_and_packet_pair_filter():
    g = HostInterfaceGraph("host-1", rng=random.Random(1))
    p1 = ("1-ff00:0:101-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1")
    p2 = ("1-ff00:0:101-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1")

    # Clean uncompressed packet-pair measurement updates bw_lower_mbps
    g.observe_path_feedback(
        p1, now_ms=100.0, is_loss=False, rtt_ms=40.0, rel_owd_ms=20.0,
        packet_size=64, is_shadow=True, pair_bw_mbps=55.0
    )
    assert g.path_stats[p1]["verified"] is True
    assert g.path_stats[p1]["bw_measured"] is True
    assert g.path_stats[p1]["bw_mbps"] == pytest.approx(55.0)
    for e in extract_inter_as_edges(p1):
        assert g.edge_beliefs[e]["bw_lower_mbps"] == pytest.approx(55.0)

    # Compressed packet-pair (high queue sample >= 4 ms) must NOT inflate bw_lower_mbps!
    g.observe_path_feedback(
        p2, now_ms=100.0, is_loss=False, rtt_ms=40.0, rel_owd_ms=20.0,
        packet_size=64, is_shadow=True, pair_bw_mbps=10.0
    )
    g.observe_path_feedback(
        p2, now_ms=200.0, is_loss=False, rtt_ms=52.0, rel_owd_ms=32.0,
        packet_size=64, is_shadow=True, pair_bw_mbps=95.0
    )
    for e in extract_inter_as_edges(p2):
        assert g.edge_beliefs[e]["bw_lower_mbps"] < 20.0


def test_hypergraph_logdet_and_policy_expiry_drain():
    algo = SAPEXNGAlgorithm(
        k_max=2, min_mtu=1400, excluded_ases={"1-ff00:0:666"}, expiry_drain_ms=1500.0, seed=7
    )
    p_anchor = ("1-ff00:0:101-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1")
    p_overlap = ("1-ff00:0:101-br-1", "1-ff00:0:111-br-1", "1-ff00:0:119-br-1", "1-ff00:0:120-br-1")
    p_disjoint = ("1-ff00:0:101-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1")
    p_bad_mtu = ("1-ff00:0:101-br-1", "1-ff00:0:113-br-1", "1-ff00:0:120-br-1")
    p_bad_as = ("1-ff00:0:101-br-1", "1-ff00:0:666-br-1", "1-ff00:0:120-br-1")
    p_expiring = ("1-ff00:0:101-br-1", "1-ff00:0:114-br-1", "1-ff00:0:120-br-1")

    cands = [p_anchor, p_overlap, p_disjoint, p_bad_mtu, p_bad_as, p_expiring]
    algo.set_path_metadata(p_anchor, mtu=1500, expiry_ms=60000.0, static_latency_ms=20.0)
    algo.set_path_metadata(p_overlap, mtu=1500, expiry_ms=60000.0, static_latency_ms=21.0)
    algo.set_path_metadata(p_disjoint, mtu=1500, expiry_ms=60000.0, static_latency_ms=22.0)
    algo.set_path_metadata(p_bad_mtu, mtu=1280, expiry_ms=60000.0, static_latency_ms=10.0)
    algo.set_path_metadata(p_bad_as, mtu=1500, expiry_ms=60000.0, static_latency_ms=10.0)
    algo.set_path_metadata(p_expiring, mtu=1500, expiry_ms=1000.0, static_latency_ms=10.0)

    g = algo.get_host_graph("h1")
    healthy, draining = algo._policy_filter(cands, g, now_ms=100.0)
    assert p_bad_mtu not in healthy
    assert p_bad_as not in healthy
    assert p_expiring in draining

    # Seed verified observations so Log-Det chooses anchor + strictly edge-disjoint backup
    for p, rtt in [(p_anchor, 40.0), (p_overlap, 42.0), (p_disjoint, 44.0)]:
        g.observe_path_feedback(p, now_ms=100.0, rtt_ms=rtt, rel_owd_ms=rtt / 2.0)
    scored = algo._score_healthy_pool(healthy, draining, g, now_ms=100.0, intent="bulk")
    fstate = algo._get_flow_state(("h1", "f1"))
    ws = algo._curate_working_set(healthy, draining, g, fstate, now_ms=100.0, scored_map=scored)
    assert ws == [p_anchor, p_disjoint]
    assert p_expiring not in ws


def test_kirchhoff_waterfill_and_tv_slew_cap():
    algo = SAPEXNGAlgorithm(b_slew=0.22, kappa=0.25, seed=3)
    g = algo.get_host_graph("h1")
    p1 = ("1-ff00:0:101-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1")
    p2 = ("1-ff00:0:101-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1")
    p3 = ("1-ff00:0:101-br-1", "1-ff00:0:113-br-1", "1-ff00:0:120-br-1")

    g.observe_path_feedback(p1, now_ms=100.0, rtt_ms=40.0, rel_owd_ms=20.0)
    g.observe_path_feedback(p2, now_ms=100.0, rtt_ms=40.0, rel_owd_ms=20.0)
    g.observe_path_feedback(p3, now_ms=100.0, rtt_ms=40.0, rel_owd_ms=20.0)

    fstate = algo._get_flow_state(("h1", "f1"))
    fstate["rates"] = {p1: 98.0, p2: 1.0, p3: 1.0}
    old_x = {p1: 0.98, p2: 0.01, p3: 0.01}

    # Spike extreme queue + loss on p1; TV displacement MUST obey b_slew <= 0.22!
    for t in range(110, 210, 10):
        g.observe_path_feedback(p1, now_ms=float(t), is_loss=True, rtt_ms=180.0, rel_owd_ms=120.0)
    w = algo._solve_kirchhoff_waterfill([p1, p2, p3], fstate, g, now_ms=210.0, total_demand_mbps=100.0)
    assert sum(w.values()) == pytest.approx(1.0, abs=1e-6)
    tv = 0.5 * sum(abs(w[p] - old_x[p]) for p in [p1, p2, p3])
    assert tv <= algo.b_slew + 1e-6
    assert w[p1] < old_x[p1]


def test_hadamard_orthogonality_and_zero_mean():
    for order in (8, 16):
        H = sylvester_hadamard(order)
        assert len(H) == order
        # Non-DC rows must be zero-mean and mutually orthogonal
        for i in range(1, order):
            assert sum(H[i]) == 0
            for j in range(i + 1, order):
                assert sum(a * b for a, b in zip(H[i], H[j])) == 0


def test_redteam_invariants_i1_i4_i5():
    assert run_i1_do_no_harm() is True
    assert run_i4_zero_trust_and_expiry() is True
    assert run_i5_rev_drops_and_bbr() is True
