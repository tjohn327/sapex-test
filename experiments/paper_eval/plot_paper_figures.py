"""
Generate all publication-grade figures (PDF + 300 DPI PNG) for the SAPEX paper.

Design rules:
  - Native 7.05 in canvas rendered at 0.98\\textwidth (1:1 serif typography)
  - Colorblind-safe Okabe-Ito / Tol semantic palette
  - 95% Student-t confidence intervals on all multi-seed panels
  - Zero dual-y / dual-x axes, zero overlapping labels, left-to-right visual flow
"""

import math
import os
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch, Rectangle
from scipy import stats

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
RES_DIR = os.path.join(HERE, "results")
_SIBLING_PAPER_DIR = os.path.abspath(os.path.join(REPO, "..", "sapex-paper"))
_DEFAULT_FIG_DIR = (
    os.path.join(_SIBLING_PAPER_DIR, "figures")
    if os.path.isdir(_SIBLING_PAPER_DIR)
    else os.path.join(HERE, "figures")
)
FIG_DIR = os.environ.get("SAPEX_FIG_DIR", _DEFAULT_FIG_DIR)
os.makedirs(FIG_DIR, exist_ok=True)

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["DejaVu Serif", "Times New Roman", "Times"],
    "mathtext.fontset": "stix",
    "font.size": 8.0,
    "axes.titlesize": 8.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 8.0,
    "xtick.labelsize": 7.3,
    "ytick.labelsize": 7.3,
    "legend.fontsize": 6.5,
    "axes.linewidth": 0.75,
    "grid.linewidth": 0.45,
    "grid.alpha": 0.28,
    "lines.linewidth": 1.65,
    "lines.markersize": 4.2,
    "savefig.dpi": 300,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
})

PAL = {
    "sapex2_mp": "#0072B2",          # deep blue
    "sapex2_full": "#0072B2",
    "sapex2_sp": "#56B4E9",          # sky blue
    "sapex2_scmp_drop20": "#332288", # indigo
    "sapex2_no_scmp": "#88CCEE",     # light cyan
    "sapex2_no_tier2": "#CC6677",    # rose
    "sapex2_no_flap_bo": "#E69F00",  # amber
    "mpquic_olia": "#009E73",        # emerald
    "disjoint_olia": "#117733",      # forest green
    "disjoint_umcc": "#AA4499",      # purple
    "mpquic_uncoupled": "#D55E00",   # vermilion
    "floss": "#E69F00",              # amber-orange
    "cross": "#CC79A7",              # mauve
    "dynamic_min_rtt": "#D55E00",    # vermilion
    "lowest_latency": "#4D4D4D",     # charcoal
    "static_ecmp": "#888888",        # gray
    "lp_opt": "#1E293B",
}

LABELS = {
    "sapex2_mp": "SAPEX (MP)",
    "sapex2_full": "SAPEX (Full)",
    "sapex2_sp": "SAPEX (SP)",
    "sapex2_scmp_drop20": "SAPEX (20% drop)",
    "sapex2_no_scmp": "No SCMP",
    "sapex2_no_tier2": "SAPEX (No Tier-2)",
    "sapex2_no_flap_bo": "No Backoff",
    "mpquic_olia": "MPQUIC-OLIA",
    "disjoint_olia": "Disjoint-OLIA",
    "disjoint_umcc": "Disjoint-UMCC",
    "mpquic_uncoupled": "MPQUIC-Unc.",
    "floss": "FLOSS",
    "cross": "CROSS",
    "dynamic_min_rtt": "Dyn. Min-RTT",
    "lowest_latency": "Lowest-Lat.",
    "static_ecmp": "Static ECMP",
}

MARKERS = {
    "sapex2_mp": "o",
    "sapex2_full": "o",
    "sapex2_sp": "s",
    "sapex2_scmp_drop20": "D",
    "sapex2_no_scmp": "s",
    "sapex2_no_tier2": "v",
    "mpquic_olia": "^",
    "disjoint_olia": "P",
    "disjoint_umcc": "X",
    "mpquic_uncoupled": "v",
    "floss": "D",
    "cross": "v",
    "dynamic_min_rtt": "x",
    "lowest_latency": "P",
    "static_ecmp": "*",
}


def _save(fig, stem):
    pdf = os.path.join(FIG_DIR, f"{stem}.pdf")
    png = os.path.join(FIG_DIR, f"{stem}.png")
    fig.savefig(pdf, bbox_inches="tight", pad_inches=0.04)
    fig.savefig(png, bbox_inches="tight", pad_inches=0.04, dpi=300)
    plt.close(fig)
    print(f"Saved {os.path.relpath(pdf, REPO)}")


def _style_ax(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, linestyle="--", alpha=0.28)


# ---------------------------------------------------------------------------
# Figure 1: Causal Left-to-Right Architecture (Wire -> 3-Timescale -> Transport)
# ---------------------------------------------------------------------------

def plot_fig1_architecture():
    # True physical inch coordinates: 1.0 data unit == 1.0 inch
    fig, ax = plt.subplots(figsize=(7.05, 2.50))
    ax.set_xlim(0.0, 7.05)
    ax.set_ylim(0.0, 2.50)
    ax.axis("off")

    def rbox(x, y, w, h, fc="#FFFFFF", ec="#CBD5E1", lw=0.85, rad=0.05, ls="-", z=2):
        p = FancyBboxPatch(
            (x, y), w, h,
            boxstyle=f"round,pad=0.008,rounding_size={rad}",
            facecolor=fc, edgecolor=ec, linewidth=lw, linestyle=ls, zorder=z,
        )
        ax.add_patch(p)
        return p

    def arrow(x0, y0, x1, y1, col="#334155", lw=1.15, ls="-", rad=0.0, z=6, hs=7.0):
        arr = FancyArrowPatch(
            (x0, y0), (x1, y1),
            connectionstyle=f"arc3,rad={rad}",
            arrowstyle="-|>,head_length=0.44,head_width=0.25",
            mutation_scale=hs,
            linewidth=lw, linestyle=ls, color=col, zorder=z,
        )
        ax.add_patch(arr)

    # Column stage headers
    ax.text(1.20, 2.38, "(a) SCION Wire & Blind Spots",
            ha="center", va="center", fontsize=7.3, fontweight="bold", color="#0F172A")
    ax.text(4.06, 2.38, "(b) Three-Timescale Host Control",
            ha="center", va="center", fontsize=7.3, fontweight="bold", color="#0F172A")
    ax.text(6.30, 2.38, "(c) Transport Hooks",
            ha="center", va="center", fontsize=7.3, fontweight="bold", color="#0F172A")

    # =========================================================================
    # STAGE (a): SCION Inter-AS Geometry & Wire Signals (x: 0.06 .. 2.34)
    # =========================================================================
    rbox(0.06, 0.30, 2.28, 1.94, fc="#F8FAFC", ec="#CBD5E1", lw=0.85, rad=0.06, z=1)

    # Host s & Dst u pills
    rbox(0.14, 1.16, 0.42, 0.26, fc="#1E293B", ec="#0F172A", lw=0.9, rad=0.04, z=4)
    ax.text(0.35, 1.29, "Host $s$", ha="center", va="center",
            fontsize=6.3, fontweight="bold", color="#FFFFFF", zorder=5)

    rbox(1.94, 1.16, 0.34, 0.26, fc="#1E293B", ec="#0F172A", lw=0.9, rad=0.04, z=4)
    ax.text(2.11, 1.29, "Dst $u$", ha="center", va="center",
            fontsize=6.3, fontweight="bold", color="#FFFFFF", zorder=5)

    # Hub node
    rbox(0.88, 1.17, 0.30, 0.24, fc="#FFFFFF", ec="#475569", lw=0.85, rad=0.04, z=4)
    ax.text(1.03, 1.29, "Hub", ha="center", va="center",
            fontsize=6.2, fontweight="bold", color="#1E293B", zorder=5)

    # Common Access Bridge e_br (Host s -> Hub)
    ax.plot([0.57, 0.87], [1.29, 1.29], color="#D97706", lw=2.8, zorder=3)
    ax.text(0.72, 1.44, r"$e_{\mathrm{br}}$", ha="center", va="center",
            fontsize=6.5, fontweight="bold", color="#B45309")

    # Top path pair: p1 (solid blue, cut) + p2 (dashed emerald) sharing avoidable e*
    ax.plot([1.11, 1.34, 1.76, 1.94], [1.41, 1.92, 1.92, 1.38],
            color="#0072B2", lw=1.9, zorder=3)
    ax.plot([1.16, 1.37, 1.73, 1.94], [1.36, 1.85, 1.85, 1.34],
            color="#009E73", lw=1.45, ls="--", zorder=3)
    ax.plot([1.35, 1.75], [1.89, 1.89], color="#D55E00", lw=3.8, alpha=0.35, zorder=2)
    for bx in (1.35, 1.75):
        ax.add_patch(Circle((bx, 1.89), 0.032, facecolor="#FFFFFF",
                            edgecolor="#334155", lw=0.85, zorder=5))
    ax.text(1.55, 2.08, r"Avoidable $e^*$", ha="center", va="center",
            fontsize=6.3, fontweight="bold", color="#C2410C")
    ax.text(1.09, 1.73, "$p_1$", fontsize=6.4, fontweight="bold", color="#0072B2")
    ax.text(1.26, 1.60, "$p_2$", fontsize=6.3, fontweight="bold", color="#009E73")
    cx, cy = 1.86, 1.64
    ax.plot([cx - 0.05, cx + 0.05], [cy - 0.055, cy + 0.055], color="#DC2626", lw=1.85, zorder=6)
    ax.plot([cx - 0.05, cx + 0.05], [cy + 0.055, cy - 0.055], color="#DC2626", lw=1.85, zorder=6)
    ax.text(cx + 0.07, cy + 0.04, "cut", ha="left", va="center",
            fontsize=6.0, fontweight="bold", color="#DC2626")

    # Middle path pair: Two subflows sharing an opaque intra-AS link inside Opaque AS
    rbox(1.23, 1.09, 0.66, 0.39, fc="#FFFBEB", ec="#D97706", lw=0.9, ls="--", rad=0.04, z=3)
    ax.text(1.56, 1.40, "Opaque AS", ha="center", va="center",
            fontsize=5.6, fontweight="bold", color="#92400E", zorder=5)
    ax.text(1.56, 1.16, "intra-AS link", ha="center", va="center",
            fontsize=5.0, color="#B45309", zorder=5)
    ax.plot([1.18, 1.34, 1.44], [1.34, 1.34, 1.28], color="#0072B2", lw=1.15, zorder=4)
    ax.plot([1.18, 1.34, 1.44], [1.23, 1.23, 1.28], color="#009E73", lw=1.15, ls="--", zorder=4)
    ax.plot([1.44, 1.68], [1.28, 1.28], color="#D97706", lw=2.3, zorder=4)
    ax.plot([1.68, 1.78, 1.94], [1.28, 1.34, 1.34], color="#0072B2", lw=1.15, zorder=4)
    ax.plot([1.68, 1.78, 1.94], [1.28, 1.23, 1.23], color="#009E73", lw=1.15, ls="--", zorder=4)

    # Bottom path: Clean pre-curated disjoint backup p3
    ax.plot([1.11, 1.34, 1.76, 1.94], [1.17, 0.72, 0.72, 1.19],
            color="#117733", lw=1.95, zorder=3)
    for bx in (1.34, 1.76):
        ax.add_patch(Circle((bx, 0.72), 0.032, facecolor="#FFFFFF",
                            edgecolor="#334155", lw=0.85, zorder=5))
    ax.text(1.55, 0.61, r"Backup $p_3$", ha="center", va="center",
            fontsize=5.6, fontweight="bold", color="#117733")

    # Reactive SCMP bounce from cut back to Host s (routed cleanly outside p3)
    ax.plot([1.88, 1.88, 0.35], [1.56, 0.49, 0.49], color="#882255", lw=1.15, ls="--", zorder=2)
    arrow(0.35, 0.49, 0.35, 1.14, col="#882255", lw=1.15, ls="--", z=6)
    ax.text(1.16, 0.38, "Reactive SCMP (reversed prefix)",
            ha="center", va="center", fontsize=5.9, fontweight="bold", color="#882255")

    # =========================================================================
    # CAUSAL FEED BRIDGES (x: 2.34 .. 2.86)
    # =========================================================================
    arrow(2.34, 1.98, 2.86, 1.98, col="#0072B2", lw=1.15)
    ax.plot([2.50, 2.50], [1.98, 1.48], color="#0072B2", lw=1.0, ls=":", zorder=4)
    arrow(2.50, 1.48, 2.86, 1.48, col="#0072B2", lw=1.0, z=5)
    ax.text(2.60, 2.10, "$E(p)$", ha="center", va="center",
            fontsize=6.3, fontweight="bold", color="#0072B2")

    arrow(2.34, 1.24, 2.86, 1.24, col="#009E73", lw=1.15)
    ax.text(2.60, 1.35, "ACKs", ha="center", va="center",
            fontsize=6.1, fontweight="bold", color="#0F766E")

    arrow(2.34, 0.52, 2.86, 0.52, col="#882255", lw=1.15)
    ax.text(2.60, 0.64, "SCMP", ha="center", va="center",
            fontsize=6.1, fontweight="bold", color="#882255")

    # =========================================================================
    # STAGE (b): Three-Timescale Controller (x: 2.86 .. 5.26)
    # =========================================================================
    # --- Slow Plane (5 s) ---
    rbox(2.86, 1.74, 2.40, 0.50, fc="#EFF6FF", ec="#93C5FD", lw=0.9, rad=0.05, z=2)
    ax.add_patch(Rectangle((2.86, 1.74), 0.055, 0.50, facecolor="#0072B2", zorder=3))
    ax.text(2.97, 2.11, "Slow (5 s): Diverse Path Curation",
            ha="left", va="center", fontsize=6.0, fontweight="bold", color="#1E3A8A", zorder=4)
    ax.text(2.97, 1.96, r"Exact ($\leq\!256$) / Greedy: $\mathcal{P}_{s,u} \rightarrow \mathcal{A}$ ($|\mathcal{A}|=K$)",
            ha="left", va="center", fontsize=5.8, color="#1E293B", zorder=4)
    ax.text(2.97, 1.82, r"Hysteresis 0.5 $\cdot$ Excludes $S(t)$ & revocations",
            ha="left", va="center", fontsize=5.7, color="#475569", zorder=4)

    # --- Fast Plane (500 ms) ---
    rbox(2.86, 0.88, 2.40, 0.72, fc="#ECFDF5", ec="#6EE7B7", lw=0.9, rad=0.05, z=2)
    ax.add_patch(Rectangle((2.86, 0.88), 0.055, 0.72, facecolor="#009E73", zorder=3))
    ax.text(2.97, 1.49, "Fast (500 ms): Weights & SBD",
            ha="left", va="center", fontsize=6.0, fontweight="bold", color="#065F46", zorder=4)

    # Left sub-card: Damped MW
    rbox(2.96, 0.93, 1.02, 0.46, fc="#FFFFFF", ec="#A7F3D0", lw=0.8, rad=0.04, z=3)
    ax.text(3.47, 1.29, "Damped MW", ha="center", va="center",
            fontsize=6.2, fontweight="bold", color="#0F172A", zorder=4)
    ax.text(3.47, 1.15, r"Cost $c(p,t) + \omega_s$", ha="center", va="center",
            fontsize=5.8, color="#334155", zorder=4)
    ax.text(3.47, 1.00, r"Slew $\Delta x \leq 0.27$", ha="center", va="center",
            fontsize=5.9, fontweight="bold", color="#0072B2", zorder=4)

    # Right sub-card: Two-Tier SBD Fork
    rbox(4.04, 0.93, 1.16, 0.46, fc="#FFFFFF", ec="#FCD34D", lw=0.85, rad=0.04, z=3)
    ax.text(4.62, 1.29, r"Two-Tier SBD", ha="center", va="center",
            fontsize=6.2, fontweight="bold", color="#92400E", zorder=4)
    ax.text(4.62, 1.15, r"T1 ($e^*$): 2-pkt cap", ha="center", va="center",
            fontsize=5.9, fontweight="bold", color="#C2410C", zorder=4)
    ax.text(4.62, 1.00, "T2 (br/AS): OLIA", ha="center", va="center",
            fontsize=5.9, fontweight="bold", color="#065F46", zorder=4)

    # --- Event Plane (~ms) ---
    rbox(2.86, 0.30, 2.40, 0.44, fc="#FDF2F8", ec="#F9A8D4", lw=0.9, rad=0.05, z=2)
    ax.add_patch(Rectangle((2.86, 0.30), 0.055, 0.44, facecolor="#882255", zorder=3))
    ax.text(2.97, 0.64, "Event (~ms): SCMP & Hold-Down",
            ha="left", va="center", fontsize=6.0, fontweight="bold", color="#831843", zorder=4)
    ax.text(2.97, 0.50, r"Revoke $(a,b)$ $\cdot$ Promote ($\geq 0.20/|\mathcal{A}'|$)",
            ha="left", va="center", fontsize=5.8, color="#1E293B", zorder=4)
    ax.text(2.97, 0.37, "ACK-verified backoff: 5 s base, 10 to 60 s",
            ha="left", va="center", fontsize=5.7, color="#475569", zorder=4)

    # Internal vertical coupling between planes
    arrow(3.65, 1.74, 3.65, 1.60, col="#0072B2", lw=1.1)
    ax.text(3.73, 1.67, r"$\mathcal{A}$", ha="left", va="center",
            fontsize=6.4, fontweight="bold", color="#0072B2")

    arrow(4.85, 0.74, 4.85, 0.88, col="#882255", lw=1.1)
    ax.text(4.78, 0.81, "preempt", ha="right", va="center",
            fontsize=5.9, fontweight="bold", color="#882255")

    # =========================================================================
    # STAGE (c): Transport Actuation & Telemetry Loop (x: 5.62 .. 6.99)
    # =========================================================================
    arrow(5.26, 1.35, 5.62, 1.74, col="#D55E00", lw=1.15)
    ax.text(5.42, 1.68, "$x(t)$", ha="center", va="center",
            fontsize=6.2, fontweight="bold", color="#C2410C")

    arrow(5.26, 1.08, 5.62, 0.80, col="#065F46", lw=1.15)
    ax.text(5.44, 1.06, "gate", ha="center", va="center",
            fontsize=5.5, fontweight="bold", color="#065F46")

    # Top card: Open-Loop CBR
    rbox(5.62, 1.40, 1.37, 0.84, fc="#FFFBEB", ec="#F59E0B", lw=0.9, rad=0.05, z=2)
    ax.text(6.30, 2.11, "Open-Loop CBR", ha="center", va="center",
            fontsize=6.5, fontweight="bold", color="#92400E", zorder=4)
    ax.text(6.30, 1.94, r"Deficit split $x(t)$", ha="center", va="center",
            fontsize=6.0, color="#1E293B", zorder=4)
    ax.text(6.30, 1.78, "(TV < 0.007)", ha="center", va="center",
            fontsize=5.8, color="#475569", zorder=4)
    pkt_cols = ["#0072B2", "#0072B2", "#117733", "#0072B2", "#117733", "#009E73"]
    for idx, pc in enumerate(pkt_cols):
        px = 5.78 + idx * 0.175
        ax.add_patch(Rectangle((px, 1.48), 0.14, 0.19, facecolor=pc,
                               edgecolor="#FFFFFF", lw=0.6, zorder=4))

    # Bottom card: Closed-Loop Reliable CC
    rbox(5.62, 0.30, 1.37, 0.98, fc="#F8FAFC", ec="#64748B", lw=0.9, rad=0.05, z=2)
    ax.text(6.30, 1.16, "Closed-Loop CC", ha="center", va="center",
            fontsize=6.5, fontweight="bold", color="#0F172A", zorder=4)
    ax.text(6.30, 0.99, "Min-RTT + AIMD", ha="center", va="center",
            fontsize=6.0, color="#1E293B", zorder=4)
    ax.text(6.30, 0.81, r"$\cdot$ 2-pkt detour gate", ha="center", va="center",
            fontsize=5.9, color="#0072B2", fontweight="bold", zorder=4)
    ax.text(6.30, 0.63, r"$\cdot$ Tier-1 cap / $\omega_s$ scale", ha="center", va="center",
            fontsize=5.8, color="#C2410C", zorder=4)
    ax.text(6.30, 0.45, r"$\cdot$ Tier-2 OLIA couple", ha="center", va="center",
            fontsize=5.9, color="#065F46", fontweight="bold", zorder=4)

    # Bottom passive telemetry feedback line
    ax.plot([6.30, 6.30, 2.74, 2.74], [0.30, 0.09, 0.09, 1.12],
            color="#475569", lw=0.95, ls=":", zorder=3)
    arrow(2.74, 1.12, 2.86, 1.12, col="#475569", lw=1.0, z=5)
    ax.text(4.55, 0.17, r"Passive ACK / drop EWMA + 10 s windowed min-RTT $d_0 \rightarrow c(p,t)$",
            ha="center", va="center", fontsize=5.9, color="#334155")

    _save(fig, "fig1_architecture")


# ---------------------------------------------------------------------------
# Figure 2: Load-Ratio Sweep on Multihomed SCIERA (Exp 1) — 7 Clean Archetypes
# ---------------------------------------------------------------------------

def plot_fig2_load_ratio():
    df = pd.read_csv(os.path.join(RES_DIR, "exp1_summary.csv"))
    lp = pd.read_csv(os.path.join(RES_DIR, "exp1_lp_bounds.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.05, 2.02), sharex=True)

    cbr = df[df["mode"] == "cbr"]
    cc = df[df["mode"] == "cc"]
    lp_cbr = lp[lp["mode"].isin(["cbr_13waves", "cbr"])].sort_values("load_ratio")

    cbr_show = ["lowest_latency", "dynamic_min_rtt", "floss", "cross", "sapex2_sp", "sapex2_mp"]
    cc_show = ["lowest_latency", "dynamic_min_rtt", "floss", "mpquic_olia", "disjoint_olia", "sapex2_sp", "sapex2_mp"]

    # Panel (a): CBR Packet Loss
    ax = axes[0]
    _style_ax(ax)
    ax.fill_between(lp_cbr["load_ratio"], 0, lp_cbr["lp_min_loss_percent"],
                    color="#CBD5E1", alpha=0.65)
    ax.plot(lp_cbr["load_ratio"], lp_cbr["lp_min_loss_percent"],
            color="#1E293B", linestyle="--", linewidth=1.25, label="Offline LP floor")
    for alg in cbr_show:
        sub = cbr[cbr["algorithm"] == alg].sort_values("load_ratio")
        lw = 2.25 if alg == "sapex2_mp" else (1.8 if alg == "sapex2_sp" else 1.4)
        ax.errorbar(sub["load_ratio"], sub["packet_loss_rate_percent_mean"],
                    yerr=sub["packet_loss_rate_percent_ci95"],
                    color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
                    linewidth=lw, capsize=2.0, markersize=4.1)
    ax.annotate("SAPEX-MP: 0.017%\n(FLOSS: 0.74%)", xy=(1.5, 0.2), xytext=(0.54, 14.0),
                fontsize=6.8, fontweight="bold", color="#0072B2",
                arrowprops=dict(arrowstyle="->", color="#0072B2", lw=0.9))
    ax.set_title("(a) Open-Loop CBR Loss")
    ax.set_xlabel(r"Offered Load Ratio $\rho$")
    ax.set_ylabel("Packet Loss Rate (%)")
    ax.set_ylim(-0.6, 26.2)

    # Panel (b): CBR Mean Latency (zoomed to 114..252 ms; Static ECMP noted cleanly)
    ax = axes[1]
    _style_ax(ax)
    ax.plot(lp_cbr["load_ratio"], lp_cbr["lp_min_avg_latency_ms"],
            color="#1E293B", linestyle="--", linewidth=1.2, label="Offline LP floor")
    for alg in cbr_show:
        sub = cbr[cbr["algorithm"] == alg].sort_values("load_ratio")
        lw = 2.25 if alg == "sapex2_mp" else (1.8 if alg == "sapex2_sp" else 1.4)
        ax.errorbar(sub["load_ratio"], sub["latency_avg_ms_mean"],
                    yerr=sub["latency_avg_ms_ci95"],
                    color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
                    linewidth=lw, capsize=2.0, markersize=4.1)
    ax.text(0.53, 224, "Static ECMP:\n217–348 ms", fontsize=6.7, color="#475569",
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#F8FAFC", edgecolor="#CBD5E1", lw=0.7))
    ax.annotate("132 ms\n(LP: 123 ms)", xy=(1.5, 132.1), xytext=(0.53, 165),
                fontsize=6.8, fontweight="bold", color="#0072B2",
                arrowprops=dict(arrowstyle="->", color="#0072B2", lw=0.9))
    ax.set_title("(b) Open-Loop CBR Latency")
    ax.set_xlabel(r"Offered Load Ratio $\rho$")
    ax.set_ylabel("Mean Latency (ms)")
    ax.set_ylim(114, 254)

    # Panel (c): Reliable CC Mean FCT
    ax = axes[2]
    _style_ax(ax)
    for alg in cc_show:
        sub = cc[cc["algorithm"] == alg].sort_values("load_ratio")
        lw = 2.25 if alg == "sapex2_mp" else (1.75 if alg in ("mpquic_olia", "disjoint_olia", "sapex2_sp") else 1.35)
        ls = "--" if alg == "disjoint_olia" else ("-." if alg == "mpquic_olia" else "-")
        ax.errorbar(sub["load_ratio"], sub["fct_avg_ms_mean"] / 1000.0,
                    yerr=sub["fct_avg_ms_ci95"] / 1000.0,
                    color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
                    linewidth=lw, linestyle=ls, capsize=2.0, markersize=4.1)
    ax.text(0.53, 4.92, "1.4–1.7x faster\nmultipath FCT", fontsize=6.8, fontweight="bold", color="#0F172A")
    ax.set_title("(c) Closed-Loop Reliable CC")
    ax.set_xlabel(r"Offered Load Ratio $\rho$")
    ax.set_ylabel("Mean FCT (s)")
    ax.set_ylim(1.85, 5.75)

    handles, labels = [], []
    seen = set()
    for a in (axes[0], axes[2]):
        for h, l in zip(*a.get_legend_handles_labels()):
            if l not in seen:
                seen.add(l)
                handles.append(h)
                labels.append(l)
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 1.15),
               ncol=5, frameon=False, columnspacing=0.85, handletextpad=0.35, fontsize=6.6)
    fig.tight_layout()
    _save(fig, "fig2_load_ratio")


# ---------------------------------------------------------------------------
# Figure 3: Theorem 1 & Slew-Rate Damping (Exp 2)
# ---------------------------------------------------------------------------

def plot_fig3_stability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp2_summary.csv"))
    fig, axes = plt.subplots(1, 3, figsize=(7.05, 2.18))

    # Panel (a): Local Gain Equivalence
    ax = axes[0]
    _style_ax(ax)
    ax.axvspan(0.014, 0.088, color="#DCFCE7", alpha=0.72, zorder=0)
    ax.text(0.017, 0.305, "Stable zone\n(<0.05 TV)", fontsize=6.5, color="#166534", fontweight="bold")
    for d, col, mk, lag in [(30, "#0072B2", "o", 1), (210, "#D55E00", "^", 3)]:
        sd = df[(df["clip_mode"] == "damped") & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
        sm = df[(df["clip_mode"] == "undamped_matched") & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
        ax.plot(sm["eta_eff_mean"], sm["steady_weight_tv_mean"],
                color=col, linestyle="--", marker=mk, alpha=0.68,
                linewidth=1.35, markersize=3.6, label=f"Und. ($d={lag}$)")
        ax.plot(sd["eta_eff_mean"], sd["steady_weight_tv_mean"],
                color=col, linestyle="-", marker=mk,
                linewidth=1.95, markersize=3.9, label=f"Damped ($d={lag}$)")
    ax.axhline(0.05, color="#475569", linestyle=":", linewidth=1.0)
    ax.set_xscale("log")
    ax.set_xlim(0.015, 5.4)
    ax.set_ylim(-0.008, 0.435)
    ax.set_title("(a) Local Gain Equivalence")
    ax.set_xlabel(r"Effective Gain $\eta_{\mathrm{eff}} = \alpha\eta$")
    ax.set_ylabel(r"Steady-State TV $\overline{\Delta x}$")
    ax.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="none",
              loc="upper right", fontsize=6.3, ncol=1, handlelength=1.45)

    # Panel (b): High-Gain CBR Loss across all 4 lags d in {1, 2, 3, 4} at eta_eff = 4.2
    ax = axes[1]
    _style_ax(ax)
    sub_b = df[df["eta_eff_mean"].round(2) == 4.20]
    delays_b = [30, 110, 210, 310]
    x_b = np.arange(len(delays_b))
    w_b = 0.24
    series_b = [
        ("undamped_matched", "Unclipped", "#D55E00"),
        ("undamped_matched_clipped", r"Clipped ($\delta{=}4$)", "#E69F00"),
        ("damped", r"Damped ($\alpha{=}0.35$)", "#0072B2"),
    ]
    for idx_s, (cm, lbl_s, col_s) in enumerate(series_b):
        vals = [
            float(sub_b[(sub_b["clip_mode"] == cm) & (sub_b["delay_ms"] == d)]["packet_loss_rate_percent_mean"].iloc[0])
            for d in delays_b
        ]
        offset = (idx_s - 1) * w_b
        ax.bar(x_b + offset, vals, width=w_b, color=col_s,
               edgecolor="#1E293B", linewidth=0.55, label=lbl_s)
        if cm == "damped":
            for bx_i, v_i in zip(x_b + offset, vals):
                ax.text(bx_i - 0.10, v_i + 0.45, f"{v_i:.1f}%", ha="left", va="bottom",
                        fontsize=5.4, fontweight="bold", color="#0072B2")
    ax.set_xticks(x_b)
    ax.set_xticklabels(["$d{=}1$", "$d{=}2$", "$d{=}3$", "$d{=}4$"])
    ax.set_xlim(-0.52, 3.74)
    ax.set_ylim(0, 27.5)
    ax.set_ylabel("High-Gain CBR Loss (%)")
    ax.set_xlabel(r"Feedback Lag ($\eta_{\mathrm{eff}} = 4.2$)")
    ax.set_title("(b) High-Gain Slew Cap")
    ax.legend(frameon=False, loc="upper left", fontsize=6.3, handlelength=1.20)

    # Panel (c): Predicted Kuruklis Delay Law vs. Observed Instability Onset
    ax = axes[2]
    _style_ax(ax)
    lags = np.array([1, 2, 3, 4], dtype=float)
    delays = [30, 110, 210, 310]
    thresh_tv = 0.05

    def _onset(mode_name):
        pts = []
        for d in delays:
            sub = df[(df["clip_mode"] == mode_name) & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
            xs = sub["eta_eff_mean"].to_numpy()
            ys = sub["steady_weight_tv_mean"].to_numpy()
            val = xs[-1]
            if ys[0] >= thresh_tv:
                val = xs[0]
            else:
                for i in range(len(xs) - 1):
                    if ys[i] < thresh_tv <= ys[i + 1]:
                        frac = (thresh_tv - ys[i]) / max(1e-9, ys[i + 1] - ys[i])
                        val = math.exp(math.log(xs[i]) + frac * (math.log(xs[i + 1]) - math.log(xs[i])))
                        break
            pts.append(val)
        return np.array(pts)

    obs_und = _onset("undamped_matched")
    obs_dmp = _onset("damped")
    kuruklis_raw = np.array([2.0 * math.sin(math.pi / (2.0 * (2 * d + 1))) for d in lags])
    pred_curve = (obs_und[0] / kuruklis_raw[0]) * kuruklis_raw

    ax.plot(lags, pred_curve, color="#1E293B", linestyle="--", linewidth=1.65, marker="x",
            label="Kuruklis ($d{=}1$ anchored)")
    ax.plot(lags, obs_und, color="#D55E00", marker="s", linewidth=1.65,
            label="Observed Undamped")
    ax.plot(lags, obs_dmp, color="#0072B2", marker="o", linewidth=1.95,
            label="Observed Damped")
    ax.set_xticks([1, 2, 3, 4])
    ax.set_xlabel("Discrete Feedback Lag $d$ (epochs)")
    ax.set_ylabel(r"Critical Gain $\eta_{\mathrm{eff,crit}}$")
    ax.set_ylim(0, 0.50)
    ax.set_title("(c) Kuruklis Delay Scaling")
    ax.legend(frameon=False, loc="upper right", fontsize=6.5)

    fig.tight_layout()
    _save(fig, "fig3_stability")


# ---------------------------------------------------------------------------
# Figure 4: Two-Tier SBD Fairness & Bridges — Strictly Left-to-Right Narrative
# ---------------------------------------------------------------------------

def plot_fig4_shared_bottleneck():
    df3a = pd.read_csv(os.path.join(RES_DIR, "exp3_summary.csv"))
    df3b = pd.read_csv(os.path.join(RES_DIR, "exp3b_bridge_summary.csv"))
    df3c = pd.read_csv(os.path.join(RES_DIR, "exp3c_bridge_sweep_summary.csv"))
    df3d = pd.read_csv(os.path.join(RES_DIR, "exp3d_intra_as_summary.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.05, 2.20), gridspec_kw={"width_ratios": [1.00, 1.05, 1.15]})

    # Panel (a): Uncongested Access Bridge Solo Goodput (100M -> 2x40M)
    ax = axes[0]
    _style_ax(ax)
    order_b = [
        ("single_path_ctrl", "1-Path", "#64748B"),
        ("disjoint_umcc", "Disj.\nUMCC", "#AA4499"),
        ("umcc_no_bridge", "No\nExcl.", "#E69F00"),
        ("disjoint_olia", "Disj.\nOLIA", "#117733"),
        ("sapex2_full", "SAPEX", "#0072B2"),
    ]
    idx_3b = df3b.set_index("algorithm")
    xb = np.arange(len(order_b))
    vals_b = [float(idx_3b.loc[k, "mp_goodput_mbps_mean"]) for k, _, _ in order_b]
    errs_b = [float(idx_3b.loc[k, "mp_goodput_mbps_ci95"]) for k, _, _ in order_b]
    ax.bar(xb, vals_b, width=0.55, yerr=errs_b, capsize=1.8,
           color=[c for _, _, c in order_b], edgecolor="#1E293B", linewidth=0.55)
    ax.axhline(80.0, color="#1E293B", linestyle="--", linewidth=1.0)
    ax.text(-0.32, 82.8, "2x40M trunk cap", ha="left", fontsize=6.7, color="#1E293B")
    ax.annotate("-43%\nfalse SBD", xy=(1.0, 45.8), xytext=(0.05, 60.5),
                fontsize=6.6, fontweight="bold", color="#882255",
                arrowprops=dict(arrowstyle="->", color="#882255", lw=0.9))
    ax.set_xticks(xb)
    ax.set_xticklabels([lbl for _, lbl, _ in order_b], fontsize=6.5)
    ax.set_ylabel("Goodput (Mbps)")
    ax.set_ylim(0, 95)
    ax.set_title("(a) Uncongested Bridge")

    # Panel (b): Congested Access-Bridge Sweep + Competing TCP (40..100 Mbps)
    ax = axes[1]
    _style_ax(ax)
    ax.axhspan(60.0, 77.0, color="#FEE2E2", alpha=0.65, zorder=0)
    ax.text(41.5, 72.2, "TCP-unfair (>60%)", fontsize=6.7, fontweight="bold", color="#991B1B")
    for alg, lbl, ls, mk, mfc in [
        ("mpquic_uncoupled", "MPQUIC-Unc.", "--", "s", "white"),
        ("sapex2_no_tier2", "No Tier-2", ":", "v", PAL["sapex2_no_tier2"]),
        ("mpquic_olia", "MPQUIC-OLIA", "-.", "^", PAL["mpquic_olia"]),
        ("sapex2_full", "SAPEX (Full)", "-", "o", PAL["sapex2_full"]),
    ]:
        sub = df3c[df3c["algorithm"] == alg].sort_values("bridge_cap_mbps")
        lw = 2.15 if alg == "sapex2_full" else 1.45
        ms = 4.6 if alg == "mpquic_uncoupled" else 3.9
        ax.errorbar(
            sub["bridge_cap_mbps"], sub["mp_share_on_bridge_mean"] * 100.0,
            yerr=sub["mp_share_on_bridge_ci95"] * 100.0,
            color=PAL[alg], marker=mk, markerfacecolor=mfc, markeredgewidth=0.95,
            markersize=ms, linestyle=ls, linewidth=lw, capsize=1.8, label=lbl,
        )
    ax.axhline(50.0, color="#1E293B", linestyle="--", linewidth=1.0)
    ax.axvline(80.0, color="#64748B", linestyle=":", linewidth=1.0)
    ax.text(81.5, 37.0, "2x40M\ntrunks", fontsize=6.0, color="#475569")
    ax.set_xticks([40, 50, 60, 80, 100])
    ax.set_ylim(24, 77)
    ax.set_xlabel(r"Bridge Capacity $C_{\mathrm{br}}$ (Mbps)")
    ax.set_ylabel(r"MP Share on $e_{\mathrm{br}}$ (%)")
    ax.set_title("(b) Congested Bridge + TCP")
    ax.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="none",
              loc="lower left", ncol=2, columnspacing=0.45, handlelength=1.35, fontsize=6.4)

    # Panel (c): Avoidable Inter-AS e* (Tier 1) vs. Opaque Intra-AS (Tier 2)
    ax = axes[2]
    _style_ax(ax)
    alg_list = [
        ("mpquic_uncoupled", "MP-Unc."),
        ("disjoint_umcc", "Disj-UMCC"),
        ("sapex2_no_tier2", "No Tier-2"),
        ("mpquic_olia", "OLIA"),
        ("sapex2_full", "SAPEX"),
    ]
    x = np.arange(len(alg_list))
    w = 0.36
    idx_3a = df3a.set_index("algorithm")
    idx_3d = df3d.set_index("algorithm")

    y_3a, e_3a, y_3d, e_3d = [], [], [], []
    for key, _ in alg_list:
        k3a = "umcc_no_bridge" if key == "sapex2_no_tier2" else key
        y_3a.append(float(idx_3a.loc[k3a, "mp_share_on_e_star_mean"]) * 100.0)
        e_3a.append(float(idx_3a.loc[k3a, "mp_share_on_e_star_ci95"]) * 100.0)
        y_3d.append(float(idx_3d.loc[key, "mp_share_on_intra_as_mean"]) * 100.0)
        e_3d.append(float(idx_3d.loc[key, "mp_share_on_intra_as_ci95"]) * 100.0)

    ax.bar(x - w / 2, y_3a, width=w, yerr=e_3a, capsize=1.7,
           color="#0072B2", edgecolor="#1E293B", linewidth=0.55, label=r"Avoidable $e^*$ (T1)")
    ax.bar(x + w / 2, y_3d, width=w, yerr=e_3d, capsize=1.7,
           color="#F59E0B", hatch="//", edgecolor="#1E293B", linewidth=0.55, label="Intra-AS (T2)")
    ax.axhline(50.0, color="#1E293B", linestyle="--", linewidth=1.0, label="50% fair share")
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in alg_list], fontsize=6.6, rotation=16, ha="right")
    ax.set_ylabel("MP Bottleneck Share (%)")
    ax.set_ylim(0, 108)
    ax.set_title(r"(c) Inter-AS $e^*$ & Intra-AS")
    ax.legend(frameon=False, loc="upper right", fontsize=6.3, ncol=1, handlelength=1.35)

    fig.tight_layout()
    _save(fig, "fig4_shared_bottleneck")


# ---------------------------------------------------------------------------
# Figure 5: Reactive SCMP Failover, 4-Cycle Flaps & Coexistence (Stacked Subpanels)
# ---------------------------------------------------------------------------

def plot_fig5_failover_coexistence():
    ts = pd.read_csv(os.path.join(RES_DIR, "exp4b_timeseries_summary.csv"))
    df4c = pd.read_csv(os.path.join(RES_DIR, "exp4c_flap_summary.csv"))
    co = pd.read_csv(os.path.join(RES_DIR, "exp5_summary.csv"))

    fig = plt.figure(figsize=(7.05, 2.36))
    gs = GridSpec(2, 3, figure=fig, width_ratios=[1.16, 0.98, 1.06], hspace=0.28, wspace=0.42)

    # Panel (a): Full-height Reactive SCMP Failover Time-Series
    ax_a = fig.add_subplot(gs[:, 0])
    _style_ax(ax_a)
    ax_a.axvspan(5.5, 11.5, color="#FCE7F3", alpha=0.60, zorder=0)
    show_ts = [
        ("sapex2_full", "SAPEX"),
        ("sapex2_scmp_drop20", "SAPEX 20%drp"),
        ("disjoint_olia", "Disj-OLIA"),
        ("sapex2_no_scmp", "No SCMP"),
        ("dynamic_min_rtt", "Min-RTT"),
    ]
    N_SEEDS = 20
    t19 = float(stats.t.ppf(0.975, df=N_SEEDS - 1))
    all_t_ms = np.arange(2600.0, 12800.0, 200.0)
    for alg, lbl in show_ts:
        sub = ts[(ts["algorithm"] == alg) & (ts["t_ms"] <= 12600.0)].set_index("t_ms")
        mu_pad, ci_pad = [], []
        for t_m in all_t_ms:
            if t_m not in sub.index:
                mu_pad.append(0.0)
                ci_pad.append(0.0)
                continue
            row = sub.loc[t_m]
            n = int(row["n_seeds"])
            xb_n = float(row["goodput_mbps_mean"])
            ci_n = float(row["goodput_mbps_ci95"])
            if n >= N_SEEDS:
                mu_pad.append(xb_n)
                ci_pad.append(ci_n)
            elif n <= 0:
                mu_pad.append(0.0)
                ci_pad.append(0.0)
            else:
                s_n = (ci_n * math.sqrt(n) / float(stats.t.ppf(0.975, df=n - 1))) if n > 1 else 0.0
                xb_N = (n / N_SEEDS) * xb_n
                var_N = ((n - 1) * (s_n ** 2) + n * (1.0 - n / N_SEEDS) * (xb_n ** 2)) / (N_SEEDS - 1)
                mu_pad.append(xb_N)
                ci_pad.append(t19 * math.sqrt(max(0.0, var_N) / N_SEEDS))
        t_s = all_t_ms / 1000.0
        mu = np.array(mu_pad)
        ci = np.array(ci_pad)
        lw = 2.2 if alg == "sapex2_full" else 1.35
        ls = "--" if alg in ("sapex2_no_scmp", "disjoint_olia") else (":" if alg == "sapex2_scmp_drop20" else "-")
        ax_a.plot(t_s, mu, color=PAL[alg], linewidth=lw, linestyle=ls, label=lbl)
        ax_a.fill_between(t_s, np.maximum(0, mu - ci), mu + ci, color=PAL[alg], alpha=0.12)
    ax_a.axvline(5.5, color="#BE123C", linestyle=":", linewidth=1.1)
    ax_a.axvline(11.5, color="#1D4ED8", linestyle=":", linewidth=1.1)
    ax_a.text(5.65, 118, "Cut\n(9 ms switch)", fontsize=6.2, fontweight="bold", color="#9F1239")
    ax_a.text(11.35, 118, "Up", fontsize=6.4, fontweight="bold", color="#1D4ED8", ha="right")
    ax_a.set_xlim(2.6, 12.5)
    ax_a.set_ylim(0, 224)
    ax_a.set_xlabel("Time (s)")
    ax_a.set_ylabel("Goodput (Mbps)")
    ax_a.set_title("(a) Reactive SCMP Link-Cut")
    ax_a.legend(frameon=True, facecolor="white", framealpha=0.93, edgecolor="none",
                loc="upper left", ncol=2, fontsize=5.9, columnspacing=0.35,
                handlelength=1.15, handletextpad=0.35, borderaxespad=0.25)

    # Panel (b): Stacked 4-Cycle Flapping — Top: Flap 3-4 Drops | Bottom: Goodput & SCMP Counts
    ax_b1 = fig.add_subplot(gs[0, 1])
    ax_b2 = fig.add_subplot(gs[1, 1], sharex=ax_b1)
    _style_ax(ax_b1)
    _style_ax(ax_b2)

    order_c = [
        ("sapex2_no_scmp", "No\nSCMP", "#88CCEE"),
        ("mpquic_olia", "OLIA", "#009E73"),
        ("disjoint_olia", "Disj.\nOLIA", "#117733"),
        ("sapex2_no_flap_bo", "No\nBO", "#E69F00"),
        ("sapex2_full", "SAPEX", "#0072B2"),
    ]
    idx_c = df4c.set_index("algorithm")
    xc = np.arange(len(order_c))
    drops_c = [float(idx_c.loc[k, "flap34_lost_pkts_mean"]) for k, _, _ in order_c]
    derr_c = [float(idx_c.loc[k, "flap34_lost_pkts_ci95"]) for k, _, _ in order_c]
    gp_c = [float(idx_c.loc[k, "aggregate_goodput_mbps_mean"]) for k, _, _ in order_c]
    gperr_c = [float(idx_c.loc[k, "aggregate_goodput_mbps_ci95"]) for k, _, _ in order_c]
    scmp_c = [float(idx_c.loc[k, "scmp_event_count_mean"]) for k, _, _ in order_c]

    ax_b1.bar(xc, drops_c, width=0.54, yerr=derr_c, capsize=1.6,
              color=[c for _, _, c in order_c], edgecolor="#1E293B", linewidth=0.55)
    ax_b1.text(2.45, 1320, "-89% drops\nvs. No SCMP", ha="center", fontsize=6.6,
               fontweight="bold", color="#0072B2")
    ax_b1.set_ylim(0, 2180)
    ax_b1.set_ylabel("Drops (pkts)", fontsize=7.2)
    ax_b1.set_title("(b) 4-Cycle Flaps")
    plt.setp(ax_b1.get_xticklabels(), visible=False)

    ax_b2.bar(xc, gp_c, width=0.54, yerr=gperr_c, capsize=1.6,
              color=[c for _, _, c in order_c], edgecolor="#1E293B", linewidth=0.55)
    for xi, gv, ge, sc in zip(xc, gp_c, gperr_c, scmp_c):
        if sc > 0:
            ax_b2.text(xi, gv + ge + 1.8, f"{sc:.0f}f", ha="center", va="bottom",
                       fontsize=6.3, fontweight="bold", color="#1E293B")
    ax_b2.set_xticks(xc)
    ax_b2.set_xticklabels([lbl for _, lbl, _ in order_c], fontsize=6.3)
    ax_b2.set_ylim(45, 114)
    ax_b2.set_ylabel("Goodput (Mbps)", fontsize=7.0)
    ax_b2.text(-0.38, 102, "#f = SCMP faults", fontsize=5.8, color="#475569")

    # Panel (c): Stacked Coexistence — Top: Legacy Peer Safety | Bottom: Multipath Parity
    ax_c1 = fig.add_subplot(gs[0, 2])
    ax_c2 = fig.add_subplot(gs[1, 2], sharex=ax_c1)
    _style_ax(ax_c1)
    _style_ax(ax_c2)

    # Top (c1): SAPEX-MP vs Legacy SP-TCP
    sub_tcp = co[co["mode"] == "cc_mp_tcp"].sort_values("sapex2_fraction")
    fp = sub_tcp["sapex2_fraction"] * 100.0
    sm = sub_tcp["sapex2_fct_ms_mean"].notna()
    gm = sub_tcp["greedy_fct_ms_mean"].notna()
    ax_c1.errorbar(fp[sm], sub_tcp.loc[sm, "sapex2_fct_ms_mean"] / 1000.0,
                   yerr=sub_tcp.loc[sm, "sapex2_fct_ms_ci95"] / 1000.0,
                   color="#0072B2", marker="o", linewidth=1.85, capsize=1.6, label="SAPEX-MP")
    ax_c1.errorbar(fp[gm], sub_tcp.loc[gm, "greedy_fct_ms_mean"] / 1000.0,
                   yerr=sub_tcp.loc[gm, "greedy_fct_ms_ci95"] / 1000.0,
                   color="#4D4D4D", marker="s", linestyle="--", linewidth=1.35, capsize=1.6, label="Legacy TCP")
    ax_c1.set_ylim(2.2, 6.45)
    ax_c1.set_ylabel("FCT (s)", fontsize=7.2)
    ax_c1.set_title("(c) CC Coexistence")
    ax_c1.legend(frameon=False, loc="upper left", fontsize=6.3, ncol=2,
                 columnspacing=0.45, handlelength=1.25)
    plt.setp(ax_c1.get_xticklabels(), visible=False)

    # Bottom (c2): SAPEX-MP vs MPQUIC-OLIA
    sub_ol = co[co["mode"] == "cc_mp_olia"].sort_values("sapex2_fraction")
    fpo = sub_ol["sapex2_fraction"] * 100.0
    smo = sub_ol["sapex2_fct_ms_mean"].notna()
    gmo = sub_ol["greedy_fct_ms_mean"].notna()
    ax_c2.errorbar(fpo[smo], sub_ol.loc[smo, "sapex2_fct_ms_mean"] / 1000.0,
                   yerr=sub_ol.loc[smo, "sapex2_fct_ms_ci95"] / 1000.0,
                   color="#0072B2", marker="o", linewidth=1.85, capsize=1.6, label="SAPEX-MP")
    ax_c2.errorbar(fpo[gmo], sub_ol.loc[gmo, "greedy_fct_ms_mean"] / 1000.0,
                   yerr=sub_ol.loc[gmo, "greedy_fct_ms_ci95"] / 1000.0,
                   color="#009E73", marker="^", linestyle="--", linewidth=1.45, capsize=1.6, label="MP-OLIA")
    ax_c2.set_xticks([0, 25, 50, 75, 100])
    ax_c2.set_ylim(2.55, 4.38)
    ax_c2.set_xlabel("SAPEX Share (%)")
    ax_c2.set_ylabel("FCT (s)", fontsize=7.2)
    ax_c2.legend(frameon=False, loc="upper right", fontsize=6.3, ncol=2,
                 columnspacing=0.45, handlelength=1.25)

    _save(fig, "fig5_failover_coexistence")


# ---------------------------------------------------------------------------
# Figure 6: Multi-ISD Scalability & Overhead — ZERO Dual Axes
# ---------------------------------------------------------------------------

def plot_fig6_scalability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp6_summary.csv"))
    df_b = pd.read_csv(os.path.join(RES_DIR, "exp6b_dims_summary.csv"))
    fig, axes = plt.subplots(1, 3, figsize=(7.05, 2.18))

    scales = [20, 50, 100, 150]
    xlabels = ["20\n(16)", "50\n(32)", "100\n(64)", "150\n(128)"]
    x = np.arange(len(scales))

    # Panel (a): Congested Multi-ISD Aggregate Goodput
    ax = axes[0]
    _style_ax(ax)
    for alg in ["lowest_latency", "dynamic_min_rtt", "floss", "mpquic_olia", "disjoint_olia", "sapex2_mp"]:
        sub = df[df["algorithm"] == alg].sort_values("n_ases")
        lw = 2.2 if alg == "sapex2_mp" else (1.65 if "olia" in alg else 1.3)
        ls = "--" if alg == "disjoint_olia" else "-"
        ax.errorbar(x, sub["aggregate_goodput_mbps_mean"], yerr=sub["aggregate_goodput_mbps_ci95"],
                    color=PAL[alg], marker=MARKERS[alg], linewidth=lw, linestyle=ls, capsize=1.8, label=LABELS[alg])
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels)
    ax.set_ylim(40, 535)
    ax.set_xlabel("ASes (Active Flows)")
    ax.set_ylabel("Aggregate Goodput (Mbps)")
    ax.set_title("(a) Multi-ISD CC Goodput")
    ax.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="none",
              loc="upper left", fontsize=6.1, ncol=2, columnspacing=0.35, handlelength=1.25)

    # Panel (b): Per-Host Decision Latency (Single Y-Axis, us)
    ax = axes[1]
    _style_ax(ax)
    s2 = df[df["algorithm"] == "sapex2_mp"].sort_values("n_ases")
    ol = df[df["algorithm"] == "mpquic_olia"].sort_values("n_ases")
    do = df[df["algorithm"] == "disjoint_olia"].sort_values("n_ases")
    ax.errorbar(x, s2["decision_us_p99_mean"], yerr=s2["decision_us_p99_ci95"],
                color="#56B4E9", marker="s", linestyle="--", linewidth=1.4, capsize=1.8, label="SAPEX p99")
    ax.errorbar(x, do["decision_us_mean_mean"], yerr=do["decision_us_mean_ci95"],
                color="#117733", marker="P", linewidth=1.5, capsize=1.8, label="Disjoint-OLIA")
    ax.errorbar(x, s2["decision_us_mean_mean"], yerr=s2["decision_us_mean_ci95"],
                color="#0072B2", marker="o", linewidth=2.15, capsize=1.8, label="SAPEX Mean")
    ax.errorbar(x, ol["decision_us_mean_mean"], yerr=ol["decision_us_mean_ci95"],
                color="#009E73", marker="^", linewidth=1.4, capsize=1.8, label="MPQUIC-OLIA")
    ax.axhline(500.0, color="#64748B", linestyle=":", linewidth=1.0)
    ax.text(3.02, 514, "0.5 ms (<0.1% core/flow)", ha="right", fontsize=6.1, color="#475569")
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels)
    ax.set_xlabel("ASes (Active Flows)")
    ax.set_ylabel(r"Decision Latency ($\mu$s)")
    ax.set_ylim(0, 760)
    ax.set_title("(b) Per-Flow Epoch Latency")
    ax.legend(frameon=False, loc="upper left", fontsize=6.1, ncol=2,
              columnspacing=0.35, handlelength=1.25)

    # Panel (c): Linear Host Memory Scaling vs. Active Destinations D (Single X, Single Y)
    ax = axes[2]
    _style_ax(ax)
    d_sub = df_b[df_b["sweep_dim"] == "destinations"].sort_values("param_value")
    p_sub = df_b[df_b["sweep_dim"] == "path_cap"].sort_values("param_value")

    ax.errorbar(d_sub["param_value"], d_sub["host_memory_kib_mean"], yerr=d_sub["host_memory_kib_ci95"],
                color="#0072B2", marker="o", linewidth=2.15, capsize=1.9,
                label=r"SAPEX ($|\mathcal{P}|{=}12$)")
    d_vals = d_sub["param_value"].to_numpy(dtype=float)
    ax.plot(d_vals, 1.875 * d_vals, color="#009E73", linestyle="--", marker="^", markersize=3.5,
            linewidth=1.45, label="MPQUIC-OLIA (1.9 KiB/dest)")

    p24 = float(p_sub[p_sub["param_value"] == 24]["host_memory_kib_mean"].iloc[0])
    p48 = float(p_sub[p_sub["param_value"] == 48]["host_memory_kib_mean"].iloc[0])
    ax.scatter([8, 8], [p24, p48], color=["#E69F00", "#D55E00"], marker="D", s=24, zorder=5)
    ax.text(8.0, p24 + 13, r"$|\mathcal{P}|{=}24$", ha="center", fontsize=6.4, color="#B45309")
    ax.text(9.8, p48 - 10, "$|\\mathcal{P}|{=}48$\n($D{=}8$)", ha="left", va="center", fontsize=6.0, color="#C2410C")
    ax.annotate("6.4 KiB/dest\nmarginal", xy=(35, 229), xytext=(24, 108),
                fontsize=6.4, fontweight="bold", color="#0072B2",
                arrowprops=dict(arrowstyle="->", color="#0072B2", lw=0.9))

    ax.set_xlabel("Active Destinations $D$")
    ax.set_ylabel("Per-Host Memory (KiB)")
    ax.set_xlim(-1, 51)
    ax.set_ylim(-10, 368)
    ax.set_title("(c) Host Memory Scaling")
    ax.legend(frameon=False, loc="upper left", fontsize=6.4)

    fig.tight_layout()
    _save(fig, "fig6_scalability")


def main():
    plot_fig1_architecture()
    plot_fig2_load_ratio()
    plot_fig3_stability()
    plot_fig4_shared_bottleneck()
    plot_fig5_failover_coexistence()
    plot_fig6_scalability()


if __name__ == "__main__":
    main()
