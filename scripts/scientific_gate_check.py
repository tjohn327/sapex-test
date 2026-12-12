#!/usr/bin/env python3
"""
SAPEX-NG Automated Scientific & Methodological Gate Checker.

Turns core scientific invariants into a deterministic RED/GREEN executable gate:
  Gate 1: Theorem-to-Code Assumption Ledger & Counterexample Log
  Gate 2: Strict Train / Held-Out Manifest & Parameter Freeze Integrity (SHA-256)
  Gate 3: Core Algorithm Static Methodological Checks (M1, M2, M5, M6 guards)
  Gate 4: Sim-vs-Emulation Matched Reconciliation Check
  Gate 5: Manuscript Statistical Hygiene, Monotonicity & Neutral-Prose Audit (--tex)

Exit code 0 = GREEN (all checked gates passed)
Exit code 1 = RED   (one or more P0 gates blocked)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import List, Tuple


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def clopper_pearson_zero_ub(n: int, alpha: float = 0.05) -> float:
    """Exact one-sided (1 - alpha) upper confidence bound for 0/n Bernoulli events."""
    if n <= 0:
        return 1.0
    return 1.0 - (alpha ** (1.0 / n))


class GateReport:
    def __init__(self) -> None:
        self.failures: List[Tuple[str, str]] = []
        self.passes: List[Tuple[str, str]] = []
        self.warnings: List[Tuple[str, str]] = []

    def fail(self, gate: str, msg: str) -> None:
        self.failures.append((gate, msg))

    def ok(self, gate: str, msg: str) -> None:
        self.passes.append((gate, msg))

    def warn(self, gate: str, msg: str) -> None:
        self.warnings.append((gate, msg))

    def print_summary(self) -> int:
        print("=" * 76)
        print("SAPEX-NG SCIENTIFIC GATE CHECK")
        print("=" * 76)
        for gate, msg in self.passes:
            print(f"[PASS] {gate}: {msg}")
        for gate, msg in self.warnings:
            print(f"[WARN] {gate}: {msg}")
        for gate, msg in self.failures:
            print(f"[FAIL] {gate}: {msg}")
        print("-" * 76)
        status = "GREEN (PASS)" if not self.failures else f"RED (BLOCKED: {len(self.failures)} failures)"
        print(f"VERDICT: {status} | {len(self.passes)} pass, {len(self.warnings)} warn, {len(self.failures)} fail")
        print("=" * 76)
        return 0 if not self.failures else 1


def check_gate1_ledger(repo_root: Path, rep: GateReport) -> None:
    gate = "G1-AssumptionLedger"
    ledger = repo_root / "docs" / "THEORY_ASSUMPTION_LEDGER.md"
    if not ledger.exists():
        rep.fail(gate, f"Missing {ledger.relative_to(repo_root)} (required theorem-to-code assumption ledger & counterexample log).")
        return

    text = ledger.read_text(encoding="utf-8")
    table_rows = [ln for ln in text.splitlines() if ln.strip().startswith("|") and "---" not in ln]
    if len(table_rows) < 2:
        rep.fail(gate, "THEORY_ASSUMPTION_LEDGER.md has no populated assumption table rows.")
        return

    open_gaps = re.findall(r"\|\s*OPEN\s*\|", text, flags=re.IGNORECASE)
    if open_gaps:
        rep.fail(gate, f"Found {len(open_gaps)} OPEN assumption gap(s) in THEORY_ASSUMPTION_LEDGER.md.")
    else:
        rep.ok(gate, f"Assumption ledger present with {len(table_rows) - 1} rows and 0 OPEN gaps.")

    if not re.search(r"counterexample|falsif", text, flags=re.IGNORECASE):
        rep.fail(gate, "THEORY_ASSUMPTION_LEDGER.md lacks a Counterexample / Falsification section.")
    else:
        rep.ok(gate, "Counterexample / falsification log present in assumption ledger.")


def check_gate2_heldout(repo_root: Path, rep: GateReport) -> None:
    gate = "G2-HeldOutManifest"
    manifest_path = repo_root / "experiments" / "HELDOUT_MANIFEST.json"
    if not manifest_path.exists():
        rep.fail(gate, f"Missing {manifest_path.relative_to(repo_root)} (strict train/held-out freeze manifest).")
        return

    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        rep.fail(gate, f"Invalid JSON in HELDOUT_MANIFEST.json: {exc}")
        return

    status = str(data.get("status", "")).upper()
    if status != "CLEAN":
        rep.fail(gate, f"HELDOUT_MANIFEST.json status is '{status}' (must be 'CLEAN'; regenerate unseen suite if BURNED).")
    else:
        rep.ok(gate, "HELDOUT_MANIFEST.json status is CLEAN.")

    # Verify frozen code SHA-256 hashes match files on disk (catches post-freeze parameter tuning!)
    frozen_hashes = data.get("code_files_sha256", {})
    if not isinstance(frozen_hashes, dict) or not frozen_hashes:
        rep.fail(gate, "HELDOUT_MANIFEST.json missing 'code_files_sha256' map to detect post-freeze parameter tuning.")
    else:
        mismatches = []
        for rel_path, expected_hash in frozen_hashes.items():
            fp = repo_root / rel_path
            if not fp.exists():
                mismatches.append(f"{rel_path} (missing)")
            else:
                actual = sha256_file(fp)
                if actual != expected_hash:
                    mismatches.append(f"{rel_path} (MODIFIED after freeze!)")
        if mismatches:
            rep.fail(gate, "Post-freeze code drift detected (manifest BURNED): " + ", ".join(mismatches))
        else:
            rep.ok(gate, f"All {len(frozen_hashes)} frozen code files match recorded SHA-256 digests.")

    # Verify required breadth (unseen topologies, M>=50 scale sweep, combined impairments, matched/oracle baselines)
    if not data.get("unseen_topologies"):
        rep.fail(gate, "HELDOUT_MANIFEST.json missing 'unseen_topologies' entries.")
    scale_flows = data.get("scale_flows", [])
    if not scale_flows or max(scale_flows) < 50:
        rep.fail(gate, f"HELDOUT_MANIFEST.json 'scale_flows'={scale_flows} must include multi-flow scale M >= 50 (e.g., [1, 6, 10, 50, 100]).")
    else:
        rep.ok(gate, f"Multi-flow scale sweep covers M={scale_flows}.")

    if not data.get("combined_impairments"):
        rep.fail(gate, "HELDOUT_MANIFEST.json missing 'combined_impairments' simultaneous stress scenarios.")

    required_baselines = {"mp_bbrv3_uncoupled", "rfc8382_sbd", "oracle_path", "oracle_sbd"}
    present_baselines = set(data.get("baselines", []))
    missing_b = sorted(required_baselines - present_baselines)
    if missing_b:
        rep.fail(gate, f"HELDOUT_MANIFEST.json missing required matched/oracle baselines: {missing_b}.")
    else:
        rep.ok(gate, "Required matched (MP-BBRv3, RFC 8382) and oracle baselines declared.")

    ablations = set(data.get("single_factor_ablations", []))
    if "dpp_vs_disjoint" not in ablations:
        rep.fail(gate, "HELDOUT_MANIFEST.json missing 'dpp_vs_disjoint' single-factor curation ablation.")


def check_gate3_core_code(repo_root: Path, core_override: Path | None, rep: GateReport) -> None:
    gate = "G3-CoreMethodGuards"
    if core_override is not None:
        core_path = core_override
    else:
        v4 = repo_root / "ns3" / "sapex_v4_core.h"
        v3 = repo_root / "ns3" / "sapex_v3_core.h"
        core_path = v4 if v4.exists() else v3

    if not core_path.exists():
        rep.fail(gate, f"Core C++ file not found: {core_path}")
        return

    src = core_path.read_text(encoding="utf-8")
    rel = core_path.relative_to(repo_root) if core_path.is_relative_to(repo_root) else core_path

    # M1 guard: LinearDetrend combined with raw SylvesterHadamard without trend-orthogonal filtering / masked QR
    has_lin_detrend = "LinearDetrend(" in src
    has_trend_ortho = bool(re.search(r"popcount|TREND_ORTHO|TrendOrthogonal|GramSchmidt|OrthogonalizeBasis", src, re.IGNORECASE))
    if has_lin_detrend and not has_trend_ortho:
        rep.fail(gate, f"[M1] {rel}: LinearDetrend() used without trend-orthogonal Walsh codes (popcount>=2) or basis orthogonalization (breaks Hadamard covariance).")
    else:
        rep.ok(gate, f"[M1] {rel}: No unorthogonalized LinearDetrend + Hadamard covariance violation detected.")

    # M1b guard: Anytime-valid e-process / sequential control rather than unbounded per-epoch z-test / Stouffer
    has_eprocess = bool(re.search(r"e_value|e_process|EProcess|martingale|Ville|alpha_spend", src, re.IGNORECASE))
    if not has_eprocess:
        rep.fail(gate, f"[M1] {rel}: No anytime-valid e-process / sequential lifetime FWER mechanism found (unbounded multi-epoch FP blowup).")
    else:
        rep.ok(gate, f"[M1] {rel}: Sequential/anytime-valid lifetime error control marker present.")

    # M2 guard: Blanket sbl_edges blacklisting of all shared_u without exoneration / fractional suspicion
    blanket_sbl = bool(re.search(r"for\s*\([^)]*shared_u\)\s*graph\.sbl_edges\[", src))
    has_exoneration = bool(re.search(r"exonerate|Exonerate|edge_suspicion|suspicion", src, re.IGNORECASE))
    if blanket_sbl and not has_exoneration:
        rep.fail(gate, f"[M2] {rel}: Blanket sbl_edges blacklisting over all shared_u without quiet-path exoneration / fractional suspicion.")
    else:
        rep.ok(gate, f"[M2] {rel}: Shared-edge localization avoids unconditional blanket blacklisting.")

    # M5 guard: Unprincipled empirical n_c exponents (e.g., 2.4, 2.3, 0.16) without first-principles derivation marker
    empirical_pow = re.findall(r"pow\s*\([^;]*n_c[^;]*,\s*(2\.[1-9]|1\.[1-9]|[3-9]\.[1-9])\s*\)", src)
    if empirical_pow and "FIRST_PRINCIPLES_DERIVED" not in src:
        rep.fail(gate, f"[M5] {rel}: Found unprincipled fractional n_c power-law exponents {sorted(set(empirical_pow))} (breaks across synchronized vs. independent drops).")
    else:
        rep.ok(gate, f"[M5] {rel}: No unprincipled fractional n_c CUBIC/Reno exponents detected.")

    # M6 guard: Self-SNR power witness + passive SBD handoff to prevent collective SBD blindness
    has_self_snr = bool(re.search(r"self_snr|self_z|z_self|SelfSnr|ComputeSelfZ", src, re.IGNORECASE))
    has_passive_sbd = bool(re.search(r"passive_sbd|PassiveSbd|Rfc8382|skew_est|var_est|freq_est", src, re.IGNORECASE))
    if not (has_self_snr and has_passive_sbd):
        rep.fail(gate, f"[M6] {rel}: Missing self-SNR power witness ({has_self_snr}) and/or passive SBD handoff ({has_passive_sbd}) — vulnerable to collective SBD blindness at M>=6 flows.")
    else:
        rep.ok(gate, f"[M6] {rel}: Self-SNR power gating + passive SBD handoff present.")


def check_gate4_reconciliation(repo_root: Path, rep: GateReport) -> None:
    gate = "G4-SimLiveReconcile"
    rec_path = repo_root / "experiments" / "SIM_LIVE_RECONCILIATION.json"
    if not rec_path.exists():
        rep.fail(gate, f"Missing {rec_path.relative_to(repo_root)} (controlled parameter-matched ns-3 vs. Linux emulation reconciliation).")
        return

    try:
        data = json.loads(rec_path.read_text(encoding="utf-8"))
    except Exception as exc:
        rep.fail(gate, f"Invalid JSON in SIM_LIVE_RECONCILIATION.json: {exc}")
        return

    pairs = data.get("matched_pairs", [])
    if not pairs:
        rep.fail(gate, "SIM_LIVE_RECONCILIATION.json has no matched_pairs entries.")
        return

    unexplained = []
    for item in pairs:
        name = item.get("scenario", "unnamed")
        sim_v = float(item.get("sim_value", 0.0))
        live_v = float(item.get("live_value", 0.0))
        denom = max(abs(sim_v), abs(live_v), 1e-9)
        rel_diff_pct = 100.0 * abs(sim_v - live_v) / denom
        if rel_diff_pct > 10.0 and not item.get("isolated_root_cause_verified", False):
            unexplained.append(f"{name} (sim={sim_v}, live={live_v}, delta={rel_diff_pct:.1f}%)")
    if unexplained:
        rep.fail(gate, "Unreconciled >10% sim-vs-emulation discrepancies: " + "; ".join(unexplained))
    else:
        rep.ok(gate, f"All {len(pairs)} matched sim-vs-emulation pairs reconciled within <=10% or isolated.")


def check_gate5_manuscript(tex_path: Path, rep: GateReport) -> None:
    gate = "G5-ManuscriptAudit"
    if not tex_path.exists():
        rep.fail(gate, f"Manuscript file not found: {tex_path}")
        return

    raw = tex_path.read_text(encoding="utf-8")
    # Strip LaTeX comments (preserving escaped \%)
    lines = [re.sub(r"(?<!\\)%.*$", "", ln) for ln in raw.splitlines()]
    text = "\n".join(lines)

    # 1. Promotional / non-neutral language
    promo_patterns = [
        (r"\bflagship\b", "flagship"),
        (r"\bcandid\b", "candid"),
        (r"\bhonest limitations?\b", "honest limitation(s)"),
        (r"\bevery pillar is necessary\b", "every pillar is necessary"),
        (r"\bsilver bullet\b", "silver bullet"),
        (r"\bzero off-diagonal regression\b", "zero off-diagonal regression"),
    ]
    found_promo = []
    for pat, label in promo_patterns:
        hits = re.findall(pat, text, flags=re.IGNORECASE)
        if hits:
            found_promo.append(f"'{label}' (x{len(hits)})")
    if found_promo:
        rep.fail(gate, "Promotional or overclaimed wording: " + ", ".join(found_promo))
    else:
        rep.ok(gate, "No flagged promotional/overclaimed phrases in LaTeX.")

    # 2. False "bit-exact" alongside nonzero float discrepancy
    for m in re.finditer(r"bit[- ]exact", text, flags=re.IGNORECASE):
        window = text[max(0, m.start() - 250):min(len(text), m.end() + 250)]
        if re.search(r"10\^\{?-|e-\d+|3\.97", window):
            rep.fail(gate, "Manuscript claims 'bit-exact' alongside nonzero floating-point discrepancy.")
            break

    # 3. TAPS RFC 9621/9622 misattribution
    if re.search(
        r"(all\s+)?(five|5)\s+(?:canonical\s+)?(?:IETF\s+Transport\s+Services\s*\(TAPS\)|TAPS)\s+(?:traffic\s+)?classes"
        r"|canonical\s+TAPS\s+(traffic\s+)?classes",
        text,
        flags=re.IGNORECASE,
    ):
        rep.fail(gate, "Misattributes C1-C5 as 'all five / canonical TAPS classes' (RFCs 9621/9622 define transport properties, not 5 fixed classes).")

    # 4. Mathematical monotonicity verification on sentences claiming "monotonically"
    mono_errors = []
    for m in re.finditer(r"monotonic\w*(?:(?!\.\s|\n).){0,220}", text, flags=re.IGNORECASE):
        snippet = m.group(0)
        chain_match = re.search(
            r"(\d+(?:\.\d+)?(?:\s*(?:\\rightarrow|\\to|->|→)\s*\d+(?:\.\d+)?)+)",
            snippet,
        )
        if chain_match:
            vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", chain_match.group(1))]
            if len(vals) >= 3:
                inc = all(vals[i] <= vals[i + 1] for i in range(len(vals) - 1))
                dec = all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))
                if not (inc or dec):
                    mono_errors.append(f"{vals} in '{chain_match.group(1).strip()}'")
    if mono_errors:
        rep.fail(gate, "Mathematically false monotonicity claim(s): " + "; ".join(mono_errors))
    else:
        rep.ok(gate, "All explicit arrow-chain monotonicity claims verified.")

    # 5. Zero-FP denominator & Clopper-Pearson check
    if re.search(r"(?:zero|0)\s+[^\n]{0,35}(?:false positives?|FPs?)\s*(?:/|across|of)\s*259", text, flags=re.IGNORECASE):
        rep.fail(gate, "Zero-FP claim uses total trial count (259) instead of eligible disjoint-SBD opportunity denominator.")

    zero_ratios = re.findall(r"\b0\s*/\s*(\d+)\b", text)
    if zero_ratios:
        max_ub = max(clopper_pearson_zero_ub(int(n)) for n in zero_ratios if int(n) > 0)
        if not re.search(r"Clopper|upper\s+(confidence\s+)?bound|95\\%\s+(?:UB|CI|upper)", text, flags=re.IGNORECASE):
            rep.fail(gate, f"Found 0/N counts ({zero_ratios}; max 95% UB={100*max_ub:.2f}%) without explicit Clopper-Pearson upper confidence bound.")

    # 6. Lifetime FWER check (prevent per-epoch only reporting)
    if re.search(r"FWER", text) and not re.search(r"anytime[- ]valid|e-process|Ville|per-connection|per-hour|lifetime\s+FWER", text, flags=re.IGNORECASE):
        rep.fail(gate, "Manuscript reports FWER without addressing connection-lifetime / anytime-valid multi-epoch FWER.")

    # 7. Anonymized artifact check (avoid withholding artifact until acceptance)
    if re.search(r"(released|available|published)\s+upon\s+acceptance", text, flags=re.IGNORECASE) and not re.search(r"anonymiz", text, flags=re.IGNORECASE):
        rep.fail(gate, "Artifact deferred 'upon acceptance' without providing an anonymized review artifact.")


def main() -> int:
    parser = argparse.ArgumentParser(description="SAPEX-NG Scientific Gate Checker")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent, help="Path to sapex-test repo")
    parser.add_argument("--core", type=Path, default=None, help="Override core C++ file path")
    parser.add_argument("--tex", type=Path, default=None, help="Optional LaTeX manuscript path to audit")
    args = parser.parse_args()

    rep = GateReport()
    check_gate1_ledger(args.repo, rep)
    check_gate2_heldout(args.repo, rep)
    check_gate3_core_code(args.repo, args.core, rep)
    check_gate4_reconciliation(args.repo, rep)
    if args.tex is not None:
        check_gate5_manuscript(args.tex, rep)

    return rep.print_summary()


if __name__ == "__main__":
    sys.exit(main())
