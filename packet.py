# packet.py
import copy
import time

class HopInfo:
    """Represents AS-level hop information in a Path Construction Beacon (PCB)"""
    def __init__(self, as_id, router_id, ingress_if=None, egress_if=None, link_metrics=None):
        self.as_id = as_id  # ISD-AS identifier (e.g., "71-20965")
        self.router_id = router_id  # Border router ID (e.g., "br1-110-1")
        self.ingress_if = ingress_if  # Interface where PCB entered this AS
        self.egress_if = egress_if  # Interface where PCB exits this AS
        self.link_metrics = link_metrics or {}  # Dict with latency, bandwidth, etc.

    def __repr__(self):
        return f"HopInfo(AS={self.as_id}, Router={self.router_id})"

class Packet:
    def __init__(
        self,
        source,
        destination,
        path,
        payload="",
        size=1500,
        is_beacon=False,
        flow_name=None,
        loss_callback=None,
        seq_num=None,
        is_retransmit=False,
        is_ack=False,
        path_seq=None,
        tx_time_ms=0.0,
        rx_time_ms=0.0,
        ack_path=None,
        ack_path_seq=None,
        ack_stream_seq=None,
        ack_highest_path_seq=None,
        ack_ecn_ce=False,
        ack_rcv_nxt=None,
        is_audit=False,
        audit_nonce=None,
        deadline_ms=None,
        is_shadow_probe=False,
        probe_pair_id=None,
        probe_pair_idx=0,
        ack_pair_disp_ms=None,
        reply_path_hint=None,
        path_expiry_ms=None,
    ):
        self.source = source
        self.destination = destination
        self.path = path
        self.payload = payload
        self.size = size  # in bytes
        self.is_beacon = is_beacon
        self.creation_time = 0.0
        self.enqueue_time_ms = 0.0
        self.flow_name = flow_name
        self.loss_callback = loss_callback
        self.seq_num = seq_num
        self.is_retransmit = is_retransmit
        self.ecn_marked = False
        # Strictly causal wire telemetry & ACK fields
        self.is_ack = is_ack
        self.path_seq = path_seq
        self.tx_time_ms = tx_time_ms
        self.rx_time_ms = rx_time_ms
        self.ack_path = ack_path
        self.ack_path_seq = ack_path_seq
        self.ack_stream_seq = ack_stream_seq
        self.ack_highest_path_seq = ack_highest_path_seq
        self.ack_ecn_ce = ack_ecn_ce
        self.ack_rcv_nxt = ack_rcv_nxt
        self.is_audit = is_audit
        self.audit_nonce = audit_nonce
        self.deadline_ms = deadline_ms
        self.is_shadow_probe = is_shadow_probe
        self.probe_pair_id = probe_pair_id
        self.probe_pair_idx = probe_pair_idx
        self.ack_pair_disp_ms = ack_pair_disp_ms
        self.reply_path_hint = reply_path_hint
        self.path_expiry_ms = path_expiry_ms

    def clone(self):
        return copy.deepcopy(self)

class BeaconPacket(Packet):
    """Path Construction Beacon (PCB) for SCION path discovery"""
    def __init__(self, origin_router_id, origin_as_id, timestamp=None):
        super().__init__(source=origin_router_id, destination=None,
                         path=[origin_router_id], is_beacon=True, size=100)
        self.origin_as_id = origin_as_id  # Origin AS (ISD-AS)
        self.timestamp = 0.0 if timestamp is None else timestamp  # Creation time (sim ms)
        self.hops = []  # List of HopInfo objects (AS-level path)
        self.segment_type = "down"  # down, core, or up segment

        # Initialize with origin AS as first hop
        origin_hop = HopInfo(as_id=origin_as_id, router_id=origin_router_id)
        self.hops.append(origin_hop)

    def add_hop(self, as_id, router_id, ingress_if, egress_if=None, link_metrics=None):
        """Add a new hop to the PCB path"""
        hop = HopInfo(as_id, router_id, ingress_if, egress_if, link_metrics)
        self.hops.append(hop)

    def get_as_path(self):
        """Get the list of AS IDs in this beacon's path"""
        return [hop.as_id for hop in self.hops]

    def get_router_path(self):
        """Get the list of router IDs in this beacon's path (for data forwarding)"""
        return [hop.router_id for hop in self.hops]

    def get_total_latency(self):
        """Get total latency across hops based on link metrics."""
        total = 0
        for hop in self.hops:
            if hop.link_metrics and "latency" in hop.link_metrics:
                latency = hop.link_metrics.get("latency")
                if latency is not None:
                    total += latency
        return total

    def clone(self):
        """Create a deep copy of this beacon"""
        return copy.deepcopy(self)

class ProbePacket(Packet):
    """Probe packet for measuring path latency"""
    def __init__(self, source, destination, path, probe_id=None, timestamp=None):
        super().__init__(source=source, destination=destination, path=path,
                         payload="", size=64, is_beacon=False)
        self.probe_id = probe_id  # Unique identifier for this probe
        self.timestamp = 0.0 if timestamp is None else timestamp  # When probe was sent (sim ms)
        self.is_probe = True  # Flag to identify probe packets
        self.is_reply = False  # True once reflected back toward source host
        self.rtt = None  # Round-trip time (set when probe returns)