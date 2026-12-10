import json
import os
import random
import tempfile

import pytest
import simpy

from algorithms.cross import CrossAlgorithm
from algorithms.dynamic_min_rtt import DynamicMinRttAlgorithm
from algorithms.floss import FlossAlgorithm
from algorithms.mpquic_olia import MpquicOliaAlgorithm
from algorithms.static_ecmp import StaticEcmpAlgorithm
from main import ALGORITHMS
from metrics import MetricsCollector
from sapex2_algorithm import Sapex2Algorithm
from simulation import Simulation
from topology import Topology


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCIERA_TOPO = os.path.join(REPO_ROOT, "topologies", "sciera_large.json")
LOAD05_TOPO = os.path.join(REPO_ROOT, "experiments", "load_test", "topologies", "sciera_load0.5.json")
LOAD15_TOPO = os.path.join(REPO_ROOT, "experiments", "load_test", "topologies", "sciera_load1.5.json")


def _run_sim(topo_path, scenario_dict, algo_cls, seed=1, config_params=None, algo_attrs=None):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scenario_dict, tf)
        scen_path = tf.name
    try:
        sim = Simulation(topo_path, scen_path, algo_cls)
        sim.algorithm_registry = ALGORITHMS
        sim.config_parameters = config_params or {}
        if algo_attrs:
            for k, v in algo_attrs.items():
                setattr(sim.path_selection_algorithm, k, v)
        metrics = MetricsCollector(topology=sim.topology)
        sim.metrics_collector = metrics
        proc = sim.env.process(sim.run())
        sim.env.run(until=proc)
        return sim, metrics
    finally:
        os.unlink(scen_path)


def test_submodular_curation_prefers_interface_disjoint_backup():
    """Submodular curation must pick an inter-AS disjoint backup over a redundant bottleneck detour."""
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = Sapex2Algorithm(topo, active_set_size_k=2, lambda_div=2.0)

    # Synthetic 3 paths sharing a bottleneck on paths A and B, while C is inter-AS disjoint.
    p_a = ["71-2:0:1a-br-ovgu-1", "71-20965-br-fra-2", "71-11537-br-i2-2", "71-2:0:30-br-cmu-1"]
    p_b = ["71-2:0:1a-br-ovgu-1", "71-20965-br-fra-2", "71-11537-br-i2-2", "71-11537-br-i2-1", "71-2:0:30-br-cmu-1"]
    p_c = ["71-2:0:1a-br-ovgu-1", "71-559-br-switch-1", "71-1781-br-kisti-2", "71-2:0:30-br-cmu-1"]

    h_state = algo._host_state("host1")
    h_state.metrics[tuple(p_a)] = algo._metric(h_state, tuple(p_a))
    h_state.metrics[tuple(p_a)].base_rtt_ms = 90.0
    h_state.metrics[tuple(p_a)].ewma_rtt_ms = 90.0
    h_state.metrics[tuple(p_b)] = algo._metric(h_state, tuple(p_b))
    h_state.metrics[tuple(p_b)].base_rtt_ms = 95.0
    h_state.metrics[tuple(p_b)].ewma_rtt_ms = 95.0
    h_state.metrics[tuple(p_c)] = algo._metric(h_state, tuple(p_c))
    h_state.metrics[tuple(p_c)].base_rtt_ms = 115.0
    h_state.metrics[tuple(p_c)].ewma_rtt_ms = 115.0

    # With submodular curation ON: selects p_a (lowest cost) + p_c (disjoint), NOT redundant p_b.
    curated = algo._curate_active_set(h_state, [p_a, p_b, p_c], 90.0, set(), "71-2:0:1a", 0.0)
    assert tuple(p_a) in curated and tuple(p_c) in curated
    assert tuple(p_b) not in curated

    # With submodular curation OFF (ablation): naively picks top-2 base RTT (p_a + p_b).
    algo.enable_submodular_curation = False
    naive = algo._curate_active_set(h_state, [p_a, p_b, p_c], 90.0, set(), "71-2:0:1a", 0.0)
    assert set(naive) == {tuple(p_a), tuple(p_b)}


def test_interface_level_umcc_detects_exact_shared_link_and_suppresses_duplicate():
    """Interface-level UMCC must identify the exact shared inter-AS link even when an
    uncongested path shares the same border router on a different interface."""
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = Sapex2Algorithm(topo, active_set_size_k=3)
    algo.env = env

    # p1 and p2 share congested inter-AS link (71-20965-br-fra-2 -> 71-11537-br-i2-2),
    # while p3 traverses the SAME border routers via SWITCH on different interfaces (uncongested).
    p1 = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", "71-20965-br-fra-2", "71-11537-br-i2-2", "71-11537-br-i2-1", "71-2:0:30-br-cmu-1")
    p2 = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", "71-20965-br-fra-2", "71-11537-br-i2-2", "71-1781-br-kisti-2", "71-2:0:30-br-cmu-1")
    p3 = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", "71-20965-br-fra-2", "71-559-br-switch-1", "71-11537-br-i2-2", "71-11537-br-i2-1", "71-2:0:30-br-cmu-1")

    h_state = algo._host_state("host1")
    for p, base, obs, loss in [(p1, 97.0, 180.0, 0.05), (p2, 120.0, 220.0, 0.05), (p3, 117.0, 118.0, 0.0)]:
        m = algo._metric(h_state, p)
        m.base_rtt_ms = base
        m.ewma_rtt_ms = obs
        m.ewma_loss = loss
        m.last_update_ms = 100.0
        m.samples_total = 20
        if loss > 0.0:
            m.last_cong_ms = 100.0

    # Two consecutive correlated epochs confirm the shared bottleneck
    algo._run_umcc_sbd(h_state, [p1, p2, p3], [p1, p2, p3], now_ms=150.0)
    for p in (p1, p2, p3):
        m = algo._metric(h_state, p)
        m.last_update_ms = 600.0
    algo._metric(h_state, p1).last_cong_ms = 600.0
    algo._metric(h_state, p2).last_cong_ms = 600.0
    sbl = algo._run_umcc_sbd(h_state, [p1, p2, p3], [p1, p2, p3], now_ms=650.0)
    assert ("71-20965-br-fra-2", "71-11537-br-i2-2") in sbl
    assert ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1") not in sbl  # excluded as unavoidable bridge & uncongested!

    # Also verify unavoidable bridge exclusion when ALL active paths are congested during failover:
    m3 = algo._metric(h_state, p3)
    m3.ewma_rtt_ms = 200.0
    m3.ewma_loss = 0.05
    h_state.sbl_interfaces.clear()
    h_state.sbl_confirm.clear()
    for t_ev in (200.0, 700.0):
        for p in (p1, p3):
            m = algo._metric(h_state, p)
            m.last_update_ms = t_ev
            m.last_cong_ms = t_ev
        sbl_failover = algo._run_umcc_sbd(h_state, [p1, p3], [p1, p3], now_ms=t_ev + 20.0)
    assert ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1") not in sbl_failover


def test_closed_loop_cc_delivers_reliably_for_single_and_multipath_algorithms():
    """Closed-loop CC must deliver 100% of packets reliably with exact FCT and zero unaccounted."""
    scen = {
        "duration_ms": 18000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
        "flows": [
            {
                "name": "Bulk-OVGU-CMU",
                "source": "71-2:0:1a,10.71.1.1",
                "destination": "71-2:0:30,10.71.3.1",
                "start_time_ms": 2500,
                "num_packets": 1200,
            },
            {
                "name": "Bulk-TUB-MIT",
                "source": "71-2:0:1b,10.71.1.11",
                "destination": "71-2:0:31,10.71.3.11",
                "start_time_ms": 2500,
                "num_packets": 1200,
            },
        ],
        "events": [],
    }

    for algo_cls in (StaticEcmpAlgorithm, DynamicMinRttAlgorithm, FlossAlgorithm, CrossAlgorithm, MpquicOliaAlgorithm, Sapex2Algorithm):
        _, metrics = _run_sim(LOAD15_TOPO, scen, algo_cls, seed=1)
        g = metrics.get_global_stats()
        assert g["total_packets_unaccounted"] == 0, f"{algo_cls.__name__} unaccounted={g}"
        assert g["completion_rate_percent"] == 100.0, f"{algo_cls.__name__} did not complete: {g}"
        assert g["fct_avg_ms"] > 0.0


def test_sapex2_sub_rtt_failover_under_core_link_cut_in_cc_mode():
    """Cutting GEANT->Internet2 mid-transfer must fail over cleanly to SWITCH with 100% completion."""
    scen = {
        "duration_ms": 20000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
        "flows": [
            {
                "name": "Failover-OVGU-CMU",
                "source": "71-2:0:1a,10.71.1.1",
                "destination": "71-2:0:30,10.71.3.1",
                "start_time_ms": 2500,
                "num_packets": 2000,
            }
        ],
        "events": [
            {
                "type": "path_down",
                "time_ms": 4000,
                "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"],
            }
        ],
    }
    _, metrics = _run_sim(LOAD15_TOPO, scen, Sapex2Algorithm, seed=1)
    g = metrics.get_global_stats()
    assert g["total_packets_unaccounted"] == 0
    assert g["completion_rate_percent"] == 100.0
    assert g["total_path_switches"] >= 1


def test_mixed_partial_deployment_coexistence_sapex2_vs_dynamic_min_rtt():
    """50% SAPEX-2 vs 50% selfish DynamicMinRtt under congestion must run cleanly without exploiting SAPEX-2."""
    scen = {
        "duration_ms": 14000,
        "transport_mode": "cbr",
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
        "flows": [
            {"name": "Sapex2-1", "source": "71-2:0:1a,10.71.1.1", "destination": "71-2:0:30,10.71.3.1", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "sapex2"},
            {"name": "Sapex2-2", "source": "71-2:0:1b,10.71.1.11", "destination": "71-2:0:31,10.71.3.11", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "sapex2"},
            {"name": "Sapex2-3", "source": "71-2:0:1c,10.71.1.21", "destination": "71-2:0:32,10.71.3.21", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "sapex2"},
            {"name": "Sapex2-4", "source": "71-2:0:1d,10.71.1.31", "destination": "71-2:0:33,10.71.3.31", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "sapex2"},
            {"name": "Greedy-1", "source": "71-2:0:1a,10.71.1.2", "destination": "71-2:0:32,10.71.3.21", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "dynamic_min_rtt"},
            {"name": "Greedy-2", "source": "71-2:0:1b,10.71.1.11", "destination": "71-2:0:30,10.71.3.1", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "dynamic_min_rtt"},
            {"name": "Greedy-3", "source": "71-2:0:1d,10.71.1.31", "destination": "71-2:0:31,10.71.3.11", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "dynamic_min_rtt"},
            {"name": "Greedy-4", "source": "71-2:0:26,10.71.2.11", "destination": "71-2:0:32,10.71.3.21", "start_time_ms": 3000, "num_packets": 8000, "algorithm": "dynamic_min_rtt"},
        ],
        "events": [],
    }
    _, metrics = _run_sim(LOAD15_TOPO, scen, Sapex2Algorithm, seed=1)
    g = metrics.get_global_stats()
    assert g["total_packets_unaccounted"] == 0
    sapex_loss = sum(metrics.get_flow_stats(f"Sapex2-{i}")["loss_rate_percent"] for i in range(1, 5)) / 4.0
    greedy_loss = sum(metrics.get_flow_stats(f"Greedy-{i}")["loss_rate_percent"] for i in range(1, 5)) / 4.0
    assert sapex_loss <= greedy_loss + 2.0, (
        f"SAPEX-2 flows exploited by greedy defectors: sapex_loss={sapex_loss:.2f}% vs greedy_loss={greedy_loss:.2f}%"
    )


def test_umcc_pairwise_sbd_and_bridge_exclusion_and_flap_backoff():
    """
    Verify:
    1. Pairwise multiplicity SBD detects e* even when a 3rd disjoint path is also congested.
    2. enable_bridge_exclusion=True prevents flagging an unavoidable access bridge, while
       enable_bridge_exclusion=False (vanilla UMCC) flags it.
    3. Exponential backoff persists across down -> up -> down link flaps within 60 s.
    """
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = Sapex2Algorithm(topo, active_set_size_k=3, cooldown_ms=5000.0)
    algo.env = env

    # Three paths: p1 & p2 share e*=(br-fra-2, br-i2-2); p3 is disjoint after common bridge (br-ovgu-1, br-fra-1)
    p1 = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", "71-20965-br-fra-2", "71-11537-br-i2-2", "71-11537-br-i2-1", "71-2:0:30-br-cmu-1")
    p2 = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", "71-20965-br-fra-2", "71-11537-br-i2-2", "71-1781-br-kisti-2", "71-2:0:30-br-cmu-1")
    p3 = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", "71-559-br-switch-1", "71-11537-br-i2-1", "71-2:0:30-br-cmu-1")

    h_state = algo._host_state("host1")
    # All three paths experience correlated congestion across 2 epochs
    for t_ev in (1000.0, 1500.0):
        for p in (p1, p2, p3):
            m = algo._metric(h_state, p)
            m.base_rtt_ms = 100.0
            m.update(now_ms=t_ev, latency_ms=0.0, is_loss=True)
        sbl_with_excl = algo._run_umcc_sbd(h_state, [p1, p2, p3], [p1, p2, p3], now_ms=t_ev + 50.0)
    assert ("71-20965-br-fra-2", "71-11537-br-i2-2") in sbl_with_excl
    assert ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1") not in sbl_with_excl

    # Without bridge exclusion (vanilla UMCC), the unavoidable access bridge IS falsely flagged
    h_state.sbl_interfaces.clear()
    h_state.sbl_confirm.clear()
    algo.enable_bridge_exclusion = False
    for t_ev in (2000.0, 2500.0):
        for p in (p1, p2, p3):
            algo._metric(h_state, p).update(now_ms=t_ev, latency_ms=0.0, is_loss=True)
        sbl_no_excl = algo._run_umcc_sbd(h_state, [p1, p2, p3], [p1, p2, p3], now_ms=t_ev + 50.0)
    assert ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1") in sbl_no_excl
    algo.enable_bridge_exclusion = True

    # Flap backoff:
    # 1) Isolated single cut recovers promptly on up=True while retaining flap memory (count=1).
    env._now = 1000.0
    algo.set_link_state("71-20965-br-fra-2", "71-11537-br-i2-2", False)
    key = frozenset(("71-20965-br-fra-2", "71-11537-br-i2-2"))
    until1, cnt1, _ = algo._interface_cooldown[key]
    assert cnt1 == 1 and until1 == pytest.approx(6000.0)

    env._now = 3000.0
    algo.set_link_state("71-20965-br-fra-2", "71-11537-br-i2-2", True)
    assert algo._interface_cooldown[key][0] == 0.0 and algo._interface_cooldown[key][1] == 1
    assert not algo._is_interface_in_cooldown(p1, 3000.0)

    # 2) Repeated flap within 60 s (count=2): enforces genuine 10 s post-recovery hold-down AFTER up=True.
    env._now = 4000.0
    algo.set_link_state("71-20965-br-fra-2", "71-11537-br-i2-2", False)
    until2, cnt2, _ = algo._interface_cooldown[key]
    assert cnt2 == 2 and until2 == pytest.approx(14000.0)

    env._now = 5000.0
    algo.set_link_state("71-20965-br-fra-2", "71-11537-br-i2-2", True)
    assert algo._interface_cooldown[key][0] == pytest.approx(15000.0)
    assert algo._is_interface_in_cooldown(p1, 5000.0)
    assert algo._is_interface_in_cooldown(p1, 14999.0)
    assert not algo._is_interface_in_cooldown(p1, 15001.0)

    # 3) Third flap within 60 s (count=3): doubles post-recovery hold-down to 20 s.
    env._now = 16000.0
    algo.set_link_state("71-20965-br-fra-2", "71-11537-br-i2-2", False)
    env._now = 17000.0
    algo.set_link_state("71-20965-br-fra-2", "71-11537-br-i2-2", True)
    assert algo._interface_cooldown[key][1] == 3
    assert algo._interface_cooldown[key][0] == pytest.approx(37000.0)
    assert algo._is_interface_in_cooldown(p1, 36999.0)
    assert not algo._is_interface_in_cooldown(p1, 37001.0)

    # CC oracle rate scaling
    algo.enable_intra_as_oracle = True
    algo.set_intra_as_oracle_cost("71-2:0:1a", ("71-20965-br-fra-2", "71-11537-br-i2-2"), 0.8)
    assert algo.subflow_rate_scale(p1, 0.5, "71-2:0:1a") == pytest.approx(0.44932896, rel=1e-4)
    assert algo.subflow_rate_scale(p3, 0.5, "71-2:0:1a") == pytest.approx(1.0)
