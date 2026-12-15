# SAPEX-NG v4.0 Artifact Evaluation & Reproducibility Guide

This repository contains the complete frozen **SAPEX-NG v4.0** artifact: canonical C++20 `ns-3.49` core & shootout harness, production Go v4.0 SCION library (`go-sapex/pkg/v4core`, `pkg/snetshim`, `cmd/sapex-ng`), 29-snapshot C++20 <-> Go cross-language numeric parity suite (`tol <= 1e-6`), automated scientific gate checker, live 19-AS Linux/SCION testbed harness, theory-to-code assumption ledger, cryptographic freeze manifest, and all frozen experimental JSON archives.

---

## 1. One-Command Artifact Verification (No Root / No `ns-3` Required)

Verifies C++20 `-Wall -Wextra -Werror` header compilation, all Go `-race` unit tests, the 29-snapshot C++20 <-> Go golden-vector numeric parity suite (`tol <= 1e-6`), all mechanical scientific gates (`scripts/scientific_gate_check.py`), and JSON completeness of all frozen v4.0 archives:

```bash
./scripts/verify_artifact.sh
```

Requirements: `go >= 1.26.4` (see `go-sapex/go.mod`), `g++ >= 11` (`-std=c++20`), `python3 >= 3.10` (`pytest` optional).

---

## 2. Reproducing the `ns-3.49` Evaluation Suites

All `ns-3.49` runners support environment-variable overrides (`SAPEX_V4_BIN`, `SAPEX_NS3_BIN`, `SAPEX_NS3_LIB`) and CLI flags (`--bin` / `--ns3-bin`, `--lib`, `--workers`, `--out`).

### Build `sapex_v4_shootout` inside `ns-3.49`

```bash
mkdir -p /path/to/ns-3.49/scratch/sapex_v4
cp ns3/sapex_v4_core.h ns3/sapex_v4_shootout.cc /path/to/ns-3.49/scratch/sapex_v4/
cd /path/to/ns-3.49
./ns3 configure --build-profile=optimized --enable-examples=false
./ns3 build sapex_v4_shootout
```

### Run DEV, Sensitivity, and Strictly Unseen Post-Freeze Held-Out Suites

```bash
export SAPEX_V4_BIN=/path/to/ns-3.49/build/scratch/sapex_v4/ns3.49-sapex_v4_shootout-optimized
export SAPEX_NS3_BIN="$SAPEX_V4_BIN"
export SAPEX_NS3_LIB=/path/to/ns-3.49/build/lib

# (A) DEV baselines & unbundled single-factor ablations
python3 experiments/v4_eval/run_dev_ablation_suite.py \
    --mode dev --seeds 5 --workers 128 --out experiments/v4_eval/dev_ablation_v4.json

# (B) +/-25% dimensionless parameter sensitivity sweep on DEV
python3 experiments/v4_eval/run_dev_ablation_suite.py \
    --mode sensitivity --seeds 5 --workers 128 --out experiments/v4_eval/dev_sensitivity_v4.json

# (C) Post-freeze strictly unseen held-out, M=1..100 scale, simultaneous combined impairments,
#     true 300s lifetime SBD FWER, and T2-1..T2-10 publication suite (reads CLEAN HELDOUT_MANIFEST.json)
python3 experiments/v4_eval/run_heldout_suite.py \
    --manifest experiments/HELDOUT_MANIFEST.json \
    --parts heldout,scale,comb,sbdlife,t2 \
    --workers 128 --out experiments/v4_eval/heldout_v4.json
```

---

## 3. Reproducing the Live 19-AS Linux/SCION Emulation Testbed (`RECONCILE` & `L1–L12`)

Requires Linux kernel with `ip netns`, `tc` (`netem`, `tbf`, `fq`, `fq_codel`, `codel`, `dualpi2`), `iperf3`, passwordless `sudo`, and SCION v0.11/v0.12 daemons (`scion-pki`, `scion-dispatcher`, `scion-border-router`, `scion-control-service`, `sciond`, `scion`) in `SAPEX_BIN_DIR`.

```bash
export SAPEX_BIN_DIR=/path/to/bin
export SAPEX_NS3_BIN=/path/to/ns-3.49/build/scratch/sapex_v4/ns3.49-sapex_v4_shootout-optimized
export SAPEX_WORKDIR=/tmp/sapex_scion_100p
export SAPEX_OUT_JSON=experiments/v4_eval/live_testbed_v4.json
export SAPEX_RECON_DIR=experiments/v4_eval/reconcile

# Build production Go v4.0 SCION binary
go -C go-sapex build -o "$SAPEX_BIN_DIR/sapex-ng" ./cmd/sapex-ng

# Provision 19-AS SCION topology (77 daemons across Linux namespaces, 2,880+ paths)
python3 testbed/setup_scion_100paths.py up --bin-dir "$SAPEX_BIN_DIR" --workdir "$SAPEX_WORKDIR"

# (1) Parameter-matched ns-3 vs. Linux emulation reconciliation (7 pairs)
python3 testbed/run_v4_testbed_eval.py --only RECONCILE --fresh

# (2) Full live 19-AS evaluation (L1-L12)
python3 testbed/run_v4_testbed_eval.py --part live1
python3 testbed/run_v4_testbed_eval.py --part live2

# Tear down all SCION daemons and Linux namespaces cleanly
python3 testbed/setup_scion_100paths.py down --workdir "$SAPEX_WORKDIR"
```

---

## 4. Go Unit & Race Tests

```bash
go -C go-sapex test -race -count=1 ./...
```
