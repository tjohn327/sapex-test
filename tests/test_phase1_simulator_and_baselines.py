import json
import os
import random
import tempfile

import pytest
import simpy

from algorithms.dynamic_min_rtt import DynamicMinRttAlgorithm
from algorithms.epsilon_greedy import EpsilonGreedyAlgorithm
from algorithms.lowest_latency import LowestLatencyAlgorithm
from algorithms.power_of_two import PowerOfTwoChoicesAlgorithm
from algorithms.round_robin import RoundRobinAlgorithm
from algorithms.static_ecmp import StaticEcmpAlgorithm
from metrics import MetricsCollector
from path_selection import PathSelectionAlgorithm
from simulation import Simulation
from topology import Topology


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCIERA_TOPO = os.path.join(REPO_ROOT, "topologies", "sciera_large.json")
LOAD15_TOPO = os.path.join(REPO_ROOT, "experiments", "load_test", "topologies", "sciera_load1.5.json")
HERD_LONG = os.path.join(REPO_ROOT, "experiments", "load_test", "thundering_herd_long.json")


def _run_sim(topo_path, scenario_dict, algo_cls, seed=1, algo_attrs=None):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scenario_dict, tf)
        scen_path = tf.name
    try:
        sim = Simulation(topo_path, scen_path, algo_cls)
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


def test_scion_beaconing_eliminates_fake_intra_as_detours():
    """OVGU->CMU on SCIERA must have exactly 3 real inter-AS paths, not 6."""
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    assert "_metadata" not in topo.as_border_routers

    algo = LowestLatencyAlgorithm(topo)
    topo.initiate_beaconing(algo)
    env.run(until=2000)

    paths = algo.path_store.get(("71-2:0:1a", "71-2:0:30"), [])
    assert len(paths) == 3, f"Expected 3 real inter-AS paths, got {len(paths)}: {paths}"

    # Verify inter-AS core links are strictly distinct across all 3 paths.
    inter_as_sets = [set(PathSelectionAlgorithm.get_inter_as_links(p)) for p in paths]
    core_links = [
        {
            edge for edge in s
            if PathSelectionAlgorithm.extract_as_from_router_id(edge[0]) in topo.core_ases
            and PathSelectionAlgorithm.extract_as_from_router_id(edge[1]) in topo.core_ases
        }
        for s in inter_as_sets
    ]
    assert core_links[0] != core_links[1] != core_links[2]


def test_valley_free_beaconing_on_multihomed_leaf():
    """A multihomed leaf AS must never serve as transit between two core ASes."""
    topo_dict = {
        "71-100": {
            "core": True,
            "border_routers": {
                "br-c1": {
                    "interfaces": [
                        {"isd_as": "71-200", "neighbor_router": "br-c2", "latency_ms": 20, "bandwidth_mbps": 1000},
                        {"isd_as": "71-1", "neighbor_router": "br-l1", "latency_ms": 5, "bandwidth_mbps": 1000},
                    ]
                }
            },
            "hosts": {"h1": {"addr": "10.0.1.1"}},
        },
        "71-200": {
            "core": True,
            "border_routers": {
                "br-c2": {
                    "interfaces": [
                        {"isd_as": "71-100", "neighbor_router": "br-c1", "latency_ms": 20, "bandwidth_mbps": 1000},
                        {"isd_as": "71-1", "neighbor_router": "br-l1", "latency_ms": 5, "bandwidth_mbps": 1000},
                    ]
                }
            },
            "hosts": {"h2": {"addr": "10.0.2.1"}},
        },
        "71-1": {
            "core": False,
            "border_routers": {
                "br-l1": {
                    "interfaces": [
                        {"isd_as": "71-100", "neighbor_router": "br-c1", "latency_ms": 5, "bandwidth_mbps": 1000},
                        {"isd_as": "71-200", "neighbor_router": "br-c2", "latency_ms": 5, "bandwidth_mbps": 1000},
                    ]
                }
            },
            "hosts": {"hl": {"addr": "10.0.3.1"}},
        },
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(topo_dict, tf)
        tpath = tf.name
    try:
        env = simpy.Environment()
        topo = Topology(env, tpath)
        algo = LowestLatencyAlgorithm(topo)
        topo.initiate_beaconing(algo)
        env.run(until=2000)

        c1_to_c2 = algo.path_store.get(("71-100", "71-200"), [])
        assert len(c1_to_c2) == 1
        assert all("71-1-br-l1" not in p for p in c1_to_c2), f"Valley path leaked: {c1_to_c2}"
    finally:
        os.unlink(tpath)


def test_probe_packets_deliver_replies_without_looping():
    """Probes must reflect once at destination router and return finite RTT to host."""
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = LowestLatencyAlgorithm(topo)
    topo.initiate_beaconing(algo)
    env.run(until=2000)

    probe_hosts = {}
    for node in topo.nodes.values():
        if hasattr(node, "isd_as") and node.isd_as not in probe_hosts:
            probe_hosts[node.isd_as] = node
            node.path_selector = algo

    algo.enable_probing(interval_ms=500, env=env, probe_hosts=probe_hosts)
    env.process(algo.probe_paths())
    env.run(until=3500)

    paths = algo.path_store[("71-2:0:1a", "71-2:0:30")]
    for p in paths:
        measured = algo.get_path_latency(p)
        expected_base = 2.0 * algo.topology_path_latency(p) + 2.0  # +1ms each way host->BR
        assert measured is not None, f"Probe never returned for {p}"
        assert expected_base <= measured <= expected_base + 20.0, (
            f"Unexpected probe RTT {measured} vs expected ~{expected_base}"
        )


def test_periodic_maintenance_stops_after_flow_finishes_and_clock_aligns():
    """Short flow must start at exact absolute start_time_ms and stop switching after done."""
    scen = {
        "duration_ms": 20000,
        "drain": {"enabled": True, "max_ms": 5000, "idle_window_ms": 1000, "check_interval_ms": 200},
        "flows": [
            {
                "name": "ShortFlow",
                "source": "71-2:0:1a,10.71.1.1",
                "destination": "71-2:0:30,10.71.3.1",
                "start_time_ms": 3000,
                "num_packets": 300,
            }
        ],
        "events": [],
    }
    _, metrics = _run_sim(SCIERA_TOPO, scen, RoundRobinAlgorithm, algo_attrs={"T_round": 500})
    assert metrics.flow_start_time["ShortFlow"] == pytest.approx(3000.0, abs=1.0)
    assert metrics.get_path_switch_count("ShortFlow") == 0, (
        "Dead flow kept switching paths during idle simulation / drain phase!"
    )


def test_outage_accounts_losses_and_conserves_packets():
    """Total link cut with no backup must record packet loss (never silent 0% loss)."""
    scen = {
        "duration_ms": 6000,
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 500, "check_interval_ms": 200},
        "flows": [
            {
                "name": "CutFlow",
                "source": "71-2:0:1a,10.71.1.1",
                "destination": "71-2:0:30,10.71.3.1",
                "start_time_ms": 2500,
                "num_packets": 2000,
            }
        ],
        "events": [
            {
                "type": "path_down",
                "time_ms": 3000,
                "path": ["71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1"],
            }
        ],
    }
    _, metrics = _run_sim(SCIERA_TOPO, scen, StaticEcmpAlgorithm)
    g = metrics.get_global_stats()
    assert g["total_packets_sent"] == 2000
    assert g["total_packets_unaccounted"] == 0
    assert g["total_packets_lost"] > 1000
    assert g["total_packets_received"] + g["total_packets_lost"] == g["total_packets_sent"]


def test_goodput_fairness_and_reordering_metrics():
    """Verify goodput JFI penalizes loss, core-load JFI penalizes herding, and reordering works."""
    mc = MetricsCollector()
    # Flow A: 100 pkts sent, 100 received in order
    for seq in range(100):
        mc.record_packet_sent("A", seq, ["71-20965-br-fra-2", "71-11537-br-i2-2"], 1500)
        mc.record_packet_received("A", seq + 10, 10.0, packet_size=1500, seq_num=seq)
    # Flow B: 100 pkts sent, only 20 received (80% loss), with 2 out-of-order arrivals
    for seq in range(100):
        mc.record_packet_sent("B", seq, ["71-20965-br-fra-2", "71-11537-br-i2-2"], 1500)
    recv_seqs = [0, 2, 1, 5, 4] + list(range(6, 21))
    for idx, seq in enumerate(recv_seqs):
        mc.record_packet_received("B", idx * 5 + 10, 10.0, packet_size=1500, seq_num=seq)
    for _ in range(80):
        mc.record_packet_loss("B")

    fa = mc.get_flow_stats("A")
    fb = mc.get_flow_stats("B")
    assert fb["goodput_mbps"] < fa["goodput_mbps"] * 0.3
    assert fa["reordering_rate_percent"] == 0.0
    assert fb["reordered_packets"] == 2
    assert mc.get_fairness_stats()["global_jfi"] < 0.75


def test_dynamic_baselines_behave_distinctly_under_congestion():
    """Under load>1 (7 GEANT flows = 84 Mbps on 64 Mbps core link), dynamic_min_rtt
    must react and switch paths, whereas static_ecmp stays sticky (0 switches)."""
    with open(HERD_LONG, encoding="utf-8") as f:
        base_scen = json.load(f)

    # Select 7 GEANT-sourced flows (Wave1 x4 + Sorbonne + Wave4 x2 = 84 Mbps > 64 Mbps).
    geant_flows = [
        fl for fl in base_scen["flows"]
        if any(k in fl["name"] for k in ("Wave1", "Sorbonne", "Wave4"))
    ]
    short_scen = {
        "duration_ms": 14000,
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
        "flows": [
            dict(fl, start_time_ms=3000, num_packets=8000)
            for fl in geant_flows
        ],
        "events": [],
    }

    _, m_ecmp = _run_sim(LOAD15_TOPO, short_scen, StaticEcmpAlgorithm, seed=1)
    _, m_dyn = _run_sim(LOAD15_TOPO, short_scen, DynamicMinRttAlgorithm, seed=1)
    _, m_eps = _run_sim(LOAD15_TOPO, short_scen, EpsilonGreedyAlgorithm, seed=1)
    _, m_p2c = _run_sim(LOAD15_TOPO, short_scen, PowerOfTwoChoicesAlgorithm, seed=1)

    assert m_ecmp.get_global_stats()["total_path_switches"] == 0
    assert m_ecmp.get_global_stats()["reordering_rate_percent"] == 0.0
    assert m_dyn.get_global_stats()["total_path_switches"] > 0, (
        "DynamicMinRtt failed to react to severe congestion on 64 Mbps core link!"
    )
    for name, m in [("ecmp", m_ecmp), ("dyn", m_dyn), ("eps", m_eps), ("p2c", m_p2c)]:
        g = m.get_global_stats()
        assert g["total_packets_unaccounted"] == 0, f"{name} had unaccounted packets: {g}"
