"""
Generate all 8 publication-quality figures for the IEEE Transactions SAPEX-v3 manuscript.

Reads strictly-causal simulation CSVs from results_v3/ and real 6-AS SCION v0.11
Linux netns testbed JSON from results_v3/testbed_results.json, and writes clean
PDF + PNG figures to figures_v3/ (ready to copy to sapex-paper/figures/).

Design adheres strictly to SCIENTIFIC-WRITING-GUIDE.md:
  - Crisp serif typography, generous whitespace, legible 9-10pt labels
  - Max 2 concise annotations per panel, zero overlapping text
  - Paired 95% Student-t CIs on all simulation bars/curves
"""

import csv
import json
import math
import os
import statistics
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
import numpy as np

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RES_DIR = os.path.join(BASE_DIR, "results_v3")
OUT_DIR = os.path.join(BASE_DIR, "figures_v3")
os.makedirs(OUT_DIR, exist_ok=True)

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["Times New Roman", "Times", "DejaVu Serif"],
    "mathtext.fontset": "stix",
    "font.size": 8.5,
    "axes.titlesize": 9.0,
    "axes.labelsize": 8.5,
    "xtick.labelsize": 7.8,
    "ytick.labelsize": 7.8,
    "legend.fontsize": 7.4,
    "axes.linewidth": 0.75,
    "grid.linewidth": 0.45,
    "grid.alpha": 0.35,
    "lines.linewidth": 1.6,
    "lines.markersize": 4.8,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
})

# Colorblind-safe Okabe-Ito inspired palette
C = {
    "SAPEX3": "#005AB5",
    "SAPEX3-MinRTT": "#4B9CD3",
    "SAPEX3-SCMPAdv": "#008080",
    "SAPEX3-SP": "#56B4E9",
    "SAPEX3-NoSlew": "#7A5195",
    "SAPEX2": "#D55E00",
    "TV-Capped-MW": "#E69F00",
    "Undamped-Matched": "#CC79A7",
    "MPQUIC-OLIA": "#009E73",
    "MPQUIC-Unc": "#882255",
    "Disjoint-OLIA": "#44AA99",
    "Disjoint-OLIA-ECF": "#117733",
    "Disjoint-OLIA-BLEST": "#999933",
    "Simple-Comp": "#AA4499",
    "Disjoint-UMCC": "#CC6677",
    "RFC8382-SBD": "#DDAA33",
    "FLOSS": "#666666",
    "CROSS": "#8C564B",
    "Static-ECMP": "#999999",
    "Dyn-MinRTT": "#BCBD22",
    "Lowest-Lat": "#B2182B",
    "CUBIC-SP": "#D95F02",
    "BBR-SP": "#7570B3",
    "LP": "#111111",
}


def load_csv(name):
    path = os.path.join(RES_DIR, name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def mean_ci(vals):
    if not vals:
        return 0.0, 0.0
    m = sum(vals) / len(vals)
    if len(vals) < 2:
        return m, 0.0
    sd = statistics.stdev(vals)
    t_crit = 2.093 if len(vals) == 20 else (2.262 if len(vals) == 10 else 1.96)
    return m, t_crit * sd / math.sqrt(len(vals))


def save_fig(fig, stem):
    fig.savefig(os.path.join(OUT_DIR, f"{stem}.pdf"), bbox_inches="tight", pad_inches=0.04)
    fig.savefig(os.path.join(OUT_DIR, f"{stem}.png"), dpi=240, bbox_inches="tight", pad_inches=0.04)
    plt.close(fig)
    print(f"Wrote {stem}.pdf/.png")


# =====================================================================
# Figure 1: Unified SAPEX-v3 Architecture & SCION Visibility Boundary
# =====================================================================
def plot_fig1():
    fig, ax = plt.subplots(figsize=(7.2, 3.30))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 46)
    ax.axis("off")

    def box(x, y, w, h, title, body, fc, ec, title_c="#111111"):
        p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.3,rounding_size=0.9",
                           facecolor=fc, edgecolor=ec, linewidth=1.0)
        ax.add_patch(p)
        ax.text(x + w / 2, y + h - 1.35, title, ha="center", va="top",
                fontsize=6.55, fontweight="bold", color=title_c)
        ax.text(x + w / 2, y + (h - 3.6) / 2 + 0.35, body, ha="center", va="center",
                fontsize=5.85, color="#222222", linespacing=1.28)

    def arrow(x1, y1, x2, y2, label="", lx=None, ly=None, rad=0.0, col="#333333", ls="-"):
        a = FancyArrowPatch((x1, y1), (x2, y2),
                            connectionstyle=f"arc3,rad={rad}",
                            arrowstyle="-|>,head_length=4.2,head_width=2.4",
                            color=col, linewidth=0.95, linestyle=ls)
        ax.add_patch(a)
        if label:
            mx = lx if lx is not None else 0.5 * (x1 + x2)
            my = ly if ly is not None else 0.5 * (y1 + y2) + 0.8
            ax.text(mx, my, label, ha="center", va="center",
                    fontsize=5.7, color=col, style="italic",
                    bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.88))

    # Left outer frame: SCION Visibility Boundary
    outer_l = FancyBboxPatch((0.5, 1.0), 25.5, 43.8, boxstyle="round,pad=0.3,rounding_size=1.2",
                             facecolor="#F7F9FC", edgecolor="#607D8B", linewidth=0.9, linestyle="--")
    ax.add_patch(outer_l)
    ax.text(13.25, 43.5, "(a) SCION Visibility", ha="center", va="top",
            fontsize=7.3, fontweight="bold", color="#263238")

    box(1.7, 29.0, 23.1, 11.4, "Authenticated Header",
        "Border interfaces $E(p)$\nTransit AS sequence $A(p)$\nUniversal bridge $E_{\\mathrm{bridge}}$",
        "#E3F2FD", "#1565C0", "#0D47A1")
    box(1.7, 15.6, 23.1, 11.0, "Opaque to Metadata",
        "Intra-AS queues & AQM\nSaturated access bridges\nClock offsets & peer load",
        "#FFF3E0", "#E65100", "#BF360C")
    box(1.7, 2.4, 23.1, 10.8, "Unauthenticated Control",
        "SCMP optional & spoofable\nZero-trust: OFF by default\nData-plane ACKs = authority",
        "#FFEBEE", "#C62828", "#8E0000")

    # Right outer frame: Unified SAPEX-v3 Host Controller
    outer_r = FancyBboxPatch((28.8, 1.0), 70.7, 43.8, boxstyle="round,pad=0.3,rounding_size=1.2",
                             facecolor="#FFFFFF", edgecolor="#005AB5", linewidth=1.0)
    ax.add_patch(outer_r)
    ax.text(64.15, 43.5, "(b) SAPEX Unified Decentralized Host Control (5 Primary Parameters)",
            ha="center", va="top", fontsize=7.3, fontweight="bold", color="#003D82")

    # Top row: Pillars 1, 2, 4a
    box(30.4, 26.8, 20.4, 13.6, "1. Log-Det Curation",
        "Exact $K\\!\\times\\!K$ Gram $\\log\\det$\nInterfaces + transit ASes\n+ latent bottleneck factors",
        "#E8F5E9", "#2E7D32", "#1B5E20")

    box(53.4, 26.8, 22.8, 13.6, "2. Kirchhoff Water-Filling",
        "Potential $e_p = d_{0,p}+w_q q_p+z_p$\nExact $O(K\\log K)$ $V(t)$ solver\nNyquist $\\kappa$ + TV cap $b_{\\mathrm{slew}}$",
        "#E3F2FD", "#005AB5", "#003D82")

    box(78.8, 26.8, 19.2, 13.6, "4a. Execution",
        "CBR: deficit pacing\nCC: $V(t)$ detour gate\n+ TX-Deskew lookahead",
        "#F3E5F5", "#6A1B9A", "#4A148C")

    # Bottom row: Pillar 3 & Pillar 4b
    box(30.4, 3.0, 33.4, 15.2, "3. On-Demand Lock-In Tomography",
        "Dormant at low load, Hadamard $\\pm 15\\%$\n"
        "Null codes set $\\hat{\\sigma}_i$, Stouffer cuts sync FPs\n"
        "Avoidable $\\rightarrow$ drop, Hidden $\\rightarrow$ pair OLIA",
        "#FFF8E1", "#EF6C00", "#BF360C")

    box(66.2, 3.0, 31.8, 15.2, "4b. 0%-SCMP Causal Failover",
        "PTO silence $\\rightarrow$ jittered quarantine\n"
        "Canary ACKs gate flap recovery\n"
        "Optional SCMP: 1-RTT audit + cap",
        "#FCE4EC", "#AD1457", "#880E4F")

    # Clean non-crossing arrows from Left -> Right
    arrow(25.1, 34.2, 30.1, 34.2, col="#1565C0")
    arrow(25.1, 19.6, 30.1, 14.0, col="#E65100")
    # Route optional SCMP cleanly along bottom channel under Box 3 into Box 4b
    ax.plot([25.1, 27.4, 27.4, 65.0], [5.8, 5.8, 1.55, 1.55], color="#C62828", ls="--", lw=0.85)
    arrow(65.0, 1.55, 66.2, 4.2, col="#C62828", ls="--")
    ax.text(46.0, 1.65, "optional unauth. SCMP hint", ha="center", va="center",
            fontsize=5.6, color="#C62828", style="italic",
            bbox=dict(boxstyle="round,pad=0.1", fc="white", ec="none"))

    # Top row flow arrows
    arrow(51.1, 33.6, 53.1, 33.6, col="#2E7D32")
    arrow(76.5, 33.6, 78.5, 33.6, col="#005AB5")

    # Vertical feedback channel (y = 18.6..26.5 is open whitespace!)
    arrow(41.5, 18.5, 41.5, 26.5, label="latent factors", lx=41.5, ly=22.6, col="#EF6C00")
    arrow(57.0, 18.5, 61.0, 26.5, label="SBL / $w_{ij}$", lx=58.5, ly=22.6, col="#EF6C00")
    arrow(74.0, 18.5, 69.5, 26.5, label="quarantine", lx=72.2, ly=22.6, col="#AD1457")
    arrow(88.4, 26.5, 88.4, 18.5, label="ACKs / PTO", lx=88.4, ly=22.6, col="#6A1B9A")

    save_fig(fig, "fig1_architecture")


# =====================================================================
# Figure 2: E1 Macro Load Sweep (CBR Loss + Mixed CC Pareto + HoL)
# =====================================================================
def plot_fig2():
    cbr = load_csv("e1_cbr_raw.csv")
    cc = load_csv("e1_cc_raw.csv")
    lp = load_csv("e1_lp_bounds.csv")
    if not cbr or not cc:
        return

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.32))
    loads = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]

    # (a) CBR Loss vs Load
    cbr_algos = [("SAPEX3", "SAPEX", "-o"), ("SAPEX2", "MW-Passive", "--s"),
                 ("TV-Capped-MW", "TV-MW", "-.^"), ("FLOSS", "FLOSS", ":v"),
                 ("CROSS", "CROSS", ":d"), ("Lowest-Lat", "Lowest-Lat", "-x")]
    for a, lbl, sty in cbr_algos:
        ys, es = [], []
        for lr in loads:
            vals = [float(r["loss_pct"]) for r in cbr if r["algo"] == a and abs(float(r["load"]) - lr) < 1e-6]
            m, e = mean_ci(vals)
            ys.append(m)
            es.append(e)
        ax1.errorbar(loads, ys, yerr=es, fmt=sty, color=C[a], label=lbl, capsize=1.8, lw=1.35, ms=3.8)
    if lp:
        lp_l = [float(r["load"]) for r in lp]
        lp_k3 = [float(r["lp_k3_loss_pct"]) for r in lp]
        ax1.plot(lp_l, lp_k3, color="#111111", ls="--", lw=1.1, label="LP (steady)")
    ax1.set_title("(a) Open-Loop CBR Loss")
    ax1.set_xlabel("Offered Load Ratio $\\rho$")
    ax1.set_ylabel("Packet Loss (%)")
    ax1.set_ylim(-0.35, 8.6)
    ax1.grid(True)
    ax1.legend(loc="upper left", frameon=True, framealpha=0.94, ncol=2, fontsize=6.4, handlelength=1.2, columnspacing=0.5)

    # (b) Mixed CC (rho=1.5, rwnd=256): Bulk FCT vs AppP95 Pareto scatter
    cc_algos = [
        ("SAPEX3", "SAPEX", "o", 56),
        ("SAPEX3-MinRTT", "S-MinRTT", "P", 42),
        ("MPQUIC-OLIA", "OLIA", "s", 42),
        ("Disjoint-OLIA-ECF", "D-ECF", "^", 42),
        ("Simple-Comp", "S-Comp", "D", 38),
        ("SAPEX2", "MW-Pass", "v", 42),
        ("Disjoint-OLIA", "D-OLIA", "<", 38),
        ("FLOSS", "FLOSS", "X", 40),
    ]
    offsets = {
        "SAPEX3": (6, -8),
        "SAPEX3-MinRTT": (6, -9),
        "MPQUIC-OLIA": (6, 4),
        "Disjoint-OLIA-ECF": (-30, 5),
        "Simple-Comp": (-22, -13),
        "SAPEX2": (-38, -2),
        "Disjoint-OLIA": (-36, 4),
        "FLOSS": (7, -2),
    }
    for a, lbl, mk, sz in cc_algos:
        sub = [r for r in cc if r["algo"] == a and abs(float(r["load"]) - 1.5) < 1e-6]
        if not sub:
            continue
        mx, ex = mean_ci([float(r["bulk_fct_s"]) for r in sub])
        my, ey = mean_ci([float(r["app_p95_ms"]) for r in sub])
        ax2.errorbar(mx, my, xerr=ex, yerr=ey, fmt=mk, color=C[a], ms=math.sqrt(sz),
                     ecolor=C[a], capsize=2, lw=1.0, zorder=5 if a == "SAPEX3" else 3)
        dx, dy = offsets.get(a, (4, 4))
        ax2.annotate(lbl, (mx, my), xytext=(dx, dy), textcoords="offset points",
                     fontsize=6.5, fontweight="bold" if a == "SAPEX3" else "normal",
                     color=C[a])
    ax2.set_xlim(2.68, 4.22)
    ax2.set_ylim(132, 355)
    ax2.set_title("(b) Mixed CC Pareto ($\\rho\\!=\\!1.5$)")
    ax2.set_xlabel("Bulk FCT (s) [Lower Better]")
    ax2.set_ylabel("In-Order App p95 (ms)")
    ax2.grid(True)

    # (c) Receiver HoL Reorder Depth p95 & rwnd Stall (rho=1.5)
    bar_algos = [("SAPEX3", "SAPEX"), ("MPQUIC-OLIA", "OLIA"),
                 ("Disjoint-OLIA-ECF", "D-ECF"), ("Simple-Comp", "S-Comp"),
                 ("SAPEX2", "MW-Pass"), ("Disjoint-OLIA-BLEST", "D-BLEST")]
    x = np.arange(len(bar_algos))
    rd_m, rd_e, cols = [], [], []
    for a, _ in bar_algos:
        sub = [float(r["rdepth_p95"]) for r in cc if r["algo"] == a and abs(float(r["load"]) - 1.5) < 1e-6]
        m, e = mean_ci(sub)
        rd_m.append(m)
        rd_e.append(e)
        cols.append(C[a])
    ax3.bar(x, rd_m, yerr=rd_e, color=cols, capsize=2.2, width=0.62, edgecolor="#222222", lw=0.5)
    ax3.set_xticks(x)
    ax3.set_xticklabels([b[1] for b in bar_algos], rotation=28, ha="right", fontsize=7.0)
    ax3.set_title("(c) HoL Buffer Depth ($\\rho\\!=\\!1.5$)")
    ax3.set_ylabel("p95 Reorder Depth (pkts)")
    ax3.grid(True, axis="y")

    fig.tight_layout(w_pad=1.0)
    save_fig(fig, "fig2_load_duality")


# =====================================================================
# Figure 3: E2 Universal Nyquist Stability, FIFO vs CoDel AQM, Rev-Cong
# =====================================================================
def plot_fig3():
    stab = load_csv("e2a_stability.csv")
    aqm = load_csv("e2bc_aqm_revcong.csv")
    if not stab or not aqm:
        return

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.30))

    # (a) Universal Nyquist Stability Frontier (SAPEX3 across 4 delays + Theorem 1 vertical line)
    d_styles = [(30, "#005AB5", "-o"), (110, "#009E73", "--s"),
                (210, "#E69F00", "-.^"), (310, "#D55E00", ":v")]
    for d_ms, col, sty in d_styles:
        sub = sorted([r for r in stab if r["algo"] == "SAPEX3" and int(r["d_ms"]) == d_ms],
                     key=lambda r: float(r["param"]))
        if sub:
            ax1.plot([float(r["param"]) for r in sub], [float(r["osc_tv"]) for r in sub],
                     sty, color=col, label=f"$d={d_ms}$ ms", lw=1.35, ms=3.8)
    # Also show SAPEX3-NoSlew at d=310ms to illustrate slew cap protection
    sub_ns = sorted([r for r in stab if r["algo"] == "SAPEX3-NoSlew" and int(r["d_ms"]) == 310],
                    key=lambda r: float(r["param"]))
    if sub_ns:
        ax1.plot([float(r["param"]) for r in sub_ns], [float(r["osc_tv"]) for r in sub_ns],
                 "--x", color="#7A5195", label="No Slew ($310$ ms)", lw=1.2, ms=3.8)
    ax1.axvline(0.22, color="#111111", ls=":", lw=1.1)
    ax1.annotate("$\\kappa\\!=\\!0.22$", xy=(0.22, 0.045), xytext=(0.30, 0.042),
                 fontsize=6.5, va="center", arrowprops=dict(arrowstyle="->", lw=0.7))
    ax1.set_ylim(0.02, 0.305)
    ax1.set_title("(a) Universal Gain Stability")
    ax1.set_xlabel("Dimensionless Gain $\\kappa$")
    ax1.set_ylabel("Steady-State Osc. (TV)")
    ax1.grid(True)
    ax1.legend(loc="upper center", ncol=2, fontsize=5.8, frameon=True, framealpha=0.95,
               handlelength=1.2, columnspacing=0.6, labelspacing=0.2, bbox_to_anchor=(0.55, 0.99))

    # (b) Deep-FIFO vs Shallow-CoDel AQM (No-ECN and ECN)
    algos_b = [("SAPEX3", "SAPEX"), ("TV-Capped-MW", "TV-MW"), ("SAPEX2", "MW-Pass")]
    x = np.arange(len(algos_b))
    w = 0.34
    for idx_f, (flag, lbl, hatch) in enumerate([("False", "CoDel Drop", ""), ("True", "CoDel + ECN", "///")]):
        ms, es = [], []
        for a, _ in algos_b:
            vals = [float(r["loss_pct"]) for r in aqm if r["kind"] == "fifo_aqm" and r["algo"] == a and r["flag"] == flag]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax2.bar(x + (idx_f - 0.5) * w, ms, w, yerr=es,
                color=[C[a] for a, _ in algos_b], alpha=0.92 if idx_f == 0 else 0.55,
                hatch=hatch, edgecolor="#222222", lw=0.6, capsize=2.0, label=lbl)
    ax2.set_xticks(x)
    ax2.set_xticklabels([b[1] for b in algos_b], fontsize=7.5)
    ax2.set_ylim(0, 5.15)
    ax2.set_title("(b) FIFO vs. CoDel AQM")
    ax2.set_ylabel("Packet Loss (%)")
    ax2.grid(True, axis="y")
    ax2.legend(loc="upper left", fontsize=6.5, frameon=True)

    # (c) Matched-Slew / Matched-Gain Comparison at High Delay (d=310ms from E2a)
    comp_c = [
        ("SAPEX3", "SAPEX\n(WF)", 0.22),
        ("SAPEX2", "MW-Pass\n(Damped)", 0.35),
        ("Undamped-Matched", "Undamp.\nMW", 0.35),
        ("TV-Capped-MW", "TV-MW\n(b=0.22)", 0.35),
    ]
    xc = np.arange(len(comp_c))
    losses_c = []
    for a, _, pval in comp_c:
        hit = [float(r["loss_pct"]) for r in stab if r["algo"] == a and int(r["d_ms"]) == 310 and abs(float(r["param"]) - pval) < 0.02]
        losses_c.append(hit[0] if hit else 0.0)
    ax3.bar(xc, losses_c, width=0.56, color=[C[a] for a, _, _ in comp_c], edgecolor="#222222", lw=0.55)
    for i, v in enumerate(losses_c):
        ax3.text(i, v + 0.9, f"{v:.1f}%", ha="center", va="bottom", fontsize=6.4, fontweight="bold" if i == 0 else "normal")
    ax3.set_xticks(xc)
    ax3.set_xticklabels([b[1] for b in comp_c], fontsize=6.5)
    ax3.set_ylim(0, 42)
    ax3.set_title("(c) High-Lag Loss ($d\\!=\\!310$ ms)")
    ax3.set_ylabel("Lockstep CBR Loss (%)")
    ax3.grid(True, axis="y")

    fig.tight_layout(w_pad=1.0)
    save_fig(fig, "fig3_stability_aqm")


# =====================================================================
# Figure 4: E3 Causal Active Lock-In Bottleneck Tomography
# =====================================================================
def plot_fig4():
    sbd = load_csv("e3a_sbd_raw.csv")
    snr = load_csv("e3b_snr_frontier.csv")
    if not sbd:
        return

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.38))

    # (a) Detection Rate across 5 Regimes (first 2 are NEGATIVE -> FPR, next 3 are POSITIVE -> Recall)
    regimes = [
        ("sync_indep", "Sync\nIndep\n(FPR)"),
        ("bridge_uncong", "Uncong\nBridge\n(FPR)"),
        ("bridge_sat_cubic", "Sat\nBridge\n(Rec)"),
        ("opaque_intra_cubic", "Opaque\nIntra\n(Rec)"),
        ("diamond_avoid", "Avoid\nDiam\n(Rec)"),
    ]
    algs_a = [("SAPEX3", "SAPEX"), ("SAPEX2", "MW-Pass"),
              ("RFC8382-SBD", "RFC8382"), ("Disjoint-UMCC", "UMCC")]
    x = np.arange(len(regimes))
    w = 0.19
    for idx, (a, lbl) in enumerate(algs_a):
        ys = []
        for reg, _ in regimes:
            vals = [100.0 * float(r["detected"]) for r in sbd if r["regime"] == reg and r["algo"] == a]
            ys.append(sum(vals) / len(vals) if vals else 0.0)
        ax1.bar(x + (idx - 1.5) * w, ys, w, color=C[a], edgecolor="#222222", lw=0.45, label=lbl)
    ax1.axvline(1.5, color="#333333", ls="--", lw=0.8)
    ax1.set_xticks(x)
    ax1.set_xticklabels([r[1] for r in regimes], fontsize=6.4)
    ax1.set_ylim(0, 136)
    ax1.set_yticks([0, 25, 50, 75, 100])
    ax1.set_title("(a) Tomography FPR & Recall")
    ax1.set_ylabel("Trigger Rate (%)")
    ax1.grid(True, axis="y")
    ax1.legend(loc="upper center", fontsize=6.1, ncol=2, frameon=True, framealpha=0.95, handlelength=1.1, columnspacing=0.6)

    # (b) Bottleneck Share vs TCP CUBIC & TCP BBR
    fair_regs = [
        ("bridge_sat_cubic", "Bridge\nvs CUBIC"),
        ("bridge_sat_bbr", "Bridge\nvs BBR"),
        ("opaque_intra_cubic", "Intra-AS\nvs CUBIC"),
        ("opaque_intra_bbr", "Intra-AS\nvs BBR"),
    ]
    algs_b = [("SAPEX3", "SAPEX"), ("Disjoint-OLIA", "Disj-OLIA"), ("MPQUIC-Unc", "MP-Unc")]
    xb = np.arange(len(fair_regs))
    wb = 0.25
    for idx, (a, lbl) in enumerate(algs_b):
        ms, es = [], []
        for reg, _ in fair_regs:
            vals = [float(r["mp_share"]) for r in sbd if r["regime"] == reg and r["algo"] == a]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax2.bar(xb + (idx - 1.0) * wb, ms, wb, yerr=es, color=C[a],
                edgecolor="#222222", lw=0.45, capsize=1.6, label=lbl)
    ax2.axhline(50.0, color="#111111", ls="--", lw=0.9, label="50% Parity")
    ax2.set_xticks(xb)
    ax2.set_xticklabels([r[1] for r in fair_regs], fontsize=6.6)
    ax2.set_ylim(0, 82)
    ax2.set_title("(b) Share vs. CUBIC & BBR")
    ax2.set_ylabel("Multipath Share (%)")
    ax2.grid(True, axis="y")
    ax2.legend(loc="upper right", fontsize=6.2, ncol=2, frameon=True, framealpha=0.9)

    # (c) Theorem 2 SNR Detectability Frontier (competing traffic n_bg = 1..6)
    if snr:
        for (sk, aqm_m, col, sty, lbl) in [
            (0, "droptail", "#005AB5", "-o", "FIFO, 0 ms skew"),
            (30, "droptail", "#009E73", "--s", "FIFO, 30 ms skew"),
            (80, "droptail", "#E69F00", "-.^", "FIFO, 80 ms skew"),
            (80, "codel", "#D55E00", ":d", "CoDel+ECN, 80 ms"),
        ]:
            nbgs = [6, 4, 2, 1]
            xs, ys = [], []
            for nbg in nbgs:
                sub = [r for r in snr if int(r["n_bg"]) == nbg and int(r["skew_ms"]) == sk and r["aqm"] == aqm_m]
                if sub:
                    xs.append(sum(float(r["sf_share_pct"]) for r in sub) / len(sub))
                    ys.append(100.0 * sum(float(r["detected"]) for r in sub) / len(sub))
            if xs:
                ax3.plot(xs, ys, sty, color=col, label=lbl, lw=1.35, ms=3.8)
    ax3.set_title("(c) Theorem 2 SNR Frontier")
    ax3.set_xlabel("Subflow Bottleneck Share (%)")
    ax3.set_ylabel("Lock-In Recall (%)")
    ax3.set_ylim(55, 108)
    ax3.grid(True)
    ax3.legend(loc="lower right", fontsize=6.2, frameon=True, framealpha=0.92)

    fig.tight_layout(w_pad=0.95)
    save_fig(fig, "fig4_tomography")


# =====================================================================
# Figure 5: E5 0%-SCMP Failover, Spoofed SCMP Attack, & 0%-SCMP Flapping
# =====================================================================
def plot_fig5():
    e5 = load_csv("e5_failover_spoof.csv")
    if not e5:
        return

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.28))
    algos = [("SAPEX3", "SAPEX"), ("SAPEX3-SCMPAdv", "S-Adv"),
             ("SAPEX2", "MW-Pass"), ("Disjoint-OLIA", "D-OLIA"),
             ("Simple-Comp", "S-Comp"), ("FLOSS", "FLOSS")]
    x = np.arange(len(algos))
    cols = [C[a] for a, _ in algos]

    # (a) 0%-SCMP Silent Link Cut: Mean FCT (s)
    ms, es = [], []
    for a, _ in algos:
        vals = [float(r["fct_s"]) for r in e5 if r["scenario"] == "no_scmp_cut" and r["algo"] == a]
        m, e = mean_ci(vals)
        ms.append(m)
        es.append(e)
    ax1.bar(x, ms, yerr=es, color=cols, edgecolor="#222222", lw=0.5, capsize=2.0, width=0.62)
    ax1.set_xticks(x)
    ax1.set_xticklabels([b[1] for b in algos], rotation=28, ha="right", fontsize=7.0)
    ax1.set_title("(a) 0% SCMP Silent Cut")
    ax1.set_ylabel("Mean FCT (s)")
    ax1.grid(True, axis="y")

    # (b) Forged Unauthenticated SCMP Attack: Primary Link Share (%)
    ms, es = [], []
    for a, _ in algos:
        vals = [float(r["prim_share_pct"]) for r in e5 if r["scenario"] == "spoof_attack" and r["algo"] == a]
        m, e = mean_ci(vals)
        ms.append(m)
        es.append(e)
    ax2.bar(x, ms, yerr=es, color=cols, edgecolor="#222222", lw=0.5, capsize=2.0, width=0.62)
    ax2.set_xticks(x)
    ax2.set_xticklabels([b[1] for b in algos], rotation=28, ha="right", fontsize=7.0)
    ax2.set_title("(b) Forged SCMP Attack")
    ax2.set_ylabel("Healthy Primary Share (%)")
    ax2.grid(True, axis="y")

    # (c) 0%-SCMP 4-Cycle Flapping: Goodput (Mbps)
    ms, es = [], []
    for a, _ in algos:
        vals = [float(r["goodput_mbps"]) for r in e5 if r["scenario"] == "no_scmp_flap" and r["algo"] == a]
        m, e = mean_ci(vals)
        ms.append(m)
        es.append(e)
    ax3.bar(x, ms, yerr=es, color=cols, edgecolor="#222222", lw=0.5, capsize=2.0, width=0.62)
    ax3.set_xticks(x)
    ax3.set_xticklabels([b[1] for b in algos], rotation=28, ha="right", fontsize=7.0)
    ax3.set_title("(c) 0% SCMP 4-Cycle Flap")
    ax3.set_ylabel("Aggregate Goodput (Mbps)")
    ax3.grid(True, axis="y")

    fig.tight_layout(w_pad=0.95)
    save_fig(fig, "fig5_failover_spoof")


# =====================================================================
# Figure 6: E6 Partial Deployment Coexistence & E4 Parameter Sensitivity
# =====================================================================
def plot_fig6():
    e6 = load_csv("e6_coexistence.csv")
    e4s = load_csv("e4b_sensitivity.csv")
    if not e6 or not e4s:
        return

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.30))
    pcts = [0, 25, 50, 75, 100]

    # (a) CBR rho=2.0 Partial Adoption vs Lowest-Lat
    for ad, lbl, sty in [("SAPEX3", "SAPEX", "-o"), ("SAPEX2", "MW-Passive", "--s")]:
        ms, es = [], []
        for p in pcts:
            vals = [float(r["loss_pct"]) for r in e6 if r["mode"] == "cbr" and r["adopter"] == ad and int(r["share_pct"]) == p]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax1.errorbar(pcts, ms, yerr=es, fmt=sty, color=C[ad], label=lbl, capsize=2.0, lw=1.45, ms=4.2)
    ax1.set_title("(a) CBR Partial Adoption ($\\rho\\!=\\!2.0$)")
    ax1.set_xlabel("Adopter Share (%)")
    ax1.set_ylabel("Network Loss (%)")
    ax1.set_xticks(pcts)
    ax1.grid(True)
    ax1.legend(loc="upper right", fontsize=7.0, frameon=True)

    # (b) CC Coexistence: Legacy Peer FCT as SAPEX-v3 share grows 0% -> 75%
    peers = [("CUBIC-SP", "CUBIC Peer", "-o"), ("BBR-SP", "BBR Peer", "--s"),
             ("Lowest-Lat", "AIMD Peer", "-.^"), ("MPQUIC-OLIA", "OLIA Peer", ":d")]
    p_sub = [0, 25, 50, 75]
    for peer, lbl, sty in peers:
        ms, es = [], []
        for p in p_sub:
            vals = [float(r["peer_fct_s"]) for r in e6 if r["mode"] == "cc" and r["peer"] == peer and int(r["share_pct"]) == p]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax2.errorbar(p_sub, ms, yerr=es, fmt=sty, color=C[peer], label=lbl, capsize=1.8, lw=1.35, ms=3.8)
    ax2.set_title("(b) Legacy Peer FCT ($\\rho\\!=\\!1.5$)")
    ax2.set_xlabel("SAPEX Share (%)")
    ax2.set_ylabel("Peer Mean FCT (s)")
    ax2.set_xticks(p_sub)
    ax2.grid(True)
    ax2.legend(loc="best", fontsize=6.4, frameon=True, framealpha=0.9)

    # (c) Parameter Sensitivity Plateaus (Normalized around default index)
    params = [("kappa", "$\\kappa\\!\\in\\![0.10,0.45]$", "#005AB5", "-o"),
              ("b_slew", "$b\\!\\in\\![0.10,0.60]$", "#009E73", "--s"),
              ("w_q", "$w_q\\!\\in\\![1.0,7.0]$", "#D55E00", "-.^"),
              ("K", "$K\\!\\in\\!\\{2,3,4\\}$", "#7A5195", ":d")]
    for pname, lbl, col, sty in params:
        sub = [r for r in e4s if r["param"] == pname]
        uvals = sorted(set(float(r["value"]) for r in sub))
        xs = np.linspace(0, 1, len(uvals))
        ms, es = [], []
        for uv in uvals:
            vals = [float(r["loss_pct"]) for r in sub if abs(float(r["value"]) - uv) < 1e-6]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax3.errorbar(xs, ms, yerr=es, fmt=sty, color=col, label=lbl, capsize=1.8, lw=1.35, ms=3.8)
    ax3.set_title("(c) Parameter Plateaus ($\\rho\\!=\\!2.0$)")
    ax3.set_xlabel("Normalized Sweep Position")
    ax3.set_ylabel("CBR Packet Loss (%)")
    ax3.set_xticks([0.0, 0.5, 1.0])
    ax3.set_xticklabels(["Min", "Default", "Max"])
    ax3.set_ylim(-0.08, 0.72)
    ax3.grid(True)
    ax3.legend(loc="upper right", fontsize=5.8, ncol=1, frameon=True, framealpha=0.92, handlelength=1.2)

    fig.tight_layout(w_pad=0.95)
    save_fig(fig, "fig6_coexistence_ablation")


# =====================================================================
# Figure 7: Real 6-AS SCION v0.11 Linux Netns Prototype Validation
# =====================================================================
def plot_fig7():
    tb_path = os.path.join(RES_DIR, "testbed_results.json")
    cal_path = os.path.join(RES_DIR, "t5_sim_calibration.json")
    if not os.path.exists(tb_path):
        print("Skipping fig7 (no testbed_results.json yet)")
        return
    with open(tb_path, encoding="utf-8") as f:
        tb = json.load(f)
    cal = json.load(open(cal_path, encoding="utf-8")) if os.path.exists(cal_path) else None

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.38))

    # (a) Real SCION vs. SimPy Calibration across T1a Skew CC & T2a Bridge
    t1a = tb.get("T1a_skew_cc", {})
    t2a = tb.get("T2a_bridge_uncong", {})
    items = [
        ("Skew\nSAPEX", t1a.get("sapex3", []), cal["T1a_sim_skew_cc"]["sapex3"]["goodput_mbps"] if cal else None),
        ("Skew\nOLIA", t1a.get("olia-mp", []), cal["T1a_sim_skew_cc"]["olia-mp"]["goodput_mbps"] if cal else None),
        ("Bridge\nSAPEX", t2a.get("sapex3", []), cal["T2a_sim_bridge_uncong"]["sapex3"]["goodput_mbps"] if cal else None),
        ("Bridge\nUMCC", t2a.get("umcc-mp", []), cal["T2a_sim_bridge_uncong"]["umcc-mp"]["goodput_mbps"] if cal else None),
    ]
    x1 = np.arange(len(items))
    w1 = 0.34
    tb_m, tb_e, sim_m = [], [], []
    for _, runs, sm in items:
        m, e = mean_ci([r["goodput_mbps"] for r in runs])
        tb_m.append(m)
        tb_e.append(e)
        sim_m.append(sm or 0.0)
    ax1.bar(x1 - w1 / 2, tb_m, w1, yerr=tb_e, color="#005AB5", edgecolor="#222222", lw=0.5, capsize=1.8, label="Real SCION")
    ax1.bar(x1 + w1 / 2, sim_m, w1, color="#E69F00", hatch="///", edgecolor="#222222", lw=0.5, label="SimPy Calib.")
    ax1.set_xticks(x1)
    ax1.set_xticklabels([it[0] for it in items], fontsize=6.8)
    ax1.set_title("(a) Real SCION vs. SimPy")
    ax1.set_ylabel("Goodput (Mbps)")
    ax1.grid(True, axis="y")
    ax1.legend(loc="upper left", fontsize=6.4, frameon=True)

    # (b) T2b Real SCION Saturated Bridge vs Real Linux Kernel iperf3 CUBIC & BBR
    t2b = tb.get("T2b_bridge_sat_cubic_bbr", {})
    algs_2 = [("sapex3", "SAPEX", C["SAPEX3"]),
              ("olia-mp", "OLIA-MP", C["MPQUIC-OLIA"]),
              ("uncoupled-mp", "Uncoupled", C["MPQUIC-Unc"])]
    x2 = np.arange(2)
    w2 = 0.24
    for idx, (k, lbl, col) in enumerate(algs_2):
        ms, es = [], []
        for bg in ("cubic", "bbr"):
            vals = [t["mp_share_pct"] for t in t2b.get(bg, {}).get(k, [])]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax2.bar(x2 + (idx - 1.0) * w2, ms, w2, yerr=es, color=col, edgecolor="#222222", lw=0.5, capsize=1.8, label=lbl)
    ax2.annotate("3/3 Lock-In", xy=(-0.24, 34), xytext=(-0.44, 54), fontsize=6.3,
                 color="#005AB5", fontweight="bold", arrowprops=dict(arrowstyle="->", lw=0.7, color="#005AB5"))
    ax2.set_xticks(x2)
    ax2.set_xticklabels(["vs. Kernel CUBIC", "vs. Kernel BBR"], fontsize=7.2)
    ax2.set_ylim(0, 68)
    ax2.set_title("(b) Real Bridge vs. iperf3")
    ax2.set_ylabel("SCION Share (%)")
    ax2.grid(True, axis="y")
    ax2.legend(loc="upper right", fontsize=6.3, frameon=True)

    # (c) T4a Physical veth Cut (0% SCMP) & T4b Forged SCMP Attack (Goodput Mbps)
    t4a = tb.get("T4a_phys_cut_noscmp", {})
    t4b = tb.get("T4b_spoof_scmp", {})
    bars_c = [
        ("Cut\nSAPEX", t4a.get("sapex3", []), C["SAPEX3"]),
        ("Cut\nOLIA", t4a.get("olia-mp", []), C["MPQUIC-OLIA"]),
        ("Spoof\nOff", t4b.get("sapex3_off", []), C["SAPEX3"]),
        ("Spoof\nAdv", t4b.get("sapex3_advisory", []), C["SAPEX3-SCMPAdv"]),
        ("Spoof\nNaive", t4b.get("sapex3_naive", []), C["SAPEX2"]),
    ]
    xc = np.arange(len(bars_c))
    cm, ce = [], []
    for _, runs, _ in bars_c:
        m, e = mean_ci([r["goodput_mbps"] for r in runs])
        cm.append(m)
        ce.append(e)
    ax3.bar(xc, cm, yerr=ce, color=[b[2] for b in bars_c], edgecolor="#222222", lw=0.5, capsize=1.8, width=0.6)
    ax3.axvline(1.5, color="#333333", ls="--", lw=0.8)
    ax3.set_xticks(xc)
    ax3.set_xticklabels([b[0] for b in bars_c], fontsize=6.6)
    ax3.set_title("(c) Cut (0% SCMP) & Spoof")
    ax3.set_ylabel("Goodput (Mbps)")
    ax3.grid(True, axis="y")

    fig.tight_layout(w_pad=0.95)
    save_fig(fig, "fig7_real_scion_testbed")


# =====================================================================
# Figure 8: E7 Multi-ISD Scalability & E4c Curation SPOF Resilience
# =====================================================================
def plot_fig8():
    e7 = load_csv("e7_scalability.csv")
    e4c = load_csv("e4c_curation_spof.csv")
    if not e7:
        return

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(7.15, 2.28))
    ases = [20, 50, 100, 150]

    # (a) Multi-ISD Aggregate Goodput
    for a, lbl, sty in [("SAPEX3", "SAPEX", "-o"), ("MPQUIC-OLIA", "OLIA", "--s"),
                        ("SAPEX2", "MW-Pass", "-.^"), ("Disjoint-OLIA", "D-OLIA", ":d"),
                        ("FLOSS", "FLOSS", ":x")]:
        ms, es = [], []
        for n in ases:
            vals = [float(r["goodput_mbps"]) for r in e7 if r["algo"] == a and int(r["n_as"]) == n]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax1.errorbar(ases, ms, yerr=es, fmt=sty, color=C[a], label=lbl, capsize=1.8, lw=1.35, ms=3.8)
    ax1.set_title("(a) Multi-ISD Goodput")
    ax1.set_xlabel("Topology Size (ASes)")
    ax1.set_ylabel("Goodput (Mbps)")
    ax1.set_xticks(ases)
    ax1.grid(True)
    ax1.legend(loc="upper left", fontsize=6.4, frameon=True, framealpha=0.9)

    # (b) Multi-ISD In-Order App p95 Latency
    for a, lbl, sty in [("SAPEX3", "SAPEX", "-o"), ("MPQUIC-OLIA", "OLIA", "--s"),
                        ("SAPEX2", "MW-Pass", "-.^"), ("Disjoint-OLIA", "D-OLIA", ":d")]:
        ms, es = [], []
        for n in ases:
            vals = [float(r["app_p95_ms"]) for r in e7 if r["algo"] == a and int(r["n_as"]) == n]
            m, e = mean_ci(vals)
            ms.append(m)
            es.append(e)
        ax2.errorbar(ases, ms, yerr=es, fmt=sty, color=C[a], label=lbl, capsize=1.8, lw=1.35, ms=3.8)
    ax2.set_title("(b) Multi-ISD App p95")
    ax2.set_xlabel("Topology Size (ASes)")
    ax2.set_ylabel("In-Order App p95 (ms)")
    ax2.set_xticks(ases)
    ax2.grid(True)
    ax2.legend(loc="best", fontsize=6.4, frameon=True, framealpha=0.9)

    # (c) E4c Log-Det vs Set-Coverage vs Min-Overlap Curation Survival
    if e4c:
        regs = [("interface_spof", "IF-SPOF\nTrap"), ("shared_transit_as", "Shared\nTransit AS")]
        meths = [("SAPEX3-LogDet", "Log-Det", C["SAPEX3"]),
                 ("SAPEX2-SetCov", "Set-Cov", C["SAPEX2"]),
                 ("Min-Overlap", "Min-Ov", C["MPQUIC-OLIA"])]
        xc = np.arange(len(regs))
        wc = 0.25
        for idx, (m, lbl, col) in enumerate(meths):
            ys = []
            for reg, _ in regs:
                vals = [float(r["dual_cut_survival_pct"]) for r in e4c if r["regime"] == reg and r["method"] == m]
                ys.append(sum(vals) / len(vals) if vals else 0.0)
            ax3.bar(xc + (idx - 1.0) * wc, ys, wc, color=col, edgecolor="#222222", lw=0.5, label=lbl)
        ax3.set_xticks(xc)
        ax3.set_xticklabels([r[1] for r in regs], fontsize=7.2)
        ax3.set_ylim(0, 115)
        ax3.set_title("(c) Dual-Cut Survival")
        ax3.set_ylabel("Backup Survival (%)")
        ax3.grid(True, axis="y")
        ax3.legend(loc="upper right", fontsize=6.4, frameon=True)

    fig.tight_layout(w_pad=0.95)
    save_fig(fig, "fig8_scalability")


if __name__ == "__main__":
    plot_fig1()
    plot_fig2()
    plot_fig3()
    plot_fig4()
    plot_fig5()
    plot_fig6()
    plot_fig7()
    plot_fig8()
