"""Generate the sweep inputs from settings.json (run from the repo root).

  - one topology per load_ratio: core NREN<->NREN links get capacity = peak_offered_mbps / load_ratio
  - one long-flow variant of the thundering-herd scenario (every flow lasts until flow_end_ms)

load_ratio = peak offered load on the most contended link under a greedy herd / that link's capacity.
Nothing in the originals is modified.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(HERE, "settings.json"), encoding="utf-8"))
os.makedirs(os.path.join(HERE, "topologies"), exist_ok=True)

base = json.load(open(cfg["topology_base"], encoding="utf-8"))
core = {k for k, v in base.items() if k != "_metadata" and v.get("core")}

for load_ratio in cfg["load_ratios"]:
    mbps = round(cfg["peak_offered_mbps"] / load_ratio)
    topo = json.loads(json.dumps(base))
    for isd_as in core:
        for router in topo[isd_as]["border_routers"].values():
            for iface in router["interfaces"]:
                if iface["isd_as"] in core:
                    iface["bandwidth_mbps"] = mbps
    topo["_metadata"]["derived"] = (
        f"core NREN-NREN links set to {mbps} Mbit/s (load={load_ratio}, peak offered {cfg['peak_offered_mbps']} Mbit/s)")
    out = os.path.join(HERE, "topologies", f"sciera_load{load_ratio}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(topo, f, indent=1, ensure_ascii=False)
    print(f"load={load_ratio:<5} core capacity={mbps:4d} Mbit/s -> {os.path.relpath(out)}")

scen = json.load(open(cfg["scenario_base"], encoding="utf-8"))
for flow in scen["flows"]:
    # 1 packet/ms x 1500 B = 1.5 kB/ms
    flow["data_size_kb"] = int((cfg["flow_end_ms"] - flow["start_time_ms"]) * 1.5)
scen["scenario_name"] = "thundering_herd_long"
scen["description"] = ("DERIVED from thundering_herd: every flow lasts until ~%d ms so that all waves overlap. "
                       % cfg["flow_end_ms"]) + scen["description"]
out = os.path.join(HERE, "thundering_herd_long.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(scen, f, indent=1, ensure_ascii=False)
print("scenario ->", os.path.relpath(out))
