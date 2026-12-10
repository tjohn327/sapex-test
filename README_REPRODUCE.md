# SAPEX Artifact & Reproducibility Guide

This repository contains the complete discrete-event packet-level SCION simulator, SAPEX path-selection implementation, twelve baseline protocols, exact multi-commodity flow LP solver, physics/mechanism verification test suite, multi-seed evaluation harness, and figure plotting scripts. The accompanying IEEE conference manuscript is maintained in the separate [sapex-paper](https://github.com/tjohn327/sapex-paper) repository.

## Environment Setup

```bash
python3 -m venv .venv
.venv/bin/pip install simpy networkx numpy scipy pandas matplotlib pytest
```

## 1. Unit & Physics Calibration Tests

Run all 17 unit, simulator-physics (AIMD sawtooth / 1-BDP queuing), curation, Two-Tier SBD, and reactive SCMP tests:

```bash
.venv/bin/python -m pytest -v tests/
```

## 2. Topology Generation

Regenerate all six topology families (Multihomed Intercontinental Research Network, Parallel Delay Micro-Benchmark, Shared-Bottleneck Diamond, Access-Bridge Capacity Sweep & Opaque Intra-AS Topologies, Dual-Homed Partial-Overlap Topology, and Multi-ISD Hierarchical Topologies from 20 to 150 ASes):

```bash
.venv/bin/python experiments/paper_eval/gen_topologies.py
```

## 3. Full Multi-Seed Publication Evaluation

Execute all six experiment suites (Exp 1–6) with deterministic per-seed pairing and mandatory packet-conservation checks (`total_packets_unaccounted == 0` enforced on every run):

```bash
.venv/bin/python experiments/paper_eval/run_paper_eval.py --workers 64 --seeds 20 --micro-seeds 10
```

Individual experiment suites can be executed via `--exps exp1` .. `exp6`. All raw per-run measurements and aggregated 95% Student-$t$ summary tables are written to `experiments/paper_eval/results/`, along with `run_metadata.json`.

## 4. Figure Generation & Manuscript Compilation

Regenerate all publication figures (PDF + 300 DPI PNG) directly from `experiments/paper_eval/results/*.csv` (writes to `../sapex-paper/figures/` when a sibling checkout exists, or `experiments/paper_eval/figures/`, overridable via `SAPEX_FIG_DIR`):

```bash
MPLCONFIGDIR=/tmp/mpl .venv/bin/python experiments/paper_eval/plot_paper_figures.py
```

Compile the IEEE conference manuscript from the companion `sapex-paper` repository (`https://github.com/tjohn327/sapex-paper`):

```bash
cd ../sapex-paper
pdflatex -interaction=nonstopmode conference_101719.tex
bibtex conference_101719
pdflatex -interaction=nonstopmode conference_101719.tex
pdflatex -interaction=nonstopmode conference_101719.tex
```
