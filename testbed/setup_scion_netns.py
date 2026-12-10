#!/usr/bin/env python3
r"""
Real 6-AS SCION Multi-Path Linux Network Namespace Testbed Provisioner.

Builds a genuine, cryptographically signed SCION v0.11 ISD-1 network across 6
isolated Linux network namespaces (as101, as110, as111, as112, as113, as120)
running real scion-pki, scion-control-service, scion-border-router,
scion-dispatcher, and sciond processes over veth pairs shaped by real Linux
kernel tc netem/tbf/fq_codel qdiscs.

Topology (ISD 1):
  1-ff00:0:101 (single-homed stub, access bridge 101#1 <-> 110#4)
       |
  1-ff00:0:110 (core source / transit hub)
    /   |   \
  111  112  113  (3 disjoint transit core ASes: Fast 20ms, Parallel/AQM 25ms, Detour 65ms)
    \   |   /
  1-ff00:0:120 (core destination)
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
    "110": {"ia": "1-ff00:0:110", "core": True,  "ip": "10.110.0.1"},
    "111": {"ia": "1-ff00:0:111", "core": True,  "ip": "10.111.0.1"},
    "112": {"ia": "1-ff00:0:112", "core": True,  "ip": "10.112.0.1"},
    "113": {"ia": "1-ff00:0:113", "core": True,  "ip": "10.113.0.1"},
    "120": {"ia": "1-ff00:0:120", "core": True,  "ip": "10.120.0.1"},
}

# Bidirectional SCION inter-AS links:
# (a, if_a, rel_a_to_b, b, if_b, rel_b_to_a, subnet_idx, delay_ms, rate_mbps, aqm)
LINKS = [
    ("101", 1, "PARENT", "110", 4, "CHILD", 1,  5, 100, "tbf"),  # single-homed access bridge
    ("110", 1, "CORE",   "111", 1, "CORE",  2, 10,  40, "tbf"),  # Path 1 leg 1
    ("111", 2, "CORE",   "120", 1, "CORE",  3, 10,  40, "tbf"),  # Path 1 leg 2 (total 20ms OWD)
    ("110", 2, "CORE",   "112", 1, "CORE",  4, 12,  40, "tbf"),  # Path 2 leg 1
    ("112", 2, "CORE",   "120", 2, "CORE",  5, 13,  40, "tbf"),  # Path 2 leg 2 (total 25ms OWD)
    ("110", 3, "CORE",   "113", 1, "CORE",  6, 32,  40, "tbf"),  # Path 3 leg 1
    ("113", 2, "CORE",   "120", 3, "CORE",  7, 33,  40, "tbf"),  # Path 3 leg 2 (total 65ms OWD)
]


def run(cmd, check=True, capture=False):
    if isinstance(cmd, str):
        return subprocess.run(cmd, shell=True, check=check, text=True, capture_output=capture)
    return subprocess.run(cmd, check=check, text=True, capture_output=capture)


def teardown(workdir):
    # Stop any running scion processes launched from workdir
    run(f"sudo pkill -f '{workdir}' || true", check=False)
    time.sleep(0.3)
    for key in ASES:
        run(f"sudo ip netns del as{key} 2>/dev/null || true", check=False)
    # Remove any leftover veth interfaces in root netns
    for a, _, _, b, _, _, _, _, _, _ in LINKS:
        run(f"sudo ip link del v{a}_{b} 2>/dev/null || true", check=False)
        run(f"sudo ip link del v{b}_{a} 2>/dev/null || true", check=False)


def apply_tc(ns, dev, delay_ms, rate_mbps, aqm="tbf", ecn=False):
    """Apply real Linux kernel netem delay + 1-BDP tbf (or fq_codel AQM) shaping."""
    run(f"sudo ip netns exec {ns} tc qdisc del dev {dev} root 2>/dev/null || true", check=False)
    # 1-BDP FIFO queue sized to rate * 2 * max(delay_ms, 10ms), min 96 KiB (~64 pkts)
    bdp_bytes = int(max(96 * 1024, rate_mbps * 1_000_000 / 8.0 * (2.0 * max(delay_ms, 10) / 1000.0)))
    burst_bytes = max(32768, int(rate_mbps * 1000))
    if aqm == "fq_codel":
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} root handle 1: netem delay {delay_ms}ms"
        )
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} parent 1: handle 2: tbf "
            f"rate {rate_mbps}mbit burst {burst_bytes} limit {bdp_bytes * 2}"
        )
        ecn_str = "ecn" if ecn else "noecn"
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} parent 2: handle 3: fq_codel "
            f"target 5ms interval 50ms {ecn_str}"
        )
    else:
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} root handle 1: netem delay {delay_ms}ms"
        )
        run(
            f"sudo ip netns exec {ns} tc qdisc add dev {dev} parent 1: handle 2: tbf "
            f"rate {rate_mbps}mbit burst {burst_bytes} limit {bdp_bytes}"
        )


def configure_profile(profile):
    """Apply live tc shaping profiles without restarting SCION daemons."""
    profiles = {
        "default": {
            (101, 110): (5, 100, "tbf", False),
            (110, 111): (10, 40, "tbf", False), (111, 120): (10, 40, "tbf", False),
            (110, 112): (12, 40, "tbf", False), (112, 120): (13, 40, "tbf", False),
            (110, 113): (32, 40, "tbf", False), (113, 120): (33, 40, "tbf", False),
        },
        "fifo_vs_aqm": {
            (101, 110): (5, 100, "tbf", False),
            (110, 111): (10, 40, "tbf", False),      (111, 120): (10, 100, "tbf", False),
            (110, 112): (18, 40, "fq_codel", False), (112, 120): (17, 100, "tbf", False),
            (110, 113): (35, 40, "tbf", False),      (113, 120): (35, 100, "tbf", False),
        },
        "bridge_uncong": {
            (101, 110): (5, 100, "tbf", False),
            (110, 111): (10, 35, "tbf", False), (111, 120): (10, 35, "tbf", False),
            (110, 112): (12, 35, "tbf", False), (112, 120): (12, 35, "tbf", False),
            (110, 113): (40, 35, "tbf", False), (113, 120): (40, 35, "tbf", False),
        },
        "bridge_sat": {
            (101, 110): (15, 45, "tbf", False),
            (110, 111): (5, 60, "tbf", False), (111, 120): (5, 60, "tbf", False),
            (110, 112): (6, 60, "tbf", False), (112, 120): (6, 60, "tbf", False),
            (110, 113): (35, 60, "tbf", False), (113, 120): (35, 60, "tbf", False),
        },
        "skew_45ms": {
            (101, 110): (5, 100, "tbf", False),
            (110, 111): (10, 40, "tbf", False), (111, 120): (10, 40, "tbf", False),
            (110, 112): (32, 40, "tbf", False), (112, 120): (33, 40, "tbf", False),
            (110, 113): (45, 40, "tbf", False), (113, 120): (45, 40, "tbf", False),
        },
    }
    cfg = profiles[profile]
    for a, _, _, b, _, _, _, _, _, _ in LINKS:
        d, r, aqm, ecn = cfg[(int(a), int(b))]
        apply_tc(f"as{a}", f"v{a}_{b}", d, r, aqm=aqm, ecn=ecn)
        apply_tc(f"as{b}", f"v{b}_{a}", d, r, aqm=aqm, ecn=ecn)
    print(f"Applied tc profile '{profile}' to all 7 bidirectional SCION inter-AS links.")


def generate_pki(workdir, bin_dir):
    pki = os.path.join(bin_dir, "scion-pki")
    pki_dir = os.path.join(workdir, "pki")
    os.makedirs(pki_dir, exist_ok=True)

    # Create sensitive voting, regular voting, root, and CA certs for ISD 1 (anchor core AS 110)
    def _tmpl(name, ia, cn):
        p = os.path.join(pki_dir, f"{name}.tmpl")
        with open(p, "w") as f:
            json.dump({"isd_as": ia, "common_name": cn}, f)
        return p

    sens_t = _tmpl("sens", "1-ff00:0:110", "ISD1 Sensitive Voting")
    reg_t = _tmpl("reg", "1-ff00:0:110", "ISD1 Regular Voting")
    root_t = _tmpl("root", "1-ff00:0:110", "ISD1 CP Root")
    ca_t = _tmpl("ca", "1-ff00:0:110", "ISD1 CP CA")

    run([pki, "certificate", "create", "--profile=sensitive-voting", sens_t,
         f"{pki_dir}/sens.crt", f"{pki_dir}/sens.key", "--not-before=-5m", "--not-after=365d"])
    run([pki, "certificate", "create", "--profile=regular-voting", reg_t,
         f"{pki_dir}/reg.crt", f"{pki_dir}/reg.key", "--not-before=-5m", "--not-after=365d"])
    run([pki, "certificate", "create", "--profile=cp-root", root_t,
         f"{pki_dir}/root.crt", f"{pki_dir}/root.key", "--not-before=-5m", "--not-after=365d"])
    run([pki, "certificate", "create", "--profile=cp-ca", ca_t,
         f"{pki_dir}/ca.crt", f"{pki_dir}/ca.key",
         f"--ca={pki_dir}/root.crt", f"--ca-key={pki_dir}/root.key", "--not-before=-5m", "--not-after=30d"])

    # Create TRC v1 TOML template for ISD 1 listing all 5 core ASes (AS part only)
    core_list = [v["ia"].split("-", 1)[1] for v in ASES.values() if v["core"]]
    trc_tmpl = os.path.join(pki_dir, "trc.toml")
    core_toml = ", ".join(f'"{c}"' for c in core_list)
    not_before = int(time.time()) - 10
    with open(trc_tmpl, "w") as f:
        f.write(f"""isd = 1
description = "SAPEX-v3 Testbed ISD 1"
serial_version = 1
base_version = 1
voting_quorum = 1
core_ases = [{core_toml}]
authoritative_ases = ["ff00:0:110"]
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

    # Issue signed AS certificate chain + private key for every AS
    for key, info in ASES.items():
        as_dir = os.path.join(workdir, f"as{key}")
        os.makedirs(os.path.join(as_dir, "certs"), exist_ok=True)
        os.makedirs(os.path.join(as_dir, "crypto", "as"), exist_ok=True)
        os.makedirs(os.path.join(as_dir, "keys"), exist_ok=True)
        os.makedirs(os.path.join(as_dir, "db"), exist_ok=True)
        shutil.copy(trc_out, os.path.join(as_dir, "certs", "ISD1-B1-S1.trc"))

        as_t = _tmpl(f"as{key}", info["ia"], f"AS {info['ia']}")
        pem_out = os.path.join(as_dir, "crypto", "as", f"ISD1-ASff00_0_{key}.pem")
        key_out = os.path.join(as_dir, "crypto", "as", f"cp-as.key")
        run([pki, "certificate", "create", "--profile=cp-as", "--bundle", as_t,
             pem_out, key_out,
             f"--ca={pki_dir}/ca.crt", f"--ca-key={pki_dir}/ca.key", "--not-after=14d"])
        # Master keys for SCION hop-field MACs (base64-encoded 16-byte AES keys)
        for idx in (0, 1):
            with open(os.path.join(as_dir, "keys", f"master{idx}.key"), "wb") as kf:
                kf.write(base64.b64encode(os.urandom(16)))


def setup_netns_and_configs(workdir, bin_dir):
    # 1. Create Linux network namespaces & veth links
    for key, info in ASES.items():
        ns = f"as{key}"
        run(f"sudo ip netns add {ns}")
        run(f"sudo ip netns exec {ns} ip link set lo up")
        run(f"sudo ip netns exec {ns} ip addr add {info['ip']}/32 dev lo")

    # Map link underlay endpoints per AS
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

    # 2. Write SCION v0.11 topology.json and service TOML configs per AS
    for key, info in ASES.items():
        as_dir = os.path.join(workdir, f"as{key}")
        ip = info["ip"]
        attrs = ["core"] if info["core"] else []
        if key == "110":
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
            "control_service": {
                f"cs-{key}": {"addr": f"{ip}:31000"}
            },
            "discovery_service": {
                f"cs-{key}": {"addr": f"{ip}:31000"}
            },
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
level = "info"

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
level = "info"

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
level = "info"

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
level = "info"

[dispatcher]
id = "disp-{key}"
underlay_addr = "{ip}"
[dispatcher.service_addresses]
"{info['ia']},CS" = "{ip}:31000"
"{info['ia']},DS" = "{ip}:31000"
""")

    # 3. Launch real SCION services inside each AS namespace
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
            run(
                f"sudo ip netns exec {ns} nohup {bpath} --config {as_dir}/{cfg} > {lpath} 2>&1 &",
                check=True,
            )

    print("Started all 24 real SCION v0.11 daemons across 6 Linux network namespaces. Waiting 6s for beaconing...")
    time.sleep(6.0)
    # Verify real SCION path discovery from 110 -> 120 and 101 -> 120!
    scion_cli = os.path.join(bin_dir, "scion")
    for src, dst in (("110", "1-ff00:0:120"), ("101", "1-ff00:0:120")):
        res = run(
            f"sudo ip netns exec as{src} {scion_cli} showpaths {dst} --sciond 127.0.0.1:30255 --no-probe",
            check=False,
            capture=True,
        )
        print(f"\n=== Real SCION paths from 1-ff00:0:{src} -> {dst} ===")
        print(res.stdout or res.stderr)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["up", "down", "profile", "cut", "restore"])
    p.add_argument("--workdir", default="/home/tony/sapex-scratch/scion_testbed")
    p.add_argument("--bin-dir", default="/home/tony/sapex-scratch/bin")
    p.add_argument("--profile", default="default")
    p.add_argument("--link", default="110_111", help="Link to cut/restore, e.g. 110_111")
    args = p.parse_args()

    if args.action == "down":
        teardown(args.workdir)
        print("Testbed torn down.")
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
