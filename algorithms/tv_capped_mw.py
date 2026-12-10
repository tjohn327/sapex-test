# algorithms/tv_capped_mw.py
"""
Direct Total-Variation Slew-Capped Multiplicative Weights Baseline (Reviewer §3.3).

Directly caps per-epoch weight displacement via an adaptive step size:
    gamma(t) = min(1, b / TV(y(t), x(t))),
    x_tilde(t+1) = x(t) + gamma(t) * (y(t) - x(t)),
allowing unrestricted movement whenever the MW proposal is small while enforcing
an exact hard displacement budget b per epoch (default b = 0.27, matching
SAPEX-v2's worst-case TV displacement bound).
"""

import math
from sapex2_algorithm import Sapex2Algorithm


class TvCappedMwAlgorithm(Sapex2Algorithm):
    """Multiplicative weights with direct adaptive TV slew budget b."""

    def __init__(self, topology, tv_budget=0.27, **kwargs):
        super().__init__(topology, **kwargs)
        self.tv_budget = float(tv_budget)

    def select_path_weights(self, source_as, destination_as, app_instance=None):
        raw_paths = self.path_store.get((source_as, destination_as), [])
        if not raw_paths:
            return {}

        now = self._now_ms()
        host_id = self._extract_host_id(app_instance, source_as)
        avail = [p for p in raw_paths if self.is_path_available(p, host_id=host_id)]
        if not avail:
            return {}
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

        avail_set = {tuple(p) for p in candidates}
        urgent = (
            not f_state.active_set
            or len(f_state.active_set) < min(self.K, len(candidates))
            or any(p not in avail_set for p in f_state.active_set)
        )
        periodic = (now - f_state.last_curation_ms) >= self.curation_interval_ms
        if urgent or periodic:
            anchor_hint = f_state.active_set[0] if (not urgent and f_state.active_set) else None
            new_active = self._curate_active_set(
                h_state, candidates, min_base_rtt, sbl_set, source_as, now,
                anchor_hint=anchor_hint,
                keep_existing=(not urgent and anchor_hint is not None),
                existing_active=f_state.active_set,
            )
            if not f_state.weights:
                f_state.weights = self._init_boltzmann_weights(h_state, new_active, min_base_rtt)
            else:
                nw = {
                    p: f_state.weights.get(p, max(self.epsilon_probe, 0.25 / max(len(new_active), 1)))
                    for p in new_active
                }
                self._renormalize(nw)
                f_state.weights = nw
            f_state.active_set = new_active
            f_state.last_curation_ms = now

        costs = {
            p: self._normalized_cost(h_state, p, min_base_rtt, sbl_set, source_as, now)
            for p in f_state.active_set
        }
        min_c = min(costs.values())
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

        tv = 0.5 * sum(abs(proposal[p] - prev_w[p]) for p in f_state.active_set)
        gamma = min(1.0, self.tv_budget / tv) if tv > 1e-12 else 1.0
        capped = {
            p: prev_w[p] + gamma * (proposal[p] - prev_w[p])
            for p in f_state.active_set
        }
        self._renormalize(capped)
        eps_total = min(0.5, len(f_state.active_set) * self.epsilon_probe)
        weights = {p: (1.0 - eps_total) * w + self.epsilon_probe for p, w in capped.items()}

        f_state.weights = weights
        if self.record_weight_history:
            self.weight_history.append((now, flow_key, dict(weights)))
        return dict(weights)
