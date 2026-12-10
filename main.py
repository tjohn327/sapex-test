# main.py
import argparse
import json
import os
import sys
from simulation import Simulation
from sapex_algorithm import SapexAlgorithm
from sapex2_algorithm import Sapex2Algorithm, Sapex2SinglePathAlgorithm
from sapex3_algorithm import Sapex3Algorithm, Sapex3SinglePathAlgorithm
from shortest_path_algorithm import ShortestPathAlgorithm
from algorithms.lowest_latency import LowestLatencyAlgorithm
from algorithms.lowest_hop_count import LowestHopCountAlgorithm
from algorithms.round_robin import RoundRobinAlgorithm
from algorithms.random_path import RandomPathAlgorithm
from algorithms.dynamic_min_rtt import DynamicMinRttAlgorithm
from algorithms.static_ecmp import StaticEcmpAlgorithm
from algorithms.epsilon_greedy import EpsilonGreedyAlgorithm
from algorithms.power_of_two import PowerOfTwoChoicesAlgorithm
from algorithms.floss import FlossAlgorithm
from algorithms.cross import CrossAlgorithm
from algorithms.mpquic_olia import MpquicOliaAlgorithm
from algorithms.mpquic_uncoupled import MpquicUncoupledAlgorithm
from algorithms.disjoint_olia import DisjointOliaAlgorithm
from algorithms.disjoint_umcc import DisjointUmccAlgorithm
from algorithms.disjoint_olia_blest import (
    DisjointOliaBlestAlgorithm,
    DisjointOliaEcfAlgorithm,
    SimpleCompositionalAlgorithm,
)
from algorithms.tv_capped_mw import TvCappedMwAlgorithm
from algorithms.rfc8382_sbd import Rfc8382SbdAlgorithm
from algorithms.single_path_cc import LowestLatencyCubicAlgorithm, LowestLatencyBbrAlgorithm
from metrics import MetricsCollector
from result_logger import ResultLogger

# Available algorithms mapping
ALGORITHMS = {
    "sapex": SapexAlgorithm,
    "sapex2": Sapex2Algorithm,
    "sapex2_sp": Sapex2SinglePathAlgorithm,
    "sapex3": Sapex3Algorithm,
    "sapex3_sp": Sapex3SinglePathAlgorithm,
    "shortest_path": ShortestPathAlgorithm,
    "lowest_latency": LowestLatencyAlgorithm,
    "lowest_hop_count": LowestHopCountAlgorithm,
    "round_robin": RoundRobinAlgorithm,
    "random": RandomPathAlgorithm,
    "dynamic_min_rtt": DynamicMinRttAlgorithm,
    "static_ecmp": StaticEcmpAlgorithm,
    "epsilon_greedy": EpsilonGreedyAlgorithm,
    "power_of_two": PowerOfTwoChoicesAlgorithm,
    "floss": FlossAlgorithm,
    "cross": CrossAlgorithm,
    "mpquic_olia": MpquicOliaAlgorithm,
    "mpquic_uncoupled": MpquicUncoupledAlgorithm,
    "disjoint_olia": DisjointOliaAlgorithm,
    "disjoint_umcc": DisjointUmccAlgorithm,
    "disjoint_olia_blest": DisjointOliaBlestAlgorithm,
    "disjoint_olia_ecf": DisjointOliaEcfAlgorithm,
    "simple_compositional": SimpleCompositionalAlgorithm,
    "tv_capped_mw": TvCappedMwAlgorithm,
    "rfc8382_sbd": Rfc8382SbdAlgorithm,
    "cubic_sp": LowestLatencyCubicAlgorithm,
    "bbr_sp": LowestLatencyBbrAlgorithm,
}


def load_config(config_path):
    """Load configuration from a JSON file."""
    with open(config_path, 'r', encoding='utf-8') as f:
        return json.load(f)


def merge_config(args, config):
    """
    Merge CLI arguments with config file.
    CLI arguments take precedence over config file values.
    """
    # Start with config file values as defaults
    merged = {
        "topology": config.get("topology", "topologies/sciera_large.json"),
        "traffic": config.get("traffic", "traffic_sciera_large.json"),
        "algorithm": config.get("algorithm", "sapex"),
        "scenario": config.get("scenario", "default"),
        "output_dir": config.get("output_dir", "results"),
        "experiment_name": config.get("experiment_name", "default"),
        "parameters": config.get("parameters", {}),
    }
    
    # Override with CLI arguments if provided
    if args.topology:
        merged["topology"] = args.topology
    if args.traffic:
        merged["traffic"] = args.traffic
    if args.algorithm:
        merged["algorithm"] = args.algorithm
    if args.output_dir:
        merged["output_dir"] = args.output_dir
    if args.experiment_name:
        merged["experiment_name"] = args.experiment_name
    
    return merged


def main():
    parser = argparse.ArgumentParser(description="SCION Path Selection Simulation Framework")
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to a configuration file (JSON) that specifies all simulation parameters."
    )
    parser.add_argument(
        "--topology",
        type=str,
        default=None,
        help="Path to the SCION topology file."
    )
    parser.add_argument(
        "--traffic",
        type=str,
        default=None,
        help="Path to the traffic scenario file."
    )
    parser.add_argument(
        "--algorithm",
        type=str,
        choices=list(ALGORITHMS.keys()),
        default=None,
        help="Path selection algorithm to use (sapex, shortest_path)."
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        dest="output_dir",
        help="Directory to save simulation results."
    )
    parser.add_argument(
        "--experiment-name",
        type=str,
        default=None,
        dest="experiment_name",
        help="Name of the experiment (used for result file naming)."
    )
    args = parser.parse_args()

    # Load configuration
    if args.config:
        config = load_config(args.config)
        settings = merge_config(args, config)
    else:
        # Use defaults or CLI arguments
        settings = {
            "topology": args.topology or "topology.json",
            "traffic": args.traffic or "traffic.json",
            "algorithm": args.algorithm or "sapex",
            "scenario": "default",
            "output_dir": args.output_dir or "results",
            "experiment_name": args.experiment_name or "default",
            "parameters": {},
        }

    # Get the algorithm class
    algorithm_name = settings["algorithm"]
    if algorithm_name not in ALGORITHMS:
        print(f"Error: Unknown algorithm '{algorithm_name}'. Available: {list(ALGORITHMS.keys())}")
        return 1
    
    algorithm_class = ALGORITHMS[algorithm_name]
    
    print(f"=== Simulation Configuration ===")
    print(f"Topology: {settings['topology']}")
    print(f"Traffic: {settings['traffic']}")
    print(f"Algorithm: {algorithm_name}")
    print(f"Scenario: {settings['scenario']}")
    print(f"Experiment: {settings['experiment_name']}")
    print(f"Output Dir: {settings['output_dir']}")
    if settings.get("parameters"):
        print(f"Parameters: {json.dumps(settings['parameters'], indent=2)}")
    print(f"================================\n")

    # Create output directory if it doesn't exist
    if settings["output_dir"]:
        os.makedirs(settings["output_dir"], exist_ok=True)

    # Initialize metrics collector (topology will be set after simulation is created)
    metrics = MetricsCollector()
    metrics.start_collection()

    # Reproducibility: one seed per run, recorded in the config.
    import random as _random
    _random.seed(settings.get("parameters", {}).get("seed", 0))

    # Create and run simulation
    sim = Simulation(
        settings["topology"],
        settings["traffic"],
        algorithm_class
    )

    # Pass additional parameters to simulation if provided
    params = settings.get("parameters", {})
    sim.config_parameters = params  # Always set, even if empty
    sim.algorithm_registry = ALGORITHMS

    if params:
        # Apply algorithm-specific parameters
        algo = sim.path_selection_algorithm
        if hasattr(algo, 'T_round') and "t_round_ms" in params:
            algo.T_round = params["t_round_ms"]
        if hasattr(algo, 'cooldown_duration') and "cooldown_ms" in params:
            algo.cooldown_duration = params["cooldown_ms"]
        if hasattr(algo, 'budget') and "point_budget" in params:
            algo.budget = params["point_budget"]
        # Previously ignored parameters: make every swept value reach the algorithm.
        if "lambda_div" in params:
            algo.lambda_div = params["lambda_div"]
        if "point_budget" in params:
            algo.point_budget = params["point_budget"]
        if hasattr(algo, 'epsilon') and "epsilon" in params:
            algo.epsilon = params["epsilon"]
        # SAPEX-2 parameters & ablation switches
        for key in (
            "eta", "epsilon_probe", "K", "max_exp_step", "hysteresis_delta",
            "enable_submodular_curation", "enable_dampened_mw", "enable_umcc_sbd",
            "enable_scmp_interface_invalidation", "enable_intra_as_oracle", "single_path_mode",
        ):
            if key in params and hasattr(algo, key):
                setattr(algo, key, params[key])

    # Attach topology and metrics collector to simulation
    metrics.topology = sim.topology
    sim.metrics_collector = metrics
    
    # Run until the simulation coroutine finishes; this avoids getting stuck on
    # periodic background processes (e.g., beaconing) that never terminate.
    sim_process = sim.env.process(sim.run())
    sim.env.run(until=sim_process)

    metrics.stop_collection()

    # Save results to file if output directory is specified
    if settings["output_dir"]:
        logger = ResultLogger(base_dir=settings["output_dir"])
        run_dir = logger.create_run_directory(run_id=settings["experiment_name"])
        logger.save_all(run_dir, settings, metrics)
        print(f"\nResults saved to: {run_dir}/")

    return 0


if __name__ == "__main__":
    exit(main())