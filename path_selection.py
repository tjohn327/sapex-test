# path_selection.py
from abc import ABC, abstractmethod
import networkx as nx
import random
import re

_SCION_AS_RE = re.compile(r"^(\d+-[0-9a-fA-F:_]+)-")

class PathSelectionAlgorithm(ABC):
    def __init__(self, topology):
        self.topology = topology
        self.path_store = {} # (src_as, dst_as) -> [path1, path2, ...]
        self.unavailable_paths = {} # (src_as, dst_as) -> set(tuple(path))
        self.probing_enabled = False
        self.probing_interval = None  # Milliseconds between probes
        self.probe_results = {}  # {tuple(path): [latency1, latency2, ...]}
        self.pending_probes = {}  # {probe_id: (path, send_time)}
        self.probe_counter = 0
        self.env = None  # Will be set by simulation
        self.probe_hosts = {}  # {as_id: host} for sending probes
        self.down_links = set()  # frozenset({router_a, router_b}) of globally failed links
        # Per-host reactive SCMP revocation cache: host_id -> {frozenset({a, b}): expiry_ms}
        self._host_revocations = {}
        self.default_revocation_ttl_ms = 5000.0
        self.enable_scmp_interface_invalidation = True

    @abstractmethod
    def select_path(self, source_as, destination_as):
        """Selects and returns the best path."""
        pass

    def mark_path_down(self, router_path):
        """
        Mark a specific path as unavailable due to failure.

        Args:
            router_path (list): Router sequence like ["br1-110-1", "br1-111-1", "br1-112-1"]

        Returns:
            list: Affected (src_as, dst_as) pairs that used this path
        """
        path_tuple = tuple(router_path)
        affected_pairs = []

        # Find all AS pairs that use this path
        for (src_as, dst_as), paths in self.path_store.items():
            if router_path in paths:
                if (src_as, dst_as) not in self.unavailable_paths:
                    self.unavailable_paths[(src_as, dst_as)] = set()
                self.unavailable_paths[(src_as, dst_as)].add(path_tuple)
                affected_pairs.append((src_as, dst_as))

        print(f"Marked path DOWN: {router_path}")
        print(f"Affected AS pairs: {affected_pairs}")
        return affected_pairs

    def mark_path_up(self, router_path):
        """
        Mark a previously failed path as available again.

        Args:
            router_path (list): Router sequence to restore

        Returns:
            list: Affected (src_as, dst_as) pairs that can now use this path
        """
        path_tuple = tuple(router_path)
        affected_pairs = []

        # Remove from unavailable paths
        for (src_as, dst_as), unavail_set in list(self.unavailable_paths.items()):
            if path_tuple in unavail_set:
                unavail_set.remove(path_tuple)
                affected_pairs.append((src_as, dst_as))
                # Clean up empty sets
                if not unavail_set:
                    del self.unavailable_paths[(src_as, dst_as)]

        print(f"Marked path UP: {router_path}")
        print(f"Affected AS pairs: {affected_pairs}")
        return affected_pairs

    def on_scmp_interface_down(self, host_id, a, b, now_ms=None, ttl_ms=None):
        """
        Handle a reactive SCMP External Interface Down message received at *host_id*
        for AS-scoped inter-AS interface pair (a, b). Records a per-host revocation
        entry with finite TTL (no global broadcast, no magical path_up push).
        """
        if not self.enable_scmp_interface_invalidation:
            return
        if now_ms is None:
            if self.env is not None:
                now_ms = self.env.now
            elif self.topology is not None and getattr(self.topology, "env", None) is not None:
                now_ms = self.topology.env.now
            else:
                now_ms = 0.0
        ttl = float(self.default_revocation_ttl_ms if ttl_ms is None else ttl_ms)
        key = frozenset((a, b))
        rev_map = self._host_revocations.setdefault(host_id, {})
        rev_map[key] = max(rev_map.get(key, 0.0), now_ms + ttl)

    @staticmethod
    def _extract_host_id(app_instance, source_as):
        if app_instance is not None and getattr(app_instance, "source", None) is not None:
            return app_instance.source.node_id
        return source_as

    def _current_sim_time(self):
        if self.env is not None:
            return self.env.now
        if self.topology is not None and getattr(self.topology, "env", None) is not None:
            return self.topology.env.now
        return 0.0

    def is_path_available(self, router_path, host_id=None):
        """
        Check if a path is currently available (not marked down globally or
        revoked via SCMP at *host_id*).
        """
        path_tuple = tuple(router_path)
        if self.down_links and any(frozenset(pair) in self.down_links
                                   for pair in zip(path_tuple, path_tuple[1:])):
            return False

        if host_id is not None and host_id in self._host_revocations:
            rev_map = self._host_revocations[host_id]
            if rev_map:
                now = self._current_sim_time()
                for pair in zip(path_tuple, path_tuple[1:]):
                    exp = rev_map.get(frozenset(pair))
                    if exp is not None and now < exp:
                        return False

        # Check if this path is in any unavailable set
        for unavail_set in self.unavailable_paths.values():
            if path_tuple in unavail_set:
                return False
        return True

    @staticmethod
    def extract_as_from_router_id(router_id):
        """Extract ISD-AS from router ID (e.g., '71-20965-br-fra-1' -> '71-20965')."""
        s = str(router_id)
        m = _SCION_AS_RE.match(s)
        if m:
            return m.group(1)
        if '-br' in s:
            return s.split('-br')[0]
        return s

    @classmethod
    def get_inter_as_links(cls, router_path):
        """
        Extract directed inter-AS links (SCION border-router interface pairs)
        traversed by *router_path*, excluding opaque intra-AS hops.

        Each tuple (r_out, r_in) uniquely identifies a SCION inter-AS link
        (egress interface on AS_a -> ingress interface on AS_b), distinguishing
        parallel interfaces attached to the same border router (e.g., br-fra-2 -> br-i2-2
        vs. br-fra-2 -> br-switch-1).
        """
        links = []
        for a, b in zip(router_path, router_path[1:]):
            if cls.extract_as_from_router_id(a) != cls.extract_as_from_router_id(b):
                links.append((a, b))
        return links

    def topology_path_latency(self, router_path):
        """Sum static propagation latencies along *router_path* from topology weights."""
        total = 0.0
        for src, dst in zip(router_path, router_path[1:]):
            if self.topology.graph.has_edge(src, dst):
                total += self.topology.graph[src][dst].get('latency', 0.0)
            else:
                total += 10_000.0
        return total

    def set_link_state(self, a, b, up):
        key = frozenset((a, b))
        if up:
            self.down_links.discard(key)
        else:
            self.down_links.add(key)

    def enable_probing(self, interval_ms, env, probe_hosts):
        """
        Enable periodic path probing.

        Args:
            interval_ms: Milliseconds between probe cycles
            env: SimPy environment for scheduling
            probe_hosts: Dictionary mapping AS IDs to host objects for sending probes
        """
        self.probing_enabled = True
        self.probing_interval = interval_ms
        self.env = env
        self.probe_hosts = probe_hosts

    def probe_paths(self):
        """
        SimPy process that periodically probes all known paths.
        This should be called as: env.process(algorithm.probe_paths())
        """
        from packet import ProbePacket

        if not self.probing_enabled:
            return

        while True:
            # Wait for the next probing interval
            yield self.env.timeout(self.probing_interval)

            # Probe all paths in the path store
            for (src_as, dst_as), paths in self.path_store.items():
                # Check if we have a host in the source AS to send probes
                if src_as not in self.probe_hosts:
                    continue

                source_host = self.probe_hosts[src_as]

                for path in paths:
                    # Skip unavailable paths
                    if not self.is_path_available(path):
                        continue

                    # Create and send probe
                    self.probe_counter += 1
                    probe_id = f"probe_{self.probe_counter}"

                    probe = ProbePacket(
                        source=source_host.node_id,
                        destination=path[-1],  # Last router in path
                        path=path.copy(),
                        probe_id=probe_id,
                        timestamp=self.env.now
                    )

                    # Track pending probe
                    self.pending_probes[probe_id] = (tuple(path), self.env.now)

                    # Send probe
                    source_host.send_packet(probe)

            # Start listening for probe responses
            self.env.process(self._collect_probe_responses())

    def _collect_probe_responses(self):
        """
        Collect probe responses and update latency measurements.
        """
        # Wait a reasonable time for probes to return (e.g., 2x the max expected RTT)
        max_wait = 500  # milliseconds
        yield self.env.timeout(max_wait)

        # Process any probes that should have returned by now
        # In a real implementation, this would check the hosts' queues
        # For now, we rely on the update_probe_result() being called

    def update_probe_result(self, probe_id, rtt):
        """
        Update probe results when a probe returns.

        Args:
            probe_id: Identifier of the probe
            rtt: Round-trip time in milliseconds
        """
        if probe_id not in self.pending_probes:
            return

        path_tuple, send_time = self.pending_probes[probe_id]

        # Store probe result
        if path_tuple not in self.probe_results:
            self.probe_results[path_tuple] = []

        self.probe_results[path_tuple].append(rtt)

        # Keep only recent measurements (e.g., last 10)
        if len(self.probe_results[path_tuple]) > 10:
            self.probe_results[path_tuple].pop(0)

        # Remove from pending
        del self.pending_probes[probe_id]

    def get_path_latency(self, router_path):
        """
        Get the average probed latency for a path.

        Args:
            router_path (list): Router sequence

        Returns:
            float: Average RTT in milliseconds, or None if no probe data
        """
        path_tuple = tuple(router_path)

        if path_tuple not in self.probe_results or not self.probe_results[path_tuple]:
            return None

        return sum(self.probe_results[path_tuple]) / len(self.probe_results[path_tuple])

    def discover_scion_segments(self, pairs=None, max_core_paths=6, max_combined_per_pair=12):
        """
        Fast, SCION-faithful valley-free segment discovery (up + [core] + down)
        that scales to 100-500 AS multi-ISD topologies in milliseconds without
        exponential beacon flooding.

        Each combined path consists of:
          - Up-segment: source leaf AS -> attached core AS (shortest AS path)
          - Core-segment: up to *max_core_paths* lowest-latency simple core-AS paths
          - Down-segment: destination core AS -> destination leaf AS
        All intra-AS transitions use canonical shortest intra-AS router bridges.
        """
        topo = self.topology
        core_ases = set(topo.core_ases)
        all_ases = [a for a in topo.as_border_routers if topo.as_border_routers[a]]

        # Build AS-level inter-domain adjacency: as_adj[a][b] = list of (r_a, r_b, lat)
        as_adj = {a: {} for a in all_ases}
        for u, v, data in topo.graph.edges(data=True):
            if ',' in u or ',' in v:
                continue
            as_u = self.extract_as_from_router_id(u)
            as_v = self.extract_as_from_router_id(v)
            if as_u == as_v or as_u not in as_adj or as_v not in as_adj:
                continue
            lat = data.get("latency", 1.0)
            as_adj[as_u].setdefault(as_v, []).append((u, v, lat))
            as_adj[as_v].setdefault(as_u, []).append((v, u, lat))

        # Core AS subgraph for k-shortest core segments
        core_graph = nx.Graph()
        for c in core_ases:
            core_graph.add_node(c)
        for c1 in core_ases:
            for c2, links in as_adj.get(c1, {}).items():
                if c2 in core_ases and c1 < c2:
                    min_lat = min(x[2] for x in links)
                    core_graph.add_edge(c1, c2, latency=min_lat)

        # Cache k-shortest core-AS paths between core pairs
        core_paths_cache = {}

        def _core_paths(c_src, c_dst):
            if c_src == c_dst:
                return [[c_src]]
            key = (c_src, c_dst)
            if key not in core_paths_cache:
                paths = []
                try:
                    for idx, p in enumerate(nx.shortest_simple_paths(core_graph, c_src, c_dst, weight="latency")):
                        paths.append(p)
                        if idx + 1 >= max_core_paths:
                            break
                except (nx.NetworkXNoPath, nx.NodeNotFound):
                    pass
                core_paths_cache[key] = paths
            return core_paths_cache[key]

        # Build up-segments (leaf -> core) via BFS over non-core ASes (up to depth 3)
        def _up_as_paths(leaf_as):
            if leaf_as in core_ases:
                return [[leaf_as]]
            results = []
            queue = [[leaf_as]]
            while queue:
                cur = queue.pop(0)
                if len(cur) > 4:
                    continue
                last = cur[-1]
                for nbr in as_adj.get(last, {}):
                    if nbr in cur:
                        continue
                    nxt = cur + [nbr]
                    if nbr in core_ases:
                        results.append(nxt)
                    else:
                        queue.append(nxt)
            return results

        def _as_path_to_router_paths(as_seq):
            """Convert an AS sequence to canonical router-level path(s) via shortest intra-AS bridges."""
            if len(as_seq) < 2:
                return []
            # Pick best inter-AS border link per hop (or all parallel inter-AS links if <=2 hops)
            hop_choices = []
            for a, b in zip(as_seq, as_seq[1:]):
                links = sorted(as_adj[a][b], key=lambda x: x[2])
                hop_choices.append(links[:2])  # allow up to 2 parallel inter-AS links per hop

            built = [[]]
            for links in hop_choices:
                nxt_built = []
                for prefix in built:
                    for r_out, r_in, _ in links:
                        if not prefix:
                            nxt_built.append([r_out, r_in])
                        else:
                            prev_r = prefix[-1]
                            mid_as = self.extract_as_from_router_id(prev_r)
                            bridge = topo.shortest_intra_as_path(mid_as, prev_r, r_out)
                            if bridge:
                                nxt_built.append(prefix + bridge[1:] + [r_in])
                built = nxt_built[:max_combined_per_pair]
                if not built:
                    break
            return built

        if pairs is None:
            pairs = [(s, d) for s in all_ases for d in all_ases if s != d]

        up_cache = {a: _up_as_paths(a) for a in {p[0] for p in pairs} | {p[1] for p in pairs}}

        for src_as, dst_as in pairs:
            if src_as == dst_as:
                continue
            as_candidates = []
            # Direct neighbor peering shortcut (if directly connected)
            if dst_as in as_adj.get(src_as, {}):
                as_candidates.append([src_as, dst_as])

            for up in up_cache.get(src_as, []):
                c_src = up[-1]
                for down_rev in up_cache.get(dst_as, []):
                    c_dst = down_rev[-1]
                    down = list(reversed(down_rev))
                    for cpath in _core_paths(c_src, c_dst):
                        full = up[:-1] + cpath + down[1:]
                        # Reject AS loops
                        if len(full) == len(set(full)):
                            as_candidates.append(full)

            # Deduplicate AS paths & expand to router paths sorted by static latency
            seen_r = set()
            router_paths = []
            seen_as = set()
            for ap in as_candidates:
                t_ap = tuple(ap)
                if t_ap in seen_as:
                    continue
                seen_as.add(t_ap)
                for rp in _as_path_to_router_paths(ap):
                    t_rp = tuple(rp)
                    if t_rp not in seen_r:
                        seen_r.add(t_rp)
                        router_paths.append(rp)

            router_paths.sort(key=self.topology_path_latency)
            if router_paths:
                self.path_store[(src_as, dst_as)] = router_paths[:max_combined_per_pair]

    def discover_paths(self, use_graph_traversal=False):
        """
        Optional discovery process that finds all simple paths using graph traversal.
        This is a fallback mechanism - normally paths should be populated by beaconing.

        Args:
            use_graph_traversal: If True, use NetworkX to find all paths (bypasses beaconing)
        """
        if not use_graph_traversal:
            print("Path discovery via beaconing is enabled. Paths will be discovered through beacon propagation.")
            return

        # Fallback: graph-based path discovery (for testing/debugging)
        print("WARNING: Using graph traversal for path discovery. This bypasses SCION beaconing.")
        all_ases = {node.split('-')[0] for node in self.topology.graph.nodes() if '-' in node}
        for src_as in all_ases:
            for dst_as in all_ases:
                if src_as != dst_as:
                    # Find routers in source and destination ASes
                    src_routers = [r for r in self.topology.graph.nodes() if r.startswith(src_as + '-')]
                    dst_routers = [r for r in self.topology.graph.nodes() if r.startswith(dst_as + '-')]
                    if not src_routers or not dst_routers:
                        continue

                    # Find all paths between the first router of each AS
                    # In a real scenario, you'd do this for all border routers
                    paths = list(nx.all_simple_paths(self.topology.graph, source=src_routers[0], target=dst_routers[0]))
                    self.path_store[(src_as, dst_as)] = paths





        
                
                        
                        
            
