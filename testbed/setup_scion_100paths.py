#!/usr/bin/env python3
r"""
Scaled 19-AS Real SCION v0.11 Multi-Path Linux Network Namespace Testbed Provisioner
(Exposes 144+ Genuine sciond Paths with Buried Disjoint 55 Mbps Fiber Corridors).

Topology (ISD 1, 19 isolated Linux network namespaces, 76 real SCION v0.11 daemons):
  as101 (multi-homed source stub -> 144+ real sciond paths to as201!)
  as102 (single-homed stub -> access bridge 102#1 <-> 112#9 for bridge/CUBIC/BBR fairness)
    |
  Tier-1 Access (non-core): 110, 111 (short 10M) | 112, 113 (longer 55M fiber!)
    |
  Tier-2 Core   (core):     120, 121 (short 10M) | 122, 123 (longer 55M fiber!)
    |  (4x4 CORE mesh -> 16 direct Core segments + multi-hop Core segments)
  Tier-3 Core   (core):     130, 131 (short 10M) | 132, 133 (longer 55M fiber!)
    |
  Tier-4 Access (non-core): 140, 141 (short 10M) | 142, 143 (longer 55M fiber!)
    |
  as201 (destination stub)

Note: Every 5-hop path through {112,113}->{122,123}->{132,133}->{142,143} is a pure
55 Mbps fiber corridor (16 gems, including 2 completely edge-disjoint 55 Mbps trunks),
buried in canonical rank past 120+ shorter-delay 10 Mbps paths!
"""

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import time

ASES = {
    "101": {"ia": "1-ff00:0:101", "core": False, "ip": "10.101.0.1"},
    "102": {"ia": "1-ff00:0:102", "core": False, "ip": "10.102.0.1"},
    "110": {"ia": "1-ff00:0:110", "core": False, "ip": "10.110.0.1"},
    "111": {"ia": "1-ff00:0:111", "core": False, "ip": "10.111.0.1"},
    "112": {"ia": "1-ff00:0:112", "core": False, "ip": "10.112.0.1"},
    "113": {"ia": "1-ff00:0:113", "core": False, "ip": "10.113.0.1"},
    "120": {"ia": "1-ff00:0:120", "core": True,  "ip": "10.120.0.1"},
    "121": {"ia": "1-ff00:0:121", "core": True,  "ip": "10.121.0.1"},
    "122": {"ia": "1-ff00:0:122", "core": True,  "ip": "10.122.0.1"},
    "123": {"ia": "1-ff00:0:123", "core": True,  "ip": "10.123.0.1"},
    "130": {"ia": "1-ff00:0:130", "core": True,  "ip": "10.130.0.1"},
    "131": {"ia": "1-ff00:0:131", "core": True,  "ip": "10.131.0.1"},
    "132": {"ia": "1-ff00:0:132", "core": True,  "ip": "10.132.0.1"},
    "133": {"ia": "1-ff00:0:133", "core": True,  "ip": "10.133.0.1"},
    "140": {"ia": "1-ff00:0:140", "core": False, "ip": "10.140.0.1"},
    "141": {"ia": "1-ff00:0:141", "core": False, "ip": "10.141.0.1"},
    "142": {"ia": "1-ff00:0:142", "core": False, "ip": "10.142.0.1"},
    "143": {"ia": "1-ff00:0:143", "core": False, "ip": "10.143.0.1"},
    "201": {"ia": "1-ff00:0:201", "core": False, "ip": "10.201.0.1"},
}

# Build bidirectional inter-AS links cleanly with unique interface IDs per AS:
# (a, rel_a_to_b, b, rel_b_to_a, delay_ms, rate_mbps, aqm)
RAW_LINKS = [
    # Single-homed bridge stub 102 -> 112 (uncongested 100M by default, swappable to 45M sat bridge!)
    ("102", "PARENT", "112", "CHILD", 4, 100, "tbf"),
    # Source stub 101 -> Tier-1 Access 110..113
    ("101", "PARENT", "110", "CHILD",  5, 10, "tbf"),
    ("101", "PARENT", "111", "CHILD",  6, 10, "tbf"),
    ("101", "PARENT", "112", "CHILD", 11, 55, "tbf"),
    ("101", "PARENT", "113", "CHILD", 12, 55, "tbf"),
    # Tier-1 Access 110..113 -> Tier-2 Core 120..123 (3 parents each => 12 Up-segments!)
    ("110", "PARENT", "120", "CHILD",  5, 10, "tbf"),
    ("110", "PARENT", "121", "CHILD",  6, 10, "tbf"),
    ("110", "PARENT", "122", "CHILD",  6, 10, "tbf"),
    ("111", "PARENT", "120", "CHILD",  6, 10, "tbf"),
    ("111", "PARENT", "121", "CHILD",  5, 10, "tbf"),
    ("111", "PARENT", "123", "CHILD",  6, 10, "tbf"),
    ("112", "PARENT", "120", "CHILD",  6, 10, "tbf"),
    ("112", "PARENT", "122", "CHILD", 11, 55, "tbf"),
    ("112", "PARENT", "123", "CHILD", 12, 55, "tbf"),
    ("113", "PARENT", "121", "CHILD",  6, 10, "tbf"),
    ("113", "PARENT", "122", "CHILD", 12, 55, "tbf"),
    ("113", "PARENT", "123", "CHILD", 11, 55, "tbf"),
    # 4x4 Core Mesh 120..123 <-> 130..133 (16 direct CORE links!)
    ("120", "CORE", "130", "CORE",  5, 10, "tbf"),
    ("120", "CORE", "131", "CORE",  6, 10, "tbf"),
    ("120", "CORE", "132", "CORE",  6, 10, "tbf"),
    ("120", "CORE", "133", "CORE",  7, 10, "tbf"),
    ("121", "CORE", "130", "CORE",  6, 10, "tbf"),
    ("121", "CORE", "131", "CORE",  5, 10, "tbf"),
    ("121", "CORE", "132", "CORE",  7, 10, "tbf"),
    ("121", "CORE", "133", "CORE",  6, 10, "tbf"),
    ("122", "CORE", "130", "CORE",  6, 10, "tbf"),
    ("122", "CORE", "131", "CORE",  7, 10, "tbf"),
    ("122", "CORE", "132", "CORE", 11, 55, "tbf"),
    ("122", "CORE", "133", "CORE", 12, 55, "tbf"),
    ("123", "CORE", "130", "CORE",  7, 10, "tbf"),
    ("123", "CORE", "131", "CORE",  6, 10, "tbf"),
    ("123", "CORE", "132", "CORE", 12, 55, "tbf"),
    ("123", "CORE", "133", "CORE", 11, 55, "tbf"),
    # Tier-4 Access 140..143 -> Tier-3 Core 130..133 (3 parents each => 12 Down-segments!)
    ("140", "PARENT", "130", "CHILD",  5, 10, "tbf"),
    ("140", "PARENT", "131", "CHILD",  6, 10, "tbf"),
    ("140", "PARENT", "132", "CHILD",  6, 10, "tbf"),
    ("141", "PARENT", "130", "CHILD",  6, 10, "tbf"),
    ("141", "PARENT", "131", "CHILD",  5, 10, "tbf"),
    ("141", "PARENT", "133", "CHILD",  6, 10, "tbf"),
    ("142", "PARENT", "130", "CHILD",  6, 10, "tbf"),
    ("142", "PARENT", "132", "CHILD", 11, 55, "tbf"),
    ("142", "PARENT", "133", "CHILD", 12, 55, "tbf"),
    ("143", "PARENT", "131", "CHILD",  6, 10, "tbf"),
    ("143", "PARENT", "132", "CHILD", 12, 55, "tbf"),
    ("143", "PARENT", "133", "CHILD", 11, 55, "tbf"),
    # Destination stub 201 -> Tier-4 Access 140..143
    ("201", "PARENT", "140", "CHILD",  5, 10, "tbf"),
    ("201", "PARENT", "141", "CHILD",  6, 10, "tbf"),
    ("201", "PARENT", "142", "CHILD", 11, 55, "tbf"),
    ("201", "PARENT", "143", "CHILD", 12, 55, "tbf"),
]


def build_links():
    if_ctr = {k: 0 for k in ASES}
    links = []
    for sidx, (a, rel_a, b, rel_b, d, r, aqm) in enumerate(RAW_LINKS, start=1):
        if_ctr[a] += 1
        if_ctr[b] += 1
        links.append((a, if_ctr[a], rel_a, b, if_ctr[b], rel_b, sidx, d, r, aqm))
    return links


LINKS = build_links()


def run(cmd, check=True, capture=False):
    if isinstance(cmd, str):
        return subprocess.run(cmd, shell=True, check=check, text=True, capture_output=capture)
    return subprocess.run(cmd, check=check, text=True, capture_output=capture)


def teardown(workdir):
    run(f"sudo pkill -f 'scion-(dispatcher|border-router|control-service).*--config {workdir}' 2>/dev/null || true", check=False)
    for proc in ("sciond", "sapex-ng", "iperf3"):
        run(f"sudo pkill -x {proc} 2>/dev/null || true", check=False)
    time.sleep(0.4)
    for key in ASES:
        run(f"sudo ip netns del as{key} 2>/dev/null || true", check=False)
    for a, _, _, b, _, _, _, _, _, _ in LINKS:
        run(f"sudo ip link del v{a}_{b} 2>/dev/null || true", check=False)
        run(f"sudo ip link del v{b}_{a} 2>/dev/null || true", check=False)


def apply_tc(ns, dev, delay_ms, rate_mbps, aqm="tbf", ecn=False, loss_pct=0.0):
    run(f"sudo ip netns exec {ns} tc qdisc del dev {dev} root 2>/dev/null || true", check=False)
    # Exact physical packet-by-packet link serialization via netem rate (zero 32KB token-bucket burst artifact!).
    # netem limit accounts for both in-flight propagation pipe + 1-BDP FIFO buffer.
    pkt_limit = max(96, int(rate_mbps * 1_000_000 / 8.0 * (3.0 * max(delay_ms, 10) / 1000.0) / 1200.0))
    loss_str = f" loss {loss_pct:.2f}%" if loss_pct > 0.0 else ""
    if aqm == "fq_codel":
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} root handle 1: netem "
            f"delay {delay_ms}ms rate {rate_mbps}mbit{loss_str} limit {pkt_limit * 2}"
        )
        ecn_str = "ecn" if ecn else "noecn"
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} parent 1: handle 2: fq_codel "
            f"target 5ms interval 50ms {ecn_str}"
        )
    else:
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} root handle 1: netem "
            f"delay {delay_ms}ms rate {rate_mbps}mbit{loss_str} limit {pkt_limit}"
        )


def configure_profile(profile):
    """Apply live tc shaping profiles without restarting SCION daemons."""
    if profile == "hidden_gems":
        for a, _, _, b, _, _, _, d, r, aqm in LINKS:
            apply_tc(f"as{a}", f"v{a}_{b}", d, r, aqm=aqm)
            apply_tc(f"as{b}", f"v{b}_{a}", d, r, aqm=aqm)
    elif profile == "bridge_sat":
        # Realistic modern Linux/ISP 45 Mbps WAN access bridge (RFC 8290 tbf + fq_codel on ingress,
        # 30ms RTT delay on return) for real Linux kernel CUBIC & BBR coexistence!
        run("sudo ip netns exec as102 tc qdisc del dev v102_112 root 2>/dev/null || true", check=False)
        run("sudo ip netns exec as102 tc qdisc add dev v102_112 root handle 1: tbf rate 45mbit burst 16kb limit 400000")
        run("sudo ip netns exec as102 tc qdisc add dev v102_112 parent 1: handle 2: fq_codel target 5ms interval 50ms ecn")
        run("sudo ip netns exec as112 tc qdisc del dev v112_102 root 2>/dev/null || true", check=False)
        run("sudo ip netns exec as112 tc qdisc add dev v112_102 root netem delay 30ms rate 45mbit limit 400")
    elif profile == "bridge_sat_fifo":
        # Pure drop-tail FIFO 45 Mbps access bridge (15ms each way, 250-pkt FIFO) vs Kernel BBR!
        run("sudo ip netns exec as102 tc qdisc del dev v102_112 root 2>/dev/null || true", check=False)
        run("sudo ip netns exec as102 tc qdisc add dev v102_112 root netem delay 15ms rate 45mbit limit 250")
        run("sudo ip netns exec as112 tc qdisc del dev v112_102 root 2>/dev/null || true", check=False)
        run("sudo ip netns exec as112 tc qdisc add dev v112_102 root netem delay 15ms rate 45mbit limit 250")
    elif profile == "bridge_uncong":
        apply_tc("as102", "v102_112", 4, 100, aqm="tbf")
        apply_tc("as112", "v112_102", 4, 100, aqm="tbf")
    elif profile == "mixed_aqm":
        # Put fq_codel on gem trunk B (123<->133) while keeping FIFO tbf on gem trunk A (122<->132)
        apply_tc("as123", "v123_133", 11, 55, aqm="fq_codel", ecn=False)
        apply_tc("as133", "v133_123", 11, 55, aqm="fq_codel", ecn=False)
        apply_tc("as122", "v122_132", 11, 55, aqm="tbf", ecn=False)
        apply_tc("as132", "v132_122", 11, 55, aqm="tbf", ecn=False)
    elif profile == "wireless_loss":
        # Hidden gems base topology + 1% random wireless bit loss on all as101 uplinks!
        for a, _, _, b, _, _, _, d, r, aqm in LINKS:
            lp = 1.0 if a == "101" else 0.0
            apply_tc(f"as{a}", f"v{a}_{b}", d, r, aqm=aqm, loss_pct=lp)
            apply_tc(f"as{b}", f"v{b}_{a}", d, r, aqm=aqm, loss_pct=0.0)
    elif profile == "bridge_shallow":
        # Shallow ~16-packet (24 KB limit, ~4.2ms max Q) drop-tail FIFO 45 Mbps access bridge, NO ECN!
        # Verifies shallow-buffer safety guard vs real Linux Kernel TCP CUBIC!
        run("sudo ip netns exec as102 tc qdisc del dev v102_112 root 2>/dev/null || true", check=False)
        run("sudo ip netns exec as102 tc qdisc add dev v102_112 root handle 1: tbf rate 45mbit burst 8kb limit 24000")
        run("sudo ip netns exec as112 tc qdisc del dev v112_102 root 2>/dev/null || true", check=False)
        run("sudo ip netns exec as112 tc qdisc add dev v112_102 root netem delay 20ms rate 45mbit limit 200")
    elif profile == "regime_shifted":
        # Mid-flow regime shift: collapse original fiber uplinks (101->112, 101->113) to 6 Mbps,
        # while simultaneously uncorking as101->110->120->130->140->201 to 55 Mbps!
        apply_tc("as101", "v101_112", 11, 6, aqm="tbf")
        apply_tc("as101", "v101_113", 12, 6, aqm="tbf")
        for a, b, d in (("101", "110", 6), ("110", "120", 6), ("120", "130", 6), ("130", "140", 6), ("140", "201", 6)):
            apply_tc(f"as{a}", f"v{a}_{b}", d, 55, aqm="tbf")
    print(f"Applied tc profile '{profile}'.")


def generate_pki(workdir, bin_dir):
    pki = os.path.join(bin_dir, "scion-pki")
    pki_dir = os.path.join(workdir, "pki")
    os.makedirs(pki_dir, exist_ok=True)

    def _tmpl(name, ia, cn):
        p = os.path.join(pki_dir, f"{name}.tmpl")
        with open(p, "w") as f:
            json.dump({"isd_as": ia, "common_name": cn}, f)
        return p

    sens_t = _tmpl("sens", "1-ff00:0:120", "ISD1 Sensitive Voting")
    reg_t = _tmpl("reg", "1-ff00:0:120", "ISD1 Regular Voting")
    root_t = _tmpl("root", "1-ff00:0:120", "ISD1 CP Root")
    ca_t = _tmpl("ca", "1-ff00:0:120", "ISD1 CP CA")

    run([pki, "certificate", "create", "--profile=sensitive-voting", sens_t,
         f"{pki_dir}/sens.crt", f"{pki_dir}/sens.key", "--not-before=-5m", "--not-after=365d"])
    run([pki, "certificate", "create", "--profile=regular-voting", reg_t,
         f"{pki_dir}/reg.crt", f"{pki_dir}/reg.key", "--not-before=-5m", "--not-after=365d"])
    run([pki, "certificate", "create", "--profile=cp-root", root_t,
         f"{pki_dir}/root.crt", f"{pki_dir}/root.key", "--not-before=-5m", "--not-after=365d"])
    run([pki, "certificate", "create", "--profile=cp-ca", ca_t,
         f"{pki_dir}/ca.crt", f"{pki_dir}/ca.key",
         f"--ca={pki_dir}/root.crt", f"--ca-key={pki_dir}/root.key", "--not-before=-5m", "--not-after=30d"])

    core_list = [v["ia"].split("-", 1)[1] for v in ASES.values() if v["core"]]
    trc_tmpl = os.path.join(pki_dir, "trc.toml")
    core_toml = ", ".join(f'"{c}"' for c in core_list)
    not_before = int(time.time()) - 10
    with open(trc_tmpl, "w") as f:
        f.write(f"""isd = 1
description = "SAPEX-NG 19-AS 144+-Path Testbed ISD 1"
serial_version = 1
base_version = 1
voting_quorum = 1
core_ases = [{core_toml}]
authoritative_ases = ["ff00:0:120"]
cert_files = ["{pki_dir}/sens.crt", "{pki_dir}/reg.crt", "{pki_dir}/root.crt"]
no_trust_reset = false

[validity]
not_before = {not_before}
validity = "300d"
""")

    trc_pld = f"{pki_dir}/ISD1-B1-S1.pld.der"
    trc_out = f"{pki_dir}/ISD1-B1-S1.trc"
    run([pki, "trc", "payload", f"--template={trc_tmpl}", f"--out={trc_pld}"])
    run([pki, "trc", "sign", trc_pld, f"{pki_dir}/sens.crt", f"{pki_dir}/sens.key", f"--out={trc_out}"])

    for key, info in ASES.items():
        as_dir = os.path.join(workdir, f"as{key}")
        os.makedirs(os.path.join(as_dir, "certs"), exist_ok=True)
        os.makedirs(os.path.join(as_dir, "crypto", "as"), exist_ok=True)
        os.makedirs(os.path.join(as_dir, "keys"), exist_ok=True)
        os.makedirs(os.path.join(as_dir, "db"), exist_ok=True)
        shutil.copy(trc_out, os.path.join(as_dir, "certs", "ISD1-B1-S1.trc"))

        as_t = _tmpl(f"as{key}", info["ia"], f"AS {info['ia']}")
        pem_out = os.path.join(as_dir, "crypto", "as", f"ISD1-ASff00_0_{key}.pem")
        key_out = os.path.join(as_dir, "crypto", "as", "cp-as.key")
        run([pki, "certificate", "create", "--profile=cp-as", "--bundle", as_t,
             pem_out, key_out,
             f"--ca={pki_dir}/ca.crt", f"--ca-key={pki_dir}/ca.key", "--not-after=14d"])
        for idx in (0, 1):
            with open(os.path.join(as_dir, "keys", f"master{idx}.key"), "wb") as kf:
                kf.write(base64.b64encode(os.urandom(16)))


def setup_netns_and_configs(workdir, bin_dir):
    for key, info in ASES.items():
        ns = f"as{key}"
        run(f"sudo ip netns add {ns}")
        run(f"sudo ip netns exec {ns} ip link set lo up")
        run(f"sudo ip netns exec {ns} ip addr add {info['ip']}/32 dev lo")

    as_ifaces = {k: {} for k in ASES}
    for a, if_a, rel_a, b, if_b, rel_b, sidx, delay_ms, rate_mbps, aqm in LINKS:
        ip_a = f"10.200.{sidx}.1"
        ip_b = f"10.200.{sidx}.2"
        va = f"v{a}_{b}"
        vb = f"v{b}_{a}"
        run(f"sudo ip link add {va} type veth peer name {vb}")
        run(f"sudo ip link set {va} netns as{a}")
        run(f"sudo ip link set {vb} netns as{b}")
        run(f"sudo ip netns exec as{a} ip addr add {ip_a}/30 dev {va}")
        run(f"sudo ip netns exec as{b} ip addr add {ip_b}/30 dev {vb}")
        run(f"sudo ip netns exec as{a} ip link set {va} up")
        run(f"sudo ip netns exec as{b} ip link set {vb} up")
        apply_tc(f"as{a}", va, delay_ms, rate_mbps, aqm=aqm)
        apply_tc(f"as{b}", vb, delay_ms, rate_mbps, aqm=aqm)

        as_ifaces[a][str(if_a)] = {
            "underlay": {"public": f"{ip_a}:50000", "remote": f"{ip_b}:50000"},
            "isd_as": ASES[b]["ia"],
            "link_to": rel_a,
            "mtu": 1472,
        }
        as_ifaces[b][str(if_b)] = {
            "underlay": {"public": f"{ip_b}:50000", "remote": f"{ip_a}:50000"},
            "isd_as": ASES[a]["ia"],
            "link_to": rel_b,
            "mtu": 1472,
        }

    # Add static route for kernel iperf3 CUBIC/BBR coexistence directly over bridge 102<->112
    # (10.200.1.1 <-> 10.200.1.2 is already directly connected on v102_112 <-> v112_102!)

    for key, info in ASES.items():
        as_dir = os.path.join(workdir, f"as{key}")
        ip = info["ip"]
        attrs = ["core"] if info["core"] else []
        if key == "120":
            attrs.extend(["authoritative", "issuing", "voting"])
        topo = {
            "attributes": attrs,
            "isd_as": info["ia"],
            "mtu": 1472,
            "border_routers": {
                f"br-{key}": {
                    "internal_addr": f"{ip}:31002",
                    "interfaces": as_ifaces[key],
                }
            },
            "control_service": {f"cs-{key}": {"addr": f"{ip}:31000"}},
            "discovery_service": {f"cs-{key}": {"addr": f"{ip}:31000"}},
            "dispatched_ports": "31000-65535",
        }
        with open(os.path.join(as_dir, "topology.json"), "w") as f:
            json.dump(topo, f, indent=2)

        with open(os.path.join(as_dir, "br.toml"), "w") as f:
            f.write(f"""
[general]
id = "br-{key}"
config_dir = "{as_dir}"

[log.console]
level = "error"

[router]
num_processors = 4
batch_size = 64
""")

        with open(os.path.join(as_dir, "cs.toml"), "w") as f:
            f.write(f"""
[general]
id = "cs-{key}"
config_dir = "{as_dir}"

[log.console]
level = "error"

[beacon_db]
connection = "{as_dir}/db/beacon.db"

[trust_db]
connection = "{as_dir}/db/trust.db"

[path_db]
connection = "{as_dir}/db/path.db"

[beaconing]
origination_interval = "1s"
propagation_interval = "1s"
registration_interval = "1s"
""")

        with open(os.path.join(as_dir, "sd.toml"), "w") as f:
            f.write(f"""
[general]
id = "sd-{key}"
config_dir = "{as_dir}"

[log.console]
level = "error"

[trust_db]
connection = "{as_dir}/db/sd.trust.db"

[path_db]
connection = "{as_dir}/db/sd.path.db"

[sd]
address = "127.0.0.1:30255"
""")

        with open(os.path.join(as_dir, "disp.toml"), "w") as f:
            f.write(f"""
[log.console]
level = "error"

[dispatcher]
id = "disp-{key}"
underlay_addr = "{ip}"
[dispatcher.service_addresses]
"{info['ia']},CS" = "{ip}:31000"
"{info['ia']},DS" = "{ip}:31000"
""")

    log_dir = os.path.join(workdir, "logs")
    os.makedirs(log_dir, exist_ok=True)
    for key in ASES:
        ns = f"as{key}"
        as_dir = os.path.join(workdir, f"as{key}")
        for svc, binary, cfg in (
            ("disp", "scion-dispatcher", "disp.toml"),
            ("br", "scion-border-router", "br.toml"),
            ("cs", "scion-control-service", "cs.toml"),
            ("sd", "sciond", "sd.toml"),
        ):
            bpath = os.path.join(bin_dir, binary)
            lpath = os.path.join(log_dir, f"{ns}_{svc}.log")
            run(f"sudo ip netns exec {ns} nohup {bpath} --config {as_dir}/{cfg} > {lpath} 2>&1 &", check=True)

    print(f"Started {len(ASES) * 4} real SCION v0.11 daemons across {len(ASES)} Linux netns ({len(LINKS)} veth links). Waiting 12s for beaconing...")
    time.sleep(12.0)

    scion_cli = os.path.join(bin_dir, "scion")
    for src, dst in (("101", "1-ff00:0:201"), ("102", "1-ff00:0:201")):
        res = run(
            f"sudo ip netns exec as{src} {scion_cli} showpaths {dst} --sciond 127.0.0.1:30255 --no-probe --maxpaths 500",
            check=False,
            capture=True,
        )
        lines = [l for l in (res.stdout or "").splitlines() if "Hops:" in l]
        print(f"Real SCION paths 1-ff00:0:{src} -> {dst}: {len(lines)} paths discovered by sciond!")
        if lines:
            print("  First 3:", lines[:3])
            print("  Last  3:", lines[-3:])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["up", "down", "profile", "cut", "restore"])
    p.add_argument("--workdir", default="/home/tony/sapex-scratch/scion_100p")
    p.add_argument("--bin-dir", default="/home/tony/sapex-scratch/bin")
    p.add_argument("--profile", default="hidden_gems")
    p.add_argument("--link", default="112_122")
    args = p.parse_args()

    if args.action == "down":
        teardown(args.workdir)
        print("19-AS SCION testbed torn down.")
    elif args.action == "up":
        teardown(args.workdir)
        if os.path.exists(args.workdir):
            shutil.rmtree(args.workdir)
        os.makedirs(args.workdir, exist_ok=True)
        generate_pki(args.workdir, args.bin_dir)
        setup_netns_and_configs(args.workdir, args.bin_dir)
    elif args.action == "profile":
        configure_profile(args.profile)
    elif args.action in ("cut", "restore"):
        a, b = args.link.split("_")
        state = "down" if args.action == "cut" else "up"
        run(f"sudo ip netns exec as{a} ip link set v{a}_{b} {state}")
        run(f"sudo ip netns exec as{b} ip link set v{b}_{a} {state}")
        print(f"Physical veth {a}<->{b} set {state}.")


if __name__ == "__main__":
    main()
