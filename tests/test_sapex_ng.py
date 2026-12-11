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
import os
import random
import pytest
import simpy

from topology import Topology
from application import Application
from metrics import MetricsCollector
from sapex_ng import (
    HostInterfaceGraph,
    SAPEXNGAlgorithm,
    extract_inter_as_edges,
    get_path_topo,
    sylvester_hadamard,
)
from experiments.redteam_ng.scorecard import (
    _make_skew_topo,
    _skew_paths,
    _write_temp_topo,
    _inject_paths,
    _flow_m,
    _quiet_run,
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


def test_diagonal_kalman_and_unit_propagation_bottleneck_elimination():
    g = HostInterfaceGraph("host-elim", rng=random.Random(5))
    # p_hi proves edges (101->112) and (112->122) and (122->201) are >= 55 Mbps
    p_hi = ("1-ff00:0:101-br-1", "1-ff00:0:112-br-1", "1-ff00:0:122-br-1", "1-ff00:0:201-br-1")
    # p_mix shares (101->112) and (122->201) with p_hi, adding ONE unknown edge (112->120) + (120->122)
    # Better: 1 single unknown hop (122->130) while (101->112) and (112->122) are proven high-BW!
    p_mix = ("1-ff00:0:101-br-1", "1-ff00:0:112-br-1", "1-ff00:0:122-br-1", "1-ff00:0:130-br-1")
    e_bad = ("1-ff00:0:122-br-1", "1-ff00:0:130-br-1")
    e_hi_1 = ("1-ff00:0:101-br-1", "1-ff00:0:112-br-1")
    e_hi_2 = ("1-ff00:0:112-br-1", "1-ff00:0:122-br-1")

    # Warm p_hi heavily so e_hi_1 and e_hi_2 have high obs count and low variance
    for t in range(100, 300, 10):
        g.observe_path_feedback(
            p_hi, now_ms=float(t), rtt_ms=30.0, rel_owd_ms=15.0,
            packet_size=64, is_shadow=True, pair_bw_mbps=55.0
        )
    d0_hi1_before = g.edge_beliefs[e_hi_1]["d0_ms"]

    # Now observe p_mix with higher propagation delay (45ms one-way) and 10 Mbps bottleneck
    g.observe_path_feedback(
        p_mix, now_ms=320.0, rtt_ms=90.0, rel_owd_ms=45.0,
        packet_size=64, is_shadow=True, pair_bw_mbps=10.0
    )

    # 1. Diagonal-Kalman: unobserved edge e_bad absorbs the vast majority of the delay innovation!
    assert abs(g.edge_beliefs[e_hi_1]["d0_ms"] - d0_hi1_before) < 2.0
    assert g.edge_beliefs[e_bad]["d0_ms"] > 20.0

    # 2. Exact Unit-Propagation: e_bad is the unique unexplained edge on p_mix -> deterministically eliminated!
    assert e_bad in g.edge_upper_bw
    assert g.edge_upper_bw[e_bad][0] == pytest.approx(10.0)
    assert g.edge_narrow_prob.get(e_bad, 0.0) >= 0.95
    assert g.edge_narrow_prob.get(e_hi_1, 0.0) == 0.0
    assert g.edge_narrow_prob.get(e_hi_2, 0.0) == 0.0


def test_delay_confirmed_loss_disambiguation_and_composite_sbd():
    algo = SAPEXNGAlgorithm(seed=13)
    g = algo.get_host_graph("h1")
    p = ("1-ff00:0:101-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1")

    # Seed 20 clean ACKs (q_ms == 0, ecn == 0) + one ECN-marked ACK test later
    for i in range(20):
        g.observe_path_feedback(
            p, now_ms=100.0 + i * 5.0, rtt_ms=40.0, rel_owd_ms=20.0, tx_time_ms=80.0 + i * 5.0
        )
    fstate = algo._get_flow_state(("h1", "f1"))
    fstate["weights"] = {p: 1.0}
    fstate["cc_state"][p] = {
        "cwnd": 100.0, "ssthresh": 200.0, "w_max": 100.0, "w_max_saved": 100.0,
        "cubic_k": 0.0, "cubic_origin": 100.0, "cubic_epoch_ms": None, "w_tcp": 100.0,
        "in_css": False, "css_rounds": 0, "css_baseline_min_rtt": float("inf"),
        "round_start_ms": -1e9, "curr_round_min_rtt": float("inf"), "last_round_min_rtt": float("inf"),
        "rtt_sample_cnt": 0, "consec_q_acks": 0, "rate_b_ms": 5000.0,
        "bw_max_win": [], "bw_max_b_ms": 5000.0, "last_loss_red_ms": -1e9, "capped": False,
    }

    # Case 1: Random wireless drop with empty queue (q_ms < 1.8 ms) -> gentle beta=0.98, w_max preserved!
    algo.update_path_feedback(list(p), 40.0, is_loss=True, host="h1", tx_time_ms=190.0)
    ce = fstate["cc_state"][p]
    assert ce["cwnd"] == pytest.approx(98.0, abs=0.5)
    assert ce["w_max"] == pytest.approx(100.0, abs=0.5)
    # Composite SBD must have appended the 35.0 loss impulse to lockin_samples!
    assert g.lockin_samples[p][-1][1] == pytest.approx(35.0)

    # Case 2: ECN-marked ACK appends q + 18.0 to lockin_samples
    g.observe_path_feedback(
        p, now_ms=300.0, rtt_ms=42.0, rel_owd_ms=22.0, ecn_marked=True, tx_time_ms=260.0
    )
    assert g.lockin_samples[p][-1][1] == pytest.approx(20.0, abs=0.1)

    # Case 3: Genuine congested FIFO drop (q_ms >= 15 ms) -> exact RFC 8312 beta=0.70!
    for i in range(15):
        g.observe_path_feedback(
            p, now_ms=350.0 + i * 5.0, rtt_ms=70.0, rel_owd_ms=45.0, tx_time_ms=320.0 + i * 5.0
        )
    ce["cwnd"] = 100.0
    ce["w_max"] = 100.0
    ce["last_loss_red_ms"] = -1e9
    algo.update_path_feedback(list(p), 70.0, is_loss=True, host="h1", tx_time_ms=410.0)
    assert ce["cwnd"] == pytest.approx(70.0, abs=0.5)


def test_equalized_cbr_reorder_depth_reduction():
    tp = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=45, d_slow=60))
    paths = _skew_paths()[:2]

    def _run_mode(order_mode):
        random.seed(52)
        env = simpy.Environment()
        topo = Topology(env, tp)
        lk = topo.get_node("1-ff00:0:110-br-1").ports["1-ff00:0:112-br-1"]
        lk.aqm_mode = "codel"
        lk.ecn_threshold_fraction = 0.0
        algo = SAPEXNGAlgorithm(topo, seed=52)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths)
        mc = MetricsCollector()
        app = Application(
            env, "cbr", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "cbr", "num_packets": 2500, "start_time_ms": 0, "rate_mbps": 55.0, "transport_mode": "cbr"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            reverse_path_policy="cleanest", datagram_order=order_mode,
        )
        env.process(app.run())
        _quiet_run(env, until=8000)
        return _flow_m(mc, "cbr")

    m_def = _run_mode("default")
    m_eq = _run_mode("equalized")
    os.remove(tp)
    assert m_eq["loss_rate_percent"] <= 0.2
    assert m_eq["reorder_depth_p95"] <= 0.5 * m_def["reorder_depth_p95"]


def test_stratified_candidate_filter_and_shallow_buffer_guard():
    """Verify 2,000-path stratified pre-filter preserves buried corridors & shallow-buffer guard uses beta=0.70."""
    env = simpy.Environment()
    tp = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=22, d_slow=24))
    topo = Topology(env, tp)
    algo = SAPEXNGAlgorithm(topo, seed=99)

    # 1. Stratified pre-filter across 2,000 paths preserves buried (ingress, egress) corridor at index 1999!
    paths_2000 = [
        ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", f"1-ff00:0:{200+i}-br-1", "1-ff00:0:201-br-1"]
        for i in range(1999)
    ]
    buried_gem = ["1-ff00:0:101-br-1", "1-ff00:0:113-br-1", "1-ff00:0:143-br-1", "1-ff00:0:201-br-1"]
    paths_2000.append(buried_gem)
    algo.path_store[("1-ff00:0:101", "1-ff00:0:201")] = paths_2000
    filtered = algo._get_candidates("1-ff00:0:101", "1-ff00:0:201")
    assert len(filtered) == algo.candidate_cap
    assert tuple(buried_gem) in filtered

    # 2. Shallow-buffer guard: recent_max_q >= 2.0 ms + non-growing delivery rate -> standard RFC 8312 beta=0.70!
    pt = tuple(_skew_paths()[0])
    host_id = "1-ff00:0:110,10.0.1.1"
    g = algo.get_host_graph(host_id)
    for i in range(18):
        env._now = 100.0 + i * 2.0
        # Simulate shallow 15-pkt drop-tail filling to ~2.4 ms right before drop
        q_val = 0.0 if i < 12 else 2.4
        g.observe_path_feedback(
            pt, env.now, is_loss=False, rtt_ms=40.0 + q_val, rel_owd_ms=20.0 + q_val,
            packet_size=1500, tx_time_ms=env.now - 30.0,
        )
    fkey = (host_id, "test_shallow")
    fstate = algo._get_flow_state(fkey)
    fstate["weights"] = {pt: 1.0}
    fstate["cc_state"][pt] = {
        "cwnd": 100.0, "ssthresh": 200.0, "w_max": 100.0, "w_max_saved": 100.0,
        "cubic_k": 0.0, "cubic_origin": 100.0, "cubic_epoch_ms": None, "w_tcp": 100.0,
        "in_css": False, "css_rounds": 0, "css_baseline_min_rtt": float("inf"),
        "round_start_ms": -1e9, "curr_round_min_rtt": float("inf"), "last_round_min_rtt": float("inf"),
        "rtt_sample_cnt": 0, "consec_q_acks": 0, "rate_b_ms": 3750.0,
        "bw_max_win": [], "bw_max_b_ms": 3750.0, "last_loss_red_ms": -1e9,
        "last_rand_loss_bw_bms": 3750.0, "last_rand_loss_ms": 110.0,
        "consec_rand_loss_rounds": 0, "capped": False,
    }
    env._now = 160.0
    algo.update_path_feedback(pt, 22.4, is_loss=True, packet_size=1500, host=host_id, tx_time_ms=140.0)
    # Must recognize shallow-buffer ceiling (recent_max_q >= 2.0 & flat rate) -> beta=0.70!
    assert abs(fstate["cc_state"][pt]["cwnd"] - 70.0) < 0.5
    assert abs(fstate["cc_state"][pt]["ssthresh"] - 70.0) < 0.5
    os.remove(tp)


def test_redteam_invariants_i1_i4_i5():
    assert run_i1_do_no_harm() is True
    assert run_i4_zero_trust_and_expiry() is True
    assert run_i5_rev_drops_and_bbr() is True
