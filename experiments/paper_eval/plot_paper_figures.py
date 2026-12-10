"""
Generate all publication-grade figures (PDF + 300 DPI PNG) for the SAPEX-2 paper.

Follows strict visual design guidelines:
  - Clean serif typography matching IEEEtran
  - Colorblind-safe palette (Okabe-Ito / Tol)
  - 95% confidence intervals (error bars / shaded ribbons)
  - Zero clutter, at most 2 concise annotations per panel
  - Double-anonymous labels (zero institution names in plot labels)
"""

import os
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
RES_DIR = os.path.join(HERE, "results")
FIG_DIR = os.path.join(REPO, "paper", "figures")
os.makedirs(FIG_DIR, exist_ok=True)

# IEEE publication styling
plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["DejaVu Serif", "Times New Roman", "Times"],
    "mathtext.fontset": "stix",
    "font.size": 8.5,
    "axes.titlesize": 9.0,
    "axes.labelsize": 8.5,
    "xtick.labelsize": 7.8,
    "ytick.labelsize": 7.8,
    "legend.fontsize": 7.4,
    "axes.linewidth": 0.7,
    "grid.linewidth": 0.45,
    "grid.alpha": 0.45,
    "lines.linewidth": 1.5,
    "lines.markersize": 4.5,
    "savefig.dpi": 300,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
})

# Colorblind-safe palette
PAL = {
    "sapex2_mp": "#0072B2",        # strong blue
    "sapex2_full": "#0072B2",
    "sapex2_sp": "#56B4E9",        # sky blue
    "mpquic_olia": "#009E73",      # bluish green
    "mpquic_uncoupled": "#D55E00", # vermillion
    "floss": "#E69F00",            # orange
    "cross": "#CC79A7",            # reddish purple
    "dynamic_min_rtt": "#D55E00",  # vermillion
    "lowest_latency": "#4D4D4D",   # dark gray
    "static_ecmp": "#888888",      # medium gray
    "epsilon_greedy": "#999933",   # olive
    "power_of_two": "#882255",     # wine
    "sapex_legacy": "#AA4499",     # purple
    "sapex2_no_scmp": "#56B4E9",
    "lp_opt": "#111111",
}

LABELS = {
    "sapex2_mp": "SAPEX-2 (MP)",
    "sapex2_full": "SAPEX-2 (Full)",
    "sapex2_sp": "SAPEX-2 (SP)",
    "mpquic_olia": "MPQUIC-OLIA",
    "mpquic_uncoupled": "MPQUIC-Uncoupled",
    "floss": "FLOSS",
    "cross": "CROSS",
    "dynamic_min_rtt": "Dyn. Min-RTT",
    "lowest_latency": "Lowest-Lat.",
    "static_ecmp": "Static ECMP",
    "epsilon_greedy": r"$\epsilon$-Greedy",
    "power_of_two": "Power-of-2",
    "sapex_legacy": "Legacy SAPEX",
    "sapex2_no_scmp": "SAPEX-2 (No SCMP)",
}

MARKERS = {
    "sapex2_mp": "o",
    "sapex2_full": "o",
    "sapex2_sp": "s",
    "mpquic_olia": "^",
    "floss": "D",
    "cross": "v",
    "dynamic_min_rtt": "x",
    "lowest_latency": "P",
    "static_ecmp": "*",
    "sapex_legacy": "p",
    "epsilon_greedy": "<",
    "sapex2_no_scmp": "s",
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
# Figure 1: SAPEX-2 Three-Timescale SCION-Native Architecture
# ---------------------------------------------------------------------------

def plot_fig1_architecture():
    fig, ax = plt.subplots(figsize=(7.16, 2.55))
    ax.set_xlim(0, 12.6)
    ax.set_ylim(0, 4.15)
    ax.axis("off")

    def box(x, y, w, h, title, body, fc, ec, title_c="#111111"):
        p = FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.05,rounding_size=0.10",
            facecolor=fc, edgecolor=ec, linewidth=1.05,
        )
        ax.add_patch(p)
        ax.text(x + w / 2, y + h - 0.16, title, ha="center", va="top",
                fontsize=6.5, fontweight="bold", color=title_c)
        ax.text(x + w / 2, y + h - 0.44, body, ha="center", va="top",
                fontsize=5.6, color="#222222", linespacing=1.34)

    def arrow(x1, y1, x2, y2, label="", rad=0.0, color="#333333", ls="-", lx=None, ly=None):
        a = FancyArrowPatch(
            (x1, y1), (x2, y2),
            connectionstyle=f"arc3,rad={rad}",
            arrowstyle="-|>,head_length=4.5,head_width=2.5",
            color=color, linewidth=1.0, linestyle=ls,
        )
        ax.add_patch(a)
        if label:
            tx = lx if lx is not None else 0.5 * (x1 + x2)
            ty = ly if ly is not None else 0.5 * (y1 + y2) + 0.14
            ax.text(tx, ty, label, ha="center", va="center", fontsize=6.1,
                    color=color, bbox=dict(facecolor="white", edgecolor="none", pad=0.6))

    # Outer decentralized host boundary (with generous top margin for label)
    host_box = FancyBboxPatch(
        (2.85, 0.12), 9.63, 3.88,
        boxstyle="round,pad=0.02,rounding_size=0.12",
        facecolor="#FAFAFC", edgecolor="#888888", linewidth=0.85, linestyle="--",
    )
    ax.add_patch(host_box)
    ax.text(12.35, 3.92, "Decentralized End-Host", ha="right", va="top",
            fontsize=6.6, style="italic", color="#555555")

    # Top row: Control -> Slow -> Fast -> Transport
    box(0.12, 2.20, 2.38, 1.48,
        "SCION Control Plane",
        "Local sciond cache\nCandidate paths $\\mathcal{P}_{s,d}$\nInter-AS edges $E(p)$\nOptional AS Oracle",
        "#F3F5F8", "#5C6B7A")

    box(3.05, 2.20, 2.75, 1.48,
        "Slow Plane ($T_{\\mathrm{cur}}\\approx 5$ s)",
        "Submodular Curation\nActive set $|\\mathcal{A}|\\leq K$\n$(1-1/e)$ interface cover\nEvict SBL edges $S(t)$",
        "#E8F3FA", "#0072B2", "#004C78")

    box(6.35, 2.20, 3.00, 1.48,
        "Fast Plane ($T\\approx 0.5$ s)",
        "Clipped Mirror Descent\n$x_p\\propto x_p e^{-\\min(\\eta\\Delta c_p,\\delta)}$\nExploration floor $\\epsilon$\nInterface UMCC SBD",
        "#E6F5F0", "#009E73", "#006348")

    box(9.88, 2.20, 2.42, 1.48,
        "Multipath Transport",
        "Deficit / Subflow CC\nCongestion-triggered\noverflow uncapping\nPer-path EWMA RTT",
        "#FFF4E5", "#D55E00", "#8C3B00")

    # Bottom row: Network Fabric | Event Plane | Telemetry Cache
    box(0.12, 0.30, 2.38, 1.22,
        "SCION Data Plane",
        "Border router hop fields\nQueuing, drops, ECN,\nand SCMP errors",
        "#F5F5F5", "#666666")

    box(3.25, 0.30, 4.35, 1.22,
        "Event Plane (Sub-RTT SCMP)",
        "Interface invalidation & backoff cooldown\nInstant backup promotion ($w_p \\geq 0.20/|\\mathcal{A}'|$)",
        "#FCECF4", "#CC79A7", "#7D355F")

    box(8.35, 0.30, 3.95, 1.22,
        "Per-Host Telemetry Cache",
        "Decayed EWMA RTT, queue, loss, ECN\n$O(|\\mathcal{P}_{s,d}|)$ state, zero global sync",
        "#F3F5F8", "#5C6B7A")

    # Forward arrows (top row)
    arrow(2.55, 2.94, 3.00, 2.94)
    arrow(5.85, 2.94, 6.30, 2.94, "$\\mathcal{A}$", ly=3.14)
    arrow(9.40, 2.94, 9.83, 2.94, "$x(t)$", ly=3.14)

    # Feedback & event arrows
    arrow(11.10, 2.15, 11.10, 1.57, "ACK / Loss", color="#8C3B00", lx=11.72, ly=1.86)
    arrow(9.55, 1.57, 8.20, 2.15, "Costs $c(p,t)$", color="#006348", lx=9.25, ly=1.88)
    arrow(2.55, 0.91, 3.20, 0.91, "SCMP", color="#7D355F", ly=1.12)
    arrow(4.70, 1.57, 4.30, 2.15, "Re-curate", color="#7D355F", lx=3.85, ly=1.82)
    arrow(6.25, 1.57, 7.10, 2.15, "Revoke", color="#7D355F", lx=6.20, ly=1.85)

    _save(fig, "fig1_architecture")


# ---------------------------------------------------------------------------
# Figure 2: Load-Ratio Sweep on Multihomed SCIERA (Exp 1: CBR + CC + LP Bound)
# ---------------------------------------------------------------------------

def plot_fig2_load_ratio():
    df = pd.read_csv(os.path.join(RES_DIR, "exp1_summary.csv"))
    lp = pd.read_csv(os.path.join(RES_DIR, "exp1_lp_bounds.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 2.35), sharex=True)

    cbr = df[df["mode"] == "cbr"]
    cc = df[df["mode"] == "cc"]
    lp_cbr = lp[lp["mode"] == "cbr"].sort_values("load_ratio")

    cbr_show = ["lowest_latency", "static_ecmp", "dynamic_min_rtt", "floss", "cross", "sapex_legacy", "sapex2_sp", "sapex2_mp"]
    cc_show = ["lowest_latency", "static_ecmp", "dynamic_min_rtt", "floss", "cross", "mpquic_olia", "sapex2_mp"]

    # Panel (a): CBR Loss Rate vs Load Ratio
    ax = axes[0]
    _style_ax(ax)
    ax.fill_between(
        lp_cbr["load_ratio"], 0, lp_cbr["lp_min_loss_percent"],
        color="#CCCCCC", alpha=0.55, label="Offline LP bound"
    )
    ax.plot(lp_cbr["load_ratio"], lp_cbr["lp_min_loss_percent"],
            color="#222222", linestyle="--", linewidth=1.0)
    for alg in cbr_show:
        sub = cbr[cbr["algorithm"] == alg].sort_values("load_ratio")
        lw = 2.0 if "sapex2" in alg else 1.2
        ax.errorbar(
            sub["load_ratio"], sub["packet_loss_rate_percent_mean"],
            yerr=sub["packet_loss_rate_percent_ci95"],
            color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
            linewidth=lw, capsize=2.0, markersize=4.0,
        )
    ax.set_title("(a) CBR Packet Loss")
    ax.set_xlabel("Offered Load Ratio")
    ax.set_ylabel("Packet Loss Rate (%)")
    ax.set_ylim(-0.5, 26.5)

    # Panel (b): CBR Average Latency vs Load Ratio
    ax = axes[1]
    _style_ax(ax)
    ax.plot(lp_cbr["load_ratio"], lp_cbr["lp_min_avg_latency_ms"],
            color="#222222", linestyle="--", linewidth=1.1, label="Offline LP opt.")
    for alg in cbr_show:
        sub = cbr[cbr["algorithm"] == alg].sort_values("load_ratio")
        lw = 2.0 if "sapex2" in alg else 1.2
        ax.errorbar(
            sub["load_ratio"], sub["latency_avg_ms_mean"],
            yerr=sub["latency_avg_ms_ci95"],
            color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
            linewidth=lw, capsize=2.0, markersize=4.0,
        )
    ax.set_title("(b) CBR Mean Latency")
    ax.set_xlabel("Offered Load Ratio")
    ax.set_ylabel("Mean Latency (ms)")

    # Panel (c): Closed-Loop CC Mean FCT vs Load Ratio
    ax = axes[2]
    _style_ax(ax)
    for alg in cc_show:
        sub = cc[cc["algorithm"] == alg].sort_values("load_ratio")
        lw = 2.0 if alg in ("sapex2_mp", "mpquic_olia") else 1.2
        ax.errorbar(
            sub["load_ratio"], sub["fct_avg_ms_mean"] / 1000.0,
            yerr=sub["fct_avg_ms_ci95"] / 1000.0,
            color=PAL[alg], marker=MARKERS[alg], label=LABELS[alg],
            linewidth=lw, capsize=2.0, markersize=4.0,
        )
    ax.set_title("(c) Reliable CC Mean FCT")
    ax.set_xlabel("Offered Load Ratio")
    ax.set_ylabel("Flow Completion Time (s)")

    # Shared compact legend on top
    handles, labels = [], []
    seen = set()
    for a in (axes[0], axes[2]):
        for h, l in zip(*a.get_legend_handles_labels()):
            if l not in seen:
                seen.add(l)
                handles.append(h)
                labels.append(l)
    fig.legend(
        handles, labels, loc="upper center", bbox_to_anchor=(0.5, 1.13),
        ncol=5, frameon=False, columnspacing=1.0, handletextpad=0.4,
    )
    fig.tight_layout()
    _save(fig, "fig2_load_ratio")


# ---------------------------------------------------------------------------
# Figure 3: Delayed-Feedback Stability Boundary (Exp 2, Theorem 1)
# ---------------------------------------------------------------------------

def plot_fig3_stability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp2_summary.csv"))
    fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.35))

    delay_colors = {10: "#0072B2", 30: "#009E73", 60: "#E69F00", 100: "#D55E00"}
    delay_markers = {10: "o", 30: "s", 60: "^", 100: "D"}

    # Panel (a): Unclipped MW Steady-State Oscillation (Weight TV) across Delay D
    ax = axes[0]
    _style_ax(ax)
    uncl = df[df["clip_mode"] == "unclipped"]
    for d in (10, 30, 60, 100):
        sub = uncl[uncl["delay_ms"] == d].sort_values("eta")
        ax.errorbar(
            sub["eta"], sub["steady_weight_tv_mean"],
            yerr=sub["steady_weight_tv_ci95"],
            color=delay_colors[d], marker=delay_markers[d],
            label=f"$D={d}$ ms", capsize=2.0,
        )
    ax.axvline(0.8, color="#333333", linestyle=":", linewidth=1.1)
    ax.text(0.85, ax.get_ylim()[1] * 0.85 if ax.get_ylim()[1] > 0 else 0.08,
            r"SAPEX-2 ($\eta=0.8$)", fontsize=7.0, color="#222222")
    ax.set_xscale("log")
    ax.set_title("(a) Unclipped MW Oscillation vs. Delay")
    ax.set_xlabel(r"Step Size $\eta$ (log scale)")
    ax.set_ylabel(r"Steady-State Weight TV $\overline{\Delta x}$")
    ax.legend(frameon=False, loc="upper left")

    # Panel (b): Clipped Trust-Region Safety Valve (Packet Loss at D=10 & 60 ms)
    ax = axes[1]
    _style_ax(ax)
    for d in (10, 60):
        su = df[(df["clip_mode"] == "unclipped") & (df["delay_ms"] == d)].sort_values("eta")
        sc = df[(df["clip_mode"] == "clipped") & (df["delay_ms"] == d)].sort_values("eta")
        ax.errorbar(
            su["eta"], su["packet_loss_rate_percent_mean"],
            yerr=su["packet_loss_rate_percent_ci95"],
            color=delay_colors[d], linestyle="--", marker=delay_markers[d], alpha=0.65,
            label=f"Unclipped ($D={d}$ ms)", capsize=2.0,
        )
        ax.errorbar(
            sc["eta"], sc["packet_loss_rate_percent_mean"],
            yerr=sc["packet_loss_rate_percent_ci95"],
            color=delay_colors[d], linestyle="-", marker=delay_markers[d], linewidth=1.9,
            label=f"Clipped $\\delta=1.5$ ($D={d}$ ms)", capsize=2.0,
        )
    # Reference horizontal line for Dynamic Min-RTT at D=10ms
    dmr = df[(df["clip_mode"] == "dynamic_min_rtt") & (df["delay_ms"] == 10)]
    if not dmr.empty:
        val = float(dmr["packet_loss_rate_percent_mean"].iloc[0])
        ax.axhline(val, color="#555555", linestyle=":", linewidth=1.1)
        ax.text(0.11, val - 1.35, f"Dyn. Min-RTT, $D=10$ ms ({val:.1f}%)", fontsize=6.8, color="#333333")
    ax.set_xscale("log")
    ax.set_ylim(0.5, 16.5)
    ax.set_title("(b) Trust-Region Clipping Limits Overload Loss")
    ax.set_xlabel(r"Step Size $\eta$ (log scale)")
    ax.set_ylabel("Packet Loss Rate (%)")
    ax.legend(frameon=False, loc="center left", bbox_to_anchor=(0.0, 0.56), fontsize=6.7)

    fig.tight_layout()
    _save(fig, "fig3_stability")


# ---------------------------------------------------------------------------
# Figure 4: Shared-Bottleneck TCP-Friendliness & Interface-Level UMCC (Exp 3)
# ---------------------------------------------------------------------------

def plot_fig4_shared_bottleneck():
    df = pd.read_csv(os.path.join(RES_DIR, "exp3_summary.csv"))
    order = [
        ("single_path_ctrl", "Single-Path"),
        ("mpquic_uncoupled", "MPQUIC-Unc."),
        ("sapex2_k2_nosub", "No Submod."),
        ("sapex2_k3_nosbd", "No UMCC"),
        ("mpquic_olia", "MPQUIC-OLIA"),
        ("sapex2_k2_submod", "SAPEX-2 (K=2)"),
        ("sapex2_full", "SAPEX-2 Full"),
    ]
    sub = df.set_index("algorithm").loc[[k for k, _ in order]].reset_index()
    x = np.arange(len(order))
    xlabels = [lbl for _, lbl in order]

    fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.55))

    # Panel (a): Background TCP vs Multipath Goodput
    ax = axes[0]
    _style_ax(ax)
    w = 0.36
    ax.bar(
        x - w / 2, sub["bg_tcp_goodput_mbps_mean"], width=w,
        yerr=sub["bg_tcp_goodput_mbps_ci95"], capsize=2.2,
        color="#E69F00", edgecolor="#333333", linewidth=0.5, label="Background TCP"
    )
    ax.bar(
        x + w / 2, sub["mp_flow_goodput_mbps_mean"], width=w,
        yerr=sub["mp_flow_goodput_mbps_ci95"], capsize=2.2,
        color="#0072B2", edgecolor="#333333", linewidth=0.5, label="Multipath Flow"
    )
    ax.axhline(25.0, color="#8C3B00", linestyle="--", linewidth=0.9, label="Fair Share (25 Mbps)")
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels, fontsize=7.0, rotation=22, ha="right")
    ax.set_ylabel("Steady-State Goodput (Mbps)")
    ax.set_ylim(0, 102)
    ax.set_title("(a) Goodput Under Shared Bottleneck $e^*$")
    ax.legend(frameon=False, loc="upper center", ncol=2, fontsize=6.6)

    # Panel (b): MP Flow Share of Shared Link e* (RFC 6356 <= 50% target)
    ax = axes[1]
    _style_ax(ax)
    shares = sub["mp_share_on_e_star_mean"] * 100.0
    errs = sub["mp_share_on_e_star_ci95"] * 100.0
    bar_colors = [
        "#666666", "#D55E00", "#D55E00", "#E69F00", "#009E73", "#56B4E9", "#0072B2"
    ]
    ax.bar(x, shares, width=0.56, yerr=errs, capsize=2.5,
           color=bar_colors, edgecolor="#333333", linewidth=0.5)
    ax.axhline(50.0, color="#222222", linestyle="--", linewidth=1.0)
    ax.text(6.35, 76.0, "TCP-friendly ceiling = 50%", ha="right", fontsize=6.9, color="#222222",
            bbox=dict(facecolor="white", edgecolor="none", pad=0.8))
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels, fontsize=7.0, rotation=22, ha="right")
    ax.set_ylabel("Multipath Share of $e^*$ (%)")
    ax.set_ylim(0, 84)
    ax.set_title("(b) Bottleneck Share on $e^*$")

    fig.tight_layout()
    _save(fig, "fig4_shared_bottleneck")


# ---------------------------------------------------------------------------
# Figure 5: Failover Time-Series (Exp 4B) + Partial Deployment Coexistence (Exp 5)
# ---------------------------------------------------------------------------

def plot_fig5_failover_coexistence():
    ts = pd.read_csv(os.path.join(RES_DIR, "exp4b_timeseries_summary.csv"))
    co = pd.read_csv(os.path.join(RES_DIR, "exp5_summary.csv"))

    fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.40))

    # Panel (a): 200ms Goodput Time-Series across Core Link Cut (5.5s) & Recovery (11.5s)
    ax = axes[0]
    _style_ax(ax)
    show_ts = ["dynamic_min_rtt", "floss", "mpquic_olia", "sapex2_no_scmp", "sapex2_full"]
    for alg in show_ts:
        sub = ts[(ts["algorithm"] == alg) & (ts["t_ms"] <= 14500.0)].sort_values("t_ms")
        t_s = sub["t_ms"] / 1000.0
        mu = sub["goodput_mbps_mean"]
        ci = sub["goodput_mbps_ci95"]
        lw = 1.9 if alg == "sapex2_full" else 1.25
        ls = "--" if alg == "sapex2_no_scmp" else "-"
        ax.plot(t_s, mu, color=PAL[alg], linewidth=lw, linestyle=ls, label=LABELS[alg])
        ax.fill_between(t_s, np.maximum(0, mu - ci), mu + ci, color=PAL[alg], alpha=0.14)

    ax.axvline(5.5, color="#B2182B", linestyle=":", linewidth=1.1)
    ax.axvline(11.5, color="#2166AC", linestyle=":", linewidth=1.1)
    ax.text(5.65, 134, "Link cut", fontsize=6.9, color="#B2182B")
    ax.text(11.65, 62, "Recovery", fontsize=6.9, color="#2166AC")
    ax.set_xlim(2.5, 14.0)
    ax.set_ylim(0, 152)
    ax.set_xlabel("Simulation Time (s)")
    ax.set_ylabel("Aggregate Goodput (Mbps)")
    ax.set_title("(a) Core Link Cut & Recovery (200 ms Bins)")
    ax.legend(frameon=False, loc="upper right", fontsize=6.5)

    # Panel (b): Partial Deployment Coexistence in Reliable CC (Exp 5)
    ax = axes[1]
    _style_ax(ax)
    co_cc = co[co["mode"] == "cc"].sort_values("sapex2_fraction")
    frac_pct = co_cc["sapex2_fraction"] * 100.0

    # SAPEX-2 adopters (f > 0)
    s_mask = co_cc["sapex2_fct_ms_mean"].notna()
    g_mask = co_cc["greedy_fct_ms_mean"].notna()
    ax.errorbar(
        frac_pct[s_mask], co_cc.loc[s_mask, "sapex2_fct_ms_mean"] / 1000.0,
        yerr=co_cc.loc[s_mask, "sapex2_fct_ms_ci95"] / 1000.0,
        color="#0072B2", marker="o", linewidth=1.9, capsize=2.5, label="SAPEX-2 Adopters"
    )
    ax.errorbar(
        frac_pct[g_mask], co_cc.loc[g_mask, "greedy_fct_ms_mean"] / 1000.0,
        yerr=co_cc.loc[g_mask, "greedy_fct_ms_ci95"] / 1000.0,
        color="#D55E00", marker="x", linewidth=1.6, linestyle="--", capsize=2.5, label="Selfish Dyn. Min-RTT"
    )
    ax.set_xticks([0, 25, 50, 75, 100])
    ax.set_xlabel("SAPEX-2 Deployment Share (%)")
    ax.set_ylabel("Sub-Population Mean FCT (s)")
    ax.set_title("(b) Incremental Deployment Coexistence (CC)")
    ax.legend(frameon=False, loc="upper right", fontsize=7.0)

    fig.tight_layout()
    _save(fig, "fig5_failover_coexistence")


# ---------------------------------------------------------------------------
# Figure 6: Multi-ISD Scalability (Exp 6: 20 -> 150 ASes, 16 -> 128 Flows)
# ---------------------------------------------------------------------------

def plot_fig6_scalability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp6_summary.csv"))
    fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.30))

    scales = [20, 50, 100, 150]
    xlabels = ["20 AS\n(16 fl.)", "50 AS\n(32 fl.)", "100 AS\n(64 fl.)", "150 AS\n(128 fl.)"]
    x = np.arange(len(scales))

    # Panel (a): Decision Latency (us) & Per-Host State vs Scale
    ax = axes[0]
    _style_ax(ax)
    s2 = df[df["algorithm"] == "sapex2_mp"].sort_values("n_ases")
    ol = df[df["algorithm"] == "mpquic_olia"].sort_values("n_ases")
    fl = df[df["algorithm"] == "floss"].sort_values("n_ases")
    ax.errorbar(x, s2["decision_us_mean_mean"], yerr=s2["decision_us_mean_ci95"],
                color="#0072B2", marker="o", linewidth=1.8, capsize=2.2, label="SAPEX-2 Mean CPU")
    ax.errorbar(x, s2["decision_us_p99_mean"], yerr=s2["decision_us_p99_ci95"],
                color="#56B4E9", marker="s", linestyle="--", linewidth=1.3, capsize=2.2, label="SAPEX-2 p99 CPU")
    ax.errorbar(x, ol["decision_us_mean_mean"], yerr=ol["decision_us_mean_ci95"],
                color="#009E73", marker="^", linewidth=1.3, capsize=2.2, label="MPQUIC-OLIA Mean")
    ax.errorbar(x, fl["decision_us_mean_mean"], yerr=fl["decision_us_mean_ci95"],
                color="#E69F00", marker="D", linewidth=1.2, capsize=2.2, label="FLOSS Mean")

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ax2.plot(x, s2["state_entries_per_host_mean"], color="#444444", linestyle=":",
             marker="P", linewidth=1.2, label="SAPEX-2 State/Host")
    ax2.set_ylabel("Per-Host State Entries", color="#444444")
    ax2.set_ylim(0, 35)
    ax2.tick_params(axis="y", colors="#444444")

    ax.set_xticks(x)
    ax.set_xticklabels(xlabels)
    ax.set_ylabel(r"Decision Latency ($\mu$s)")
    ax.set_ylim(0, 385)
    ax.set_title("(a) $O(1)$ Per-Host CPU & State Overhead")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=False, loc="upper left", fontsize=6.3, ncol=2)

    # Panel (b): Aggregate Goodput across Multi-ISD Scale
    ax = axes[1]
    _style_ax(ax)
    for alg in ["lowest_latency", "static_ecmp", "dynamic_min_rtt", "floss", "mpquic_olia", "sapex2_mp"]:
        sub = df[df["algorithm"] == alg].sort_values("n_ases")
        lw = 1.9 if alg in ("sapex2_mp", "mpquic_olia") else 1.2
        ax.errorbar(
            x, sub["aggregate_goodput_mbps_mean"],
            yerr=sub["aggregate_goodput_mbps_ci95"],
            color=PAL[alg], marker=MARKERS[alg], linewidth=lw, capsize=2.2,
            label=LABELS[alg],
        )
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels)
    ax.set_ylabel("Aggregate Goodput (Mbps)")
    ax.set_title("(b) Multi-ISD Throughput Scaling (CC)")
    ax.legend(frameon=False, loc="upper left", fontsize=6.7)

    fig.tight_layout()
    _save(fig, "fig6_scalability")


def main():
    plot_fig1_architecture()
    if os.path.exists(os.path.join(RES_DIR, "exp1_summary.csv")):
        plot_fig2_load_ratio()
    if os.path.exists(os.path.join(RES_DIR, "exp2_summary.csv")):
        plot_fig3_stability()
    if os.path.exists(os.path.join(RES_DIR, "exp3_summary.csv")):
        plot_fig4_shared_bottleneck()
    if os.path.exists(os.path.join(RES_DIR, "exp4b_timeseries_summary.csv")) and os.path.exists(os.path.join(RES_DIR, "exp5_summary.csv")):
        plot_fig5_failover_coexistence()
    if os.path.exists(os.path.join(RES_DIR, "exp6_summary.csv")):
        plot_fig6_scalability()


if __name__ == "__main__":
    main()
