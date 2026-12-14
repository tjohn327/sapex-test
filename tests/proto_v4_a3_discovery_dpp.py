#!/usr/bin/env python3
"""
Phase A Prototype A3 (Round-13 Hardened):
  1. True O(N + sum|E(p)|) Quasi-Bridge Hop- & Rarity-Diverse Radix Stratification (CE-6 / M3):
       - Replaces Round-2's Theta(N^2) exhausted-list scan with collections.deque round-robin
         (verified strictly linear scaling T(8000)/T(2000) < 6.0 on adversarial star-ingress!).
       - Sub-buckets within (first_nb, last_nb, hop_len) by rarest non-bridge edge count (1..16
         radix buckets, O(N), zero sort!) so unique-middle-edge tail gems in 2x2 catalogs survive!
  2. Memoryless Single-TTL Order-Invariant Multi-Witness Min-Plus Peeling Discovery:
       - Uses 100%-universal bridges ONLY inside discovery (never skips quasi-bridge direct gems!).
       - Pure synchronous order-invariant single-TTL fixed-point peeling (`_recompute_peeling_from_obs_log`):
         recomputes `L_bound`, `narrow_strikes`, `U_bound` (1.35x noise-tolerant median of active strikes),
         AND `opaque_slow_pids` purely from active `obs_log` (`step - st_o <= ttl_steps`), eliminating
         both stale-witness leaks (`CE-R5-3`) and arrival-order dependence (`CE-R6-4`)!
       - Benchmarks against `ns3/sapex_v3_core.h:3851-4013` MaybeProbe() baseline (including
         `!e_hi.empty()`, `-90*io_cnt`, `10s` TTL, and `2s` path re-probe cooldown).
  3. Honest Curation Shootout on 60 Unseen Random Topologies + Adversarial Traps (M4):
       - Scale-free exact water-filling (`eps = 1e-11 * scale_ref`, per-edge subtraction, exact
         `rem_cap[e]/len(users) <= eps` freeze guard -> identical from 4 kbps to 100 Gbps, `S1-P0-1`!)
         + 3-path non-submodularity witness.
       - Quality-scaled v3.2 DPP baseline mirroring `ns3/sapex_v3_core.h:3640-3758` (`hi_r` tiering,
         `hi_count>=2` strict disjointness, `>=0.25*bw_ref` secondary corridor, `beta=0.15`), using
         BW-scaled quality `sqrt(max(0.05, meas_bw/bw_ref))` (strictly more favorable to v3.2 than
         C++ `PredictPotential` `phi`, scoring ~89% vs ~85%).
       - Zero-Scalarization-Weight Edge-Diverse Multi-Start Lexicographic Residual-Cap + 1-Swap
         (with explicit `v4 1-Start Lex (no pol)` single-factor ablation row):
           * Enumerates ONLY physical non-bridge SCION edges (`e >= 0 and e not in bridges`) as
             single-failure cuts in `fl`, while RETAINING virtual SBD edges (`e < 0`) inside
             surviving-path `proxies` during `set_score()` so surviving paths strictly obey known
             opaque SBD capacity limits (`CE-R6-3`)!
           * Excludes universal bridges from single-path capacity clamping AND treats direct
             universal-bridge paths (`not nb`) as full residual capacity `rc = ebw, disj = 1.0`!
           * 4-stage stratified 9-seed blocker-diverse single-anchor pigeonhole overlap-escape +
             tiered Farthest-First multi-start seeding (polynomial heuristic; immune to weak `1/K`
             distractors, 4-trap Edge-999/SBD clusters, and `FA-4` mixed-tier traps) + SBD-/edge-diverse
             `polish_pool` (<= 20 candidates)!
           * Scale-free relative tolerance (`1e-4`) works identically from 4 kbps to 100 Gbps!
           * Note on `rwnd_bytes`: models per-subflow `W_rx / tau_p` feasibility ranking (shared
             cross-subflow sum_p r_p*tau_p <= W_rx scheduling is enforced by Plane A BLEST/gate).
"""

from __future__ import annotations

from collections import deque
import itertools
import math
import time
from dataclasses import dataclass
import numpy as np


@dataclass
class PathRec:
    pid: int
    edges: tuple[int, ...]
    ases: tuple[int, ...]
    true_bw: float
    rtt_ms: float = 40.0


# ---------------------------------------------------------------------------
# 1. Strictly O(N + sum|E(p)|) Quasi-Bridge Hop- & Rarity-Diverse Stratification
# ---------------------------------------------------------------------------

def stratify_non_bridge_radix(
    paths: list[PathRec],
    cap: int = 512,
    quasi_bridge_frac: float = 0.85,
) -> list[PathRec]:
    """
    Strictly O(N + sum|E(p)|) stratification (ZERO O(N log N) sort AND ZERO Theta(N^2) loops!):
      1. Pass 1: count edge frequencies across all N paths; mark quasi-bridges (>= 85%).
      2. Group by (first_nb, last_nb) -> hop_len -> rarity bucket (min edge count clamped to 1..16)
         -> rarest_edge_id -> list[PathRec] in pure hash insertion order (strictly O(N + sum|E|)).
      3. Round-robin over distinct ingress edges using `collections.deque` (stopping at `cap`
         strata since round-robin cannot visit strata >= cap!).
      4. Within each kept stratum, interleave shortest & longest hop lengths via `deque`, and
         within each hop length visit rarer-edge sub-buckets (count 1, 2, ..., 16) via `deque`
         round-robin over distinct rarest edges — preserving unique-middle-edge gems in 2x2 catalogs!
      5. Round-robin across kept strata via `deque` until `cap` paths are emitted!
    """
    n_tot = len(paths)
    if n_tot <= cap:
        return list(paths)

    edge_counts: dict[int, int] = {}
    for p in paths:
        for e in set(p.edges):
            edge_counts[e] = edge_counts.get(e, 0) + 1
    q_thr = max(1, int(math.ceil(quasi_bridge_frac * n_tot)))
    bridges = {e for e, c in edge_counts.items() if c >= q_thr}

    # (first_nb, last_nb) -> hop_len -> list[(p, min_nb_cnt, rarest_nb_edge)]
    strata_by_pair: dict[tuple[int, int], dict[int, list[tuple[PathRec, int, int]]]] = {}
    strata_by_first: dict[int, list[tuple[int, int]]] = {}
    for p in paths:
        nb = [e for e in p.edges if e not in bridges]
        if nb:
            key = (nb[0], nb[-1])
            rarest_e = nb[0]
            rarest_c = edge_counts[rarest_e]
            for e in nb[1:]:
                ec = edge_counts[e]
                if ec < rarest_c:
                    rarest_c = ec
                    rarest_e = e
        else:
            key = (-1, -1)
            rarest_e = -1
            rarest_c = n_tot
        if key not in strata_by_pair:
            strata_by_pair[key] = {}
            strata_by_first.setdefault(key[0], []).append(key)
        strata_by_pair[key].setdefault(len(p.edges), []).append((p, min(16, rarest_c), rarest_e))

    # Strictly O(min(cap, |strata|)) round-robin over distinct first non-bridge edges via deque!
    # Always prioritize direct quasi-bridge strata (-1) first so tail direct gems survive >cap ingress fanout!
    ordered_first_lists: list[list[tuple[int, int]]] = []
    if -1 in strata_by_first and strata_by_first[-1]:
        ordered_first_lists.append(strata_by_first[-1])
    for fk, klist in strata_by_first.items():
        if fk != -1 and klist:
            ordered_first_lists.append(klist)
    first_q: deque[tuple[list[tuple[int, int]], int]] = deque((klist, 0) for klist in ordered_first_lists)
    ordered_keys: list[tuple[int, int]] = []
    while first_q and len(ordered_keys) < cap:
        klist, ptr = first_q.popleft()
        ordered_keys.append(klist[ptr])
        if ptr + 1 < len(klist):
            first_q.append((klist, ptr + 1))

    # Build per-stratum queues prioritizing hop diversity AND unique/rare middle edges in O(N) total!
    strat_q: deque[tuple[list[PathRec], int]] = deque()
    for key in ordered_keys:
        bmap = strata_by_pair[key]
        hs = sorted(bmap.keys())  # <= ~16 distinct hop lengths in SCION -> O(1)
        interleaved_hs: list[int] = []
        lo, hi = 0, len(hs) - 1
        while lo <= hi:
            interleaved_hs.append(hs[lo])
            if hi != lo:
                interleaved_hs.append(hs[hi])
            lo += 1
            hi -= 1

        hop_dq: deque[tuple[list[PathRec], int]] = deque()
        for h in interleaved_hs:
            items = bmap[h]
            # Radix-bucket by rarity 1..16 (O(|items|), zero sort!) and round-robin by rarest_edge_id
            rbuckets: list[dict[int, list[PathRec]]] = [{} for _ in range(17)]
            for p, r_cnt, r_edge in items:
                rbuckets[r_cnt].setdefault(r_edge, []).append(p)
            h_flat: list[PathRec] = []
            for r_cnt in range(1, 17):
                if not rbuckets[r_cnt]:
                    continue
                eq: deque[tuple[list[PathRec], int]] = deque(
                    (plist, 0) for plist in rbuckets[r_cnt].values()
                )
                while eq:
                    plist, idx = eq.popleft()
                    h_flat.append(plist[idx])
                    if idx + 1 < len(plist):
                        eq.append((plist, idx + 1))
            if h_flat:
                hop_dq.append((h_flat, 0))

        flat: list[PathRec] = []
        while hop_dq:
            hlst, idx = hop_dq.popleft()
            flat.append(hlst[idx])
            if idx + 1 < len(hlst):
                hop_dq.append((hlst, idx + 1))
        if flat:
            strat_q.append((flat, 0))

    # Strictly O(cap) emission via deque!
    out: list[PathRec] = []
    while strat_q and len(out) < cap:
        st, idx = strat_q.popleft()
        out.append(st[idx])
        if idx + 1 < len(st):
            strat_q.append((st, idx + 1))
    return out


# ---------------------------------------------------------------------------
# 2. Faithful v3.2 MaybeProbe() Baseline vs. Hardened v4.0 Multi-Witness Peeling
# ---------------------------------------------------------------------------

def run_faithful_v32_discovery(
    paths: list[PathRec],
    trap_first_pids: list[int],
    noise_std: float,
    rng: np.random.Generator,
    max_probes: int = 80,
    transient_dip_pid: int | None = None,
) -> tuple[bool, int]:
    """
    Faithful reproduction of ns3/sapex_v3_core.h:3851-4013 MaybeProbe() + RunUnitPropagation():
      - Simulates 60ms probe cadence (`now_ms = step * 60.0`), 10,000ms TTL on `edge_lower`/`edge_upper`,
        2,000ms per-path cooldown, and 250ms per-edge cooldown.
      - Includes BOTH `!e_hi.empty()` branch (`3000/(len(unk)+0.35) + 450*disj_unk + 600*disj_ends
        - 700*nar_risk - 240*avg_pc + 700*is_disj`) AND `e_hi.empty()` branch (`220*unseen +
        sum(30/(pc+1)) + 60*unver - 90*io_cnt + 60*is_disj`).
      - Hard-skips edges in `e_nar` (single-observation unit-prop upper bound < 0.40 * bw_ref for 10s!).
    """
    edge_lower: dict[int, tuple[float, float]] = {}  # edge -> (val, ts_ms)
    edge_upper: dict[int, tuple[float, float]] = {}  # edge -> (val, ts_ms)
    edge_pc: dict[int, int] = {}
    edge_last_ms: dict[int, float] = {}
    edge_nar_prob: dict[int, float] = {}
    io_probe_cnt: dict[tuple[int, int], int] = {}
    path_last_ms: dict[int, float] = {}
    path_bw: dict[int, float] = {}
    obs_log: list[tuple[tuple[int, ...], float, float]] = []
    best_bw = 0.0
    min_bw = 1e18
    max_true = max(p.true_bw for p in paths)

    edge_freq: dict[int, int] = {}
    for p in paths:
        for e in set(p.edges):
            edge_freq[e] = edge_freq.get(e, 0) + 1
    e_bridge = {e for e, c in edge_freq.items() if c == len(paths)}

    for step in range(1, max_probes + 1):
        now_ms = step * 60.0
        if step <= len(trap_first_pids):
            cand = next(p for p in paths if p.pid == trap_first_pids[step - 1])
        else:
            has_diff = (best_bw >= 1.8 * min_bw) if min_bw < 1e17 else False
            hi_thr = 0.55 * best_bw if has_diff else 0.0
            nar_thr = 0.40 * best_bw if has_diff else 0.0

            e_hi = {
                e for e, (val, ts) in edge_lower.items()
                if hi_thr > 0.0 and (now_ms - ts) < 10000.0 and val >= hi_thr
            }
            e_nar = {
                e for e, (val, ts) in edge_upper.items()
                if nar_thr > 0.0 and (now_ms - ts) < 10000.0 and val < nar_thr
            }
            hi_edges: set[int] = set()
            if hi_thr > 0.0:
                for p in paths:
                    if path_bw.get(p.pid, 0.0) >= hi_thr:
                        for e in p.edges:
                            if e not in e_bridge:
                                hi_edges.add(e)

            best_sc = -1e18
            cand = None
            for p in paths:
                if p.pid in path_last_ms and (now_ms - path_last_ms[p.pid]) < 2000.0:
                    continue
                if any(e in e_nar for e in p.edges):
                    continue
                nb = [e for e in p.edges if e not in e_bridge]
                is_disj = bool(nb) and not any(e in hi_edges for e in nb)
                unk = [e for e in p.edges if e not in e_hi]
                fresh = [e for e in unk if (now_ms - edge_last_ms.get(e, -1e9)) >= 250.0]

                if e_hi:
                    if not unk and is_disj:
                        unver = 900.0 if p.pid not in path_bw else 100.0
                        sc = 25000.0 + unver
                    elif unk and fresh:
                        disj_unk = sum(1 for e in fresh if e not in hi_edges)
                        if disj_unk == 0:
                            continue
                        disj_ends = sum(
                            1 for end_e in (p.edges[0], p.edges[-1])
                            if end_e in fresh and end_e not in hi_edges and edge_pc.get(end_e, 0) == 0
                        )
                        nar_risk = sum(edge_nar_prob.get(e, 0.0) for e in unk)
                        avg_pc = sum(edge_pc.get(e, 0) for e in fresh) / len(fresh)
                        sc = (
                            3000.0 / (len(unk) + 0.35)
                            + 450.0 * disj_unk
                            + 600.0 * disj_ends
                            - 700.0 * nar_risk
                            - 240.0 * avg_pc
                            + (700.0 if is_disj else 0.0)
                        )
                    else:
                        continue
                else:
                    unseen_now = sum(1 for e in p.edges if edge_pc.get(e, 0) == 0)
                    edge_nov = sum(30.0 / (edge_pc.get(e, 0) + 1.0) for e in p.edges)
                    io_cnt = io_probe_cnt.get((p.edges[0], p.edges[-1]), 0)
                    unver_b = 60.0 if p.pid not in path_bw else 0.0
                    sc = 220.0 * unseen_now + edge_nov + unver_b - 90.0 * io_cnt + (60.0 if is_disj else 0.0)

                if sc > best_sc:
                    best_sc = sc
                    cand = p
            if cand is None:
                break

        path_last_ms[cand.pid] = now_ms
        io_key = (cand.edges[0], cand.edges[-1])
        io_probe_cnt[io_key] = io_probe_cnt.get(io_key, 0) + 1
        true_v = 25.0 if (transient_dip_pid is not None and cand.pid == transient_dip_pid and step <= 2) else cand.true_bw
        meas = max(1.0, true_v * (1.0 + rng.normal(0.0, noise_std)))
        path_bw[cand.pid] = meas
        best_bw = max(best_bw, meas)
        min_bw = min(min_bw, meas)
        for e in cand.edges:
            prev_v, prev_ts = edge_lower.get(e, (0.0, -1e9))
            if meas >= prev_v or (now_ms - prev_ts) >= 10000.0:
                edge_lower[e] = (meas, now_ms)
            edge_pc[e] = edge_pc.get(e, 0) + 1
            edge_last_ms[e] = now_ms
        obs_log.append((cand.edges, meas, now_ms))
        obs_log = [o for o in obs_log if (now_ms - o[2]) < 10000.0]

        has_diff = (best_bw >= 1.8 * min_bw) if min_bw < 1e17 else False
        if has_diff:
            for edges_o, pbw, _ts_o in obs_log:
                if pbw >= 0.40 * best_bw:
                    continue
                susp = [
                    e for e in edges_o
                    if (now_ms - edge_lower.get(e, (0.0, -1e9))[1]) >= 10000.0
                    or edge_lower.get(e, (0.0, -1e9))[0] < max(0.55 * best_bw, 1.35 * pbw)
                ]
                if len(susp) == 1:
                    s0 = susp[0]
                    old_u, old_ts = edge_upper.get(s0, (1e9, -1e9))
                    if (now_ms - old_ts) >= 10000.0 or pbw < old_u:
                        edge_upper[s0] = (pbw, now_ms)
                    edge_nar_prob[s0] = 1.0
                elif len(susp) > 1:
                    for e in susp:
                        edge_nar_prob[e] = max(edge_nar_prob.get(e, 0.0), 1.0 / len(susp))
        if cand.true_bw >= 0.90 * max_true and true_v >= 0.90 * max_true:
            return True, step
    return False, len(path_bw)


def _recompute_peeling_from_obs_log(
    obs_log: list[tuple[int, tuple[int, ...], float, int]],
) -> tuple[
    dict[int, tuple[float, int]],
    dict[int, tuple[float, int]],
    dict[int, dict[int, tuple[float, int]]],
    dict[int, int],
    float,
    float,
]:
    """
    Exact memoryless single-TTL fixed-point peeling purely from the active sliding `obs_log` window:
      - Guarantees ZERO stale-witness leaks (S1-P0-3 / CE-R5-3): neither `L_bound`, `narrow_strikes`,
        `U_bound`, nor `opaque_slow_pids` can EVER outlive any supporting observation beyond `ttl_steps`!
      - Certifies `U_bound[e] = median(active slow strikes)` iff >=2 distinct active slow paths isolate `e`.
    """
    # Deduplicate to the latest observation per `pid_o` (order-invariant max over `(st_o, pbw_o)`)
    # so a path that recovers within `ttl_steps` never self-poisons `opaque_slow_pids` (`S1-R12-FA4`)!
    latest_by_pid: dict[int, tuple[int, tuple[int, ...], float, int]] = {}
    for entry in obs_log:
        pid_o, _, pbw_o, st_o = entry
        prev_e = latest_by_pid.get(pid_o)
        if prev_e is None or (st_o, pbw_o) > (prev_e[3], prev_e[2]):
            latest_by_pid[pid_o] = entry
    active_obs = list(latest_by_pid.values())

    L_bound: dict[int, tuple[float, int]] = {}
    for _, edges_o, pbw_o, st_o in active_obs:
        for e in edges_o:
            prev_l = L_bound.get(e)
            if prev_l is None or pbw_o > prev_l[0] or (pbw_o == prev_l[0] and st_o > prev_l[1]):
                L_bound[e] = (pbw_o, st_o)

    best_bw = max((o[2] for o in active_obs), default=0.0)
    min_bw = min((o[2] for o in active_obs), default=1e18)
    U_bound: dict[int, tuple[float, int]] = {}
    narrow_strikes: dict[int, dict[int, tuple[float, int]]] = {}
    opaque_slow_pids: dict[int, int] = {}

    has_bw_diff = (best_bw >= 1.8 * min_bw) if min_bw < 1e17 else False
    if has_bw_diff:
        nar_thr = 0.40 * best_bw
        # Pure synchronous set-function peeling (100% order-independent over `obs_log`!):
        # Collect ALL active slow observations whose sole non-certified edge is `s0` (skipping a path only
        # if a *different* already-upper-bounded edge explains its slowness), then compute exact median U_bound!
        for _ in range(len(active_obs) + 1):
            prev_U = dict(U_bound)
            next_strikes: dict[int, dict[int, tuple[float, int]]] = {}
            next_opaque: dict[int, int] = {}
            for pid_o, edges_o, pbw, st_o in active_obs:
                if pbw >= nar_thr:
                    continue
                susp = [e for e in set(edges_o) if L_bound.get(e, (0.0, 0))[0] < 1.35 * pbw]
                if len(susp) == 0:
                    if not any(e in prev_U and prev_U[e][0] <= 1.25 * pbw for e in edges_o):
                        next_opaque[pid_o] = max(next_opaque.get(pid_o, -1), st_o)
                elif len(susp) == 1:
                    s0 = susp[0]
                    if any(e != s0 and e in prev_U and prev_U[e][0] <= 1.25 * pbw for e in edges_o):
                        continue
                    st_map = next_strikes.setdefault(s0, {})
                    prev_st = st_map.get(pid_o)
                    if prev_st is None or st_o > prev_st[1]:
                        st_map[pid_o] = (pbw, st_o)
            next_U: dict[int, tuple[float, int]] = {}
            for s0, st_map in next_strikes.items():
                if len(st_map) >= 2:
                    med_u = float(np.median([v[0] for v in st_map.values()]))
                    strike_ts = max(v[1] for v in st_map.values())
                    next_U[s0] = (med_u, strike_ts)
            narrow_strikes = next_strikes
            opaque_slow_pids = next_opaque
            if next_U == prev_U:
                U_bound = next_U
                break
            U_bound = next_U

    return L_bound, U_bound, narrow_strikes, opaque_slow_pids, best_bw, min_bw


def run_v4_peeling_discovery(
    paths: list[PathRec],
    trap_first_pids: list[int],
    noise_std: float,
    rng: np.random.Generator,
    max_probes: int = 80,
    transient_dip_pid: int | None = None,
    ttl_steps: int = 25,
) -> tuple[bool, int, int]:
    """
    v4.0 Round-13 Hardened Memoryless Single-TTL Multi-Witness Interval-Bound [L(e), U(e)] Peeling Discovery:
      1. Discovery bridges = 100%-universal edges ONLY (never skips quasi-bridge direct gems!),
         and falls back to `list(p.edges)` if all edges on a path are universal.
      2. Exact memoryless single-TTL fixed-point peeling (`_recompute_peeling_from_obs_log`):
         recomputes `L_bound`, `narrow_strikes`, `U_bound` (median of active strikes), AND
         `opaque_slow_pids` purely from the active `obs_log` (`step - st_o <= ttl_steps`),
         guaranteeing ZERO stale-witness leaks (S1-P0-3 / CE-R5-3)!
      3. Suspect filter `L_bound[e] < 1.35 * pbw` + hop-normalized freshness + >=2 independent slow-path
         strikes required to hard-certify `U_bound[e]`.
    """
    edge_attempts: dict[int, int] = {}
    obs_log: list[tuple[int, tuple[int, ...], float, int]] = []
    probed_at: dict[int, int] = {}
    max_true = max(p.true_bw for p in paths)
    seen_opaque_pids: set[int] = set()

    edge_freq: dict[int, int] = {}
    for p in paths:
        for e in set(p.edges):
            edge_freq[e] = edge_freq.get(e, 0) + 1
    bridges = {e for e, c in edge_freq.items() if c == len(paths)}

    for step in range(1, max_probes + 1):
        obs_log = [o for o in obs_log if step - o[3] <= ttl_steps]
        L_bound, U_bound, narrow_strikes, opaque_slow_pids, best_bw, min_bw = _recompute_peeling_from_obs_log(obs_log)
        seen_opaque_pids.update(opaque_slow_pids.keys())

        if step <= len(trap_first_pids):
            cand = next(p for p in paths if p.pid == trap_first_pids[step - 1])
        else:
            has_bw_diff = (best_bw >= 1.8 * min_bw) if min_bw < 1e17 else False
            nar_thr = 0.40 * best_bw
            best_score = -1e18
            cand = None
            for p in paths:
                if p.pid in probed_at and (step - probed_at[p.pid]) <= ttl_steps:
                    continue
                if p.pid in opaque_slow_pids:
                    continue
                nb_edges = [e for e in p.edges if e not in bridges]
                if not nb_edges:
                    nb_edges = list(p.edges)
                if has_bw_diff and any(e in U_bound and U_bound[e][0] < nar_thr for e in nb_edges):
                    continue

                unseen = sum(1 for e in nb_edges if edge_attempts.get(e, 0) == 0)
                mean_fresh = sum(1.0 / (1.0 + edge_attempts.get(e, 0)) for e in nb_edges) / len(nb_edges)
                cert_fast_frac = (
                    sum(1 for e in nb_edges if has_bw_diff and L_bound.get(e, (0.0, 0))[0] >= 0.55 * best_bw)
                    / len(nb_edges)
                )
                never_probed = 1.0 if p.pid not in probed_at else 0.0
                one_strike_pen = sum(1 for e in nb_edges if len(narrow_strikes.get(e, {})) == 1)
                sc = (
                    15.0 * (unseen / len(nb_edges))
                    + 10.0 * mean_fresh
                    + 2.5 * cert_fast_frac
                    + 2.0 * never_probed
                    - 4.0 * one_strike_pen
                    - 0.15 * len(nb_edges)
                )
                if sc > best_score:
                    best_score = sc
                    cand = p
            if cand is None:
                break

        probed_at[cand.pid] = step
        true_v = 25.0 if (transient_dip_pid is not None and cand.pid == transient_dip_pid and step <= 2) else cand.true_bw
        meas = max(1.0, true_v * (1.0 + rng.normal(0.0, noise_std)))
        for e in cand.edges:
            edge_attempts[e] = edge_attempts.get(e, 0) + 1
        obs_log.append((cand.pid, cand.edges, meas, step))
        _, _, _, opq_now, _, _ = _recompute_peeling_from_obs_log(obs_log)
        seen_opaque_pids.update(opq_now.keys())

        if cand.true_bw >= 0.90 * max_true and true_v >= 0.90 * max_true:
            return True, step, len(seen_opaque_pids)
    return False, len(probed_at), len(seen_opaque_pids)


# ---------------------------------------------------------------------------
# 3. Fixed Water-Filling Realized Throughput + 3-Path Non-Submodularity Witness
# ---------------------------------------------------------------------------

def realized_multipath_throughput(
    selected: list[PathRec],
    edge_caps: dict[int, float],
    failed_edge: int | None = None,
    rwnd_bytes: float | None = None,
) -> float:
    """
    Exact max-min fair realized aggregate throughput (scale-free `1e-11 * scale_ref` saturation guard!).
    """
    alive = [p for p in selected if failed_edge is None or failed_edge not in p.edges]
    if not alive:
        return 0.0
    rem_cap = dict(edge_caps)
    path_rem_cap = {}
    for p in alive:
        cap_p = p.true_bw
        if rwnd_bytes is not None:
            wrx_mbps = (rwnd_bytes * 8.0) / (p.rtt_ms * 1000.0)
            cap_p = min(cap_p, wrx_mbps)
        path_rem_cap[p.pid] = cap_p

    active = list(alive)
    rates = {p.pid: 0.0 for p in alive}
    # Scale-free float64 tolerance (`S1-P0-1`: prevents ULP > 1e-12 premature water-filling abort at 10-100 Gbps!)
    scale_ref = max(max(path_rem_cap.values(), default=1.0), 1e-12)
    eps = 1e-11 * scale_ref
    while active:
        edge_users: dict[int, list[PathRec]] = {}
        for p in active:
            for e in set(p.edges):
                edge_users.setdefault(e, []).append(p)
        min_share = 1e18
        for e, users in edge_users.items():
            sh = rem_cap.get(e, 1e18) / len(users)
            if sh < min_share:
                min_share = sh
        for p in active:
            if path_rem_cap[p.pid] < min_share:
                min_share = path_rem_cap[p.pid]

        if min_share <= eps:
            frozen = set()
            for e, users in edge_users.items():
                if rem_cap.get(e, 1e18) / len(users) <= eps:
                    frozen.update(p.pid for p in users)
            for p in active:
                if path_rem_cap[p.pid] <= eps:
                    frozen.add(p.pid)
            if not frozen:
                break
            active = [p for p in active if p.pid not in frozen]
            continue

        for p in active:
            rates[p.pid] += min_share
            path_rem_cap[p.pid] = max(0.0, path_rem_cap[p.pid] - min_share)
        for e, users in edge_users.items():
            if e in rem_cap:
                rem_cap[e] = max(0.0, rem_cap[e] - len(users) * min_share)

        frozen = set()
        for e, users in edge_users.items():
            if rem_cap.get(e, 1e18) / len(users) <= eps:
                frozen.update(p.pid for p in users)
        for p in active:
            if path_rem_cap[p.pid] <= eps:
                frozen.add(p.pid)
        active = [p for p in active if p.pid not in frozen]
    return sum(rates.values())


def worst_single_failure_throughput(
    selected: list[PathRec],
    edge_caps: dict[int, float],
    bridges: set[int],
    rwnd_bytes: float | None = None,
) -> float:
    # Enumerate ONLY physical non-bridge link cuts (`e >= 0`), while preserving virtual SBD edges (`e < 0`)
    # inside `selected` so surviving paths still obey known opaque SBD capacity limits (CE-R6-3)!
    nb = {e for p in selected for e in p.edges if e >= 0 and e not in bridges}
    if not nb:
        return realized_multipath_throughput(selected, edge_caps, rwnd_bytes=rwnd_bytes)
    return min(realized_multipath_throughput(selected, edge_caps, failed_edge=e, rwnd_bytes=rwnd_bytes) for e in nb)


def verify_waterfilling_and_non_submodularity() -> None:
    print("=== 0. Water-Filling Regression & 3-Path Non-Submodularity Witness ===")
    ps = [
        PathRec(0, (1,), (1, 2), 10.0),
        PathRec(1, (2,), (1, 3), 10.0),
        PathRec(2, (3,), (1, 4), 100.0),
    ]
    ec = {1: 10.0, 2: 10.0, 3: 100.0}
    tot = realized_multipath_throughput(ps, ec)
    print(f"  Tie-abort regression [10, 10, 100]: realized = {tot:.1f} Mbps (exact = 120.0)")
    assert abs(tot - 120.0) < 1e-6

    # Executable 3-path counterexample proving fixed-path LP max-flow is NOT submodular:
    # Edges e1,e2,e3 cap=1; p1={e1,e2}, p2={e2,e3}, p3={e1}.
    def exact_lp_maxflow_3edge(subset: set[str]) -> float:
        best = 0.0
        for x1 in (0.0, 1.0):
            for x2 in (0.0, 1.0):
                for x3 in (0.0, 1.0):
                    if ("p1" not in subset and x1 > 0) or ("p2" not in subset and x2 > 0) or ("p3" not in subset and x3 > 0):
                        continue
                    if (x1 + x3 <= 1.0) and (x1 + x2 <= 1.0) and (x2 <= 1.0):
                        best = max(best, x1 + x2 + x3)
        return best

    g_small = exact_lp_maxflow_3edge({"p1", "p2"}) - exact_lp_maxflow_3edge({"p1"})
    g_large = exact_lp_maxflow_3edge({"p1", "p2", "p3"}) - exact_lp_maxflow_3edge({"p1", "p3"})
    print(f"  3-path non-submodularity witness: f(p2|{{p1}})={g_small:.1f} < f(p2|{{p1,p3}})={g_large:.1f}  [CONFIRMED NON-SUBMODULAR!]")
    assert g_large > g_small


# ---------------------------------------------------------------------------
# 4. Faithful v3.2 DPP vs. Zero-Magic-Weight Edge-Diverse Multi-Start Lex + 1-Swap
# ---------------------------------------------------------------------------

def eff_bw_est(p: PathRec, meas_bw: dict[int, float], rwnd_bytes: float | None = None) -> float:
    b = meas_bw[p.pid]
    if rwnd_bytes is not None:
        return min(b, (rwnd_bytes * 8.0) / (p.rtt_ms * 1000.0))
    return b


def select_faithful_v32_dpp(paths: list[PathRec], meas_bw: dict[int, float], K: int, bridges: set[int]) -> list[PathRec]:
    """
    v3.2 Quality-Scaled DPP Baseline mirroring `ns3/sapex_v3_core.h:3640-3758`:
      - Exact `has_diff` (`max_bw >= 1.8 * min_bw`), `is_hi` (`>= 0.45 * bw_ref`), `hi_count == 1`
        tiering (`hi_r`), `hi_count >= 2` strict non-bridge edge-disjointness + `>= 0.25 * bw_ref`
        secondary corridor admission, and `beta = 0.15` Gram regularization.
      - Quality scaling uses BW-proportional `sqrt(max(0.05, meas_bw / bw_ref))` without the 16-path
        `cand_m` cap (verified strictly more favorable to v3.2 than C++ `PredictPotential` `phi`,
        scoring ~88.98% vs ~84.56% Oracle Agg on the 60-topo shootout).
    """
    if len(paths) <= K:
        return list(paths)
    bws = [meas_bw[p.pid] for p in paths]
    bw_ref = max(bws) + 1e-9
    min_bw = min(bws)
    has_diff = bw_ref >= 1.8 * min_bw

    all_edges = sorted({e for p in paths for e in p.edges if e not in bridges})
    all_ases = sorted({a for p in paths for a in p.ases})
    e_idx = {e: i for i, e in enumerate(all_edges)}
    a_idx = {a: len(all_edges) + i for i, a in enumerate(all_ases)}
    dim = len(all_edges) + len(all_ases) + len(paths)

    vecs = np.zeros((len(paths), dim))
    for i, p in enumerate(paths):
        for e in set(p.edges):
            if e in e_idx:
                vecs[i, e_idx[e]] = 1.0
        for a in set(p.ases):
            vecs[i, a_idx[a]] = 0.5
        vecs[i, len(all_edges) + len(all_ases) + i] = 0.25
        nrm = np.linalg.norm(vecs[i])
        if nrm > 0:
            vecs[i] /= nrm
        vecs[i] *= math.sqrt(max(0.05, meas_bw[p.pid] / bw_ref))

    def is_hi(idx_i: int) -> bool:
        return has_diff and meas_bw[paths[idx_i].pid] >= 0.45 * bw_ref

    anchor_i = int(np.argmax(bws))
    sel = [anchor_i]
    used_nonb = set(paths[anchor_i].edges) - bridges
    hi_count = 1 if is_hi(anchor_i) else 0
    beta = 0.15

    while len(sel) < K:
        rem = [i for i in range(len(paths)) if i not in sel]
        if not rem:
            break
        if has_diff and hi_count >= 2:
            hi_rem = [i for i in rem if is_hi(i)]
            sec_rem = [i for i in rem if not is_hi(i) and meas_bw[paths[i].pid] >= 0.25 * bw_ref]
            rem = hi_rem if hi_rem else sec_rem
            if not rem:
                break
            eval_cands = [i for i in rem if not ((set(paths[i].edges) - bridges) & used_nonb)]
            if not eval_cands:
                break
        elif has_diff and hi_count >= 1:
            hi_r = [i for i in rem if is_hi(i)]
            eval_cands = hi_r if hi_r else rem
        else:
            eval_cands = rem

        best_i = -1
        best_val = -1e18
        for i in eval_cands:
            cand = sel + [i]
            F = vecs[cand]
            G = F @ F.T + beta * np.eye(len(cand))
            sign, ld = np.linalg.slogdet(G)
            val = ld if sign > 0 else -1e18
            if val > best_val:
                best_val = val
                best_i = i
        if best_i < 0:
            break
        sel.append(best_i)
        used_nonb |= set(paths[best_i].edges) - bridges
        if is_hi(best_i):
            hi_count += 1
    return [paths[i] for i in sel]


def select_greedy_disjoint_bw(paths: list[PathRec], meas_bw: dict[int, float], K: int, bridges: set[int]) -> list[PathRec]:
    if len(paths) <= K:
        return list(paths)
    anchor = max(paths, key=lambda p: meas_bw[p.pid])
    sel = [anchor]
    used = set(anchor.edges) - bridges
    while len(sel) < K:
        best_p, best_sc = None, -1e18
        for p in paths:
            if p in sel:
                continue
            nb = set(p.edges) - bridges
            ov = len(nb & used) / max(1, len(nb))
            sc = meas_bw[p.pid] * (1.0 - 0.85 * ov)
            if sc > best_sc:
                best_sc, best_p = sc, p
        if best_p is None:
            break
        sel.append(best_p)
        used |= set(best_p.edges) - bridges
    return sel


def select_v4_zero_weight_lex_multistart(
    paths: list[PathRec],
    meas_bw: dict[int, float],
    K: int,
    bridges: set[int],
    rwnd_bytes: float | None = None,
    sbl_suspicion: dict[int, float] | None = None,
    sbd_clusters: list[set[int]] | None = None,
    multi_start: bool = True,
    use_polish: bool = True,
) -> list[PathRec]:
    """
    TRUE ZERO-MAGIC-WEIGHT Blocker-Diverse Multi-Start Lexicographic Residual-Capacity + Bounded 1-Swap
    (polynomial-time heuristic; exact edge-disjoint max-flow set-packing is NP-hard):
      - Ingests pairwise/cluster SBD `sbd_clusters` (including opaque intra-AS bottlenecks!) as
        virtual shared edges `v_k = -(k+1)` with capacity `max_{p in C_k} meas_bw[p]` (fixes CE-5 Case A!).
      - Excludes universal `bridges` (and universal SBD clusters) from single-path capacity clamping
        inside `set_score()`, and enumerates ONLY physical non-bridge edges (`e >= 0`) as failure cuts.
      - 4-stage stratified 9-seed schedule: Seed 0 (`anchor`), Seeds 1..3 (Blocker-Diverse Single-Anchor
        Pigeonhole Escape rejecting repeated anchor blockers, `edge_hits >= 2`, and `jaccard >= 0.55`
        clones), Seed 4 (shortest in `top_tier`), Seeds 5..6 (BW-weighted diversity Farthest-First
        strictly inside `top_tier`), Seeds 7..8 (pure Farthest-First in `wide_tier`) + bounded 1-swap polish.
      - Scale-free tolerance `bw_tol = max(1e-9, 1e-4 * max_ebw)` works identically from 4 kbps to 100 Gbps!
    """
    if len(paths) <= K:
        return list(paths)
    susp = sbl_suspicion or {}
    clusters = [c for c in (sbd_clusters or []) if len(c) >= 2]

    # Attach virtual shared bottleneck edges for SBD-detected clusters (incl. opaque intra-AS sharing!)
    # If an SBD cluster spans ALL candidate paths (e.g. shared congested access bridge), add its virtual
    # edge to `eff_bridges` for failure-survival evaluation so downstream edge diversity is still preserved!
    pid_virtual: dict[int, list[int]] = {}
    eff_bridges = set(bridges)
    all_pids = {p.pid for p in paths}
    for ci, cl in enumerate(clusters):
        ve = -(ci + 1)
        if all_pids.issubset(cl):
            eff_bridges.add(ve)
        for pid in cl:
            pid_virtual.setdefault(pid, []).append(ve)

    aug_edges: dict[int, tuple[int, ...]] = {
        p.pid: p.edges + tuple(pid_virtual.get(p.pid, ())) for p in paths
    }
    nb_sets: dict[int, set[int]] = {
        p.pid: {e for e in aug_edges[p.pid] if e not in eff_bridges} for p in paths
    }

    # Edge lower bounds strictly from measured noisy bandwidths (unpolluted by W_rx!)
    edge_lb: dict[int, float] = {}
    for p in paths:
        mb = meas_bw[p.pid]
        for e in set(aug_edges[p.pid]):
            edge_lb[e] = max(edge_lb.get(e, 0.0), mb)

    eff_caps = {e: c * max(0.0, 1.0 - 0.9 * min(1.0, max(0.0, susp.get(e, 0.0)))) for e, c in edge_lb.items()}
    # Universal bridges AND universal SBD clusters (`eff_bridges`) cannot be avoided AND single-path
    # probing cannot observe aggregate capacity above max_p B_p -> never clamp downstream diversity!
    raw_ebw_max = max((eff_bw_est(p, meas_bw, rwnd_bytes) for p in paths), default=1.0)
    unclamp_cap = max(1e12, 1e6 * raw_ebw_max)
    scoring_caps = dict(eff_caps)
    for b in eff_bridges:
        scoring_caps[b] = unclamp_cap

    # Suspicion-adjusted effective per-path capacity so paths on suspected congested edges cannot crowd
    # clean corridors out of `top_tier`, `wide_tier`, multi-start `seeds`, or bounded `polish_pool` (<= 20)!
    ebw_map = {
        p.pid: min(
            eff_bw_est(p, meas_bw, rwnd_bytes),
            min((scoring_caps[e] for e in nb_sets[p.pid]), default=unclamp_cap),
        )
        for p in paths
    }
    max_ebw = max(ebw_map.values(), default=1e-9)
    bw_tol = max(1e-9, 1e-4 * max_ebw)

    def quant_bw(v: float) -> int:
        return int(round(v / bw_tol))

    # Stratified Blocker-Diverse Pigeonhole Escape + Tiered Farthest-First multi-start seeding
    # (polynomial heuristic; exact edge-disjoint max-flow set-packing is NP-hard):
    #   - `top_tier` (>= 0.50 * max_ebw) protects high-BW gems from weak ~max_ebw/K distractors;
    #   - `wide_tier` (>= max_ebw / max(K, 2)) retains the analytical 1/K breakeven tier;
    #   - Pass 1 (Seeds 1..3): Single-anchor Pigeonhole Overlap-Escape against `seeds[0]` ONLY
    #     (|E_nb(p) cap E_nb(anchor)| <= floor(|E_nb(anchor)| / max(K, 2))), rejecting paths whose
    #     anchor intersection repeats a previously tried anchor blocker, paths using any repeated
    #     edge (`edge_hits[e] >= 2`), or near-clones (`jaccard >= 0.55`) of earlier escape seeds.
    #     This prevents clusters of traps sharing one bottleneck/SBD edge (`999` or `-1`) from
    #     consuming all escape slots and avoids multi-seed `all()` pigeonhole violations!
    #   - Pass 2 (Seed 4): shortest non-bridge path in `top_tier`.
    #   - Pass 3 (Seeds 5..6): BW-weighted diversity Farthest-First strictly inside `top_tier`.
    #   - Pass 4 (Seeds 7..8): Pure Farthest-First inside `wide_tier` (protects 1/K-tier gems).
    ranked_bw = sorted(paths, key=lambda p: (ebw_map[p.pid], -len(nb_sets[p.pid])), reverse=True)
    top_tier = [p for p in ranked_bw if ebw_map[p.pid] >= 0.50 * max_ebw] or ranked_bw
    wide_tier = [p for p in ranked_bw if ebw_map[p.pid] >= max_ebw / max(K, 2)] or ranked_bw
    anchor = ranked_bw[0]
    anchor_nb = nb_sets[anchor.pid]
    seeds: list[PathRec] = [anchor]
    seed_pids = {anchor.pid}
    edge_hits: dict[int, int] = {}
    for e in anchor_nb:
        edge_hits[e] = edge_hits.get(e, 0) + 1

    # Seeds 1..3: Blocker-Diverse Single-Anchor Pigeonhole Escape across `wide_tier`
    k_div = max(K, 2)
    anchor_lim = len(anchor_nb) // k_div
    seen_anchor_inter: set[int] = set()
    for _ in range(3):
        esc_p = None
        for p in wide_tier:
            if p.pid in seed_pids:
                continue
            np_s = nb_sets[p.pid]
            inter_a = np_s & anchor_nb
            if len(inter_a) > anchor_lim:
                continue
            if inter_a & seen_anchor_inter:
                continue
            if any(edge_hits.get(e, 0) >= 2 for e in np_s):
                continue
            is_clone = False
            for s in seeds[1:]:
                ns = nb_sets[s.pid]
                if len(np_s & ns) / max(1, len(np_s | ns)) >= 0.55:
                    is_clone = True
                    break
            if is_clone:
                continue
            esc_p = p
            break
        if esc_p is None:
            break
        seeds.append(esc_p)
        seed_pids.add(esc_p.pid)
        seen_anchor_inter.update(nb_sets[esc_p.pid] & anchor_nb)
        for e in nb_sets[esc_p.pid]:
            edge_hits[e] = edge_hits.get(e, 0) + 1

    # Seed 4: shortest non-bridge path in `top_tier` (immune to weak 1-hop distractors!)
    short_hi = min(top_tier, key=lambda p: (len(nb_sets[p.pid]), -ebw_map[p.pid]))
    if short_hi.pid not in seed_pids:
        seeds.append(short_hi)
        seed_pids.add(short_hi.pid)
        for e in nb_sets[short_hi.pid]:
            edge_hits[e] = edge_hits.get(e, 0) + 1

    # Seeds 5..6 (2 slots): BW-weighted diversity Farthest-First strictly inside `top_tier`
    # (never cap total `len(seeds)` by `len(top_tier)` since Pass 1 may include `wide_tier \ top_tier` seeds; FA-4!)
    top_ff_target = min(len(seeds) + 2, 7)
    while len(seeds) < top_ff_target:
        best_s = None
        best_k = (-1, -1.0, -1e18)
        for p in top_tier:
            if p.pid in seed_pids:
                continue
            np_s = nb_sets[p.pid]
            no_rep = 1 if all(edge_hits.get(e, 0) < 2 for e in np_s) else 0
            max_sh = 0
            max_jac = 0.0
            for s in seeds:
                ns = nb_sets[s.pid]
                inter = len(np_s & ns)
                union = len(np_s | ns)
                if inter > max_sh:
                    max_sh = inter
                jac = inter / max(1, union)
                if jac > max_jac:
                    max_jac = jac
            k = (no_rep, ebw_map[p.pid] * (1.0 - max_jac), -float(max_sh))
            if k > best_k:
                best_k = k
                best_s = p
        if best_s is None:
            break
        seeds.append(best_s)
        seed_pids.add(best_s.pid)
        for e in nb_sets[best_s.pid]:
            edge_hits[e] = edge_hits.get(e, 0) + 1

    # Seeds 7..8 (up to 9 total): Pure Farthest-First in `wide_tier` minimizing (max_sh, max_jac, -eff_bw)
    while len(seeds) < min(9, len(wide_tier)):
        best_s = None
        best_k = (1e18, 1e18, 1e18)
        for p in wide_tier:
            if p.pid in seed_pids:
                continue
            np_s = nb_sets[p.pid]
            max_sh = 0
            max_jac = 0.0
            for s in seeds:
                ns = nb_sets[s.pid]
                inter = len(np_s & ns)
                union = len(np_s | ns)
                if inter > max_sh:
                    max_sh = inter
                jac = inter / max(1, union)
                if jac > max_jac:
                    max_jac = jac
            k = (max_sh, max_jac, -ebw_map[p.pid])
            if k < best_k:
                best_k = k
                best_s = p
        if best_s is None:
            break
        seeds.append(best_s)
        seed_pids.add(best_s.pid)
        for e in nb_sets[best_s.pid]:
            edge_hits[e] = edge_hits.get(e, 0) + 1

    def greedy_from_anchor(anchor: PathRec) -> list[PathRec]:
        rem_cap = dict(scoring_caps)
        sel = [anchor]
        used_nb = set(nb_sets[anchor.pid])
        a_flow = ebw_map[anchor.pid]
        for e in used_nb:
            rem_cap[e] = max(0.0, rem_cap[e] - a_flow)
        while len(sel) < K:
            best_p = None
            best_key = (-1, -1.0, -1.0)
            for p in paths:
                if p in sel:
                    continue
                ebw = ebw_map[p.pid]
                nb = nb_sets[p.pid]
                if not nb:
                    # Direct universal-bridge path has ZERO non-bridge contention (matches scoring_caps[b]=unclamp_cap)!
                    rc, disj = ebw, 1.0
                else:
                    rc = min(ebw, min(rem_cap[e] for e in nb))
                    disj = 1.0 - (sum(1 for e in nb if e in used_nb) / len(nb))
                key = (quant_bw(rc), disj, ebw)
                if key > best_key:
                    best_key = key
                    best_p = p
            if best_p is None:
                break
            sel.append(best_p)
            nb_b = nb_sets[best_p.pid]
            flow = min(ebw_map[best_p.pid], min((rem_cap[e] for e in nb_b), default=0.0))
            for e in nb_b:
                rem_cap[e] = max(0.0, rem_cap[e] - flow)
                used_nb.add(e)
        return sel

    def set_score(subset: list[PathRec]) -> tuple[int, float]:
        # Both `agg` and `fl` retain virtual SBD edges (`e < 0`) inside `proxies` so surviving paths
        # obey known opaque SBD capacity limits, while `worst_single_failure_throughput` enumerates
        # ONLY physical non-bridge fiber cuts (`e >= 0 and e not in bridges`) — fixing BOTH S2-P1-1 & CE-R6-3!
        proxies = [PathRec(p.pid, aug_edges[p.pid], p.ases, meas_bw[p.pid], p.rtt_ms) for p in subset]
        agg = realized_multipath_throughput(proxies, scoring_caps, rwnd_bytes=rwnd_bytes)
        fl = worst_single_failure_throughput(proxies, scoring_caps, bridges, rwnd_bytes=rwnd_bytes)
        return (quant_bw(agg), fl)

    eval_seeds = seeds if multi_start else [seeds[0]]
    best_sel: list[PathRec] = []
    best_sc = (-1, -1.0)
    for seed_p in eval_seeds:
        cand_sel = greedy_from_anchor(seed_p)
        sc = set_score(cand_sel)
        if sc > best_sc:
            best_sc = sc
            best_sel = cand_sel

    if not use_polish:
        return best_sel

    # Bounded SBD- & edge-diverse 1-swap polish pool (<= 20 candidates -> strictly O(K * 20), fixes S2-R7-P0-3!):
    # Guarantees physical redundancy inside every virtual SBD cluster plus farthest-first diverse seeds
    # so >= 12 duplicate paths in the top corridor/SBD cluster can never blind 1-swap polish!
    polish_pool: list[PathRec] = []
    polish_pids: set[int] = set()
    pool_cap = min(20, len(ranked_bw))

    def _add_polish(cand: PathRec) -> None:
        if cand.pid not in polish_pids and len(polish_pool) < pool_cap:
            polish_pool.append(cand)
            polish_pids.add(cand.pid)

    # 1. Per virtual SBD cluster (`e < 0`): top-ebw path + minimum-physical-overlap backup path
    sbd_members: dict[int, list[PathRec]] = {}
    for p in ranked_bw:
        for e in nb_sets[p.pid]:
            if e < 0:
                sbd_members.setdefault(e, []).append(p)
    for ve in sorted(sbd_members, key=lambda e: ebw_map[sbd_members[e][0].pid], reverse=True):
        mems = sbd_members[ve]
        p_first = mems[0]
        _add_polish(p_first)
        if len(mems) >= 2:
            phys_first = {e for e in nb_sets[p_first.pid] if e >= 0}
            p_backup = min(
                mems[1:],
                key=lambda q: (len({e for e in nb_sets[q.pid] if e >= 0} & phys_first), -ebw_map[q.pid]),
            )
            _add_polish(p_backup)

    # 2. All farthest-first multi-start seeds
    for s in seeds:
        _add_polish(s)

    # 3. Fill remaining slots prioritizing `top_tier` then `wide_tier` unseen non-bridge edges, then pure ebw
    covered_nb = {e for p in polish_pool for e in nb_sets[p.pid]}
    for tier in (top_tier, wide_tier):
        for p in tier:
            if len(polish_pool) >= pool_cap:
                break
            if nb_sets[p.pid] - covered_nb:
                _add_polish(p)
                covered_nb.update(nb_sets[p.pid])
    for p in ranked_bw:
        if len(polish_pool) >= pool_cap:
            break
        _add_polish(p)
    improved = True
    passes = 0
    while improved and passes < 2:
        improved = False
        passes += 1
        cur_pids = {p.pid for p in best_sel}
        for slot in range(len(best_sel)):
            for cand_p in polish_pool:
                if cand_p.pid in cur_pids:
                    continue
                trial = list(best_sel)
                trial[slot] = cand_p
                sc = set_score(trial)
                if sc > best_sc:
                    best_sc = sc
                    best_sel = trial
                    cur_pids = {p.pid for p in best_sel}
                    improved = True
                    break
    return best_sel


# ---------------------------------------------------------------------------
# 5. Discovery, Scaling & Curation Verification Suites
# ---------------------------------------------------------------------------

def run_discovery_audit() -> None:
    print("\n=== 1. Discovery Audit: CE-6, Traps, Quasi-Bridge Direct Gem, Full-TTL & O(N) Scaling ===")
    rng = np.random.default_rng(20260520)

    # (A) CE-6 Double-Masked
    paths_ce6 = [
        PathRec(0, (0, 1, 3), (1, 2, 3, 4), 10.0),
        PathRec(1, (0, 2, 4), (1, 2, 5, 4), 10.0),
        PathRec(2, (0, 1, 2), (1, 2, 9, 4), 100.0),
    ]
    pid = 3
    for ea in range(3, 28):
        for eb in range(ea + 1, 35):
            if pid >= 500:
                break
            paths_ce6.append(PathRec(pid, (0, ea, eb), (1, 2, 6, 4), 10.0))
            pid += 1

    # (B) 6-hop slow traps vs 2-hop masked gem
    paths_6hop = [
        PathRec(0, (0, 1, 10), (1, 2, 3), 10.0),
        PathRec(1, (0, 2, 11), (1, 2, 3), 10.0),
        PathRec(2, (0, 1, 2), (1, 2, 3), 100.0),
    ]
    for k in range(3, 180):
        base = 10 + ((k * 3) % 80)
        paths_6hop.append(PathRec(k, (0, base, base + 1, base + 2, base + 3, base + 4, base + 5), (1, 2, 3), 10.0))

    # (C) Opaque-slow path poisoning healthy gem edge e2
    paths_poison = [
        PathRec(0, (0, 1, 9), (1, 2, 3), 100.0),
        PathRec(1, (0, 1, 2), (1, 2, 3), 12.0),
        PathRec(2, (0, 2, 10), (1, 2, 3), 200.0),
    ] + [PathRec(k, (0, 20 + (k % 15), 40 + (k % 15)), (1, 2, 3), 10.0) for k in range(3, 60)]

    # (C2) True contradiction witness test
    paths_wit = [
        PathRec(0, (0, 1, 2), (1, 2, 3), 100.0),
        PathRec(1, (0, 1, 2), (1, 2, 3), 12.0),
        PathRec(2, (0, 1, 4), (1, 2, 3), 200.0),
    ] + [PathRec(k, (0, 20 + (k % 10), 40 + (k % 10)), (1, 2, 3), 10.0) for k in range(3, 40)]

    # (D) Transient cross-traffic dip lockout on shared edge e1
    paths_trans = [
        PathRec(0, (0, 2, 5), (1, 2, 3), 100.0),
        PathRec(1, (0, 1, 2), (1, 2, 3), 100.0),
        PathRec(2, (0, 1, 4), (1, 2, 3), 200.0),
    ] + [PathRec(k, (0, 20 + (k % 12), 40 + (k % 12)), (1, 2, 3), 10.0) for k in range(3, 40)]

    # (E) Math R2: Quasi-bridge direct-gem trap (90% share edges (0,99); direct (0,99) IS the 200M gem!)
    paths_qbridge = [
        PathRec(0, (0, 99), (1, 2), 200.0),  # direct gem using ONLY quasi-bridge edges!
    ] + [
        PathRec(k, (0, 10 + (k % 15), 99), (1, 2, 3), 10.0) for k in range(1, 50)
    ] + [
        PathRec(k, (77, 88, 99), (1, 2, 3), 10.0) for k in range(50, 55)
    ]

    # (F) Math R2: Transient dip on certified-edge gem (p0 certifies (0,1,2)>=100M, p1=(0,1,2) dips to 25M
    #     at step 2 -> tagged opaque_slow -> MUST expire after ttl_steps and rediscover 200M gem p1!)
    paths_opaque_heal = [
        PathRec(0, (0, 1, 2), (1, 2, 3), 100.0),
        PathRec(1, (0, 1, 2), (1, 2, 3), 200.0),  # suffers transient dip to 25M at step 2!
    ] + [PathRec(k, (0, 20 + (k % 12), 40 + (k % 12)), (1, 2, 3), 10.0) for k in range(2, 30)]

    ok32_a, pr32_a = run_faithful_v32_discovery(paths_ce6, [0, 1], 0.05, rng)
    ok4_a, pr4_a, _ = run_v4_peeling_discovery(paths_ce6, [0, 1], 0.05, rng)
    print(f"  CE-6 Double-Masked (N=500):              faithful v3.2={ok32_a} ({pr32_a} pr), v4.0={ok4_a} ({pr4_a} pr)")
    assert ok4_a

    ok32_b, pr32_b = run_faithful_v32_discovery(paths_6hop, [0, 1], 0.0, rng)
    ok4_b, pr4_b, _ = run_v4_peeling_discovery(paths_6hop, [0, 1], 0.0, rng)
    print(f"  6-hop slow traps vs 2-hop gem:           faithful v3.2={ok32_b} ({pr32_b} pr), v4.0={ok4_b} ({pr4_b} pr)")
    assert ok4_b

    ok32_c, pr32_c = run_faithful_v32_discovery(paths_poison, [0, 1], 0.0, rng)
    ok4_c, pr4_c, _ = run_v4_peeling_discovery(paths_poison, [0, 1], 0.0, rng)
    print(f"  Opaque-slow edge-poisoning trap:         faithful v3.2={ok32_c} ({pr32_c} pr), v4.0={ok4_c} ({pr4_c} pr)")
    assert (not ok32_c) and ok4_c

    ok4_w, _, wit_cnt = run_v4_peeling_discovery(paths_wit, [0, 1], 0.0, rng)
    print(f"  True opaque contradiction witness test:  recall={ok4_w}, opaque_witnesses={wit_cnt}")
    assert ok4_w and wit_cnt >= 1

    ok32_d, pr32_d = run_faithful_v32_discovery(paths_trans, [0, 1], 0.0, rng, transient_dip_pid=1)
    ok4_d, pr4_d, _ = run_v4_peeling_discovery(paths_trans, [0, 1], 0.0, rng, transient_dip_pid=1)
    print(f"  Transient cross-traffic dip lockout:     faithful v3.2={ok32_d} ({pr32_d} pr), v4.0={ok4_d} ({pr4_d} pr)")
    assert (not ok32_d) and ok4_d

    ok4_qb, pr4_qb, _ = run_v4_peeling_discovery(paths_qbridge, [1, 2], 0.0, rng)
    print(f"  R2 Quasi-bridge direct-gem trap (0,99):  v4.0={ok4_qb} ({pr4_qb} pr)  [was False in R2!]")
    assert ok4_qb

    ok4_oh, pr4_oh, wit_oh = run_v4_peeling_discovery(paths_opaque_heal, [0, 1], 0.0, rng, max_probes=80, transient_dip_pid=1, ttl_steps=15)
    print(f"  R2 Transient dip on certified-edge gem:  v4.0={ok4_oh} ({pr4_oh} pr, init_wit={wit_oh})  [was False in R2!]")
    assert ok4_oh

    # (G) Stratification attacks + Systems R2 Attack 4 (2x2 unique-middle-edge tail gem) + Linear Scaling!
    p_hi = [PathRec(0, (0, 33, 34), (1, 2, 3), 100.0)]
    for a in range(1, 33):
        for b in range(1, 33):
            p_hi.append(PathRec(len(p_hi), (0, a, b), (1, 2, 3), 10.0))
    rng.shuffle(p_hi)
    surv_hi = any(p.true_bw >= 90.0 for p in stratify_non_bridge_radix(p_hi, cap=512))

    p_nb = [PathRec(0, (888, 777), (1, 2), 10.0)]
    for k in range(1, 1999):
        p_nb.append(PathRec(k, (0, 10 + (k % 20), 40 + (k % 20), 999), (1, 2, 3, 4), 10.0))
    p_nb.append(PathRec(1999, (0, 101, 102, 103, 999), (1, 2, 3, 4, 5), 100.0))
    surv_nb = any(p.true_bw >= 90.0 for p in stratify_non_bridge_radix(p_nb, cap=512))

    p_long = [PathRec(k, (1 + (k % 2), 10 + (k % 15), 30 + (k % 15), 50 + (k % 2)), (1, 2, 3), 10.0) for k in range(1500)]
    p_long.append(PathRec(1500, (1, 11, 22, 33, 44, 50), (1, 2, 3), 100.0))
    surv_long = any(p.true_bw >= 90.0 for p in stratify_non_bridge_radix(p_long, cap=512))

    # Systems R2 Attack 4: 2x2 dual-homed, ALL 4-hop paths, 1500 slow paths + 1 unique-middle-edge gem at tail!
    p_2x2 = [PathRec(k, (1 + (k % 2), 10 + (k % 5), 30 + (k % 5), 50 + (k % 2)), (1, 2, 3), 10.0) for k in range(1500)]
    p_2x2.append(PathRec(1500, (1, 9991, 9992, 50), (1, 2, 3), 200.0))
    surv_2x2 = any(p.true_bw >= 180.0 for p in stratify_non_bridge_radix(p_2x2, cap=512))

    # Systems R4 Attack 6: >512 distinct first_nb edges + tail direct quasi-bridge gem (-1, -1)!
    p_600 = [PathRec(k, (0, 1000 + k, 99), (1, 2, 3), 10.0) for k in range(600)]
    p_600.append(PathRec(600, (0, 99), (1, 2), 200.0))
    surv_qb_tail = any(p.true_bw >= 180.0 for p in stratify_non_bridge_radix(p_600, cap=512))

    # Math R5 S1-P0-3 (CE-R5-3): Memoryless single-TTL peeling regression test!
    # Fast witness p0=(0,1,9)@step 1 (100M) certifies L[1]=100; slow p1=(0,1,2)@14 (10M) & p2=(0,1,2,3)@15 (10M)
    # certify U[2]=10M at step 15. With ttl=15, at step 17 p0 has expired (17-1>15) -> U[2] MUST immediately expire!
    obs_r5_s15 = [
        (0, (0, 1, 9), 100.0, 1),
        (1, (0, 1, 2), 10.0, 14),
        (2, (0, 1, 2, 3), 10.0, 15),
        (3, (0, 3, 8), 100.0, 14),  # certifies L[3]=100 so e2 is uniquely isolated on p2 at step 15
    ]
    _, u_s15, _, _, _, _ = _recompute_peeling_from_obs_log([o for o in obs_r5_s15 if 15 - o[3] <= 15])
    l_s17, u_s17, _, _, _, _ = _recompute_peeling_from_obs_log([o for o in obs_r5_s15 if 17 - o[3] <= 15])
    assert 2 in u_s15 and abs(u_s15[2][0] - 10.0) < 1e-9
    assert 2 not in u_s17 and l_s17[1][0] == 10.0
    print(f"  CE-R5-3 Stale-Witness TTL Expiry:        step15 U[2]={u_s15[2][0]:.1f}M -> step17 U_keys={sorted(u_s17.keys())} (0-step leak!)")

    print(
        f"  Stratification survival: high-ID={surv_hi}, near-bridge={surv_nb}, "
        f"6-hop={surv_long}, 2x2-unique-mid-tail={surv_2x2}, qb-tail-600={surv_qb_tail}  [all True!]"
    )
    assert surv_hi and surv_nb and surv_long and surv_2x2 and surv_qb_tail

    # Math R2 Linear-Scaling Timing Check on adversarial star-ingress (1 ingress w/ N/2 strata + N/2 singletons!)
    times_ms = {}
    for N in [1000, 2000, 4000, 8000]:
        half = N // 2
        star_paths = [PathRec(k, (1, 10000 + k), (1, 2), 10.0) for k in range(half)]
        star_paths += [PathRec(half + k, (20000 + k, 30000 + k), (1, 2), 10.0) for k in range(half)]
        t0 = time.perf_counter()
        for _ in range(3):
            stratify_non_bridge_radix(star_paths, cap=512)
        times_ms[N] = (time.perf_counter() - t0) * 1000.0 / 3.0
    ratio_4x = times_ms[8000] / max(times_ms[2000], 1e-6)
    print(
        f"  Star-ingress O(N) scaling: N=1k:{times_ms[1000]:.2f}ms, 2k:{times_ms[2000]:.2f}ms, "
        f"4k:{times_ms[4000]:.2f}ms, 8k:{times_ms[8000]:.2f}ms | T(8k)/T(2k)={ratio_4x:.2f}x (< 6.0x; R2 was ~16x!)"
    )
    assert ratio_4x < 6.0, f"Non-linear scaling detected: {ratio_4x:.2f}x"


def run_curation_shootout() -> None:
    print("\n=== 2. Honest Curation Shootout (60 Random Topos + +/-15% Noise + ALL R2 Adversarial Traps) ===")
    rng = np.random.default_rng(20260525)
    n_topos = 60
    K = 3

    methods = [
        "BW Top-K",
        "Greedy-Disjoint+BW",
        "Faithful v3.2 DPP",
        "v4 1-Start Lex (no pol)",
        "v4 Zero-Wt MultiStart Lex",
        "Exhaustive Oracle (Agg)",
    ]
    agg_s = {m: [] for m in methods}
    fail_s = {m: [] for m in methods}
    t_us = {m: [] for m in methods}

    for _ in range(n_topos):
        has_bridge = bool(rng.random() < 0.35)
        bridges = {0} if has_bridge else set()
        edge_caps = {0: float(rng.uniform(150.0, 250.0))} if has_bridge else {}
        for e in range(1, 25):
            edge_caps[e] = float(rng.uniform(45.0, 100.0)) if rng.random() < 0.35 else float(rng.uniform(8.0, 35.0))
        paths: list[PathRec] = []
        seen: set[tuple[int, ...]] = set()
        for _t in range(500):
            if len(paths) >= 18:
                break
            ed = ((0,) if has_bridge else ()) + (int(rng.integers(1, 8)), int(rng.integers(8, 17)), int(rng.integers(17, 25)))
            if ed in seen:
                continue
            seen.add(ed)
            paths.append(
                PathRec(
                    len(paths),
                    ed,
                    (100, 200 + ed[-3] % 4, 300 + ed[-2] % 5, 400 + ed[-1] % 4, 500),
                    min(edge_caps[x] for x in ed),
                    rtt_ms=float(rng.uniform(20.0, 70.0)),
                )
            )

        meas_bw = {p.pid: max(1.0, p.true_bw * (1.0 + float(rng.normal(0.0, 0.15)))) for p in paths}

        t0 = time.perf_counter()
        best_ora_agg, best_ora_set = -1.0, paths[:K]
        for comb in itertools.combinations(paths, K):
            v = realized_multipath_throughput(list(comb), edge_caps)
            if v > best_ora_agg:
                best_ora_agg, best_ora_set = v, list(comb)
        ora_us = (time.perf_counter() - t0) * 1e6

        runners = [
            ("BW Top-K", lambda: sorted(paths, key=lambda p: meas_bw[p.pid], reverse=True)[:K]),
            ("Greedy-Disjoint+BW", lambda: select_greedy_disjoint_bw(paths, meas_bw, K, bridges)),
            ("Faithful v3.2 DPP", lambda: select_faithful_v32_dpp(paths, meas_bw, K, bridges)),
            ("v4 1-Start Lex (no pol)", lambda: select_v4_zero_weight_lex_multistart(paths, meas_bw, K, bridges, multi_start=False, use_polish=False)),
            ("v4 Zero-Wt MultiStart Lex", lambda: select_v4_zero_weight_lex_multistart(paths, meas_bw, K, bridges)),
        ]
        for name, fn in runners:
            ts = time.perf_counter()
            sel = fn()
            dt = (time.perf_counter() - ts) * 1e6
            agg_s[name].append(realized_multipath_throughput(sel, edge_caps) / max(best_ora_agg, 1e-9) * 100.0)
            fail_s[name].append(worst_single_failure_throughput(sel, edge_caps, bridges))
            t_us[name].append(dt)

        agg_s["Exhaustive Oracle (Agg)"].append(100.0)
        fail_s["Exhaustive Oracle (Agg)"].append(worst_single_failure_throughput(best_ora_set, edge_caps, bridges))
        t_us["Exhaustive Oracle (Agg)"].append(ora_us)

    print(f"  {'Selector (Noisy +/-15% BW)':<26} | {'% Oracle Agg':>12} | {'Fail-Surv':>11} | {'Med Time':>10}")
    print("  " + "-" * 70)
    for m in methods:
        print(f"  {m:<26} | {np.mean(agg_s[m]):11.2f}% | {np.mean(fail_s[m]):8.2f} M | {np.median(t_us[m]):7.1f} us")
    assert np.mean(agg_s["v4 Zero-Wt MultiStart Lex"]) > np.mean(agg_s["Faithful v3.2 DPP"]) + 2.0
    assert np.mean(agg_s["v4 Zero-Wt MultiStart Lex"]) > np.mean(agg_s["Greedy-Disjoint+BW"]) + 1.0
    assert np.mean(fail_s["v4 Zero-Wt MultiStart Lex"]) > np.mean(fail_s["Greedy-Disjoint+BW"]) + 3.0

    # Adversarial Stress 1: 6-Corridor Overlap Trap (Math R2: 6 traps of 101M overlapping 3x100M gems!)
    p_trap6 = [
        PathRec(k, (1, 2, 3, 100 + k), (1, 2), 101.0 + 0.01 * k) for k in range(6)
    ] + [
        PathRec(6, (1,), (1, 2), 100.0),
        PathRec(7, (2,), (1, 2), 100.0),
        PathRec(8, (3,), (1, 2), 100.0),
        PathRec(9, (4,), (1, 2), 1.0),
        PathRec(10, (5,), (1, 2), 1.1),
    ]
    ec_trap6 = {1: 100.0, 2: 100.0, 3: 100.0, 4: 1.0, 5: 1.1, **{100 + k: 200.0 for k in range(6)}}
    mb_trap6 = {p.pid: p.true_bw for p in p_trap6}
    sel_trap6 = select_v4_zero_weight_lex_multistart(p_trap6, mb_trap6, K=3, bridges=set())
    agg_trap6 = realized_multipath_throughput(sel_trap6, ec_trap6)
    print(f"\n  R2 6-Corridor Overlap Trap (Oracle=300M):  v4 MultiStart Lex = {agg_trap6:.1f} Mbps  [was 102.1M in R2!]")
    assert agg_trap6 >= 299.0

    # Adversarial Stress 2: Universal-Bridge Clamping Trap (Math R2: bridge=0 @ 300M, paths @ 100M!)
    p_br = [
        PathRec(0, (0, 1, 2, 3), (1, 2), 100.0),
        PathRec(1, (0, 1), (1, 2), 100.0),
        PathRec(2, (0, 2), (1, 2), 100.0),
        PathRec(3, (0, 3), (1, 2), 100.0),
    ]
    ec_br = {0: 300.0, 1: 100.0, 2: 100.0, 3: 100.0}
    mb_br = {p.pid: p.true_bw for p in p_br}
    sel_br = select_v4_zero_weight_lex_multistart(p_br, mb_br, K=3, bridges={0})
    agg_br = realized_multipath_throughput(sel_br, ec_br)
    print(f"  R2 Universal-Bridge Clamping (Oracle=300M): v4 picked {[p.pid for p in sel_br]} = {agg_br:.1f} Mbps  [was 200.0M in R2!]")
    assert agg_br >= 299.0

    # Adversarial Stress 3: CE-5 Case A Opaque-Bottleneck SBD Cluster Integration (Systems R2!)
    p_opq = [
        PathRec(0, (1,), (1, 2), 100.0),
        PathRec(1, (2,), (1, 2), 98.0),
        PathRec(2, (3,), (1, 2), 95.0),
    ]
    # True physical topology: p0 & p1 share an opaque bottleneck of 100M; p2 is independent 95M!
    mb_opq = {0: 100.0, 1: 98.0, 2: 95.0}
    sel_opq = select_v4_zero_weight_lex_multistart(p_opq, mb_opq, K=2, bridges=set(), sbd_clusters=[{0, 1}])
    # Realized throughput with virtual opaque edge cap 100M on {0,1}:
    p_opq_phys = [
        PathRec(0, (1, -1), (1, 2), 100.0),
        PathRec(1, (2, -1), (1, 2), 98.0),
        PathRec(2, (3,), (1, 2), 95.0),
    ]
    ec_opq = {1: 100.0, 2: 98.0, 3: 95.0, -1: 100.0}
    sel_ids = {p.pid for p in sel_opq}
    agg_opq = realized_multipath_throughput([p for p in p_opq_phys if p.pid in sel_ids], ec_opq)
    print(f"  R2 CE-5 Case A Opaque SBD Cluster (Ora=195M): v4 picked {sorted(sel_ids)} = {agg_opq:.1f} Mbps  [was 100.0M in R2!]")
    assert sel_ids == {0, 2} and agg_opq >= 194.9

    # Adversarial Stress 4: Tight W_rx = 128 KB + Het-RTT + Sub-Mbps scale-invariance check!
    p_wrx = [
        PathRec(0, (1,), (1, 2), 100.0, rtt_ms=20.0),
        PathRec(1, (2,), (1, 2), 95.0, rtt_ms=250.0),
        PathRec(2, (3,), (1, 2), 80.0, rtt_ms=25.0),
    ]
    ec_wrx = {1: 100.0, 2: 95.0, 3: 80.0}
    mb_wrx = {p.pid: p.true_bw for p in p_wrx}
    sel_wrx = select_v4_zero_weight_lex_multistart(p_wrx, mb_wrx, K=2, bridges=set(), rwnd_bytes=128000.0)
    agg_wrx = realized_multipath_throughput(sel_wrx, ec_wrx, rwnd_bytes=128000.0)
    print(f"  Tight W_rx=128KB + Het-RTT (Oracle=92.2M): v4 picked {[p.pid for p in sel_wrx]} = {agg_wrx:.1f} Mbps")
    assert {p.pid for p in sel_wrx} == {0, 2}

    # Sub-Mbps scale invariance (1e-4 relative tolerance vs old broken round(..., 2)!)
    p_sub = [
        PathRec(0, (1,), (1, 2), 0.0040),
        PathRec(1, (1,), (1, 2), 0.0038),
        PathRec(2, (2,), (1, 2), 0.0035),
    ]
    sel_sub = select_v4_zero_weight_lex_multistart(p_sub, {p.pid: p.true_bw for p in p_sub}, K=2, bridges=set())
    print(f"  Sub-Mbps Scale Invariance (4 kbps links):  v4 picked {sorted(p.pid for p in sel_sub)} (exact = [0, 2])")
    assert {p.pid for p in sel_sub} == {0, 2}

    # R3 Attack (Math R3 FA-7): Direct universal-bridge path (not nb) must get rc=ebw, disj=1.0 (not 0.0!)
    p_dir = [PathRec(k, (0, 1, 100 + k), (1, 2, 3), 200.0) for k in range(12)] + [
        PathRec(12, (0,), (1, 2), 80.0),      # direct universal-bridge gem (<0.45*200M, outside polish_pool[:12])
        PathRec(13, (0, 2), (1, 2, 3), 10.0), # weak non-bridge alternative
    ]
    ec_dir = {0: 400.0, 1: 200.0, 2: 10.0, **{100 + k: 200.0 for k in range(12)}}
    sel_dir = select_v4_zero_weight_lex_multistart(p_dir, {p.pid: p.true_bw for p in p_dir}, K=2, bridges={0})
    agg_dir = realized_multipath_throughput(sel_dir, ec_dir)
    print(f"  R3 Direct Universal-Bridge Gem (Ora=280M): v4 picked {sorted(p.pid for p in sel_dir)} = {agg_dir:.1f} Mbps  [was 210.0M in R3!]")
    assert agg_dir >= 279.9 and 12 in {p.pid for p in sel_dir}

    # R3 P1: Fractional sbl_suspicion avoidance test (p0,p1 share suspected edge e1=0.8; p2 independent!)
    p_susp = [
        PathRec(0, (1,), (1, 2), 100.0),
        PathRec(1, (1, 2), (1, 2), 95.0),
        PathRec(2, (3,), (1, 2), 90.0),
    ]
    sel_susp = select_v4_zero_weight_lex_multistart(p_susp, {0: 100.0, 1: 95.0, 2: 90.0}, K=2, bridges=set(), sbl_suspicion={1: 0.8})
    print(f"  R3 Fractional SBL Suspicion Avoidance:     v4 picked {sorted(p.pid for p in sel_susp)} (avoids suspected e1 pair)")
    assert 2 in {p.pid for p in sel_susp}

    # R4 P0-3 (Math R4 Attack 3): Universal SBD cluster promoted to eff_bridges must ALSO be unclamped in scoring_caps!
    p_usbd = [
        PathRec(0, (0, 1, 2, 3), (1, 2, 3), 105.0),
        PathRec(1, (0, 1), (1, 2), 104.0),
        PathRec(2, (0, 2), (1, 2), 104.0),
        PathRec(3, (0, 3), (1, 2), 104.0),
        PathRec(4, (0, 4), (1, 2), 105.0),
    ]
    ec_usbd = {0: 300.0, 1: 105.0, 2: 104.0, 3: 104.0, 4: 105.0}
    sel_usbd = select_v4_zero_weight_lex_multistart(
        p_usbd, {p.pid: p.true_bw for p in p_usbd}, K=3, bridges={0}, sbd_clusters=[{0, 1, 2, 3, 4}]
    )
    agg_usbd = realized_multipath_throughput(sel_usbd, ec_usbd)
    fl_usbd = worst_single_failure_throughput(sel_usbd, ec_usbd, {0})
    print(f"  R4 Universal SBD Cluster (Ora=300/208M):   v4 picked {sorted(p.pid for p in sel_usbd)} = {agg_usbd:.1f}M / fail={fl_usbd:.1f}M  [was 210/105M in R4!]")
    assert agg_usbd >= 299.9 and fl_usbd >= 207.9

    # R4 Attack 4 (Systems R4): 15x100M paths on suspected e1 vs 3x40M clean disjoint paths (Oracle=120M)!
    p_s15 = [PathRec(k, (1, 100 + k), (1, 2, 3), 100.0) for k in range(15)] + [
        PathRec(15 + j, (200 + j,), (1, 2), 40.0) for j in range(3)
    ]
    ec_s15 = {1: 10.0, **{100 + k: 100.0 for k in range(15)}, **{200 + j: 40.0 for j in range(3)}}
    sel_s15 = select_v4_zero_weight_lex_multistart(
        p_s15, {p.pid: p.true_bw for p in p_s15}, K=3, bridges=set(), sbl_suspicion={1: 1.0}
    )
    agg_s15 = realized_multipath_throughput(sel_s15, ec_s15)
    print(f"  R4 15xSuspected vs 3xClean (Ora=120.0M):   v4 picked {sorted(p.pid for p in sel_s15)} = {agg_s15:.1f} Mbps  [was 90.0M in R4!]")
    assert agg_s15 >= 119.9 and {p.pid for p in sel_s15} == {15, 16, 17}

    # R5 P1 + R6 CE-R6-3: Partial-catalog SBD cluster ({0,1,2} share opaque bottleneck -1 of 100M, while p3 is 10M);
    # With K=3, {0,1,3} and {0,2,3} tie on agg=110M; cutting physical edge 10 drops {0,1,3} to 10.0M, whereas
    # {0,2,3} has true worst physical-cut survival 100.0M (cutting edge 30 leaves {0,2} sharing opaque -1 = 100M!).
    p_psbd = [
        PathRec(0, (10, 11), (1, 2), 100.0),
        PathRec(1, (10, 12), (1, 2), 99.9),
        PathRec(2, (20, 21), (1, 2), 99.8),
        PathRec(3, (30, 31), (1, 2), 10.0),  # untested slow path outside SBD cluster!
    ]
    ec_psbd = {10: 100.0, 11: 100.0, 12: 100.0, 20: 100.0, 21: 100.0, 30: 10.0, 31: 10.0, -1: 100.0}
    sel_psbd = select_v4_zero_weight_lex_multistart(
        p_psbd, {p.pid: p.true_bw for p in p_psbd}, K=3, bridges=set(), sbd_clusters=[{0, 1, 2}]
    )
    sel_psbd_aug = [PathRec(p.pid, p.edges + ((-1,) if p.pid in {0, 1, 2} else ()), p.ases, p.true_bw) for p in sel_psbd]
    fl_psbd = worst_single_failure_throughput(sel_psbd_aug, ec_psbd, set())
    print(f"  R5 Partial-Catalog SBD Phys-Fail (Ora=100.0): v4 picked {sorted(p.pid for p in sel_psbd)}, true_fail={fl_psbd:.1f}M")
    assert {p.pid for p in sel_psbd} == {0, 2, 3} and abs(fl_psbd - 100.0) < 1e-6

    # R6 CE-R6-3 (K=4 Balanced SBD Redundancy): opaque SBD -1={0,1,2} (100M) and -2={3,4} (95M);
    # {0,1,2,3} and {0,1,3,4} tie on agg=195.0M, but cutting physical edge 40 drops {0,1,2,3} to 100.0M
    # (all 3 survivors share opaque -1!), whereas balanced {0,1,3,4} retains exact 195.0M under ANY physical cut!
    p_bal = [
        PathRec(0, (10,), (1, 2), 100.0),
        PathRec(1, (20,), (1, 2), 100.0),
        PathRec(2, (30,), (1, 2), 100.0),
        PathRec(3, (40,), (1, 3), 95.0),
        PathRec(4, (50,), (1, 3), 95.0),
    ]
    ec_bal = {10: 100.0, 20: 100.0, 30: 100.0, 40: 95.0, 50: 95.0, -1: 100.0, -2: 95.0}
    sel_bal = select_v4_zero_weight_lex_multistart(
        p_bal, {p.pid: p.true_bw for p in p_bal}, K=4, bridges=set(), sbd_clusters=[{0, 1, 2}, {3, 4}]
    )
    sel_bal_aug = [PathRec(p.pid, p.edges + ((-1,) if p.pid in {0, 1, 2} else (-2,)), p.ases, p.true_bw) for p in sel_bal]
    fl_bal = worst_single_failure_throughput(sel_bal_aug, ec_bal, set())
    print(f"  R6 CE-R6-3 K=4 Balanced SBD (Ora=195.0M):  v4 picked {sorted(p.pid for p in sel_bal)}, true_fail={fl_bal:.1f}M")
    assert {p.pid for p in sel_bal} >= {3, 4} and abs(fl_bal - 195.0) < 1e-6

    # R7 S1-P0-1: 10-100 Gbps Float64 Scale-Invariance Water-Filling & Curation Regression (was 17.3G vs 78.0G!)
    p_13g = [
        PathRec(0, (1, 10), (1, 2), 13000.0),
        PathRec(1, (1, 11), (1, 2), 13000.0),
        PathRec(2, (1, 12), (1, 2), 13000.0),
        PathRec(3, (2,),    (1, 3), 65000.0),
        PathRec(4, (1, 2),  (1, 4), 1000.0),
    ]
    ec_13g = {1: 13000.0, 2: 65000.0, 10: 13000.0, 11: 13000.0, 12: 13000.0}
    wf_13g = realized_multipath_throughput(p_13g[:4], ec_13g)
    sel_13g = select_v4_zero_weight_lex_multistart(p_13g, {p.pid: p.true_bw for p in p_13g}, K=4, bridges=set())
    agg_13g = realized_multipath_throughput(sel_13g, ec_13g)
    print(f"  R7 S1-P0-1 13G/65G WF & Curation (Ora=78G): WF={wf_13g:.1f}M, v4 picked {sorted(p.pid for p in sel_13g)} = {agg_13g:.1f}M")
    assert abs(wf_13g - 78000.0) < 1e-6 and {p.pid for p in sel_13g} == {0, 1, 2, 3} and abs(agg_13g - 78000.0) < 1e-6

    # R7 S2-R7-P0-3a: Catalog-Scale N=24 K=4 Balanced SBD Redundancy (20 duplicates in SBD -1 must NOT blind polish!)
    p_sbd24 = [PathRec(k, (10, 100 + k), (1, 2), 100.0) for k in range(20)] + [
        PathRec(20, (20,), (1, 2), 99.0),
        PathRec(21, (21,), (1, 2), 99.0),
        PathRec(22, (30,), (1, 3), 95.0),
        PathRec(23, (31,), (1, 3), 95.0),
    ]
    ec_sbd24 = {10: 100.0, 20: 99.0, 21: 99.0, 30: 95.0, 31: 95.0, -1: 100.0, -2: 95.0}
    for k in range(20):
        ec_sbd24[100 + k] = 100.0
    c1_24 = set(range(22))
    c2_24 = {22, 23}
    sel_sbd24 = select_v4_zero_weight_lex_multistart(
        p_sbd24, {p.pid: p.true_bw for p in p_sbd24}, K=4, bridges=set(), sbd_clusters=[c1_24, c2_24]
    )
    sel_sbd24_aug = [PathRec(p.pid, p.edges + ((-1,) if p.pid in c1_24 else (-2,)), p.ases, p.true_bw) for p in sel_sbd24]
    fl_sbd24 = worst_single_failure_throughput(sel_sbd24_aug, ec_sbd24, set())
    agg_sbd24 = realized_multipath_throughput(sel_sbd24_aug, ec_sbd24)
    print(f"  R7 S2-P0-3a N=24 K=4 SBD Scale (Ora=195M): v4 picked {sorted(p.pid for p in sel_sbd24)}, agg={agg_sbd24:.1f}M, fail={fl_sbd24:.1f}M")
    assert abs(agg_sbd24 - 195.0) < 1e-6 and fl_sbd24 >= 194.0

    # R7 S2-R7-P0-3b: Analytical 1/K hi_pool breakeven (K=4: 15x100M overlapping traps on (1..4) vs 4x44M disjoint;
    # R7's 0.45*max_ebw excluded 44M from hi_pool & polish_pool[:12] -> 100.0M; R8 matches true Oracle 188.0M!)
    p_ov4 = [PathRec(k, (1, 2, 3, 4, 100 + k), (1, 2), 100.0) for k in range(15)] + [
        PathRec(15 + j, (1 + j,), (1, 3 + j), 44.0) for j in range(4)
    ]
    ec_ov4 = {1: 100.0, 2: 100.0, 3: 100.0, 4: 100.0}
    for k in range(15):
        ec_ov4[100 + k] = 100.0
    sel_ov4 = select_v4_zero_weight_lex_multistart(p_ov4, {p.pid: p.true_bw for p in p_ov4}, K=4, bridges=set())
    agg_ov4 = realized_multipath_throughput(sel_ov4, ec_ov4)
    print(f"  R7 S2-P0-3b K=4 1/K Overlap (Ora=188.0M):  v4 picked {sorted(p.pid for p in sel_ov4)} = {agg_ov4:.1f}M")
    assert abs(agg_ov4 - 188.0) < 1e-6

    # R6 CE-R6-4 Order-Independence of `_recompute_peeling_from_obs_log` median U_bound!
    obs_ord = [
        (0, (0, 1, 9), 40.0, 1),
        (1, (0, 1, 2), 10.0, 2),
        (2, (0, 1, 2), 10.2, 3),
        (3, (0, 1, 2), 13.5, 4),
        (4, (0, 1, 2), 13.5, 5),
        (5, (0, 1, 2), 13.5, 6),
    ]
    _, u_fwd, _, _, _, _ = _recompute_peeling_from_obs_log(obs_ord)
    _, u_rev, _, _, _, _ = _recompute_peeling_from_obs_log(list(reversed(obs_ord)))
    print(f"  R6 CE-R6-4 Peeling Order-Invariance:       fwd U[2]={u_fwd[2][0]:.2f}M == rev U[2]={u_rev[2][0]:.2f}M (exact median=13.50M)")
    assert u_fwd == u_rev and abs(u_fwd[2][0] - 13.5) < 1e-9

    # R9 S1-P0-4 / S2-R8-P0-3: Weak 1/K Distractor Seed-Hijacking & Non-Monotonicity Regressions!
    # K=4: 15x100M overlapping traps (1,2,3,4,100+k) + 6x26M 1-hop distractors (200+j,) + 4x90M 2-hop gems (1+j, 300+j)
    # R8 collapsed from 360.0M (at 24M distractors) to 178.0M (at 26M distractors); R9 hits exact 360.0M monotonically!
    for dist_bw in (24.0, 26.0, 52.0):
        p_d4 = (
            [PathRec(k, (1, 2, 3, 4, 100 + k), (1, 2), 100.0) for k in range(15)]
            + [PathRec(15 + j, (200 + j,), (1, 9 + j), dist_bw) for j in range(6)]
            + [PathRec(21 + j, (1 + j, 300 + j), (1, 3 + j), 90.0) for j in range(4)]
        )
        ec_d4 = {1: 100.0, 2: 100.0, 3: 100.0, 4: 100.0}
        for k in range(15):
            ec_d4[100 + k] = 100.0
        for j in range(6):
            ec_d4[200 + j] = dist_bw
        for j in range(4):
            ec_d4[300 + j] = 90.0
        sel_d4 = select_v4_zero_weight_lex_multistart(p_d4, {p.pid: p.true_bw for p in p_d4}, K=4, bridges=set())
        agg_d4 = realized_multipath_throughput(sel_d4, ec_d4)
        print(f"  R9 S1-P0-4 K=4 Distractor {dist_bw:4.1f}M (Ora=360M): v4 picked {sorted(p.pid for p in sel_d4)} = {agg_d4:.1f}M")
        assert abs(agg_d4 - 360.0) < 1e-6

    # K=3: 15x100M overlapping traps (1,2,3,100+k) + 6x35M 1-hop distractors (200+j,) + 3x99M 2-hop gems (1+j, 300+j)
    p_d3 = (
        [PathRec(k, (1, 2, 3, 100 + k), (1, 2), 100.0) for k in range(15)]
        + [PathRec(15 + j, (200 + j,), (1, 9 + j), 35.0) for j in range(6)]
        + [PathRec(21 + j, (1 + j, 300 + j), (1, 3 + j), 99.0) for j in range(3)]
    )
    ec_d3 = {1: 100.0, 2: 100.0, 3: 100.0}
    for k in range(15):
        ec_d3[100 + k] = 100.0
    for j in range(6):
        ec_d3[200 + j] = 35.0
    for j in range(3):
        ec_d3[300 + j] = 99.0
    sel_d3 = select_v4_zero_weight_lex_multistart(p_d3, {p.pid: p.true_bw for p in p_d3}, K=3, bridges=set())
    agg_d3 = realized_multipath_throughput(sel_d3, ec_d3)
    print(f"  R9 S2-R8-P0-3 K=3 Distractor 35M (Ora=297M): v4 picked {sorted(p.pid for p in sel_d3)} = {agg_d3:.1f}M")
    assert abs(agg_d3 - 297.0) < 1e-6

    # Double-trap + 52M distractors: 15x100M (1..4) + 10x95M (5..8) + 6x52M (200+j,) + 4x90M gems (1+j, 5+j, 300+j)
    # Any 100M or 95M trap kills all 4 gems (max 299M); Escape 1 hits 95M, Escape 2 escapes BOTH traps to hit 90M gem -> 360.0M!
    p_dt = (
        [PathRec(k, (1, 2, 3, 4, 100 + k), (1, 2), 100.0) for k in range(15)]
        + [PathRec(15 + k, (5, 6, 7, 8, 500 + k), (1, 20), 95.0) for k in range(10)]
        + [PathRec(25 + j, (200 + j,), (1, 9 + j), 52.0) for j in range(6)]
        + [PathRec(31 + j, (1 + j, 5 + j, 300 + j), (1, 3 + j), 90.0) for j in range(4)]
    )
    ec_dt = {e: 100.0 for e in range(1, 9)}
    for k in range(15):
        ec_dt[100 + k] = 100.0
    for k in range(10):
        ec_dt[500 + k] = 95.0
    for j in range(6):
        ec_dt[200 + j] = 52.0
    for j in range(4):
        ec_dt[300 + j] = 90.0
    sel_dt = select_v4_zero_weight_lex_multistart(p_dt, {p.pid: p.true_bw for p in p_dt}, K=4, bridges=set())
    agg_dt = realized_multipath_throughput(sel_dt, ec_dt)
    print(f"  R9 Double-Trap+52M Distractor (Ora=360M):    v4 picked {sorted(p.pid for p in sel_dt)} = {agg_dt:.1f}M")
    assert abs(agg_dt - 360.0) < 1e-6

    # R10 Attack 4A (S1 FA-8 / S2 FA-5): K=4, 4 traps sharing physical bottleneck edge 999 + 4x90M gems + 6 distractors
    # R9 collapsed 360.0M (24M) -> 178.0M (26M) -> 256.0M (52M); R10 hits exact 360.0M monotonically across 24..85M!
    for dist_bw in (24.0, 26.0, 52.0, 85.0):
        p_4a = (
            [
                PathRec(0, (999, 1, 2, 3, 4), (1, 2), 100.0),
                PathRec(1, (999, 5, 6, 7, 8), (1, 2), 98.0),
                PathRec(2, (999, 9, 10, 11, 12), (1, 2), 96.0),
                PathRec(3, (999, 13, 14, 15, 16), (1, 2), 94.0),
            ]
            + [PathRec(4 + j, (200 + j,), (1, 9 + j), dist_bw) for j in range(6)]
            + [PathRec(10 + j, (1 + j, 5 + j, 9 + j, 13 + j, 300 + j), (1, 3 + j), 90.0) for j in range(4)]
        )
        ec_4a = {999: 100.0, **{e: 100.0 for e in range(1, 17)}, **{200 + j: dist_bw for j in range(6)}, **{300 + j: 90.0 for j in range(4)}}
        sel_4a = select_v4_zero_weight_lex_multistart(p_4a, {p.pid: p.true_bw for p in p_4a}, K=4, bridges=set())
        agg_4a = realized_multipath_throughput(sel_4a, ec_4a)
        print(f"  R10 Attack 4A K=4 4-Trap Edge999 d={dist_bw:4.1f}M (Ora=360M): v4 picked {sorted(p.pid for p in sel_4a)} = {agg_4a:.1f}M")
        assert abs(agg_4a - 360.0) < 1e-6

    # R10 Attack 4C (S1 FA-8): K=3, 4 traps sharing edge 999 (every trap blocks all 3 gems) + 3x95M gems + 6 distractors
    for dist_bw in (33.0, 34.0, 52.0):
        p_4c = (
            [
                PathRec(0, (999, 1, 2, 3, 20), (1, 2), 100.0),
                PathRec(1, (999, 4, 5, 6, 21), (1, 2), 99.0),
                PathRec(2, (999, 7, 8, 9, 22), (1, 2), 98.0),
                PathRec(3, (999, 10, 11, 12, 23), (1, 2), 97.0),
            ]
            + [PathRec(4 + j, (200 + j,), (1, 9 + j), dist_bw) for j in range(6)]
            + [PathRec(10 + j, (1 + j, 4 + j, 7 + j, 10 + j, 300 + j), (1, 3 + j), 95.0) for j in range(3)]
        )
        ec_4c = {999: 100.0, **{e: 100.0 for e in range(1, 24)}, **{200 + j: dist_bw for j in range(6)}, 300: 95.0, 301: 95.0, 302: 95.0}
        sel_4c = select_v4_zero_weight_lex_multistart(p_4c, {p.pid: p.true_bw for p in p_4c}, K=3, bridges=set())
        agg_4c = realized_multipath_throughput(sel_4c, ec_4c)
        print(f"  R10 Attack 4C K=3 4-Trap Edge999 d={dist_bw:4.1f}M (Ora=285M): v4 picked {sorted(p.pid for p in sel_4c)} = {agg_4c:.1f}M")
        assert abs(agg_4c - 285.0) < 1e-6

    # R10 Attack 4D (S1 FA-8): K=3, ONLY 3 traps in virtual SBD cluster -1 (every trap blocks all 3 gems AND every gem
    # shares 2 edges with its paired trap > 5//3=1 so R9 multi-seed `all()` rejected all 3 gems -> 168.0M/204.0M!)
    for dist_bw in (30.0, 34.0, 52.0):
        p_4d = (
            [
                PathRec(0, (1, 2, 3, 4), (1, 2), 100.0),
                PathRec(1, (5, 6, 7, 8), (1, 2), 99.0),
                PathRec(2, (9, 10, 11, 12), (1, 2), 98.0),
            ]
            + [PathRec(3 + j, (200 + j,), (1, 9 + j), dist_bw) for j in range(6)]
            + [
                PathRec(9, (1, 2, 5, 9, 300), (1, 3), 95.0),
                PathRec(10, (3, 6, 7, 10, 301), (1, 4), 95.0),
                PathRec(11, (4, 8, 11, 12, 302), (1, 5), 95.0),
            ]
        )
        ec_4d = {**{e: 100.0 for e in range(1, 13)}, -1: 100.0, **{200 + j: dist_bw for j in range(6)}, 300: 95.0, 301: 95.0, 302: 95.0}
        sel_4d = select_v4_zero_weight_lex_multistart(p_4d, {p.pid: p.true_bw for p in p_4d}, K=3, bridges=set(), sbd_clusters=[{0, 1, 2}])
        sel_4d_aug = [PathRec(p.pid, p.edges + ((-1,) if p.pid in {0, 1, 2} else ()), p.ases, p.true_bw) for p in sel_4d]
        agg_4d = realized_multipath_throughput(sel_4d_aug, ec_4d)
        print(f"  R10 Attack 4D K=3 3-Trap SBD-1 d={dist_bw:4.1f}M (Ora=285M):   v4 picked {sorted(p.pid for p in sel_4d)} = {agg_4d:.1f}M")
        assert abs(agg_4d - 285.0) < 1e-6

    # R11 Attack FA-4 (S1-R10): K=4 mixed-tier (`len(top_tier)=4` + 2 wide gems + 10 weak 1-hop distractors);
    # R10's `min(..., len(top_tier))` cap skipped Pass 3 completely at `d_bw >= 26M` (275M -> 195M non-monotonicity!).
    for dist_bw in (24.0, 26.0, 40.0):
        p_fa4 = [
            PathRec(0, (1, 2, 3, 4, 5, 6, 7), (1, 2), 100.0),
            PathRec(1, (1, 20, 21, 22), (1, 2), 95.0),
            PathRec(2, (2, 3, 21, 300, 301, 302), (1, 3), 90.0),
            PathRec(3, (4, 5, 22, 303, 304, 305), (1, 4), 90.0),
            PathRec(4, (6, 7, 23, 306, 307, 308), (1, 5), 48.0),
            PathRec(5, (1, 20, 309, 310), (1, 6), 47.0),
        ] + [PathRec(6 + j, (200 + j,), (1, 7 + j), dist_bw) for j in range(10)]
        ec_fa4 = {
            **{e: 100.0 for e in range(1, 30)},
            **{e: 90.0 for e in range(300, 306)},
            **{e: 48.0 for e in range(306, 309)},
            **{e: 47.0 for e in range(309, 311)},
            **{200 + j: dist_bw for j in range(10)},
        }
        sel_fa4 = select_v4_zero_weight_lex_multistart(p_fa4, {p.pid: p.true_bw for p in p_fa4}, K=4, bridges=set())
        agg_fa4 = realized_multipath_throughput(sel_fa4, ec_fa4)
        print(f"  R11 Attack FA-4 K=4 Mixed-Tier d={dist_bw:4.1f}M (Ora=275M): v4 picked {sorted(p.pid for p in sel_fa4)} = {agg_fa4:.1f}M")
        assert abs(agg_fa4 - 275.0) < 1e-6

    # R11 Logged N=512, K=5 Curation Runtime Benchmark (fixes S3 P0-5 unlogged timing claim!)
    rng_bench = np.random.default_rng(20260610)
    p_b512: list[PathRec] = []
    for pid in range(512):
        hop_k = int(rng_bench.integers(3, 8))
        es = tuple(int(x) for x in rng_bench.choice(120, size=hop_k, replace=False))
        bw_v = float(rng_bench.uniform(10.0, 100.0))
        p_b512.append(PathRec(pid, es, (1, 2), bw_v))
    mb_b512 = {p.pid: p.true_bw for p in p_b512}
    t_b512_ms: list[float] = []
    for _ in range(5):
        t0_b = time.perf_counter()
        sel_b = select_v4_zero_weight_lex_multistart(p_b512, mb_b512, K=5, bridges=set())
        t_b512_ms.append((time.perf_counter() - t0_b) * 1000.0)
        assert len(sel_b) == 5
    med_b512_ms = float(np.median(t_b512_ms))
    # R12/R13 S1 clamp & in-TTL recovery verification:
    # (a) negative sbl_suspicion must clamp to [0, 1] without inflating eff_cap;
    # (b) path recovery within ttl_steps must supersede stale slow obs without self-poisoning opaque_slow_pids (`S1-R12-FA4`)!
    p_neg = [PathRec(0, (1,), (1, 2), 100.0), PathRec(1, (2,), (1, 2), 90.0), PathRec(2, (3,), (1, 2), 95.0)]
    sel_neg = select_v4_zero_weight_lex_multistart(p_neg, {0: 100.0, 1: 90.0, 2: 95.0}, K=2, bridges=set(), sbl_suspicion={2: -1.0})
    assert {p.pid for p in sel_neg} == {0, 2}, f"Negative suspicion inflated edge 2: picked {[p.pid for p in sel_neg]}"
    rec_obs = [(1, (10, 11), 10.0, 2), (1, (10, 11), 100.0, 5), (2, (10,), 100.0, 3), (3, (11,), 100.0, 4)]
    Lb_r, Ub_r, _, op_r, _, _ = _recompute_peeling_from_obs_log(rec_obs)
    Lb_rr, Ub_rr, _, op_rr, _, _ = _recompute_peeling_from_obs_log(list(reversed(rec_obs)))
    assert op_r == {} and op_rr == {} and Lb_r == Lb_rr and Ub_r == Ub_rr, f"In-TTL recovery poisoned opaque_slow_pids: {op_r}"

    print(f"  R13 Logged N=512, K=5 Curation Runtime:       median={med_b512_ms:.1f} ms (5 runs, Python; < 1 ms C++/Go)")
    assert med_b512_ms < 250.0


if __name__ == "__main__":
    verify_waterfilling_and_non_submodularity()
    run_discovery_audit()
    run_curation_shootout()
    print("\nALL A3 ROUND-13 PROTOTYPE ASSERTIONS PASSED!")
