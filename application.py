# application.py
from collections import deque
import random
import simpy
from packet import Packet
from transport import ArrivalHorizonScheduler, SubflowCC, WeightedPathScheduler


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
        strict_causal=False,
        rwnd_packets=None,
        scheduler_mode=None,
        cc_mode_override=None,
        cbr_ack_every=2,
        reverse_path_policy="symmetric",
        deadline_ms=None,
        datagram_order="default",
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
        # Weight vs. realized traffic-share instrumentation & SCMP/failover recovery log
        self._sent_by_path = {}
        self._weight_sum_by_path = {}
        self._weight_samples = 0
        self.scmp_recovery_events = []  # [(recv_ms, emit_ms, failed_edge)]
        self.causal_failover_events = []  # [(detect_ms, path_tuple)]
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
        self.strict_causal = bool(
            flow_config.get("strict_causal", strict_causal)
        )
        self.rwnd_packets = flow_config.get("rwnd_packets", rwnd_packets)
        self.scheduler_mode = (
            flow_config.get("scheduler_mode")
            or scheduler_mode
            or getattr(path_selector, "scheduler_mode", "min_rtt")
        )
        self.cc_mode_override = flow_config.get("cc_mode", cc_mode_override)
        self.cbr_ack_every = max(1, int(flow_config.get("cbr_ack_every", cbr_ack_every)))
        self.reverse_path_policy = str(flow_config.get("reverse_path_policy", reverse_path_policy))
        self.deadline_ms = flow_config.get("deadline_ms", deadline_ms)
        self.datagram_order = str(flow_config.get("datagram_order", datagram_order))

        # Multipath & closed-loop CC state
        cbr_burst = int(getattr(path_selector, "cbr_burst_packets", 200))
        if self.transport_mode == "cbr" and self.datagram_order == "equalized":
            # v3 uses full OWD equalization (d0 + q) with per-packet interleaving (cbr_burst=1 -> 0.94% reord!);
            # legacy v2.1 (without strict_no_topo_rtt) retains burst=160 for its d0-only equalizer.
            cbr_burst = 1 if getattr(path_selector, "strict_no_topo_rtt", False) else max(cbr_burst, 160)
        self._scheduler = WeightedPathScheduler(
            burst_packets=cbr_burst if self.transport_mode == "cbr" else 1
        )
        self._cc_scheduler = ArrivalHorizonScheduler(mode=self.scheduler_mode)
        self._subflows = {}  # tuple(path) -> SubflowCC
        self._retransmit_queue = deque()
        self._retransmit_set = set()
        self._delivered_seqs = set()
        self._seq_creation_time = {}
        self._cc_wakeup = None
        self._last_reported_primary = None
        self._stop_send_ms = float("inf")

        # Strict causal per-path packet-number tracking & receiver reassembly state
        self._path_next_pn = {}          # path_tuple -> next monotonic path_seq
        self._in_flight = {}             # path_tuple -> {pn: meta_dict}
        self._path_consec_losses = {}    # path_tuple -> consecutive causal losses
        self._path_consec_ptos = {}      # path_tuple -> consecutive PTO timeouts (0 on any ACK)
        self._path_last_ack_ms = {}      # path_tuple -> last ACK arrival time
        self._cbr_path_srtt = {}         # path_tuple -> EWMA RTT in CBR mode
        self._cbr_path_rttvar = {}       # path_tuple -> RTTVAR in CBR mode
        self._sender_rcv_nxt = 0         # highest contiguous stream seq reported by receiver
        self._rx_highest_pn = {}         # receiver: path_tuple -> highest observed path_seq
        self._rx_pending_acks = {}       # receiver: path_tuple -> list of un-reported path_seqs
        self._rx_delivered_set = set()   # receiver: stream seqs received
        self._rx_rcv_nxt = 0             # receiver: contiguous in-order stream seq frontier
        self._rx_path_last_seen_ms = {}  # receiver: path_tuple -> last seen timestamp
        self._rx_path_owd_ewma = {}      # receiver: path_tuple -> relative OWD EWMA
        self._rx_probe_pair_first_ms = {}  # receiver: probe_pair_id -> first packet rx_ms
        self._audit_counter = 0
        self.shadow_probe_bytes_sent = 0
        self.shadow_probe_count = 0
        self.expiry_drops = 0
        # Lookahead sequence allocation state for 'deskew'
        self._head_seq = 0
        self._sent_ahead = set()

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
                cc_mode = self.cc_mode_override or getattr(self.path_selector, "cc_mode", "aimd")
                probe_floor = getattr(self.path_selector, "probe_weight_cap_threshold", 0.03)
                for p_tuple, w in self.active_weights.items():
                    if p_tuple not in self._subflows:
                        no_topo = bool(getattr(self.path_selector, "strict_no_topo_rtt", False))
                        base_rtt = 100.0 if no_topo else (2.0 * self._base_one_way_ms(list(p_tuple)))
                        self._subflows[p_tuple] = SubflowCC(
                            p_tuple,
                            base_rtt_ms=base_rtt,
                            cc_mode=cc_mode,
                            packet_size_bytes=self.packet_size_bytes,
                        )
                    sf = self._subflows[p_tuple]
                    if hasattr(self.path_selector, "sync_subflow_control"):
                        self.path_selector.sync_subflow_control(
                            p_tuple, sf, w, self.source.isd_as, app_instance=self
                        )
                    else:
                        if hasattr(self.path_selector, "should_cap_subflow"):
                            sf.cwnd_cap = (
                                2.0 if self.path_selector.should_cap_subflow(p_tuple, w, app_instance=self)
                                else None
                            )
                        elif cc_mode not in ("olia", "cubic", "bbr", "direct") and w <= probe_floor:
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
            no_topo = bool(getattr(self.path_selector, "strict_no_topo_rtt", False))
            base_rtt = 100.0 if no_topo else (2.0 * self._base_one_way_ms(self.current_path))
            sp_cc = self.cc_mode_override or getattr(self.path_selector, "cc_mode", "aimd")
            if sp_cc == "olia":
                sp_cc = "aimd"
            self._subflows[p_tuple] = SubflowCC(
                p_tuple,
                base_rtt_ms=base_rtt,
                cc_mode=sp_cc,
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

        # Start receiver, periodic maintenance, and (in strict causal mode) ACK & PTO processes
        self.env.process(self.receive_handler())
        if self.strict_causal:
            self.env.process(self._ack_receive_handler())
            self.env.process(self._pto_watchdog())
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

    def _next_path_seq(self, path_tuple):
        pn = self._path_next_pn.get(path_tuple, 0)
        self._path_next_pn[path_tuple] = pn + 1
        return pn

    def send_shadow_probe(self, path_list, nonce=None, packet_pair=False, pair_size=1200):
        """
        Send an out-of-band shadow probe (QUIC PATH_CHALLENGE equivalent).
        When packet_pair=True, sends two back-to-back *pair_size* B packets so the receiver
        can echo exact causal bottleneck serialization dispersion (delta_rx) in ONE RTT.
        """
        if self.finished or not path_list:
            return None
        p_tuple = tuple(path_list)
        self._audit_counter += 1
        if nonce is None:
            nonce = f"shadow:{self.flow_name}:{self._audit_counter}"
        now = self.env.now
        hint = self._get_reply_path_hint(path_list)
        expiry_ms = self._get_path_expiry_ms(p_tuple)

        if packet_pair:
            pair_id = nonce
            sizes = (pair_size, pair_size)
        else:
            pair_id = None
            sizes = (64,)

        for idx, sz in enumerate(sizes):
            pn = self._next_path_seq(p_tuple)
            pkt = Packet(
                self.source.node_id,
                self.destination.node_id,
                list(path_list),
                size=sz,
                flow_name=self.flow_name,
                loss_callback=None,
                seq_num=None,
                path_seq=pn,
                tx_time_ms=now,
                is_audit=True,
                is_shadow_probe=True,
                probe_pair_id=pair_id,
                probe_pair_idx=idx,
                audit_nonce=nonce,
                reply_path_hint=hint,
                path_expiry_ms=expiry_ms,
            )
            pkt.creation_time = now
            # Track final packet of probe in-flight for causal RTT / timeout accounting
            if idx == len(sizes) - 1:
                self._in_flight.setdefault(p_tuple, {})[pn] = {
                    "tx_ms": now,
                    "stream_seq": None,
                    "size": sz,
                    "is_audit": True,
                    "is_shadow_probe": True,
                    "pair_size": pair_size if packet_pair else 0,
                    "nonce": nonce,
                }
            self.shadow_probe_bytes_sent += sz
            self.shadow_probe_count += 1
            if expiry_ms is not None and now > expiry_ms:
                self.expiry_drops += 1
                continue
            self.source.send_packet(pkt)
        return nonce

    def _get_path_expiry_ms(self, path_tuple):
        if hasattr(self.path_selector, "get_path_expiry_ms"):
            return self.path_selector.get_path_expiry_ms(path_tuple)
        return None

    def _get_reply_path_hint(self, forward_path):
        if self.reverse_path_policy != "cleanest":
            return None
        if hasattr(self.path_selector, "choose_clean_return_path"):
            return self.path_selector.choose_clean_return_path(
                self.source.node_id, self.destination.isd_as, forward_path, app_instance=self
            )
        return None

    def send_audit_packet(self, path_list, nonce=None):
        """Send a small authenticated continuity-audit probe packet on *path_list*."""
        if self.finished or not path_list:
            return None
        p_tuple = tuple(path_list)
        self._audit_counter += 1
        if nonce is None:
            nonce = f"{self.flow_name}:{self._audit_counter}"
        now = self.env.now
        pn = self._next_path_seq(p_tuple)
        pkt = Packet(
            self.source.node_id,
            self.destination.node_id,
            list(path_list),
            size=64,
            flow_name=self.flow_name,
            loss_callback=None,
            seq_num=None,
            path_seq=pn,
            tx_time_ms=now,
            is_audit=True,
            audit_nonce=nonce,
        )
        pkt.creation_time = now
        self._in_flight.setdefault(p_tuple, {})[pn] = {
            "tx_ms": now,
            "stream_seq": None,
            "size": 64,
            "is_audit": True,
            "nonce": nonce,
        }
        self.source.send_packet(pkt)
        return nonce

    def _cbr_path_delay_est(self, pt, use_rx_ts=None):
        """Return causal (d0_ms, q_ms, verified, has_rx_ts) without mixing offset & non-offset clocks."""
        if hasattr(self.path_selector, "host_graphs"):
            g = self.path_selector.host_graphs.get(self.source.node_id)
            if g is not None:
                pe = g.path_stats.get(pt)
                if pe is not None and pe.get("verified"):
                    has_rx = bool(pe.get("has_rx_ts") and "min_owd_win" in pe and pe["min_owd_win"].has_val)
                    if use_rx_ts is True and has_rx:
                        d_est = float(pe["min_owd_win"].value)
                    else:
                        d_est = float(pe["d0_ms"])
                    return d_est, float(pe.get("q_ms", pe.get("q_ewma_ms", 0.0))), True, has_rx
        no_topo = bool(getattr(self.path_selector, "strict_no_topo_rtt", False))
        return 50.0 if no_topo else self._base_one_way_ms(list(pt)), 0.0, False, False

    def _emit_cbr_wire_packet(self, seq_num, chosen_path, orig_creation_time):
        """Transmit one CBR packet onto the wire with honest wire (tx_time_ms) & app (creation_time) clocks."""
        if self.finished:
            return
        now = self.env.now
        _cpt = tuple(chosen_path)
        pn = self._next_path_seq(_cpt) if self.strict_causal else None
        expiry_ms = self._get_path_expiry_ms(_cpt)
        packet = Packet(
            self.source.node_id,
            self.destination.node_id,
            chosen_path,
            size=self.packet_size_bytes,
            flow_name=self.flow_name,
            loss_callback=self.notify_loss,
            seq_num=seq_num,
            path_seq=pn,
            tx_time_ms=now,
            deadline_ms=self.deadline_ms,
            reply_path_hint=self._get_reply_path_hint(chosen_path),
            path_expiry_ms=expiry_ms,
        )
        # Preserve original application creation_time so latency/deadline metrics stay 100% honest,
        # while tx_time_ms reflects actual wire departure so OWD/RTT telemetry stays 100% causal.
        packet.creation_time = orig_creation_time
        if self.strict_causal:
            self._in_flight.setdefault(_cpt, {})[pn] = {
                "tx_ms": now,
                "stream_seq": seq_num,
                "size": self.packet_size_bytes,
                "is_audit": False,
                "nonce": None,
            }
        if expiry_ms is not None and now > expiry_ms:
            self.expiry_drops += 1
            self.notify_loss(packet)
        else:
            self.source.send_packet(packet)
        self.packets_sent += 1
        self._sent_by_path[_cpt] = self._sent_by_path.get(_cpt, 0) + 1
        if self.metrics_collector:
            self.metrics_collector.record_packet_sent(
                self.flow_name, orig_creation_time, chosen_path, self.packet_size_bytes
            )

    def _cbr_equalizer_pacer(self, pt, q_store):
        """Per-path FIFO delay line preventing intra-path overtaking and burst compression."""
        while True:
            item = yield q_store.get()
            if item is None:
                break
            rel_t, seq_num, orig_t = item
            wait = max(0.0, rel_t - self.env.now)
            if wait > 0.0:
                yield self.env.timeout(wait)
            self._emit_cbr_wire_packet(seq_num, list(pt), orig_t)

    def _run_cbr(self, num_packets):
        """Open-loop CBR sender supporting both single-path, weighted multipath, and modulated pacing."""
        last_retry_ms = -1e9
        rate_mbps = float(self.flow_config.get("rate_mbps", 12.0))
        base_inter_ms = max(0.0005, (self.packet_size_bytes * 8.0) / (rate_mbps * 1000.0))
        eq_queues = {}
        frozen_hold = {}
        for i in range(num_packets):
            if self.env.now >= self._stop_send_ms:
                break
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
                    yield self.env.timeout(base_inter_ms)
                    continue

            now = self.env.now
            # Apply optional zero-mean per-path lock-in pacing modulation
            eff_weights = self.active_weights
            total_rate_mod = 1.0
            if (
                self._supports_multipath()
                and self.active_weights
                and hasattr(self.path_selector, "get_pacing_mod_factor")
            ):
                host_id = self.source.node_id
                mod_w = {}
                for pt, w in self.active_weights.items():
                    m_fac = float(self.path_selector.get_pacing_mod_factor(host_id, pt, now))
                    mod_w[pt] = w * m_fac
                tot_m = sum(mod_w.values())
                if tot_m > 0:
                    total_rate_mod = max(0.85, min(1.15, tot_m))
                    eff_weights = {pt: val / tot_m for pt, val in mod_w.items()}

            # Apply optional RFC 8084 circuit-breaker rate scaling (C5 persistent overload protection)
            cb_scale = 1.0
            if hasattr(self.path_selector, "get_cbr_rate_scale"):
                cb_scale = max(0.15, min(1.0, float(self.path_selector.get_cbr_rate_scale(self.source.node_id, now, app_instance=self))))
            eff_inter_ms = base_inter_ms / max(0.15, total_rate_mod * cb_scale)

            if self._supports_multipath() and eff_weights:
                chosen_tuple = self._scheduler.select_next(eff_weights)
                chosen_path = list(chosen_tuple) if chosen_tuple else list(self.current_path)
            else:
                chosen_path = list(self.current_path)

            _cpt = tuple(chosen_path)
            if self.datagram_order == "equalized" and eff_weights and len(eff_weights) > 1:
                tot_w = max(1e-9, sum(eff_weights.values()))
                # Only use RxTS min_owd_win when ALL active paths share that exact clock-offset basis!
                raw_meta = {pt: self._cbr_path_delay_est(pt, use_rx_ts=False) for pt in eff_weights}
                active_pts = [pt for pt, w in eff_weights.items() if (w / tot_w) >= 0.03]
                all_ver = bool(active_pts) and all(raw_meta[pt][2] for pt in active_pts)
                all_rx = all_ver and all(raw_meta[pt][3] for pt in active_pts)
                if getattr(self.path_selector, "strict_no_topo_rtt", False):
                    if all_ver:
                        ests = {pt: self._cbr_path_delay_est(pt, use_rx_ts=all_rx) for pt in eff_weights}
                        # v3: equalize total causal OWD (d0 + q) with smooth low-pass holdback
                        max_tot = max(ests[pt][0] + ests[pt][1] for pt in active_pts)
                        d0_p, q_p, _, _ = ests.get(_cpt, self._cbr_path_delay_est(_cpt, use_rx_ts=all_rx))
                        raw_h = max(0.0, min(80.0, max_tot - (d0_p + q_p)))
                        if _cpt not in frozen_hold:
                            frozen_hold[_cpt] = raw_h
                        else:
                            frozen_hold[_cpt] = 0.94 * frozen_hold[_cpt] + 0.06 * raw_h
                        hold_ms = max(0.0, frozen_hold[_cpt])
                    else:
                        hold_ms = 0.0
                else:
                    # legacy v2.1 d0-equalizer semantics
                    ests = {pt: self._cbr_path_delay_est(pt, use_rx_ts=False) for pt in eff_weights}
                    max_d0 = max(ests[pt][0] for pt in active_pts) if active_pts else ests[_cpt][0]
                    d0_p, q_p, _, _ = ests.get(_cpt, self._cbr_path_delay_est(_cpt, use_rx_ts=False))
                    raw_h = max(0.0, min(60.0, max_d0 - d0_p))
                    if _cpt not in frozen_hold:
                        frozen_hold[_cpt] = raw_h
                    elif abs(raw_h - frozen_hold[_cpt]) > 0.5:
                        frozen_hold[_cpt] = 0.98 * frozen_hold[_cpt] + 0.02 * raw_h
                    hold_ms = max(0.0, frozen_hold[_cpt] - min(frozen_hold[_cpt], 0.5 * q_p))
                if _cpt not in eq_queues:
                    st = simpy.Store(self.env)
                    eq_queues[_cpt] = st
                    self.env.process(self._cbr_equalizer_pacer(_cpt, st))
                eq_queues[_cpt].put((now + hold_ms, i, now))
                yield self.env.timeout(eff_inter_ms)
                continue

            pn = self._next_path_seq(_cpt) if self.strict_causal else None
            expiry_ms = self._get_path_expiry_ms(_cpt)
            packet = Packet(
                self.source.node_id,
                self.destination.node_id,
                chosen_path,
                size=self.packet_size_bytes,
                flow_name=self.flow_name,
                loss_callback=self.notify_loss,
                seq_num=i,
                path_seq=pn,
                tx_time_ms=now,
                deadline_ms=self.deadline_ms,
                reply_path_hint=self._get_reply_path_hint(chosen_path),
                path_expiry_ms=expiry_ms,
            )
            packet.creation_time = now
            if self.strict_causal:
                self._in_flight.setdefault(_cpt, {})[pn] = {
                    "tx_ms": now,
                    "stream_seq": i,
                    "size": self.packet_size_bytes,
                    "is_audit": False,
                    "nonce": None,
                }
            if expiry_ms is not None and now > expiry_ms:
                self.expiry_drops += 1
                self.notify_loss(packet)
            else:
                self.source.send_packet(packet)
            self.packets_sent += 1
            self._sent_by_path[_cpt] = self._sent_by_path.get(_cpt, 0) + 1
            if self.metrics_collector:
                self.metrics_collector.record_packet_sent(
                    self.flow_name, now, chosen_path, self.packet_size_bytes
                )
            yield self.env.timeout(eff_inter_ms)
        if eq_queues:
            for st in eq_queues.values():
                st.put(None)
            yield self.env.timeout(100.0)

    def _pull_unassigned_seq(self, offset, num_packets):
        """Pull the *offset*-th unassigned sequence number for lookahead TX-deskew."""
        while self._head_seq in self._sent_ahead:
            self._sent_ahead.remove(self._head_seq)
            self._head_seq += 1
        if self._head_seq >= num_packets:
            return None
        if offset <= 0:
            seq = self._head_seq
            self._head_seq += 1
            while self._head_seq in self._sent_ahead:
                self._sent_ahead.remove(self._head_seq)
                self._head_seq += 1
            return seq
        # Walk forward from _head_seq skipping already-assigned lookahead seqs
        cand = self._head_seq
        skipped = 0
        while cand < num_packets:
            if cand not in self._sent_ahead:
                if skipped == offset:
                    self._sent_ahead.add(cand)
                    return cand
                skipped += 1
            cand += 1
        return None

    def _remaining_unsent(self, num_packets):
        while self._head_seq in self._sent_ahead:
            self._sent_ahead.remove(self._head_seq)
            self._head_seq += 1
        return max(0, num_packets - self._head_seq - len(self._sent_ahead))

    def _run_cc(self, num_packets):
        """
        Closed-loop reliable multipath/single-path congestion-controlled sender.
        Supports strictly causal per-path PN loss detection, real reverse-path ACKs,
        rwnd HoL blocking, and pluggable schedulers ('min_rtt', 'blest', 'ecf', 'deskew').
        """
        self._head_seq = 0
        self._sent_ahead = set()
        last_retry_ms = -1e9

        while len(self._delivered_seqs) < num_packets and self.env.now < self._stop_send_ms:
            if self.is_path_down or not self.active_weights:
                if (self.env.now - last_retry_ms) >= 10:
                    self._attempt_path_reselection()
                    last_retry_ms = self.env.now
                if self.is_path_down or not self.active_weights:
                    yield self.env.timeout(10)
                    continue

            rem_unsent = self._remaining_unsent(num_packets)
            has_retx = bool(self._retransmit_queue)
            has_data = has_retx or (rem_unsent > 0)
            if not has_data:
                self._cc_wakeup = self.env.event()
                yield self._cc_wakeup | self.env.timeout(100)
                continue

            # Receive-window (rwnd) HoL blocking check + Opportunistic HoL Rescue (fast-path reinjection)
            rwnd_avail = None
            if self.rwnd_packets is not None:
                rwnd_limit = self._sender_rcv_nxt + int(self.rwnd_packets)
                rwnd_avail = max(0, rwnd_limit - self._head_seq)
                if not has_retx and rwnd_avail <= 0:
                    # Opportunistic HoL Rescue: if the head-of-line seq (_sender_rcv_nxt) is
                    # stranded in-flight on a slower subflow longer than 1.25x min active SRTT
                    # while a faster ready subflow is available, reinject it immediately!
                    rescued = False
                    if (
                        self.strict_causal
                        and getattr(self.path_selector, "fast_retx_routing", False)
                        and len(self.active_weights) > 1
                    ):
                        now_r = self.env.now
                        hol_seq = self._sender_rcv_nxt
                        active_pts = [p for p in self.active_weights if p in self._subflows]
                        min_srtt = min((self._subflows[p].srtt_ms for p in active_pts), default=40.0)
                        ready_pts = [p for p in active_pts if self._subflows[p].can_send(now_r)]
                        if ready_pts and hol_seq not in self._delivered_seqs:
                            if not hasattr(self, "_hol_rescue_ts"):
                                self._hol_rescue_ts = {}
                            last_r = self._hol_rescue_ts.get(hol_seq, -1e9)
                            if (now_r - last_r) >= max(35.0, min_srtt):
                                # Check if hol_seq is in flight on a slower/delayed subflow
                                holder_tx = None
                                holder_pt = None
                                for pt_f, imap in self._in_flight.items():
                                    for rec_f in imap.values():
                                        if rec_f.get("stream_seq") == hol_seq:
                                            if holder_tx is None or rec_f["tx_ms"] < holder_tx:
                                                holder_tx = rec_f["tx_ms"]
                                                holder_pt = pt_f
                                fast_pt = min(
                                    ready_pts,
                                    key=lambda p: self._cc_scheduler.arrival_horizon_ms(self._subflows[p], now_r),
                                )
                                if (
                                    holder_tx is not None
                                    and holder_pt != fast_pt
                                    and (now_r - holder_tx) >= max(25.0, 1.25 * min_srtt)
                                ):
                                    self._hol_rescue_ts[hol_seq] = now_r
                                    if hol_seq not in self._retransmit_set:
                                        self._retransmit_queue.appendleft(hol_seq)
                                        self._retransmit_set.add(hol_seq)
                                        has_retx = True
                                        rescued = True
                    if not rescued:
                        t0 = self.env.now
                        self._cc_wakeup = self.env.event()
                        yield self._cc_wakeup | self.env.timeout(20)
                        if self.metrics_collector:
                            self.metrics_collector.record_rwnd_stall(self.flow_name, self.env.now - t0)
                        continue

            now = self.env.now
            # Apply optional active lock-in pacing modulation to each subflow
            if hasattr(self.path_selector, "get_pacing_mod_factor"):
                host_id = self.source.node_id
                for pt in self.active_weights:
                    sf_m = self._subflows.get(pt)
                    if sf_m is not None:
                        sf_m.pacing_mod_factor = float(
                            self.path_selector.get_pacing_mod_factor(host_id, pt, now)
                        )

            active_tuples = [p for p in self.active_weights if p in self._subflows]
            ready = [p for p in active_tuples if self._subflows[p].can_send(now)]

            if not ready:
                min_wait = min(
                    (self._subflows[p].time_until_ready(now) for p in active_tuples),
                    default=50.0,
                )
                wait_ms = min(min_wait if min_wait < 1e9 else 50.0, 50.0)
                wait_ms = max(wait_ms, 0.0005)
                self._cc_wakeup = self.env.event()
                yield self._cc_wakeup | self.env.timeout(wait_ms)
                continue

            active_sfs = [self._subflows[p] for p in active_tuples]
            lookahead_offset = 0
            if len(active_sfs) == 1:
                chosen_tuple = ready[0]
            else:
                chosen_tuple, lookahead_offset = self._cc_scheduler.choose_subflow_and_offset(
                    now_ms=now,
                    active_subflows=active_sfs,
                    ready_paths=ready,
                    remaining_unsent=rem_unsent + (1 if has_retx else 0),
                    rwnd_avail_pkts=rwnd_avail,
                )
                if chosen_tuple is None:
                    # Scheduler (BLEST / ECF / Deskew) elected to wait for a faster subflow
                    self._cc_wakeup = self.env.event()
                    yield self._cc_wakeup | self.env.timeout(10.0)
                    continue

            if self._retransmit_queue:
                seq = self._retransmit_queue.popleft()
                self._retransmit_set.discard(seq)
                if seq in self._delivered_seqs:
                    continue
                # Causal Partial-Reliability Deadline Skip (C2 Real-Time Media):
                # 1. Honestly record the abandoned expired frame as a deadline miss in metrics!
                # 2. Deliver the FORWARD-TSN / RESET_STREAM_AT skip notification causally after 1 RTT
                #    (zero 0ms telepathy between sender and receiver!).
                if (
                    self.deadline_ms is not None
                    and getattr(self.path_selector, "skip_expired_retx", False)
                    and seq in self._seq_creation_time
                    and (now - self._seq_creation_time[seq]) >= float(self.deadline_ms)
                ):
                    self._delivered_seqs.add(seq)
                    if self.metrics_collector and hasattr(self.metrics_collector, "record_deadline_miss"):
                        self.metrics_collector.record_deadline_miss(self.flow_name)
                    skip_rtt = min((sf.srtt_ms for sf in active_sfs), default=40.0)
                    def _causal_forward_tsn(s_skip=seq, d_ms=skip_rtt):
                        yield self.env.timeout(max(2.0, 0.5 * d_ms))
                        self._rx_delivered_set.add(s_skip)
                        while self._rx_rcv_nxt in self._rx_delivered_set:
                            self._rx_rcv_nxt += 1
                        ack_frontier = self._rx_rcv_nxt
                        yield self.env.timeout(max(2.0, 0.5 * d_ms))
                        if ack_frontier > self._sender_rcv_nxt:
                            self._sender_rcv_nxt = ack_frontier
                        self._signal_cc_wakeup()
                    self.env.process(_causal_forward_tsn())
                    continue
                is_retx = True
                # Route retransmissions over the lowest-horizon ready subflow for fast recovery
                if len(ready) > 1 and getattr(self.path_selector, "fast_retx_routing", False):
                    chosen_tuple = min(
                        ready, key=lambda p: self._cc_scheduler.arrival_horizon_ms(self._subflows[p], now)
                    )
            else:
                seq = self._pull_unassigned_seq(lookahead_offset, num_packets)
                if seq is None:
                    self._cc_wakeup = self.env.event()
                    yield self._cc_wakeup | self.env.timeout(20.0)
                    continue
                is_retx = False
                if seq not in self._seq_creation_time:
                    self._seq_creation_time[seq] = now

            chosen_path = list(chosen_tuple)
            sf = self._subflows[chosen_tuple]
            sf.on_send(now)

            pn = self._next_path_seq(chosen_tuple) if self.strict_causal else None
            expiry_ms = self._get_path_expiry_ms(chosen_tuple)
            packet = Packet(
                self.source.node_id,
                self.destination.node_id,
                chosen_path,
                size=self.packet_size_bytes,
                flow_name=self.flow_name,
                loss_callback=self.notify_loss,
                seq_num=seq,
                is_retransmit=is_retx,
                path_seq=pn,
                tx_time_ms=now,
                deadline_ms=self.deadline_ms,
                reply_path_hint=self._get_reply_path_hint(chosen_path),
                path_expiry_ms=expiry_ms,
            )
            # Preserve true original application creation_time across retransmissions!
            packet.creation_time = self._seq_creation_time.get(seq, now)
            if self.strict_causal:
                self._in_flight.setdefault(chosen_tuple, {})[pn] = {
                    "tx_ms": now,
                    "stream_seq": seq,
                    "size": self.packet_size_bytes,
                    "is_audit": False,
                    "nonce": None,
                }
            if expiry_ms is not None and now > expiry_ms:
                self.expiry_drops += 1
                self.notify_loss(packet)
            else:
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

    def _choose_reverse_path(self, forward_path, reply_path_hint=None):
        """Choose reverse path for real wire ACK packets."""
        if self.reverse_path_policy == "cleanest":
            if reply_path_hint:
                return list(reversed(reply_path_hint))
            # Strictly causal receiver-side cleanest path among paths seen within 2s
            now = self.env.now
            fresh = [
                p for p, ts in self._rx_path_last_seen_ms.items()
                if (now - ts) <= 2000.0
            ]
            if fresh:
                best = min(fresh, key=lambda p: self._rx_path_owd_ewma.get(p, 1e9))
                return list(reversed(best))
        if self.reverse_path_policy == "shortest" and hasattr(self.path_selector, "path_store"):
            cands = self.path_selector.path_store.get(
                (self.source.isd_as, self.destination.isd_as), []
            )
            if cands:
                best = min(cands, key=lambda p: self._base_one_way_ms(p))
                return list(reversed(best))
        return list(reversed(forward_path))

    def _enqueue_retransmit(self, seq_num):
        if (
            seq_num is not None
            and seq_num not in self._delivered_seqs
            and seq_num not in self._retransmit_set
        ):
            self._retransmit_set.add(seq_num)
            self._retransmit_queue.append(seq_num)

    def _call_selector_feedback(
        self, path_list, latency, is_loss, packet_size, ecn_marked=False,
        rtt_ms=None, rel_owd_ms=None, tx_time_ms=None, rx_time_ms=None,
    ):
        if not hasattr(self.path_selector, "update_path_feedback"):
            return
        try:
            self.path_selector.update_path_feedback(
                path_list,
                latency,
                is_loss=is_loss,
                packet_size=packet_size,
                host=self.source.node_id,
                ecn_marked=ecn_marked,
                rtt_ms=rtt_ms,
                rel_owd_ms=rel_owd_ms,
                tx_time_ms=tx_time_ms,
                rx_time_ms=rx_time_ms,
            )
        except TypeError:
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

    def _declare_causal_loss(self, p_tuple, pn, meta, now_ms, is_timeout=False):
        """Process a strictly causal per-path packet loss (from PN gap or PTO timeout)."""
        sf = self._subflows.get(p_tuple)
        if meta.get("is_shadow_probe"):
            if is_timeout and hasattr(self.path_selector, "on_shadow_probe_timeout"):
                self.path_selector.on_shadow_probe_timeout(
                    self.source.node_id, p_tuple, meta.get("nonce"), now_ms
                )
            return
        if meta.get("is_audit"):
            if is_timeout and hasattr(self.path_selector, "on_audit_timeout"):
                self.path_selector.on_audit_timeout(
                    self.source.node_id, p_tuple, meta.get("nonce"), now_ms
                )
            return

        if sf is not None:
            sf.on_loss(now_ms)
        if self.transport_mode == "cc":
            self._enqueue_retransmit(meta.get("stream_seq"))

        self._path_consec_losses[p_tuple] = self._path_consec_losses.get(p_tuple, 0) + 1
        if is_timeout:
            self._path_consec_ptos[p_tuple] = self._path_consec_ptos.get(p_tuple, 0) + 1
        self._call_selector_feedback(
            list(p_tuple),
            0.0,
            is_loss=True,
            packet_size=meta.get("size", self.packet_size_bytes),
            tx_time_ms=meta.get("tx_ms"),
        )
        if hasattr(self.path_selector, "on_causal_loss_hook"):
            self.path_selector.on_causal_loss_hook(
                self.source.node_id,
                p_tuple,
                now_ms,
                tx_time_ms=meta.get("tx_ms"),
                packet_size=meta.get("size", self.packet_size_bytes),
                is_timeout=is_timeout,
                app_instance=self,
            )
        self._recheck_overflow_caps()
        self._signal_cc_wakeup()

    def _ack_receive_handler(self):
        """Process real reverse-path ACK / receiver-feedback packets arriving at the sender."""
        ack_queue = self.source.get_ack_queue(self.flow_name)
        while True:
            ack = yield ack_queue.get()
            now = self.env.now
            p_tuple = tuple(ack.ack_path) if ack.ack_path is not None else None
            if p_tuple is None:
                continue

            rtt_ms = max(1.0, now - ack.tx_time_ms)
            rel_owd_ms = ack.rx_time_ms - ack.tx_time_ms
            fwd_latency = max(1.0, rel_owd_ms)

            if ack.ack_rcv_nxt is not None:
                self._sender_rcv_nxt = max(self._sender_rcv_nxt, int(ack.ack_rcv_nxt))

            # Update CBR RTT/RTTVAR tracker for causal PTO computation
            if p_tuple not in self._cbr_path_srtt:
                self._cbr_path_srtt[p_tuple] = rtt_ms
                self._cbr_path_rttvar[p_tuple] = rtt_ms * 0.25
            else:
                self._cbr_path_rttvar[p_tuple] = (
                    0.75 * self._cbr_path_rttvar[p_tuple]
                    + 0.25 * abs(self._cbr_path_srtt[p_tuple] - rtt_ms)
                )
                self._cbr_path_srtt[p_tuple] = 0.875 * self._cbr_path_srtt[p_tuple] + 0.125 * rtt_ms

            self._path_last_ack_ms[p_tuple] = now
            self._path_consec_losses[p_tuple] = 0
            self._path_consec_ptos[p_tuple] = 0

            # Clear ACKed packet(s) from per-path in-flight map
            inflight_map = self._in_flight.setdefault(p_tuple, {})
            acked_pns = ack.payload if isinstance(ack.payload, (list, tuple)) else [ack.ack_path_seq]
            highest_acked = ack.ack_highest_path_seq
            for apn in acked_pns:
                if apn is None:
                    continue
                meta = inflight_map.pop(apn, None)
                if highest_acked is None or apn > highest_acked:
                    highest_acked = apn
                if meta is not None and meta.get("stream_seq") is not None:
                    self._delivered_seqs.add(meta["stream_seq"])
                if meta is not None and meta.get("is_shadow_probe"):
                    if hasattr(self.path_selector, "on_shadow_probe_ack"):
                        pair_bw_mbps = None
                        disp = getattr(ack, "ack_pair_disp_ms", None)
                        psz = meta.get("pair_size", 0)
                        if disp is not None and disp > 1e-4 and psz > 0:
                            pair_bw_mbps = (psz * 8.0) / (disp * 1000.0)
                        promote = self.path_selector.on_shadow_probe_ack(
                            self.source.node_id,
                            p_tuple,
                            meta.get("nonce"),
                            now,
                            rtt_ms,
                            rel_owd_ms=rel_owd_ms,
                            ecn_marked=bool(ack.ack_ecn_ce),
                            pair_bw_mbps=pair_bw_mbps,
                        )
                        if promote:
                            self._refresh_selection()
                elif meta is not None and meta.get("is_audit"):
                    if hasattr(self.path_selector, "on_audit_ack"):
                        self.path_selector.on_audit_ack(
                            self.source.node_id, p_tuple, meta.get("nonce"), now, rtt_ms
                        )
            if ack.ack_stream_seq is not None:
                self._delivered_seqs.add(ack.ack_stream_seq)

            if ack.is_audit:
                self._signal_cc_wakeup()
                continue

            sf = self._subflows.get(p_tuple)
            if sf is not None:
                active_sfs = [self._subflows[p] for p in self.active_weights if p in self._subflows]
                coupled_sfs = None
                coupling_w = None
                if hasattr(self.path_selector, "get_coupling_weights"):
                    coupling_w = self.path_selector.get_coupling_weights(
                        p_tuple, active_sfs, app_instance=self
                    )
                elif hasattr(self.path_selector, "get_coupled_peers"):
                    coupled_sfs = self.path_selector.get_coupled_peers(
                        p_tuple, active_sfs, app_instance=self
                    )
                sf.on_ack(
                    now,
                    rtt_ms,
                    ecn_marked=bool(ack.ack_ecn_ce),
                    packet_size=self.packet_size_bytes,
                    all_subflows=active_sfs,
                    coupled_subflows=coupled_sfs,
                    coupling_weights=coupling_w,
                    rel_owd_ms=rel_owd_ms,
                )

            n_acked_data = max(1, sum(1 for apn in acked_pns if apn is not None)) if self.transport_mode == "cbr" else 1
            for _ in range(n_acked_data):
                self._call_selector_feedback(
                    list(p_tuple),
                    fwd_latency,
                    is_loss=False,
                    packet_size=self.packet_size_bytes,
                    ecn_marked=bool(ack.ack_ecn_ce),
                    rtt_ms=rtt_ms,
                    rel_owd_ms=rel_owd_ms,
                    tx_time_ms=ack.tx_time_ms,
                    rx_time_ms=ack.rx_time_ms,
                )

            # RFC 9002 per-path causal loss detection (packet threshold = 3 OR time threshold = 1.125*RTT)
            if highest_acked is not None and inflight_map:
                time_thresh = 1.125 * max(rtt_ms, sf.srtt_ms if sf is not None else self._cbr_path_srtt[p_tuple])
                lost_pns = [
                    pn for pn, meta in inflight_map.items()
                    if (pn + 3 <= highest_acked) or ((now - meta["tx_ms"]) >= time_thresh and pn < highest_acked)
                ]
                for pn in sorted(lost_pns):
                    meta = inflight_map.pop(pn, None)
                    if meta is not None:
                        self._declare_causal_loss(p_tuple, pn, meta, now, is_timeout=False)

            if hasattr(self.path_selector, "on_causal_ack_hook"):
                self.path_selector.on_causal_ack_hook(self.source.node_id, p_tuple, now, app_instance=self)

            self._recheck_overflow_caps()
            self._signal_cc_wakeup()

    def _pto_watchdog(self):
        """Strictly causal per-path PTO silence & timeout watchdog (works with 0% SCMP)."""
        while not self.finished:
            yield self.env.timeout(20.0)
            now = self.env.now
            triggered_silence = []
            for p_tuple, inflight_map in list(self._in_flight.items()):
                if not inflight_map:
                    continue
                sf = self._subflows.get(p_tuple)
                if sf is not None:
                    pto = sf.pto_ms()
                else:
                    srtt = self._cbr_path_srtt.get(p_tuple, 2.0 * self._base_one_way_ms(list(p_tuple)))
                    rvar = self._cbr_path_rttvar.get(p_tuple, srtt * 0.25)
                    pto = max(50.0, srtt + max(4.0 * rvar, 15.0) + 25.0)

                expired = [pn for pn, meta in inflight_map.items() if (now - meta["tx_ms"]) >= pto]
                if not expired:
                    continue
                for pn in sorted(expired):
                    meta = inflight_map.pop(pn, None)
                    if meta is not None:
                        self._declare_causal_loss(p_tuple, pn, meta, now, is_timeout=True)

                # Detect causal path silence (e.g., silent link cut with SCMP disabled).
                # Require consecutive PTO timeouts AND complete ACK silence >= max(2*PTO, 250ms)
                # so congested drop-tail links (which still deliver ACKs) are NEVER quarantined!
                last_ack = self._path_last_ack_ms.get(p_tuple, -1e9)
                silence_thresh = max(2.0 * pto, 250.0)
                if (
                    self._path_consec_ptos.get(p_tuple, 0) >= 4
                    and (now - last_ack) >= silence_thresh
                    and p_tuple in self.active_weights
                ):
                    triggered_silence.append(p_tuple)

            for p_tuple in triggered_silence:
                self.causal_failover_events.append((now, p_tuple))
                if hasattr(self.path_selector, "on_path_silence"):
                    self.path_selector.on_path_silence(
                        self.source.node_id, p_tuple, now, app_instance=self
                    )
                    self._attempt_path_reselection()

    def receive_handler(self):
        flow_queue = self.destination.get_incoming_queue(self.flow_name)
        while True:
            packet = yield flow_queue.get()

            if getattr(packet, "is_beacon", False):
                continue
            if getattr(packet, "flow_name", None) not in (None, self.flow_name):
                continue

            now = self.env.now
            p_tuple = tuple(packet.path)
            rel_owd_rx = now - packet.tx_time_ms
            self._rx_path_last_seen_ms[p_tuple] = now
            prev_owd = self._rx_path_owd_ewma.get(p_tuple)
            self._rx_path_owd_ewma[p_tuple] = (
                rel_owd_rx if prev_owd is None else (0.8 * prev_owd + 0.2 * rel_owd_rx)
            )

            # Continuity audit / shadow probe packet: echo reverse ACK without affecting data metrics
            if getattr(packet, "is_audit", False):
                pair_id = getattr(packet, "probe_pair_id", None)
                pair_disp_ms = None
                if pair_id is not None:
                    if getattr(packet, "probe_pair_idx", 0) == 0:
                        self._rx_probe_pair_first_ms[pair_id] = now
                        continue
                    t_first = self._rx_probe_pair_first_ms.pop(pair_id, None)
                    if t_first is not None and now > t_first:
                        pair_disp_ms = now - t_first
                rev_path = self._choose_reverse_path(
                    packet.path, reply_path_hint=getattr(packet, "reply_path_hint", None)
                )
                ack_pkt = Packet(
                    source=self.destination.node_id,
                    destination=self.source.node_id,
                    path=rev_path,
                    size=64,
                    flow_name=self.flow_name,
                    is_ack=True,
                    tx_time_ms=packet.tx_time_ms,
                    rx_time_ms=now,
                    ack_path=p_tuple,
                    ack_path_seq=packet.path_seq,
                    ack_highest_path_seq=packet.path_seq,
                    ack_ecn_ce=bool(getattr(packet, "ecn_marked", False)),
                    ack_rcv_nxt=self._rx_rcv_nxt,
                    is_audit=True,
                    is_shadow_probe=bool(getattr(packet, "is_shadow_probe", False)),
                    ack_pair_disp_ms=pair_disp_ms,
                    audit_nonce=packet.audit_nonce,
                )
                self.destination.send_packet(ack_pkt)
                continue

            latency = now - packet.creation_time
            self.results["latencies"].append(latency)
            seq_num = getattr(packet, "seq_num", None)
            if seq_num is not None:
                self._rx_delivered_set.add(seq_num)
                while self._rx_rcv_nxt in self._rx_delivered_set:
                    self._rx_rcv_nxt += 1

            if self.metrics_collector:
                self.metrics_collector.record_packet_received(
                    self.flow_name,
                    now,
                    latency,
                    packet_size=packet.size,
                    seq_num=seq_num,
                    creation_time=packet.creation_time,
                    deadline_ms=getattr(packet, "deadline_ms", None),
                )

            if self.strict_causal:
                pn = packet.path_seq
                prev_hi = self._rx_highest_pn.get(p_tuple, -1)
                gap_seen = (pn is not None and prev_hi >= 0 and pn > prev_hi + 1)
                if pn is not None and pn > prev_hi:
                    self._rx_highest_pn[p_tuple] = pn
                pend = self._rx_pending_acks.setdefault(p_tuple, [])
                if pn is not None:
                    pend.append(pn)

                should_ack = (
                    self.transport_mode == "cc"
                    or gap_seen
                    or bool(getattr(packet, "ecn_marked", False))
                    or len(pend) >= self.cbr_ack_every
                )
                if should_ack:
                    rev_path = self._choose_reverse_path(
                        packet.path, reply_path_hint=getattr(packet, "reply_path_hint", None)
                    )
                    ack_pkt = Packet(
                        source=self.destination.node_id,
                        destination=self.source.node_id,
                        path=rev_path,
                        payload=tuple(pend),
                        size=64,
                        flow_name=self.flow_name,
                        is_ack=True,
                        tx_time_ms=packet.tx_time_ms,
                        rx_time_ms=now,
                        ack_path=p_tuple,
                        ack_path_seq=pn,
                        ack_stream_seq=seq_num,
                        ack_highest_path_seq=self._rx_highest_pn.get(p_tuple, pn),
                        ack_ecn_ce=bool(getattr(packet, "ecn_marked", False)),
                        ack_rcv_nxt=self._rx_rcv_nxt,
                    )
                    pend.clear()
                    self.destination.send_packet(ack_pkt)
            elif self.transport_mode == "cc":
                self.env.process(
                    self._deliver_ack_after_reverse_delay(
                        packet.path,
                        packet.creation_time,
                        packet.size,
                        getattr(packet, "ecn_marked", False),
                        seq_num,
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
                print(f"[{now:.2f}] App {self.app_id}: Received packet/ACK after {latency:.2f}ms")

    def notify_loss(self, packet):
        self.results["packet_loss"] += 1
        if self.metrics_collector:
            self.metrics_collector.record_packet_loss(self.flow_name, sim_time=self.env.now)

        # In strict_causal mode, router drops NEVER inform the sender directly:
        # loss is inferred purely from per-path PN gaps on wire ACKs or PTO timeouts.
        if self.strict_causal:
            return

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
        Reactive SCMP External Interface Down callback received at this host.
        If the selector implements zero-trust advisory handling (`on_scmp_advisory`),
        it audits the interface before quarantining; otherwise uses direct revocation.
        """
        if self.finished:
            return
        if getattr(self.path_selector, "enable_scmp_interface_invalidation", True) is False:
            return
        now = self.env.now
        if hasattr(self.path_selector, "on_scmp_advisory"):
            divert = self.path_selector.on_scmp_advisory(
                self.source.node_id, a, b, now_ms=now, app_instance=self
            )
            if divert:
                self.scmp_recovery_events.append((now, emit_time_ms, (a, b)))
                self._attempt_path_reselection()
            return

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
