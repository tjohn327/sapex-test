"""
Generate all publication topologies for Phase 3 evaluation:
  1. Multihomed SCIERA across load ratios {0.5, 0.75, 1.0, 1.25, 1.5, 2.0}
  2. Analytical parallel-link micro-benchmarks for Theorem 1 delay-stability validation
  3. Shared-bottleneck diamond for Exp 3 TCP-friendliness & interface-level UMCC
  4. Hierarchical multi-ISD SCION topologies (20, 50, 100, 150 ASes) for Exp 6 scalability
"""

import json
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
TOPO_DIR = os.path.join(HERE, "topologies")
os.makedirs(TOPO_DIR, exist_ok=True)


def _add_bidir_link(topo, as_a, br_a, as_b, br_b, lat_ms, bw_mbps):
    topo[as_a]["border_routers"][br_a]["interfaces"].append({
        "isd_as": as_b, "neighbor_router": br_b, "latency_ms": lat_ms, "bandwidth_mbps": bw_mbps
    })
    topo[as_b]["border_routers"][br_b]["interfaces"].append({
        "isd_as": as_a, "neighbor_router": br_a, "latency_ms": lat_ms, "bandwidth_mbps": bw_mbps
    })


def generate_multihomed_sciera():
    base_path = os.path.join(REPO, "topologies", "sciera_large.json")
    with open(base_path, encoding="utf-8") as f:
        base = json.load(f)

    # Add realistic European NREN multihoming (OVGU, KIT, Sorbonne <-> SWITCH; ETHZ <-> GEANT)
    # so leaf ASes have genuinely link-disjoint access uplinks in addition to core diversity.
    mh_links = [
        ("71-2:0:1a", "br-ovgu-1", "71-559", "br-switch-1", 14, 1000),
        ("71-2:0:1d", "br-kit-1", "71-559", "br-switch-1", 9, 1000),
        ("71-2:0:26", "br-sorb-1", "71-559", "br-switch-1", 10, 1000),
        ("71-2:0:25", "br-ethz-1", "71-20965", "br-fra-1", 11, 1000),
    ]
    for args in mh_links:
        _add_bidir_link(base, *args)

    core = {k for k, v in base.items() if k != "_metadata" and v.get("core")}
    peak_offered_mbps = 96.0
    load_ratios = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]

    for lr in load_ratios:
        cap = max(10, round(peak_offered_mbps / lr))
        topo = json.loads(json.dumps(base))
        for isd_as in core:
            for router in topo[isd_as]["border_routers"].values():
                for iface in router["interfaces"]:
                    if iface["isd_as"] in core:
                        iface["bandwidth_mbps"] = cap
        topo["_metadata"]["derived"] = (
            f"Multihomed SCIERA (load_ratio={lr}, core_capacity={cap} Mbps)"
        )
        out = os.path.join(TOPO_DIR, f"sciera_mh_load{lr}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(topo, f, indent=1)
        print(f"Wrote {os.path.relpath(out, REPO)} (core={cap} Mbps)")


def generate_micro_parallel():
    """3-path parallel congestion game parameterized by base delay D in {30, 110, 210, 310} ms.
    With T_round = 200 ms and causal round-trip feedback RTT >= 2D, these four delays span
    genuine multi-epoch discrete feedback lags d = ceil(RTT / T_round) in {1, 2, 3, 4}."""
    for d_ms in (30, 110, 210, 310):
        topo = {
            "_metadata": {"description": f"Analytical 3-path parallel congestion game (D={d_ms}ms)"},
            "71-100": {
                "core": True,
                "border_routers": {"br-c1": {"interfaces": []}},
                "hosts": {},
            },
            "71-101": {
                "core": True,
                "border_routers": {"br-c2": {"interfaces": []}},
                "hosts": {},
            },
            "71-102": {
                "core": True,
                "border_routers": {"br-c3": {"interfaces": []}},
                "hosts": {},
            },
            "71-1": {
                "core": False,
                "border_routers": {"br-src": {"interfaces": []}},
                "hosts": {f"src{i}": {"addr": f"10.1.0.{i}"} for i in range(1, 17)},
            },
            "71-2": {
                "core": False,
                "border_routers": {"br-dst": {"interfaces": []}},
                "hosts": {f"dst{i}": {"addr": f"10.2.0.{i}"} for i in range(1, 17)},
            },
        }
        # Three completely disjoint parallel paths with heterogeneous base propagation delays
        # Path 1: D ms (60 Mbps bottleneck), Path 2: 1.4*D ms (60 Mbps), Path 3: 2.2*D ms (60 Mbps)
        _add_bidir_link(topo, "71-1", "br-src", "71-100", "br-c1", max(2, d_ms // 2), 60)
        _add_bidir_link(topo, "71-100", "br-c1", "71-2", "br-dst", max(2, d_ms - d_ms // 2), 1000)

        d2 = int(round(1.4 * d_ms))
        _add_bidir_link(topo, "71-1", "br-src", "71-101", "br-c2", max(2, d2 // 2), 60)
        _add_bidir_link(topo, "71-101", "br-c2", "71-2", "br-dst", max(2, d2 - d2 // 2), 1000)

        d3 = int(round(2.2 * d_ms))
        _add_bidir_link(topo, "71-1", "br-src", "71-102", "br-c3", max(2, d3 // 2), 60)
        _add_bidir_link(topo, "71-102", "br-c3", "71-2", "br-dst", max(2, d3 - d3 // 2), 1000)

        out = os.path.join(TOPO_DIR, f"micro_parallel_d{d_ms}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(topo, f, indent=1)
        print(f"Wrote {os.path.relpath(out, REPO)}")


def generate_micro_shared_bottleneck():
    """
    Shared-Bottleneck Diamond Topology for Exp 3 (TCP-friendliness & interface-level UMCC).

    Paths from 71-1 (Src) -> 71-2 (Dst):
      P1 (25 ms): 71-1 -> CoreA (71-10) -> CoreBN (71-20) ==[50 Mbps e*]==> CoreAgg (71-30) -> 71-2
      P2 (28 ms): 71-1 -> CoreB (71-11) -> CoreBN (71-20) ==[50 Mbps e*]==> CoreAgg (71-30) -> 71-2
      P3 (35 ms): 71-1 -> CoreC (71-12) ==[50 Mbps disjoint]==> 71-2
    Background single-path TCP flow:
      71-3 (BgSrc) -> CoreBN (71-20) ==[50 Mbps e*]==> CoreAgg (71-30) -> 71-4 (BgDst)
    Note: All 3 paths share br-src-1 and br-dst-1 on different SCION interfaces, proving
    interface-level UMCC distinguishes the exact shared link e*=(br-bn-2, br-agg-1).
    """
    topo = {
        "_metadata": {"description": "Shared-bottleneck diamond with avoidable core bottleneck e* (50 Mbps)"},
        "71-10": {"core": True, "border_routers": {"br-a": {"interfaces": []}}, "hosts": {}},
        "71-11": {"core": True, "border_routers": {"br-b": {"interfaces": []}}, "hosts": {}},
        "71-12": {"core": True, "border_routers": {"br-c": {"interfaces": []}}, "hosts": {}},
        "71-20": {"core": True, "border_routers": {"br-bn-1": {"interfaces": []}, "br-bn-2": {"interfaces": []}}, "hosts": {}},
        "71-30": {"core": True, "border_routers": {"br-agg-1": {"interfaces": []}, "br-agg-2": {"interfaces": []}}, "hosts": {}},
        "71-1": {
            "core": False,
            "border_routers": {"br-src-1": {"interfaces": []}},
            "hosts": {f"mp{i}": {"addr": f"10.1.0.{i}"} for i in range(1, 5)},
        },
        "71-2": {
            "core": False,
            "border_routers": {"br-dst-1": {"interfaces": []}},
            "hosts": {f"mpdst{i}": {"addr": f"10.2.0.{i}"} for i in range(1, 5)},
        },
        "71-3": {
            "core": False,
            "border_routers": {"br-bgsrc-1": {"interfaces": []}},
            "hosts": {f"bg{i}": {"addr": f"10.3.0.{i}"} for i in range(1, 5)},
        },
        "71-4": {
            "core": False,
            "border_routers": {"br-bgdst-1": {"interfaces": []}},
            "hosts": {f"bgdst{i}": {"addr": f"10.4.0.{i}"} for i in range(1, 5)},
        },
    }

    # P1: Src -> CoreA -> CoreBN (fast ingress to shared bottleneck)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-10", "br-a", 5, 1000)
    _add_bidir_link(topo, "71-10", "br-a", "71-20", "br-bn-1", 5, 1000)

    # P2: Src -> CoreB -> CoreBN (nearly equal RTT ingress to SAME shared bottleneck)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-11", "br-b", 5, 1000)
    _add_bidir_link(topo, "71-11", "br-b", "71-20", "br-bn-1", 6, 1000)

    # Shared bottleneck inter-AS link e*: CoreBN -> CoreAgg (50 Mbps!)
    _add_bidir_link(topo, "71-20", "br-bn-2", "71-30", "br-agg-1", 10, 50)
    _add_bidir_link(topo, "71-30", "br-agg-2", "71-2", "br-dst-1", 5, 1000)

    # P3: Disjoint 50 Mbps path via CoreC (35 ms)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-12", "br-c", 17, 50)
    _add_bidir_link(topo, "71-12", "br-c", "71-2", "br-dst-1", 18, 1000)

    # Background single-path TCP hosts directly attached to CoreBN and CoreAgg
    # Equal one-way base latency (8 + 10 + 7 = 25 ms) to P1 (5 + 5 + 10 + 5 = 25 ms)
    # to eliminate RTT-bias confounds in TCP-friendliness measurement.
    _add_bidir_link(topo, "71-3", "br-bgsrc-1", "71-20", "br-bn-1", 8, 1000)
    _add_bidir_link(topo, "71-30", "br-agg-2", "71-4", "br-bgdst-1", 7, 1000)

    out = os.path.join(TOPO_DIR, "micro_shared_bottleneck.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(topo, f, indent=1)
    print(f"Wrote {os.path.relpath(out, REPO)}")


def generate_micro_bridge_access():
    """
    Single-Homed Access-Bridge Topology for Exp 3B (E_bridge Exclusion Validation).

    Leaf AS 71-1 connects to local ISP Core 71-10 via a single 100 Mbps access bridge
    e_bridge = (71-1-br-src-1, 71-10-br-isp-1) (5 ms). Behind 71-10, two completely
    disjoint 40 Mbps core trunks connect to destination 71-2:
      P1 (25 ms): 71-1 ==[100M e_bridge]==> 71-10 ==[40M]==> 71-20 (CoreA) -> 71-2
      P2 (27 ms): 71-1 ==[100M e_bridge]==> 71-10 ==[40M]==> 71-21 (CoreB) -> 71-2

    When a multipath flow saturates both independent 40 Mbps core trunks (80 Mbps total <
    100 Mbps access bridge), both P1 and P2 observe concurrent AIMD congestion while
    e_bridge is uncongested. Vanilla interface-intersection UMCC without E_bridge
    subtraction intersects E(P1) cap E(P2) = {e_bridge}, falsely flags e_bridge as a
    shared bottleneck, and suppresses P2 (halving throughput from ~78 to ~39 Mbps).
    SAPEX-2 subtracts E_bridge = cap_{p in P} E(p) and sustains full ~78 Mbps.
    """
    topo = {
        "_metadata": {"description": "Single-homed access bridge (100 Mbps) feeding two disjoint 40 Mbps core trunks"},
        "71-10": {
            "core": True,
            "border_routers": {"br-isp-1": {"interfaces": []}, "br-isp-2": {"interfaces": []}},
            "hosts": {},
        },
        "71-20": {"core": True, "border_routers": {"br-ca": {"interfaces": []}}, "hosts": {}},
        "71-21": {"core": True, "border_routers": {"br-cb": {"interfaces": []}}, "hosts": {}},
        "71-1": {
            "core": False,
            "border_routers": {"br-src-1": {"interfaces": []}},
            "hosts": {f"src{i}": {"addr": f"10.1.0.{i}"} for i in range(1, 5)},
        },
        "71-2": {
            "core": False,
            "border_routers": {"br-dst-1": {"interfaces": []}},
            "hosts": {f"dst{i}": {"addr": f"10.2.0.{i}"} for i in range(1, 5)},
        },
    }

    # Unavoidable 100 Mbps single-homed access bridge e_bridge
    _add_bidir_link(topo, "71-1", "br-src-1", "71-10", "br-isp-1", 5, 100)

    # Two independent disjoint 40 Mbps core trunks behind the ISP
    _add_bidir_link(topo, "71-10", "br-isp-2", "71-20", "br-ca", 15, 40)
    _add_bidir_link(topo, "71-20", "br-ca", "71-2", "br-dst-1", 5, 1000)

    _add_bidir_link(topo, "71-10", "br-isp-2", "71-21", "br-cb", 17, 40)
    _add_bidir_link(topo, "71-21", "br-cb", "71-2", "br-dst-1", 5, 1000)

    out = os.path.join(TOPO_DIR, "micro_bridge_access.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(topo, f, indent=1)
    print(f"Wrote {os.path.relpath(out, REPO)}")


def generate_micro_bridge_sweep():
    """
    Single-Homed Access-Bridge Capacity Sweep (Exp 3C):
      C_bridge in {40, 50, 60, 80, 100} Mbps feeding two disjoint 40 Mbps core trunks
      (80 Mbps aggregate downstream). Stub AS 71-1 hosts both an MP flow (10.1.0.1)
      and a competing single-path TCP flow (10.1.0.2) sharing the stub access bridge.
      - When C_bridge < 80 Mbps (40, 50, 60 Mbps): e_bridge is the true bottleneck!
        Uncoupled bridge exclusion violates TCP fairness (~66% share), whereas SAPEX's
        Tier-2 selective OLIA coupling restores fair ~50% sharing.
      - When C_bridge >= 80 Mbps (100 Mbps): downstream trunks are bottlenecks; Tier-2
        selective OLIA coupling fills both trunks without vanilla UMCC's -40% collapse.
    """
    for cap_b in (40, 50, 60, 80, 100):
        topo = {
            "_metadata": {
                "description": f"Single-homed access bridge ({cap_b} Mbps) feeding 2x40 Mbps core trunks"
            },
            "71-10": {
                "core": True,
                "border_routers": {"br-isp-1": {"interfaces": []}, "br-isp-2": {"interfaces": []}},
                "hosts": {},
            },
            "71-20": {"core": True, "border_routers": {"br-ca": {"interfaces": []}}, "hosts": {}},
            "71-21": {"core": True, "border_routers": {"br-cb": {"interfaces": []}}, "hosts": {}},
            "71-1": {
                "core": False,
                "border_routers": {"br-src-1": {"interfaces": []}},
                "hosts": {
                    "mp1": {"addr": "10.1.0.1"},
                    "bg1": {"addr": "10.1.0.2"},
                },
            },
            "71-2": {
                "core": False,
                "border_routers": {"br-dst-1": {"interfaces": []}},
                "hosts": {
                    "mpdst1": {"addr": "10.2.0.1"},
                },
            },
            "71-4": {
                "core": False,
                "border_routers": {"br-bgdst-1": {"interfaces": []}},
                "hosts": {
                    "bgdst1": {"addr": "10.4.0.1"},
                },
            },
        }
        _add_bidir_link(topo, "71-1", "br-src-1", "71-10", "br-isp-1", 5, cap_b)
        # Equal 25 ms one-way RTT on both MP trunks AND on Bg-TCP's disjoint egress
        # so Bg-TCP shares ONLY e_bridge with MP-Flow (zero downstream trunk confound).
        _add_bidir_link(topo, "71-10", "br-isp-2", "71-20", "br-ca", 15, 40)
        _add_bidir_link(topo, "71-20", "br-ca", "71-2", "br-dst-1", 5, 1000)
        _add_bidir_link(topo, "71-10", "br-isp-2", "71-21", "br-cb", 16, 40)
        _add_bidir_link(topo, "71-21", "br-cb", "71-2", "br-dst-1", 4, 1000)
        _add_bidir_link(topo, "71-10", "br-isp-2", "71-4", "br-bgdst-1", 20, 1000)

        out = os.path.join(TOPO_DIR, f"micro_bridge_cap{cap_b}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(topo, f, indent=1)
        print(f"Wrote {os.path.relpath(out, REPO)}")


def generate_micro_intra_as_bottleneck():
    """
    Opaque Intra-AS Shared Bottleneck Topology (Exp 3D):
      Two multipath routes P1 and P2 share ZERO inter-AS edges (E(P1) cap E(P2) = empty!),
      yet both traverse an opaque 50 Mbps internal backbone link (br-in <-> br-out)
      inside transit core AS 71-20, competing with a background single-path TCP flow
      (71-3 -> 71-20 -> 71-4) of equal base RTT (25 ms).
      Pure interface-intersection SBD is structurally blind here, whereas SAPEX's Tier-2
      selective OLIA coupling detects correlated congestion and restores TCP fairness.
    """
    topo = {
        "_metadata": {
            "description": "Opaque intra-AS 50 Mbps bottleneck inside transit core AS 71-20 (zero shared inter-AS edges)"
        },
        "71-10": {"core": True, "border_routers": {"br-a": {"interfaces": []}}, "hosts": {}},
        "71-11": {"core": True, "border_routers": {"br-b": {"interfaces": []}}, "hosts": {}},
        "71-20": {
            "core": True,
            "border_routers": {
                "br-in": {"interfaces": []},
                "br-out": {"interfaces": []},
            },
            "hosts": {},
        },
        "71-30": {"core": True, "border_routers": {"br-d1": {"interfaces": []}}, "hosts": {}},
        "71-31": {"core": True, "border_routers": {"br-d2": {"interfaces": []}}, "hosts": {}},
        "71-1": {
            "core": False,
            "border_routers": {"br-src-1": {"interfaces": []}},
            "hosts": {"mp1": {"addr": "10.1.0.1"}},
        },
        "71-2": {
            "core": False,
            "border_routers": {"br-dst-1": {"interfaces": []}},
            "hosts": {"mpdst1": {"addr": "10.2.0.1"}},
        },
        "71-3": {
            "core": False,
            "border_routers": {"br-bgsrc-1": {"interfaces": []}},
            "hosts": {"bg1": {"addr": "10.3.0.1"}},
        },
        "71-4": {
            "core": False,
            "border_routers": {"br-bgdst-1": {"interfaces": []}},
            "hosts": {"bgdst1": {"addr": "10.4.0.1"}},
        },
    }
    # Explicit 50 Mbps opaque intra-AS bottleneck link inside Core AS 71-20!
    _add_bidir_link(topo, "71-20", "br-in", "71-20", "br-out", 10, 50)

    # Path 1: 71-1 -> 71-10 -> 71-20(in -> out) -> 71-30 -> 71-2 (5+3+10+3+4 = 25 ms)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-10", "br-a", 5, 1000)
    _add_bidir_link(topo, "71-10", "br-a", "71-20", "br-in", 3, 1000)
    _add_bidir_link(topo, "71-20", "br-out", "71-30", "br-d1", 3, 1000)
    _add_bidir_link(topo, "71-30", "br-d1", "71-2", "br-dst-1", 4, 1000)

    # Path 2: 71-1 -> 71-11 -> 71-20(in -> out) -> 71-31 -> 71-2 (4+4+10+4+3 = 25 ms)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-11", "br-b", 4, 1000)
    _add_bidir_link(topo, "71-11", "br-b", "71-20", "br-in", 4, 1000)
    _add_bidir_link(topo, "71-20", "br-out", "71-31", "br-d2", 4, 1000)
    _add_bidir_link(topo, "71-31", "br-d2", "71-2", "br-dst-1", 3, 1000)

    # Background single-path TCP: 71-3 -> 71-20(in -> out) -> 71-4 (8+10+7 = 25 ms)
    _add_bidir_link(topo, "71-3", "br-bgsrc-1", "71-20", "br-in", 8, 1000)
    _add_bidir_link(topo, "71-20", "br-out", "71-4", "br-bgdst-1", 7, 1000)

    out = os.path.join(TOPO_DIR, "micro_intra_as_bottleneck.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(topo, f, indent=1)
    print(f"Wrote {os.path.relpath(out, REPO)}")


def generate_micro_dual_homed_partial_overlap():
    """
    Dual-Homed Partial-Overlap Uncongested Uplink Topology (for Exp 3E SBD Stress Suite):
      Stub AS 71-1 is dual-homed to ISP-A (71-10, 100 Mbps uncongested uplink A) and
      ISP-B (71-11, 40 Mbps). ISP-A splits into two disjoint 40 Mbps core trunks (P1, P2).
      Because P3 uses ISP-B, uplink A is NOT in E_bridge, yet uplink A is UNCONGESTED
      while P1 and P2 saturate their separate 40 Mbps core trunks. Tests false-positive
      susceptibility of partial-overlap interface intersection honestly.
    """
    topo = {
        "_metadata": {
            "description": "Dual-homed stub with uncongested 100 Mbps partial-overlap uplink A feeding 2x40 Mbps trunks + 3rd trunk via uplink B"
        },
        "71-10": {
            "core": True,
            "border_routers": {"br-a1": {"interfaces": []}, "br-a2": {"interfaces": []}},
            "hosts": {},
        },
        "71-11": {"core": True, "border_routers": {"br-b1": {"interfaces": []}}, "hosts": {}},
        "71-20": {"core": True, "border_routers": {"br-c1": {"interfaces": []}}, "hosts": {}},
        "71-21": {"core": True, "border_routers": {"br-c2": {"interfaces": []}}, "hosts": {}},
        "71-1": {
            "core": False,
            "border_routers": {"br-src-1": {"interfaces": []}},
            "hosts": {"src1": {"addr": "10.1.0.1"}},
        },
        "71-2": {
            "core": False,
            "border_routers": {"br-dst-1": {"interfaces": []}},
            "hosts": {"dst1": {"addr": "10.2.0.1"}},
        },
    }
    # Uplink A (uncongested 100 Mbps, shared by P1 and P2 ONLY -- NOT in E_bridge!)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-10", "br-a1", 5, 100)
    _add_bidir_link(topo, "71-10", "br-a2", "71-20", "br-c1", 15, 40)
    _add_bidir_link(topo, "71-20", "br-c1", "71-2", "br-dst-1", 5, 1000)
    _add_bidir_link(topo, "71-10", "br-a2", "71-21", "br-c2", 19, 40)
    _add_bidir_link(topo, "71-21", "br-c2", "71-2", "br-dst-1", 5, 1000)

    # Uplink B (independent 40 Mbps trunk P3)
    _add_bidir_link(topo, "71-1", "br-src-1", "71-11", "br-b1", 24, 40)
    _add_bidir_link(topo, "71-11", "br-b1", "71-2", "br-dst-1", 12, 1000)

    out = os.path.join(TOPO_DIR, "micro_dual_homed_partial.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(topo, f, indent=1)
    print(f"Wrote {os.path.relpath(out, REPO)}")


def generate_multi_isd_topologies():
    """
    Generate hierarchical multi-ISD SCION topologies for N in {20, 50, 100, 150} ASes
    across 4 ISDs (71=EU, 72=US, 73=APAC, 74=LATAM).
    Each ISD has 3 core ASes (full intra-ISD core mesh) + inter-ISD core links +
    multihomed customer leaf ASes (2 core uplinks each for path diversity).
    """
    isds = [71, 72, 73, 74]
    inter_isd_lat = {
        (71, 72): 80, (71, 73): 135, (71, 74): 110,
        (72, 73): 115, (72, 74): 75, (73, 74): 150,
    }

    for n_ases in (20, 50, 100, 150):
        rng = random.Random(1000 + n_ases)
        cores_per_isd = 2 if n_ases == 20 else 3
        topo = {
            "_metadata": {
                "description": f"Multi-ISD hierarchical SCION topology ({n_ases} ASes, 4 ISDs)"
            }
        }
        core_list_by_isd = {}

        # Create core ASes
        for isd in isds:
            core_list_by_isd[isd] = []
            for c_idx in range(1, cores_per_isd + 1):
                as_id = f"{isd}-{100 + c_idx}"
                core_list_by_isd[isd].append(as_id)
                topo[as_id] = {
                    "core": True,
                    "border_routers": {
                        "br-core-1": {"interfaces": []},
                        "br-edge-1": {"interfaces": []},
                    },
                    "hosts": {f"mgmt": {"addr": f"10.{isd}.{c_idx}.1"}},
                }

        # Intra-ISD core mesh
        for isd in isds:
            cs = core_list_by_isd[isd]
            for i in range(len(cs)):
                for j in range(i + 1, len(cs)):
                    _add_bidir_link(topo, cs[i], "br-core-1", cs[j], "br-core-1", rng.randint(8, 22), 60)

        # Inter-ISD core links (2 parallel inter-ISD links between every ISD pair, 35 Mbps to induce real congestion at scale)
        for i in range(len(isds)):
            for j in range(i + 1, len(isds)):
                a, b = isds[i], isds[j]
                base_lat = inter_isd_lat[(a, b)]
                ca = core_list_by_isd[a]
                cb = core_list_by_isd[b]
                for k in range(min(2, len(ca), len(cb))):
                    _add_bidir_link(
                        topo, ca[k], "br-core-1", cb[k], "br-core-1",
                        base_lat + rng.randint(-5, 10), 35
                    )

        # Create multihomed customer leaf ASes up to n_ases
        n_cores = len(isds) * cores_per_isd
        n_leaves = max(4, n_ases - n_cores)
        for l_idx in range(n_leaves):
            isd = isds[l_idx % len(isds)]
            as_id = f"{isd}-2:0:{l_idx + 1:x}"
            topo[as_id] = {
                "core": False,
                "border_routers": {"br-1": {"interfaces": []}},
                "hosts": {
                    "h1": {"addr": f"10.{isd}.{10 + (l_idx // 200)}.{(l_idx % 200) + 1}"},
                },
            }
            # Dual-home every leaf AS to 2 distinct core ASes inside its ISD
            cs = core_list_by_isd[isd]
            chosen_cores = rng.sample(cs, min(2, len(cs)))
            for idx_c, c_as in enumerate(chosen_cores):
                lat = rng.randint(3, 12) + idx_c * 6
                _add_bidir_link(topo, as_id, "br-1", c_as, "br-edge-1", lat, 200)

        out = os.path.join(TOPO_DIR, f"multi_isd_{n_ases}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(topo, f, indent=1)
        print(f"Wrote {os.path.relpath(out, REPO)} ({len(topo) - 1} ASes)")


if __name__ == "__main__":
    generate_multihomed_sciera()
    generate_micro_parallel()
    generate_micro_shared_bottleneck()
    generate_micro_bridge_access()
    generate_micro_bridge_sweep()
    generate_micro_intra_as_bottleneck()
    generate_micro_dual_homed_partial_overlap()
    generate_multi_isd_topologies()
