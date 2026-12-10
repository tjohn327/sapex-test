# events.py

class EventManager:
    """
    Manages scheduled network events (path failures, recoveries) in the simulation.

    Supports two SCMP failure-notification modes:
      - 'reactive' (default, authentic SCION): physically cuts/restores the link only.
        Border routers reactively generate SCMP External Interface Down messages back to
        each affected source host along the reversed traversed path prefix with causal
        propagation delay, and hosts discover recovery organically upon local revocation
        TTL expiry (no global broadcast and no magical path_up push).
      - 'broadcast' (legacy): broadcasts link state to selectors after notify_delay_ms.
    """
    def __init__(self, env, path_selection_algorithm, application_registry, topology=None,
                 notify_delay_ms=50, scmp_mode="reactive"):
        self.env = env
        self.topology = topology
        self.notify_delay_ms = notify_delay_ms
        self.scmp_mode = scmp_mode
        self.path_selector = path_selection_algorithm
        self.extra_selectors = []
        self.app_registry = application_registry
        self.events = []

    def load_events(self, config_dict):
        """
        Load events from configuration dictionary.

        Args:
            config_dict (dict): Configuration with 'events' key containing event list
        """
        if 'events' not in config_dict:
            return

        events = config_dict['events']

        for event in events:
            # Validate required fields
            if 'type' not in event:
                print(f"Warning: Event missing 'type' field: {event}")
                continue
            if 'time_ms' not in event:
                print(f"Warning: Event missing 'time_ms' field: {event}")
                continue
            if 'path' not in event:
                print(f"Warning: Event missing 'path' field: {event}")
                continue

            # Validate event type
            if event['type'] not in ['path_down', 'path_up', 'spoof_scmp']:
                print(f"Warning: Unknown event type '{event['type']}': {event}")
                continue

            self.events.append(event)

        # Sort events by time
        self.events.sort(key=lambda e: e['time_ms'])
        print(f"Loaded {len(self.events)} event(s) from configuration")

    def schedule_events(self):
        """
        Schedule all loaded events in the SimPy environment.
        This is a SimPy generator process.
        """
        if not self.events:
            return

        print(f"Event scheduler started with {len(self.events)} event(s)")

        for event in self.events:
            # Wait until event time
            current_time = self.env.now
            event_time = event['time_ms']

            if event_time > current_time:
                yield self.env.timeout(event_time - current_time)

            # Execute event based on type
            if event['type'] == 'path_down':
                self._execute_path_down(event)
            elif event['type'] == 'path_up':
                self._execute_path_up(event)
            elif event['type'] == 'spoof_scmp':
                self._execute_spoof_scmp(event)

    def _execute_path_down(self, event):
        """
        Execute a path_down event.

        Args:
            event (dict): Event configuration with 'path' and optional 'description'
        """
        router_path = event['path']
        description = event.get('description', '')

        print(f"[{self.env.now:.2f}] EVENT: Path down - {router_path}")
        if description:
            print(f"[{self.env.now:.2f}]   Description: {description}")

        if self.topology is not None and len(router_path) == 2:
            # Physically cut the bidirectional link immediately.
            self._set_physical_link_state(router_path, up=False)
            if self.scmp_mode == "broadcast":
                self.env.process(self._notify_link(router_path, down=True))
            return
        affected_pairs = self.path_selector.mark_path_down(router_path)
        self.app_registry.notify_path_down(router_path, affected_pairs)

    def _execute_path_up(self, event):
        """
        Execute a path_up event.

        Args:
            event (dict): Event configuration with 'path' and optional 'description'
        """
        router_path = event['path']
        description = event.get('description', '')

        print(f"[{self.env.now:.2f}] EVENT: Path up - {router_path}")
        if description:
            print(f"[{self.env.now:.2f}]   Description: {description}")

        if self.topology is not None and len(router_path) == 2:
            # Physically restore the bidirectional link. In authentic SCION reactive
            # SCMP mode, there is no path_up broadcast: hosts discover recovery
            # organically when local revocation TTLs expire.
            self._set_physical_link_state(router_path, up=True)
            if self.scmp_mode == "broadcast":
                self.env.process(self._notify_link(router_path, down=False))
            return
        affected_pairs = self.path_selector.mark_path_up(router_path)

        print(f"[{self.env.now:.2f}]   Affected AS pairs: {affected_pairs}")

        # Optionally notify applications about recovery
        self.app_registry.notify_path_up(router_path, affected_pairs)

    def _execute_spoof_scmp(self, event):
        """Inject a forged, unauthenticated SCMP External Interface Down error onto a healthy link."""
        router_path = event['path']
        if self.topology is None or len(router_path) != 2:
            return
        a, b = router_path
        target_hosts = event.get('target_hosts')
        if target_hosts is None:
            # Deliver spoofed SCMP to all active hosts in the topology
            hosts = [n for n in self.topology.nodes.values() if hasattr(n, 'receive_scmp_down')]
        else:
            hosts = [self.topology.get_host(h) for h in target_hosts]
            hosts = [h for h in hosts if h is not None and hasattr(h, 'receive_scmp_down')]
        for h in hosts:
            h.receive_scmp_down(a, b, emit_time_ms=self.env.now)

    # --- link-state failure model -------------------------------------------------
    def _set_physical_link_state(self, link, up):
        a, b = link
        for x, y in ((a, b), (b, a)):
            node = self.topology.get_node(x)
            if node is not None and y in node.ports:
                node.ports[y].up = up

    def _set_selector_link_state(self, link, up):
        a, b = link
        self.path_selector.set_link_state(a, b, up)
        for sel in self.extra_selectors:
            sel.set_link_state(a, b, up)

    def _notify_link(self, link, down):
        yield self.env.timeout(self.notify_delay_ms)
        self._set_selector_link_state(link, up=(not down))
        a, b = link
        hit = [p for p in list(self.app_registry.path_to_apps)
               if any({p[i], p[i + 1]} == {a, b} for i in range(len(p) - 1))]
        for p in hit:
            if down:
                self.app_registry.notify_path_down(list(p), [])
            else:
                self.app_registry.notify_path_up(list(p), [])
