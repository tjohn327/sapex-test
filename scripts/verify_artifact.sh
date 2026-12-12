#!/usr/bin/env bash
# SAPEX-NG v3.2 Artifact Verification Script
# Verifies:
#   1. Production Go v3.2 test suite under the race detector (go test -race)
#   2. Cross-language golden-vector parity (C++20 <-> Go <-> Python, 11 traces, max |diff| < 1e-6)
#   3. Integrity and completeness of frozen ns-3.49 and live Linux 7.0 SCION datasets
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "=== [1/3] Production Go v3.2 Tests (-race) ==="
go -C go-sapex test -race -count=1 ./...

echo ""
echo "=== [2/3] Cross-Language Golden-Vector Parity (C++20 <-> Go <-> Python) ==="
if python3 -c "import pytest" >/dev/null 2>&1; then
    python3 -m pytest -v -s tests/parity/test_cross_lang_parity.py
else
    python3 tests/parity/test_cross_lang_parity.py
fi

echo ""
echo "=== [3/3] Frozen Dataset Provenance & Integrity Check ==="
python3 - <<'PYEOF'
import json
from pathlib import Path

checks = [
    ("experiments/v3_shootout/ns3_tier2_shootout_results.json", lambda d: (d["meta"]["completed"] == 2730 and d["meta"]["errors"] == 0, f"completed={d['meta']['completed']}, errors={d['meta']['errors']}")),
    ("experiments/v3_shootout/ns3_tier2_cpu_isolated.json", lambda d: (len(d["runs"]) == 35, f"runs={len(d['runs'])}")),
    ("experiments/v3_shootout/ns3_v32_ablations_sensitivity.json", lambda d: (d["meta"]["completed"] >= 1800 and d["meta"]["errors"] == 0, f"completed={d['meta']['completed']}, errors={d['meta']['errors']}")),
    ("experiments/phase4_testbed/testbed_v32_results.json", lambda d: (all(k in d for k in ("L1_path_count_agnostic", "L3_kernel_cubic_bbr_coexistence", "L6_l4s_dualpi2_and_ecn", "L7_five_traffic_classes", "L11_live_scion_mpquic_migration", "L12_live_overhead_summary")), f"top_keys={len(d)}")),
]

for rel, fn in checks:
    p = Path(rel)
    if not p.exists():
        raise SystemExit(f"MISSING dataset: {rel}")
    data = json.loads(p.read_text())
    ok, msg = fn(data)
    status = "OK" if ok else "FAIL"
    print(f"  [{status}] {rel}: {msg}")
    if not ok:
        raise SystemExit(1)
print("ALL FROZEN ARTIFACT CHECKS PASSED!")
PYEOF
