# application.py
from collections import deque
import random
from packet import Packet
from transport import SubflowCC, WeightedPathScheduler


class Application:
    def __init__(
        self,
        env,
        app_id,
        source_host,
        dest_host,
        path_selector,
        flow_config,
        results_dict,
        app_registry=None,
        metrics_collector=None,
        num_packets=None,
        packet_size_bytes=1500,
        verbose=False,
        transport_mode=None,
    ):
        self.env = env
        self.app_id = app_id
        self.source = source_host
        self.destination = dest_host
        self.path_selector = path_selector
        self.flow_config = flow_config
        self.results = results_dict
        self.packets_sent = 0
        if hasattr(source_host, "register_application"):
            source_host.register_application(self)
        else:
            self.source.application = self  # Link back for notifications
        self.app_registry = app_registry
        self.metrics_collector = metrics_collector
        self.current_path = None
        self.active_weights = {}  # tuple(path) -> weight for multipath algorithms
        self.is_path_down = False
        self.finished = False
        # Weight vs. realized traffic-share instrumentation & SCMP recovery log
        self._sent_by_path = {}
        self._weight_sum_by_path = {}
        self._weight_samples = 0
        self.scmp_recovery_events = []  # [(recv_ms, emit_ms, failed_edge)]
        self.verbose = verbose
        self.path_scoring_randomness = random.uniform(0.1, 1)
        self.budget = getattr(path_selector, "point_budget", 50)
        # Re-allocation epoch: algorithm's T_round when defined, else 5 s default.
        self.maintenance_interval = getattr(path_selector, "T_round", 5000)
        self.flow_name = flow_config.get("name", app_id)
        self.num_packets_override = num_packets  # Override traffic volume if specified
        self.packet_size_bytes = packet_size_bytes
        self.transport_mode = (
            transport_mode
            or flow_config.get("transport_mode")
            or "cbr"
        )

        # Multipath & closed-loop CC state
        # Use flowlet-burst weighted dispatching (burst=200 pkts > max RTT delta)
        # for single-sequence CBR streams to minimize heterogeneous-RTT reordering;
        # per-packet subflow pacing in CC mode.
        cbr_burst = int(getattr(path_selector, "cbr_burst_packets", 200))
        self._scheduler = WeightedPathScheduler(
            burst_packets=cbr_burst if self.transport_mode == "cbr" else 1
        )
        self._subflows = {}  # tuple(path) -> SubflowCC
        self._retransmit_queue = deque()
        self._delivered_seqs = set()
        self._cc_wakeup = None
        self._last_reported_primary = None
        self._stop_send_ms = float("inf")

    def _supports_multipath(self):
        return (
            hasattr(self.path_selector, "select_path_weights")
            and not getattr(self.path_selector, "single_path_mode", False)
        )

    def _base_one_way_ms(self, router_path):
        if hasattr(self.path_selector, "topology_path_latency"):
            return max(1.0, self.path_selector.topology_path_latency(router_path) + 2.0)
        return 50.0

    def _register_active_paths(self, path_list):
        """Register primary path in app_registry and record switch on primary change."""
        if not path_list:
            return
        primary = list(path_list[0])
        if primary != self.current_path:
            self.current_path = primary
            if self.app_registry:
                self.app_registry.register_path_usage(self, primary)
            if self.metrics_collector:
                self.metrics_collector.record_path_switch(self.flow_name, self.env.now, primary)

    def _refresh_selection(self):
        """Query the path selector (weighted multipath or single-path) and update state."""
        if self._supports_multipath():
            weights = self.path_selector.select_path_weights(
                self.source.isd_as, self.destination.isd_as, app_instance=self
            )
            if not weights:
                self.active_weights = {}
                self.is_path_down = True
                return False

            self.active_weights = {tuple(p): float(w) for p, w in weights.items() if w > 0}
            if not self.active_weights:
                self.is_path_down = True
                return False
            self._weight_samples += 1
            for _pt, _w in self.active_weights.items():
                self._weight_sum_by_path[_pt] = self._weight_sum_by_path.get(_pt, 0.0) + _w

            # Primary path = highest weight path (used for switch/registry tracking).
            ordered = sorted(self.active_weights.items(), key=lambda kv: (-kv[1], kv[0]))
            primary = list(ordered[0][0])
            if self.app_registry:
                # Register all active paths so SCMP link failure on ANY subflow notifies this flow.
                self.app_registry.register_path_usage(self, primary)
                if hasattr(self.app_registry, "register_multipath_usage"):
                    self.app_registry.register_multipath_usage(self, [list(p) for p, _ in ordered])
            if primary != self._last_reported_primary:
                self._last_reported_primary = primary
                self.current_path = primary
                if self.metrics_collector:
                    self.metrics_collector.record_path_switch(self.flow_name, self.env.now, primary)

            # Sync SubflowCC instances & cwnd caps if in CC mode.
            if self.transport_mode == "cc":
                cc_mode = getattr(self.path_selector, "cc_mode", "aimd")
                probe_floor = getattr(self.path_selector, "probe_weight_cap_threshold", 0.03)
                for p_tuple, w in self.active_weights.items():
                    if p_tuple not in self._subflows:
                        base_rtt = 2.0 * self._base_one_way_ms(list(p_tuple))
                        self._subflows[p_tuple] = SubflowCC(
                            p_tuple,
                            base_rtt_ms=base_rtt,
                            cc_mode=cc_mode,
                            packet_size_bytes=self.packet_size_bytes,
                        )
                    # Cap probe-only or UMCC-suppressed backup subflows so they measure RTT
                    # without inflating queues or stealing bottleneck bandwidth.
                    sf = self._subflows[p_tuple]
                    if hasattr(self.path_selector, "should_cap_subflow"):
                        sf.cwnd_cap = (
                            2.0 if self.path_selector.should_cap_subflow(p_tuple, w, app_instance=self)
                            else None
                        )
                    elif cc_mode != "olia" and w <= probe_floor:
                        sf.cwnd_cap = 2.0
                    else:
                        sf.cwnd_cap = None
                    if hasattr(self.path_selector, "subflow_rate_scale"):
                        sf.rate_scale = self.path_selector.subflow_rate_scale(
                            p_tuple, w, self.source.isd_as, app_instance=self
                        )
                    else:
                        sf.rate_scale = 1.0

            self.is_path_down = False
            self._signal_cc_wakeup()
            return True

        # Single-path selector
        path = self.path_selector.select_path(
            self.source.isd_as, self.destination.isd_as, app_instance=self
        )
        if not path:
            self.is_path_down = True
            return False

        p_tuple = tuple(path)
        self.active_weights = {p_tuple: 1.0}
        if path != self.current_path:
            self.current_path = list(path)
            if self.app_registry:
                self.app_registry.register_path_usage(self, self.current_path)
            if self.metrics_collector:
                self.metrics_collector.record_path_switch(self.flow_name, self.env.now, self.current_path)

        if self.transport_mode == "cc" and p_tuple not in self._subflows:
            base_rtt = 2.0 * self._base_one_way_ms(self.current_path)
            self._subflows[p_tuple] = SubflowCC(
                p_tuple,
                base_rtt_ms=base_rtt,
                cc_mode="aimd",
                packet_size_bytes=self.packet_size_bytes,
            )
        self.is_path_down = False
        self._signal_cc_wakeup()
        return True

    def _signal_cc_wakeup(self):
        if self._cc_wakeup is not None and not self._cc_wakeup.triggered:
            self._cc_wakeup.succeed()

    def _get_num_packets(self):
        if "num_packets" in self.flow_config:
            return int(self.flow_config["num_packets"])
        data_to_send_bytes = self.flow_config["data_size_kb"] * 1024
        return max(1, int(data_to_send_bytes // self.packet_size_bytes))

    def run(self):
        # Interpret start_time_ms as absolute simulation time so flows align with
        # EventManager timestamps and duration_ms (no +2000ms beaconing offset).
        start_time_ms = self.flow_config.get("start_time_ms", 0)
        wait_ms = max(0, start_time_ms - self.env.now)
        if wait_ms > 0:
            yield self.env.timeout(wait_ms)
        print(
            f"[{self.env.now:.2f}] App {self.app_id}: Starting flow "
            f"({self.transport_mode}) from {self.source.node_id} to {self.destination.node_id}"
        )

        if not self._refresh_selection():
            print(f"[{self.env.now:.2f}] App {self.app_id}: No path found. Stopping.")
            self.finished = True
            return

        print(f"[{self.env.now:.2f}] App {self.app_id}: Selected path: {' -> '.join(self.current_path)}")

        num_packets = self._get_num_packets()
        if self.metrics_collector and self.transport_mode == "cc":
            self.metrics_collector.record_flow_target(self.flow_name, num_packets)

        # Start receiver and periodic maintenance processes
        self.env.process(self.receive_handler())
        self.env.process(self._periodic_maintenance())

        try:
            if self.transport_mode == "cc":
                yield from self._run_cc(num_packets)
            else:
                yield from self._run_cbr(num_packets)
        finally:
            self.finished = True
            if hasattr(self.source, "unregister_application"):
                self.source.unregister_application(self)
            if self.app_registry:
                self.app_registry.unregister_application(self)

    def _run_cbr(self, num_packets):
        """Open-loop CBR sender (1 packet/ms) supporting both single-path and weighted multipath."""
        last_retry_ms = -1e9
        for i in range(num_packets):
            if self.is_path_down:
                if (self.env.now - last_retry_ms) >= 10:
                    self._attempt_path_reselection()
                    last_retry_ms = self.env.now
                if self.is_path_down:
                    self.packets_sent += 1
                    self.results["packet_loss"] += 1
                    if self.metrics_collector:
                        self.metrics_collector.record_packet_sent(
                            self.flow_name, self.env.now, [], self.packet_size_bytes
                        )
                        self.metrics_collector.record_packet_loss(self.flow_name)
                    yield self.env.timeout(1)
                    continue

            if self._supports_multipath() and self.active_weights:
                chosen_tuple = self._scheduler.select_next(self.active_weights)
                chosen_path = list(chosen_tuple) if chosen_tuple else list(self.current_path)
            else:
                chosen_path = list(self.current_path)

            packet = Packet(
                self.source.node_id,
                self.destination.node_id,
                chosen_path,
                size=self.packet_size_bytes,
                flow_name=self.flow_name,
                loss_callback=self.notify_loss,
                seq_num=i,
            )
            packet.creation_time = self.env.now
            self.source.send_packet(packet)
            self.packets_sent += 1
            _cpt = tuple(chosen_path)
            self._sent_by_path[_cpt] = self._sent_by_path.get(_cpt, 0) + 1
            if self.metrics_collector:
                self.metrics_collector.record_packet_sent(
                    self.flow_name, self.env.now, chosen_path, self.packet_size_bytes
                )
            yield self.env.timeout(1)

    def _run_cc(self, num_packets):
        """
        Closed-loop reliable multipath/single-path congestion-controlled sender.
        Delivers all *num_packets* unique sequence numbers with retransmissions,
        per-subflow AIMD or OLIA cwnd pacing, and causal RTT-delayed feedback.
        """
        next_new_seq = 0
        cc_mode = getattr(self.path_selector, "cc_mode", "aimd")
        # Standard work-conserving Min-RTT subflow packet scheduler across all CC protocols
        # so fast curated subflows serve packets first without artificial head-of-line tail lag.
        use_min_rtt_sched = True
        last_retry_ms = -1e9

        while len(self._delivered_seqs) < num_packets and self.env.now < self._stop_send_ms:
            if self.is_path_down or not self.active_weights:
                if (self.env.now - last_retry_ms) >= 10:
                    self._attempt_path_reselection()
                    last_retry_ms = self.env.now
                if self.is_path_down or not self.active_weights:
                    yield self.env.timeout(10)
                    continue

            # Determine if we have data to send (retransmissions take priority over fresh seqs).
            has_data = bool(self._retransmit_queue) or (next_new_seq < num_packets)
            if not has_data:
                # All sequence numbers are currently in flight; wait for ACKs or losses.
                self._cc_wakeup = self.env.event()
                yield self._cc_wakeup | self.env.timeout(200)
                continue

            now = self.env.now
            # Filter active subflows that have cwnd headroom and are pacing-ready.
            active_tuples = [p for p in self.active_weights if p in self._subflows]
            ready = [p for p in active_tuples if self._subflows[p].can_send(now)]

            if not ready:
                # Wait until earliest pacing slot or ACK/loss wakeup.
                min_wait = min(
                    (self._subflows[p].time_until_ready(now) for p in active_tuples),
                    default=50.0,
                )
                wait_ms = min(min_wait if min_wait < 1e9 else 50.0, 50.0)
                wait_ms = max(wait_ms, 0.05)
                self._cc_wakeup = self.env.event()
                yield self._cc_wakeup | self.env.timeout(wait_ms)
                continue

            # Pick subflow among ready candidates.
            if len(ready) == 1:
                chosen_tuple = ready[0]
            elif use_min_rtt_sched:
                # Standard MPQUIC Min-RTT scheduler among cwnd-available subflows.
                chosen_tuple = min(ready, key=lambda p: self._subflows[p].srtt_ms)
            else:
                # SAPEX-2 smooth weighted deficit scheduler across cwnd-available subflows.
                chosen_tuple = self._scheduler.select_next(self.active_weights, eligible_paths=ready)

            if self._retransmit_queue:
                seq = self._retransmit_queue.popleft()
                is_retx = True
            else:
                seq = next_new_seq
                next_new_seq += 1
                is_retx = False

            chosen_path = list(chosen_tuple)
            sf = self._subflows[chosen_tuple]
            sf.on_send(now)

            packet = Packet(
                self.source.node_id,
                self.destination.node_id,
                chosen_path,
                size=self.packet_size_bytes,
                flow_name=self.flow_name,
                loss_callback=self.notify_loss,
                seq_num=seq,
                is_retransmit=is_retx,
            )
            packet.creation_time = now
            self.source.send_packet(packet)
            self.packets_sent += 1
            self._sent_by_path[chosen_tuple] = self._sent_by_path.get(chosen_tuple, 0) + 1
            if self.metrics_collector:
                self.metrics_collector.record_packet_sent(
                    self.flow_name, now, chosen_path, self.packet_size_bytes
                )
                if is_retx:
                    self.metrics_collector.record_retransmission(self.flow_name)

    def _recheck_overflow_caps(self):
        """Immediately re-evaluate backup subflow probe caps on congestion/loss events."""
        if not hasattr(self.path_selector, "should_cap_subflow") or not self._subflows:
            return
        for p_tuple, w in self.active_weights.items():
            sf = self._subflows.get(p_tuple)
            if sf is not None and sf.cwnd_cap is not None:
                if not self.path_selector.should_cap_subflow(p_tuple, w, app_instance=self):
                    sf.cwnd_cap = None

    def get_weight_realized_tv(self):
        """Return TV distance (1/2 * L1) between time-averaged target weights and realized shares."""
        total_sent = sum(self._sent_by_path.values())
        if total_sent == 0 or self._weight_samples == 0:
            return 0.0
        keys = set(self._sent_by_path.keys()) | set(self._weight_sum_by_path.keys())
        avg_w = {k: self._weight_sum_by_path.get(k, 0.0) / self._weight_samples for k in keys}
        tot_w = sum(avg_w.values())
        if tot_w > 0:
            avg_w = {k: v / tot_w for k, v in avg_w.items()}
        realized = {k: self._sent_by_path.get(k, 0) / total_sent for k in keys}
        return 0.5 * sum(abs(avg_w[k] - realized[k]) for k in keys)

    def _deliver_ack_after_reverse_delay(self, path_list, packet_creation_time, packet_size, ecn_marked, seq_num):
        """Causal reverse-path ACK propagation delay for closed-loop CC."""
        reverse_delay = self._base_one_way_ms(path_list)
        yield self.env.timeout(reverse_delay)

        rtt_ms = max(1.0, self.env.now - packet_creation_time)
        p_tuple = tuple(path_list)
        if seq_num is not None:
            self._delivered_seqs.add(seq_num)

        sf = self._subflows.get(p_tuple)
        if sf is not None:
            active_sfs = [self._subflows[p] for p in self.active_weights if p in self._subflows]
            coupled_sfs = None
            if hasattr(self.path_selector, "get_coupled_peers"):
                coupled_sfs = self.path_selector.get_coupled_peers(
                    p_tuple, active_sfs, app_instance=self
                )
            sf.on_ack(
                self.env.now,
                rtt_ms,
                ecn_marked=ecn_marked,
                packet_size=packet_size,
                all_subflows=active_sfs,
                coupled_subflows=coupled_sfs,
            )

        if hasattr(self.path_selector, "update_path_feedback"):
            # Keep one-way latency metric scale consistent with topology_path_latency:
            # forward_latency = rtt_ms - reverse_delay.
            fwd_latency = max(1.0, rtt_ms - reverse_delay)
            try:
                self.path_selector.update_path_feedback(
                    path_list,
                    fwd_latency,
                    is_loss=False,
                    packet_size=packet_size,
                    host=self.source.node_id,
                    ecn_marked=ecn_marked,
                )
            except TypeError:
                self.path_selector.update_path_feedback(
                    path_list,
                    fwd_latency,
                    is_loss=False,
                    packet_size=packet_size,
                    host=self.source.node_id,
                )

        # Immediately unlock overflow backups if this ACK revealed queuing or ECN
        self._recheck_overflow_caps()
        self._signal_cc_wakeup()

    def _deliver_cbr_feedback_after_delay(self, path_list, latency, is_loss, packet_size, ecn_marked=False):
        """Causal reverse-path feedback delay for open-loop CBR telemetry (eliminating 0-ms clairvoyance)."""
        delay_ms = self._base_one_way_ms(path_list)
        yield self.env.timeout(delay_ms)
        if hasattr(self.path_selector, "update_path_feedback"):
            try:
                self.path_selector.update_path_feedback(
                    path_list,
                    latency,
                    is_loss=is_loss,
                    packet_size=packet_size,
                    host=self.source.node_id,
                    ecn_marked=ecn_marked,
                )
            except TypeError:
                self.path_selector.update_path_feedback(
                    path_list,
                    latency,
                    is_loss=is_loss,
                    packet_size=packet_size,
                    host=self.source.node_id,
                )

    def _deliver_loss_after_delay(self, path_list, packet_size, seq_num):
        """Causal RTT-scale loss detection delay for closed-loop CC (no omniscient drops)."""
        p_tuple = tuple(path_list)
        sf = self._subflows.get(p_tuple)
        delay_ms = max(10.0, (sf.srtt_ms * 0.5) if sf is not None else self._base_one_way_ms(path_list))
        yield self.env.timeout(delay_ms)

        if sf is not None:
            sf.on_loss(self.env.now)

        if seq_num is not None and seq_num not in self._delivered_seqs:
            self._retransmit_queue.append(seq_num)

        if hasattr(self.path_selector, "update_path_feedback"):
            self.path_selector.update_path_feedback(
                path_list,
                0,
                is_loss=True,
                packet_size=packet_size,
                host=self.source.node_id,
            )

        # Immediately unlock disjoint overflow backups upon peer packet loss
        self._recheck_overflow_caps()
        self._signal_cc_wakeup()

    def receive_handler(self):
        flow_queue = self.destination.get_incoming_queue(self.flow_name)
        while True:
            packet = yield flow_queue.get()

            if getattr(packet, "is_beacon", False):
                continue
            if getattr(packet, "flow_name", None) not in (None, self.flow_name):
                continue

            latency = self.env.now - packet.creation_time
            self.results["latencies"].append(latency)
            if self.metrics_collector:
                self.metrics_collector.record_packet_received(
                    self.flow_name,
                    self.env.now,
                    latency,
                    packet_size=packet.size,
                    seq_num=getattr(packet, "seq_num", None),
                )

            if self.transport_mode == "cc":
                self.env.process(
                    self._deliver_ack_after_reverse_delay(
                        packet.path,
                        packet.creation_time,
                        packet.size,
                        getattr(packet, "ecn_marked", False),
                        getattr(packet, "seq_num", None),
                    )
                )
            elif hasattr(self.path_selector, "update_path_feedback"):
                self.env.process(
                    self._deliver_cbr_feedback_after_delay(
                        packet.path,
                        latency,
                        is_loss=False,
                        packet_size=packet.size,
                        ecn_marked=getattr(packet, "ecn_marked", False),
                    )
                )

            if self.verbose:
                print(f"[{self.env.now:.2f}] App {self.app_id}: Received packet/ACK after {latency:.2f}ms")

    def notify_loss(self, packet):
        self.results["packet_loss"] += 1
        if self.metrics_collector:
            self.metrics_collector.record_packet_loss(self.flow_name, sim_time=self.env.now)

        if self.transport_mode == "cc":
            self.env.process(
                self._deliver_loss_after_delay(
                    packet.path,
                    packet.size,
                    getattr(packet, "seq_num", None),
                )
            )
        elif hasattr(self.path_selector, "update_path_feedback"):
            self.env.process(
                self._deliver_cbr_feedback_after_delay(
                    packet.path,
                    0,
                    is_loss=True,
                    packet_size=packet.size,
                )
            )

        if self.verbose:
            print(f"[{self.env.now:.2f}] App {self.app_id}: Packet loss detected for flow to {packet.destination}")

    def on_scmp_interface_down(self, a, b, emit_time_ms=None):
        """
        Authentic reactive SCMP External Interface Down callback received at this host.
        Revokes AS-scoped interface (a, b) locally on the host's path selector, strips
        affected active paths immediately, and triggers reselection/backup promotion.
        """
        if self.finished:
            return
        if getattr(self.path_selector, "enable_scmp_interface_invalidation", True) is False:
            return
        now = self.env.now
        if hasattr(self.path_selector, "on_scmp_interface_down"):
            self.path_selector.on_scmp_interface_down(self.source.node_id, a, b, now_ms=now)

        key = frozenset((a, b))
        affected = [
            p for p in list(self.active_weights.keys())
            if any(frozenset(pair) == key for pair in zip(p, p[1:]))
        ]
        if affected or (
            self.current_path
            and any(frozenset(pair) == key for pair in zip(self.current_path, self.current_path[1:]))
        ):
            self.scmp_recovery_events.append((now, emit_time_ms, (a, b)))
            for p in affected:
                self.active_weights.pop(p, None)
            if not self.active_weights:
                self.is_path_down = True
            self._attempt_path_reselection()

    def on_path_down(self, router_path):
        """Callback invoked when a path currently used by this flow fails."""
        if self.finished:
            return
        if getattr(self.path_selector, "enable_scmp_interface_invalidation", True) is False:
            return
        print(f"[{self.env.now:.2f}] App {self.app_id}: Path down notification received")
        p_tuple = tuple(router_path)
        if p_tuple in self.active_weights:
            del self.active_weights[p_tuple]
        if not self.active_weights or tuple(self.current_path or []) == p_tuple:
            self.is_path_down = True
            self._attempt_path_reselection()
        else:
            # Still have surviving disjoint paths: renormalize immediately and refresh!
            self._attempt_path_reselection()

    def on_path_up(self, router_path):
        print(f"[{self.env.now:.2f}] App {self.app_id}: Path up notification received for {router_path}")

    def _attempt_path_reselection(self):
        if self._refresh_selection():
            print(f"[{self.env.now:.2f}] App {self.app_id}: Switched to new path: {' -> '.join(self.current_path)}")
        else:
            print(f"[{self.env.now:.2f}] App {self.app_id}: No alternative path available")

    def _periodic_maintenance(self):
        """Periodically re-evaluate path selection / weights while this flow is active."""
        # Optional desynchronization jitter for algorithms requesting asynchronous epochs.
        jitter_frac = getattr(self.path_selector, "epoch_desync_fraction", 0.0)
        first_wait = self.maintenance_interval * (
            random.uniform(1.0 - jitter_frac, 1.0 + jitter_frac) if jitter_frac > 0 else 1.0
        )
        yield self.env.timeout(max(1.0, first_wait))

        while not self.finished:
            self._refresh_selection()
            extra_delay = getattr(self.path_selector, "delay", 0)
            step = self.maintenance_interval * (
                random.uniform(1.0 - jitter_frac, 1.0 + jitter_frac) if jitter_frac > 0 else 1.0
            )
            yield self.env.timeout(max(1.0, step + extra_delay))
