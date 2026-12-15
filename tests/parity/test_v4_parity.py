#!/usr/bin/env python3
"""
SAPEX-NG v4.0 Cross-Language Numeric Parity Verification (C++20 <-> Go, tol <= 1e-6).

Compiles ns3/sapex_v4_trace_driver.cc and go-sapex/cmd/parity-driver-v4,
feeds identical multi-regime event traces (N=1 wireless/handover + revocation,
Active W_16 Lock-In confirmed shared + cluster merge + SBL avoidance,
Active W_16 two-sided power-parity exoneration, strict TDM Passive Z_17 +
UnderpoweredUnknown RFC 6356/9438 coupling, P5->P4->P5 recovery, L4S fallback,
W_rx gate, Min-Plus Peeling, and zero-trust silence failover), and asserts
cross-language numeric parity (tol <= 1e-6) plus non-vacuity of every core branch!
"""

import json
import math
import os
import random
import subprocess
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def build_trace() -> str:
    lines = []

    # Trace 1: 2-path congested Cluster CC + Active W_16 Lock-In + Passive Z_17 + P5->P4 CUBIC + Silence Failover
    lines.append("CFG 0 3 4 512 1 1 1 0 0 42")
    lines.append("PATH 0 9 -1 -1 -1 1500 2 1 1 2 1 2 2 9 1")
    lines.append("PATH 1 9 -1 -1 -1 1500 2 1 2 2 3 2 2 9 1")
    lines.append("PATH 2 9 -1 -1 -1 1500 2 1 3 3 1 3 2 9 2")
    lines.append("END_PATHS")

    sfs_str = "2 0 15 200000 1400 40 40 40 20 3000 1 15 200000 1400 40 40 40 20 3000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 10000 0 {sfs_str}")
    lines.append("SNAP 0.0")

    for step in range(1, 340):
        t = step * 25.0
        # Correlated shared queue modulation on paths 0 and 1!
        q = 12.0 + 6.0 * math.sin(step * 0.35) + (18.0 if step > 140 else 0.0)
        rtt = 40.0 + q
        owd = 20.0 + q
        ecn = 1 if (step > 160 and step % 7 == 0) else 0
        lines.append(f"ACK 0 {t:.2f} {rtt:.4f} {owd:.4f} {ecn} 1400 -1 {t-rtt:.2f} 0 0 0 1024 {step*2} 5000 2 {sfs_str}")
        lines.append(f"ACK 1 {t+2.0:.2f} {rtt:.4f} {owd:.4f} {ecn} 1400 -1 {t+2.0-rtt:.2f} 0 0 0 1024 {step*2} 5000 2 {sfs_str}")
        if step % 15 == 0:
            lines.append(f"LOSS 0 {t+5.0:.2f} {t-35.0:.2f} 1400 0 0 {step*2} 5000")
        if step % 8 == 0:
            lines.append(f"TICK {t+10.0:.2f} 0 0 0 1024 1400 {step*4} 5000 0 {sfs_str}")
        if step in (40, 100, 180, 320):
            lines.append(f"SNAP {t+12.0:.2f}")

    # Silence failover on path 0 -> quarantines failed edge cleanly
    lines.append("SILENCE 0 8600.0 1400")
    lines.append(f"TICK 8650.0 0 0 0 1024 1400 1000 4000 0 {sfs_str}")
    lines.append("SNAP 8650.0")

    # Trace 2: N=1 Wireless 3% loss + P3 causal exoneration + L4S DualPI2/Classic fallback
    lines.append("CFG 0 3 4 512 1 1 1 1 0 77")
    lines.append("PATH 0 9 -1 -1 -1 1500 1 1 1 9 1")
    lines.append("END_PATHS")
    sf1 = "1 0 20 200000 1400 40 40 40 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 10000 0 {sf1}")
    for step in range(1, 260):
        t = step * 15.0
        lines.append(f"ACK 0 {t:.2f} 40.2 20.1 0 1400 -1 {t-40.0:.2f} 0 0 0 1024 {step*2} 5000 2 {sf1}")
        if step % 18 == 0:
            lines.append(f"LOSS 0 {t+3.0:.2f} {t-37.0:.2f} 1400 0 0 {step*2} 5000")
        if step in (80, 160, 255):
            lines.append(f"SNAP {t+5.0:.2f}")
    # Now inject persistent ECN CE + 12 ms standing queue to force L4S -> Classic fallback!
    for step in range(260, 350):
        t = step * 15.0
        lines.append(f"ACK 0 {t:.2f} 52.0 32.0 1 1400 -1 {t-52.0:.2f} 0 0 0 1024 {step*2} 5000 2 {sf1}")
    lines.append("SNAP 5300.0")

    # Trace 3: Plane B LEO bidirectional propagation handover (+30 ms RTT, +15 ms fwd OWD, +15 ms rev OWD)
    lines.append("CFG 0 3 4 512 1 1 1 0 0 88")
    lines.append("PATH 0 9 -1 -1 -1 1500 1 1 1 9 1")
    lines.append("END_PATHS")
    sf_leo = "1 0 25 200000 1400 40 40 40 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 10000 0 {sf_leo}")
    for step in range(1, 160):
        t = step * 12.0
        rtt = 40.0 if step < 45 else 70.0
        owd = 20.0 if step < 45 else 35.0
        lines.append(f"ACK 0 {t:.2f} {rtt:.2f} {owd:.2f} 0 1400 -1 {t-rtt:.2f} 0 0 0 1024 {step*2} 5000 2 {sf_leo}")
        if step % 20 == 0:
            lines.append(f"TICK {t+2.0:.2f} 0 0 0 1024 1400 {step*2} 5000 0 {sf_leo}")
    lines.append("SNAP 2000.0")

    # Trace 4: N=600 (>512!) Deterministic Stratification + 2-Witness Min-Plus Peeling + W_rx Admission Gate
    lines.append("CFG 0 3 4 512 1 1 1 0 0 101")
    for p in range(600):
        as_mid = 10 + (p % 12)
        lat_prior = 10.0 + (p % 24) * 0.25
        # Paths 0, 1, 2 share slow ingress edge (1:1 -> 10:1) across distinct fast egress edges -> 2+ witness peeling!
        if p in (0, 1, 2):
            lines.append(f"PATH {p} 99 -1 {lat_prior:.2f} -1 1500 2 1 1 10 1 10 {p+2} 99 {p+2}")
        elif p in (12, 13, 14):
            q_idx = p - 12
            lines.append(f"PATH {p} 99 -1 {lat_prior:.2f} -1 1500 2 1 {100+q_idx} 10 {100+q_idx} 10 {q_idx+2} 99 {q_idx+2}")
        elif p in (5, 11):
            lines.append(f"PATH {p} 99 -1 {lat_prior:.2f} -1 1500 2 1 {p+1} {as_mid} 1 {as_mid} 2 99 {p+1}")
        else:
            lines.append(f"PATH {p} 99 -1 {lat_prior:.2f} -1 1500 2 1 {(p % 60) + 1} {as_mid} 1 {as_mid} 2 99 {(p % 60) + 1}")
    lines.append("END_PATHS")
    lines.append("TICK 0.0 0 0 0 128 1400 0 10000 0 0")
    for rep in (0, 1):
        for p in range(24):
            bw = 100.0 if p in (5, 11) else (90.0 if p in (12, 13, 14) else 12.0)
            rtt = (19.5 if p == 5 else (20.0 + p * 0.1)) if p < 12 else (200.0 + p * 0.1)
            t_ack = 50.0 + rep * 250.0 + p * 5.0
            lines.append(f"ACK {p} {t_ack:.2f} {rtt:.2f} {rtt*0.5:.2f} 0 1400 {bw:.2f} {t_ack-rtt:.2f} 1 0 0 128 100 9000 1 0")
    sfs3 = "2 5 20 200000 1400 20 20 20 50 6000 11 20 200000 1400 20 20 20 50 6000"
    lines.append(f"TICK 3500.0 0 0 0 128 1400 200 9000 0 {sfs3}")
    lines.append("SNAP 3500.0")

    # Trace 5: All alternative CC engines (ExtOlia, OLIA, Uncoupled BBRv3, BALIA, wVegas, Prague, BBRv3-SP, LeoCC-SP)
    for eng in (1, 2, 3, 4, 5, 6, 7, 8):
        l4s_flag = 1 if eng == 6 else 0
        lines.append(f"CFG {eng} 3 4 512 1 1 1 {l4s_flag} 0 {200+eng}")
        lines.append("PATH 0 9 -1 -1 -1 1500 2 1 1 2 1 2 2 9 1")
        lines.append("PATH 1 9 -1 -1 -1 1500 2 1 2 3 1 3 2 9 2")
        lines.append("END_PATHS")
        sfs_e = "2 0 15 200000 1400 40 40 40 20 3000 1 15 200000 1400 40 40 40 20 3000"
        lines.append(f"TICK 0.0 0 0 0 1024 1400 0 10000 0 {sfs_e}")
        for step in range(1, 55):
            t = step * 25.0
            rtt = 40.0 if (eng != 8 or step < 25) else 72.0
            owd = 20.0 if (eng != 8 or step < 25) else 36.0
            ecn = 1 if (eng == 6 and step % 4 == 0) else 0
            lines.append(f"ACK 0 {t:.2f} {rtt:.2f} {owd:.2f} {ecn} 1400 -1 {t-rtt:.2f} 0 0 0 1024 {step*2} 5000 2 {sfs_e}")
            lines.append(f"ACK 1 {t+3.0:.2f} 44.00 22.00 {ecn} 1400 -1 {t+3.0-44.0:.2f} 0 0 0 1024 {step*2} 5000 2 {sfs_e}")
            if step in (20, 42):
                lines.append(f"LOSS 0 {t+5.0:.2f} {t-35.0:.2f} 1400 0 0 {step*2} 5000")
        lines.append("SNAP 1450.0")

    # Trace 6: C4 Scavenger (LEDBAT++) & C5 ConstantRate (Circuit Breaker)
    for tc, is_cbr in ((4, 0), (5, 1)):
        lines.append(f"CFG 0 {tc} 4 512 1 1 1 0 0 {300+tc}")
        lines.append("PATH 0 9 -1 -1 -1 1500 1 1 1 9 1")
        lines.append("END_PATHS")
        sf_c = "1 0 20 200000 1400 40 40 40 50 5000"
        lines.append(f"TICK 0.0 {is_cbr} 0 20.0 1024 1400 0 10000 0 {sf_c}")
        for step in range(1, 220):
            t = step * 25.0
            rtt = 40.0 if step < 20 else 85.0
            owd = 20.0 if step < 20 else 65.0
            lines.append(f"ACK 0 {t:.2f} {rtt:.2f} {owd:.2f} 0 1400 -1 {t-rtt:.2f} 0 {is_cbr} 0 1024 {step*2} 5000 2 {sf_c}")
            if step >= 25 and step % 3 == 0:
                lines.append(f"LOSS 0 {t+4.0:.2f} {t-50.0:.2f} 1400 {is_cbr} 0 {step*2} 5000")
            if step % 12 == 0:
                lines.append(f"TICK {t+8.0:.2f} {is_cbr} 0 20.0 1024 1400 {step*2} 5000 0 {sf_c}")
        lines.append("SNAP 5600.0")

    # Trace 7: K=3 Closed-loop Active W_16 Lock-In Confirmed Shared + Shifted Nuisance + Cluster Merge (n_c=2) + SBL Avoidance
    lines.append("CFG 0 3 3 512 1 1 1 0 0 701")
    lines.append("PATH 0 9 -1 20.0 50.0 1500 2 1 1 2 1 2 2 9 1")
    lines.append("PATH 1 9 -1 20.0 50.0 1500 2 1 2 2 3 2 2 9 1")
    lines.append("PATH 2 9 -1 25.0 50.0 1500 2 1 3 3 1 3 2 9 2")
    lines.append("END_PATHS")
    sfs7 = "2 0 30 200000 1400 40 40 40 50 5000 1 30 200000 1400 40 40 40 50 5000"
    sfs7_3 = "3 0 30 200000 1400 40 40 40 50 5000 1 30 200000 1400 40 40 40 50 5000 2 30 200000 1400 40 40 40 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 20000 0 {sfs7_3}")
    rng7 = random.Random(701)
    for step in range(1, 800):
        t = step * 10.0
        if step <= 5:
            # Establish clean empty-pipe baseline (RTT=40, OWD=20) on all 3 paths
            lines.append(f"ACK 0 {t:.2f} 40.0 20.0 0 1400 50.0 {t-40.0:.2f} 0 0 0 1024 {step*2} 20000 2 {sfs7_3}")
            lines.append(f"ACK 1 {t+2.0:.2f} 40.0 20.0 0 1400 50.0 {t+2.0-40.0:.2f} 0 0 0 1024 {step*2} 20000 2 {sfs7_3}")
            lines.append(f"ACK 2 {t+4.0:.2f} 40.0 20.0 0 1400 50.0 {t+4.0-40.0:.2f} 0 0 0 1024 {step*2} 20000 2 {sfs7_3}")
        else:
            qb0 = 22.0 + rng7.gauss(0.0, 0.35)
            qb1 = 22.0 + rng7.gauss(0.0, 0.35)
            qb2 = 22.0 + rng7.gauss(0.0, 0.35)
            lines.append(f"CAUSAL_ACK 0 {t:.2f} 40.0 20.0 {qb0:.4f} 55.0 1 55.0 0 1400 1024 {step*2} 20000 2 {sfs7_3}")
            lines.append(f"CAUSAL_ACK 1 {t+2.0:.2f} 40.0 20.0 {qb1:.4f} 55.0 0 55.0 0 1400 1024 {step*2} 20000 2 {sfs7_3}")
            lines.append(f"CAUSAL_ACK 2 {t+4.0:.2f} 40.0 20.0 {qb2:.4f} 55.0 -1 0.0 0 1400 1024 {step*2} 20000 2 {sfs7_3}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*6} 20000 0 {sfs7_3}")
        if step == 550:
            lines.append(f"SNAP {t+6.0:.2f}")
    lines.append("SNAP 8020.0")

    # Trace 8: Closed-loop Active W_16 Two-Sided Power-Parity Exoneration (Disjoint Bottlenecks)
    lines.append("CFG 0 3 2 512 1 1 1 0 0 801")
    lines.append("PATH 0 9 -1 20.0 50.0 1500 2 1 1 2 1 2 2 9 1")
    lines.append("PATH 1 9 -1 20.0 50.0 1500 2 1 2 3 1 3 2 9 2")
    lines.append("END_PATHS")
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 20000 0 {sfs7}")
    rng8 = random.Random(801)
    for step in range(1, 1300):
        t = step * 10.0
        if step <= 5:
            lines.append(f"ACK 0 {t:.2f} 40.0 20.0 0 1400 50.0 {t-40.0:.2f} 0 0 0 1024 {step*2} 20000 2 {sfs7}")
            lines.append(f"ACK 1 {t+2.0:.2f} 40.0 20.0 0 1400 50.0 {t+2.0-40.0:.2f} 0 0 0 1024 {step*2} 20000 2 {sfs7}")
        else:
            qb0 = 22.0 + rng8.gauss(0.0, 0.35)
            qb1 = 22.0 + rng8.gauss(0.0, 0.35)
            lines.append(f"CAUSAL_ACK 0 {t:.2f} 40.0 20.0 {qb0:.4f} 55.0 1 0.0 0 1400 1024 {step*2} 20000 2 {sfs7}")
            lines.append(f"CAUSAL_ACK 1 {t+2.0:.2f} 40.0 20.0 {qb1:.4f} 55.0 0 0.0 0 1400 1024 {step*2} 20000 2 {sfs7}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 20000 0 {sfs7}")
    lines.append("SNAP 13020.0")

    # Trace 9: Low-SNR UnderpoweredUnknown Fail-Closed RFC 6356/9438 Coupling in Deep-Queue P4_CUBIC
    lines.append("CFG 0 3 2 512 1 1 1 0 0 901")
    lines.append("PATH 0 9 -1 20.0 50.0 1500 2 1 1 2 1 2 2 9 1")
    lines.append("PATH 1 9 -1 20.0 50.0 1500 2 1 2 3 1 3 2 9 2")
    lines.append("END_PATHS")
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 60000 0 {sfs7}")
    rng9 = random.Random(901)
    q9 = 45.0
    for step in range(1, 700):
        t = step * 10.0
        if step <= 5:
            rtt = 40.0
            owd = 20.0
        else:
            # Deep sustained background queue >= 1.0*min_rtt (low self-SNR: zero self/peer modulation response -> stays UnderpoweredUnknown!)
            q9 = max(38.0, min(65.0, 0.85 * q9 + 0.15 * 48.0 + rng9.gauss(0.0, 3.0)))
            rtt = 40.0 + q9
            owd = 20.0 + q9
        lines.append(f"ACK 0 {t:.2f} {rtt:.4f} {owd:.4f} 0 1400 -1 {t-40.0:.2f} 0 0 0 1024 {step*2} 60000 2 {sfs7}")
        lines.append(f"ACK 1 {t+2.0:.2f} {rtt:.4f} {owd:.4f} 0 1400 -1 {t+2.0-40.0:.2f} 0 0 0 1024 {step*2} 60000 2 {sfs7}")
        if step in (120, 140, 160):
            lines.append(f"LOSS 0 {t+3.0:.2f} {t-37.0:.2f} 1400 0 0 {step*2} 60000")
            lines.append(f"LOSS 1 {t+4.0:.2f} {t-36.0:.2f} 1400 0 0 {step*2} 60000")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 60000 0 {sfs7}")
        if step == 180:
            lines.append(f"SNAP {t+6.0:.2f}")
    lines.append("SNAP 7020.0")

    # Trace 10: P5 -> P4 CUBIC -> P5 BBRv3 Clean Recovery
    lines.append("CFG 0 3 1 512 1 1 1 0 0 1001")
    lines.append("PATH 0 9 -1 20.0 50.0 1500 1 1 1 9 1")
    lines.append("END_PATHS")
    sf10 = "1 0 30 200000 1400 40 40 40 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 40000 0 {sf10}")
    for step in range(1, 1100):
        t = step * 20.0
        if step <= 120:
            # Deep standing queue >= 1.15 * min_rtt + losses -> enters P4_CUBIC
            rtt = 40.0 if step <= 20 else 95.0
            owd = 20.0 if step <= 20 else 75.0
        else:
            # Clean empty pipe -> sustained quiescence recovers P4 -> P5 BBRv3
            rtt = 40.0
            owd = 20.0
        lines.append(f"ACK 0 {t:.2f} {rtt:.2f} {owd:.2f} 0 1400 -1 {t-rtt:.2f} 0 0 0 1024 {step*4} 40000 4 {sf10}")
        if step in (60, 80, 100):
            lines.append(f"LOSS 0 {t+4.0:.2f} {t-80.0:.2f} 1400 0 0 {step*4} 40000")
        if step % 10 == 0:
            lines.append(f"TICK {t+8.0:.2f} 0 0 0 1024 1400 {step*4} 40000 0 {sf10}")
        if step == 115:
            lines.append(f"SNAP {t+10.0:.2f}")
    lines.append("SNAP 22020.0")

    return "\n".join(lines) + "\n"


def compare_vals(a, b, path, tol=1e-6):
    if type(a) != type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
        raise AssertionError(f"Type mismatch at {path}: C++={a!r} vs Go={b!r}")
    if isinstance(a, dict):
        if set(a.keys()) != set(b.keys()):
            raise AssertionError(f"Keys mismatch at {path}: C++={sorted(a.keys())} vs Go={sorted(b.keys())}")
        for k in sorted(a.keys()):
            compare_vals(a[k], b[k], f"{path}.{k}", tol)
    elif isinstance(a, list):
        if len(a) != len(b):
            raise AssertionError(f"Len mismatch at {path}: C++={a} vs Go={b}")
        for i, (x, y) in enumerate(zip(a, b)):
            compare_vals(x, y, f"{path}[{i}]", tol)
    elif isinstance(a, (int, float)):
        if abs(float(a) - float(b)) > tol * max(1.0, abs(float(a)), abs(float(b))):
            raise AssertionError(f"Value mismatch at {path}: C++={a} vs Go={b}")
    else:
        if a != b:
            raise AssertionError(f"Mismatch at {path}: C++={a!r} vs Go={b!r}")


def main():
    cpp_bin = "/tmp/sapex_v4_cpp_driver"
    go_bin = "/tmp/sapex_v4_go_driver"
    subprocess.run(
        ["g++", "-O2", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(REPO, "ns3"),
         os.path.join(REPO, "ns3", "sapex_v4_trace_driver.cc"), "-o", cpp_bin],
        check=True,
    )
    subprocess.run(
        ["go", "build", "-o", go_bin, "./cmd/parity-driver-v4"],
        cwd=os.path.join(REPO, "go-sapex"),
        check=True,
    )

    trace = build_trace()
    r_cpp = subprocess.run([cpp_bin], input=trace, text=True, capture_output=True, check=True)
    r_go = subprocess.run([go_bin], input=trace, text=True, capture_output=True, check=True)

    c_lines = [l for l in r_cpp.stdout.strip().splitlines() if l.strip()]
    g_lines = [l for l in r_go.stdout.strip().splitlines() if l.strip()]
    assert len(c_lines) == len(g_lines) and len(c_lines) == 29, f"Snap count mismatch: {len(c_lines)} vs {len(g_lines)} (expected 29)"

    snaps = []
    for idx, (cl, gl) in enumerate(zip(c_lines, g_lines)):
        jc, jg = json.loads(cl), json.loads(gl)
        compare_vals(jc, jg, f"snap[{idx}]")
        snaps.append(jc)

    # Assert EVERY critical v4.0 branch actually fired during parity verification (zero dead-branch illusions!)
    assert any(s["sbd"][1] >= 1 for s in snaps), "Active W_16 Lock-In confirmation never fired in parity trace"
    assert any(s["sbd"][3] >= 1 for s in snaps), "Active W_16 two-sided exoneration never fired in parity trace"
    assert any(s["sbd"][4] >= 1 for s in snaps), "SBD SBL avoidance never fired in parity trace"
    assert any(s["max_cl_nc"] >= 2 for s in snaps), "Cluster merge (n_c >= 2) never fired in parity trace"
    assert any(s["unk_f_min"] < 0.99 for s in snaps), "UnderpoweredUnknown RFC 6356/9438 coupling never fired in parity trace"
    assert any(v[3] == 1 for s in snaps for v in s["cc"].values()), "P3 wireless exoneration never fired in parity trace"
    assert any(s["p3_revokes"] >= 1 for s in snaps), "P3 wireless revocation never fired in parity trace"
    assert snaps[-2]["p4_cnt"] >= 1 and snaps[-1]["p4_cnt"] == 0, (
        f"P5->P4->P5 recovery never fired cleanly in Trace 10 (p4_cnt: {snaps[-2]['p4_cnt']} -> {snaps[-1]['p4_cnt']})"
    )
    assert any(v[2] == 1 for s in snaps for v in s["cc"].values()), "L4S Classic fallback never fired in parity trace"
    assert any(v[5] > 0.0 for s in snaps for v in s["cc"].values()), "Plane B handover reset never fired in parity trace"
    assert any(s["strat_n"] == 512 for s in snaps), "N>512 deterministic stratification never fired in parity trace"
    assert any(s["bw_upper_cnt"] >= 1 for s in snaps), "2-witness Min-Plus peeling never fired in parity trace"
    assert any(s["cbr_scale"] < 0.99 for s in snaps), "C5 circuit breaker never fired in parity trace"

    print(f"[PASS] C++20 <-> Go SAPEX-NG v4.0 numeric parity VERIFIED across {len(c_lines)}/{len(c_lines)} snapshots (tol <= 1e-6)!")


def test_v4_parity():
    main()


if __name__ == "__main__":
    main()
