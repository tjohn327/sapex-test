# sapex2_algorithm.py
"""
SAPEX-2: Principled Three-Timescale SCION-Native Path Selection & Traffic Splitting.

Replaces the ad-hoc, bug-prone heuristics of legacy SAPEX with a mathematically
grounded, decentralized per-host architecture built natively on SCION primitives:

  1. Slow Control Plane — Submodular Interface-Disjoint Active-Set Curation:
     Operates on exact SCION directed inter-AS interface edges E(p) (excluding
     opaque intra-AS router hops) to curate a working set A of size K with a
     provable (1 - 1/e) interface-coverage approximation guarantee.

  2. Fast Data Plane — Clipped/Dampened Multiplicative Weights (Mirror Descent)
     + Adaptive Exploration Floor:
     Maintains continuous path weights x(t) in Delta(A) driven by dimensionless,
     scale-invariant normalized path costs (base RTT stretch, queuing delay,
     windowed loss, optional ECN, shared-bottleneck penalty, and optional Tier-2
     intra-AS oracle egress cost). Guarantees Pareto efficiency at low load and
     smooth, non-oscillatory convergence toward Wardrop equilibrium under load.

  3. Interface-Level UMCC Shared-Bottleneck Detection (SBD):
     Detects concurrent congestion across active subflows and intersects exact
     SCION inter-AS interface tuples E(p), suppressing redundant subflows over
     any detected shared bottleneck to preserve single-flow bottleneck fairness.

  4. Event Plane — Interface-Indexed SCMP Failure Invalidation:
     Marks failed inter-AS interfaces with exponential-backoff cooldowns and
     instantly renormalizes traffic onto pre-warmed disjoint backup paths in A.

All four pillars have independent boolean ablation flags for controlled studies.
"""

import math
import random
from path_selection import PathSelectionAlgorithm


class _Sapex2PathMetric:
    """Per-host, per-path EWMA telemetry with persistent min-RTT baseline and decay."""

    def __init__(self, base_rtt_ms):
        self.base_rtt_ms = max(float(base_rtt_ms), 1.0)
        self.ewma_rtt_ms = self.base_rtt_ms
        self.ewma_loss = 0.0
        self.ewma_ecn = 0.0
        self.last_update_ms = None
        self.samples_total = 0
        self.samples_since_epoch = 0
        # Non-destructive congestion-event timestamps for correlated UMCC SBD
        self.last_loss_ms = -1e9
        self.last_q_cong_ms = -1e9
        self.last_ecn_ms = -1e9
        self.last_cong_ms = -1e9

    def update(self, now_ms, latency_ms, is_loss, ecn_marked=False,
               alpha_rtt=0.2, alpha_loss=0.08, alpha_ecn=0.10):
        self.last_update_ms = now_ms
        self.samples_total += 1
        self.samples_since_epoch += 1

        if is_loss:
            self.ewma_loss = (1.0 - alpha_loss) * self.ewma_loss + alpha_loss * 1.0
            self.last_loss_ms = now_ms
            self.last_cong_ms = now_ms
        else:
            self.ewma_loss = (1.0 - alpha_loss) * self.ewma_loss
            val = max(float(latency_ms), 1.0)
            if self.samples_total == 1:
                self.ewma_rtt_ms = val
            else:
                self.ewma_rtt_ms = (1.0 - alpha_rtt) * self.ewma_rtt_ms + alpha_rtt * val
            # Track true propagation floor (like BBR RTprop)
            if val < self.base_rtt_ms:
                self.base_rtt_ms = val
            if (val - self.base_rtt_ms) > 0.25 * self.base_rtt_ms:
                self.last_q_cong_ms = now_ms
                self.last_cong_ms = now_ms
            ecn_val = 1.0 if ecn_marked else 0.0
            self.ewma_ecn = (1.0 - alpha_ecn) * self.ewma_ecn + alpha_ecn * ecn_val
            if ecn_marked:
                self.last_ecn_ms = now_ms
                self.last_cong_ms = now_ms

    def decayed_state(self, now_ms, decay_ms=8000.0):
        """Return (rtt_ms, queue_delay_ms, loss_rate, ecn_rate) relaxed toward base if stale."""
        if self.last_update_ms is None:
            return self.base_rtt_ms, 0.0, 0.0, 0.0
        age_ms = max(0.0, now_ms - self.last_update_ms)
        if decay_ms > 0 and age_ms > 0:
            decay = math.exp(-age_ms / decay_ms)
            rtt = self.base_rtt_ms + decay * max(0.0, self.ewma_rtt_ms - self.base_rtt_ms)
            loss = decay * self.ewma_loss
            ecn = decay * self.ewma_ecn
        else:
            rtt = self.ewma_rtt_ms
            loss = self.ewma_loss
            ecn = self.ewma_ecn
        q_delay = max(0.0, rtt - self.base_rtt_ms)
        return rtt, q_delay, loss, ecn


class _Sapex2HostState:
    """Per-end-host decentralized state (analogous to local sciond telemetry cache)."""

    def __init__(self):
        self.metrics = {}            # path_tuple -> _Sapex2PathMetric
        self.sbl_interfaces = {}     # (r_out, r_in) -> expiry_ms
        self.sbl_confirm = {}        # (r_out, r_in) -> (hit_count, last_hit_ms)
        self.sbl_ever_detected = set()  # cumulative set of interfaces flagged during transfer
        self.flow_states = {}        # flow_key -> _Sapex2FlowState


class _Sapex2FlowState:
    """Per-flow working set and continuous weight vector in Delta(A)."""

    def __init__(self):
        self.active_set = []         # list[path_tuple]
        self.weights = {}            # path_tuple -> float (sum = 1.0)
        self.last_curation_ms = -1e9
        self.sticky_path = None      # used only in single_path_mode


class Sapex2Algorithm(PathSelectionAlgorithm):
    """
    Principled SCION-native adaptive path selection and traffic-splitting algorithm.
    """

    def __init__(
        self,
        topology,
        use_beaconing=True,
        # Working-set & timescale parameters
        active_set_size_k=3,
        t_round_ms=500,
        curation_interval_ms=5000.0,
        cooldown_ms=5000.0,
        # Dimensionless cost & MW parameters
        eta=0.8,
        step_alpha=0.35,
        max_exp_step=4.0,
        epsilon_probe=0.003,
        lambda_div=1.0,
        w_ov=3.0,
        w_delay=1.0,
        w_queue=2.5,
        w_loss=1.0,
        loss_ref=0.01,
        w_ecn=1.0,
        ecn_ref=0.05,
        w_sb=2.0,
        w_oracle=1.0,
        decay_ms=8000.0,
        sbl_ttl_ms=10000.0,
        sbl_corr_window_ms=150.0,
        sbl_confirm_epochs=2,
        # Clean boolean ablation switches (R14 one-factor-at-a-time)
        enable_submodular_curation=True,
        enable_dampened_mw=True,
        enable_umcc_sbd=True,
        enable_bridge_exclusion=True,
        enable_scmp_interface_invalidation=True,
        enable_intra_as_oracle=False,
        uniform_mp_mode=False,
        single_path_mode=False,
        hysteresis_delta=0.25,
        max_mig_prob=0.35,
    ):
        super().__init__(topology)
        self.use_beaconing = use_beaconing
        self.discover_paths(use_graph_traversal=not use_beaconing)

        self.K = int(active_set_size_k)
        self.T_round = t_round_ms
        self.curation_interval_ms = float(curation_interval_ms)
        self.cooldown_duration = float(cooldown_ms)

        self.eta = float(eta)
        self.step_alpha = float(step_alpha)
        self.max_exp_step = float(max_exp_step)
        self.epsilon_probe = float(epsilon_probe)
        self.lambda_div = float(lambda_div)
        self.w_ov = float(w_ov)
        self.w_delay = float(w_delay)
        self.w_queue = float(w_queue)
        self.w_loss = float(w_loss)
        self.loss_ref = float(loss_ref)
        self.w_ecn = float(w_ecn)
        self.ecn_ref = float(ecn_ref)
        self.w_sb = float(w_sb)
        self.w_oracle = float(w_oracle)
        self.decay_ms = float(decay_ms)
        self.sbl_ttl_ms = float(sbl_ttl_ms)
        self.sbl_corr_window_ms = float(sbl_corr_window_ms)
        self.sbl_confirm_epochs = int(sbl_confirm_epochs)

        # Ablation switches
        self.enable_submodular_curation = enable_submodular_curation
        self.enable_dampened_mw = enable_dampened_mw
        self.enable_umcc_sbd = enable_umcc_sbd
        self.enable_bridge_exclusion = enable_bridge_exclusion
        self.enable_scmp_interface_invalidation = enable_scmp_interface_invalidation
        self.enable_intra_as_oracle = enable_intra_as_oracle
        self.uniform_mp_mode = uniform_mp_mode
        self.single_path_mode = single_path_mode
        self.hysteresis_delta = float(hysteresis_delta)
        self.max_mig_prob = float(max_mig_prob)

        # Transport hooks read by Application
        self.cc_mode = "aimd"
        self.epoch_desync_fraction = 0.20
        self.probe_weight_cap_threshold = max(0.015, 2.5 * self.epsilon_probe)
        self.delay = 0.0
        self._last_suppressed_paths = {}  # flow_key -> set[path_tuple] (UMCC-suppressed)

        # Decentralized per-host states + interface failure cooldown tracker
        self._host_states = {}        # host_id -> _Sapex2HostState
        self._interface_cooldown = {} # frozenset({a, b}) -> (until_ms, fail_count, last_down_ms)
        self._as_oracle_costs = {}    # optional Tier-2 intra-AS egress preference: (as_id, (r_out, r_in)) -> float
        self.record_weight_history = False
        self.weight_history = []      # optional [(now_ms, flow_key, {path_tuple: weight})]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _now_ms(self):
        if self.env is not None:
            return self.env.now
        if self.topology is not None and getattr(self.topology, "env", None) is not None:
            return self.topology.env.now
        return 0.0

    def _host_state(self, host_id):
        if host_id not in self._host_states:
            self._host_states[host_id] = _Sapex2HostState()
        return self._host_states[host_id]

    def _flow_state(self, host_state, flow_key):
        if flow_key not in host_state.flow_states:
            host_state.flow_states[flow_key] = _Sapex2FlowState()
        return host_state.flow_states[flow_key]

    def _metric(self, host_state, path_tuple):
        if path_tuple not in host_state.metrics:
            base = self.topology_path_latency(list(path_tuple))
            host_state.metrics[path_tuple] = _Sapex2PathMetric(base)
        return host_state.metrics[path_tuple]

    def set_intra_as_oracle_cost(self, source_as, inter_as_link, penalty):
        """Optional Tier-2 AS-local Path Oracle egress preference weight."""
        self._as_oracle_costs[(source_as, tuple(inter_as_link))] = float(penalty)

    # ------------------------------------------------------------------
    # Event Plane: SCMP Interface-Indexed Failure Invalidation
    # ------------------------------------------------------------------

    def set_link_state(self, a, b, up):
        if not self.enable_scmp_interface_invalidation:
            return
        super().set_link_state(a, b, up)
        key = frozenset((a, b))
        now = self._now_ms()
        if not up:
            _, prev_count, last_down_ms = self._interface_cooldown.get(key, (0.0, 0, -1e9))
            # Retain flap count if the link flapped again within 60 s; reset after sustained stability.
            count = (prev_count + 1) if (now - last_down_ms) <= 60000.0 else 1
            backoff = min(self.cooldown_duration * (2 ** (count - 1)), 60000.0)
            self._interface_cooldown[key] = (now + backoff, count, now)
            # Immediately zero affected weights across all active flows on all hosts
            for h_state in self._host_states.values():
                for f_state in h_state.flow_states.values():
                    affected = [
                        p for p in list(f_state.weights.keys())
                        if any(frozenset(pair) == key for pair in zip(p, p[1:]))
                    ]
                    if affected:
                        for p in affected:
                            f_state.weights.pop(p, None)
                            if p in f_state.active_set:
                                f_state.active_set.remove(p)
                        # Immediately promote surviving pre-warmed disjoint backups
                        # above the probe-only floor so failover has zero warmup lag.
                        if f_state.weights:
                            n_surv = len(f_state.weights)
                            failover_floor = 0.20 / n_surv
                            for p in list(f_state.weights.keys()):
                                f_state.weights[p] = max(f_state.weights[p], failover_floor)
                            self._renormalize(f_state.weights)
        else:
            # Link recovered: an isolated single cut (prev_count <= 1) recovers immediately,
            # whereas repeated down->up->down flaps within 60 s (prev_count >= 2) enforce
            # an exponential post-recovery hold-down (10 s -> 20 s -> 40 s -> 60 s) so
            # flapping interfaces cannot immediately reclaim traffic.
            if key in self._interface_cooldown:
                prev_until, prev_count, last_down_ms = self._interface_cooldown[key]
                if prev_count >= 2:
                    hold_backoff = min(self.cooldown_duration * (2 ** (prev_count - 1)), 60000.0)
                    hold_until = max(prev_until, now + hold_backoff)
                    self._interface_cooldown[key] = (hold_until, prev_count, last_down_ms)
                else:
                    self._interface_cooldown[key] = (0.0, prev_count, last_down_ms)

    def _is_interface_in_cooldown(self, router_path, now_ms):
        if not self.enable_scmp_interface_invalidation or not self._interface_cooldown:
            return False
        for a, b in zip(router_path, router_path[1:]):
            entry = self._interface_cooldown.get(frozenset((a, b)))
            if entry is not None and now_ms < entry[0]:
                return True
        return False

    # ------------------------------------------------------------------
    # Data-Plane Telemetry Feedback
    # ------------------------------------------------------------------

    def update_path_feedback(
        self, router_path, latency_sample, is_loss, packet_size=1500, host=None, ecn_marked=False
    ):
        if not router_path:
            return
        host_id = host if host is not None else self.extract_as_from_router_id(router_path[0])
        h_state = self._host_state(host_id)
        p_tuple = tuple(router_path)
        metric = self._metric(h_state, p_tuple)
        metric.update(self._now_ms(), latency_sample, is_loss, ecn_marked=ecn_marked)

    # ------------------------------------------------------------------
    # Dimensionless Cost & Interface-Level UMCC SBD
    # ------------------------------------------------------------------

    def _active_sbl(self, host_state, now_ms):
        """Return currently valid (non-expired) shared-bottleneck inter-AS links."""
        expired = [k for k, exp in host_state.sbl_interfaces.items() if now_ms >= exp]
        for k in expired:
            del host_state.sbl_interfaces[k]
        return set(host_state.sbl_interfaces.keys())

    def _run_umcc_sbd(self, host_state, active_paths, all_avail_paths, now_ms):
        """
        Interface-level UMCC Shared-Bottleneck Detection over exact SCION directed
        inter-AS interface edges E(p) with temporal correlation and multi-epoch confirmation.

        Flags an inter-AS interface edge e only when:
          1. Two active paths traversing e experience temporally correlated congestion
             within sbl_corr_window_ms (150 ms) inside the current fast epoch,
          2. No uncongested active path traverses e,
          3. e is not in the unavoidable access-bridge set E_bridge (when enabled), and
          4. Correlated congestion persists for sbl_confirm_epochs (default 2) distinct epochs,
             eliminating random coincidences on high-capacity dual-homed access uplinks while
             retaining ~100% recall on persistent shared bottlenecks.
        """
        if not self.enable_umcc_sbd or len(active_paths) < 2:
            return self._active_sbl(host_state, now_ms)

        fresh_window = max(2.0 * self.T_round, 1500.0)
        cong_window = max(float(self.T_round), 500.0)
        congested = []     # list of (p_tuple, cong_time_ms)
        uncongested = []

        for p_tuple in active_paths:
            m = self._metric(host_state, p_tuple)
            if m.last_update_ms is None or (now_ms - m.last_update_ms) > fresh_window:
                continue
            recent_event = (now_ms - m.last_cong_ms) <= cong_window
            if recent_event:
                congested.append((p_tuple, m.last_cong_ms))
            else:
                uncongested.append(p_tuple)

        if len(congested) >= 2:
            # Pairwise intersection strictly across temporally correlated congested pairs
            edge_map = {p: set(self.get_inter_as_links(list(p))) for p, _ in congested}
            common = set()
            for i in range(len(congested)):
                pi, ti = congested[i]
                for j in range(i + 1, len(congested)):
                    pj, tj = congested[j]
                    if abs(ti - tj) <= self.sbl_corr_window_ms:
                        common |= (edge_map[pi] & edge_map[pj])

            for p_tuple in uncongested:
                common -= set(self.get_inter_as_links(list(p_tuple)))
            # Subtract unavoidable bridges shared by EVERY available path.
            if self.enable_bridge_exclusion and all_avail_paths and len(all_avail_paths) >= 2:
                bridges = set(self.get_inter_as_links(list(all_avail_paths[0])))
                for p in all_avail_paths[1:]:
                    bridges &= set(self.get_inter_as_links(list(p)))
                common -= bridges

            # Multi-epoch persistence confirmation prevents one-off false flags on access uplinks
            min_sep = 0.5 * float(self.T_round)
            confirm_ttl = 4.0 * float(self.T_round)
            for link_edge in common:
                prev_cnt, prev_t = host_state.sbl_confirm.get(link_edge, (0, -1e9))
                if (now_ms - prev_t) < min_sep:
                    # Same epoch (e.g., another flow on same host); don't double-count
                    cnt = prev_cnt
                elif (now_ms - prev_t) <= confirm_ttl:
                    cnt = prev_cnt + 1
                    host_state.sbl_confirm[link_edge] = (cnt, now_ms)
                else:
                    cnt = 1
                    host_state.sbl_confirm[link_edge] = (cnt, now_ms)

                if cnt >= self.sbl_confirm_epochs:
                    host_state.sbl_interfaces[link_edge] = now_ms + self.sbl_ttl_ms
                    host_state.sbl_ever_detected.add(link_edge)

        return self._active_sbl(host_state, now_ms)

    def _normalized_cost(self, host_state, path_tuple, min_base_rtt, sbl_set, source_as, now_ms):
        """Compute dimensionless, scale-invariant path cost c(p, t) >= 0."""
        m = self._metric(host_state, path_tuple)
        rtt, q_delay, loss, ecn = m.decayed_state(now_ms, self.decay_ms)

        rtt_stretch = max(0.0, (rtt - min_base_rtt) / min_base_rtt)
        q_stretch = q_delay / min_base_rtt
        loss_term = min(loss / self.loss_ref, 15.0)
        ecn_term = min(ecn / self.ecn_ref, 10.0)

        ep = set(self.get_inter_as_links(list(path_tuple)))
        sb_term = (len(ep & sbl_set) / len(ep)) if (ep and sbl_set) else 0.0

        ora_term = 0.0
        if self.enable_intra_as_oracle and self._as_oracle_costs:
            for edge in ep:
                ora_term += self._as_oracle_costs.get((source_as, edge), 0.0)

        return (
            self.w_delay * rtt_stretch
            + self.w_queue * q_stretch
            + self.w_loss * loss_term
            + self.w_ecn * ecn_term
            + self.w_sb * sb_term
            + self.w_oracle * ora_term
        )

    # ------------------------------------------------------------------
    # Slow Plane: Submodular Interface-Disjoint Active-Set Curation
    # ------------------------------------------------------------------

    def _curate_active_set(self, host_state, candidates, min_base_rtt, sbl_set, source_as, now_ms):
        r"""
        Select up to K paths: anchor p_1 = argmin c(p, t), followed by greedy maximization
        of the exact normalized, monotone submodular residual backup objective F'(B):
            F'(B) = sum_{p in B} q(p) + lambda_div * |union_{p in B} E_res(p)| / ell_max,
        where:
            E_res(p) = (E(p) \ E(p_1)) \ (E_bridge union S(t)),
            q(p)     = 1 / (1 + rho_0(p) + w_ov * ov(p, p_1) + w_sb * sb(p)) > 0,
            ell_max  = max(1, max_{p in P} |E(p) \ E_bridge|).
        Guarantees exact (1 - 1/e) residual backup coverage (Nemhauser et al., 1978).
        """
        cand_tuples = [tuple(p) for p in candidates]
        if len(cand_tuples) <= self.K:
            return sorted(
                cand_tuples,
                key=lambda p: self._normalized_cost(host_state, p, min_base_rtt, sbl_set, source_as, now_ms),
            )

        if not self.enable_submodular_curation:
            # Ablation: naive top-K by static propagation latency
            return sorted(cand_tuples, key=lambda p: self._metric(host_state, p).base_rtt_ms)[: self.K]

        # Precompute inter-AS edge sets, unavoidable bridge set E_bridge, and fixed ell_max
        edge_map = {p: set(self.get_inter_as_links(list(p))) for p in cand_tuples}
        if self.enable_bridge_exclusion and len(cand_tuples) >= 2:
            bridges = set(edge_map[cand_tuples[0]])
            for p in cand_tuples[1:]:
                bridges &= edge_map[p]
        else:
            bridges = set()

        ell_max = max(1, max(len(edge_map[p] - bridges) for p in cand_tuples))

        # Step 1: Anchor with lowest current-cost path p_1
        first = min(
            cand_tuples,
            key=lambda p: self._normalized_cost(host_state, p, min_base_rtt, sbl_set, source_as, now_ms),
        )
        selected = [first]
        e_p1 = edge_map[first]
        excluded = e_p1 | bridges | sbl_set
        covered_res = set()
        remaining = [p for p in cand_tuples if p != first]

        # Precompute strictly positive modular quality q(p) and residual edge set E_res(p)
        q_val = {}
        e_res = {}
        for p in remaining:
            m = self._metric(host_state, p)
            rho0 = max(0.0, (m.base_rtt_ms - min_base_rtt) / min_base_rtt)
            ep = edge_map[p]
            ep_nb = ep - bridges
            ov = (len(ep_nb & e_p1) / max(len(ep_nb), 1)) if ep_nb else 0.0
            sb_frac = (len(ep & sbl_set) / max(len(ep), 1)) if (ep and sbl_set) else 0.0
            q_val[p] = 1.0 / (1.0 + rho0 + self.w_ov * ov + self.w_sb * sb_frac)
            e_res[p] = ep - excluded

        # Step 2: Greedy maximization of monotone submodular F'(B) for |B| <= K - 1
        while len(selected) < self.K and remaining:
            best_p = None
            best_gain = -1e18
            for p in remaining:
                marginal_cov = len(e_res[p] - covered_res) / ell_max
                gain = q_val[p] + self.lambda_div * marginal_cov
                if gain > best_gain:
                    best_gain = gain
                    best_p = p
            selected.append(best_p)
            covered_res |= e_res[best_p]
            remaining.remove(best_p)

        return selected

    @staticmethod
    def _renormalize(weights):
        total = sum(w for w in weights.values() if w > 0)
        if total > 0:
            for k in list(weights.keys()):
                weights[k] = max(0.0, weights[k]) / total

    def _init_boltzmann_weights(self, host_state, active_set, min_base_rtt, beta0=8.0):
        """Pareto-efficient cost-aware initial weights (avoiding initial slow-detour tax)."""
        if len(active_set) == 1:
            return {active_set[0]: 1.0}
        raw = {}
        for p in active_set:
            base = self._metric(host_state, p).base_rtt_ms
            stretch = max(0.0, (base - min_base_rtt) / min_base_rtt)
            raw[p] = math.exp(-min(beta0 * stretch, 12.0))
        self._renormalize(raw)
        eps_total = min(0.5, len(active_set) * self.epsilon_probe)
        return {p: (1.0 - eps_total) * w + self.epsilon_probe for p, w in raw.items()}

    # ------------------------------------------------------------------
    # Public Selection APIs (Multipath Weighted & Single-Path Compatible)
    # ------------------------------------------------------------------

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        """
        Return normalized path weight vector {tuple(path): weight} for multipath scheduling.
        """
        raw_paths = self.path_store.get((source_as, destination_as), [])
        if not raw_paths:
            return {}

        now = self._now_ms()
        avail = [p for p in raw_paths if self.is_path_available(p)]
        if not avail:
            return {}

        # Respect SCMP interface cooldowns unless doing so would disconnect the flow.
        non_cd = [p for p in avail if not self._is_interface_in_cooldown(p, now)]
        candidates = non_cd if non_cd else avail

        host_id = (
            app_instance.source.node_id
            if (app_instance is not None and getattr(app_instance, "source", None) is not None)
            else source_as
        )
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )

        h_state = self._host_state(host_id)
        f_state = self._flow_state(h_state, flow_key)

        min_base_rtt = min(self._metric(h_state, tuple(p)).base_rtt_ms for p in candidates)
        sbl_set = self._run_umcc_sbd(h_state, f_state.active_set, candidates, now)

        # Slow-plane curation: on init, after path loss, or every curation_interval_ms
        avail_set = {tuple(p) for p in candidates}
        need_curation = (
            not f_state.active_set
            or any(p not in avail_set for p in f_state.active_set)
            or (now - f_state.last_curation_ms) >= self.curation_interval_ms
        )
        if need_curation:
            new_active = self._curate_active_set(h_state, candidates, min_base_rtt, sbl_set, source_as, now)
            if not f_state.weights:
                f_state.weights = self._init_boltzmann_weights(h_state, new_active, min_base_rtt)
            else:
                # Preserve existing weights for surviving paths; seed newcomers cleanly
                new_weights = {}
                for p in new_active:
                    if p in f_state.weights:
                        new_weights[p] = f_state.weights[p]
                    else:
                        new_weights[p] = max(self.epsilon_probe, 1.0 / max(len(new_active), 1) * 0.25)
                self._renormalize(new_weights)
                f_state.weights = new_weights
            f_state.active_set = new_active
            f_state.last_curation_ms = now

        # Fast-plane cost computation over active set A
        costs = {
            p: self._normalized_cost(h_state, p, min_base_rtt, sbl_set, source_as, now)
            for p in f_state.active_set
        }
        min_c = min(costs.values())

        if self.uniform_mp_mode:
            # Ablation: static uniform 1/K weights across active set (no MW adaptation)
            w_eq = 1.0 / len(f_state.active_set)
            weights = {p: w_eq for p in f_state.active_set}
        elif self.enable_dampened_mw:
            # Simplex-damped Multiplicative Weights (Inertial Mirror Descent):
            # 1) Exponentiated gradient proposal y_p \propto x_p * exp(-min(eta * excess_c, delta))
            # 2) Convex simplex damping: \tilde{x}(t+1) = (1 - alpha) x(t) + alpha y
            # 3) Tiny exploration floor keeps backup paths warm & measured.
            # Guarantees ||x(t+1) - x(t)||_TV <= alpha * tanh(delta/4) + K * eps
            # and expands the delayed-feedback stability margin by 1/alpha without
            # corner-escape lag.
            prev_w = {
                p: f_state.weights.get(p, 1.0 / len(f_state.active_set))
                for p in f_state.active_set
            }
            self._renormalize(prev_w)
            proposal = {}
            for p in f_state.active_set:
                excess_c = max(0.0, costs[p] - min_c)
                step = min(self.eta * excess_c, self.max_exp_step)
                proposal[p] = prev_w[p] * math.exp(-step)
            self._renormalize(proposal)

            alpha = max(0.05, min(1.0, self.step_alpha))
            damped = {
                p: (1.0 - alpha) * prev_w[p] + alpha * proposal[p]
                for p in f_state.active_set
            }
            self._renormalize(damped)

            eps_total = min(0.5, len(f_state.active_set) * self.epsilon_probe)
            weights = {p: (1.0 - eps_total) * w + self.epsilon_probe for p, w in damped.items()}
        else:
            # Ablation: undampened greedy selection (eta -> infinity)
            best_p = min(f_state.active_set, key=lambda p: costs[p])
            weights = {p: (1.0 if p == best_p else 0.0) for p in f_state.active_set}

        # UMCC shared-bottleneck suppression: at most one full-rate path per SBL edge
        suppressed = set()
        if self.enable_umcc_sbd and sbl_set and len(weights) > 1:
            for sb_edge in sbl_set:
                sharing = [
                    p for p, w in weights.items()
                    if w > self.epsilon_probe * 1.5 and sb_edge in self.get_inter_as_links(list(p))
                ]
                if len(sharing) > 1:
                    keeper = min(sharing, key=lambda p: costs[p])
                    for p in sharing:
                        if p != keeper:
                            weights[p] = self.epsilon_probe
                            suppressed.add(p)
            self._renormalize(weights)

        self._last_suppressed_paths[flow_key] = suppressed
        f_state.weights = weights
        if self.record_weight_history:
            self.weight_history.append((now, flow_key, dict(weights)))
        return dict(weights)

    def should_cap_subflow(self, path_tuple, weight, app_instance=None):
        """
        Decide whether a closed-loop CC subflow should be capped to probe-only cwnd.
        1. Always cap UMCC-suppressed redundant paths sharing a detected bottleneck.
        2. Otherwise cap high-RTT overflow paths (weight <= probe threshold) ONLY while
           all uncapped peer subflows remain strictly uncongested (no loss backoff AND
           queuing delay < 5% of base one-way delay). The moment early queuing or congestion
           appears on any faster peer, unlock disjoint overflow subflows immediately.
        """
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
        )
        suppressed = self._last_suppressed_paths.get(flow_key, set())
        if path_tuple in suppressed:
            return True
        if self.uniform_mp_mode:
            return False
        if weight > self.probe_weight_cap_threshold:
            return False
        if app_instance is not None and getattr(app_instance, "_subflows", None):
            host_id = (
                app_instance.source.node_id
                if getattr(app_instance, "source", None) is not None
                else None
            )
            h_state = self._host_states.get(host_id) if host_id is not None else None
            now = self._now_ms()
            uncapped_peers = [
                (p, app_instance._subflows[p])
                for p, pw in getattr(app_instance, "active_weights", {}).items()
                if p in app_instance._subflows
                and p != path_tuple
                and p not in suppressed
                and pw > self.probe_weight_cap_threshold
            ]
            if not uncapped_peers:
                return False
            for p_peer, sf in uncapped_peers:
                if sf.ssthresh < sf.max_cwnd:
                    return False
                if h_state is not None and p_peer in h_state.metrics:
                    m = h_state.metrics[p_peer]
                    _, q_delay, loss, ecn = m.decayed_state(now, self.decay_ms)
                    if (
                        q_delay >= 0.05 * m.base_rtt_ms
                        or loss > 0.005
                        or ecn > 0.02
                        or (now - m.last_loss_ms) <= self.T_round
                    ):
                        return False
        return True

    def subflow_rate_scale(self, path_tuple, weight, source_as, app_instance=None):
        """
        Continuous cwnd multiplier in [0.15, 1.0] translating optional Tier-2 AS-local
        Path Oracle egress penalties into smooth closed-loop CC steering.
        """
        if not self.enable_intra_as_oracle or not self._as_oracle_costs:
            return 1.0
        ep = set(self.get_inter_as_links(list(path_tuple)))
        ora_term = sum(self._as_oracle_costs.get((source_as, edge), 0.0) for edge in ep)
        if ora_term <= 0.0:
            return 1.0
        return max(0.15, math.exp(-self.w_oracle * ora_term))

    def select_path(self, source_as, destination_as, app_instance=None):
        """
        Single-path API (used when single_path_mode=True or by single-path callers).
        Applies hysteretic probabilistic migration guided by the internal MW weights
        so single-path flows converge smoothly without synchronized herding.
        """
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None

        host_id = (
            app_instance.source.node_id
            if (app_instance is not None and getattr(app_instance, "source", None) is not None)
            else source_as
        )
        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )
        h_state = self._host_state(host_id)
        f_state = self._flow_state(h_state, flow_key)
        now = self._now_ms()
        sbl_set = self._active_sbl(h_state, now)
        min_base_rtt = min(self._metric(h_state, p).base_rtt_ms for p in weights)

        # If no current sticky path or it failed, sample proportionally to weights
        if f_state.sticky_path is None or f_state.sticky_path not in weights:
            paths = list(weights.keys())
            probs = [weights[p] for p in paths]
            chosen = random.choices(paths, weights=probs, k=1)[0]
            f_state.sticky_path = chosen
            return list(chosen)

        curr = f_state.sticky_path
        costs = {
            p: self._normalized_cost(h_state, p, min_base_rtt, sbl_set, source_as, now)
            for p in weights
        }
        best = min(weights.keys(), key=lambda p: costs[p])

        if best == curr or (costs[curr] - costs[best]) <= self.hysteresis_delta:
            return list(curr)

        # Probabilistic rate-limited migration proportional to weight advantage
        adv = max(0.0, weights[best] - weights[curr])
        mig_prob = min(self.max_mig_prob, max(0.05, adv))
        if random.random() < mig_prob:
            f_state.sticky_path = best
        return list(f_state.sticky_path)


class Sapex2SinglePathAlgorithm(Sapex2Algorithm):
    """Single-path hysteretic variant of SAPEX-2 for apples-to-apples SP coexistence."""

    def __init__(self, topology, **kwargs):
        kwargs["single_path_mode"] = True
        super().__init__(topology, **kwargs)
