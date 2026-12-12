#!/usr/bin/env python3
"""Cross-Language Golden-Vector Parity Suite for SAPEX-NG v3.2.

Proves max |diff| < 1e-6 across:
  - Canonical C++20 core:  ns3/sapex_v3_core.h  (via ns3/sapex_v3_trace_driver.cc)
  - Production Go v3.2:    go-sapex/pkg/v3core  (via go-sapex/cmd/parity-driver)
  - Reference Python v3.2: sapex_v3_core.py

Across 11 rich multi-thousand-event deterministic traces covering every active v3.2 subsystem.
"""

from __future__ import annotations

import atexit
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import sapex_v3_core as pycore  # noqa: E402

_TMP_DIR = Path(tempfile.mkdtemp(prefix="sapex_v3_parity_"))
atexit.register(lambda: shutil.rmtree(_TMP_DIR, ignore_errors=True))
CPP_BIN = _TMP_DIR / "sapex_v3_cpp_driver"
GO_BIN = _TMP_DIR / "sapex_v3_go_driver"
TOL = 1e-6


def compile_drivers() -> None:
    cpp_src = ROOT / "ns3" / "sapex_v3_trace_driver.cc"
    cpp_hdr = ROOT / "ns3" / "sapex_v3_core.h"
    if (
        not CPP_BIN.exists()
        or CPP_BIN.stat().st_mtime < max(cpp_src.stat().st_mtime, cpp_hdr.stat().st_mtime)
    ):
        subprocess.run(
            [
                "g++",
                "-O2",
                "-std=c++20",
                "-Wall",
                "-Wextra",
                "-I",
                str(ROOT / "ns3"),
                str(cpp_src),
                "-o",
                str(CPP_BIN),
            ],
            check=True,
        )
    go_srcs = list((ROOT / "go-sapex" / "pkg" / "v3core").glob("*.go")) + [
        ROOT / "go-sapex" / "cmd" / "parity-driver" / "main.go"
    ]
    if not GO_BIN.exists() or GO_BIN.stat().st_mtime < max(p.stat().st_mtime for p in go_srcs):
        subprocess.run(
            ["go", "build", "-o", str(GO_BIN), "./cmd/parity-driver"],
            cwd=str(ROOT / "go-sapex"),
            check=True,
        )


def run_binary(bin_path: Path, trace_text: str) -> List[Dict[str, Any]]:
    proc = subprocess.run(
        [str(bin_path)],
        input=trace_text,
        text=True,
        capture_output=True,
        check=True,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def run_python_trace(trace_text: str) -> List[Dict[str, Any]]:
    eng_map = {
        0: pycore.CcEngineType.P1_MPBBRv3Q,
        1: pycore.CcEngineType.V3_EXT_OLIA_ADAPTER,
        2: pycore.CcEngineType.MPQUIC_OLIA,
    }
    tc_map = {
        0: pycore.TrafficClass.AUTO,
        1: pycore.TrafficClass.INTERACTIVE,
        2: pycore.TrafficClass.REALTIME_MEDIA,
        3: pycore.TrafficClass.BULK,
        4: pycore.TrafficClass.SCAVENGER,
        5: pycore.TrafficClass.CONSTANT_RATE,
    }
    coex_map = {
        0: pycore.CoexistenceProfile.AUTO,
        1: pycore.CoexistenceProfile.CUBIC_STRICT,
        2: pycore.CoexistenceProfile.BBR_COMPETITIVE,
    }

    def pfloat(s: str) -> float:
        if s.lower() == "nan":
            return math.nan
        if s.lower() in ("inf", "+inf"):
            return math.inf
        return float(s)

    ctrl: pycore.SapexV3Controller | None = None
    pending: List[pycore.ScionPathInfo] = []
    last_probes: List[pycore.ProbeOrder] = []
    last_silence = -1
    snaps: List[Dict[str, Any]] = []

    for raw in trace_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        t = line.split()
        cmd = t[0]
        if cmd == "CFG":
            cfg = pycore.ControllerConfig(
                cc_engine=eng_map[int(t[1])],
                traffic_class=tc_map[int(t[2])],
                coex_profile=coex_map[int(t[3])],
                k_max=int(t[4]),
                candidate_cap=int(t[5]),
                allow_rx_ts=int(t[6]) != 0,
                allow_ecn=int(t[7]) != 0,
                allow_peer_coop=int(t[8]) != 0,
                l4s_capable=int(t[9]) != 0,
                enable_lockin=int(t[10]) != 0,
                enable_scmp=int(t[11]) != 0,
                seed=int(t[12]),
            )
            ctrl = pycore.SapexV3Controller(cfg)
            pending = []
            last_probes = []
            last_silence = -1
        elif cmd == "PATH":
            exp_v = pfloat(t[3])
            if exp_v < 0.0:
                exp_v = math.inf
            n_e = int(t[7])
            edges = []
            idx = 8
            for _ in range(n_e):
                edges.append(pycore.ScionEdge(int(t[idx]), int(t[idx + 1]), int(t[idx + 2]), int(t[idx + 3])))
                idx += 4
            pending.append(
                pycore.ScionPathInfo(
                    path_id=int(t[1]),
                    dst_as=int(t[2]),
                    dir_edges=edges,
                    expiry_ms=exp_v,
                    static_latency_ms=pfloat(t[4]),
                    static_bw_mbps=pfloat(t[5]),
                    mtu=int(t[6]),
                )
            )
        elif cmd == "END_PATHS":
            assert ctrl is not None
            ctrl.set_paths(pending)
            pending = []
        elif cmd == "TICK":
            assert ctrl is not None
            n_sfs = int(t[10])
            sfs: Dict[int, pycore.SubflowRuntime] = {}
            idx = 11
            for _ in range(n_sfs):
                pid = int(t[idx])
                sfs[pid] = pycore.SubflowRuntime(
                    inflight=int(t[idx + 1]),
                    max_cwnd=int(t[idx + 2]),
                    pkt_bytes=int(t[idx + 3]),
                    srtt_ms=pfloat(t[idx + 4]),
                    min_rtt_ms=pfloat(t[idx + 5]),
                    latest_rtt_ms=pfloat(t[idx + 6]),
                    total_acked=int(t[idx + 7]),
                    delivery_rate_b_ms=pfloat(t[idx + 8]),
                )
                idx += 9
            last_probes = ctrl.select_path_weights(
                pfloat(t[1]),
                int(t[2]) != 0,
                int(t[3]) != 0,
                pfloat(t[4]),
                int(t[5]),
                int(t[6]),
                int(t[7]),
                int(t[8]),
                int(t[9]),
                sfs,
            )
        elif cmd == "ACK":
            assert ctrl is not None
            sf = pycore.SubflowRuntime(
                inflight=int(t[16]),
                max_cwnd=int(t[17]),
                pkt_bytes=int(t[18]),
                srtt_ms=pfloat(t[19]),
                min_rtt_ms=pfloat(t[20]),
                latest_rtt_ms=pfloat(t[21]),
                total_acked=int(t[22]),
                delivery_rate_b_ms=pfloat(t[23]),
            )
            n_all = int(t[24])
            all_sfs: Dict[int, pycore.SubflowRuntime] = {}
            idx = 25
            for _ in range(n_all):
                q = int(t[idx])
                all_sfs[q] = pycore.SubflowRuntime(
                    inflight=int(t[idx + 1]),
                    max_cwnd=int(t[idx + 2]),
                    pkt_bytes=int(t[idx + 3]),
                    srtt_ms=pfloat(t[idx + 4]),
                    min_rtt_ms=pfloat(t[idx + 5]),
                    latest_rtt_ms=pfloat(t[idx + 6]),
                    total_acked=int(t[idx + 7]),
                    delivery_rate_b_ms=pfloat(t[idx + 8]),
                )
                idx += 9
            ctrl.on_ack(
                int(t[1]),
                pfloat(t[2]),
                pfloat(t[3]),
                pfloat(t[4]),
                int(t[5]) != 0,
                int(t[6]),
                pfloat(t[7]),
                pfloat(t[8]),
                int(t[9]) != 0,
                int(t[10]) != 0,
                int(t[11]) != 0,
                int(t[12]),
                int(t[13]),
                int(t[14]),
                sf,
                all_sfs,
                int(t[15]),
            )
        elif cmd == "LOSS":
            assert ctrl is not None
            ctrl.on_loss(
                int(t[1]),
                pfloat(t[2]),
                pfloat(t[3]),
                int(t[4]),
                int(t[5]) != 0,
                int(t[6]) != 0,
                int(t[7]),
                int(t[8]),
            )
        elif cmd == "SILENCE":
            assert ctrl is not None
            last_silence = 1 if ctrl.on_path_silence(int(t[1]), pfloat(t[2]), int(t[3])) else 0
        elif cmd == "SCMP":
            assert ctrl is not None
            ue = pycore.undirected_edge(pycore.ScionEdge(int(t[1]), int(t[2]), int(t[3]), int(t[4])))
            ctrl.on_scmp_interface_down(ue, pfloat(t[5]))
        elif cmd == "PROBE_TIMEOUT":
            assert ctrl is not None
            ctrl.on_shadow_probe_timeout(int(t[1]))
        elif cmd == "SNAP":
            assert ctrl is not None
            tag = t[1]
            now_ms = pfloat(t[2])
            is_cbr = int(t[3]) != 0
            has_dl = int(t[4]) != 0
            fwd_pid = int(t[5])
            cbr_scale = ctrl.get_cbr_rate_scale(now_ms, is_cbr, has_dl)
            ret_path = ctrl.choose_clean_return_path(fwd_pid, now_ms) if fwd_pid >= 0 else -1
            w_sorted = sorted(ctrl.weights.items())
            cc_rows = []
            for p in sorted(ctrl.cc_state.keys()):
                ce = ctrl.cc_state[p]
                cc_rows.append(
                    [
                        p,
                        ce.cwnd,
                        ce.rate_b_ms,
                        ce.bbr_mode.value,
                        1 if ce.l4s_fallback else 0,
                        1 if now_ms < ce.policer_until_ms else 0,
                        1 if now_ms < ce.bbr_ny_hold_until_ms else 0,
                        1 if math.isfinite(ce.media_cwnd_cap) else 0,
                        ctrl.n_coupled(p, now_ms),
                    ]
                )
            sbls = sorted([ue for ue, exp in ctrl.graph.sbl_edges.items() if now_ms < exp])
            snaps.append(
                {
                    "tag": tag,
                    "ws": list(ctrl.working_set),
                    "weights": [[p, w] for p, w in w_sorted],
                    "cc": cc_rows,
                    "mods": [[p, ctrl.get_pacing_mod_factor(p, now_ms)] for p, _ in w_sorted],
                    "probes": [[pr.path_id, 1 if pr.packet_pair else 0, pr.pair_size] for pr in last_probes],
                    "sbl_edges": [[e.as_u, e.if_u, e.as_v, e.if_v] for e in sbls],
                    "sbd_confirmed": ctrl.graph.lockin_confirmed_pairs,
                    "sbd_epochs": ctrl.graph.lockin_epochs_run,
                    "cbr_scale": cbr_scale,
                    "ret_path": ret_path,
                    "last_silence": last_silence,
                }
            )
    return snaps


# ---------------------------------------------------------------------------
# Trace Builder Helpers
# ---------------------------------------------------------------------------


class TraceBuilder:
    def __init__(self) -> None:
        self.lines: List[str] = []

    def cfg(
        self,
        engine: int = 0,
        tc: int = 0,
        coex: int = 0,
        k_max: int = 4,
        cand_cap: int = 512,
        rx_ts: int = 1,
        ecn: int = 1,
        coop: int = 1,
        l4s: int = 0,
        lockin: int = 1,
        scmp: int = 0,
        seed: int = 42,
    ) -> None:
        self.lines.append(
            f"CFG {engine} {tc} {coex} {k_max} {cand_cap} {rx_ts} {ecn} {coop} {l4s} {lockin} {scmp} {seed}"
        )

    def path(
        self,
        pid: int,
        dst_as: int,
        edges: List[Tuple[int, int, int, int]],
        expiry_ms: float = -1.0,
        static_lat: float = -1.0,
        static_bw: float = -1.0,
        mtu: int = 1500,
    ) -> None:
        e_str = " ".join(f"{u} {iu} {v} {iv}" for (u, iu, v, iv) in edges)
        self.lines.append(f"PATH {pid} {dst_as} {expiry_ms:.6f} {static_lat:.6f} {static_bw:.6f} {mtu} {len(edges)} {e_str}")

    def end_paths(self) -> None:
        self.lines.append("END_PATHS")

    def tick(
        self,
        now_ms: float,
        is_cbr: int = 0,
        has_dl: int = 0,
        cbr_demand: float = 0.0,
        rwnd: int = 1024,
        pkt_b: int = 1400,
        sent: int = 1000,
        rem: int = 50000,
        shadow_b: int = 0,
        sfs: Dict[int, Tuple[int, int, int, float, float, float, int, float]] | None = None,
    ) -> None:
        sfs = sfs or {}
        parts = [
            f"TICK {now_ms:.6f} {is_cbr} {has_dl} {cbr_demand:.6f} {rwnd} {pkt_b} {sent} {rem} {shadow_b} {len(sfs)}"
        ]
        for pid in sorted(sfs.keys()):
            in_f, mc, pb, sr, mr, lr, ta, dr = sfs[pid]
            parts.append(f"{pid} {in_f} {mc} {pb} {sr:.6f} {mr:.6f} {lr:.6f} {ta} {dr:.6f}")
        self.lines.append(" ".join(parts))

    def ack(
        self,
        pid: int,
        now_ms: float,
        rtt_ms: float,
        rel_owd_ms: float | None,
        ecn: int = 0,
        pkt_b: int = 1400,
        pair_bw: float = -1.0,
        tx_ms: float = -1.0,
        is_sh: int = 0,
        is_cbr: int = 0,
        has_dl: int = 0,
        rwnd: int = 1024,
        sent: int = 1000,
        rem: int = 50000,
        acked_pkts: int = 1,
        sf: Tuple[int, int, int, float, float, float, int, float] = (20, 200000, 1400, 40.0, 40.0, 40.0, 100, 5000.0),
        all_sfs: Dict[int, Tuple[int, int, int, float, float, float, int, float]] | None = None,
    ) -> None:
        owd_s = "nan" if (rel_owd_ms is None or math.isnan(rel_owd_ms)) else f"{rel_owd_ms:.6f}"
        in_f, mc, pb, sr, mr, lr, ta, dr = sf
        all_sfs = all_sfs or {}
        parts = [
            f"ACK {pid} {now_ms:.6f} {rtt_ms:.6f} {owd_s} {ecn} {pkt_b} {pair_bw:.6f} {tx_ms:.6f} "
            f"{is_sh} {is_cbr} {has_dl} {rwnd} {sent} {rem} {acked_pkts} "
            f"{in_f} {mc} {pb} {sr:.6f} {mr:.6f} {lr:.6f} {ta} {dr:.6f} {len(all_sfs)}"
        ]
        for q in sorted(all_sfs.keys()):
            qi, qmc, qpb, qsr, qmr, qlr, qta, qdr = all_sfs[q]
            parts.append(f"{q} {qi} {qmc} {qpb} {qsr:.6f} {qmr:.6f} {qlr:.6f} {qta} {qdr:.6f}")
        self.lines.append(" ".join(parts))

    def loss(
        self,
        pid: int,
        now_ms: float,
        tx_ms: float,
        pkt_b: int = 1400,
        is_cbr: int = 0,
        has_dl: int = 0,
        sent: int = 1000,
        rem: int = 50000,
    ) -> None:
        self.lines.append(f"LOSS {pid} {now_ms:.6f} {tx_ms:.6f} {pkt_b} {is_cbr} {has_dl} {sent} {rem}")

    def silence(self, pid: int, now_ms: float, pkt_b: int = 1400) -> None:
        self.lines.append(f"SILENCE {pid} {now_ms:.6f} {pkt_b}")

    def scmp(self, u: int, iu: int, v: int, iv: int, now_ms: float) -> None:
        self.lines.append(f"SCMP {u} {iu} {v} {iv} {now_ms:.6f}")

    def probe_timeout(self, pid: int) -> None:
        self.lines.append(f"PROBE_TIMEOUT {pid}")

    def snap(self, tag: str, now_ms: float, is_cbr: int = 0, has_dl: int = 0, fwd_pid: int = -1) -> None:
        self.lines.append(f"SNAP {tag} {now_ms:.6f} {is_cbr} {has_dl} {fwd_pid}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


# ---------------------------------------------------------------------------
# 11 Rich Golden-Vector Traces
# ---------------------------------------------------------------------------


def build_t1_n1_fastpath() -> str:
    """T1: N=1 fast path, STARTUP -> DRAIN -> ProbeBW -> ProbeRTT + OnPathSilence."""
    tb = TraceBuilder()
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, seed=101)
    tb.path(0, 200, [(100, 1, 200, 1)], expiry_ms=60000.0)
    tb.end_paths()
    tb.tick(0.0)
    tb.snap("t1_init", 0.0)

    # 1,200 ACKs spanning 0..11,000 ms (exercises STARTUP -> DRAIN -> CRUISE -> REFILL -> UP -> DOWN -> PROBE_RTT)
    t = 10.0
    for i in range(1200):
        t += 9.5
        q = 0.4 if i < 200 else (9.5 if i < 260 else 0.5)
        rtt = 40.0 + q
        owd = 20.0 + q
        sf = (40, 200000, 1400, rtt, 40.0, rtt, i + 1, 5000.0)
        tb.ack(0, t, rtt, owd, tx_ms=t - rtt, sf=sf, all_sfs={0: sf})
        if i in (250, 500, 900, 1120):
            tb.tick(t, sfs={0: sf})
            tb.snap(f"t1_step_{i}", t)
    tb.silence(0, t + 50.0, 1400)
    tb.snap("t1_after_silence", t + 50.0)
    return tb.text()


def build_t2_cubic_sbd_lockin() -> str:
    """T2: 2 congested paths sharing hidden bottleneck; closed-loop Lock-In confirms n_c=2 + handback + CUBIC envelope."""
    tb = TraceBuilder()
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, seed=202)
    tb.path(0, 200, [(100, 1, 110, 1), (110, 2, 200, 1)])
    tb.path(1, 200, [(100, 2, 120, 1), (120, 2, 200, 2)])
    tb.end_paths()

    # Use a local shadow Python controller ONLY to synthesize realistic Lock-In queue correlation,
    # then freeze the exact trace for independent C++ / Go / Python verification!
    sim = pycore.SapexV3Controller(pycore.ControllerConfig(traffic_class=pycore.TrafficClass.BULK, seed=202))
    sim.set_paths(
        [
            pycore.ScionPathInfo(0, 200, [pycore.ScionEdge(100, 1, 110, 1), pycore.ScionEdge(110, 2, 200, 1)]),
            pycore.ScionPathInfo(1, 200, [pycore.ScionEdge(100, 2, 120, 1), pycore.ScionEdge(120, 2, 200, 2)]),
        ]
    )

    tb.tick(0.0, rwnd=0)
    sim.select_path_weights(0.0, False, False, 0.0, 0, 1400, 1000, 50000, 0, {})
    t = 0.0
    for step in range(950):
        t += 4.0
        if step < 15:
            shared_q = 0.0
        else:
            m0 = sim.get_pacing_mod_factor(0, t - 45.0)
            m1 = sim.get_pacing_mod_factor(1, t - 45.0)
            # Shared opaque bottleneck queue reacts linearly to BOTH subflows' pacing modulation!
            shared_q = max(0.0, 18.0 + 26.0 * ((m0 - 1.0) + (m1 - 1.0)))
        for p in (0, 1):
            rtt = 40.0 + shared_q
            owd = 20.0 + shared_q
            tx = t - 45.0
            sf = (35, 200000, 1400, rtt, 40.0, rtt, (step + 1) * 4, 3500.0)
            all_sfs = {0: sf, 1: sf}
            tb.ack(p, t, rtt, owd, tx_ms=tx, rwnd=0, acked_pkts=4, sf=sf, all_sfs=all_sfs)
            sim.on_ack(
                p, t, rtt, owd, False, 1400, -1.0, tx, False, False, False, 0, 1000, 50000,
                pycore.SubflowRuntime(35, 200000, 1400, rtt, 40.0, rtt, (step + 1) * 4, 3500.0),
                {0: pycore.SubflowRuntime(35, 200000, 1400, rtt, 40.0, rtt, (step + 1) * 4, 3500.0),
                 1: pycore.SubflowRuntime(35, 200000, 1400, rtt, 40.0, rtt, (step + 1) * 4, 3500.0)},
                4,
            )
        if step in (120, 380, 620):
            tb.loss(0, t + 0.5, t - 45.0)
            sim.on_loss(0, t + 0.5, t - 45.0, 1400, False, False, 1000, 50000)
        if step % 50 == 0:
            tb.tick(t + 1.0, rwnd=0)
            sim.select_path_weights(t + 1.0, False, False, 0.0, 0, 1400, 1000, 50000, 0, {})
        if step in (150, 400, 700, 949):
            tb.snap(f"t2_step_{step}", t + 1.0)
    assert sim.graph.lockin_confirmed_pairs >= 1, "T2 trace must confirm SBD lock-in!"
    return tb.text()


def build_t3_l4s_fallback_and_ny_hold() -> str:
    """T3: L4S ECT(1) -> RFC 9331 Classic fallback -> Starvation-Ratchet ny_hold -> early low-queue ny_hold cancel."""
    tb = TraceBuilder()
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, l4s=1, seed=303)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)

    t = 10.0
    # Phase A: Warm up STARTUP -> DRAIN -> CRUISE with clean low-queue ACKs
    for i in range(180):
        t += 5.0
        sf = (30, 200000, 1400, 30.0, 30.0, 30.0, i + 1, 5000.0)
        tb.ack(0, t, 30.0, 15.0, ecn=0, tx_ms=t - 30.0, sf=sf, all_sfs={0: sf})
    tb.snap("t3_warm", t)

    # Phase B: Persistent L4S ECN marking >= 22% with standing queue >= 25 ms (>= 0.55*30ms bloat)
    # Triggers RFC 9331 Classic fallback AND 3 starvation cuts -> ny_hold!
    for i in range(420):
        t += 8.0
        ecn = 1 if (i % 2 == 0) else 0
        rtt = 58.0
        owd = 43.0
        sf = (24, 200000, 1400, rtt, 30.0, rtt, 200 + i, 2000.0)
        tb.ack(0, t, rtt, owd, ecn=ecn, tx_ms=t - rtt, sf=sf, all_sfs={0: sf})
        if i in (100, 280, 419):
            tb.snap(f"t3_bloat_{i}", t)

    # Phase C: Queue drains completely (< 4*t_pkt & < 0.25*min_rtt) for 6+ rounds -> early ny_hold cancellation!
    for i in range(240):
        t += 6.0
        sf = (30, 200000, 1400, 30.2, 30.0, 30.2, 700 + i, 5000.0)
        tb.ack(0, t, 30.2, 15.2, ecn=0, tx_ms=t - 30.2, sf=sf, all_sfs={0: sf})
    tb.snap("t3_ny_cancelled", t)
    return tb.text()


def build_t4_wireless_leo_clockoffset_policer() -> str:
    """T4: 1.5e14 ns (+1.5e8 ms) clock offset, 3% wireless loss, LEO +30ms handover, AND zero-queue policer burst."""
    tb = TraceBuilder()
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, seed=404)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)

    clock_off_ms = 1.5e8  # 1.5e14 ns offset!
    t = 10.0
    # Phase A: Normal wireless with 3% empty-pipe loss & 1.5e8 ms clock offset
    for i in range(250):
        t += 4.0
        sf = (35, 200000, 1400, 40.0, 40.0, 40.0, i + 1, 5000.0)
        tb.ack(0, t, 40.0, clock_off_ms + 20.0, tx_ms=t - 40.0, sf=sf, all_sfs={0: sf})
        if i in (60, 140, 210):
            tb.loss(0, t + 0.5, t - 40.0)
    tb.snap("t4_wireless_clockoff", t)

    # Phase B: LEO handover (+30 ms RTT, +15 ms fwd OWD, +15 ms rev OWD) for 8 rounds -> LeoCC drain & reset!
    for i in range(260):
        t += 6.0
        sf = (35, 200000, 1400, 70.0, 40.0, 70.0, 300 + i, 5000.0)
        tb.ack(0, t, 70.0, clock_off_ms + 35.0, tx_ms=t - 70.0, sf=sf, all_sfs={0: sf})
        if i in (120, 259):
            tb.snap(f"t4_leo_{i}", t)

    # Phase C: Token-bucket policer burst (50 ACKs + 12 losses in 1 round at 1.0*t_pkt queue) -> policer_active!
    for i in range(50):
        t += 1.0
        sf = (35, 200000, 1400, 70.6, 70.0, 70.6, 600 + i, 3125.0)
        tb.ack(0, t, 70.6, clock_off_ms + 35.6, tx_ms=t - 70.6, sf=sf, all_sfs={0: sf})
    for j in range(12):
        tb.loss(0, t + 1.0 + 0.2 * j, t - 10.0)
    t += 85.0
    sf = (35, 200000, 1400, 70.4, 70.0, 70.4, 660, 3125.0)
    tb.ack(0, t, 70.4, clock_off_ms + 35.4, tx_ms=t - 70.4, sf=sf, all_sfs={0: sf})
    tb.snap("t4_policer_active", t)
    # Advance through PROBE_BW_CRUISE -> REFILL -> UP -> DOWN to check 1.03x gentle policer relaxation
    for i in range(200):
        t += 15.0
        tb.ack(0, t, 70.2, clock_off_ms + 35.2, tx_ms=t - 70.2, sf=sf, all_sfs={0: sf})
    tb.snap("t4_policer_cruise", t)
    return tb.text()


def build_t5_n4_bonferroni_vis_boundary() -> str:
    """T5: N=4 paths, shared access bridge + avoidable inter-AS shared edge on (0,1), Stage-2 L=16 Bonferroni + sbl_edges."""
    tb = TraceBuilder()
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, seed=505)
    # All 4 paths share access bridge (100#1 -> 101#1); paths 0 & 1 share avoidable edge (101#2 -> 102#1)!
    paths = [
        (0, 200, [(100, 1, 101, 1), (101, 2, 102, 1), (102, 2, 200, 1)]),
        (1, 200, [(100, 1, 101, 1), (101, 2, 102, 1), (102, 3, 200, 2)]),
        (2, 200, [(100, 1, 101, 1), (101, 3, 103, 1), (103, 2, 200, 3)]),
        (3, 200, [(100, 1, 101, 1), (101, 4, 104, 1), (104, 2, 200, 4)]),
    ]
    for pid, dst, edges in paths:
        tb.path(pid, dst, edges)
    tb.end_paths()

    sim = pycore.SapexV3Controller(pycore.ControllerConfig(traffic_class=pycore.TrafficClass.BULK, k_max=4, seed=505))
    sim.set_paths([pycore.ScionPathInfo(pid, dst, [pycore.ScionEdge(*e) for e in edges]) for pid, dst, edges in paths])
    tb.tick(0.0, rwnd=0)
    sim.select_path_weights(0.0, False, False, 0.0, 0, 1400, 1000, 50000, 0, {})

    t = 0.0
    for step in range(900):
        t += 5.0
        if step < 15:
            q01 = 0.0
        else:
            m0 = sim.get_pacing_mod_factor(0, t - 40.0)
            m1 = sim.get_pacing_mod_factor(1, t - 40.0)
            q01 = max(0.0, 18.0 + 30.0 * ((m0 - 1.0) + (m1 - 1.0)))
        for p in (0, 1, 2, 3):
            if step < 15:
                q = 0.0
            else:
                q = q01 if p in (0, 1) else (12.0 + 3.0 * (sim.get_pacing_mod_factor(p, t - 40.0) - 1.0))
            rtt = 36.0 + q
            owd = 18.0 + q
            tx = t - 40.0
            sf = (30, 200000, 1400, rtt, 36.0, rtt, (step + 1) * 4, 4000.0)
            all_sfs = {k: sf for k in (0, 1, 2, 3)}
            tb.ack(p, t, rtt, owd, tx_ms=tx, rwnd=0, acked_pkts=4, sf=sf, all_sfs=all_sfs)
            sim.on_ack(
                p, t, rtt, owd, False, 1400, -1.0, tx, False, False, False, 0, 1000, 50000,
                pycore.SubflowRuntime(30, 200000, 1400, rtt, 36.0, rtt, (step + 1) * 4, 4000.0),
                {k: pycore.SubflowRuntime(30, 200000, 1400, rtt, 36.0, rtt, (step + 1) * 4, 4000.0) for k in (0, 1, 2, 3)},
                4,
            )
        if step % 60 == 0:
            tb.tick(t + 1.0, rwnd=0)
            sim.select_path_weights(t + 1.0, False, False, 0.0, 0, 1400, 1000, 50000, 0, {})
        if step in (300, 650, 899):
            tb.snap(f"t5_step_{step}", t + 1.0)
    assert sim.graph.lockin_sbl_detections >= 1, "T5 trace must localize avoidable shared inter-AS edge into sbl_edges!"
    return tb.text()


def build_t6_n600_stratified_gem_collapse_expiry() -> str:
    """T6: N=600 (> CandidateCap=512 -> exercises getStratified!) SCION DAG, gem discovery, capacity collapse & expiry drain."""
    tb = TraceBuilder()
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, cand_cap=512, seed=606)
    pid = 0
    for a in range(5):
        for b in range(5):
            for c in range(4):
                for d in range(6):
                    # Path 0 expires at t=4500 ms so preemptive expiry drain fires at t>=3000 ms!
                    exp = 4500.0 if pid == 0 else 60000.0
                    edges = [
                        (100, a + 1, 200 + a, 1),
                        (200 + a, b + 2, 300 + b, 1),
                        (300 + b, c + 2, 400 + c, 1),
                        (400 + c, d + 2, 500, 1),
                    ]
                    tb.path(pid, 500, edges, expiry_ms=exp)
                    pid += 1
    assert pid == 600
    tb.end_paths()

    tb.tick(0.0, rwnd=0, sent=500, rem=50000)
    tb.snap("t6_init_600", 0.0)

    # Probe narrow paths (8 Mbps) and two completely edge-disjoint high-BW gems (0 and 443 at 80 Mbps):
    # pid=0   -> (a=0, b=0, c=0, d=0)
    # pid=443 -> 3*120 + 3*24 + 1*6 + 5 = 443 -> (a=3, b=3, c=1, d=5)
    sf_hi = (40, 200000, 1400, 30.0, 30.0, 30.0, 100, 10000.0)
    sf_lo = (20, 200000, 1400, 32.0, 32.0, 32.0, 100, 1000.0)
    t = 100.0
    for p_nar in (1, 2, 25, 125, 250, 375):
        tb.ack(p_nar, t, 32.0, 16.0, pair_bw=8.0, tx_ms=t - 32.0, is_sh=1, rwnd=0, sf=sf_lo)
        t += 20.0
    tb.ack(0, t, 30.0, 15.0, pair_bw=80.0, tx_ms=t - 30.0, is_sh=1, rwnd=0, sf=sf_hi)
    tb.ack(443, t + 10.0, 30.0, 15.0, pair_bw=80.0, tx_ms=t - 20.0, is_sh=1, rwnd=0, sf=sf_hi)
    tb.probe_timeout(200)
    t += 50.0
    tb.tick(t, rwnd=0, sent=2000, rem=48000, shadow_b=4096)
    tb.snap("t6_gems_discovered", t)

    # Simulate capacity collapse on gem 443 (high queue + low delivery rate across 5 rounds)
    for r in range(80):
        t += 5.0
        sf_col = (40, 200000, 1400, 62.0, 30.0, 62.0, 200 + r, 1200.0)
        tb.ack(443, t, 62.0, 47.0, pkt_b=1400, tx_ms=t - 62.0, rwnd=0, sf=sf_col, all_sfs={443: sf_col})
    tb.tick(t + 1600.0, rwnd=0, sent=5000, rem=45000)
    tb.snap("t6_after_collapse", t + 1600.0)

    # Advance to t=3200 ms -> path 0 enters preemptive expiry drain (4500 - 3200 = 1300 <= 1500 ms)!
    tb.tick(3200.0, rwnd=0, sent=8000, rem=42000)
    tb.snap("t6_expiry_drain", 3200.0)
    return tb.text()


def build_t7_c1_c5_rtt_only_cbr_breaker() -> str:
    """T7: Exercises Auto->C1/C3 inference, C1 Interactive, C2 RealtimeMedia, C4 Scavenger LEDBAT++ (+loss/ECN), C5 CBR barrier+breaker+recovery."""
    tb = TraceBuilder()

    # Part 0: TrafficAuto short-flow C1 Interactive inference (max_k_cap=2) -> transitions to C3 Bulk (k=4), plus explicit C1 Interactive!
    tb.cfg(engine=0, tc=0, coex=0, k_max=4, rx_ts=1, ecn=1, coop=1, seed=706)
    for p in range(4):
        tb.path(p, 200, [(100, p + 1, 110 + p, 1), (110 + p, 2, 200, p + 1)])
    tb.end_paths()
    # Small flow (sent=5, rem=10 -> < 80 KB) => TrafficAuto infers C1 Interactive (working_set capped at 2)!
    tb.tick(0.0, sent=5, rem=10, rwnd=0)
    tb.snap("t7_auto_c1_short", 0.0)
    # Large flow (sent=5000, rem=50000) => TrafficAuto promotes to C3 Bulk (working_set expands to 4)!
    tb.tick(1800.0, sent=5000, rem=50000, rwnd=0)
    tb.snap("t7_auto_c3_bulk", 1800.0)

    # Explicit C1 Interactive (tc=1)
    tb.cfg(engine=0, tc=1, coex=0, k_max=4, rx_ts=1, ecn=1, coop=1, seed=706)
    for p in range(4):
        tb.path(p, 200, [(100, p + 1, 110 + p, 1), (110 + p, 2, 200, p + 1)])
    tb.end_paths()
    tb.tick(0.0, sent=5000, rem=50000, rwnd=0)
    tb.snap("t7_c1_interactive", 0.0)

    # Part 1: C2 RealtimeMedia (SCReAMv2 media_cwnd_cap) + CleanReturnPath
    tb.cfg(engine=0, tc=2, coex=0, k_max=4, rx_ts=1, ecn=1, coop=1, seed=707)
    tb.path(0, 200, [(100, 1, 110, 1), (110, 2, 200, 1)])
    tb.path(1, 200, [(100, 2, 120, 1), (120, 2, 200, 2)])
    tb.end_paths()
    tb.tick(0.0, has_dl=1, rwnd=0)
    t = 10.0
    for i in range(135):
        t += 8.0
        if i < 15:
            # Clean unloaded baseline so min_rtt=35ms & min_owd=17.5ms are established first
            sf0 = (45, 200000, 1400, 35.0, 35.0, 35.0, i + 1, 3000.0)
            sf1 = (20, 200000, 1400, 35.0, 35.0, 35.0, i + 1, 3000.0)
            tb.ack(0, t, 35.0, 17.5, ecn=0, has_dl=1, rwnd=0, tx_ms=t - 35.0, sf=sf0, all_sfs={0: sf0, 1: sf1})
            tb.ack(1, t + 1.0, 35.0, 17.5, ecn=0, has_dl=1, rwnd=0, tx_ms=t - 34.0, sf=sf1, all_sfs={0: sf0, 1: sf1})
            continue
        # Path 0 has forward queue 28 ms (>25ms SCReAMv2 target) AND asymmetric reverse queue 25 ms!
        sf0 = (45, 200000, 1400, 88.0, 35.0, 88.0, i + 1, 3000.0)
        sf1 = (20, 200000, 1400, 36.0, 35.0, 36.0, i + 1, 3000.0)
        tb.ack(0, t, 88.0, 45.5, ecn=1 if i % 4 == 0 else 0, has_dl=1, rwnd=0, tx_ms=t - 88.0, sf=sf0, all_sfs={0: sf0, 1: sf1})
        tb.ack(1, t + 1.0, 36.0, 18.0, ecn=0, has_dl=1, rwnd=0, tx_ms=t - 35.0, sf=sf1, all_sfs={0: sf0, 1: sf1})
    tb.tick(t + 10.0, has_dl=1, rwnd=0)
    tb.snap("t7_c2_media_and_retpath", t + 10.0, has_dl=1, fwd_pid=0)

    # Part 2: C4 Scavenger (LEDBAT++ periodic slowdown + ECN + loss) with allow_rx_ts=0 (RTT-only graceful fallback!)
    tb.cfg(engine=0, tc=4, coex=0, k_max=4, rx_ts=0, ecn=1, coop=1, seed=708)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0, rwnd=0)
    t = 10.0
    for i in range(220):
        t += 25.0
        rtt = 32.0 if i < 80 else (62.0 if i < 140 else 33.0)
        ecn = 1 if i in (95, 110) else 0
        sf = (25, 200000, 1400, rtt, 32.0, rtt, i + 1, 2500.0)
        tb.ack(0, t, rtt, None, ecn=ecn, tx_ms=t - rtt, rwnd=0, sf=sf, all_sfs={0: sf})
        if i == 125:
            tb.loss(0, t + 1.0, t - rtt)
        if i in (75, 130, 195):
            tb.snap(f"t7_c4_ledbat_{i}", t + 2.0)

    # Part 3: C5 ConstantRate (water-filling 78% convex barrier + RFC 8084 circuit breaker + recovery!)
    tb.cfg(engine=0, tc=5, coex=0, k_max=4, rx_ts=1, ecn=1, coop=1, seed=709)
    tb.path(0, 200, [(100, 1, 110, 1), (110, 2, 200, 1)])
    tb.path(1, 200, [(100, 2, 120, 1), (120, 2, 200, 2)])
    tb.end_paths()
    tb.tick(0.0, is_cbr=1, cbr_demand=50.0, rwnd=0)
    t = 50.0
    for i in range(30):
        tb.ack(0, t, 32.0, 16.0, pair_bw=20.0, is_cbr=1, tx_ms=t - 32.0, rwnd=0)
        tb.ack(1, t + 1.0, 32.0, 16.0, pair_bw=60.0, is_cbr=1, tx_ms=t - 31.0, rwnd=0)
        t += 40.0
        if i % 5 == 0:
            tb.tick(t, is_cbr=1, cbr_demand=50.0, rwnd=0)
    tb.snap("t7_c5_barrier", t, is_cbr=1)
    # Sustained >5% loss triggers RFC 8084 circuit breaker step-downs
    for i in range(12):
        t += 150.0
        tb.loss(0, t, t - 30.0, is_cbr=1)
        tb.loss(1, t + 1.0, t - 30.0, is_cbr=1)
        tb.snap(f"t7_c5_cb_{i}", t + 2.0, is_cbr=1)
    # Clean CBR packets at realistic ~6ms inter-packet spacing (~5 pkts/RTT) over 3.6s -> RTT rounds close cleanly & RFC 8084 recovers!
    for i in range(600):
        t += 6.0
        tb.ack(0, t, 32.0, 16.0, is_cbr=1, tx_ms=t - 32.0, rwnd=0)
        tb.ack(1, t + 1.0, 32.0, 16.0, is_cbr=1, tx_ms=t - 31.0, rwnd=0)
        if i in (300, 599):
            tb.tick(t + 2.0, is_cbr=1, cbr_demand=50.0, rwnd=0)
            tb.snap(f"t7_c5_cb_rec_{i}", t + 3.0, is_cbr=1)
    return tb.text()


def build_t8_ext_olia_sibling_silence_tight_wrx() -> str:
    """T8: V3_ExtOliaAdapter + tight rwnd BDP gate + sibling-ACK-aware OnPathSilence + zero-trust SCMP rejection."""
    tb = TraceBuilder()
    tb.cfg(engine=1, tc=3, coex=0, k_max=4, scmp=0, seed=808)
    # Path 0 (fast 20ms) and Path 1 (fast 22ms) share access bridge (100#1 -> 101#1), distinct downstream edges;
    # Path 2 is slow (120ms) and should be blocked by tight rwnd=48 BDP gate!
    tb.path(0, 200, [(100, 1, 101, 1), (101, 2, 200, 1)])
    tb.path(1, 200, [(100, 1, 101, 1), (101, 3, 200, 2)])
    tb.path(2, 200, [(100, 2, 102, 1), (102, 2, 200, 3)])
    tb.end_paths()

    tb.tick(0.0, rwnd=48)
    t = 20.0
    sf0 = (20, 200000, 1400, 20.0, 20.0, 20.0, 50, 8000.0)
    sf1 = (20, 200000, 1400, 22.0, 22.0, 22.0, 50, 8000.0)
    sf2 = (10, 200000, 1400, 120.0, 120.0, 120.0, 10, 1000.0)
    all_sfs = {0: sf0, 1: sf1, 2: sf2}
    for i in range(120):
        t += 4.0
        tb.ack(0, t, 20.0, 10.0, pair_bw=64.0, tx_ms=t - 20.0, rwnd=48, sf=sf0, all_sfs=all_sfs)
        tb.ack(1, t + 1.0, 22.0, 11.0, pair_bw=64.0, tx_ms=t - 21.0, rwnd=48, sf=sf1, all_sfs=all_sfs)
        if i < 5:
            tb.ack(2, t + 2.0, 120.0, 60.0, tx_ms=t - 118.0, is_sh=1, rwnd=48, sf=sf2, all_sfs=all_sfs)
        if i == 60:
            tb.loss(0, t + 2.5, t - 20.0)
    tb.tick(t + 10.0, rwnd=48, sfs=all_sfs)
    tb.snap("t8_tight_rwnd_and_ext_olia", t + 10.0)

    # Zero-trust forged SCMP must be completely ignored!
    tb.scmp(100, 1, 101, 1, t + 15.0)
    tb.tick(t + 20.0, rwnd=48, sfs=all_sfs)
    tb.snap("t8_after_forged_scmp", t + 20.0)

    # Sibling-ACK-aware OnPathSilence on path 0: path 1 just ACKed bridge (100#1->101#1) at t+150ms,
    # while path 0 went silent at t+20ms (>=50ms ago) -> ONLY (101#2->200#1) is quarantined, path 1 stays alive!
    t_sil = t + 150.0
    tb.ack(1, t_sil - 5.0, 22.0, 11.0, tx_ms=t_sil - 27.0, rwnd=48, sf=sf1, all_sfs=all_sfs)
    tb.silence(0, t_sil, 1400)
    tb.tick(t_sil + 5.0, rwnd=48, sfs=all_sfs)
    tb.snap("t8_after_sibling_silence", t_sil + 5.0)
    return tb.text()


def build_t9_lockin_asym_shift_and_coupled_olia() -> str:
    """T9: Lock-In asymmetric pre-bottleneck half-chip shift (d_diff>=15ms) + coupled n_G=2 OLIA (V3_ExtOliaAdapter & MPQUIC_OLIA + ECN)."""
    tb = TraceBuilder()

    # Part A: V3_ExtOliaAdapter (engine=1) with heterogeneous RTTs (30ms vs 80ms => d_diff=25ms >= 15ms!)
    # Confirms Lock-In SBD with half-chip shift alignment, then exercises coupled n_G=2 OLIA ACKs, ECN, and Loss!
    tb.cfg(engine=1, tc=3, coex=0, k_max=4, seed=909)
    tb.path(0, 200, [(100, 1, 110, 1), (110, 2, 200, 1)])
    tb.path(1, 200, [(100, 2, 120, 1), (120, 2, 200, 2)])
    tb.end_paths()

    sim = pycore.SapexV3Controller(
        pycore.ControllerConfig(cc_engine=pycore.CcEngineType.V3_EXT_OLIA_ADAPTER, traffic_class=pycore.TrafficClass.BULK, seed=909)
    )
    sim.set_paths(
        [
            pycore.ScionPathInfo(0, 200, [pycore.ScionEdge(100, 1, 110, 1), pycore.ScionEdge(110, 2, 200, 1)]),
            pycore.ScionPathInfo(1, 200, [pycore.ScionEdge(100, 2, 120, 1), pycore.ScionEdge(120, 2, 200, 2)]),
        ]
    )
    tb.tick(0.0, rwnd=0)
    sim.select_path_weights(0.0, False, False, 0.0, 0, 1400, 1000, 50000, 0, {})

    t = 0.0
    for step in range(960):
        t += 5.0
        if step < 15:
            q0 = 0.0
            q1 = 0.0
        else:
            # Shared bottleneck sees path 0 packets sent at t-30ms and path 1 packets sent at t-55ms (25ms pre-bottleneck shift!)
            m0 = sim.get_pacing_mod_factor(0, t - 30.0)
            m1 = sim.get_pacing_mod_factor(1, t - 55.0)
            shared_q = max(0.0, 18.0 + 30.0 * ((m0 - 1.0) + (m1 - 1.0)))
            q0 = shared_q
            q1 = shared_q
        rtt0, owd0 = 30.0 + q0, 15.0 + q0
        rtt1, owd1 = 80.0 + q1, 40.0 + q1
        sf0 = (32, 200000, 1400, rtt0, 30.0, rtt0, (step + 1) * 4, 3500.0)
        sf1 = (28, 200000, 1400, rtt1, 80.0, rtt1, (step + 1) * 4, 2200.0)
        all_sfs = {0: sf0, 1: sf1}
        py_all = {
            0: pycore.SubflowRuntime(*sf0),
            1: pycore.SubflowRuntime(*sf1),
        }
        ecn0 = 1 if (step >= 700 and step % 40 == 0) else 0
        tb.ack(0, t, rtt0, owd0, ecn=ecn0, tx_ms=t - 30.0, rwnd=0, acked_pkts=4, sf=sf0, all_sfs=all_sfs)
        tb.ack(1, t, rtt1, owd1, ecn=0, tx_ms=t - 55.0, rwnd=0, acked_pkts=4, sf=sf1, all_sfs=all_sfs)
        sim.on_ack(0, t, rtt0, owd0, ecn0 != 0, 1400, -1.0, t - 30.0, False, False, False, 0, 1000, 50000, py_all[0], py_all, 4)
        sim.on_ack(1, t, rtt1, owd1, False, 1400, -1.0, t - 55.0, False, False, False, 0, 1000, 50000, py_all[1], py_all, 4)
        if step in (750, 860):
            tb.loss(0, t + 1.0, t - 30.0)
            sim.on_loss(0, t + 1.0, t - 30.0, 1400, False, False, 1000, 50000)
        if step % 60 == 0:
            tb.tick(t + 1.5, rwnd=0, sfs=all_sfs)
            sim.select_path_weights(t + 1.5, False, False, 0.0, 0, 1400, 1000, 50000, 0, py_all)
        if step in (650, 800, 959):
            tb.snap(f"t9_asym_ext_olia_{step}", t + 2.0)
    assert sim.graph.lockin_confirmed_pairs >= 1, "T9 Part A must confirm asymmetric-RTT Lock-In SBD!"

    # Part B: MPQUIC_OLIA (engine=2) with 2 subflows (always coupled across working set), ACKs + ECN + Loss!
    tb.cfg(engine=2, tc=3, coex=0, k_max=4, lockin=0, seed=910)
    tb.path(0, 200, [(100, 1, 110, 1), (110, 2, 200, 1)])
    tb.path(1, 200, [(100, 2, 120, 1), (120, 2, 200, 2)])
    tb.end_paths()
    tb.tick(0.0, rwnd=0)
    t = 10.0
    for step in range(120):
        t += 12.0
        sf0 = (25, 200000, 1400, 35.0, 30.0, 35.0, step + 1, 3000.0)
        sf1 = (20, 200000, 1400, 55.0, 50.0, 55.0, step + 1, 2000.0)
        all_sfs = {0: sf0, 1: sf1}
        tb.ack(0, t, 35.0, 17.5, ecn=1 if step == 60 else 0, tx_ms=t - 35.0, rwnd=0, acked_pkts=2, sf=sf0, all_sfs=all_sfs)
        tb.ack(1, t + 1.0, 55.0, 27.5, ecn=0, tx_ms=t - 54.0, rwnd=0, acked_pkts=2, sf=sf1, all_sfs=all_sfs)
        if step in (40, 90):
            tb.loss(1, t + 2.0, t - 55.0)
    tb.tick(t + 5.0, rwnd=0, sfs=all_sfs)
    tb.snap("t9_mpquic_olia_coupled", t + 5.0)
    return tb.text()


def build_t10_coex_profiles_ny_ec_rtt_leo_scmp_fallbacks() -> str:
    """T10: CoexCubicStrict vs CoexBbrCompetitive, ny_active ECN/loss, RTT-only LEO handover, EnableSCMP=1, all-quarantined/expired fallback."""
    tb = TraceBuilder()

    # Part A1: CoexCubicStrict (coex=1) + standing bloat + ECN + loss
    tb.cfg(engine=0, tc=3, coex=1, k_max=4, seed=1001)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)
    t = 10.0
    for i in range(200):
        t += 6.0
        rtt = 30.0 if i < 60 else 58.0
        owd = 15.0 if i < 60 else 43.0
        ecn = 1 if (i >= 60 and i % 3 == 0) else 0
        sf = (30, 200000, 1400, rtt, 30.0, rtt, i + 1, 3000.0)
        tb.ack(0, t, rtt, owd, ecn=ecn, tx_ms=t - rtt, sf=sf, all_sfs={0: sf})
        if i in (110, 160):
            tb.loss(0, t + 0.5, t - rtt)
    tb.snap("t10_coex_cubic_strict", t + 1.0)

    # Part A2: CoexBbrCompetitive (coex=2) + ny_active ECN >= 70% + ny_active loss adaptation!
    tb.cfg(engine=0, tc=3, coex=2, k_max=4, seed=1002)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)
    t = 10.0
    for i in range(120):
        t += 5.0
        sf = (30, 200000, 1400, 30.0, 30.0, 30.0, i + 1, 5000.0)
        tb.ack(0, t, 30.0, 15.0, ecn=0, tx_ms=t - 30.0, sf=sf, all_sfs={0: sf})
    for i in range(280):
        t += 8.0
        ecn = 1 if (i % 5 != 0) else 0  # 80% ECN while ny_active!
        sf = (25, 200000, 1400, 58.0, 30.0, 58.0, 150 + i, 2000.0)
        tb.ack(0, t, 58.0, 43.0, ecn=ecn, tx_ms=t - 58.0, sf=sf, all_sfs={0: sf})
        if i in (180, 240):
            tb.loss(0, t + 1.0, t - 58.0)
    tb.snap("t10_coex_bbr_comp_ny_ecn_loss", t + 2.0)

    # Part B: RTT-only LEO handover (allow_rx_ts=0 -> rel_owd_ms=nan)
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, rx_ts=0, seed=1003)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)
    t = 10.0
    for i in range(120):
        t += 5.0
        sf = (30, 200000, 1400, 40.0, 40.0, 40.0, i + 1, 5000.0)
        tb.ack(0, t, 40.0, None, tx_ms=t - 40.0, sf=sf, all_sfs={0: sf})
    for i in range(220):
        t += 6.0
        sf = (30, 200000, 1400, 72.0, 40.0, 72.0, 150 + i, 5000.0)
        tb.ack(0, t, 72.0, None, tx_ms=t - 72.0, sf=sf, all_sfs={0: sf})
    tb.snap("t10_rtt_only_leo", t + 1.0)

    # Part C: EnableSCMP=1 advisory quarantine + all-paths-quarantined & all-paths-expired fallbacks!
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, scmp=1, seed=1004)
    tb.path(0, 200, [(100, 1, 110, 1), (110, 2, 200, 1)], expiry_ms=5000.0)
    tb.path(1, 200, [(100, 2, 120, 1), (120, 2, 200, 2)], expiry_ms=5000.0)
    tb.end_paths()
    tb.tick(0.0)
    # Quarantine edge on path 0 via advisory SCMP -> working set drops path 0 and keeps path 1
    tb.scmp(100, 1, 110, 1, 100.0)
    tb.tick(120.0)
    tb.snap("t10_scmp_advisory_one_down", 120.0)
    # Now quarantine path 1 too -> ALL paths quarantined -> graceful fallback keeps non-empty working set!
    tb.scmp(100, 2, 120, 1, 200.0)
    tb.tick(220.0)
    tb.snap("t10_all_quarantined_fallback", 220.0)
    # Advance past expiry_ms=5000 -> ALL paths expired -> graceful fallback!
    tb.tick(6000.0)
    tb.snap("t10_all_expired_fallback", 6000.0)
    return tb.text()


def build_t11_rfc9331_twoclause_and_c5_cbr_pair() -> str:
    """T11: Isolates every clause of RFC 9331 L4S fallback + C5 ConstantRate packet-pair probing."""
    tb = TraceBuilder()

    # Part A: STARTUP/DRAIN suppression + genuine DualPI2 negative case + <2.5ms streak reset
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, l4s=1, seed=1101)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)
    t = 10.0
    # 1) During STARTUP: establish min_rtt=20ms then hit 4 ECN-marked rounds with q_stand=12ms -> MUST NOT fallback!
    sf0 = (20, 200000, 1400, 20.0, 20.0, 20.0, 1, 5000.0)
    tb.ack(0, t, 20.0, 10.0, ecn=0, tx_ms=t - 20.0, sf=sf0, all_sfs={0: sf0})
    for i in range(6):
        t += 25.0
        sf = (24, 200000, 1400, 32.0, 20.0, 32.0, 2 + i, 5000.0)
        tb.ack(0, t, 32.0, 22.0, ecn=1, tx_ms=t - 32.0, sf=sf, all_sfs={0: sf})
    tb.snap("t11_l4s_startup_suppressed", t + 1.0)
    # 2) Exit DRAIN into PROBE_BW with clean low-queue ACKs
    for i in range(180):
        t += 5.0
        sf = (24, 200000, 1400, 20.0, 20.0, 20.0, 10 + i, 5000.0)
        tb.ack(0, t, 20.0, 10.0, ecn=0, tx_ms=t - 20.0, sf=sf, all_sfs={0: sf})
    # 3) Genuine Linux DualPI2 steady state (~15% CE marks, q_stand=1.6ms) + 2 transient spikes reset by q_stand=1.5ms
    for i in range(240):
        t += 6.0
        ecn = 1 if (i % 7 == 0) else 0
        rtt = 21.6
        owd = 11.6
        if i in (35, 36, 37, 38, 90, 91, 92, 93):  # two multi-ACK (>10ms SlidingMin) high-q ECN bursts (<3 consecutive), reset by subsequent <2.5ms ECN rounds!
            rtt, owd, ecn = 32.0, 22.0, 1
        sf = (24, 200000, 1400, rtt, 20.0, rtt, 200 + i, 5000.0)
        tb.ack(0, t, rtt, owd, ecn=ecn, tx_ms=t - rtt, sf=sf, all_sfs={0: sf})
    tb.snap("t11_l4s_dualpi2_no_fb", t + 1.0)

    # Part B: deep_classic_q ONLY (low CoDel ECN ~3% -> ecn_f << 0.35, q_stand=12ms >= max(8, 0.25*20))
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, l4s=1, seed=1102)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)
    t = 10.0
    for i in range(180):
        t += 5.0
        sf = (24, 200000, 1400, 20.0, 20.0, 20.0, 1 + i, 5000.0)
        tb.ack(0, t, 20.0, 10.0, ecn=0, tx_ms=t - 20.0, sf=sf, all_sfs={0: sf})
    for i in range(120):
        t += 5.0
        ecn = 1 if (i in (10, 40, 70, 100)) else 0  # sparse CoDel ~3% marking, 150ms (>32ms RTT) apart!
        sf = (24, 200000, 1400, 32.0, 20.0, 32.0, 200 + i, 5000.0)
        tb.ack(0, t, 32.0, 22.0, ecn=ecn, tx_ms=t - 32.0, sf=sf, all_sfs={0: sf})
    tb.snap("t11_l4s_deep_codel_only_fb", t + 1.0)

    # Part C: shared_ce_bloat ONLY (ecn_f >= 0.35 AND q_stand=5.0ms strictly below max(8, 0.25*40)=10ms!)
    tb.cfg(engine=0, tc=3, coex=0, k_max=4, l4s=1, seed=1103)
    tb.path(0, 200, [(100, 1, 200, 1)])
    tb.end_paths()
    tb.tick(0.0)
    t = 10.0
    for i in range(180):
        t += 5.0
        sf = (24, 200000, 1400, 40.0, 40.0, 40.0, 1 + i, 5000.0)
        tb.ack(0, t, 40.0, 20.0, ecn=0, tx_ms=t - 40.0, sf=sf, all_sfs={0: sf})
    for i in range(160):
        t += 5.0
        ecn = 1 if (i % 2 == 0) else 0  # 50% ECN (>= 0.35), q_stand = 5.0ms (< 8.0ms and < 10.0ms!)
        sf = (24, 200000, 1400, 45.0, 40.0, 45.0, 200 + i, 5000.0)
        tb.ack(0, t, 45.0, 25.0, ecn=ecn, tx_ms=t - 45.0, sf=sf, all_sfs={0: sf})
    tb.snap("t11_l4s_shared_ce_only_fb", t + 1.0)

    # Part D: C5 ConstantRate (tc=5) with N=6 paths MUST emit packet-pair dispersion probes (packet_pair == 1)!
    tb.cfg(engine=0, tc=5, coex=0, k_max=4, coop=1, seed=1104)
    for pid in range(6):
        tb.path(pid, 200, [(100, pid + 1, 110 + pid, 1), (110 + pid, 2, 200, pid + 1)])
    tb.end_paths()
    tb.tick(0.0, is_cbr=1, cbr_demand=48.0, sent=100, rem=50000)
    tb.tick(500.0, is_cbr=1, cbr_demand=48.0, sent=500, rem=50000)
    tb.snap("t11_c5_cbr_pair_probes", 500.0)
    return tb.text()


# ---------------------------------------------------------------------------
# Strict Cross-Language Deep Comparison
# ---------------------------------------------------------------------------


def compare_snapshots(
    name: str,
    ref_label: str,
    other_label: str,
    ref_snaps: List[Dict[str, Any]],
    other_snaps: List[Dict[str, Any]],
) -> float:
    if len(ref_snaps) != len(other_snaps):
        raise AssertionError(f"[{name}] {ref_label} vs {other_label}: snap count {len(ref_snaps)} != {len(other_snaps)}")
    max_diff = 0.0
    for idx, (a, b) in enumerate(zip(ref_snaps, other_snaps)):
        tag = a["tag"]
        for exact_key in ("tag", "ws", "probes", "sbl_edges", "sbd_confirmed", "sbd_epochs", "ret_path", "last_silence"):
            if a[exact_key] != b[exact_key]:
                raise AssertionError(
                    f"[{name}@{tag}] {ref_label} vs {other_label} field '{exact_key}' mismatch:\n"
                    f"  {ref_label}: {a[exact_key]}\n"
                    f"  {other_label}: {b[exact_key]}"
                )
        # Weights
        if len(a["weights"]) != len(b["weights"]):
            raise AssertionError(f"[{name}@{tag}] weights len mismatch: {a['weights']} vs {b['weights']}")
        for (pa, wa), (pb, wb) in zip(a["weights"], b["weights"]):
            if pa != pb:
                raise AssertionError(f"[{name}@{tag}] weight pid mismatch: {pa} != {pb}")
            d = abs(wa - wb)
            max_diff = max(max_diff, d)
            if d > TOL:
                raise AssertionError(f"[{name}@{tag}] weight[{pa}] diff {d:.3e} > {TOL}: {wa} vs {wb}")
        # Mod factors
        for (pa, ma), (pb, mb) in zip(a["mods"], b["mods"]):
            if pa != pb:
                raise AssertionError(f"[{name}@{tag}] mod pid mismatch: {pa} != {pb}")
            d = abs(ma - mb)
            max_diff = max(max_diff, d)
            if d > TOL:
                raise AssertionError(f"[{name}@{tag}] mod[{pa}] diff {d:.3e} > {TOL}: {ma} vs {mb}")
        # CBR scale
        d_cb = abs(a["cbr_scale"] - b["cbr_scale"])
        max_diff = max(max_diff, d_cb)
        if d_cb > TOL:
            raise AssertionError(f"[{name}@{tag}] cbr_scale diff {d_cb:.3e} > {TOL}: {a['cbr_scale']} vs {b['cbr_scale']}")
        # CC state rows: [pid, cwnd, rate_b_ms, bbr_mode, l4s_fb, policer_act, ny_act, media_fin, n_c]
        if len(a["cc"]) != len(b["cc"]):
            raise AssertionError(f"[{name}@{tag}] cc len mismatch: {len(a['cc'])} != {len(b['cc'])}")
        for ra, rb in zip(a["cc"], b["cc"]):
            for col in (0, 3, 4, 5, 6, 7, 8):
                if ra[col] != rb[col]:
                    raise AssertionError(
                        f"[{name}@{tag}] cc pid={ra[0]} col={col} mismatch ({ref_label} vs {other_label}): {ra} vs {rb}"
                    )
            for col, cname in ((1, "cwnd"), (2, "rate_b_ms")):
                d = abs(ra[col] - rb[col])
                rel = d / max(1.0, abs(ra[col]))
                max_diff = max(max_diff, rel)
                if d > TOL and rel > TOL:
                    raise AssertionError(
                        f"[{name}@{tag}] cc pid={ra[0]} {cname} diff abs={d:.3e} rel={rel:.3e} > {TOL}: {ra[col]} vs {rb[col]}"
                    )
    return max_diff


def verify_semantic_coverage(name: str, snaps: List[Dict[str, Any]]) -> None:
    """Guarantees every trace genuinely exercised its target v3.2 subsystem (no vacuous parity)."""
    by_tag = {s["tag"]: s for s in snaps}
    if name == "T1_N1_FastPath":
        assert by_tag["t1_after_silence"]["last_silence"] == 0, "N=1 silence must NOT quarantine"
        assert by_tag["t1_after_silence"]["ws"] == [0]
    elif name == "T2_Cubic_SBD_LockIn":
        s_end = by_tag["t2_step_949"]
        assert s_end["sbd_confirmed"] >= 1, "T2 must confirm Lock-In SBD"
        assert all(r[8] == 2 for r in s_end["cc"]), f"T2 must set n_c=2: {s_end['cc']}"
    elif name == "T3_L4S_Fallback_NYHold":
        assert by_tag["t3_bloat_419"]["cc"][0][4] == 1, "T3 must trigger RFC 9331 L4S Classic fallback"
        assert by_tag["t3_bloat_419"]["cc"][0][6] == 1, "T3 must trigger Starvation-Ratchet ny_hold"
        assert by_tag["t3_ny_cancelled"]["cc"][0][6] == 0, "T3 must cancel ny_hold under sustained low queue"
    elif name == "T4_Wireless_LEO_ClockOff_Policer":
        assert by_tag["t4_policer_active"]["cc"][0][5] == 1, "T4 must activate policer guard"
    elif name == "T5_N4_Bonferroni_VisBoundary":
        s_end = by_tag["t5_step_899"]
        assert s_end["sbd_confirmed"] >= 1
        assert s_end["sbl_edges"] == [[101, 2, 102, 1]], (
            f"T5 must localize ONLY avoidable inter-AS edge [101,2,102,1] and NEVER universal bridge: {s_end['sbl_edges']}"
        )
    elif name == "T6_N600_Stratified_Gem_Collapse_Expiry":
        assert set(by_tag["t6_gems_discovered"]["ws"]) == {0, 443}, (
            f"T6 must discover disjoint gems 0 and 443 across N=600 (>512 stratified cap): {by_tag['t6_gems_discovered']['ws']}"
        )
        assert 0 not in by_tag["t6_expiry_drain"]["ws"], "T6 must preemptively migrate off expiring path 0"
    elif name == "T7_C1_C5_RTTOnly_CBR_Breaker":
        assert len(by_tag["t7_auto_c1_short"]["ws"]) == 2, f"T7 Auto short flow must infer C1 (K<=2): {by_tag['t7_auto_c1_short']['ws']}"
        assert len(by_tag["t7_auto_c3_bulk"]["ws"]) == 4, f"T7 Auto large flow must infer C3 (K=4): {by_tag['t7_auto_c3_bulk']['ws']}"
        assert len(by_tag["t7_c1_interactive"]["ws"]) == 2, f"T7 explicit C1 must cap K<=2: {by_tag['t7_c1_interactive']['ws']}"
        s_c2 = by_tag["t7_c2_media_and_retpath"]
        assert s_c2["cc"][0][7] == 1, f"T7 C2 must engage SCReAMv2 media_cwnd_cap: {s_c2['cc']}"
        assert s_c2["ret_path"] == 1, f"T7 must switch ACK return path to clean path 1, got {s_c2['ret_path']}"
        assert by_tag["t7_c5_cb_11"]["cbr_scale"] < 0.70, "T7 C5 RFC 8084 circuit breaker must reduce CBR scale"
        assert by_tag["t7_c5_cb_rec_599"]["cbr_scale"] > by_tag["t7_c5_cb_11"]["cbr_scale"], (
            f"T7 C5 RFC 8084 circuit breaker must recover under sustained clean ACKs: "
            f"cb11={by_tag['t7_c5_cb_11']['cbr_scale']} rec={by_tag['t7_c5_cb_rec_599']['cbr_scale']}"
        )
    elif name == "T8_ExtOlia_SiblingSilence_TightWrx":
        s_rw = by_tag["t8_tight_rwnd_and_ext_olia"]
        assert all(p != 2 for p, _ in s_rw["weights"]), "T8 tight rwnd gate must block slow path 2"
        assert by_tag["t8_after_forged_scmp"]["ws"] == s_rw["ws"], "T8 zero-trust must ignore forged SCMP"
        s_sil = by_tag["t8_after_sibling_silence"]
        assert s_sil["last_silence"] == 1 and 1 in s_sil["ws"] and 0 not in s_sil["ws"], (
            f"T8 sibling-ACK silence must preserve path 1 on shared bridge while quarantining path 0: {s_sil['ws']}"
        )
    elif name == "T9_LockIn_AsymShift_Coupled_OLIA":
        s_end = by_tag["t9_asym_ext_olia_959"]
        assert s_end["sbd_confirmed"] >= 1, "T9 must confirm asymmetric-RTT Lock-In SBD"
        assert all(r[8] == 2 for r in s_end["cc"]), f"T9 Ext-OLIA must run with coupled n_c=2: {s_end['cc']}"
        s_mp = by_tag["t9_mpquic_olia_coupled"]
        assert all(r[8] == 2 for r in s_mp["cc"]), f"T9 MPQUIC-OLIA must couple both subflows: {s_mp['cc']}"
    elif name == "T10_Coex_NY_RTTOnlyLEO_SCMP_Fallbacks":
        assert by_tag["t10_coex_cubic_strict"]["cc"][0][6] == 0, "CoexCubicStrict must never enter ny_hold"
        assert by_tag["t10_coex_bbr_comp_ny_ecn_loss"]["cc"][0][6] == 1, "CoexBbrCompetitive must enter ny_hold"
        assert by_tag["t10_scmp_advisory_one_down"]["ws"] == [1], (
            f"EnableSCMP=1 must quarantine path 0 and retain path 1: {by_tag['t10_scmp_advisory_one_down']['ws']}"
        )
        assert len(by_tag["t10_all_quarantined_fallback"]["ws"]) >= 1, "All-quarantined must retain fallback path"
        assert by_tag["t10_all_expired_fallback"]["weights"] == [], (
            f"All-expired must halt traffic (zero weights on expired SCION HopFields): {by_tag['t10_all_expired_fallback']['weights']}"
        )
    elif name == "T11_RFC9331_TwoClause_And_C5_CBR_Pair":
        assert by_tag["t11_l4s_startup_suppressed"]["cc"][0][4] == 0, "STARTUP/DRAIN must suppress L4S Classic fallback"
        assert by_tag["t11_l4s_dualpi2_no_fb"]["cc"][0][4] == 0, "Genuine DualPI2 + <2.5ms reset must NOT trigger fallback"
        assert by_tag["t11_l4s_deep_codel_only_fb"]["cc"][0][4] == 1, "deep_classic_q clause alone must trigger fallback"
        assert by_tag["t11_l4s_shared_ce_only_fb"]["cc"][0][4] == 1, "shared_ce_bloat clause alone must trigger fallback"
        cbr_probes = by_tag["t11_c5_cbr_pair_probes"]["probes"]
        assert len(cbr_probes) > 0 and any(p[1] == 1 for p in cbr_probes), (
            f"C5 ConstantRate on N=6 paths must emit packet-pair dispersion probes: {cbr_probes}"
        )


def main() -> int:
    compile_drivers()
    traces = [
        ("T1_N1_FastPath", build_t1_n1_fastpath()),
        ("T2_Cubic_SBD_LockIn", build_t2_cubic_sbd_lockin()),
        ("T3_L4S_Fallback_NYHold", build_t3_l4s_fallback_and_ny_hold()),
        ("T4_Wireless_LEO_ClockOff_Policer", build_t4_wireless_leo_clockoffset_policer()),
        ("T5_N4_Bonferroni_VisBoundary", build_t5_n4_bonferroni_vis_boundary()),
        ("T6_N600_Stratified_Gem_Collapse_Expiry", build_t6_n600_stratified_gem_collapse_expiry()),
        ("T7_C1_C5_RTTOnly_CBR_Breaker", build_t7_c1_c5_rtt_only_cbr_breaker()),
        ("T8_ExtOlia_SiblingSilence_TightWrx", build_t8_ext_olia_sibling_silence_tight_wrx()),
        ("T9_LockIn_AsymShift_Coupled_OLIA", build_t9_lockin_asym_shift_and_coupled_olia()),
        ("T10_Coex_NY_RTTOnlyLEO_SCMP_Fallbacks", build_t10_coex_profiles_ny_ec_rtt_leo_scmp_fallbacks()),
        ("T11_RFC9331_TwoClause_And_C5_CBR_Pair", build_t11_rfc9331_twoclause_and_c5_cbr_pair()),
    ]

    overall_max = 0.0
    print(f"{'Trace':40s} | {'Events':>7s} | {'Snaps':>5s} | {'C++ vs Go':>11s} | {'C++ vs Py':>11s} | {'Status'}")
    print("-" * 96)
    for name, text in traces:
        n_ev = len(text.splitlines())
        cpp_snaps = run_binary(CPP_BIN, text)
        go_snaps = run_binary(GO_BIN, text)
        py_snaps = run_python_trace(text)

        verify_semantic_coverage(name, cpp_snaps)
        d_cg = compare_snapshots(name, "C++", "Go", cpp_snaps, go_snaps)
        d_cp = compare_snapshots(name, "C++", "Py", cpp_snaps, py_snaps)
        overall_max = max(overall_max, d_cg, d_cp)
        print(f"{name:40s} | {n_ev:7d} | {len(cpp_snaps):5d} | {d_cg:11.3e} | {d_cp:11.3e} | PASS")

    print("-" * 96)
    print(f"ALL {len(traces)} CROSS-LANGUAGE GOLDEN-VECTOR TRACES PASSED! Overall max |diff| = {overall_max:.3e} (< {TOL:.1e})")
    return 0


def test_cross_lang_parity() -> None:
    """Pytest entry point verifying bit-exact parity across C++20, Go, and Python."""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
