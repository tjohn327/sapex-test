# sapex2_algorithm.py
r"""
SAPEX: Principled Three-Timescale SCION-Native Path Selection & Multipath Splitting.

Decentralized per-host architecture built natively on SCION inter-AS interface primitives:

  1. Slow Control Plane -- Interface-Diverse Residual Coverage Curation:
     Operates on exact SCION directed inter-AS interface edges E(p) (excluding
     opaque intra-AS hops) to curate a compact active working set A of size K.
     Uses exact subset enumeration when C(|P|-1, K-1) <= 256 (e.g., <=55 pairs
     under SCION's 12-path daemon cap at K=3), with automatic monotone submodular
     greedy fallback (guarantee 1 - (1 - 1/k)^k) for larger candidate sets.

  2. Fast Data Plane -- Simplex-Damped Multiplicative Weights + Exploration Floor:
     Maintains continuous path weights x(t) in Delta(A) driven by orthogonal,
     dimensionless normalized costs (base delay stretch, queuing delay, windowed
     loss, optional ECN, shared-bottleneck exposure, and optional AS-local oracle
     egress penalties). Uses BBR-style windowed min-RTT tracking so baseline delay
     adapts to route shifts. Convex simplex damping bounds single-epoch total
     variation by (1 - K*eps) * alpha * tanh(delta/4) + (K - 1) * eps and scales
     the local effective gain to eta_eff = alpha * eta.

  3. Two-Tier Bridge-Safe Correlated SBD + Selective OLIA Coupling:
     Uses loss/ECN/queue-onset event correlation across active subflows:
       - Tier 1 (Avoidable inter-AS bottleneck e in (E(p_i) cap E(p_j)) \ (U union E_bridge)):
         Suppresses redundant subflows traversing e and penalizes e in Slow Plane curation.
       - Tier 2 (Correlated congestion with empty avoidable intersection -- covering both
         congested unavoidable access bridges E_bridge AND opaque intra-AS bottlenecks):
         Avoids throughput-collapsing suppression and instead activates selective OLIA
         congestion-control coupling across the correlated subflow group.

  4. Event Plane -- Reactive Packet-Triggered SCMP Revocation & Flap-Persistent Backoff:
     Handles per-host SCMP External Interface Down errors indexed by AS-scoped
     interface pairs (a, b), immediately promoting pre-warmed backups above the probe
     cap and distinguishing sustained outages from repeated down->up->down flaps
     (exponential hold-down 10 s -> 20 s -> 40 s -> 60 s).
"""

import itertools
import math
import random
import sys
from path_selection import PathSelectionAlgorithm


class _Sapex2PathMetric:
    """Per-host, per-path EWMA telemetry with windowed min-RTT baseline and decay."""

    def __init__(self, base_rtt_ms, min_rtt_window_ms=10000.0):
        self.base_rtt_ms = max(float(base_rtt_ms), 1.0)
        self.min_rtt_window_ms = float(min_rtt_window_ms)
        self.min_rtt_ts_ms = -1e9
        self.ewma_rtt_ms = self.base_rtt_ms
        self.ewma_loss = 0.0
        self.ewma_ecn = 0.0
        self.last_update_ms = None
        self.samples_total = 0
        self.samples_since_epoch = 0
        # Congestion-event timestamps for correlated Two-Tier SBD
        self.last_loss_ms = -1e9
        self.last_q_cong_ms = -1e9
        self.last_q_onset_ms = -1e9
        self.last_ecn_ms = -1e9
        self.last_event_ms = -1e9   # loss / ECN / sharp queue-onset edge
        self.last_cong_ms = -1e9    # legacy/any congestion indicator
        self._in_queue_buildup = False

    def update(self, now_ms, latency_ms, is_loss, ecn_marked=False,
               alpha_rtt=0.2, alpha_loss=0.08, alpha_ecn=0.10):
        self.last_update_ms = now_ms
        self.samples_total += 1
        self.samples_since_epoch += 1

        if is_loss:
            self.ewma_loss = (1.0 - alpha_loss) * self.ewma_loss + alpha_loss * 1.0
            self.last_loss_ms = now_ms
            self.last_event_ms = now_ms
            self.last_cong_ms = now_ms
        else:
            self.ewma_loss = (1.0 - alpha_loss) * self.ewma_loss
            val = max(float(latency_ms), 1.0)
            if self.samples_total == 1:
                self.ewma_rtt_ms = val
                self.base_rtt_ms = min(self.base_rtt_ms, val)
                self.min_rtt_ts_ms = now_ms
            else:
                self.ewma_rtt_ms = (1.0 - alpha_rtt) * self.ewma_rtt_ms + alpha_rtt * val
                # BBR-style windowed min-RTT filter so baseline adapts if route delay shifts
                if val <= self.base_rtt_ms or (
                    self.min_rtt_window_ms > 0.0
                    and (now_ms - self.min_rtt_ts_ms) > self.min_rtt_window_ms
                ):
                    self.base_rtt_ms = val
                    self.min_rtt_ts_ms = now_ms

            q_ms = max(0.0, val - self.base_rtt_ms)
            if q_ms > 0.25 * self.base_rtt_ms:
                self.last_q_cong_ms = now_ms
                self.last_cong_ms = now_ms
            if not self._in_queue_buildup and q_ms > 0.30 * self.base_rtt_ms:
                self._in_queue_buildup = True
                self.last_q_onset_ms = now_ms
                self.last_event_ms = now_ms
            elif self._in_queue_buildup and q_ms < 0.15 * self.base_rtt_ms:
                self._in_queue_buildup = False

            ecn_val = 1.0 if ecn_marked else 0.0
            self.ewma_ecn = (1.0 - alpha_ecn) * self.ewma_ecn + alpha_ecn * ecn_val
            if ecn_marked:
                self.last_ecn_ms = now_ms
                self.last_event_ms = now_ms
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
        self.metrics = {}                # path_tuple -> _Sapex2PathMetric
        # Tier-1 avoidable inter-AS SBD state
        self.sbl_interfaces = {}         # (r_out, r_in) -> expiry_ms
        self.sbl_confirm = {}            # (r_out, r_in) -> (hit_count, last_hit_ms)
        self.sbl_ever_detected = set()   # cumulative set of interfaces flagged
        self.sbl_first_detect_ms = {}    # (r_out, r_in) -> first_detect_sim_ms
        # Tier-2 selective OLIA coupling state (for congested E_bridge & opaque intra-AS bottlenecks)
        self.coupled_pairs = {}          # frozenset({p_i, p_j}) -> expiry_ms
        self.couple_confirm = {}         # frozenset({p_i, p_j}) -> (hit_count, last_hit_ms)
        self.coupled_ever_detected = set()
        self.couple_first_detect_ms = {}
        # Per-host reactive SCMP interface revocation & flap state:
        # frozenset({a, b}) -> (until_ms, flap_count, last_down_ms, had_success_since_rev)
        self.interface_cooldown = {}
        self.flow_states = {}            # flow_key -> _Sapex2FlowState


class _Sapex2FlowState:
    """Per-flow working set and continuous weight vector in Delta(A)."""

    def __init__(self):
        self.active_set = []             # list[path_tuple]
        self.weights = {}                # path_tuple -> float (sum = 1.0)
        self.last_curation_ms = -1e9
        self.sticky_path = None          # used only in single_path_mode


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
        curation_mode="exact",           # 'exact', 'greedy', 'min_overlap', 'top_k_rtt'
        # Dimensionless orthogonal cost & MW parameters
        eta=0.8,
        step_alpha=0.35,
        max_exp_step=4.0,
        epsilon_probe=0.003,
        lambda_div=1.0,
        w_ov=3.0,
        w_delay=1.0,
        w_queue=3.5,                     # orthogonal queue weight (no delay double-counting)
        w_loss=1.0,
        loss_ref=0.01,
        w_ecn=1.0,
        ecn_ref=0.05,
        w_sb=2.0,
        w_oracle=1.0,
        decay_ms=8000.0,
        min_rtt_window_ms=10000.0,
        sbl_ttl_ms=10000.0,
        sbl_corr_window_ms=150.0,
        sbl_confirm_epochs=2,
        # Clean boolean ablation switches (both cumulative and leave-one-out)
        enable_submodular_curation=True,
        enable_dampened_mw=True,
        enable_umcc_sbd=True,
        enable_bridge_exclusion=True,
        enable_selective_coupling=True,
        enable_temporal_correlation=True,
        enable_overflow_uncapping=True,
        enable_scmp_interface_invalidation=True,
        enable_flap_backoff=True,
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
        self.curation_mode = str(curation_mode)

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
        self.min_rtt_window_ms = float(min_rtt_window_ms)
        self.sbl_ttl_ms = float(sbl_ttl_ms)
        self.sbl_corr_window_ms = float(sbl_corr_window_ms)
        self.sbl_confirm_epochs = int(sbl_confirm_epochs)

        # Ablation switches
        self.enable_submodular_curation = enable_submodular_curation
        self.enable_dampened_mw = enable_dampened_mw
        self.enable_umcc_sbd = enable_umcc_sbd
        self.enable_bridge_exclusion = enable_bridge_exclusion
        self.enable_selective_coupling = enable_selective_coupling
        self.enable_temporal_correlation = enable_temporal_correlation
        self.enable_overflow_uncapping = enable_overflow_uncapping
        self.enable_scmp_interface_invalidation = enable_scmp_interface_invalidation
        self.enable_flap_backoff = enable_flap_backoff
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
        self._last_suppressed_paths = {}  # flow_key -> set[path_tuple] (Tier-1 SBD-suppressed)

        # Decentralized per-host states + global fallback cooldown (for legacy broadcast tests)
        self._host_states = {}            # host_id -> _Sapex2HostState
        self._interface_cooldown = {}     # legacy global broadcast map: frozenset({a, b}) -> (until, cnt, last_down)
        self._as_oracle_costs = {}        # optional AS-local egress preference: (as_id, (r_out, r_in)) -> float
        self.record_weight_history = False
        self.weight_history = []          # optional [(now_ms, flow_key, {path_tuple: weight})]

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
            host_state.metrics[path_tuple] = _Sapex2PathMetric(
                base, min_rtt_window_ms=self.min_rtt_window_ms
            )
        return host_state.metrics[path_tuple]

    def set_intra_as_oracle_cost(self, source_as, inter_as_link, penalty):
        """Optional AS-local Path Oracle egress preference weight."""
        self._as_oracle_costs[(source_as, tuple(inter_as_link))] = float(penalty)

    def estimate_host_state_bytes(self):
        """Return list of exact Python memory footprints (bytes) across all active hosts."""
        def _deep_size(obj, seen):
            oid = id(obj)
            if oid in seen:
                return 0
            seen.add(oid)
            sz = sys.getsizeof(obj)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    sz += _deep_size(k, seen) + _deep_size(v, seen)
            elif isinstance(obj, (list, tuple, set, frozenset)):
                for item in obj:
                    sz += _deep_size(item, seen)
            elif hasattr(obj, "__dict__"):
                sz += _deep_size(obj.__dict__, seen)
            return sz

        sizes = []
        for hs in self._host_states.values():
            sizes.append(_deep_size(hs, set()))
        return sizes

    # ------------------------------------------------------------------
    # Event Plane: Reactive Packet-Triggered SCMP Revocation & Flap Backoff
    # ------------------------------------------------------------------

    def _promote_surviving_backups(self, h_state, key):
        """Immediately remove paths traversing *key* and promote surviving backups."""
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
                if f_state.weights:
                    n_surv = len(f_state.weights)
                    failover_floor = 0.20 / n_surv
                    for p in list(f_state.weights.keys()):
                        f_state.weights[p] = max(f_state.weights[p], failover_floor)
                    self._renormalize(f_state.weights)

    def on_scmp_interface_down(self, host_id, a, b, now_ms=None, ttl_ms=None):
        """
        Authentic per-host reactive SCMP External Interface Down handler.
        Distinguishes sustained outages (re-probed before any ACK succeeded) from
        genuine down -> up -> down flaps within 60 s (triggering exponential hold-down
        10 s -> 20 s -> 40 s -> 60 s).
        """
        if not self.enable_scmp_interface_invalidation:
            return
        now = self._now_ms() if now_ms is None else float(now_ms)
        key = frozenset((a, b))
        h_state = self._host_state(host_id)
        base_ttl = float(self.cooldown_duration if ttl_ms is None else ttl_ms)

        prev = h_state.interface_cooldown.get(key)
        if prev is None:
            count = 1
            backoff = base_ttl
        else:
            prev_until, prev_count, last_down_ms, had_success = prev
            if now < prev_until:
                # Duplicate SCMP arriving while already revoked; ignore duplicate escalation
                self._promote_surviving_backups(h_state, key)
                return
            if (now - last_down_ms) > 60000.0:
                count = 1
                backoff = base_ttl
            elif had_success and self.enable_flap_backoff:
                # Genuine down -> recovered (traffic succeeded) -> down flap within 60 s!
                count = prev_count + 1
                backoff = min(base_ttl * (2 ** (count - 1)), 60000.0)
            else:
                # Sustained single outage re-probed after TTL expiry (no recovery yet)
                count = prev_count
                backoff = base_ttl

        h_state.interface_cooldown[key] = (now + backoff, count, now, False)
        # Also sync base per-host revocation map so base helpers stay consistent
        rev_map = self._host_revocations.setdefault(host_id, {})
        rev_map[key] = now + backoff
        self._promote_surviving_backups(h_state, key)

    def set_link_state(self, a, b, up):
        """Legacy broadcast link-state handler (used only in legacy broadcast mode / unit tests)."""
        if not self.enable_scmp_interface_invalidation:
            return
        super().set_link_state(a, b, up)
        key = frozenset((a, b))
        now = self._now_ms()
        if not up:
            _, prev_count, last_down_ms = self._interface_cooldown.get(key, (0.0, 0, -1e9))
            count = (prev_count + 1) if (self.enable_flap_backoff and (now - last_down_ms) <= 60000.0) else 1
            backoff = min(self.cooldown_duration * (2 ** (count - 1)), 60000.0)
            self._interface_cooldown[key] = (now + backoff, count, now)
            for h_state in self._host_states.values():
                self._promote_surviving_backups(h_state, key)
        else:
            if key in self._interface_cooldown:
                prev_until, prev_count, last_down_ms = self._interface_cooldown[key]
                if self.enable_flap_backoff and prev_count >= 2:
                    hold_backoff = min(self.cooldown_duration * (2 ** (prev_count - 1)), 60000.0)
                    hold_until = max(prev_until, now + hold_backoff)
                    self._interface_cooldown[key] = (hold_until, prev_count, last_down_ms)
                else:
                    self._interface_cooldown[key] = (0.0, prev_count, last_down_ms)

    def _is_interface_in_cooldown(self, router_path, now_ms, host_id=None):
        if not self.enable_scmp_interface_invalidation:
            return False
        if self._interface_cooldown:
            for a, b in zip(router_path, router_path[1:]):
                entry = self._interface_cooldown.get(frozenset((a, b)))
                if entry is not None and now_ms < entry[0]:
                    return True
        if host_id is not None and host_id in self._host_states:
            h_cd = self._host_states[host_id].interface_cooldown
            if h_cd:
                for a, b in zip(router_path, router_path[1:]):
                    entry = h_cd.get(frozenset((a, b)))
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
        now = self._now_ms()
        metric = self._metric(h_state, p_tuple)
        metric.update(now, latency_sample, is_loss, ecn_marked=ecn_marked)

        # Mark previously revoked interfaces on this path as having carried valid traffic
        # once their revocation TTL expired, enabling accurate flap detection.
        if not is_loss and h_state.interface_cooldown:
            for a, b in zip(p_tuple, p_tuple[1:]):
                k = frozenset((a, b))
                entry = h_state.interface_cooldown.get(k)
                if entry is not None and now >= entry[0] and not entry[3]:
                    h_state.interface_cooldown[k] = (entry[0], entry[1], entry[2], True)

    # ------------------------------------------------------------------
    # Dimensionless Cost & Two-Tier Bridge-Safe SBD + Selective Coupling
    # ------------------------------------------------------------------

    def _active_sbl(self, host_state, now_ms):
        """Return currently valid (non-expired) Tier-1 shared-bottleneck inter-AS links."""
        expired = [k for k, exp in host_state.sbl_interfaces.items() if now_ms >= exp]
        for k in expired:
            del host_state.sbl_interfaces[k]
        return set(host_state.sbl_interfaces.keys())

    def _active_coupled_pairs(self, host_state, now_ms):
        """Return currently valid (non-expired) Tier-2 selectively coupled path pairs."""
        expired = [k for k, exp in host_state.coupled_pairs.items() if now_ms >= exp]
        for k in expired:
            del host_state.coupled_pairs[k]
        return set(host_state.coupled_pairs.keys())

    def get_coupled_peers(self, path_tuple, active_subflows, app_instance=None):
        """
        Return the list of SubflowCC peers belonging to the same Tier-2 selectively
        coupled OLIA component as *path_tuple* (or None if uncoupled).
        """
        if not self.enable_umcc_sbd or not self.enable_selective_coupling:
            return None
        if app_instance is None or getattr(app_instance, "source", None) is None:
            return None
        host_id = app_instance.source.node_id
        h_state = self._host_states.get(host_id)
        if h_state is None or not h_state.coupled_pairs:
            return None
        now = self._now_ms()
        pairs = self._active_coupled_pairs(h_state, now)
        if not pairs:
            return None

        # BFS connected component containing path_tuple over active subflows
        sf_map = {sf.path_tuple: sf for sf in active_subflows}
        if path_tuple not in sf_map:
            return None
        adj = {}
        for pair in pairs:
            pts = list(pair)
            if len(pts) == 2 and pts[0] in sf_map and pts[1] in sf_map:
                adj.setdefault(pts[0], set()).add(pts[1])
                adj.setdefault(pts[1], set()).add(pts[0])
        if path_tuple not in adj:
            return None

        comp = set()
        stack = [path_tuple]
        while stack:
            cur = stack.pop()
            if cur in comp:
                continue
            comp.add(cur)
            for nxt in adj.get(cur, ()):
                if nxt not in comp:
                    stack.append(nxt)
        if len(comp) <= 1:
            return None
        return [sf_map[p] for p in comp]

    def _run_umcc_sbd(self, host_state, active_paths, all_avail_paths, now_ms):
        r"""
        Two-Tier Bridge-Safe Correlated Shared-Bottleneck Detection:
          - Uses sharp congestion events (loss, ECN, or queue-onset crossing) with
            temporal correlation (<= sbl_corr_window_ms) and multi-epoch confirmation.
          - Requires sufficient traffic on quiet paths before allowing them to exonerate
            interfaces (preventing low-rate probes from masking real bottlenecks).
          - Tier 1 (Avoidable inter-AS edge e in (E(p_i) cap E(p_j)) \ (U union E_bridge)):
            Flags e in S(t) -> suppresses redundant subflow & informs Slow Plane curation.
          - Tier 2 (Correlated congestion with empty avoidable intersection -- covering
            congested unavoidable bridges E_bridge AND opaque intra-AS bottlenecks):
            Does NOT suppress; activates selective OLIA coupling on {p_i, p_j} instead!
        """
        if not self.enable_umcc_sbd or len(active_paths) < 2:
            self._active_coupled_pairs(host_state, now_ms)
            return self._active_sbl(host_state, now_ms)

        fresh_window = max(2.0 * self.T_round, 1500.0)
        cong_window = max(float(self.T_round), 500.0)
        congested = []     # list of (p_tuple, event_time_ms)
        uncongested = []   # quiet paths with sufficient samples to exonerate edges

        for p_tuple in active_paths:
            m = self._metric(host_state, p_tuple)
            if m.last_update_ms is None or (now_ms - m.last_update_ms) > fresh_window:
                continue
            # Prefer sharp loss/ECN/queue-onset timestamp; fallback to last_cong_ms for unit tests
            ev_t = m.last_event_ms if m.last_event_ms > -1e8 else m.last_cong_ms
            if (now_ms - ev_t) <= cong_window:
                congested.append((p_tuple, ev_t))
            else:
                # Only sufficiently active paths (not 2-pkt probe paths) can exonerate edges
                if m.samples_since_epoch >= 5 or (m.samples_since_epoch == 0 and m.samples_total >= 10):
                    uncongested.append(p_tuple)

        # Reset per-epoch sample counters after snapshot
        for p_tuple in active_paths:
            if p_tuple in host_state.metrics:
                host_state.metrics[p_tuple].samples_since_epoch = 0

        if len(congested) >= 2:
            edge_map = {p: set(self.get_inter_as_links(list(p))) for p, _ in congested}
            uncong_edges = set()
            for p_tuple in uncongested:
                uncong_edges |= set(self.get_inter_as_links(list(p_tuple)))

            bridges = set()
            if self.enable_bridge_exclusion and all_avail_paths and len(all_avail_paths) >= 2:
                bridges = set(self.get_inter_as_links(list(all_avail_paths[0])))
                for p in all_avail_paths[1:]:
                    bridges &= set(self.get_inter_as_links(list(p)))

            min_sep = 0.5 * float(self.T_round)
            confirm_ttl = 4.0 * float(self.T_round)

            tier1_candidates = set()
            tier2_pairs = set()

            for i in range(len(congested)):
                pi, ti = congested[i]
                for j in range(i + 1, len(congested)):
                    pj, tj = congested[j]
                    if self.enable_temporal_correlation and abs(ti - tj) > self.sbl_corr_window_ms:
                        continue
                    shared = edge_map[pi] & edge_map[pj]
                    avoidable = shared - uncong_edges - bridges
                    if avoidable:
                        tier1_candidates |= avoidable
                    elif self.enable_selective_coupling:
                        # Either shared edge is in unavoidable E_bridge, OR opaque intra-AS
                        # bottleneck (shared == empty, or only in bridges). Never suppress;
                        # engage Tier-2 selective OLIA coupling if persistent!
                        tier2_pairs.add(frozenset((pi, pj)))

            # Confirm Tier-1 avoidable inter-AS bottlenecks across sbl_confirm_epochs
            for link_edge in tier1_candidates:
                prev_cnt, prev_t = host_state.sbl_confirm.get(link_edge, (0, -1e9))
                if (now_ms - prev_t) < min_sep:
                    cnt = prev_cnt
                elif (now_ms - prev_t) <= confirm_ttl:
                    cnt = prev_cnt + 1
                    host_state.sbl_confirm[link_edge] = (cnt, now_ms)
                else:
                    cnt = 1
                    host_state.sbl_confirm[link_edge] = (cnt, now_ms)

                if cnt >= self.sbl_confirm_epochs:
                    host_state.sbl_interfaces[link_edge] = now_ms + self.sbl_ttl_ms
                    if link_edge not in host_state.sbl_ever_detected:
                        host_state.sbl_ever_detected.add(link_edge)
                        host_state.sbl_first_detect_ms[link_edge] = now_ms

            # Confirm Tier-2 selective OLIA coupling pairs across sbl_confirm_epochs
            for pair_key in tier2_pairs:
                prev_cnt, prev_t = host_state.couple_confirm.get(pair_key, (0, -1e9))
                if (now_ms - prev_t) < min_sep:
                    cnt = prev_cnt
                elif (now_ms - prev_t) <= confirm_ttl:
                    cnt = prev_cnt + 1
                    host_state.couple_confirm[pair_key] = (cnt, now_ms)
                else:
                    cnt = 1
                    host_state.couple_confirm[pair_key] = (cnt, now_ms)

                if cnt >= self.sbl_confirm_epochs:
                    host_state.coupled_pairs[pair_key] = now_ms + self.sbl_ttl_ms
                    if pair_key not in host_state.coupled_ever_detected:
                        host_state.coupled_ever_detected.add(pair_key)
                        host_state.couple_first_detect_ms[pair_key] = now_ms

        self._active_coupled_pairs(host_state, now_ms)
        return self._active_sbl(host_state, now_ms)

    def _normalized_cost(self, host_state, path_tuple, min_base_rtt, sbl_set, source_as, now_ms):
        """Compute orthogonal, dimensionless, scale-invariant path cost c(p, t) >= 0."""
        m = self._metric(host_state, path_tuple)
        _, q_delay, loss, ecn = m.decayed_state(now_ms, self.decay_ms)

        # Orthogonal decomposition: base propagation stretch + queuing delay stretch (zero double-counting)
        base_stretch = max(0.0, (m.base_rtt_ms - min_base_rtt) / min_base_rtt)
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
            self.w_delay * base_stretch
            + self.w_queue * q_stretch
            + self.w_loss * loss_term
            + self.w_ecn * ecn_term
            + self.w_sb * sb_term
            + self.w_oracle * ora_term
        )

    # ------------------------------------------------------------------
    # Slow Plane: Exact / Submodular Interface-Diverse Active-Set Curation
    # ------------------------------------------------------------------

    def _curate_active_set(
        self, host_state, candidates, min_base_rtt, sbl_set, source_as, now_ms,
        anchor_hint=None, keep_existing=False, existing_active=None,
    ):
        """
        Select up to K interface-diverse paths anchored on p_1 = argmin c(p, t).

        Modes:
          - 'exact' (default): exact maximization of F'(B) over all C(|P|-1, K-1)
            backup subsets when the search space <= 256 (e.g., <=55 pairs at |P|<=12, K=3),
            falling back seamlessly to greedy maximization with 1 - (1 - 1/k)^k guarantee.
          - 'greedy': always uses monotone submodular greedy maximization.
          - 'min_overlap': simple greedy minimum maximum Jaccard interface overlap heuristic.
          - 'top_k_rtt': naive top-K by static propagation latency (ablation).
        """
        cand_tuples = [tuple(p) for p in candidates]
        if len(cand_tuples) <= self.K:
            return sorted(
                cand_tuples,
                key=lambda p: self._normalized_cost(host_state, p, min_base_rtt, sbl_set, source_as, now_ms),
            )

        mode = "top_k_rtt" if not self.enable_submodular_curation else self.curation_mode
        if mode == "top_k_rtt":
            return sorted(cand_tuples, key=lambda p: self._metric(host_state, p).base_rtt_ms)[: self.K]

        # When periodic curation sees a healthy, full-size active set with no SBD flags
        # and no fresher lower-cost anchor, retain the working set to avoid stale-decay churn.
        if (
            keep_existing
            and existing_active
            and len(existing_active) == self.K
            and all(p in cand_tuples for p in existing_active)
        ):
            return list(existing_active)

        edge_map = {p: set(self.get_inter_as_links(list(p))) for p in cand_tuples}
        if self.enable_bridge_exclusion and len(cand_tuples) >= 2:
            bridges = set(edge_map[cand_tuples[0]])
            for p in cand_tuples[1:]:
                bridges &= edge_map[p]
        else:
            bridges = set()

        # Step 1: Anchor with lowest current-cost path p_1 (or sticky anchor_hint)
        if anchor_hint is not None and anchor_hint in cand_tuples:
            first = anchor_hint
        else:
            first = min(
                cand_tuples,
                key=lambda p: self._normalized_cost(host_state, p, min_base_rtt, sbl_set, source_as, now_ms),
            )
        remaining = [p for p in cand_tuples if p != first]
        k_backups = min(self.K - 1, len(remaining))
        if k_backups <= 0:
            return [first]

        if mode == "min_overlap":
            selected = [first]
            rem = list(remaining)
            while len(selected) < self.K and rem:
                sel_nb = [edge_map[s] - bridges for s in selected]

                def _ov_key(p):
                    ep_nb = edge_map[p] - bridges
                    max_ov = max(
                        (len(ep_nb & se) / max(1, len(ep_nb | se))) if (ep_nb or se) else 0.0
                        for se in sel_nb
                    )
                    return (max_ov, self._metric(host_state, p).base_rtt_ms)

                best_p = min(rem, key=_ov_key)
                selected.append(best_p)
                rem.remove(best_p)
            return selected

        # Precompute normalized residual diversity objective F'(B)
        ell_max = max(1, max(len(edge_map[p] - bridges) for p in cand_tuples))
        e_p1 = edge_map[first]
        excluded = e_p1 | bridges | sbl_set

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

        # Exact subset enumeration when C(|remaining|, k_backups) <= 256
        n_rem = len(remaining)
        comb_count = math.comb(n_rem, k_backups) if mode == "exact" else 999999
        if mode == "exact" and comb_count <= 256:
            best_subset = None
            best_score = -1e18
            for subset in itertools.combinations(remaining, k_backups):
                union_edges = set()
                q_sum = 0.0
                for p in subset:
                    q_sum += q_val[p]
                    union_edges |= e_res[p]
                score = q_sum + self.lambda_div * (len(union_edges) / ell_max)
                if score > best_score:
                    best_score = score
                    best_subset = subset
            return [first] + list(best_subset)

        # Monotone submodular greedy fallback (guarantee 1 - (1 - 1/k)^k >= 1 - 1/e)
        selected = [first]
        covered_res = set()
        rem = list(remaining)
        while len(selected) < self.K and rem:
            best_p = None
            best_gain = -1e18
            for p in rem:
                marginal_cov = len(e_res[p] - covered_res) / ell_max
                gain = q_val[p] + self.lambda_div * marginal_cov
                if gain > best_gain:
                    best_gain = gain
                    best_p = p
            selected.append(best_p)
            covered_res |= e_res[best_p]
            rem.remove(best_p)

        return selected

    @staticmethod
    def _renormalize(weights):
        total = sum(w for w in weights.values() if w > 0)
        if total > 0:
            for k in list(weights.keys()):
                weights[k] = max(0.0, weights[k]) / total

    def _init_boltzmann_weights(self, host_state, active_set, min_base_rtt, beta0=8.0):
        """Cost-aware initial weights concentrating low-load traffic on shortest trunks."""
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
        host_id = self._extract_host_id(app_instance, source_as)

        avail = [p for p in raw_paths if self.is_path_available(p, host_id=host_id)]
        if not avail:
            # If every path is SCMP-revoked at this host, check if physically available paths exist
            # only after cooldown expires; do not disconnect if a global-down check left none.
            avail_global = [p for p in raw_paths if self.is_path_available(p, host_id=None)]
            if not avail_global:
                return {}
            # All paths are currently in per-host SCMP cooldown; return empty until shortest expires
            return {}

        # Respect SCMP interface cooldowns unless doing so would disconnect the flow.
        non_cd = [p for p in avail if not self._is_interface_in_cooldown(p, now, host_id=host_id)]
        candidates = non_cd if non_cd else avail

        flow_key = (
            getattr(app_instance, "flow_name", None)
            or getattr(app_instance, "app_id", None)
            or f"{source_as}->{destination_as}"
        )

        h_state = self._host_state(host_id)
        f_state = self._flow_state(h_state, flow_key)

        min_base_rtt = min(self._metric(h_state, tuple(p)).base_rtt_ms for p in candidates)
        sbl_set = self._run_umcc_sbd(h_state, f_state.active_set, candidates, now)

        # Slow-plane curation: on init, after path loss/shortage, when SBD flags an
        # active path, or periodically every curation_interval_ms with anchor stability
        # hysteresis (preventing stale unmeasured paths from churning healthy active sets).
        avail_set = {tuple(p) for p in candidates}
        active_has_sbl = bool(
            sbl_set
            and any(set(self.get_inter_as_links(list(p))) & sbl_set for p in f_state.active_set)
        )
        urgent_curation = (
            not f_state.active_set
            or len(f_state.active_set) < min(self.K, len(candidates))
            or any(p not in avail_set for p in f_state.active_set)
            or active_has_sbl
        )
        periodic_due = (now - f_state.last_curation_ms) >= self.curation_interval_ms
        if urgent_curation or periodic_due:
            anchor_hint = None
            if not urgent_curation and f_state.active_set:
                # Keep current anchor sticky unless an alternative with fresh telemetry
                # (or when current anchor is severely congested) beats it by hysteresis 0.5.
                curr_anchor = f_state.active_set[0]
                curr_c = self._normalized_cost(h_state, curr_anchor, min_base_rtt, sbl_set, source_as, now)
                fresh_better = [
                    p for p in [tuple(c) for c in candidates]
                    if p != curr_anchor
                    and h_state.metrics.get(p) is not None
                    and h_state.metrics[p].last_update_ms is not None
                    and (now - h_state.metrics[p].last_update_ms) <= self.decay_ms
                    and self._normalized_cost(h_state, p, min_base_rtt, sbl_set, source_as, now) + 0.5 < curr_c
                ]
                if not fresh_better:
                    anchor_hint = curr_anchor
            new_active = self._curate_active_set(
                h_state, candidates, min_base_rtt, sbl_set, source_as, now,
                anchor_hint=anchor_hint,
                keep_existing=(not urgent_curation and anchor_hint is not None),
                existing_active=f_state.active_set,
            )
            if not f_state.weights:
                f_state.weights = self._init_boltzmann_weights(h_state, new_active, min_base_rtt)
            else:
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
            w_eq = 1.0 / len(f_state.active_set)
            weights = {p: w_eq for p in f_state.active_set}
        elif self.enable_dampened_mw:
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
            best_p = min(f_state.active_set, key=lambda p: costs[p])
            weights = {p: (1.0 if p == best_p else 0.0) for p in f_state.active_set}

        # Tier-1 avoidable SBD suppression: at most one full-rate path per edge in S(t)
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
        Decide whether a closed-loop CC subflow should be capped to a 2-packet probe window.
          1. Always cap Tier-1 SBD-suppressed redundant paths sharing an avoidable bottleneck.
          2. Otherwise, when enable_overflow_uncapping is enabled, cap low-weight backup
             paths (weight <= probe_weight_cap_threshold) ONLY while all uncapped peer
             subflows remain strictly uncongested (no loss backoff AND queuing < 5% base delay).
             Any early queuing or loss on a faster peer immediately unlocks disjoint backups.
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
        if not self.enable_overflow_uncapping:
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
        Continuous cwnd multiplier in [0.15, 1.0] translating optional AS-local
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
        Applies hysteretic probabilistic migration guided by internal MW weights.
        """
        weights = self.select_path_weights(source_as, destination_as, app_instance=app_instance)
        if not weights:
            return None

        host_id = self._extract_host_id(app_instance, source_as)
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

        adv = max(0.0, weights[best] - weights[curr])
        mig_prob = min(self.max_mig_prob, max(0.05, adv))
        if random.random() < mig_prob:
            f_state.sticky_path = best
        return list(f_state.sticky_path)


class Sapex2SinglePathAlgorithm(Sapex2Algorithm):
    """Single-path hysteretic variant of SAPEX for apples-to-apples SP coexistence."""

    def __init__(self, topology, **kwargs):
        kwargs["single_path_mode"] = True
        super().__init__(topology, **kwargs)
