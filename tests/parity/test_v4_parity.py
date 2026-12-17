#!/usr/bin/env python3
"""
SAPEX-NG v4.1 Cross-Language Numeric Parity Verification (C++20 <-> Go, tol <= 1e-6).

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
import tempfile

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

    # Trace 11 (v4.1): Tier-A Disjoint Wi-Fi (16ms) + 4G (80ms + RLC stalls) -> dest-aligned lag + 2-epoch soft exoneration
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1101")
    lines.append("PATH_IF 0 201 1 -1 16.0 30.0 1500 2 101 1 110 1 110 2 201 1")
    lines.append("PATH_IF 1 201 2 -1 80.0 25.0 1500 2 102 1 120 1 120 2 201 2")
    lines.append("END_PATHS")
    sfs11 = "2 0 40 200000 1400 16 16 16 50 5000 1 40 200000 1400 80 80 80 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 40000 0 {sfs11}")
    rng11 = random.Random(1101)
    q11_0, q11_1 = 18.0, 22.0
    for step in range(1, 1450):
        t = step * 10.0
        if step <= 5:
            lines.append(f"ACK 0 {t:.2f} 16.0 8.0 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs11}")
            lines.append(f"ACK 1 {t+2.0:.2f} 80.0 40.0 0 1400 -1 {t+2.0-80.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs11}")
        else:
            q11_0 = max(6.0, min(35.0, 0.90 * q11_0 + 0.10 * 18.0 + rng11.gauss(0.0, 2.0)))
            rlc_spike = 35.0 if (step % 27 == 0 or step % 27 == 1) else 0.0
            q11_1 = max(8.0, min(85.0, 0.85 * q11_1 + 0.15 * (20.0 + rlc_spike) + rng11.gauss(0.0, 4.0)))
            lines.append(f"ACK 0 {t:.2f} {16.0+q11_0:.4f} {8.0+q11_0:.4f} 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs11}")
            lines.append(f"ACK 1 {t+2.0:.2f} {80.0+q11_1:.4f} {40.0+q11_1:.4f} 0 1400 -1 {t+2.0-80.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs11}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 40000 0 {sfs11}")
        if step == 700:
            lines.append(f"SNAP {t+6.0:.2f}")
    lines.append("SNAP 14520.0")

    # Trace 12 (v4.1): Tier-A Wi-Fi (16ms) + 4G (160ms + RLC) colliding at shared Dest-AS slow sawtooth -> passive veto blocks soft exon
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1201")
    lines.append("PATH_IF 0 201 1 -1 16.0 30.0 1500 2 101 1 110 1 110 2 201 1")
    lines.append("PATH_IF 1 201 2 -1 160.0 25.0 1500 2 102 1 120 1 120 2 201 2")
    lines.append("END_PATHS")
    sfs12 = "2 0 40 200000 1400 16 16 16 50 5000 1 40 200000 1400 160 160 160 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 40000 0 {sfs12}")
    rng12 = random.Random(1201)
    for step in range(1, 1200):
        t = step * 10.0
        if step <= 5:
            lines.append(f"ACK 0 {t:.2f} 16.0 8.0 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs12}")
            lines.append(f"ACK 1 {t+2.0:.2f} 160.0 80.0 0 1400 -1 {t+2.0-160.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs12}")
        else:
            # Shared destination CUBIC sawtooth (period 1.1 s, shifted by 72 ms fwd prop diff!) + 4G RLC noise
            saw0 = 8.0 + 24.0 * ((step % 110) / 110.0) + rng12.gauss(0.0, 0.8)
            saw1 = 8.0 + 24.0 * (((step + 7) % 110) / 110.0) + (20.0 if (step % 31 == 0) else 0.0) + rng12.gauss(0.0, 2.5)
            lines.append(f"ACK 0 {t:.2f} {16.0+saw0:.4f} {8.0+saw0:.4f} 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs12}")
            lines.append(f"ACK 1 {t+2.0:.2f} {160.0+saw1:.4f} {80.0+saw1:.4f} 0 1400 -1 {t+2.0-160.0:.2f} 0 0 0 1024 {step*2} 40000 2 {sfs12}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 40000 0 {sfs12}")
    lines.append("SNAP 12020.0")

    # Trace 13 (v4.1): Dynamic mid-flow transition -> disjoint soft exoneration (0..14s), then shared Dest sawtooth -> 1s continuous revocation!
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1301")
    lines.append("PATH_IF 0 201 1 -1 16.0 30.0 1500 2 101 1 110 1 110 2 201 1")
    lines.append("PATH_IF 1 201 2 -1 60.0 25.0 1500 2 102 1 120 1 120 2 201 2")
    lines.append("END_PATHS")
    sfs13 = "2 0 40 200000 1400 16 16 16 50 5000 1 40 200000 1400 60 60 60 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 50000 0 {sfs13}")
    rng13 = random.Random(1301)
    q13_0, q13_1 = 16.0, 20.0
    for step in range(1, 2000):
        t = step * 10.0
        if step <= 5:
            lines.append(f"ACK 0 {t:.2f} 16.0 8.0 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs13}")
            lines.append(f"ACK 1 {t+2.0:.2f} 60.0 30.0 0 1400 -1 {t+2.0-60.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs13}")
        elif step <= 1400:
            q13_0 = max(6.0, min(32.0, 0.90 * q13_0 + 0.10 * 16.0 + rng13.gauss(0.0, 2.0)))
            q13_1 = max(8.0, min(65.0, 0.86 * q13_1 + 0.14 * 20.0 + rng13.gauss(0.0, 3.5)))
            lines.append(f"ACK 0 {t:.2f} {16.0+q13_0:.4f} {8.0+q13_0:.4f} 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs13}")
            lines.append(f"ACK 1 {t+2.0:.2f} {60.0+q13_1:.4f} {30.0+q13_1:.4f} 0 1400 -1 {t+2.0-60.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs13}")
        else:
            saw0 = 10.0 + 26.0 * ((step % 90) / 90.0) + rng13.gauss(0.0, 0.8)
            saw1 = 10.0 + 26.0 * (((step + 2) % 90) / 90.0) + rng13.gauss(0.0, 1.5)
            lines.append(f"ACK 0 {t:.2f} {16.0+saw0:.4f} {8.0+saw0:.4f} 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs13}")
            lines.append(f"ACK 1 {t+2.0:.2f} {60.0+saw1:.4f} {30.0+saw1:.4f} 0 1400 -1 {t+2.0-60.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs13}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 50000 0 {sfs13}")
        if step == 1400:
            lines.append(f"SNAP {t+6.0:.2f}")
    lines.append("SNAP 20020.0")

    # Trace 14 (v4.1): Multi-NIC hop-0 curation & probing parity (25 fast Wi-Fi if=1 paths vs 2 slower 5G if=2 paths)
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1401")
    for p in range(25):
        mid = 110 + (p % 5)
        lines.append(f"PATH_IF {p} 201 1 -1 {18.0 + 0.5*p:.1f} 30.0 1500 2 101 {1 + (p % 5)} {mid} 1 {mid} 2 201 {1 + (p % 5)}")
    lines.append("PATH_IF 25 201 2 -1 72.0 25.0 1500 2 102 1 120 1 120 2 201 6")
    lines.append("PATH_IF 26 201 2 -1 76.0 25.0 1500 2 102 1 121 1 121 2 201 7")
    lines.append("END_PATHS")
    sfs14 = "2 0 30 200000 1400 20 20 20 50 4000 25 30 200000 1400 72 72 72 50 3000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 40000 0 {sfs14}")
    for p in range(25):
        lines.append(f"ACK {p} {50.0 + p:.1f} {18.0 + 0.5*p:.2f} {9.0 + 0.25*p:.2f} 0 1024 30.0 {30.0 + p:.1f} 1 0 0 1024 10 40000 1 0")
    lines.append("ACK 25 120.0 72.0 36.0 0 1024 25.0 48.0 1 0 0 1024 10 40000 1 0")
    lines.append(f"TICK 1600.0 0 0 0 1024 1400 200 40000 0 {sfs14}")
    lines.append("SNAP 1600.0")

    # Trace 15 (v4.1 R1-1): Staggered-join (path 0 at t=0, path 1 joins at t=1500ms) shared Dest-AS sawtooth ->
    # tail-aligned EvalSlowPassiveVeto MUST veto soft exoneration identically in C++20 and Go!
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1501")
    lines.append("PATH_IF 0 201 1 -1 16.0 30.0 1500 2 101 1 110 1 110 2 201 1")
    lines.append("PATH_IF 1 201 2 -1 100.0 25.0 1500 2 102 1 120 1 120 2 201 2")
    lines.append("END_PATHS")
    sfs15 = "2 0 40 200000 1400 16 16 16 50 5000 1 40 200000 1400 100 100 100 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 50000 0 {sfs15}")
    rng15 = random.Random(1501)
    for step in range(1, 1300):
        t = step * 10.0
        if step <= 5:
            lines.append(f"ACK 0 {t:.2f} 16.0 8.0 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs15}")
        elif step < 150:
            q0_pre = 10.0 + 18.0 * ((step % 95) / 95.0) + rng15.gauss(0.0, 0.8)
            lines.append(f"ACK 0 {t:.2f} {16.0+q0_pre:.4f} {8.0+q0_pre:.4f} 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs15}")
        elif step <= 155:
            lines.append(f"ACK 0 {t:.2f} 20.0 12.0 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs15}")
            lines.append(f"ACK 1 {t+2.0:.2f} 100.0 50.0 0 1400 -1 {t+2.0-100.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs15}")
        else:
            saw0 = 8.0 + 24.0 * (((step - 155) % 105) / 105.0) + rng15.gauss(0.0, 0.7)
            saw1 = 8.0 + 24.0 * (((step - 155 + 4) % 105) / 105.0) + rng15.gauss(0.0, 1.8)
            lines.append(f"ACK 0 {t:.2f} {16.0+saw0:.4f} {8.0+saw0:.4f} 0 1400 -1 {t-16.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs15}")
            lines.append(f"ACK 1 {t+2.0:.2f} {100.0+saw1:.4f} {50.0+saw1:.4f} 0 1400 -1 {t+2.0-100.0:.2f} 0 0 0 1024 {step*2} 50000 2 {sfs15}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 50000 0 {sfs15}")
    lines.append("SNAP 13020.0")

    # Trace 16 (v4.1 RC P0-1): Multi-NIC active-incumbent Pathrate self-calibration ->
    # (a) Attack 6 downstream gem promotion (15M p0 -> 100M p1 sharing fe1) + (b) L13 stability when pair_bw matches shadow!
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1601")
    lines.append("PATH_IF 0 201 1 -1 20.0 15.0 1500 3 101 1 110 1 110 2 111 1 111 2 201 1")
    lines.append("PATH_IF 1 201 1 -1 20.0 100.0 1500 3 101 1 110 1 110 3 112 1 112 2 201 2")
    lines.append("PATH_IF 2 201 2 -1 40.0 20.0 1500 2 102 1 120 1 120 2 201 3")
    lines.append("PATH_IF 3 201 2 -1 45.0 20.0 1500 2 102 1 121 1 121 2 201 4")
    lines.append("END_PATHS")
    sfs16 = "2 0 20 200000 1400 20 20 20 50 1875 2 20 200000 1400 40 40 40 50 2500"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 40000 0 {sfs16}")
    lines.append("ACK 0 100.0 20.0 10.0 0 1400 15.0 80.0 1 0 0 1024 10 40000 1 0")
    lines.append(f"ACK 0 140.0 20.0 10.0 0 1400 -1 120.0 0 0 0 1024 20 40000 2 {sfs16}")
    lines.append("ACK 1 110.0 20.0 10.0 0 1400 100.0 90.0 1 0 0 1024 10 40000 1 0")
    lines.append("ACK 1 250.0 20.0 10.0 0 1400 100.0 230.0 1 0 0 1024 10 40000 1 0")
    lines.append("ACK 2 120.0 40.0 20.0 0 1400 20.0 80.0 1 0 0 1024 10 40000 1 0")
    lines.append("ACK 3 130.0 45.0 22.5 0 1400 20.0 85.0 1 0 0 1024 10 40000 1 0")
    lines.append(f"TICK 2000.0 0 0 0 1024 1400 200 40000 0 {sfs16}")
    lines.append("SNAP 2000.0")

    # Trace 17 (v4.1 RC P0-2): Tier-A causal Shared confirmation triggers immediate egress-diverse rotation
    # from bad DstAS border router (p1 -> 201#2) to clean alternate (p2 -> 201#3) in both C++20 and Go!
    lines.append("CFG 0 3 2 512 1 1 1 0 0 1701")
    lines.append("PATH_IF 0 201 1 -1 20.0 40.0 1500 2 101 1 110 1 110 2 201 1")
    lines.append("PATH_IF 1 201 2 -1 22.0 40.0 1500 2 102 1 120 1 120 2 201 2")
    lines.append("PATH_IF 2 201 2 -1 26.0 40.0 1500 2 102 2 125 1 125 2 201 3")
    lines.append("END_PATHS")
    sfs17 = "2 0 30 200000 1400 20 20 20 50 5000 1 30 200000 1400 22 22 22 50 5000"
    lines.append(f"TICK 0.0 0 0 0 1024 1400 0 40000 0 {sfs17}")
    lines.append("ACK 0 40.0 20.0 10.0 0 1400 40.0 20.0 1 0 0 1024 5 40000 1 0")
    lines.append("ACK 1 42.0 22.0 11.0 0 1400 40.0 20.0 1 0 0 1024 5 40000 1 0")
    lines.append("ACK 2 46.0 26.0 13.0 0 1400 40.0 20.0 1 0 0 1024 5 40000 1 0")
    rng17 = random.Random(1701)
    for step in range(6, 560):
        t = step * 10.0
        qb0 = 20.0 + rng17.gauss(0.0, 0.35)
        qb1 = 20.0 + rng17.gauss(0.0, 0.35)
        lines.append(f"CAUSAL_ACK 0 {t:.2f} 20.0 10.0 {qb0:.4f} 55.0 1 55.0 0 1400 1024 {step*2} 40000 2 {sfs17}")
        lines.append(f"CAUSAL_ACK 1 {t+2.0:.2f} 22.0 11.0 {qb1:.4f} 55.0 0 55.0 0 1400 1024 {step*2} 40000 2 {sfs17}")
        if step % 4 == 0:
            lines.append(f"TICK {t+5.0:.2f} 0 0 0 1024 1400 {step*4} 40000 0 {sfs17}")
    lines.append("SNAP 5620.0")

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
    with tempfile.TemporaryDirectory(prefix="sapex_v4_parity_") as tmpd:
        cpp_bin = os.path.join(tmpd, "sapex_v4_cpp_driver")
        go_bin = os.path.join(tmpd, "sapex_v4_go_driver")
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
    assert len(c_lines) == len(g_lines) and len(c_lines) == 38, f"Snap count mismatch: {len(c_lines)} vs {len(g_lines)} (expected 38)"

    snaps = []
    for idx, (cl, gl) in enumerate(zip(c_lines, g_lines)):
        jc, jg = json.loads(cl), json.loads(gl)
        compare_vals(jc, jg, f"snap[{idx}]")
        snaps.append(jc)

    # Assert EVERY critical v4.0/v4.1 branch actually fired during parity verification (zero dead-branch illusions!)
    assert any(s["sbd"][1] >= 1 for s in snaps), "Active W_16 Lock-In confirmation never fired in parity trace"
    assert any(s["sbd"][3] >= 1 for s in snaps), "Active W_16 two-sided exoneration never fired in parity trace"
    assert any(s["sbd"][4] >= 1 for s in snaps), "SBD SBL avoidance never fired in parity trace"
    assert any(s["max_cl_nc"] >= 2 for s in snaps), "Cluster merge (n_c >= 2) never fired in parity trace"
    assert any(s["unk_f_min"] < 0.99 for s in snaps), "UnderpoweredUnknown RFC 6356/9438 coupling never fired in parity trace"
    assert any(v[3] == 1 for s in snaps for v in s["cc"].values()), "P3 wireless exoneration never fired in parity trace"
    assert any(s["p3_revokes"] >= 1 for s in snaps), "P3 wireless revocation never fired in parity trace"
    assert snaps[27]["p4_cnt"] >= 1 and snaps[28]["p4_cnt"] == 0, (
        f"P5->P4->P5 recovery never fired cleanly in Trace 10 (p4_cnt: {snaps[27]['p4_cnt']} -> {snaps[28]['p4_cnt']})"
    )
    assert any(v[2] == 1 for s in snaps for v in s["cc"].values()), "L4S Classic fallback never fired in parity trace"
    assert any(v[5] > 0.0 for s in snaps for v in s["cc"].values()), "Plane B handover reset never fired in parity trace"
    assert any(s["strat_n"] == 512 for s in snaps), "N>512 deterministic stratification never fired in parity trace"
    assert any(s["bw_upper_cnt"] >= 1 for s in snaps), "2-witness Min-Plus peeling never fired in parity trace"
    assert any(s["cbr_scale"] < 0.99 for s in snaps), "C5 circuit breaker never fired in parity trace"
    # v4.1 CE-10 non-vacuity assertions (Traces 11, 12, 13, 14):
    assert snaps[30]["soft_sbd"][0] >= 1, f"v4.1 Tier-A soft exoneration never fired in Trace 11: {snaps[30]['soft_sbd']}"
    assert snaps[31]["soft_sbd"][0] == 0 and snaps[31]["soft_sbd"][1] >= 1, (
        f"v4.1 multi-scale passive veto failed on shared Dest sawtooth in Trace 12: {snaps[31]['soft_sbd']}"
    )
    assert snaps[32]["soft_sbd"][0] >= 1 and snaps[33]["soft_sbd"][2] >= 1, (
        f"v4.1 continuous 1 s soft-lease revocation never fired in Trace 13: {snaps[32]['soft_sbd']} -> {snaps[33]['soft_sbd']}"
    )
    assert 0 in snaps[34]["ws"] and 25 in snaps[34]["ws"], (
        f"v4.1 multi-NIC hop-0 curation failed to select NIC-1 + NIC-2 in Trace 14: ws={snaps[34]['ws']}"
    )
    assert snaps[35]["soft_sbd"][0] == 0 and snaps[35]["soft_sbd"][1] >= 1, (
        f"v4.1 staggered-join tail-aligned passive veto failed in Trace 15: {snaps[35]['soft_sbd']}"
    )
    assert 1 in snaps[36]["ws"] and 2 in snaps[36]["ws"], (
        f"v4.1 Attack 6 downstream gem promotion failed in Trace 16: ws={snaps[36]['ws']}"
    )
    assert snaps[37]["sbd"][1] >= 1 and 0 in snaps[37]["ws"] and 2 in snaps[37]["ws"], (
        f"v4.1 Attack 7 Tier-A egress-diverse escape failed in Trace 17: sbd={snaps[37]['sbd']} ws={snaps[37]['ws']}"
    )

    print(f"[PASS] C++20 <-> Go SAPEX-NG v4.1 numeric parity VERIFIED across {len(c_lines)}/{len(c_lines)} snapshots (tol <= 1e-6)!")


def test_v4_parity():
    main()


if __name__ == "__main__":
    main()
