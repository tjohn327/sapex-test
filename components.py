# components.py
import simpy
from collections import deque

class Link:
    """One direction of a link: FIFO drop-tail queue, serialisation at line rate,
    then propagation as a pure delay (many packets in flight at once)."""

    def __init__(self, env, latency, bandwidth_mbps, destination_node, loss_notifier,
                 buffer_bytes=None, ecn_threshold_fraction=None):
        self.env = env
        self.latency = latency                                    # ms, one way
        self.rate_bytes_per_ms = bandwidth_mbps * 1_000_000 / 8 / 1000
        self.bandwidth = self.rate_bytes_per_ms   # kept for beacon link metrics
        # Default buffer: one bandwidth-delay product (at least 64 packets of 1500 B).
        bdp = self.rate_bytes_per_ms * max(2 * latency, 1)
        self.buffer_bytes = buffer_bytes if buffer_bytes is not None else max(bdp, 64 * 1500)
        self.ecn_threshold_fraction = ecn_threshold_fraction
        self.queued_bytes = 0
        self.up = True
        self.queue = simpy.Store(env)
        self.destination = destination_node
        self.loss_notifier = loss_notifier
        self.drops = 0
        self.ecn_marks = 0
        self.env.process(self.run())

    def run(self):
        while True:
            packet = yield self.queue.get()
            # Serialisation: the transmitter is busy for size / rate.
            yield self.env.timeout(packet.size / self.rate_bytes_per_ms)
            self.queued_bytes -= packet.size
            if not self.up:
                self._drop(packet)
                continue
            # Propagation happens in parallel with the next transmission.
            self.env.process(self._propagate(packet))

    def _propagate(self, packet):
        yield self.env.timeout(self.latency)
        if self.up:
            self.destination.receive_packet(packet)
        else:
            self._drop(packet)

    def _drop(self, packet):
        self.drops += 1
        cb = getattr(packet, 'loss_callback', None)
        if callable(cb):
            cb(packet)

    def enqueue(self, packet):
        if not self.up or self.queued_bytes + packet.size > self.buffer_bytes:
            self._drop(packet)          # drop-tail or dead link
            return
        if (
            self.ecn_threshold_fraction is not None
            and not getattr(packet, 'is_beacon', False)
            and self.queued_bytes >= self.ecn_threshold_fraction * self.buffer_bytes
        ):
            packet.ecn_marked = True
            self.ecn_marks += 1
        self.queued_bytes += packet.size
        self.queue.put(packet)


class Node:
    def __init__(self, env, node_id):
        self.env = env
        self.node_id = node_id
        self.ports = {}

    def add_link(self, to_node_id, latency, bandwidth, destination_node):
        link = Link(self.env, latency, bandwidth, destination_node, self.notify_loss)
        self.ports[to_node_id] = link
        return link

    def notify_loss(self, packet):
        # This can be extended to notify the sending application
        pass

    def receive_packet(self, packet):
        raise NotImplementedError

class Router(Node):
    def __init__(self, env, node_id):
        super().__init__(env, node_id)
        self.forwarding_table = {} # simple next-hop forwarding
        self.beaconing_process = None  # Will be set by topology when beaconing is initiated
        self.as_id = self.extract_as_from_router_id(node_id)

    def extract_as_from_router_id(self, router_id):
        """Extract AS ID from router ID. E.g., '71-20965-br-fra-1' -> '71-20965'"""
        # Format: ISD-AS-router_name
        # Example: "71-20965-br-fra-1" -> "71-20965"
        # The AS part is everything before the last occurrence of a router name pattern
        # We can identify AS by looking for the pattern before "-br"
        if '-br' in router_id:
            as_id = router_id.split('-br')[0]
            return as_id
        return router_id

    def set_beaconing_process(self, beaconing_process):
        """Set the beaconing process for path registration"""
        self.beaconing_process = beaconing_process

    def _report_packet_loss(self, packet):
        """Notify application-level loss handler when a data packet is dropped."""
        callback = getattr(packet, 'loss_callback', None)
        if callable(callback):
            callback(packet)

    def receive_packet(self, packet):
        # Beacon packets are handled by the beaconing process logic
        if packet.is_beacon:
            # Get AS-level path to check for loops
            as_path = packet.get_as_path()
            current_as = self.as_id

            # AS-level loop detection
            if current_as in as_path:
                # Already visited this AS, drop the beacon
                return

            # Add hop information to the beacon
            # Find which neighbor this beacon came from to determine ingress interface
            ingress_if = None
            if len(packet.path) > 0:
                previous_router = packet.path[-1]
                ingress_if = previous_router  # Simplified: use router ID as interface ID

            # Get link metrics for this hop
            link_metrics = {}
            if ingress_if and ingress_if in self.ports:
                link = self.ports[ingress_if]
                link_metrics = {
                    'latency': link.latency,
                    'bandwidth': link.bandwidth
                }

            # Add this hop to the beacon's AS-level path
            packet.add_hop(
                as_id=current_as,
                router_id=self.node_id,
                ingress_if=ingress_if,
                link_metrics=link_metrics
            )

            # Update router-level path (for backward compatibility)
            packet.path.append(self.node_id)

            # Register this path if we have a beaconing process
            if self.beaconing_process:
                self.beaconing_process.register_path(packet, self.node_id)

            # Forward beacon to neighbors (not in AS path).
            # Enforce SCION valley-free propagation: non-core leaf ASes do not
            # relay beacons onward to core ASes (preventing illegal core-leaf-core
            # valley paths in multihomed topologies).
            topo = getattr(self.beaconing_process, 'topology', None) if self.beaconing_process else None
            core_ases = topo.core_ases if topo is not None else set()
            current_is_core = (current_as in core_ases) if core_ases else True

            for neighbor_id, link in self.ports.items():
                # Beacons should propagate only across routers, not to end hosts.
                if ',' in neighbor_id:
                    continue
                # Avoid router-level loops (additional safety check)
                if neighbor_id not in packet.path:
                    neighbor_as = self.extract_as_from_router_id(neighbor_id)
                    if core_ases and not current_is_core and neighbor_as in core_ases:
                        continue
                    # Clone beacon and forward
                    beacon_copy = packet.clone()
                    link.enqueue(beacon_copy)

        else: # Data packet or probe packet
            # Handle probe packets cleanly on both forward and return legs.
            if hasattr(packet, 'is_probe') and packet.is_probe:
                try:
                    # If returning probe reached the source host's access router, deliver it.
                    if getattr(packet, 'is_reply', False) and packet.destination in self.ports:
                        self.ports[packet.destination].enqueue(packet)
                        return

                    if hasattr(packet, 'path_cursor') and packet.path_cursor is not None:
                        current_hop_index = packet.path_cursor
                    else:
                        current_hop_index = packet.path.index(self.node_id)

                    if current_hop_index == len(packet.path) - 1:
                        if not getattr(packet, 'is_reply', False):
                            # Reached destination router on forward leg: reflect back to source.
                            packet.is_reply = True
                            packet.path = list(reversed(packet.path))
                            packet.source, packet.destination = packet.destination, packet.source
                            packet.path_cursor = 0
                            if len(packet.path) == 1:
                                if packet.destination in self.ports:
                                    self.ports[packet.destination].enqueue(packet)
                                return
                            next_hop = packet.path[1]
                            if next_hop in self.ports:
                                packet.path_cursor = 1
                                self.ports[next_hop].enqueue(packet)
                            return
                        else:
                            # Reply reached end of reversed path; deliver if connected.
                            if packet.destination in self.ports:
                                self.ports[packet.destination].enqueue(packet)
                            return
                    else:
                        next_hop = packet.path[current_hop_index + 1]
                        if next_hop in self.ports:
                            packet.path_cursor = current_hop_index + 1
                            self.ports[next_hop].enqueue(packet)
                        return
                except (ValueError, IndexError):
                    print(f"[{self.env.now:.2f}] Router {self.node_id}: Invalid probe path. Dropping.")
                    return

            # If destination is a directly connected host, deliver it.
            if packet.destination in self.ports:
                self.ports[packet.destination].enqueue(packet)
                return

            if packet.destination == self.node_id:
                return
            else:
                # Forward along the path using a cursor to avoid ambiguity when a
                # router ID appears more than once in a composed path.
                try:
                    if not hasattr(packet, 'forward_hops'):
                        packet.forward_hops = 0
                    packet.forward_hops += 1

                    # Guard against forwarding loops on malformed paths.
                    if packet.forward_hops > (len(packet.path) + 2):
                        print(f"[{self.env.now:.2f}] Router {self.node_id}: Loop guard drop for packet to {packet.destination}.")
                        self._report_packet_loss(packet)
                        return

                    if hasattr(packet, 'path_cursor') and packet.path_cursor is not None:
                        current_hop_index = packet.path_cursor
                    else:
                        current_hop_index = packet.path.index(self.node_id)

                    next_hop = packet.path[current_hop_index + 1]
                    if next_hop in self.ports:
                        packet.path_cursor = current_hop_index + 1
                        self.ports[next_hop].enqueue(packet)
                    else:
                        print(f"[{self.env.now:.2f}] Router {self.node_id}: Dead end for packet to {packet.destination}. Dropping.")
                        self._report_packet_loss(packet)
                except (ValueError, IndexError):
                    print(f"[{self.env.now:.2f}] Router {self.node_id}: Invalid path on packet. Dropping.")
                    self._report_packet_loss(packet)

class Host(Node):
    def __init__(self, env, node_id, topology):
        super().__init__(env, node_id)
        self.isd_as = node_id.split(',')[0]
        self.topology = topology
        self.in_queue = simpy.Store(env)
        self.flow_queues = {}
        self.application = None # To be set by the application instance
        self.path_selector = None  # To be set if this host is used for probing

    def get_incoming_queue(self, flow_name=None):
        """Return the queue for a specific flow, creating it lazily."""
        if flow_name is None:
            return self.in_queue
        if flow_name not in self.flow_queues:
            self.flow_queues[flow_name] = simpy.Store(self.env)
        return self.flow_queues[flow_name]

    def send_packet(self, packet):
        # Prefer the first router on the packet's SCION path if directly connected;
        # otherwise use the host's default local border router.
        if packet.path and packet.path[0] in self.ports:
            router_id = packet.path[0]
        else:
            router_id = list(self.topology.graph.neighbors(self.node_id))[0]
        if router_id in self.ports:
            self.ports[router_id].enqueue(packet)
        else:
            print(f"Error: Host {self.node_id} has no link to router {router_id}")

    def receive_packet(self, packet):
        # Check if this is a returning probe packet
        if hasattr(packet, 'is_probe') and packet.is_probe:
            # Calculate RTT
            rtt = self.env.now - packet.timestamp
            packet.rtt = rtt

            # Update path selector with probe result if available
            if self.path_selector and hasattr(self.path_selector, 'update_probe_result'):
                self.path_selector.update_probe_result(packet.probe_id, rtt)
            return

        # Regular packet - demultiplex by flow name so handlers do not steal
        # packets from other flows that share this destination host.
        flow_name = getattr(packet, 'flow_name', None)
        self.get_incoming_queue(flow_name).put(packet)