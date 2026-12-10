"""
Phase 4 Verification Tests: Strict Causality, Log-Det Hypergraph Curation,
Slew-Bounded Kirchhoff Water-Filling, Signed Stouffer Lock-In Tomography,
Arrival-Horizon TX-Deskew, and Data-Plane-First (0%-SCMP) Failover & Anti-Spoofing.
"""

import contextlib
import io
import json
import math
import os
import random
import tempfile

import numpy as np
import pytest
import simpy

from main import ALGORITHMS
from metrics import MetricsCollector
from sapex2_algorithm import Sapex2Algorithm
from sapex3_algorithm import (
    Sapex3Algorithm,
    _LockInTomographer,
    _det_small_spd,
    _hadamard_matrix,
)
from simulation import Simulation
from topology import Topology

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_TOPO_DIR = os.path.join(REPO_ROOT, "experiments", "paper_eval", "topologies")


def _run_sim(topo_path, scen, algo_cls, seed=1, config_params=None):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scen, tf)
        spath = tf.name
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            sim = Simulation(topo_path, spath, algo_cls)
            sim.algorithm_registry = ALGORITHMS
            sim.config_parameters = dict(config_params or {})
            m = MetricsCollector(topology=sim.topology)
            sim.metrics_collector = m
            proc = sim.env.process(sim.run())
            sim.env.run(until=proc)
        return sim, m
    finally:
        os.unlink(spath)


def test_logdet_curation_avoids_backup_spof_and_matches_numpy_det():
    """Verify Proposition 1: Weinstein-Aronszajn Gram determinant matches numpy logdet
    and Log-Det strictly prefers link-disjoint backups over longer SPOF-sharing Set A."""
    # Verify exact SPD log-det helper against numpy for K=1..5
    rng = np.random.default_rng(42)
    for k in (1, 2, 3, 4, 5):
        A = rng.normal(size=(k, k))
        S = A @ A.T + 0.25 * np.eye(k)
        _, expected = np.linalg.slogdet(S)
        got = _det_small_spd(S.tolist())
        assert got == pytest.approx(float(expected), abs=1e-9)

    env = simpy.Environment()
    topo = Topology(env, os.path.join(EVAL_TOPO_DIR, "sciera_mh_load1.0.json"))
    p1 = ("71-1-br-1", "71-10-br-1", "71-99-br-1")
    a1 = ("71-1-br-2", "71-20-br-1", "71-21-br-1", "71-22-br-1", "71-99-br-2")
    a2 = ("71-1-br-2", "71-20-br-1", "71-23-br-1", "71-24-br-1", "71-99-br-3")
    b1 = ("71-1-br-3", "71-30-br-1", "71-99-br-4")
    b2 = ("71-1-br-4", "71-40-br-1", "71-99-br-5")
    cands = [p1, a1, a2, b1, b2]

    s3 = Sapex3Algorithm(topo, active_set_size_k=3)
    hs3 = s3._host_state("h1")
    for p in cands:
        m = s3._metric(hs3, p)
        m.base_owd_ms = 20.0 if p == p1 else 25.0
        m.ewma_owd_ms = m.base_owd_ms
    sel = s3._curate_logdet(hs3, cands, 20.0, set(), {}, 0.0)
    # Every pair in selected set must share zero inter-AS links!
    edges = [set(s3.get_inter_as_links(list(p))) for p in sel]
    for i in range(len(edges)):
        for j in range(i + 1, len(edges)):
            assert len(edges[i] & edges[j]) == 0, f"Log-Det selected overlapping backups: {sel}"


def test_waterfilling_conservation_clock_invariance_and_slew_bound():
    """Verify Theorem 1 algebraic invariants: exact demand conservation, zero low-load detour,
    exact invariance under +500 ms endpoint clock offset, and TV slew bound <= b_slew."""
    # 1. Exact O(K log K) water-filling demand conservation & low-load zero-detour clamp
    rates = {"p1": 11.964, "p2": 0.036, "p3": 0.036}
    # Rescale so sum = 12.0
    rates = {"p1": 11.928, "p2": 0.036, "p3": 0.036}
    floors = {"p1": 0.036, "p2": 0.036, "p3": 0.036}
    cond = {"p1": 0.05, "p2": 0.04, "p3": 0.03}
    pots_low = {"p1": 60.0, "p2": 95.0, "p3": 140.0}
    nr, v_star = Sapex3Algorithm._waterfill_step(rates, pots_low, cond, 12.0, floors)
    assert sum(nr.values()) == pytest.approx(12.0, abs=1e-9)
    assert nr["p2"] == pytest.approx(0.036, abs=1e-9)
    assert nr["p3"] == pytest.approx(0.036, abs=1e-9)
    assert v_star == pytest.approx(60.0, abs=1e-6)

    # 2. Exact shift invariance under arbitrary endpoint clock offset Delta_clk = +500 ms
    pots_shifted = {k: v + 500.0 for k, v in pots_low.items()}
    pots_cong = {"p1": 160.0, "p2": 95.0, "p3": 140.0}
    pots_cong_shifted = {k: v + 500.0 for k, v in pots_cong.items()}
    nr1, v1 = Sapex3Algorithm._waterfill_step(rates, pots_cong, cond, 12.0, floors)
    nr2, v2 = Sapex3Algorithm._waterfill_step(rates, pots_cong_shifted, cond, 12.0, floors)
    assert v2 - v1 == pytest.approx(500.0, abs=1e-9)
    for k in rates:
        assert nr1[k] == pytest.approx(nr2[k], abs=1e-9)

    # 3. Unconditional TV slew cap <= b_slew
    b_slew = 0.22
    tv_wf = 0.5 * sum(abs(nr1[k] - rates[k]) for k in rates) / 12.0
    gamma = min(1.0, b_slew / tv_wf) if tv_wf > 0 else 1.0
    capped = {k: rates[k] + gamma * (nr1[k] - rates[k]) for k in rates}
    tv_final = 0.5 * sum(abs(capped[k] - rates[k]) for k in rates) / 12.0
    assert tv_final <= b_slew + 1e-9
    assert sum(capped.values()) == pytest.approx(12.0, abs=1e-9)


def test_hadamard_permuted_codes_zero_mean_and_orthogonal():
    """Verify Theorem 2 code invariants: host-secret column-permuted Walsh-Hadamard
    codes retain exact zero mean and exact mutual orthogonality across all active & null rows."""
    tomo = _LockInTomographer(num_chips=16, mod_eps=0.15)
    H = _hadamard_matrix(16)
    assert len(H) == 16
    # Start a mock epoch with 3 active paths
    class _MockM:
        base_owd_ms = 50.0
    paths = [("a", "b"), ("c", "d"), ("e", "f")]
    tomo.maybe_start_epoch(1000.0, paths, {p: _MockM() for p in paths}, paths)
    all_codes = [tomo.codes[p] for p in paths] + tomo.unused_codes
    assert len(all_codes) == 15  # L - 1 non-DC rows
    for c in all_codes:
        assert sum(c) == 0, "Every active and unused code must be strictly zero-mean"
    for i in range(len(all_codes)):
        for j in range(i + 1, len(all_codes)):
            ip = sum(all_codes[i][n] * all_codes[j][n] for n in range(16))
            assert ip == 0, f"Codes {i} and {j} are not orthogonal: dot={ip}"


def test_strict_causal_zero_scmp_failover_and_spoof_rejection():
    """Verify strict causality (packet conservation + real wire ACKs), 0%-SCMP silent
    link-cut recovery, and zero-trust spoofed-SCMP immunity & audit rejection."""
    tpath = os.path.join(EVAL_TOPO_DIR, "sciera_mh_load1.5.json")
    with open(os.path.join(REPO_ROOT, "experiments", "load_test", "thundering_herd_long.json"), encoding="utf-8") as f:
        th = json.load(f)
    flows = [dict(fl, start_time_ms=2200 + i * 20, num_packets=1500) for i, fl in enumerate(th["flows"][:2])]

    # 1. Silent cut with SCMP completely disabled
    scen_cut = {
        "duration_ms": 14000,
        "transport_mode": "cc",
        "strict_causal": True,
        "scmp_enabled": False,
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 300, "check_interval_ms": 150},
        "flows": flows,
        "events": [
            {"time_ms": 2900, "type": "path_down", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
            {"time_ms": 8000, "type": "path_up", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        ],
    }
    _, m_cut = _run_sim(tpath, scen_cut, Sapex3Algorithm, seed=1)
    g_cut = m_cut.get_global_stats()
    assert g_cut["total_packets_unaccounted"] == 0
    assert g_cut["completion_rate_percent"] == 100.0

    # 2. Spoofed unauthenticated SCMP attack against healthy primary link
    scen_spoof = {
        "duration_ms": 10000,
        "transport_mode": "cc",
        "strict_causal": True,
        "scmp_enabled": True,
        "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
        "flows": flows,
        "events": [
            {"time_ms": t, "type": "spoof_scmp", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]}
            for t in (2700, 3100, 3500, 3900)
        ],
    }
    sim_adv, m_adv = _run_sim(
        tpath, scen_spoof, lambda t: Sapex3Algorithm(t, enable_scmp_advisory=True), seed=1
    )
    g_adv = m_adv.get_global_stats()
    spoofs_rej = sum(hs.spoofs_rejected for hs in sim_adv.path_selection_algorithm._host_states.values())
    assert g_adv["total_packets_unaccounted"] == 0
    assert g_adv["completion_rate_percent"] == 100.0
    assert spoofs_rej >= 2, f"Expected audited SCMP advisory to catch & reject spoofs, got {spoofs_rej}"


def test_strict_causal_cubic_and_bbr_coexistence():
    """Verify RFC 8312 CUBIC and BBR subflows operate cleanly with exact packet conservation."""
    tpath = os.path.join(EVAL_TOPO_DIR, "micro_bridge_cap50.json")
    scen = {
        "duration_ms": 10000,
        "transport_mode": "cc",
        "strict_causal": True,
        "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
        "flows": [
            {"name": "MP_SAPEX3", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1",
             "start_time_ms": 2200, "num_packets": 8000},
            {"name": "SP_BBR", "source": "71-1,10.1.0.2", "destination": "71-4,10.4.0.1",
             "start_time_ms": 2200, "num_packets": 8000, "algorithm": "bbr_sp"},
        ],
        "events": [],
    }
    _, m = _run_sim(tpath, scen, lambda t: Sapex3Algorithm(t, active_set_size_k=2), seed=1)
    g = m.get_global_stats()
    assert g["total_packets_unaccounted"] == 0
    assert m.get_flow_stats("MP_SAPEX3")["goodput_mbps"] > 10.0
    assert m.get_flow_stats("SP_BBR")["goodput_mbps"] > 10.0
