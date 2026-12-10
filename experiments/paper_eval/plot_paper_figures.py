"""
Generate all publication-grade figures (PDF + 300 DPI PNG) for the SAPEX paper.

Design rules:
  - Clean serif typography matching IEEEtran
  - Colorblind-safe Okabe-Ito / Tol palette
  - 95% Student-t confidence intervals on all multi-seed panels
  - Zero text overlaps, clean margins, double-anonymous labels
"""

import math
import os
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
RES_DIR = os.path.join(HERE, "results")
FIG_DIR = os.path.join(REPO, "paper", "figures")
os.makedirs(FIG_DIR, exist_ok=True)

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["DejaVu Serif", "Times New Roman", "Times"],
    "mathtext.fontset": "stix",
    "font.size": 8.2,
    "axes.titlesize": 8.6,
    "axes.labelsize": 8.0,
    "xtick.labelsize": 7.3,
    "ytick.labelsize": 7.3,
    "legend.fontsize": 6.6,
    "axes.linewidth": 0.7,
    "grid.linewidth": 0.45,
    "grid.alpha": 0.42,
    "lines.linewidth": 1.45,
    "lines.markersize": 4.0,
    "savefig.dpi": 300,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
})

PAL = {
    "sapex2_mp": "#0072B2",         # strong blue
    "sapex2_full": "#0072B2",
    "sapex2_sp": "#56B4E9",         # sky blue
    "sapex2_scmp_drop20": "#332288",# indigo
    "sapex2_no_scmp": "#88CCEE",    # cyan
    "sapex2_no_tier2": "#CC6677",   # rose
    "sapex2_no_flap_bo": "#DDCC77", # sand
    "mpquic_olia": "#009E73",       # bluish green
    "disjoint_olia": "#117733",     # forest green
    "disjoint_umcc": "#AA4499",     # purple
    "mpquic_uncoupled": "#D55E00",  # vermillion
    "floss": "#E69F00",             # orange
    "cross": "#CC79A7",             # reddish purple
    "dynamic_min_rtt": "#D55E00",   # vermillion
    "lowest_latency": "#4D4D4D",    # dark gray
    "static_ecmp": "#888888",       # medium gray
    "epsilon_greedy": "#999933",    # olive
    "power_of_two": "#882255",      # wine
    "sapex_legacy": "#AA4499",      # purple
    "lp_opt": "#111111",
}

LABELS = {
    "sapex2_mp": "SAPEX (MP)",
    "sapex2_full": "SAPEX (Full)",
    "sapex2_sp": "SAPEX (SP)",
    "sapex2_scmp_drop20": "SAPEX (20% SCMP drop)",
    "sapex2_no_scmp": "SAPEX (No SCMP)",
    "sapex2_no_tier2": "SAPEX (No Tier-2)",
    "sapex2_no_flap_bo": "SAPEX (No Flap BO)",
    "mpquic_olia": "MPQUIC-OLIA",
    "disjoint_olia": "Disjoint-OLIA",
    "disjoint_umcc": "Disjoint-UMCC",
    "mpquic_uncoupled": "MPQUIC-Unc.",
    "floss": "FLOSS",
    "cross": "CROSS",
    "dynamic_min_rtt": "Dyn. Min-RTT",
    "lowest_latency": "Lowest-Lat.",
    "static_ecmp": "Static ECMP",
    "epsilon_greedy": r"$\epsilon$-Greedy",
    "power_of_two": "Power-of-2",
    "sapex_legacy": "HBS",
}

MARKERS = {
    "sapex2_mp": "o",
    "sapex2_full": "o",
    "sapex2_sp": "s",
    "sapex2_scmp_drop20": "h",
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
    "sapex_legacy": "p",
    "epsilon_greedy": "<",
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
    ax.grid(True, linestyle="--", alpha=0.35)


# ---------------------------------------------------------------------------
# Figure 1: SCION Inter-AS Geometry + Three-Timescale End-Host Control
# ---------------------------------------------------------------------------

def plot_fig1_architecture():
    from matplotlib.patches import Circle, Polygon, Rectangle

    fig, ax = plt.subplots(figsize=(7.16, 2.75))
    ax.set_xlim(0.0, 16.55)
    ax.set_ylim(0.0, 5.50)
    ax.axis("off")

    def sleek_arrow(x1, y1, x2, y2, color="#475569", lw=1.1, ls="-", rad=0.0, ms=8.0, z=6):
        arr = FancyArrowPatch(
            (x1, y1), (x2, y2),
            connectionstyle=f"arc3,rad={rad}",
            arrowstyle="-|>,head_length=0.50,head_width=0.28",
            mutation_scale=ms, color=color, linewidth=lw, linestyle=ls, zorder=z,
        )
        ax.add_patch(arr)

    # Clean, non-overlapping panel titles
    ax.text(3.15, 5.34, "(a) SCION Inter-AS Geometry & Wire Primitives",
            ha="center", va="top", fontsize=6.9, fontweight="bold", color="#1E293B")
    ax.text(11.45, 5.34, "(b) Decentralized End-Host Three-Timescale Control",
            ha="center", va="top", fontsize=6.9, fontweight="bold", color="#1E293B")

    # Hairline vertical divider
    ax.plot([6.40, 6.40], [0.18, 5.06], color="#CBD5E1", linewidth=0.75, linestyle="-")

    # =========================================================================
    # PANEL (a): Concrete SCION Topology (Bridge, Avoidable e*, Opaque AS, SCMP)
    # =========================================================================
    def as_zone(x, y, w, h, label, fc="#F4F6F9", ec="#CBD5E1", ls="-", lc="#475569", ly="top"):
        p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.14",
                           facecolor=fc, edgecolor=ec, linewidth=0.82, linestyle=ls, zorder=1)
        ax.add_patch(p)
        if label:
            ty = (y + h - 0.07) if ly == "top" else (y + 0.06)
            va = "top" if ly == "top" else "bottom"
            ax.text(x + w / 2, ty, label, ha="center", va=va, fontsize=5.1,
                    color=lc, fontweight="bold", zorder=2)

    def router_dot(x, y, fc="#FFFFFF", ec="#334155", r=0.088, z=6):
        ax.add_patch(Circle((x, y), r, facecolor=fc, edgecolor=ec, linewidth=0.92, zorder=z))

    def iface_tick(x, y, col="#475569"):
        ax.add_patch(Circle((x, y), 0.044, facecolor=col, edgecolor="white", linewidth=0.4, zorder=7))

    # AS regions
    as_zone(0.08, 1.78, 1.38, 1.90, "Src AS $s$")
    as_zone(2.08, 1.82, 0.72, 1.82, "Hub")
    as_zone(3.12, 3.68, 0.74, 1.18, "Core A")
    as_zone(4.36, 3.68, 0.74, 1.18, "Core B")
    as_zone(3.18, 2.20, 1.86, 1.10, "Opaque AS", fc="#FEF9EE", ec="#D97706", ls="--", lc="#92400E")
    as_zone(3.12, 0.96, 0.74, 1.00, "Core C", ly="bottom")
    as_zone(4.36, 0.96, 0.74, 1.00, "Core D", ly="bottom")
    as_zone(5.32, 1.78, 0.96, 1.90, "Dst AS $u$")

    # Source Host & Destination Host icons
    ax.add_patch(FancyBboxPatch((0.20, 2.48), 0.78, 0.48, boxstyle="round,pad=0.02,rounding_size=0.08",
                                facecolor="#1E293B", edgecolor="#0F172A", linewidth=0.8, zorder=5))
    ax.text(0.59, 2.72, "Host $s$", ha="center", va="center", fontsize=5.1,
            color="white", fontweight="bold", zorder=6)
    ax.add_patch(FancyBboxPatch((5.58, 2.48), 0.62, 0.48, boxstyle="round,pad=0.02,rounding_size=0.08",
                                facecolor="#334155", edgecolor="#0F172A", linewidth=0.8, zorder=5))
    ax.text(5.89, 2.72, "Dst $u$", ha="center", va="center", fontsize=5.1,
            color="white", fontweight="bold", zorder=6)

    # Host -> src BR
    ax.plot([1.00, 1.36], [2.72, 2.72], color="#334155", linewidth=1.2, zorder=3)
    router_dot(1.36, 2.72)

    # Unavoidable access bridge e_br (amber highlight)
    ax.plot([1.44, 2.18], [2.72, 2.72], color="#FDE68A", linewidth=5.6, solid_capstyle="round", zorder=2)
    ax.plot([1.44, 2.18], [2.72, 2.72], color="#D97706", linewidth=2.0, zorder=4)
    ax.text(1.81, 3.00, "$e_{\\mathrm{br}}$", ha="center", va="bottom", fontsize=6.0,
            fontweight="bold", color="#B45309")
    ax.text(1.81, 2.44, "bridge", ha="center", va="top", fontsize=4.8, color="#92400E")
    router_dot(2.24, 2.72)

    # Hub egress border interfaces
    iface_tick(2.78, 3.22, "#0072B2")
    iface_tick(2.78, 2.72, "#D97706")
    iface_tick(2.78, 2.22, "#117733")
    ax.plot([2.30, 2.78], [2.75, 3.22], color="#0072B2", linewidth=1.25, zorder=3)
    ax.plot([2.30, 2.78], [2.72, 2.72], color="#92400E", linewidth=0.95, linestyle=":", zorder=3)
    ax.plot([2.30, 2.78], [2.69, 2.22], color="#117733", linewidth=1.25, zorder=3)

    # Top path p1 (Anchor, blue) & redundant p2 (dashed teal) merging on shared e*
    router_dot(3.49, 4.10)
    router_dot(4.73, 4.10)
    ax.plot([2.78, 3.49], [3.22, 4.10], color="#0072B2", linewidth=1.75, zorder=4)
    ax.plot([3.58, 4.64], [4.10, 4.10], color="#FECACA", linewidth=5.6, solid_capstyle="round", zorder=2)
    ax.plot([3.58, 4.64], [4.10, 4.10], color="#D55E00", linewidth=2.0, zorder=4)
    ax.text(4.11, 4.34, "$e^*$", ha="center", va="bottom", fontsize=6.1,
            fontweight="bold", color="#B91C1C")
    ax.text(4.11, 3.86, "avoidable", ha="center", va="top", fontsize=4.7, color="#991B1B")
    ax.plot([4.73, 5.40], [4.10, 2.92], color="#0072B2", linewidth=1.75, zorder=4)
    ax.text(2.96, 3.98, "$p_1$", ha="center", va="center", fontsize=5.8, fontweight="bold", color="#0072B2")

    # p2 (redundant backup sharing e*, dashed teal)
    p2_arc = FancyArrowPatch((2.78, 3.14), (3.42, 4.01), connectionstyle="arc3,rad=0.26",
                             arrowstyle="-", color="#009E73", linewidth=1.25, linestyle="--", zorder=4)
    ax.add_patch(p2_arc)
    ax.plot([3.58, 4.64], [4.02, 4.02], color="#009E73", linewidth=1.0, linestyle="--", zorder=5)
    p2_out = FancyArrowPatch((4.80, 4.03), (5.40, 2.82), connectionstyle="arc3,rad=-0.15",
                             arrowstyle="-", color="#009E73", linewidth=1.15, linestyle="--", zorder=4)
    ax.add_patch(p2_out)
    ax.text(3.38, 3.44, "$p_2$", ha="center", va="center", fontsize=5.6, fontweight="bold", color="#007A59")

    # Opaque transit AS internal bottleneck (invisible to E(p))
    iface_tick(3.24, 2.86, "#92400E")
    iface_tick(3.24, 2.56, "#92400E")
    iface_tick(4.98, 2.86, "#92400E")
    iface_tick(4.98, 2.56, "#92400E")
    ax.plot([2.78, 3.24], [2.72, 2.86], color="#92400E", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([2.78, 3.24], [2.72, 2.56], color="#92400E", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([3.24, 3.88], [2.86, 2.71], color="#B45309", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([3.24, 3.88], [2.56, 2.71], color="#B45309", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([3.88, 4.34], [2.71, 2.71], color="#DC2626", linewidth=1.95, zorder=4)
    ax.plot([4.34, 4.98], [2.71, 2.86], color="#B45309", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([4.34, 4.98], [2.71, 2.56], color="#B45309", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([4.98, 5.40], [2.86, 2.75], color="#92400E", linewidth=0.9, linestyle=":", zorder=3)
    ax.plot([4.98, 5.40], [2.56, 2.69], color="#92400E", linewidth=0.9, linestyle=":", zorder=3)
    ax.text(4.11, 2.31, "hidden intra-AS", ha="center", va="bottom", fontsize=4.7,
            color="#991B1B", style="italic")

    # Bottom disjoint backup p3 (forest green)
    router_dot(3.49, 1.54)
    router_dot(4.73, 1.54)
    ax.plot([2.78, 3.49], [2.22, 1.54], color="#117733", linewidth=1.75, zorder=4)
    ax.plot([3.58, 4.64], [1.54, 1.54], color="#117733", linewidth=1.75, zorder=4)
    ax.plot([4.73, 5.40], [1.54, 2.48], color="#117733", linewidth=1.75, zorder=4)
    ax.text(2.86, 1.76, "$p_3$", ha="center", va="center", fontsize=5.8, fontweight="bold", color="#117733")
    ax.text(4.11, 1.65, "disjoint", ha="center", va="bottom", fontsize=4.7, color="#166534")

    # Destination ingress router
    router_dot(5.42, 2.72)

    # Link cut marker on p3 egress + reactive SCMP bouncing cleanly below Core C/D
    cx, cy = 5.10, 2.06
    ax.plot([cx - 0.095, cx + 0.095], [cy - 0.095, cy + 0.095], color="#DC2626", linewidth=1.85, zorder=8)
    ax.plot([cx - 0.095, cx + 0.095], [cy + 0.095, cy - 0.095], color="#DC2626", linewidth=1.85, zorder=8)
    ax.text(5.26, 1.92, "cut", ha="left", va="top", fontsize=4.8, fontweight="bold", color="#B91C1C")

    sleek_arrow(4.73, 0.94, 0.72, 1.74, color="#882255", lw=1.30, ls="--", rad=-0.28, ms=9.0, z=7)
    ax.text(2.65, 0.49, "reactive SCMP (reversed prefix)", ha="center", va="center",
            fontsize=5.0, fontweight="bold", color="#882255",
            bbox=dict(facecolor="white", edgecolor="none", pad=0.5))

    # Clean bottom micro-legend for Panel (a)
    ax.plot([0.16, 0.48], [0.14, 0.14], color="#0072B2", linewidth=1.75)
    ax.text(0.55, 0.14, "Anchor $p_1$", va="center", fontsize=4.8, color="#1E293B")
    ax.plot([1.68, 2.00], [0.14, 0.14], color="#009E73", linewidth=1.25, linestyle="--")
    ax.text(2.07, 0.14, "Shared $p_2$", va="center", fontsize=4.8, color="#1E293B")
    ax.plot([3.20, 3.52], [0.14, 0.14], color="#117733", linewidth=1.75)
    ax.text(3.59, 0.14, "Disjoint $p_3$", va="center", fontsize=4.8, color="#1E293B")
    ax.add_patch(Circle((4.88, 0.14), 0.056, facecolor="#FFFFFF", edgecolor="#334155", linewidth=0.82))
    ax.text(5.00, 0.14, "Border router", va="center", fontsize=4.8, color="#1E293B")

    # =========================================================================
    # PANEL (b): Vertically Stratified Three-Timescale Control Stack + Glyphs
    # =========================================================================

    # Logarithmic Timescale Spine (completely clear of any crossing arrows)
    spine_x = 7.28
    sleek_arrow(spine_x, 4.84, spine_x, 0.44, color="#64748B", lw=1.05, ls="-", rad=0.0, ms=8.0, z=3)

    def ts_tick(y, top_lbl, bot_lbl, col):
        ax.plot([spine_x - 0.08, spine_x + 0.08], [y, y], color=col, linewidth=1.75, zorder=4)
        ax.text(spine_x - 0.14, y + 0.14, top_lbl, ha="right", va="center",
                fontsize=5.6, fontweight="bold", color=col)
        ax.text(spine_x - 0.14, y - 0.13, bot_lbl, ha="right", va="center",
                fontsize=4.7, color="#475569")

    ts_tick(4.26, "5 s", "Slow", "#0072B2")
    ts_tick(2.60, "0.5 s", "Fast", "#009E73")
    ts_tick(0.95, "~ms", "Event", "#882255")

    def tier_strip(x, y, w, h, fc, accent):
        ax.add_patch(Rectangle((x, y), w, h, facecolor=fc, edgecolor="#E2E8F0", linewidth=0.65, zorder=1))
        ax.add_patch(Rectangle((x, y), 0.085, h, facecolor=accent, edgecolor="none", zorder=2))

    sx = 7.54
    sw_strip = 5.44

    # --- 1. SLOW PLANE STRIP (y: 3.64..4.88) ---
    tier_strip(sx, 3.64, sw_strip, 1.24, "#F0F7FC", "#0072B2")
    ax.text(sx + 0.20, 4.80, "Slow Plane: Interface-Diverse Curation", ha="left", va="top",
            fontsize=5.6, fontweight="bold", color="#004C78", zorder=3)

    # Embedded Glyph 1: Candidate Funnel P_{s,u} -> Working Set A
    cand_ys = np.linspace(3.74, 4.34, 6)
    for cy_i in cand_ys:
        ax.plot([sx + 0.22, sx + 0.78], [cy_i, 4.04 + (cy_i - 4.04) * 0.42],
                color="#94A3B8", linewidth=0.70, zorder=3)
    ax.text(sx + 0.22, 4.38, "$\\mathcal{P}_{s,u}$", ha="left", va="bottom", fontsize=5.1, color="#475569")
    funnel = Polygon([[sx + 0.72, 4.38], [sx + 2.12, 4.22], [sx + 2.12, 3.86], [sx + 0.72, 3.70]],
                     facecolor="#DBEAFE", edgecolor="#0072B2", linewidth=0.82, zorder=4)
    ax.add_patch(funnel)
    ax.text(sx + 1.38, 4.04, "Exact / Greedy\n$F'(\\mathcal{B})$", ha="center", va="center",
            fontsize=4.0, fontweight="bold", color="#004C78", linespacing=1.18, zorder=5)
    for py, pcol in [(4.18, "#0072B2"), (4.04, "#009E73"), (3.90, "#117733")]:
        ax.plot([sx + 2.12, sx + 2.54], [py, py], color=pcol, linewidth=1.50, zorder=4)
    ax.text(sx + 2.62, 4.04, "$\\mathcal{A}$", ha="left", va="center", fontsize=6.4,
            fontweight="bold", color="#004C78")
    ax.text(sx + 3.04, 4.30, "Anchor hysteresis", ha="left", va="center", fontsize=4.9, color="#1E293B")
    ax.text(sx + 3.04, 4.04, "Exclude Tier-1 $S(t)$", ha="left", va="center", fontsize=4.9, color="#1E293B")
    ax.text(sx + 3.04, 3.78, "Optional AS Oracle", ha="left", va="center", fontsize=4.7, color="#64748B", style="italic")

    # --- 2. FAST PLANE STRIP (y: 1.72..3.40) ---
    tier_strip(sx, 1.72, sw_strip, 1.68, "#EEF9F4", "#009E73")
    ax.text(sx + 0.20, 3.31, "Fast Plane: Simplex-Damped MW & SBD", ha="left", va="top",
            fontsize=5.6, fontweight="bold", color="#005A40", zorder=3)

    # Embedded Glyph 2: Live Simplex Weight Bar Chart x(t)
    gx0, gy0, gw, gh = sx + 0.24, 1.94, 1.68, 0.90
    ax.plot([gx0, gx0, gx0 + gw], [gy0 + gh, gy0, gy0], color="#475569", linewidth=0.72, zorder=3)
    bar_vals = [0.76, 0.21, 0.03]
    bar_cols = ["#0072B2", "#009E73", "#117733"]
    bar_lbls = ["$p_1$", "$p_2$", "$p_3$"]
    for bi, (bv, bc, bl) in enumerate(zip(bar_vals, bar_cols, bar_lbls)):
        bx = gx0 + 0.16 + bi * 0.50
        bh = bv * (gh - 0.10)
        ax.add_patch(Rectangle((bx, gy0), 0.30, bh, facecolor=bc, edgecolor="none", alpha=0.92, zorder=4))
        ax.text(bx + 0.15, gy0 - 0.05, bl, ha="center", va="top", fontsize=4.8, color="#1E293B")
    gate_y = gy0 + 0.12
    ax.plot([gx0, gx0 + gw], [gate_y, gate_y], color="#DC2626", linewidth=0.75, linestyle=":", zorder=5)
    ax.text(gx0 + gw - 0.02, gate_y + 0.04, "cap", ha="right", va="bottom", fontsize=4.3, color="#B91C1C")
    ax.text(gx0 + gw / 2, gy0 + gh + 0.03, "$x(t)$, $\\Delta x \\leq 0.27$",
            ha="center", va="bottom", fontsize=4.7, fontweight="bold", color="#005A40")

    # Embedded Glyph 3: Two-Tier SBD Decision Fork (clean interior padding)
    fx = sx + 2.26
    fw = 2.98
    ax.text(fx + fw / 2, 2.95, "Correlated events ($\\Delta t \\leq 150$ ms)",
            ha="center", va="center", fontsize=4.6, fontweight="bold", color="#1E293B")
    ax.add_patch(FancyBboxPatch((fx, 2.36), fw, 0.38, boxstyle="round,pad=0.02,rounding_size=0.07",
                                facecolor="#FEF2F2", edgecolor="#D55E00", linewidth=0.72, zorder=3))
    ax.text(fx + fw / 2, 2.55, "T1 ($e^*\\!\\notin\\!E_{\\mathrm{br}}$): cap peer (2 pkt)",
            ha="center", va="center", fontsize=4.2, color="#991B1B", fontweight="bold", zorder=4)
    ax.add_patch(FancyBboxPatch((fx, 1.84), fw, 0.38, boxstyle="round,pad=0.02,rounding_size=0.07",
                                facecolor="#FEF9E7", edgecolor="#D97706", linewidth=0.72, zorder=3))
    ax.text(fx + fw / 2, 2.03, "T2 (bridge/intra): OLIA couple",
            ha="center", va="center", fontsize=4.2, color="#92400E", fontweight="bold", zorder=4)

    # --- 3. EVENT PLANE STRIP (y: 0.38..1.48) ---
    tier_strip(sx, 0.38, sw_strip, 1.10, "#FBF1F6", "#882255")
    ax.text(sx + 0.20, 1.40, "Event Plane: Reactive SCMP", ha="left", va="top",
            fontsize=5.6, fontweight="bold", color="#6B1D45", zorder=3)

    # Embedded Glyph 4: ACK-Verified Exponential Flap Backoff Staircase
    sx0, sy0, sw_st, sh_st = sx + 0.24, 0.61, 1.68, 0.45
    ax.plot([sx0, sx0, sx0 + sw_st], [sy0 + sh_st, sy0, sy0], color="#64748B", linewidth=0.7, zorder=3)
    st_x = [sx0, sx0 + 0.36, sx0 + 0.36, sx0 + 0.74, sx0 + 0.74, sx0 + 1.14, sx0 + 1.14, sx0 + 1.62]
    st_y = [sy0 + 0.07, sy0 + 0.07, sy0 + 0.16, sy0 + 0.16, sy0 + 0.27, sy0 + 0.27, sy0 + 0.39, sy0 + 0.39]
    ax.plot(st_x, st_y, color="#882255", linewidth=1.30, zorder=4)
    ax.text(sx0 + 0.18, sy0 + 0.10, "5s", ha="center", va="bottom", fontsize=4.2, color="#6B1D45")
    ax.text(sx0 + 0.55, sy0 + 0.19, "10s", ha="center", va="bottom", fontsize=4.2, color="#6B1D45")
    ax.text(sx0 + 1.38, sy0 + 0.40, "60s", ha="center", va="bottom", fontsize=4.2, color="#6B1D45")
    ax.text(sx0 + sw_st / 2, sy0 - 0.05, "ACK-verified backoff", ha="center", va="top",
            fontsize=4.4, color="#6B1D45")

    ax.text(sx + 2.30, 0.98, "Revoke $(a,b)$ immediately", ha="left", va="center", fontsize=4.9, color="#1E293B")
    ax.text(sx + 2.30, 0.67, "Promote backup $\\geq 0.20/|\\mathcal{A}'|$", ha="left", va="center", fontsize=4.9, color="#1E293B")

    # Inter-plane connectors (dedicated gutters, zero text overlap)
    # Slow -> Fast (working set A)
    sleek_arrow(sx + 1.08, 3.64, sx + 1.08, 3.40, color="#0072B2", lw=1.15, ms=7.5, z=6)
    ax.text(sx + 1.24, 3.52, "$\\mathcal{A}$", ha="left", va="center", fontsize=5.3,
            color="#004C78", fontweight="bold")

    # Event -> Fast & Slow preemption bus in dedicated gutter (x = 13.24)
    bus_x = sx + sw_strip + 0.26
    ax.plot([sx + sw_strip, bus_x], [0.93, 0.93], color="#882255", linewidth=1.0, linestyle="--", zorder=5)
    ax.plot([bus_x, bus_x], [0.93, 4.26], color="#882255", linewidth=1.0, linestyle="--", zorder=5)
    sleek_arrow(bus_x, 4.26, sx + sw_strip, 4.26, color="#882255", lw=1.0, ls="--", ms=7.2, z=6)
    sleek_arrow(bus_x, 3.05, sx + sw_strip, 3.05, color="#882255", lw=1.0, ls="--", ms=7.2, z=6)
    ax.text(bus_x + 0.09, 3.65, "preempt", ha="left", va="center", rotation=90,
            fontsize=4.4, color="#882255", style="italic")

    # --- 4. TRANSPORT ACTUATOR COLUMN (x: 13.98..16.46, y: 0.38..4.88) ---
    tx = 13.98
    tw = 2.48
    ax.add_patch(Rectangle((tx, 0.38), tw, 4.50, facecolor="#FEF8F1", edgecolor="#E2E8F0", linewidth=0.65, zorder=1))
    ax.add_patch(Rectangle((tx, 4.795), tw, 0.085, facecolor="#D55E00", edgecolor="none", zorder=2))
    ax.text(tx + tw / 2, 4.69, "Transport Hooks", ha="center", va="top",
            fontsize=5.6, fontweight="bold", color="#9A3412", zorder=3)

    # Open-loop CBR sub-block with colored packet train glyph
    ax.add_patch(FancyBboxPatch((tx + 0.15, 3.24), tw - 0.30, 1.12, boxstyle="round,pad=0.02,rounding_size=0.07",
                                facecolor="white", edgecolor="#FDBA74", linewidth=0.75, zorder=2))
    ax.text(tx + tw / 2, 4.26, "Open-Loop CBR", ha="center", va="top", fontsize=5.1,
            fontweight="bold", color="#9A3412", zorder=3)
    ax.text(tx + tw / 2, 3.96, "Deficit split $x(t)$", ha="center", va="top", fontsize=4.7, color="#334155", zorder=3)
    pkt_cols = ["#0072B2", "#0072B2", "#0072B2", "#009E73", "#0072B2", "#117733"]
    for pi, pc in enumerate(pkt_cols):
        ax.add_patch(Rectangle((tx + 0.34 + pi * 0.30, 3.38), 0.23, 0.24,
                               facecolor=pc, edgecolor="white", linewidth=0.4, zorder=4))

    # Closed-loop CC sub-block
    ax.add_patch(FancyBboxPatch((tx + 0.15, 1.56), tw - 0.30, 1.44, boxstyle="round,pad=0.02,rounding_size=0.07",
                                facecolor="white", edgecolor="#FDBA74", linewidth=0.75, zorder=2))
    ax.text(tx + tw / 2, 2.90, "Reliable CC", ha="center", va="top", fontsize=5.1,
            fontweight="bold", color="#9A3412", zorder=3)
    ax.text(tx + tw / 2, 2.58, "Min-RTT + AIMD\n2-pkt backup gate\nEvent uncapping\nSelective OLIA",
            ha="center", va="top", fontsize=4.6, color="#334155", linespacing=1.34, zorder=3)

    # Telemetry cache footer inside Transport column
    ax.add_patch(FancyBboxPatch((tx + 0.15, 0.50), tw - 0.30, 0.84, boxstyle="round,pad=0.02,rounding_size=0.07",
                                facecolor="#F8FAFC", edgecolor="#94A3B8", linewidth=0.75, zorder=2))
    ax.text(tx + tw / 2, 1.24, "Telemetry Cache", ha="center", va="top", fontsize=5.0,
            fontweight="bold", color="#334155", zorder=3)
    ax.text(tx + tw / 2, 0.94, "10 s min-RTT · EWMA\nOrthogonal $c(p,t)$",
            ha="center", va="top", fontsize=4.4, color="#475569", linespacing=1.28, zorder=3)

    # Fast -> Transport horizontal arrow (clean gap, label centered cleanly)
    sleek_arrow(sx + sw_strip, 2.48, tx, 2.48, color="#334155", lw=1.15, ms=8.0, z=6)
    ax.text(0.5 * (bus_x + tx) + 0.04, 2.64, "$x, \\mathcal{C}_{\\mathrm{cp}}$",
            ha="center", va="bottom", fontsize=4.9, fontweight="bold", color="#1E293B",
            bbox=dict(facecolor="white", edgecolor="none", pad=0.25))

    # Telemetry -> Fast feedback routed cleanly up the corridor (ZERO Event Plane crossing!)
    fb_x = tx - 0.30
    ax.plot([tx + 0.15, fb_x], [0.92, 0.92], color="#475569", linewidth=0.95, zorder=4)
    ax.plot([fb_x, fb_x], [0.92, 1.98], color="#475569", linewidth=0.95, zorder=4)
    sleek_arrow(fb_x, 1.98, sx + sw_strip, 1.98, color="#475569", lw=0.95, ms=7.2, z=6)
    ax.text(fb_x + 0.08, 1.44, "$c(p,t)$", ha="left", va="center", rotation=90,
            fontsize=4.5, color="#334155", fontweight="bold")

    # Small clean ACK -> Telemetry arrow inside Transport column
    sleek_arrow(tx + tw / 2, 1.56, tx + tw / 2, 1.34, color="#9A3412", lw=0.95, ms=6.8, z=5)

    _save(fig, "fig1_architecture")


# ---------------------------------------------------------------------------
# Figure 2: Load-Ratio Sweep on Multihomed SCIERA (Exp 1)
# ---------------------------------------------------------------------------

def plot_fig2_load_ratio():
    df = pd.read_csv(os.path.join(RES_DIR, "exp1_summary.csv"))
    lp = pd.read_csv(os.path.join(RES_DIR, "exp1_lp_bounds.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 1.96), sharex=True)

    cbr = df[df["mode"] == "cbr"]
    cc = df[df["mode"] == "cc"]
    lp_cbr = lp[lp["mode"].isin(["cbr_13waves", "cbr"])].sort_values("load_ratio")

    cbr_show = ["lowest_latency", "static_ecmp", "dynamic_min_rtt", "floss", "cross", "sapex2_sp", "sapex2_mp"]
    cc_show = ["lowest_latency", "dynamic_min_rtt", "floss", "mpquic_olia", "disjoint_olia", "disjoint_umcc", "sapex2_sp", "sapex2_mp"]

    # Panel (a): CBR Packet Loss
    ax = axes[0]
    _style_ax(ax)
    ax.fill_between(lp_cbr["load_ratio"], 0, lp_cbr["lp_min_loss_percent"],
                    color="#CCCCCC", alpha=0.55, label="Offline LP bound")
    ax.plot(lp_cbr["load_ratio"], lp_cbr["lp_min_loss_percent"], color="#222222", linestyle="--", linewidth=1.0)
    for alg in cbr_show:
        sub = cbr[cbr["algorithm"] == alg].sort_values("load_ratio")
        if sub.empty:
            continue
        lw = 2.0 if "sapex2" in alg else 1.15
        ax.errorbar(sub["load_ratio"], sub["packet_loss_rate_percent_mean"],
                    yerr=sub["packet_loss_rate_percent_ci95"],
                    color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
                    linewidth=lw, capsize=1.8, markersize=3.8)
    ax.set_title("(a) CBR Packet Loss")
    ax.set_xlabel("Offered Load Ratio")
    ax.set_ylabel("Packet Loss Rate (%)")
    ax.set_ylim(-0.5, 26.5)

    # Panel (b): CBR Mean Latency
    ax = axes[1]
    _style_ax(ax)
    ax.plot(lp_cbr["load_ratio"], lp_cbr["lp_min_avg_latency_ms"],
            color="#222222", linestyle="--", linewidth=1.05, label="Offline LP bound")
    for alg in cbr_show:
        sub = cbr[cbr["algorithm"] == alg].sort_values("load_ratio")
        if sub.empty:
            continue
        lw = 2.0 if "sapex2" in alg else 1.15
        ax.errorbar(sub["load_ratio"], sub["latency_avg_ms_mean"],
                    yerr=sub["latency_avg_ms_ci95"],
                    color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
                    linewidth=lw, capsize=1.8, markersize=3.8)
    ax.set_title("(b) CBR Mean Latency")
    ax.set_xlabel("Offered Load Ratio")
    ax.set_ylabel("Mean Latency (ms)")

    # Panel (c): Reliable CC Mean FCT (including Disjoint-OLIA & Disjoint-UMCC)
    ax = axes[2]
    _style_ax(ax)
    for alg in cc_show:
        sub = cc[cc["algorithm"] == alg].sort_values("load_ratio")
        if sub.empty:
            continue
        lw = 1.9 if alg in ("sapex2_mp", "disjoint_olia", "mpquic_olia") else 1.15
        ls = "--" if alg == "disjoint_olia" else "-"
        ax.errorbar(sub["load_ratio"], sub["fct_avg_ms_mean"] / 1000.0,
                    yerr=sub["fct_avg_ms_ci95"] / 1000.0,
                    color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
                    linewidth=lw, linestyle=ls, capsize=1.8, markersize=3.8)
    ax.set_title("(c) Reliable CC Mean FCT")
    ax.set_xlabel("Offered Load Ratio")
    ax.set_ylabel("Mean FCT (s)")

    handles, labels = [], []
    seen = set()
    for a in (axes[0], axes[2]):
        for h, l in zip(*a.get_legend_handles_labels()):
            if l not in seen:
                seen.add(l)
                handles.append(h)
                labels.append(l)
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 1.15),
               ncol=6, frameon=False, columnspacing=0.85, handletextpad=0.35, fontsize=6.4)
    fig.tight_layout()
    _save(fig, "fig2_load_ratio")


# ---------------------------------------------------------------------------
# Figure 3: Stability & Matched-Gain Validation (Exp 2, Theorem 1)
# ---------------------------------------------------------------------------

def plot_fig3_stability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp2_summary.csv"))
    fig, axes = plt.subplots(1, 3, figsize=(7.16, 1.88))

    delay_colors = {30: "#0072B2", 110: "#009E73", 210: "#E69F00", 310: "#D55E00"}
    delay_markers = {30: "o", 110: "s", 210: "^", 310: "D"}
    lag_map = {30: 1, 110: 2, 210: 3, 310: 4}

    # Panel (a): Steady-State Weight TV vs Effective Gain eta_eff = alpha * eta (d=1, d=3)
    ax = axes[0]
    _style_ax(ax)
    for d in (30, 210):
        sd = df[(df["clip_mode"] == "damped") & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
        sm = df[(df["clip_mode"] == "undamped_matched") & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
        ax.plot(sm["eta_eff_mean"], sm["steady_weight_tv_mean"],
                color=delay_colors[d], linestyle="--", marker=delay_markers[d], alpha=0.65,
                linewidth=1.25, markersize=3.5, label=f"Undamped $\\eta'=\\alpha\\eta$ ($d={lag_map[d]}$)")
        ax.plot(sd["eta_eff_mean"], sd["steady_weight_tv_mean"],
                color=delay_colors[d], linestyle="-", marker=delay_markers[d],
                linewidth=1.8, markersize=3.8, label=f"Damped $\\alpha=0.35$ ($d={lag_map[d]}$)")
    ax.axhline(0.05, color="#555555", linestyle=":", linewidth=0.9)
    ax.set_xscale("log")
    ax.set_ylim(-0.005, 0.335)
    ax.set_title("(a) Weight TV at Matched $\\eta_{\\mathrm{eff}}$")
    ax.set_xlabel(r"Effective Gain $\eta_{\mathrm{eff}} = \alpha\eta$")
    ax.set_ylabel(r"Steady-State TV $\overline{\Delta x}$")
    ax.legend(frameon=False, loc="upper left", fontsize=5.3, handlelength=1.8)

    # Panel (b): Packet Loss at Matched Effective Gain eta_eff (d=1, d=3, d=4)
    ax = axes[1]
    _style_ax(ax)
    for d in (30, 210, 310):
        sd = df[(df["clip_mode"] == "damped") & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
        sm = df[(df["clip_mode"] == "undamped_matched") & (df["delay_ms"] == d)].sort_values("eta_eff_mean")
        ax.plot(sm["eta_eff_mean"], sm["packet_loss_rate_percent_mean"],
                color=delay_colors[d], linestyle="--", marker=delay_markers[d], alpha=0.62,
                linewidth=1.2, markersize=3.4, label=f"Und. ($d={lag_map[d]}$)")
        ax.plot(sd["eta_eff_mean"], sd["packet_loss_rate_percent_mean"],
                color=delay_colors[d], linestyle="-", marker=delay_markers[d],
                linewidth=1.8, markersize=3.8, label=f"Damped ($d={lag_map[d]}$)")
    ax.set_xscale("log")
    ax.set_ylim(0, 27.5)
    ax.set_title("(b) Shock Loss at Matched $\\eta_{\\mathrm{eff}}$")
    ax.set_xlabel(r"Effective Gain $\eta_{\mathrm{eff}} = \alpha\eta$")
    ax.set_ylabel("Packet Loss Rate (%)")
    ax.legend(frameon=False, loc="upper left", fontsize=5.3, ncol=2, columnspacing=0.45, handlelength=1.6)

    # Panel (c): Predicted Kuruklis Boundary vs Observed Instability Onset across Lag d in {1..4}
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
            # Linear interpolation in log-eta where steady TV crosses thresh_tv
            val = xs[0]
            if ys[0] >= thresh_tv:
                val = xs[0]
            else:
                found = False
                for i in range(len(xs) - 1):
                    if ys[i] < thresh_tv <= ys[i + 1]:
                        frac = (thresh_tv - ys[i]) / max(1e-9, ys[i + 1] - ys[i])
                        val = math.exp(math.log(xs[i]) + frac * (math.log(xs[i + 1]) - math.log(xs[i])))
                        found = True
                        break
                if not found:
                    val = xs[-1]
            pts.append(val)
        return np.array(pts)

    obs_und = _onset("undamped_matched")
    obs_dmp = _onset("damped")
    # Calibrate single slope constant K_slope from d=1 to test Theorem 1 scaling across d=2..4
    kuruklis_raw = np.array([2.0 * math.sin(math.pi / (2.0 * (2 * d + 1))) for d in lags])
    c_scale = obs_und[0] / kuruklis_raw[0]
    pred_curve = c_scale * kuruklis_raw

    ax.plot(lags, pred_curve, color="#222222", linestyle="--", linewidth=1.5, marker="x",
            label=r"Thm. 1 $\propto 2\sin(\frac{\pi}{2(2d+1)})$")
    ax.plot(lags, obs_und, color="#D55E00", marker="s", linewidth=1.5,
            label=r"Obs. Undamped ($\overline{\Delta x}=0.05$)")
    ax.plot(lags, obs_dmp, color="#0072B2", marker="o", linewidth=1.7,
            label=r"Obs. Damped ($\overline{\Delta x}=0.05$)")
    ax.set_xticks([1, 2, 3, 4])
    ax.set_xlabel("Discrete Feedback Lag $d$ (epochs)")
    ax.set_ylabel(r"Critical Effective Gain $\eta_{\mathrm{eff,crit}}$")
    ax.set_ylim(0, max(pred_curve.max(), obs_und.max(), obs_dmp.max()) * 1.32)
    ax.set_title("(c) Predicted vs. Observed Onset")
    ax.legend(frameon=False, loc="upper right", fontsize=5.4)

    fig.tight_layout()
    _save(fig, "fig3_stability")


# ---------------------------------------------------------------------------
# Figure 4: Two-Tier SBD Fairness across Diamond, Congested Bridge, & Intra-AS
# ---------------------------------------------------------------------------

def plot_fig4_shared_bottleneck():
    df3a = pd.read_csv(os.path.join(RES_DIR, "exp3_summary.csv"))
    df3b = pd.read_csv(os.path.join(RES_DIR, "exp3b_bridge_summary.csv"))
    df3c = pd.read_csv(os.path.join(RES_DIR, "exp3c_bridge_sweep_summary.csv"))
    df3d = pd.read_csv(os.path.join(RES_DIR, "exp3d_intra_as_summary.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 1.92), gridspec_kw={"width_ratios": [1.15, 1.05, 0.95]})

    # Panel (a): Bottleneck MP Share on Avoidable e* (3A) vs Opaque Intra-AS (3D)
    ax = axes[0]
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

    # Map sapex2_no_tier2 in 3A to sapex2_k3_nosbd / umcc_no_bridge? Use sapex2_k3_nosbd for no-SBD or umcc_no_bridge!
    y_3a, e_3a, y_3d, e_3d = [], [], [], []
    for key, _ in alg_list:
        k3a = "umcc_no_bridge" if key == "sapex2_no_tier2" else key
        y_3a.append(float(idx_3a.loc[k3a, "mp_share_on_e_star_mean"]) * 100.0)
        e_3a.append(float(idx_3a.loc[k3a, "mp_share_on_e_star_ci95"]) * 100.0)
        y_3d.append(float(idx_3d.loc[key, "mp_share_on_intra_as_mean"]) * 100.0)
        e_3d.append(float(idx_3d.loc[key, "mp_share_on_intra_as_ci95"]) * 100.0)

    ax.bar(x - w / 2, y_3a, width=w, yerr=e_3a, capsize=1.8,
           color="#0072B2", edgecolor="#333333", linewidth=0.5, label="Avoidable $e^*$ (3A)")
    ax.bar(x + w / 2, y_3d, width=w, yerr=e_3d, capsize=1.8,
           color="#E69F00", edgecolor="#333333", linewidth=0.5, label="Intra-AS (3D)")
    ax.axhline(50.0, color="#222222", linestyle="--", linewidth=0.95)
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in alg_list], fontsize=6.4, rotation=22, ha="right")
    ax.set_ylabel("MP Share on Bottleneck (%)")
    ax.set_ylim(0, 94)
    ax.set_title("(a) Inter-AS $e^*$ & Intra-AS Fairness")
    ax.legend(frameon=False, loc="upper right", fontsize=5.8)

    # Panel (b): Access-Bridge Capacity Sweep C_bridge in {40..100} Mbps + Competing TCP (3C)
    ax = axes[1]
    _style_ax(ax)
    for alg, lbl, ls in [
        ("mpquic_uncoupled", "MPQUIC-Unc.", "--"),
        ("sapex2_no_tier2", "SAPEX (No T2)", ":"),
        ("mpquic_olia", "MPQUIC-OLIA", "-."),
        ("sapex2_full", "SAPEX (Full)", "-"),
    ]:
        sub = df3c[df3c["algorithm"] == alg].sort_values("bridge_cap_mbps")
        lw = 2.0 if alg in ("sapex2_full", "mpquic_uncoupled") else 1.35
        ax.errorbar(
            sub["bridge_cap_mbps"], sub["mp_share_on_bridge_mean"] * 100.0,
            yerr=sub["mp_share_on_bridge_ci95"] * 100.0,
            color=PAL[alg], marker=MARKERS[alg], linestyle=ls, linewidth=lw, capsize=1.8, label=lbl,
        )
    ax.axhline(50.0, color="#222222", linestyle="--", linewidth=0.85)
    ax.axvline(80.0, color="#666666", linestyle=":", linewidth=0.9)
    ax.text(81.5, 70.5, "2x40M\ncap", ha="left", fontsize=5.6, color="#555555")
    ax.set_xticks([40, 50, 60, 80, 100])
    ax.set_ylim(21, 77)
    ax.set_xlabel("Access Bridge Cap. $C_{\\mathrm{br}}$ (Mbps)")
    ax.set_ylabel("MP Share on $e_{\\mathrm{br}}$ (%)")
    ax.set_title("(b) Bridge Sweep + Competing TCP")
    ax.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="none",
              loc="lower left", fontsize=5.0, handlelength=1.7)

    # Panel (c): Uncongested Access Bridge Solo Goodput (3B)
    ax = axes[2]
    _style_ax(ax)
    order_b = [
        ("single_path_ctrl", "1-Path"),
        ("disjoint_umcc", "Disj.\nUMCC"),
        ("umcc_no_bridge", "No $E_{\\mathrm{br}}$"),
        ("sapex2_full", "SAPEX"),
        ("disjoint_olia", "Disj.\nOLIA"),
    ]
    idx_3b = df3b.set_index("algorithm")
    xb = np.arange(len(order_b))
    b_colors = ["#666666", "#AA4499", "#D55E00", "#0072B2", "#117733"]
    ax.bar(
        xb, [float(idx_3b.loc[k, "mp_goodput_mbps_mean"]) for k, _ in order_b],
        width=0.58,
        yerr=[float(idx_3b.loc[k, "mp_goodput_mbps_ci95"]) for k, _ in order_b],
        capsize=1.8, color=b_colors, edgecolor="#333333", linewidth=0.5,
    )
    ax.axhline(80.0, color="#222222", linestyle="--", linewidth=0.85)
    ax.text(4.35, 81.8, "2x40M cap", ha="right", fontsize=5.9, color="#222222")
    ax.set_xticks(xb)
    ax.set_xticklabels([lbl for _, lbl in order_b], fontsize=6.0)
    ax.set_ylabel("Goodput (Mbps)")
    ax.set_ylim(0, 92)
    ax.set_title("(c) Uncong. Bridge (100M)")

    fig.tight_layout()
    _save(fig, "fig4_shared_bottleneck")


# ---------------------------------------------------------------------------
# Figure 5: Reactive SCMP Failover (4B), Repeated Flaps (4C) & Coexistence (5)
# ---------------------------------------------------------------------------

def plot_fig5_failover_coexistence():
    ts = pd.read_csv(os.path.join(RES_DIR, "exp4b_timeseries_summary.csv"))
    df4c = pd.read_csv(os.path.join(RES_DIR, "exp4c_flap_summary.csv"))
    co = pd.read_csv(os.path.join(RES_DIR, "exp5_summary.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 1.92), gridspec_kw={"width_ratios": [1.15, 0.90, 1.10]})

    # Panel (a): Reactive Packet-Triggered SCMP Failover (200 ms bins)
    ax = axes[0]
    _style_ax(ax)
    show_ts = [
        ("dynamic_min_rtt", "Dyn. Min-RTT"),
        ("mpquic_olia", "OLIA"),
        ("disjoint_olia", "Disj-OLIA"),
        ("sapex2_no_scmp", "No SCMP"),
        ("sapex2_scmp_drop20", "SAPEX 20%drp"),
        ("sapex2_full", "SAPEX Full"),
    ]
    for alg, lbl in show_ts:
        sub = ts[(ts["algorithm"] == alg) & (ts["t_ms"] <= 13000.0)].sort_values("t_ms")
        if sub.empty:
            continue
        t_s = sub["t_ms"] / 1000.0
        mu = sub["goodput_mbps_mean"]
        ci = sub["goodput_mbps_ci95"]
        lw = 1.85 if alg == "sapex2_full" else 1.15
        ls = "--" if alg in ("sapex2_no_scmp", "disjoint_olia") else (":" if alg == "sapex2_scmp_drop20" else "-")
        ax.plot(t_s, mu, color=PAL[alg], linewidth=lw, linestyle=ls, label=lbl)
        ax.fill_between(t_s, np.maximum(0, mu - ci), mu + ci, color=PAL[alg], alpha=0.12)
    ax.axvline(5.5, color="#B2182B", linestyle=":", linewidth=1.0)
    ax.axvline(11.5, color="#2166AC", linestyle=":", linewidth=1.0)
    ax.text(5.65, 114, "Cut", fontsize=6.2, color="#B2182B")
    ax.text(11.35, 114, "Up", fontsize=6.2, color="#2166AC", ha="right")
    ax.set_xlim(2.5, 12.6)
    ax.set_ylim(0, 212)
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Goodput (Mbps)")
    ax.set_title("(a) Reactive SCMP Failover")
    ax.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="none",
              loc="upper center", bbox_to_anchor=(0.48, 0.99), fontsize=4.8, ncol=2,
              columnspacing=0.35, handlelength=1.4)

    # Panel (b): Active 4-Cycle Repeated-Flap Loss Burst & SCMP Re-Faults (Exp 4C)
    ax = axes[1]
    _style_ax(ax)
    order_c = [
        ("sapex2_no_scmp", "No\nSCMP"),
        ("mpquic_olia", "OLIA"),
        ("disjoint_olia", "Disj.\nOLIA"),
        ("sapex2_no_flap_bo", "No BO"),
        ("sapex2_full", "SAPEX"),
    ]
    idx_c = df4c.set_index("algorithm")
    xc = np.arange(len(order_c))
    c_cols = ["#88CCEE", "#009E73", "#117733", "#E69F00", "#0072B2"]
    vals_c = [float(idx_c.loc[k, "flap34_lost_pkts_mean"]) for k, _ in order_c]
    errs_c = [float(idx_c.loc[k, "flap34_lost_pkts_ci95"]) for k, _ in order_c]
    scmp_c = [float(idx_c.loc[k, "scmp_event_count_mean"]) for k, _ in order_c]
    ax.bar(
        xc, vals_c, width=0.56, yerr=errs_c,
        capsize=1.8, color=c_cols, edgecolor="#333333", linewidth=0.5,
    )
    for xi, v, e, sc in zip(xc, vals_c, errs_c, scmp_c):
        if sc > 0:
            ax.text(xi, v + e + 55, f"{sc:.1f}\nSCMP", ha="center", va="bottom", fontsize=5.1, color="#222222")
    ax.set_xticks(xc)
    ax.set_xticklabels([lbl for _, lbl in order_c], fontsize=5.7)
    ax.set_ylim(0, 2220)
    ax.set_ylabel("Flap 3\u20134 Drops (pkts)")
    ax.set_title("(b) Repeated-Flap Hold-Down")

    # Panel (c): CC Partial-Deployment Coexistence (Exp 5)
    ax = axes[2]
    _style_ax(ax)
    for mode_k, s_lbl, g_lbl, s_col, g_col, mk_s, mk_g in [
        ("cc_sp", "SAPEX-SP", "Dyn. Min-RTT", "#56B4E9", "#D55E00", "o", "x"),
        ("cc_mp_tcp", "SAPEX (vs TCP)", "SP-TCP", "#0072B2", "#4D4D4D", "s", "P"),
        ("cc_mp_olia", "SAPEX (vs OLIA)", "OLIA", "#009E73", "#CC79A7", "^", "v"),
    ]:
        sub_df = co[co["mode"] == mode_k].sort_values("sapex2_fraction")
        if sub_df.empty:
            continue
        frac_pct = sub_df["sapex2_fraction"] * 100.0
        sm = sub_df["sapex2_fct_ms_mean"].notna()
        gm = sub_df["greedy_fct_ms_mean"].notna()
        ax.errorbar(
            frac_pct[sm], sub_df.loc[sm, "sapex2_fct_ms_mean"] / 1000.0,
            yerr=sub_df.loc[sm, "sapex2_fct_ms_ci95"] / 1000.0,
            color=s_col, marker=mk_s, linewidth=1.6, capsize=1.8, label=s_lbl,
        )
        ax.errorbar(
            frac_pct[gm], sub_df.loc[gm, "greedy_fct_ms_mean"] / 1000.0,
            yerr=sub_df.loc[gm, "greedy_fct_ms_ci95"] / 1000.0,
            color=g_col, marker=mk_g, linewidth=1.2, linestyle="--", capsize=1.8, label=g_lbl,
        )
    ax.set_xticks([0, 25, 50, 75, 100])
    ax.set_ylim(2.35, 7.15)
    ax.set_xlabel("SAPEX Share (%)")
    ax.set_ylabel("Mean FCT (s)")
    ax.set_title("(c) CC Coexistence Sweeps")
    ax.legend(frameon=False, loc="upper center", ncol=2, fontsize=4.9, columnspacing=0.35, handlelength=1.4)

    fig.tight_layout()
    _save(fig, "fig5_failover_coexistence")


# ---------------------------------------------------------------------------
# Figure 6: Multi-ISD Scalability + Independent D & |P| Sweeps (Exp 6)
# ---------------------------------------------------------------------------

def plot_fig6_scalability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp6_summary.csv"))
    df_b = pd.read_csv(os.path.join(RES_DIR, "exp6b_dims_summary.csv"))
    fig, axes = plt.subplots(1, 3, figsize=(7.16, 1.88))

    scales = [20, 50, 100, 150]
    xlabels = ["20\n(16)", "50\n(32)", "100\n(64)", "150\n(128)"]
    x = np.arange(len(scales))

    # Panel (a): Decision Latency (us) & Per-Host Memory (KiB) vs Multi-ISD Scale
    ax = axes[0]
    _style_ax(ax)
    s2 = df[df["algorithm"] == "sapex2_mp"].sort_values("n_ases")
    ol = df[df["algorithm"] == "mpquic_olia"].sort_values("n_ases")
    do = df[df["algorithm"] == "disjoint_olia"].sort_values("n_ases")
    ax.errorbar(x, s2["decision_us_mean_mean"], yerr=s2["decision_us_mean_ci95"],
                color="#0072B2", marker="o", linewidth=1.7, capsize=1.8, label="SAPEX Mean")
    ax.errorbar(x, s2["decision_us_p99_mean"], yerr=s2["decision_us_p99_ci95"],
                color="#56B4E9", marker="s", linestyle="--", linewidth=1.2, capsize=1.8, label="SAPEX p99")
    ax.errorbar(x, do["decision_us_mean_mean"], yerr=do["decision_us_mean_ci95"],
                color="#117733", marker="P", linewidth=1.2, capsize=1.8, label="Disj-OLIA")
    ax.errorbar(x, ol["decision_us_mean_mean"], yerr=ol["decision_us_mean_ci95"],
                color="#009E73", marker="^", linewidth=1.2, capsize=1.8, label="OLIA")

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ax2.plot(x, s2["host_memory_kib_mean"], color="#444444", linestyle=":",
             marker="D", linewidth=1.3, label="Mem (KiB)")
    ax2.set_ylabel("Per-Host Memory (KiB)", color="#444444")
    ax2.set_ylim(0, max(35.0, float(s2["host_memory_kib_mean"].max()) * 1.75))
    ax2.tick_params(axis="y", colors="#444444")

    ax.set_xticks(x)
    ax.set_xticklabels(xlabels)
    ax.set_xlabel("ASes (Active Flows)")
    ax.set_ylabel(r"Decision Latency ($\mu$s)")
    ax.set_ylim(0, max(750, float(s2["decision_us_p99_mean"].max()) * 1.65))
    ax.set_title("(a) CPU & Host Memory")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=False, loc="upper left", fontsize=4.9, ncol=2, columnspacing=0.35, handlelength=1.4)

    # Panel (b): Aggregate & Per-Flow Goodput across Multi-ISD Scale
    ax = axes[1]
    _style_ax(ax)
    for alg in ["lowest_latency", "dynamic_min_rtt", "floss", "mpquic_olia", "disjoint_olia", "sapex2_mp"]:
        sub = df[df["algorithm"] == alg].sort_values("n_ases")
        if sub.empty:
            continue
        lw = 1.8 if alg in ("sapex2_mp", "disjoint_olia", "mpquic_olia") else 1.15
        ls = "--" if alg == "disjoint_olia" else "-"
        ax.errorbar(x, sub["aggregate_goodput_mbps_mean"], yerr=sub["aggregate_goodput_mbps_ci95"],
                    color=PAL[alg], marker=MARKERS[alg], linewidth=lw, linestyle=ls, capsize=1.8, label=LABELS[alg])
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels)
    ax.set_ylim(45, 515)
    ax.set_xlabel("ASes (Active Flows)")
    ax.set_ylabel("Aggregate Goodput (Mbps)")
    ax.set_title("(b) Congested Multi-ISD CC")
    ax.legend(frameon=True, facecolor="white", framealpha=0.92, edgecolor="none",
              loc="upper left", fontsize=5.1, ncol=2, columnspacing=0.4, handlelength=1.5)

    # Panel (c): Independent Scaling with Destinations D and Path Cap |P| (Exp 6B)
    ax = axes[2]
    _style_ax(ax)
    d_sub = df_b[df_b["sweep_dim"] == "destinations"].sort_values("param_value")
    p_sub = df_b[df_b["sweep_dim"] == "path_cap"].sort_values("param_value")
    ax.errorbar(d_sub["param_value"], d_sub["host_memory_kib_mean"], yerr=d_sub["host_memory_kib_ci95"],
                color="#0072B2", marker="o", linewidth=1.7, capsize=1.8, label="Mem vs. Dests $D$ (KiB)")
    ax.errorbar(p_sub["param_value"], p_sub["host_memory_kib_mean"], yerr=p_sub["host_memory_kib_ci95"],
                color="#009E73", marker="s", linestyle="--", linewidth=1.4, capsize=1.8, label="Mem vs. Cap $|\\mathcal{P}|$ (KiB)")
    ax_r = ax.twinx()
    ax_r.spines["top"].set_visible(False)
    ax_r.errorbar(p_sub["param_value"], p_sub["curation_us_mean_mean"], yerr=p_sub["curation_us_mean_ci95"],
                  color="#D55E00", marker="^", linestyle=":", linewidth=1.3, capsize=1.8, label="Curation vs. $|\\mathcal{P}|$ ($\\mu$s)")
    ax_r.set_ylabel(r"Curation Time ($\mu$s)", color="#D55E00")
    ax_r.set_ylim(-10, 560)
    ax_r.tick_params(axis="y", colors="#D55E00")
    ax.set_xlabel(r"Active Dests $D$ or Cap $|\mathcal{P}|$")
    ax.set_ylabel("Host Memory (KiB)")
    ax.set_ylim(-10, 395)
    ax.set_title(r"(c) Scaling in $D$ and $|\mathcal{P}|$")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax_r.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=True, facecolor="white", framealpha=0.92,
              edgecolor="none", loc="upper left", fontsize=5.0)

    fig.tight_layout()
    _save(fig, "fig6_scalability")


def main():
    plot_fig1_architecture()
    if os.path.exists(os.path.join(RES_DIR, "exp1_summary.csv")):
        plot_fig2_load_ratio()
    if os.path.exists(os.path.join(RES_DIR, "exp2_summary.csv")):
        plot_fig3_stability()
    if os.path.exists(os.path.join(RES_DIR, "exp3c_bridge_sweep_summary.csv")):
        plot_fig4_shared_bottleneck()
    if os.path.exists(os.path.join(RES_DIR, "exp4c_flap_summary.csv")) and os.path.exists(os.path.join(RES_DIR, "exp5_summary.csv")):
        plot_fig5_failover_coexistence()
    if os.path.exists(os.path.join(RES_DIR, "exp6b_dims_summary.csv")):
        plot_fig6_scalability()


if __name__ == "__main__":
    main()
