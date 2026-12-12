# SAPEX-NG v3.2 Artifact Evaluation & Reproducibility Guide

This repository contains the complete frozen `v3.2-paper-frozen` artifact for **SAPEX-NG v3.2**: C++20 `ns-3.49` core & shootout harness, production Go v3.2 SCION library (`go-sapex`), reference Python core (`sapex_v3_core.py`), 11-trace cross-language golden-vector parity suite, live 19-AS Linux 7.0 SCION v0.11 testbed harness, formal proofs, and all frozen experimental JSON archives.

---

## 1. One-Command Artifact Verification (No Root / No `ns-3` Required, ~20 s)

Runs all Go unit & race-detector tests, compiles and executes the 11-trace C++20 ↔ Go ↔ Python golden-vector parity suite (`0.000e+00` C++↔Go, `< 1e-11` C++↔Python), and validates completeness of all frozen experimental JSON archives:

```bash
./scripts/verify_artifact.sh
```

Requirements: `go >= 1.22`, `g++ >= 11` (`-std=c++20`), `python3 >= 3.10` (`pytest` optional).

---

## 2. Reproducing the `ns-3.49` Tier-2 Evaluation (`4,575` Total Packet-Level Runs)

All `ns-3.49` runners support environment-variable overrides (`SAPEX_NS3_BIN`, `SAPEX_NS3_LIB`, `SAPEX_OUT_JSON`, `SAPEX_CPU_OUT_JSON`, `SAPEX_ABL_OUT_JSON`) as well as CLI flags (`--bin`, `--lib`, `--workers`, `--out`).

### Build `sapex_v3_shootout` inside `ns-3.49`

```bash
mkdir -p /path/to/ns-3.49/scratch/sapex_v3
cp ns3/sapex_v3_core.h ns3/sapex_v3_shootout.cc /path/to/ns-3.49/scratch/sapex_v3/
cd /path/to/ns-3.49
./ns3 configure --build-profile=optimized --enable-examples=false
./ns3 build sapex_v3_shootout
```

### Run All Three `ns-3.49` Suites

```bash
export SAPEX_NS3_BIN=/path/to/ns-3.49/build/scratch/sapex_v3/ns3.49-sapex_v3_shootout-optimized
export SAPEX_NS3_LIB=/path/to/ns-3.49/build/lib

# (A) Full 2,730-run Tier-2 matrix (T2-1..T2-10, 9 algorithms, n=10-20 seeds/cell)
python3 experiments/v3_shootout/run_ns3_tier2_shootout.py \
    --workers 128 --out experiments/v3_shootout/ns3_tier2_shootout_results.json

# (B) 35-run sequential single-process isolated CPU & RAM benchmark (workers=1)
python3 experiments/v3_shootout/run_ns3_cpu_isolated.py \
    --out experiments/v3_shootout/ns3_tier2_cpu_isolated.json

# (C) 1,810-run LOO mechanism ablations (9x9), +/-25%/+/-50% sensitivity sweeps & Lock-In SNR frontier
python3 experiments/v3_shootout/run_ns3_ablations_and_sensitivity.py \
    --workers 128 --seeds 10 --out experiments/v3_shootout/ns3_v32_ablations_sensitivity.json
```

---

## 3. Reproducing the Live 19-AS Linux 7.0 SCION v0.11 Testbed (`L1–L12`)

Requires Linux kernel with `ip netns`, `tc` (`netem`, `tbf`, `fq_codel`, `codel`, `dualpi2`), `iperf3`, passwordless `sudo`, and SCION v0.11 binaries (`scion-pki`, `scion-dispatcher`, `scion-border-router`, `scion-control-service`, `sciond`, `scion`) in `BIN_DIR`.

```bash
# Build unified Go v3.2 SCION binary
go -C go-sapex build -o /path/to/bin/sapex-ng ./cmd/sapex-ng

# Provision 19-AS SCION topology (77 daemons across 21 Linux netns, 2,880+ paths)
python3 testbed/setup_scion_100paths.py up --bin-dir /path/to/bin --workdir /tmp/scion_100p

# Execute full unified single-binary suite (L1-L12)
python3 testbed/run_v32_testbed_eval.py --fresh --part all \
    --bin-dir /path/to/bin --setup-py testbed/setup_scion_100paths.py \
    --workdir /tmp/scion_100p --out experiments/phase4_testbed/testbed_v32_results.json

# Tear down all SCION daemons and Linux namespaces cleanly
python3 testbed/setup_scion_100paths.py down --workdir /tmp/scion_100p
```

---

## 4. Go Microbenchmarks

```bash
go -C go-sapex test -race -count=1 ./...
go -C go-sapex test -bench='BenchmarkTick|BenchmarkOnAck' -benchmem ./pkg/v3core
```

---

## 5. Frozen Manuscript Companion Repository

The IEEE Transactions double-column LaTeX manuscript and plotting pipeline are maintained in the companion repository: [`https://github.com/tjohn327/sapex-paper`](https://github.com/tjohn327/sapex-paper).
