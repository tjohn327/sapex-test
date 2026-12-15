#!/usr/bin/env bash
# SAPEX-NG v4.0 Artifact Verification Script
# Verifies:
#   1. C++20 strict syntax & warning-free compile check (-Wall -Wextra -Werror)
#   2. Production Go v4.0 test suite under the race detector (go test -race)
#   3. Cross-language numeric parity (C++20 <-> Go, 29 snapshots, tol <= 1e-6)
#   4. Automated scientific & methodological gate suite (scripts/scientific_gate_check.py)
#   5. Integrity and completeness of frozen v4.0 ns-3.49 and live 19-AS Linux/SCION datasets
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "=== [1/5] C++20 Strict Header Compile Check ==="
g++ -std=c++20 -Wall -Wextra -Werror -Wno-pragma-once-outside-header -x c++-header -fsyntax-only ns3/sapex_v4_core.h
echo "  [OK] ns3/sapex_v4_core.h compiled with 0 warnings."

echo ""
echo "=== [2/5] Production Go v4.0 Tests (-race) ==="
go -C go-sapex test -race -count=1 ./...

echo ""
echo "=== [3/5] Cross-Language Numeric Parity (C++20 <-> Go, 29 snapshots, tol <= 1e-6) ==="
if python3 -c "import pytest" >/dev/null 2>&1; then
    python3 -m pytest -v -s tests/parity/test_v4_parity.py
else
    python3 tests/parity/test_v4_parity.py
fi

echo ""
echo "=== [4/5] Automated Scientific & Methodological Gate Checker ==="
python3 scripts/scientific_gate_check.py

echo ""
echo "=== [5/5] Frozen v4.0 Dataset Provenance & Integrity Check ==="
python3 - <<'PYEOF'
import json
from pathlib import Path

checks = [
    ("experiments/HELDOUT_MANIFEST.json", lambda d: (d.get("status") == "CLEAN" and len(d.get("code_files_sha256", {})) >= 17, f"status={d.get('status')}, frozen_files={len(d.get('code_files_sha256', {}))}")),
    ("experiments/SIM_LIVE_RECONCILIATION.json", lambda d: (len(d.get("matched_pairs", [])) == 7, f"matched_pairs={len(d.get('matched_pairs', []))}")),
    ("experiments/v4_eval/dev_ablation_v4.json", lambda d: (d.get("meta", {}).get("errors", 1) == 0 and d.get("meta", {}).get("completed", 0) == d.get("meta", {}).get("total_jobs", -1) and d.get("meta", {}).get("completed", 0) >= 1300, f"completed={d.get('meta', {}).get('completed')}/{d.get('meta', {}).get('total_jobs')}, errors={d.get('meta', {}).get('errors')}")),
    ("experiments/v4_eval/dev_sensitivity_v4.json", lambda d: (d.get("meta", {}).get("errors", 1) == 0 and d.get("meta", {}).get("completed", 0) == d.get("meta", {}).get("total_jobs", -1) and d.get("meta", {}).get("completed", 0) >= 500, f"completed={d.get('meta', {}).get('completed')}/{d.get('meta', {}).get('total_jobs')}, errors={d.get('meta', {}).get('errors')}")),
    ("experiments/v4_eval/heldout_v4.json", lambda d: (d.get("errors", 1) == 0 and d.get("completed", 0) == d.get("total_jobs", -1) and d.get("completed", 0) == len(d.get("records", [])) and d.get("completed", 0) >= 2500, f"completed={d.get('completed')}/{d.get('total_jobs')}, records={len(d.get('records', []))}, errors={d.get('errors')}")),
    ("experiments/v4_eval/live_testbed_v4.json", lambda d: (all(k in d for k in (
        "RECONCILE", "L1_path_count_agnostic", "L2_tight_rwnd", "L3_kernel_cubic_bbr_coexistence",
        "L4_wireless_and_leo", "L5_token_bucket_policer", "L6_l4s_dualpi2_and_ecn",
        "L7_five_traffic_classes", "L8_zero_trust_failover", "L9_midflow_regime_shift",
        "L10_progressive_enhancement", "L11_live_scion_quic_conn_migration", "L12_live_overhead_summary"
    )), f"top_keys={len(d)}")),
]

for rel, fn in checks:
    p = Path(rel)
    if not p.exists():
        raise SystemExit(f"MISSING dataset: {rel}")
    data = json.loads(p.read_text(encoding="utf-8"))
    ok, msg = fn(data)
    status = "OK" if ok else "FAIL"
    print(f"  [{status}] {rel}: {msg}")
    if not ok:
        raise SystemExit(1)
print("ALL FROZEN SAPEX-NG v4.0 ARTIFACT CHECKS PASSED!")
PYEOF
