# metrics.py
"""

Tracks:
    - Path Switching Frequency (oscillation count)
    - Transfer Time (time to deliver all packets per flow)
    - Per-flow latency statistics (min, max, avg, median, p95, p99)
    - Per-flow packet loss rate
    - Per-flow throughput
    - Per-path utilization
"""

import re
import time as wall_time
from collections import defaultdict
from collections.abc import Iterable

_SCION_AS_RE = re.compile(r"^(\d+-[0-9a-fA-F:_]+)-")


class MetricsCollector:
    """
    Collects and aggregates simulation metrics across all flows and paths.
    Attach to a Simulation instance to automatically gather data.
    """

    def __init__(self, topology=None, enable_timeseries=False, timeseries_bin_ms=200.0):
        self.topology = topology
        self.enable_timeseries = enable_timeseries
        self.timeseries_bin_ms = float(timeseries_bin_ms)
        self.ts_bytes_received = defaultdict(int)
        self.ts_packets_lost = defaultdict(int)
        self.flow_ts_bytes = defaultdict(lambda: defaultdict(int))
        self.flow_ts_latencies = defaultdict(lambda: defaultdict(list))
        self.ts_packets_sent = defaultdict(int)
        # --- Per-flow tracking ---
        # flow_name -> list of latencies (ms)
        self.flow_latencies = defaultdict(list)
        # flow_name -> count of lost packets
        self.flow_packet_loss = defaultdict(int)
        # flow_name -> count of sent packets
        self.flow_packets_sent = defaultdict(int)
        # flow_name -> count of received packets
        self.flow_packets_received = defaultdict(int)
        # flow_name -> bytes sent / received
        self.flow_bytes_sent = defaultdict(int)
        self.flow_bytes_received = defaultdict(int)
        # flow_name -> sequence tracking for packet reordering & reliable delivery
        self.flow_max_seq = {}
        self.flow_reordered_packets = defaultdict(int)
        self.flow_unique_seqs_delivered = defaultdict(set)
        self.flow_retransmissions = defaultdict(int)
        self.flow_target_packets = {}
        self.flow_completion_time = {}
        # Application-level in-order delivery & reorder buffer metrics
        self.flow_rcv_nxt = defaultdict(int)
        self.flow_ooo_buffer = defaultdict(dict)       # flow_name -> {seq_num: creation_time}
        self.flow_app_latencies = defaultdict(list)    # in-order delivery latency (sim_time - creation_time)
        self.flow_reorder_depths = defaultdict(list)   # OOO buffer occupancy samples
        self.flow_rwnd_stall_ms = defaultdict(float)
        self.flow_deadline_total = defaultdict(int)
        self.flow_deadline_misses = defaultdict(int)
        self.all_app_latencies = []
        # flow_name -> first packet send time (sim ms)
        self.flow_start_time = {}
        # flow_name -> last packet receive time (sim ms)
        self.flow_end_time = {}
        # flow_name -> list of (sim_time, path_tuple) to track switches
        self.flow_path_history = defaultdict(list)

        # --- Per-path & per-link tracking ---
        # path_tuple -> total packets forwarded
        self.path_packet_count = defaultdict(int)
        # path_tuple -> total bytes forwarded
        self.path_bytes = defaultdict(int)
        # (from_node, to_node) -> {flow_name -> bytes_sent}
        self.link_flow_bytes = defaultdict(lambda: defaultdict(int))
        # (from_node, to_node) -> total bytes across inter-AS links only
        self.inter_as_link_bytes = defaultdict(int)

        # --- Global tracking ---
        self.all_latencies = []
        self.total_packets_sent = 0
        self.total_packets_received = 0
        self.total_packets_lost = 0
        self.total_bytes_sent = 0
        self.total_bytes_received = 0
        self.total_reordered_packets = 0

        # Wall-clock timing
        self._wall_start = None
        self._wall_end = None

    def start_collection(self):
        """Mark the start of metrics collection (wall-clock)."""
        self._wall_start = wall_time.time()

    def stop_collection(self):
        """Mark the end of metrics collection (wall-clock)."""
        self._wall_end = wall_time.time()

    # ---- Recording methods (called during simulation) ----

    def record_flow_target(self, flow_name, target_packets):
        """Record the target number of unique data packets for FCT tracking."""
        self.flow_target_packets[flow_name] = int(target_packets)

    def record_retransmission(self, flow_name):
        """Record a transport-layer retransmission."""
        self.flow_retransmissions[flow_name] += 1

    def record_packet_sent(self, flow_name, sim_time, path, packet_size=1500):
        """Record a packet being sent."""
        if isinstance(sim_time, str) and not self._is_path_like(path):
            # Legacy call signature: (flow_name, app_name, sim_time)
            sim_time, path = path, []

        if not isinstance(sim_time, (int, float)):
            sim_time = 0

        if not self._is_path_like(path):
            path = []

        self.flow_packets_sent[flow_name] += 1
        self.flow_bytes_sent[flow_name] += packet_size
        self.total_packets_sent += 1
        self.total_bytes_sent += packet_size
        if self.enable_timeseries:
            b = int(sim_time // self.timeseries_bin_ms)
            self.ts_packets_sent[b] += 1

        path_tuple = tuple(path)
        if path_tuple:
            self.path_packet_count[path_tuple] += 1
            self.path_bytes[path_tuple] += packet_size

            for from_node, to_node in zip(path_tuple[:-1], path_tuple[1:]):
                self.link_flow_bytes[(from_node, to_node)][flow_name] += packet_size
                if self._extract_as(from_node) != self._extract_as(to_node):
                    self.inter_as_link_bytes[(from_node, to_node)] += packet_size

        if flow_name not in self.flow_start_time:
            self.flow_start_time[flow_name] = sim_time

    def record_rwnd_stall(self, flow_name, duration_ms):
        """Record sender-side receive-window (HoL) stall duration."""
        self.flow_rwnd_stall_ms[flow_name] += max(0.0, float(duration_ms))

    def record_packet_received(self, flow_name, sim_time, latency, packet_size=1500, seq_num=None,
                               creation_time=None, deadline_ms=None):
        """Record a packet being received."""
        if isinstance(sim_time, str) and packet_size is not None:
            # Legacy call signature: (flow_name, app_name, sim_time, latency)
            sim_time, latency = latency, packet_size
            packet_size = 1500

        if not isinstance(sim_time, (int, float)):
            sim_time = 0
        if not isinstance(latency, (int, float)):
            latency = 0
        if packet_size is None:
            packet_size = 1500

        self.flow_latencies[flow_name].append(latency)
        self.flow_packets_received[flow_name] += 1
        self.flow_bytes_received[flow_name] += packet_size
        self.flow_end_time[flow_name] = max(self.flow_end_time.get(flow_name, 0), sim_time)
        self.total_packets_received += 1
        self.total_bytes_received += packet_size
        self.all_latencies.append(latency)
        if seq_num is not None:
            is_first_arrival = seq_num not in self.flow_unique_seqs_delivered[flow_name]
            self.flow_unique_seqs_delivered[flow_name].add(seq_num)
            target = self.flow_target_packets.get(flow_name)
            if (
                target is not None
                and flow_name not in self.flow_completion_time
                and len(self.flow_unique_seqs_delivered[flow_name]) >= target
            ):
                start = self.flow_start_time.get(flow_name, sim_time)
                self.flow_completion_time[flow_name] = max(0.0, sim_time - start)
        else:
            is_first_arrival = True

        if self.enable_timeseries:
            b = int(sim_time // self.timeseries_bin_ms)
            if is_first_arrival:
                self.ts_bytes_received[b] += packet_size
                self.flow_ts_bytes[flow_name][b] += packet_size
            self.flow_ts_latencies[flow_name][b].append(latency)

        if deadline_ms is not None and is_first_arrival:
            self.flow_deadline_total[flow_name] += 1
            if latency > deadline_ms:
                self.flow_deadline_misses[flow_name] += 1

        if seq_num is not None:
            prev_max = self.flow_max_seq.get(flow_name)
            if prev_max is None or seq_num > prev_max:
                self.flow_max_seq[flow_name] = seq_num
            elif seq_num < prev_max:
                self.flow_reordered_packets[flow_name] += 1
                self.total_reordered_packets += 1

            # In-order application reassembly tracking (for HoL / reorder-depth metrics)
            if is_first_arrival:
                c_time = (sim_time - latency) if creation_time is None else creation_time
                rcv_nxt = self.flow_rcv_nxt[flow_name]
                if seq_num >= rcv_nxt:
                    ooo = self.flow_ooo_buffer[flow_name]
                    ooo[seq_num] = c_time
                    while rcv_nxt in ooo:
                        ct = ooo.pop(rcv_nxt)
                        app_lat = max(0.0, sim_time - ct)
                        self.flow_app_latencies[flow_name].append(app_lat)
                        self.all_app_latencies.append(app_lat)
                        rcv_nxt += 1
                    self.flow_rcv_nxt[flow_name] = rcv_nxt
                    self.flow_reorder_depths[flow_name].append(len(ooo))

    def record_packet_loss(self, flow_name, sim_time=None):
        """Record a packet loss."""
        self.flow_packet_loss[flow_name] += 1
        self.total_packets_lost += 1
        if self.enable_timeseries and sim_time is not None:
            b = int(sim_time // self.timeseries_bin_ms)
            self.ts_packets_lost[b] += 1

    def get_timeseries(self):
        """Return binned time-series [(t_ms, goodput_mbps, lost_pkts, sent_pkts)]."""
        if not self.enable_timeseries:
            return []
        bins = set(self.ts_bytes_received.keys()) | set(self.ts_packets_lost.keys()) | set(self.ts_packets_sent.keys())
        if not bins:
            return []
        lo, hi = min(bins), max(bins)
        out = []
        for b in range(lo, hi + 1):
            t_ms = round(b * self.timeseries_bin_ms, 2)
            gp_mbps = (self.ts_bytes_received.get(b, 0) * 8.0) / (self.timeseries_bin_ms * 1000.0)
            out.append({
                "t_ms": t_ms,
                "goodput_mbps": round(gp_mbps, 4),
                "lost_packets": self.ts_packets_lost.get(b, 0),
                "sent_packets": self.ts_packets_sent.get(b, 0),
            })
        return out

    def record_path_switch(self, flow_name, sim_time, new_path):
        """Record a path switch event."""
        path_tuple = tuple(new_path)
        history = self.flow_path_history[flow_name]

        # Only record if the path actually changed
        if not history or history[-1][1] != path_tuple:
            history.append((sim_time, path_tuple))

    # ---- Aggregation methods (called after simulation) ----

    def get_window_goodput_mbps(self, flow_name, t_start_ms, t_end_ms):
        """Steady-state goodput (Mbps) strictly over [t_start_ms, t_end_ms) using timeseries bins."""
        if not self.enable_timeseries or t_end_ms <= t_start_ms:
            return 0.0
        b0 = int(t_start_ms // self.timeseries_bin_ms)
        b1 = int(t_end_ms // self.timeseries_bin_ms)
        bins = self.flow_ts_bytes.get(flow_name, {})
        tot_b = sum(v for b, v in bins.items() if b0 <= b < b1)
        dur_ms = max(1.0, (b1 - b0) * self.timeseries_bin_ms)
        return (tot_b * 8.0) / (dur_ms * 1000.0)

    def get_window_latency_p95_ms(self, flow_name, t_start_ms, t_end_ms):
        if not self.enable_timeseries or t_end_ms <= t_start_ms:
            return 0.0
        b0 = int(t_start_ms // self.timeseries_bin_ms)
        b1 = int(t_end_ms // self.timeseries_bin_ms)
        bins = self.flow_ts_latencies.get(flow_name, {})
        vals = []
        for b, arr in bins.items():
            if b0 <= b < b1:
                vals.extend(arr)
        if not vals:
            return 0.0
        vals.sort()
        return float(vals[min(len(vals) - 1, int(0.95 * len(vals)))])

    def get_flow_stats(self, flow_name):
        """Get comprehensive statistics for a single flow."""
        latencies = self.flow_latencies.get(flow_name, [])
        sent = self.flow_packets_sent.get(flow_name, 0)
        received = self.flow_packets_received.get(flow_name, 0)
        lost = self.flow_packet_loss.get(flow_name, 0)
        bytes_sent = self.flow_bytes_sent.get(flow_name, 0)
        bytes_received = self.flow_bytes_received.get(flow_name, 0)
        reordered = self.flow_reordered_packets.get(flow_name, 0)
        retransmissions = self.flow_retransmissions.get(flow_name, 0)
        unique_delivered = len(self.flow_unique_seqs_delivered.get(flow_name, set()))
        target = self.flow_target_packets.get(flow_name)
        fct_ms = self.flow_completion_time.get(flow_name)
        completed = fct_ms is not None
        start = self.flow_start_time.get(flow_name, 0)
        end = self.flow_end_time.get(flow_name, 0)

        transfer_time = fct_ms if fct_ms is not None else (end - start if end > start else 0)
        loss_rate = (lost / sent * 100) if sent > 0 else 0
        # For reliable CC transfers, useful goodput counts unique payload bytes delivered.
        useful_bytes = (
            unique_delivered * (bytes_received / received)
            if (target is not None and received > 0 and unique_delivered > 0)
            else bytes_received
        )
        goodput_mbps = (useful_bytes * 8 / (transfer_time * 1000)) if transfer_time > 0 else 0
        offered_rate_mbps = (bytes_sent * 8 / (transfer_time * 1000)) if transfer_time > 0 else 0
        reordering_rate = (reordered / received * 100) if received > 0 else 0
        unaccounted = max(0, sent - received - lost)

        stats = {
            "packets_sent": sent,
            "packets_received": received,
            "packets_lost": lost,
            "packets_unaccounted": unaccounted,
            "retransmissions": retransmissions,
            "unique_packets_delivered": unique_delivered,
            "completed": completed,
            "fct_ms": round(fct_ms, 2) if fct_ms is not None else None,
            "loss_rate_percent": round(loss_rate, 4),
            "bytes_sent": bytes_sent,
            "bytes_received": bytes_received,
            "transfer_time_ms": round(transfer_time, 2),
            "throughput_mbps": round(goodput_mbps, 4),
            "goodput_mbps": round(goodput_mbps, 4),
            "offered_rate_mbps": round(offered_rate_mbps, 4),
            "reordered_packets": reordered,
            "reordering_rate_percent": round(reordering_rate, 4),
            "path_switches": self.get_path_switch_count(flow_name),
            "rwnd_stall_ms": round(self.flow_rwnd_stall_ms.get(flow_name, 0.0), 2),
        }

        app_lats = self.flow_app_latencies.get(flow_name, [])
        if app_lats:
            s_app = sorted(app_lats)
            na = len(s_app)
            stats["app_latency_avg_ms"] = round(sum(app_lats) / na, 4)
            stats["app_latency_p95_ms"] = round(s_app[min(na - 1, int(na * 0.95))], 4)
            stats["app_latency_p99_ms"] = round(s_app[min(na - 1, int(na * 0.99))], 4)
        else:
            stats["app_latency_avg_ms"] = 0.0
            stats["app_latency_p95_ms"] = 0.0
            stats["app_latency_p99_ms"] = 0.0

        r_depths = self.flow_reorder_depths.get(flow_name, [])
        if r_depths:
            s_rd = sorted(r_depths)
            stats["reorder_depth_max"] = int(s_rd[-1])
            stats["reorder_depth_p95"] = int(s_rd[min(len(s_rd) - 1, int(len(s_rd) * 0.95))])
        else:
            stats["reorder_depth_max"] = 0
            stats["reorder_depth_p95"] = 0

        d_tot = self.flow_deadline_total.get(flow_name, 0)
        stats["deadline_miss_rate_percent"] = (
            round(self.flow_deadline_misses.get(flow_name, 0) / d_tot * 100.0, 4)
            if d_tot > 0 else 0.0
        )

        if latencies:
            sorted_lat = sorted(latencies)
            n = len(sorted_lat)
            stats.update({
                "latency_min_ms": round(min(latencies), 4),
                "latency_max_ms": round(max(latencies), 4),
                "latency_avg_ms": round(sum(latencies) / n, 4),
                "latency_median_ms": round(sorted_lat[n // 2], 4),
                "latency_p95_ms": round(sorted_lat[int(n * 0.95)], 4),
                "latency_p99_ms": round(sorted_lat[int(n * 0.99)], 4),
                "latency_stddev_ms": round(self._stddev(latencies), 4),
            })
        else:
            stats.update({
                "latency_min_ms": 0,
                "latency_max_ms": 0,
                "latency_avg_ms": 0,
                "latency_median_ms": 0,
                "latency_p95_ms": 0,
                "latency_p99_ms": 0,
                "latency_stddev_ms": 0,
            })

        return stats

    def get_path_switch_count(self, flow_name):
        """Get the number of path switches for a flow (oscillation metric)."""
        history = self.flow_path_history.get(flow_name, [])
        # First entry is initial path selection, so switches = len - 1
        return max(0, len(history) - 1)

    def get_total_path_switches(self):
        """Get total path switches across all flows."""
        total = 0
        for flow_name in self.flow_path_history:
            total += self.get_path_switch_count(flow_name)
        return total

    def get_global_stats(self):
        """Get global simulation statistics."""
        total_sent = self.total_packets_sent
        total_received = self.total_packets_received
        total_lost = self.total_packets_lost
        total_unaccounted = max(0, total_sent - total_received - total_lost)
        loss_rate = (total_lost / total_sent * 100) if total_sent > 0 else 0
        reordering_rate = (self.total_reordered_packets / total_received * 100) if total_received > 0 else 0

        if self.flow_start_time and self.flow_end_time:
            active_span_ms = max(self.flow_end_time.values()) - min(self.flow_start_time.values())
            aggregate_goodput_mbps = (
                (self.total_bytes_received * 8) / (active_span_ms * 1000)
                if active_span_ms > 0 else 0.0
            )
        else:
            aggregate_goodput_mbps = 0.0

        total_retransmissions = sum(self.flow_retransmissions.values())
        fcts = sorted(self.flow_completion_time.values())
        n_targets = len(self.flow_target_packets)
        completion_rate = (len(fcts) / n_targets * 100.0) if n_targets > 0 else 0.0

        stats = {
            "total_packets_sent": total_sent,
            "total_packets_received": total_received,
            "total_packets_lost": total_lost,
            "total_packets_unaccounted": total_unaccounted,
            "total_retransmissions": total_retransmissions,
            "packet_loss_rate_percent": round(loss_rate, 4),
            "total_bytes_sent": self.total_bytes_sent,
            "total_bytes_received": self.total_bytes_received,
            "aggregate_goodput_mbps": round(aggregate_goodput_mbps, 4),
            "total_reordered_packets": self.total_reordered_packets,
            "reordering_rate_percent": round(reordering_rate, 4),
            "total_path_switches": self.get_total_path_switches(),
            "completion_rate_percent": round(completion_rate, 2),
            "fct_avg_ms": round(sum(fcts) / len(fcts), 2) if fcts else 0.0,
            "fct_p95_ms": round(fcts[min(len(fcts) - 1, int(len(fcts) * 0.95))], 2) if fcts else 0.0,
            "fct_p99_ms": round(fcts[min(len(fcts) - 1, int(len(fcts) * 0.99))], 2) if fcts else 0.0,
        }

        if self.all_latencies:
            sorted_lat = sorted(self.all_latencies)
            n = len(sorted_lat)
            stats.update({
                "latency_min_ms": round(min(self.all_latencies), 4),
                "latency_max_ms": round(max(self.all_latencies), 4),
                "latency_avg_ms": round(sum(self.all_latencies) / n, 4),
                "latency_median_ms": round(sorted_lat[n // 2], 4),
                "latency_p95_ms": round(sorted_lat[int(n * 0.95)], 4),
                "latency_p99_ms": round(sorted_lat[int(n * 0.99)], 4),
            })
        else:
            stats.update({
                "latency_min_ms": 0,
                "latency_max_ms": 0,
                "latency_avg_ms": 0,
                "latency_median_ms": 0,
                "latency_p95_ms": 0,
                "latency_p99_ms": 0,
            })

        if self.all_app_latencies:
            s_app = sorted(self.all_app_latencies)
            na = len(s_app)
            stats["app_latency_avg_ms"] = round(sum(s_app) / na, 4)
            stats["app_latency_p95_ms"] = round(s_app[min(na - 1, int(na * 0.95))], 4)
            stats["app_latency_p99_ms"] = round(s_app[min(na - 1, int(na * 0.99))], 4)
        else:
            stats["app_latency_avg_ms"] = 0.0
            stats["app_latency_p95_ms"] = 0.0
            stats["app_latency_p99_ms"] = 0.0

        all_depths = [d for ds in self.flow_reorder_depths.values() for d in ds]
        if all_depths:
            s_rd = sorted(all_depths)
            stats["reorder_depth_max"] = int(s_rd[-1])
            stats["reorder_depth_p95"] = int(s_rd[min(len(s_rd) - 1, int(len(s_rd) * 0.95))])
        else:
            stats["reorder_depth_max"] = 0
            stats["reorder_depth_p95"] = 0

        stats["total_rwnd_stall_ms"] = round(sum(self.flow_rwnd_stall_ms.values()), 2)
        d_tot_all = sum(self.flow_deadline_total.values())
        stats["deadline_miss_rate_percent"] = (
            round(sum(self.flow_deadline_misses.values()) / d_tot_all * 100.0, 4)
            if d_tot_all > 0 else 0.0
        )

        if self._wall_start and self._wall_end:
            stats["wall_clock_seconds"] = round(self._wall_end - self._wall_start, 3)

        return stats

    def get_fairness_stats(self):
        """Compute Jain's Fairness Index over per-flow goodput and core-link load balance.

        1. Global JFI (goodput_jfi): Computed over per-flow *goodput*
           (bytes_received / transfer_time_ms) across ALL started flows (flows with
           0 received bytes contribute 0.0 rather than being omitted). Unlike
           bytes_sent / transfer_time, goodput properly penalizes packet loss and
           outage blackholes.
        2. Core-link load balance (core_link_load_jfi, peak_core_link_share):
           Measures how evenly inter-AS core traffic is balanced across core-to-core
           links (including 0-byte unused core links when topology is attached so
           thundering-herd concentration on 1 link is penalized, not rewarded).
        3. Legacy per_link dict: Kept for backward CSV compatibility.
        """
        goodput_values = []
        for flow_name, bytes_sent in self.flow_bytes_sent.items():
            if bytes_sent <= 0:
                continue
            bytes_received = self.flow_bytes_received.get(flow_name, 0)
            start = self.flow_start_time.get(flow_name)
            end = self.flow_end_time.get(flow_name)
            if start is None or end is None or end <= start or bytes_received <= 0:
                goodput_values.append(0.0)
            else:
                goodput_values.append(bytes_received / (end - start))

        global_jfi = self._jains_fairness_index(goodput_values)

        # Core inter-AS load-balance metrics (bidirectional core-to-core links).
        core_link_totals = {}
        if self.topology is not None and getattr(self.topology, "core_ases", None):
            core_ases = self.topology.core_ases
            for u, v in self.topology.graph.edges():
                as_u = self._extract_as(u)
                as_v = self._extract_as(v)
                if as_u != as_v and as_u in core_ases and as_v in core_ases:
                    canon = tuple(sorted((u, v)))
                    core_link_totals[canon] = 0
            for (u, v), nbytes in self.inter_as_link_bytes.items():
                as_u = self._extract_as(u)
                as_v = self._extract_as(v)
                if as_u in core_ases and as_v in core_ases:
                    canon = tuple(sorted((u, v)))
                    core_link_totals[canon] = core_link_totals.get(canon, 0) + nbytes
        else:
            for (u, v), nbytes in self.inter_as_link_bytes.items():
                canon = tuple(sorted((u, v)))
                core_link_totals[canon] = core_link_totals.get(canon, 0) + nbytes

        core_bytes_list = list(core_link_totals.values())
        total_core_bytes = sum(core_bytes_list)
        if total_core_bytes > 0:
            core_link_load_jfi = self._jains_fairness_index(core_bytes_list)
            peak_core_link_share = max(core_bytes_list) / total_core_bytes
            max_core_link_bytes = max(core_bytes_list)
        else:
            core_link_load_jfi = 0.0
            peak_core_link_share = 0.0
            max_core_link_bytes = 0

        per_link = {}
        for link_key, flow_dict in self.link_flow_bytes.items():
            active_flows = {fn: b for fn, b in flow_dict.items() if b > 0}
            if not active_flows:
                continue
            link_str = f"{link_key[0]} -> {link_key[1]}"
            per_link[link_str] = {
                "num_flows": len(active_flows),
                "jains_fairness_index": round(self._jains_fairness_index(list(active_flows.values())), 6),
                "flow_bytes": active_flows,
            }

        return {
            "global_jfi": round(global_jfi, 6),
            "core_link_load_jfi": round(core_link_load_jfi, 6),
            "peak_core_link_share": round(peak_core_link_share, 6),
            "max_core_link_bytes": max_core_link_bytes,
            "per_link": per_link,
        }
    
    def get_average_per_link_jfi(self):
        """
        Get the average Jain's Fairness Index across all links.
        Useful as a single metric for comparison in aggregated results.
        """
        per_link = self.get_fairness_stats().get("per_link", {})
        if not per_link:
            return 0.0
        
        jfi_values = [
            link_stats.get("jains_fairness_index")
            for link_stats in per_link.values()
            if isinstance(link_stats, dict) and link_stats.get("jains_fairness_index") is not None
        ]
        
        if not jfi_values:
            return 0.0
        
        return round(sum(jfi_values) / len(jfi_values), 6)
    
    def get_per_path_stats(self):
        """Get utilization stats per path."""
        path_stats = {}
        for path_tuple, count in self.path_packet_count.items():
            path_key = " -> ".join(path_tuple)
            path_stats[path_key] = {
                "packets_forwarded": count,
                "bytes_forwarded": self.path_bytes.get(path_tuple, 0),
            }
        return path_stats

    def get_full_report(self):
        """Get the complete metrics report as a dictionary."""
        report = {
            "global": self.get_global_stats(),
            "per_flow": {},
            "per_path": self.get_per_path_stats(),
            "fairness": self.get_fairness_stats(),
        }

        for flow_name in self.flow_packets_sent:
            report["per_flow"][flow_name] = self.get_flow_stats(flow_name)

        return report

    # ---- Helpers ----

    @staticmethod
    def _jains_fairness_index(values):
        """JFI = (sum(x_i))^2 / (n * sum(x_i^2)). Returns 0.0 for empty, 1.0 for single value."""
        n = len(values)
        if n == 0:
            return 0.0
        if n == 1:
            return 1.0
        sum_x = sum(values)
        sum_x2 = sum(x * x for x in values)
        if sum_x2 == 0:
            return 1.0
        return (sum_x ** 2) / (n * sum_x2)

    @staticmethod
    def _stddev(values):
        """Compute standard deviation."""
        if len(values) < 2:
            return 0.0
        mean = sum(values) / len(values)
        variance = sum((x - mean) ** 2 for x in values) / (len(values) - 1)
        return variance ** 0.5

    def record_deadline_miss(self, flow_name):
        """Honest accounting for expired/abandoned partial-reliability frames."""
        self.flow_deadline_total[flow_name] += 1
        self.flow_deadline_misses[flow_name] += 1

    @staticmethod
    def _extract_as(node_id):
        s = str(node_id)
        if ',' in s:
            return s.split(',')[0]
        m = _SCION_AS_RE.match(s)
        if m:
            return m.group(1)
        if '-br' in s:
            return s.split('-br')[0]
        return s

    @staticmethod
    def _is_path_like(value):
        return isinstance(value, Iterable) and not isinstance(value, (str, bytes))
