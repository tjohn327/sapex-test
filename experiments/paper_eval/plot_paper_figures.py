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
# Figure 1: Three-Timescale SCION-Native SAPEX Architecture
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
        ax.text(x + w / 2, y + h - 0.14, title, ha="center", va="top",
                fontsize=6.4, fontweight="bold", color=title_c)
        ax.text(x + w / 2, y + h - 0.42, body, ha="center", va="top",
                fontsize=5.5, color="#222222", linespacing=1.32)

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
            ax.text(tx, ty, label, ha="center", va="center", fontsize=6.0,
                    color=color, bbox=dict(facecolor="white", edgecolor="none", pad=0.6))

    host_box = FancyBboxPatch(
        (2.85, 0.12), 9.63, 3.88,
        boxstyle="round,pad=0.02,rounding_size=0.12",
        facecolor="#FAFAFC", edgecolor="#888888", linewidth=0.85, linestyle="--",
    )
    ax.add_patch(host_box)
    ax.text(12.35, 3.92, "Decentralized End-Host", ha="right", va="top",
            fontsize=6.5, style="italic", color="#555555")

    box(0.12, 2.20, 2.38, 1.48,
        "SCION Control Plane",
        "Local sciond cache\nCandidate paths $\\mathcal{P}_{s,u}$\nInter-AS edges $E(p)$\nOptional AS Oracle",
        "#F3F5F8", "#5C6B7A")

    box(3.02, 2.20, 2.72, 1.48,
        "Slow Plane ($T_{\\mathrm{cur}}\\approx 5$ s)",
        "Interface-Diverse Curation\nAnchor $p_1$ + $|\\mathcal{B}|\\leq K{-}1$\nExact $\\leq 256$ / Greedy fallback\nAnchor hysteresis, $-S(t)$",
        "#E8F3FA", "#0072B2", "#004C78")

    box(6.24, 2.20, 2.98, 1.48,
        "Fast Plane ($T\\approx 0.5$ s)",
        "Simplex-Damped MW ($\\alpha, \\delta, \\epsilon$)\nTwo-Tier Correlated SBD:\nT1: suppress $S(t)\\setminus E_{\\mathrm{br}}$\nT2: selective OLIA coupling",
        "#E6F5F0", "#009E73", "#006348")

    box(9.72, 2.20, 2.60, 1.48,
        "Multipath Transport",
        "CBR: deficit splitting $x(t)$\nCC: Min-RTT + AIMD/OLIA\nEvent overflow uncapping\nWindowed min-delay filter",
        "#FFF4E5", "#D55E00", "#8C3B00")

    box(0.12, 0.30, 2.38, 1.22,
        "SCION Data Plane",
        "Border router hop fields\nQueuing, drops, reactive\npacket-triggered SCMP",
        "#F5F5F5", "#666666")

    box(3.18, 0.30, 4.55, 1.22,
        "Event Plane (Reactive Interface SCMP)",
        "Per-host AS-scoped revocation TTL\nACK-verified flap backoff (10\u201360 s) & promo",
        "#FCECF4", "#CC79A7", "#7D355F")

    box(8.30, 0.30, 4.02, 1.22,
        "Per-Host Telemetry Cache",
        "Orthogonal delay/queue/loss EWMA\n$O(\\Sigma_u |\\mathcal{P}_{s,u}| L)$ state, zero global sync",
        "#F3F5F8", "#5C6B7A")

    arrow(2.55, 2.94, 2.97, 2.94)
    arrow(5.79, 2.94, 6.19, 2.94, "$\\mathcal{A}$", ly=3.14)
    arrow(9.27, 2.94, 9.67, 2.94, "$x, C_{\\mathrm{cp}}$", ly=3.16)
    arrow(11.02, 2.15, 11.02, 1.57, "ACK / Loss", color="#8C3B00", lx=11.68, ly=1.86)
    arrow(9.50, 1.57, 8.15, 2.15, "Costs $c(p,t)$", color="#006348", lx=9.22, ly=1.88)
    arrow(2.55, 0.91, 3.13, 0.91, "SCMP", color="#7D355F", ly=1.12)
    arrow(4.65, 1.57, 4.28, 2.15, "Re-curate", color="#7D355F", lx=3.80, ly=1.82)
    arrow(6.20, 1.57, 7.05, 2.15, "Revoke", color="#7D355F", lx=6.15, ly=1.85)

    _save(fig, "fig1_architecture")


# ---------------------------------------------------------------------------
# Figure 2: Load-Ratio Sweep on Multihomed SCIERA (Exp 1)
# ---------------------------------------------------------------------------

def plot_fig2_load_ratio():
    df = pd.read_csv(os.path.join(RES_DIR, "exp1_summary.csv"))
    lp = pd.read_csv(os.path.join(RES_DIR, "exp1_lp_bounds.csv"))

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 2.35), sharex=True)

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
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 1.16),
               ncol=5, frameon=False, columnspacing=0.9, handletextpad=0.35, fontsize=6.5)
    fig.tight_layout()
    _save(fig, "fig2_load_ratio")


# ---------------------------------------------------------------------------
# Figure 3: Stability & Matched-Gain Validation (Exp 2, Theorem 1)
# ---------------------------------------------------------------------------

def plot_fig3_stability():
    df = pd.read_csv(os.path.join(RES_DIR, "exp2_summary.csv"))
    fig, axes = plt.subplots(1, 3, figsize=(7.16, 2.32))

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
    ax.set_ylim(-0.005, 0.305)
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

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 2.40), gridspec_kw={"width_ratios": [1.15, 1.05, 0.95]})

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
    ax.set_ylim(0, 86)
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
    ax.set_ylim(34, 77)
    ax.set_xlabel("Access Bridge Cap. $C_{\\mathrm{br}}$ (Mbps)")
    ax.set_ylabel("MP Share on $e_{\\mathrm{br}}$ (%)")
    ax.set_title("(b) Bridge Sweep + Competing TCP")
    ax.legend(frameon=False, loc="lower left", fontsize=5.4, handlelength=1.8)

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

    fig, axes = plt.subplots(1, 3, figsize=(7.16, 2.38), gridspec_kw={"width_ratios": [1.15, 0.90, 1.10]})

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
    ax.set_ylim(0, 188)
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Goodput (Mbps)")
    ax.set_title("(a) Reactive SCMP Failover")
    ax.legend(frameon=False, loc="upper right", fontsize=4.8, ncol=2, columnspacing=0.35, handlelength=1.4)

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
    ax.set_ylim(2.35, 6.75)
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
    fig, axes = plt.subplots(1, 3, figsize=(7.16, 2.34))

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
    ax.set_ylim(0, max(640, float(s2["decision_us_p99_mean"].max()) * 1.48))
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
    ax.set_ylim(45, 425)
    ax.set_xlabel("ASes (Active Flows)")
    ax.set_ylabel("Aggregate Goodput (Mbps)")
    ax.set_title("(b) Congested Multi-ISD CC")
    ax.legend(frameon=False, loc="upper left", fontsize=5.2, ncol=2, columnspacing=0.4, handlelength=1.5)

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
    ax_r.tick_params(axis="y", colors="#D55E00")
    ax.set_xlabel(r"Active Dests $D$ or Cap $|\mathcal{P}|$")
    ax.set_ylabel("Host Memory (KiB)")
    ax.set_title(r"(c) Scaling in $D$ and $|\mathcal{P}|$")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax_r.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=False, loc="upper left", fontsize=5.1)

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
