"""
Exact Offline Multi-Commodity Flow LP Social Optimum Solver for SCION Topologies.

Given a topology and a set of flows with offered rates (Mbps), computes the exact
path-based multi-commodity LP upper bound over the discovered SCION valley-free paths:
  Stage 1: Maximize total delivered goodput R* = sum_{k,p} r_{k,p}
           s.t. sum_p r_{k,p} <= demand_k  (per flow)
                sum_{k,p: e in p} r_{k,p} <= cap_e  (per directed link e)
                r_{k,p} >= 0
  Stage 2: Lexicographically minimize latency-weighted flow sum_{k,p} lat_p * r_{k,p}
           subject to total delivered goodput >= (1 - 1e-6) * R*.

Also computes the unconstrained max-throughput bound (for closed-loop CC bulk transfers).
"""

import contextlib
import io
import json
import os
import simpy
import numpy as np
from scipy.optimize import linprog

from topology import Topology
from shortest_path_algorithm import ShortestPathAlgorithm


def _discover_all_paths(topology, pairs=None, fast_segment_discovery=False):
    with contextlib.redirect_stdout(io.StringIO()):
        selector = ShortestPathAlgorithm(topology)
        if fast_segment_discovery:
            selector.discover_scion_segments(pairs=pairs, max_core_paths=6, max_combined_per_pair=12)
        else:
            topology.initiate_beaconing(selector)
            topology.env.run(until=2000)
    return selector


def _extract_directed_capacities(topology):
    caps = {}
    for u, node in topology.nodes.items():
        for v, link in node.ports.items():
            caps[(u, v)] = float(link.rate_bytes_per_ms * 8.0 / 1000.0)
    return caps


def solve_mcf_lp(topology_path, flows, flow_demand_mbps=12.0, fast_segment_discovery=False, path_filter_fn=None):
    """
    Solve the exact path-based multi-commodity flow LP for a topology and flow list.

    Parameters
    ----------
    topology_path : str
    flows : list[dict]
        Each flow dict has 'name', 'source', 'destination', optional 'demand_mbps'.
    flow_demand_mbps : float or None
        Default demand per flow in Mbps. If None, flows are unconstrained (max-throughput CC bound).
    fast_segment_discovery : bool

    Returns
    -------
    dict with exact LP bounds: max_goodput_mbps, total_offered_mbps, min_loss_rate_percent,
         min_avg_latency_ms, core_link_load_jfi, peak_core_link_share, per_flow_rates.
    """
    env = simpy.Environment()
    topo = Topology(env, topology_path)
    pairs = list({
        (str(f["source"]).split(",")[0], str(f["destination"]).split(",")[0])
        for f in flows
    })
    selector = _discover_all_paths(topo, pairs=pairs, fast_segment_discovery=fast_segment_discovery)
    caps = _extract_directed_capacities(topo)

    # Enumerate decision variables r_{k,p}
    var_info = []  # (flow_idx, path_tuple, latency_ms, edges_list)
    flow_vars = [[] for _ in range(len(flows))]
    for k, f in enumerate(flows):
        src_as = str(f["source"]).split(",")[0]
        dst_as = str(f["destination"]).split(",")[0]
        paths = selector.path_store.get((src_as, dst_as), [])
        if path_filter_fn is not None:
            paths = path_filter_fn(topo, selector, src_as, dst_as, paths)
        for p in paths:
            p_tuple = tuple(p)
            lat = selector.topology_path_latency(list(p_tuple)) + 2.0  # +2ms host access links
            edges = list(zip(p_tuple[:-1], p_tuple[1:]))
            v_idx = len(var_info)
            var_info.append((k, p_tuple, lat, edges))
            flow_vars[k].append(v_idx)

    n_vars = len(var_info)
    if n_vars == 0:
        return {"status": "no_paths", "max_goodput_mbps": 0.0}

    # Build inequality constraints A_ub @ x <= b_ub
    rows_A = []
    rows_b = []

    # 1. Per-flow demand constraints (when bounded)
    demands = []
    for k, f in enumerate(flows):
        d_k = f.get("demand_mbps", flow_demand_mbps)
        demands.append(d_k)
        if d_k is not None and flow_vars[k]:
            row = np.zeros(n_vars, dtype=float)
            for v in flow_vars[k]:
                row[v] = 1.0
            rows_A.append(row)
            rows_b.append(float(d_k))

    # 2. Directed link capacity constraints
    edge_to_vars = {}
    for v_idx, (_, _, _, edges) in enumerate(var_info):
        for e in edges:
            edge_to_vars.setdefault(e, []).append(v_idx)

    for edge, v_list in edge_to_vars.items():
        cap = caps.get(edge)
        if cap is None:
            continue
        row = np.zeros(n_vars, dtype=float)
        for v in v_list:
            row[v] = 1.0
        rows_A.append(row)
        rows_b.append(cap)

    A_ub = np.array(rows_A, dtype=float)
    b_ub = np.array(rows_b, dtype=float)
    bounds = [(0.0, None)] * n_vars

    # Stage 1: Maximize total delivered throughput
    c1 = -np.ones(n_vars, dtype=float)
    res1 = linprog(c1, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if not res1.success:
        raise RuntimeError(f"LP Stage 1 failed: {res1.message}")

    max_goodput = float(-res1.fun)

    # Stage 2: Minimize latency-weighted flow subject to achieving >= (1 - 1e-6) * max_goodput
    c2 = np.array([lat for (_, _, lat, _) in var_info], dtype=float)
    A_ub2 = np.vstack([A_ub, -np.ones((1, n_vars), dtype=float)])
    b_ub2 = np.append(b_ub, -(1.0 - 1e-6) * max_goodput)
    res2 = linprog(c2, A_ub=A_ub2, b_ub=b_ub2, bounds=bounds, method="highs")
    x = res2.x if res2.success else res1.x

    delivered_total = float(np.sum(x))
    avg_lat = float(np.dot(c2, x) / delivered_total) if delivered_total > 1e-9 else 0.0

    # Per-flow rates and core-link utilization
    per_flow_rates = {}
    for k, f in enumerate(flows):
        rate = sum(float(x[v]) for v in flow_vars[k])
        per_flow_rates[f["name"]] = round(rate, 4)

    # Core-to-core link load JFI
    core_ases = topo.core_ases
    core_loads = {}
    for u, v in topo.graph.edges():
        as_u = u.split("-br")[0]
        as_v = v.split("-br")[0]
        if as_u != as_v and as_u in core_ases and as_v in core_ases:
            core_loads[tuple(sorted((u, v)))] = 0.0

    for v_idx, (_, _, _, edges) in enumerate(var_info):
        r = float(x[v_idx])
        if r <= 1e-9:
            continue
        for u, v in edges:
            as_u = u.split("-br")[0]
            as_v = v.split("-br")[0]
            if as_u != as_v and as_u in core_ases and as_v in core_ases:
                canon = tuple(sorted((u, v)))
                core_loads[canon] = core_loads.get(canon, 0.0) + r

    vals = list(core_loads.values())
    tot_core = sum(vals)
    if vals and tot_core > 1e-9:
        s1 = sum(vals)
        s2 = sum(z * z for z in vals)
        core_jfi = (s1 * s1) / (len(vals) * s2)
        peak_share = max(vals) / tot_core
    else:
        core_jfi = 0.0
        peak_share = 0.0

    total_offered = sum(d for d in demands if d is not None) if all(d is not None for d in demands) else None
    min_loss = (
        max(0.0, (1.0 - delivered_total / total_offered) * 100.0)
        if (total_offered and total_offered > 0)
        else 0.0
    )

    return {
        "status": "optimal",
        "max_goodput_mbps": round(delivered_total, 4),
        "total_offered_mbps": round(total_offered, 4) if total_offered is not None else None,
        "min_loss_rate_percent": round(min_loss, 4),
        "min_avg_latency_ms": round(avg_lat, 4),
        "core_link_load_jfi": round(core_jfi, 6),
        "peak_core_link_share": round(peak_share, 6),
        "per_flow_rates": per_flow_rates,
    }


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.abspath(os.path.join(here, "..", ".."))
    with open(os.path.join(repo, "experiments", "load_test", "thundering_herd_long.json"), encoding="utf-8") as f:
        th = json.load(f)
    flows_13 = th["flows"]
    print("=== LP Optimum on Multihomed SCIERA (13-flow Thundering Herd, 12 Mbps/flow = 156 Mbps) ===")
    for lr in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
        tpath = os.path.join(here, "topologies", f"sciera_mh_load{lr}.json")
        r_cbr = solve_mcf_lp(tpath, flows_13, flow_demand_mbps=12.0)
        r_cc = solve_mcf_lp(tpath, flows_13[:8], flow_demand_mbps=None)
        print(
            f"  load={lr:4.2f}: CBR opt_gp={r_cbr['max_goodput_mbps']:6.2f}/156 Mbps "
            f"min_loss={r_cbr['min_loss_rate_percent']:5.2f}% min_lat={r_cbr['min_avg_latency_ms']:6.2f}ms "
            f"| CC(8 EU flows) max_gp={r_cc['max_goodput_mbps']:6.2f} Mbps"
        )
