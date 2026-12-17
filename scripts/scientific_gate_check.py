#!/usr/bin/env python3
r"""
SAPEX-NG Automated Scientific & Methodological Gate Checker (HARDENED v16).

Closes ALL adversarial bypasses caught by Hostile ToN Audit Rounds 1..15:
  - Gate 1: Strict CommonMark GFM §4.10 pipe splitting (only `\|` escapes a pipe; unescaped `|`
    inside `$...$` or `` `...` `` splits cells and triggers a column-count mismatch failure),
    iterative `html.unescape` + genuine HTML-tag-only stripping (`</?[A-Za-z]...>` so math `<`/`<=`/`->`
    is never erased and `&#79;PEN` cannot smuggle!), and rejects OPEN/FALSIFIED/TODO/PENDING/WIP/UNVERIFIED/DEFERRED/PARTIAL qualifiers.
  - Gate 2: Cryptographically sound Git freeze (no SHA-1 self-reference Catch-22!): verifies full
    40-char hex `git_commit` is an ancestor of `HEAD` (`git merge-base --is-ancestor`), ZERO
    post-freeze diff on every frozen code file between `git_commit` and `HEAD`, every frozen code
    file tracked in both `git_commit` and `HEAD` with matching SHA-256 and clean working tree,
    AND `experiments/HELDOUT_MANIFEST.json` tracked in `HEAD` and clean in working tree.
  - Gate 3: Integrated ISO C++20 [lex.phases] single-pass character lexer (physical `\`+NL line
    splicing inside the character lexer so `// R"(` cannot disable splicing on live code!) +
    safe constant-expression evaluator (`0X0`, `1-1`, `!true`, `0b0`; unsigned `u`/`U` literals treated
    conservatively as unknown to prevent signed/unsigned inversion like `0u - 1u < 0`) with DUAL
    conservative preprocessor views (full-file non-underscore single-branch header guards only, blocking
    `#ifndef __cplusplus` spoofing!) + Go `//go:build`/`// +build` dual-conservative tag handling;
    balanced `for`-loop header & body parser (C++ `.size()`/`push_back`/`emplace_back`, Go `;`/selector-chain
    `append(s.SBLEdges, ...)`/`maps.Copy`, range-insert); balanced-paren M5 `pow` + `exp/log`.
  - Gate 4: Strict `isinstance(artifact_path, str)`, finite real checks (rejecting `bool`),
    in-repo non-self artifact verification recomputing `post_isolation_rel_diff_pct` from raw values.
  - Gate 5: Multiline LaTeX tabular row joining (`\\` / `\tabularnewline`), checks EVERY `k/N`
    cell (including `k >= 4` and same-cell `0/150 (X\%)` and `1s95UB` headers!) against its UB/CI
    column, supports BOTH `[0, X\%]` and `[0, X]\%` interval syntax in prose & tables, and checks ALL
    signed arrow chains (incl. negative values like `-1.49 -> -2.00 -> -0.12`) across abbreviations
    (`e.g.`, `Fig.`, `Sec.`) and LaTeX spacing/text commands (`\,`, `\text{...}`).

Exit code 0 = GREEN (all checked gates passed)
Exit code 1 = RED   (one or more P0 gates blocked)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import List, Tuple


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def exact_clopper_pearson_ub_1s(k: int, n: int, alpha: float = 0.05) -> float:
    """Exact one-sided (1 - alpha) Clopper-Pearson upper confidence bound via log-space binomial CDF."""
    if n <= 0 or k >= n:
        return 1.0
    if k <= 0:
        return 1.0 - (alpha ** (1.0 / n))

    def binom_cdf(p: float) -> float:
        if p <= 0.0:
            return 1.0
        if p >= 1.0:
            return 0.0
        lp = math.log(p)
        lq = math.log1p(-p)
        log_nf = math.lgamma(n + 1)
        tot = 0.0
        for i in range(k + 1):
            tot += math.exp(log_nf - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq)
        return tot

    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if binom_cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _is_hex_or_digit(ch: str) -> bool:
    return ch in "0123456789abcdefABCDEF"


def _skip_cpp_splices(text: str, i: int) -> int:
    """ISO C++20 [lex.phases] Phase-2 line splice skipping: `\\` + optional [ \\t]* + `\\n`."""
    n = len(text)
    while i < n and text[i] == "\\":
        j = i + 1
        while j < n and text[j] in (" ", "\t"):
            j += 1
        if j < n and text[j] == "\n":
            i = j + 1
            continue
        break
    return i


def _peek_cpp_logical(text: str, i: int) -> tuple[str, int]:
    """Return (logical_char, pos_immediately_after_char) skipping C++20 Phase-2 splices."""
    j = _skip_cpp_splices(text, i)
    if j >= len(text):
        return "", j
    return text[j], j + 1


def _cpp_raw_prefix_from_out(out: list[str]) -> int | None:
    """Check if the tail of `out` forms a valid C++20 raw string prefix (`""`, `u`, `U`, `L`, `u8`)."""
    k = len(out)
    if k == 0 or not _is_ident_char(out[-1]):
        return 0
    if k >= 2 and out[-2] == "u" and out[-1] == "8" and (k == 2 or not _is_ident_char(out[-3])):
        return 2
    if out[-1] in ("u", "U", "L") and (k == 1 or not _is_ident_char(out[-2])):
        return 1
    return None


def _lex_c_go_comments_and_strings(src: str, lang: str = "cpp") -> str:
    """
    Integrated ISO C++20 / Go single-pass character lexer (HARDENED v16):
      - Strips UTF-8 BOM (`\\ufeff`) at file start before lexing.
      - C++20 Phase-2 physical line splicing (`\\` + [ \\t]* + `\\n`) is integrated directly into the
        character lexer (never runs as a pre-pass that can be hijacked by `// R"(`!).
      - Inside genuine C++20 raw strings `(u8|u|U|L)?R"delim(...)delim"` (which can ONLY open in
        normal code), raw bytes are scanned WITHOUT splicing, matching ISO C++20 [lex.phases].
      - Strips `//`, `/*...*/`, `"..."`, C++20 raw strings, and Go backtick raw strings; replaces
        C++ single-quoted character literals (`'a'`, `'\\0'`, etc., outside numeric digit separators)
        with conservative unknown token ` __CHAR_LIT__ ` so `#if 'a' + 0` / `#if 'a' - 97` cannot invert!
    """
    is_cpp = lang != "go"
    text = src.lstrip("\ufeff").replace("\r\n", "\n")
    out: list[str] = []
    i = 0
    n = len(text)
    in_num = False

    while i < n:
        if is_cpp:
            i = _skip_cpp_splices(text, i)
            if i >= n:
                break
            ch = text[i]
            nxt, after_nxt = _peek_cpp_logical(text, i + 1)
        else:
            ch = text[i]
            nxt = text[i + 1] if i + 1 < n else ""
            after_nxt = i + 2

        # Line comment // (including C++20 `/\`+NL+`/` and spliced continuation lines!)
        if ch == "/" and nxt == "/":
            in_num = False
            out.append(" ")
            i = after_nxt
            while i < n:
                if is_cpp:
                    i = _skip_cpp_splices(text, i)
                    if i >= n:
                        break
                if text[i] == "\n":
                    break
                i += 1
            continue

        # Block comment /* ... */
        if ch == "/" and nxt == "*":
            in_num = False
            out.append(" ")
            i = after_nxt
            while i < n:
                if is_cpp:
                    i = _skip_cpp_splices(text, i)
                    if i >= n:
                        break
                    c0 = text[i]
                    c1, after_c1 = _peek_cpp_logical(text, i + 1)
                else:
                    c0 = text[i]
                    c1 = text[i + 1] if i + 1 < n else ""
                    after_c1 = i + 2
                if c0 == "*" and c1 == "/":
                    i = after_c1
                    break
                if (not is_cpp) and c0 == "\n":
                    out.append("\n")
                i += 1
            continue

        # C++20 raw string literal: (u8|u|U|L)?R"delim(...)delim" (ONLY in normal code, never inside comments!)
        if is_cpp and ch == "R" and nxt == '"':
            pref_len = _cpp_raw_prefix_from_out(out)
            if pref_len is not None:
                # Raw string content starts immediately after physical `"` (ISO C++20 reverts splicing inside raw strings)
                quote_end = after_nxt
                paren = text.find("(", quote_end)
                if paren != -1 and paren - quote_end <= 16:
                    delim = text[quote_end:paren]
                    if not any(c in delim for c in " \t\r\n\\()"):
                        end_tok = ")" + delim + '"'
                        end_pos = text.find(end_tok, paren + 1)
                        for _ in range(pref_len):
                            if out:
                                out.pop()
                        out.append(" ")
                        in_num = False
                        if end_pos == -1:
                            break
                        out.extend("\n" for c in text[quote_end : end_pos + len(end_tok)] if c == "\n")
                        i = end_pos + len(end_tok)
                        continue

        # Single-quoted char/rune literal '...' (skip C++14/20 digit separators ONLY inside numeric literals!)
        if ch == "'":
            if is_cpp and in_num and _is_hex_or_digit(nxt):
                out.append(ch)
                i += 1
                continue
            in_num = False
            out.append(" __CHAR_LIT__ " if is_cpp else " ")
            i += 1
            while i < n:
                if is_cpp:
                    i = _skip_cpp_splices(text, i)
                    if i >= n:
                        break
                if text[i] == "'" or text[i] == "\n":
                    if text[i] == "'":
                        i += 1
                    break
                if text[i] == "\\":
                    _, i = _peek_cpp_logical(text, i + 1)
                else:
                    i += 1
            continue

        # Double-quoted string literal "..."
        if ch == '"':
            in_num = False
            out.append(" __CHAR_LIT__ " if is_cpp else " ")
            i += 1
            while i < n:
                if is_cpp:
                    i = _skip_cpp_splices(text, i)
                    if i >= n:
                        break
                if text[i] == '"':
                    i += 1
                    break
                if text[i] == "\\":
                    c_esc, next_pos = _peek_cpp_logical(text, i + 1)
                    if c_esc == "\n":
                        out.append("\n")
                    i = next_pos
                else:
                    if text[i] == "\n":
                        out.append("\n")
                    i += 1
            continue

        # Go backtick raw string literal `...`
        if not is_cpp and ch == "`":
            in_num = False
            out.append(" __CHAR_LIT__ " if is_cpp else " ")
            i += 1
            while i < n and text[i] != "`":
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            if i < n and text[i] == "`":
                i += 1
            continue

        # Update numeric-literal state strictly
        if in_num:
            if not (
                ch.isalnum()
                or ch == "."
                or (ch in "+-" and out and out[-1] in "eEpP")
            ):
                in_num = False
        else:
            prev_ch = out[-1] if out else ""
            if ch.isdigit() and not _is_ident_char(prev_ch):
                in_num = True

        out.append(ch)
        i += 1

    return "".join(out)


_CPP_EXPR_TOK_RE = re.compile(
    r"\s*(?:"
    r"(0[xX][0-9a-fA-F'][0-9a-fA-F']*[uUlL]{0,3}|0[bB][01'][01']*[uUlL]{0,3}|(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?[fFlL]?|\d+[eE][+-]?\d+[fFlL]?|0[0-7']*[uUlL]{0,3}|[1-9][0-9']*[uUlL]{0,3})"
    r"|(\|\||&&|==|!=|<=|>=|<<|>>|[+\-*/%!~&^|<>()])"
    r"|([A-Za-z_]\w*)"
    r"|(\S)"
    r")"
)
_CPP_ALT_OPS = {
    "not": "!",
    "and": "&&",
    "or": "||",
    "not_eq": "!=",
    "bitand": "&",
    "bitor": "|",
    "xor": "^",
    "compl": "~",
}


def _eval_cpp_const_value(
    expr: str,
    shadowed_bools: set[str] | None = None,
    allow_ext: bool = False,
) -> int | float | None:
    """
    Safe recursive-descent evaluator for pure C++ constant expressions (no Python `eval`).
    - When `allow_ext=False` (preprocessor `#if`/`#elif`): strictly integer constants; unsigned `u`/`U`
      and float literals return `None` conservatively so signed/unsigned `#if` wraparound cannot invert views.
    - When `allow_ext=True` (C++20/Go dead-branch & constant `switch` analysis): also supports C++20
      alternative tokens (`not`/`and`/`or`/`not_eq`), `nullptr`/`NULL`, float literals (`0.0`/`0.0f`),
      and safe unsigned literals (`0u`/`0ul`, rejecting unsigned subtraction underflow).
    """
    blocked_bools = shadowed_bools or set()
    tokens: list[tuple[str, object]] = []
    pos = 0
    n = len(expr)
    has_unsigned = False
    while pos < n:
        m = _CPP_EXPR_TOK_RE.match(expr, pos)
        if not m:
            break
        pos = m.end()
        num_s, op_s, id_s, bad_s = m.groups()
        if bad_s is not None:
            return None
        if num_s is not None:
            is_float = ("." in num_s) or (
                not num_s.startswith(("0x", "0X", "0b", "0B")) and ("e" in num_s or "E" in num_s)
            )
            if is_float:
                if not allow_ext:
                    return None
                fs = num_s.replace("'", "").rstrip("fFlL")
                try:
                    fval = float(fs)
                except ValueError:
                    return None
                if not math.isfinite(fval):
                    return None
                tokens.append(("FLT", fval))
                continue
            is_u = ("u" in num_s) or ("U" in num_s)
            if is_u and not allow_ext:
                return None
            if is_u:
                has_unsigned = True
            s = num_s.replace("'", "").rstrip("uUlL")
            try:
                if s.startswith(("0x", "0X")):
                    val = int(s, 16)
                elif s.startswith(("0b", "0B")):
                    val = int(s, 2)
                elif len(s) > 1 and s.startswith("0"):
                    val = int(s, 8)
                else:
                    val = int(s, 10)
            except ValueError:
                return None
            if val < 0 or val >= (1 << 63):
                return None
            tokens.append(("NUM", val))
        elif op_s is not None:
            tokens.append(("OP", op_s))
        elif id_s is not None:
            if id_s == "true" and "true" not in blocked_bools:
                tokens.append(("NUM", 1))
            elif id_s == "false" and "false" not in blocked_bools:
                tokens.append(("NUM", 0))
            elif allow_ext and id_s in ("nullptr", "NULL"):
                tokens.append(("NUM", 0))
            elif allow_ext and id_s in _CPP_ALT_OPS:
                tokens.append(("OP", _CPP_ALT_OPS[id_s]))
            else:
                return None
    if not tokens:
        return None

    idx = 0

    def peek() -> tuple[str, object] | None:
        return tokens[idx] if idx < len(tokens) else None

    def consume() -> tuple[str, object]:
        nonlocal idx
        tok = tokens[idx]
        idx += 1
        return tok

    def _to_int(x: int | float) -> int:
        if isinstance(x, float):
            raise ValueError("int op on float")
        return x

    def parse_lor() -> int | float:
        v = parse_land()
        while peek() == ("OP", "||"):
            consume()
            r = parse_land()
            v = 1 if (v != 0 or r != 0) else 0
        return v

    def parse_land() -> int | float:
        v = parse_bor()
        while peek() == ("OP", "&&"):
            consume()
            r = parse_bor()
            v = 1 if (v != 0 and r != 0) else 0
        return v

    def parse_bor() -> int | float:
        v = parse_bxor()
        while peek() == ("OP", "|"):
            consume()
            v = _to_int(v) | _to_int(parse_bxor())
        return v

    def parse_bxor() -> int | float:
        v = parse_band()
        while peek() == ("OP", "^"):
            consume()
            v = _to_int(v) ^ _to_int(parse_band())
        return v

    def parse_band() -> int | float:
        v = parse_eq()
        while peek() == ("OP", "&"):
            consume()
            v = _to_int(v) & _to_int(parse_eq())
        return v

    def parse_eq() -> int | float:
        v = parse_rel()
        while peek() in (("OP", "=="), ("OP", "!=")):
            _, op = consume()
            r = parse_rel()
            v = 1 if ((v == r) if op == "==" else (v != r)) else 0
        return v

    def parse_rel() -> int | float:
        v = parse_shift()
        while peek() in (("OP", "<"), ("OP", "<="), ("OP", ">"), ("OP", ">=")):
            _, op = consume()
            r = parse_shift()
            if op == "<":
                v = 1 if v < r else 0
            elif op == "<=":
                v = 1 if v <= r else 0
            elif op == ">":
                v = 1 if v > r else 0
            else:
                v = 1 if v >= r else 0
        return v

    _I64_MIN = -(1 << 63)
    _I64_MAX = (1 << 63) - 1

    def _chk64(x: int) -> int:
        if x < _I64_MIN or x > _I64_MAX:
            raise ValueError("int64 overflow")
        return x

    def parse_shift() -> int | float:
        v = parse_add()
        while peek() in (("OP", "<<"), ("OP", ">>")):
            _, op = consume()
            r = _to_int(parse_add())
            vi = _to_int(v)
            if r < 0 or r >= 63:
                raise ValueError("shift out of range")
            if op == "<<":
                if vi < 0:
                    raise ValueError("neg left shift")
                v = _chk64(vi << r)
            else:
                v = _chk64(vi >> r)
        return v

    def parse_add() -> int | float:
        v = parse_mul()
        while peek() in (("OP", "+"), ("OP", "-")):
            _, op = consume()
            r = parse_mul()
            if isinstance(v, float) or isinstance(r, float):
                v = (float(v) + float(r)) if op == "+" else (float(v) - float(r))
            else:
                res_i = (v + r) if op == "+" else (v - r)
                if has_unsigned and op == "-" and res_i < 0:
                    raise ValueError("unsigned underflow")
                v = _chk64(res_i)
        return v

    def parse_mul() -> int | float:
        v = parse_unary()
        while peek() in (("OP", "*"), ("OP", "/"), ("OP", "%")):
            _, op = consume()
            r = parse_unary()
            if isinstance(v, float) or isinstance(r, float):
                if op == "%":
                    raise ValueError("float mod")
                if op == "*":
                    v = float(v) * float(r)
                else:
                    if r == 0:
                        raise ValueError("div0")
                    v = float(v) / float(r)
            elif op == "*":
                v = _chk64(v * r)
            else:
                if r == 0 or (v == _I64_MIN and r == -1):
                    raise ValueError("div0/overflow")
                # Exact integer C++20 truncating-toward-zero division (NEVER float64 `v / r`!)
                q = (abs(v) // abs(r)) * (-1 if (v < 0) ^ (r < 0) else 1)
                v = _chk64(q if op == "/" else (v - q * r))
        return v

    def parse_unary() -> int | float:
        t = peek()
        if t in (("OP", "+"), ("OP", "-"), ("OP", "!"), ("OP", "~")):
            _, op = consume()
            v = parse_unary()
            if op == "+":
                return v if isinstance(v, float) else _chk64(+v)
            if op == "-":
                if isinstance(v, float):
                    return -v
                if has_unsigned and v > 0:
                    raise ValueError("unsigned negate")
                return _chk64(-v)
            if op == "!":
                return 0 if v != 0 else 1
            if has_unsigned:
                raise ValueError("unsigned bitnot")
            return _chk64(~_to_int(v))
        if t == ("OP", "("):
            consume()
            v = parse_lor()
            if peek() != ("OP", ")"):
                raise ValueError("unclosed paren")
            consume()
            return v
        if t is not None and t[0] == "NUM":
            consume()
            return int(t[1])  # type: ignore[arg-type]
        if t is not None and t[0] == "FLT":
            consume()
            return float(t[1])  # type: ignore[arg-type]
        raise ValueError("unexpected token")

    try:
        res = parse_lor()
        if idx != len(tokens):
            return None
        return res
    except ValueError:
        return None


def _eval_cpp_const_expr(
    expr: str,
    shadowed_bools: set[str] | None = None,
    allow_ext: bool = False,
) -> bool | None:
    """Boolean wrapper over `_eval_cpp_const_value`."""
    res = _eval_cpp_const_value(expr, shadowed_bools=shadowed_bools, allow_ext=allow_ext)
    if res is None:
        return None
    return res != 0


def _preprocess_cpp_view_exact(lexed: str, unknown_live: bool) -> str:
    """
    Exact dual preprocessor view tracking `all_prev_known_false` per frame so `#if 0 ... #else`
    is unconditionally TRUE in both views, while `#if UNKNOWN ... #else` is live in
    `unknown_live=True` and dead in `unknown_live=False`!
    Handles BOTH `#` and ISO C++20 digraph `%:`, C++23 `#elifdef`/`#elifndef`, and `#define true/false` shadowing!
    """
    lines = lexed.splitlines(keepends=True)
    pp = r"(?:#|%:)"
    if_re = re.compile(rf"^{pp}\s*if\b(.*)$")
    ifdef_re = re.compile(rf"^{pp}\s*ifdef\b(.*)$")
    ifndef_re = re.compile(rf"^{pp}\s*ifndef\s+([A-Za-z_]\w*)\s*$")
    elif_re = re.compile(rf"^{pp}\s*elif\b(.*)$")
    elifdef_re = re.compile(rf"^{pp}\s*elif(?:n)?def\b(.*)$")
    else_re = re.compile(rf"^{pp}\s*else\b")
    endif_re = re.compile(rf"^{pp}\s*endif\b")
    define_re = re.compile(rf"^{pp}\s*define\s+([A-Za-z_]\w*)\b")

    pre_lines: list[str] = []
    # Frame: [parent_active, any_known_true, cur_active, all_prev_known_false, cur_maybe_live]
    stack: list[list[bool]] = []
    n_lines = len(lines)
    nonempty_idxs = [idx for idx, line in enumerate(lines) if line.strip()]
    first_nonempty = nonempty_idxs[0] if nonempty_idxs else -1
    last_nonempty = nonempty_idxs[-1] if nonempty_idxs else -1
    seen_defines: set[str] = set()
    shadowed_bools: set[str] = set()
    for li, ln in enumerate(lines):
        s = ln.strip()
        parent_active = all(frame[2] for frame in stack)
        parent_maybe_live = all(frame[4] for frame in stack)

        m_if = if_re.match(s)
        if m_if:
            ev = _eval_cpp_const_expr(m_if.group(1), shadowed_bools)
            if ev is False:
                stack.append([parent_active, False, False, True, False])
            elif ev is True:
                stack.append([parent_active, True, parent_active, False, parent_maybe_live])
            else:
                stack.append([parent_active, False, parent_active if unknown_live else False, False, parent_maybe_live])
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        if ifdef_re.match(s):
            stack.append([parent_active, False, parent_active if unknown_live else False, False, parent_maybe_live])
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        m_ifndef = ifndef_re.match(s)
        if m_ifndef:
            guard_name = m_ifndef.group(1)
            is_header_guard = False
            # Strict full-file, single-branch, non-reserved header guard check (defeats `#ifndef __cplusplus` spoofing!)
            if (
                len(stack) == 0
                and li == first_nonempty
                and not guard_name.startswith("_")
                and guard_name not in seen_defines
            ):
                j = li + 1
                while j < n_lines and not lines[j].strip():
                    j += 1
                if j < n_lines:
                    md = define_re.match(lines[j].strip())
                    if md and md.group(1) == guard_name:
                        depth_chk = 1
                        has_top_alt = False
                        end_idx = -1
                        for k_ln in range(j + 1, n_lines):
                            sk = lines[k_ln].strip()
                            if if_re.match(sk) or ifdef_re.match(sk) or ifndef_re.match(sk):
                                depth_chk += 1
                            elif depth_chk == 1 and (else_re.match(sk) or elif_re.match(sk) or elifdef_re.match(sk)):
                                has_top_alt = True
                                break
                            elif endif_re.match(sk):
                                depth_chk -= 1
                                if depth_chk == 0:
                                    end_idx = k_ln
                                    break
                        if not has_top_alt and end_idx == last_nonempty:
                            is_header_guard = True
            if is_header_guard:
                stack.append([parent_active, True, parent_active, False, parent_maybe_live])
            else:
                stack.append([parent_active, False, parent_active if unknown_live else False, False, parent_maybe_live])
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        m_def = define_re.match(s)
        if m_def:
            dname = m_def.group(1)
            if parent_active:
                seen_defines.add(dname)
            if parent_maybe_live and dname in ("true", "false"):
                shadowed_bools.add(dname)

        if elifdef_re.match(s) and stack:
            frame = stack[-1]
            outer_maybe = all(f[4] for f in stack[:-1])
            if frame[1]:
                frame[2] = False
                frame[4] = False
            else:
                frame[2] = frame[0] if unknown_live else False
                frame[4] = outer_maybe
            frame[3] = False
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        m_elif = elif_re.match(s)
        if m_elif and stack:
            frame = stack[-1]
            outer_maybe = all(f[4] for f in stack[:-1])
            ev = _eval_cpp_const_expr(m_elif.group(1), shadowed_bools)
            if frame[1] or ev is False:
                frame[2] = False
                frame[4] = False
            elif ev is True:
                if frame[3]:
                    frame[1] = True
                    frame[2] = frame[0]
                    frame[3] = False
                    frame[4] = outer_maybe
                else:
                    # Preceded by an unknown branch: live in unknown_live, dead in conservative-dead
                    frame[1] = True
                    frame[2] = frame[0] if unknown_live else False
                    frame[3] = False
                    frame[4] = outer_maybe
            else:
                frame[2] = frame[0] if unknown_live else False
                frame[3] = False
                frame[4] = outer_maybe
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        if else_re.match(s) and stack:
            frame = stack[-1]
            outer_maybe = all(f[4] for f in stack[:-1])
            if frame[1]:
                frame[2] = False
                frame[4] = False
            elif frame[3]:
                frame[2] = frame[0]
                frame[4] = outer_maybe
            else:
                frame[2] = frame[0] if unknown_live else False
                frame[4] = outer_maybe
            frame[1] = True
            frame[3] = False
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        if endif_re.match(s) and stack:
            stack.pop()
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        # In conservative required-symbol view (`unknown_live=False`), strip ALL remaining preprocessor
        # directives (`#define`, `#pragma`, `#warning`, `#error`, `#undef`, `#include`, etc.) so unused
        # macros or pragmas can NEVER satisfy executable M1/M2/M6 required-symbol guards (`S3-R11-P0-1`)!
        # Retain `#define` bodies in `unknown_live=True` (`code_forb`) so forbidden constructs stay caught.
        if (not unknown_live) and re.match(rf"^{pp}", s):
            pre_lines.append("\n" if ln.endswith("\n") else "")
            continue

        if parent_active:
            pre_lines.append(ln)
        else:
            pre_lines.append("\n" if ln.endswith("\n") else "")

    return "".join(pre_lines)


_GO_KNOWN_GOOS = {
    "aix", "android", "darwin", "dragonfly", "freebsd", "hurd", "illumos", "ios",
    "js", "linux", "nacl", "netbsd", "openbsd", "plan9", "solaris", "wasip1", "windows", "zos",
}
_GO_KNOWN_GOARCH = {
    "386", "amd64", "amd64p32", "arm", "armbe", "arm64", "arm64be", "loong64",
    "mips", "mipsle", "mips64", "mips64le", "mips64p32", "mips64p32le",
    "ppc", "ppc64", "ppc64le", "riscv", "riscv64", "s390", "s390x", "sparc", "sparc64", "wasm",
}


def _is_go_unconditionally_built(rel_path: Path) -> bool:
    """
    Mirror `go/build` file-ignoring & implicit GOOS/GOARCH filename rules (`S3-R8-P0-2`):
      - Rejects `_*.go`, `.*` (hidden files/dirs), `_sub/` dirs, `testdata/`, `vendor/`, and `*_test.go`;
      - Rejects implicit GOOS/GOARCH filename suffixes (`*_windows.go`, `*_darwin.go`, `*_plan9.go`,
        `*_arm64.go`, `*_linux_amd64.go`, etc.) from satisfying unconditional required-symbol checks.
    """
    parts = rel_path.parts
    for comp in parts[:-1]:
        if comp.startswith(("_", ".")) or comp in ("testdata", "vendor"):
            return False
    name = rel_path.name
    if name.startswith(("_", ".")) or name.endswith("_test.go"):
        return False
    stem = rel_path.stem
    toks = stem.split("_")
    if len(toks) >= 2:
        last = toks[-1]
        if last in (_GO_KNOWN_GOOS - {"linux"}) or last in _GO_KNOWN_GOARCH:
            return False
        if len(toks) >= 3 and toks[-2] in (_GO_KNOWN_GOOS - {"linux"}):
            return False
    return True


def _has_go_build_constraint(src: str) -> bool:
    """
    Detect any `//go:build` or `// +build` constraint before the Go `package` declaration,
    stripping leading UTF-8 BOM (`\\ufeff`) and tracking `/* ... */` block comments identically
    to Go's `go/build/build.go:parseFileHeader` (`S3-R8-P0-2`)!
    """
    in_slash_star = False
    for raw_ln in src.lstrip("\ufeff").splitlines():
        i = 0
        n = len(raw_ln)
        code_buf: list[str] = []
        while i < n:
            if in_slash_star:
                end = raw_ln.find("*/", i)
                if end < 0:
                    i = n
                    break
                in_slash_star = False
                i = end + 2
                continue
            # Skip whitespace before checking comment/code
            if raw_ln[i].isspace():
                code_buf.append(raw_ln[i])
                i += 1
                continue
            if raw_ln.startswith("/*", i):
                in_slash_star = True
                i += 2
                continue
            if raw_ln.startswith("//", i):
                # Only a line comment with no preceding non-whitespace code can be a build constraint
                if not "".join(code_buf).strip() and re.match(r"^//\s*(?:go:build|\+build)\b", raw_ln[i:]):
                    return True
                break
            code_buf.append(raw_ln[i])
            i += 1
        code_s = "".join(code_buf).strip()
        if code_s and re.match(r"^package\b", code_s):
            break
    return False


def strip_c_go_comments_and_strings(src: str, lang: str = "cpp", unknown_live: bool = True) -> str:
    """Public lexer + preprocessor helper returning stripped executable code for C++20 or Go."""
    if lang == "go":
        # Dual-conservative Go build-tag handling (mirrors C++ `#ifdef`): constrained/ignored files
        # are excluded from `unknown_live=False` (cannot satisfy required symbols!) and scanned in `unknown_live=True`.
        if not unknown_live and _has_go_build_constraint(src):
            return ""
        return _lex_c_go_comments_and_strings(src, lang="go")
    lexed = _lex_c_go_comments_and_strings(src, lang=lang)
    return _preprocess_cpp_view_exact(lexed, unknown_live=unknown_live)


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
        print("SAPEX-NG SCIENTIFIC GATE CHECK (HARDENED v16)")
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


_HTML_TAG_NAMES = (
    "a|abbr|acronym|animate|area|article|aside|audio|b|base|bdi|bdo|bgsound|big|blockquote|br|button|canvas|"
    "caption|center|circle|cite|code|col|colgroup|data|datalist|dd|defs|del|desc|details|dfn|dialog|dir|div|"
    "dl|dt|ellipse|em|embed|fieldset|figcaption|figure|font|footer|foreignobject|form|g|h[1-6]|head|header|"
    "hr|html|i|iframe|img|input|ins|kbd|keygen|label|legend|li|line|link|main|mark|marquee|math|menu|menuitem|"
    "meta|metadata|meter|nav|nobr|noembed|noframes|noscript|object|ol|optgroup|option|output|p|param|path|"
    "picture|plaintext|polygon|polyline|pre|progress|q|rb|rect|rp|rt|rtc|ruby|s|samp|script|section|select|"
    "set|slot|small|source|span|strike|strong|style|sub|summary|sup|svg|table|tbody|td|template|text|textarea|"
    "tfoot|th|thead|time|title|tr|track|tspan|tt|u|ul|use|var|video|wbr|xmp"
)
_HTML_TAG_RE = re.compile(
    rf"</?(?:{_HTML_TAG_NAMES})(?:(?:\s+|/(?=[A-Za-z_]))(?:[^<>\"']|\"[^\"]*\"|'[^']*')*)?/?>",
    flags=re.IGNORECASE,
)
_EXTRA_INVIS_RE = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180e\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def _strip_invisible_unicode(s: str) -> str:
    """Strip all Unicode Category Cf (bidi/isolate/zero-width) plus variation selectors & invisible fillers (`S3-R15-FA1`)."""
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    return _EXTRA_INVIS_RE.sub("", s)


def _clean_md_cell(cell: str) -> str:
    """Strip HTML5 comments (`<!-->`, `<!--->`, `--!>`), invisible Unicode, nested HTML entities, standard HTML5/SVG tags (preserving math `<...>`), and markdown emphasis."""
    s = cell
    for _ in range(16):
        prev = s
        s = re.sub(r"<!--(?:>|->|.*?--!?>)", "", s, flags=re.DOTALL)
        s = _strip_invisible_unicode(s)
        s = html.unescape(s)
        s = _HTML_TAG_RE.sub("", s)
        if s == prev:
            break
    return re.sub(r"[*_`~]", "", s).strip()


_MD_SEP_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)+\|?\s*$")


def _split_gfm_row(line: str) -> list[str]:
    """
    Strict CommonMark GFM §4.10 table row splitter:
      ONLY `\\|` escapes a pipe; unescaped `|` ALWAYS splits cells (including inside `$...$` or `` `...` ``).
    """
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append(_clean_md_cell("".join(buf)))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append(_clean_md_cell("".join(buf)))
    return cells


def _extract_gfm_table_data_rows(block: str) -> tuple[list[list[str]], list[str]]:
    """
    Parse ALL GitHub-Flavored Markdown pipe tables strictly per GFM §4.10 and record any
    header/separator/data-row column-count mismatches (pipe fractures).
    """
    lines = block.splitlines()
    data_rows: list[list[str]] = []
    col_errors: list[str] = []
    i = 0
    while i < len(lines):
        if i + 1 < len(lines) and "|" in lines[i] and _MD_SEP_RE.match(lines[i + 1]):
            hdr_cols = len(_split_gfm_row(lines[i]))
            sep_cols = len(_split_gfm_row(lines[i + 1]))
            if hdr_cols != sep_cols:
                col_errors.append(f"table header/separator mismatch ({hdr_cols} vs {sep_cols} cols) near '{lines[i][:45]}'")
            i += 2
            while i < len(lines):
                s = lines[i].strip()
                if not s or "|" not in s or _MD_SEP_RE.match(s):
                    break
                row = _split_gfm_row(s)
                if len(row) != hdr_cols:
                    col_errors.append(f"GFM §4.10 pipe fracture (expected {hdr_cols} cols, got {len(row)}) in '{s[:55]}'")
                data_rows.append(row)
                i += 1
        else:
            i += 1
    return data_rows, col_errors


def _is_finite_real(v: object) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return math.isfinite(float(v))


def check_gate1_ledger(repo_root: Path, rep: GateReport) -> None:
    gate = "G1-AssumptionLedger"
    ledger = repo_root / "docs" / "THEORY_ASSUMPTION_LEDGER.md"
    if not ledger.exists():
        rep.fail(gate, f"Missing {ledger.relative_to(repo_root)} (required theorem-to-code assumption ledger & counterexample log).")
        return

    text = ledger.read_text(encoding="utf-8")
    sec2_headers = re.findall(r"^##\s+2\.", text, flags=re.MULTILINE)
    if len(sec2_headers) != 1:
        rep.fail(gate, f"THEORY_ASSUMPTION_LEDGER.md must have exactly one '## 2.' section (found {len(sec2_headers)}).")
        return

    all_data_rows, all_col_errs = _extract_gfm_table_data_rows(text)
    if all_col_errs:
        rep.fail(gate, "GFM §4.10 table column mismatch(es): " + "; ".join(all_col_errs[:3]))
    if len(all_data_rows) < 4:
        rep.fail(gate, "THEORY_ASSUMPTION_LEDGER.md lacks populated counterexample and theorem-assumption table rows.")
        return

    open_kw_re = re.compile(
        r"\b(?:OPEN|FALSIFIED|TODO|PENDING|WIP|UNVERIFIED|DEFERRED|PARTIAL|NOT\s+PORTED|UNTESTED|PROTOTYPE\s+ONLY)\b",
        flags=re.IGNORECASE,
    )

    sec2 = re.split(r"^##\s+2\.", text, maxsplit=1, flags=re.MULTILINE)[1]
    sec2 = re.split(r"^##\s+3\.", sec2, maxsplit=1, flags=re.MULTILINE)[0]
    sec2_rows, _ = _extract_gfm_table_data_rows(sec2)

    open_rows = [row for row in sec2_rows if any(open_kw_re.search(c) for c in row)]

    bad_status = []
    for cells in sec2_rows:
        status_cell = cells[-1] if cells else ""
        has_bad_qual = bool(open_kw_re.search(status_cell))
        strict_closed = bool(re.match(r"^(?:CLOSED|NARROWED)(?:\s*\([^)]*\))?$", status_cell, flags=re.IGNORECASE))
        if has_bad_qual or not strict_closed:
            bad_status.append(status_cell)

    if open_rows:
        rep.fail(gate, f"Found {len(open_rows)} OPEN/FALSIFIED/PENDING assumption gap(s) in THEORY_ASSUMPTION_LEDGER.md.")
    if not sec2_rows:
        rep.fail(gate, "Section 2 Theorem-to-Code Assumption Ledger has 0 data rows.")
    if bad_status:
        rep.fail(gate, f"Found {len(bad_status)} Section 2 ledger row(s) without strict CLOSED/NARROWED status: {bad_status[:3]}.")
    if not open_rows and sec2_rows and not bad_status and not all_col_errs:
        rep.ok(gate, f"Assumption ledger present with {len(sec2_rows)} closed/narrowed rows, 0 GFM pipe fractures, and 0 OPEN gaps.")

    ce_rows = [row for row in all_data_rows if row and re.match(r"^CE-\d+", row[0])]
    if len(ce_rows) < 5:
        rep.fail(gate, f"THEORY_ASSUMPTION_LEDGER.md requires >=5 populated CE-* counterexample rows (found {len(ce_rows)}).")
    else:
        rep.ok(gate, f"Falsification log populated with {len(ce_rows)} concrete CE-* counterexamples.")


def _active_core_paths(repo_root: Path) -> Tuple[Path, Path]:
    v4_cpp = repo_root / "ns3" / "sapex_v4_core.h"
    cpp_target = v4_cpp if v4_cpp.exists() else (repo_root / "ns3" / "sapex_v3_core.h")
    v4_go = repo_root / "go-sapex" / "pkg" / "v4core"
    go_dir = v4_go if v4_go.exists() else (repo_root / "go-sapex" / "pkg" / "v3core")
    return cpp_target, go_dir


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

    if not isinstance(data, dict):
        rep.fail(gate, "HELDOUT_MANIFEST.json top-level JSON must be an object.")
        return

    status = str(data.get("status", "")).upper()
    if status != "CLEAN":
        rep.fail(gate, f"HELDOUT_MANIFEST.json status is '{status}' (must be 'CLEAN'; regenerate unseen suite if BURNED).")
    else:
        rep.ok(gate, "HELDOUT_MANIFEST.json status is CLEAN.")

    # Verify full 40-char hex git_commit is a valid ancestor of HEAD (no SHA-1 self-reference Catch-22!)
    recorded_commit = str(data.get("git_commit", "")).strip()
    commit_valid_ancestor = False
    if not re.fullmatch(r"[0-9a-f]{40}", recorded_commit):
        rep.fail(gate, f"HELDOUT_MANIFEST.json 'git_commit' must be a full 40-char hex SHA (got '{recorded_commit}').")
    else:
        try:
            rc_anc = subprocess.run(
                ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", recorded_commit, "HEAD"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            head_sha = subprocess.check_output(
                ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            if rc_anc != 0:
                rep.fail(gate, f"git_commit {recorded_commit} is NOT an ancestor of HEAD ({head_sha}).")
            else:
                commit_valid_ancestor = True
                rep.ok(gate, f"git_commit ({recorded_commit[:10]}) verified as ancestor of HEAD ({head_sha[:10]}).")
        except Exception as exc:
            rep.fail(gate, f"Failed to verify git_commit ancestry against HEAD: {exc}")

    # Verify frozen code SHA-256 hashes cover active C++ core AND EVERY recursive non-test Go core file,
    # with ZERO post-freeze diff between recorded_commit and HEAD, tracked in both, clean working tree,
    # AND manifest itself tracked & clean in HEAD!
    frozen_hashes = data.get("code_files_sha256", {})
    if not isinstance(frozen_hashes, dict) or not frozen_hashes:
        rep.fail(gate, "HELDOUT_MANIFEST.json missing 'code_files_sha256' map.")
    else:
        cpp_target, go_dir = _active_core_paths(repo_root)
        required_files: list[str] = []
        if cpp_target.exists():
            required_files.append(cpp_target.relative_to(repo_root).as_posix())
        else:
            rep.fail(gate, f"Active C++ core missing: {cpp_target}")
        if go_dir.exists():
            go_files = sorted(p for p in go_dir.rglob("*.go") if not p.name.endswith("_test.go"))
            if not go_files:
                rep.fail(gate, f"Active Go core directory {go_dir} contains 0 non-test .go files.")
            for gf in go_files:
                required_files.append(gf.relative_to(repo_root).as_posix())
        else:
            rep.fail(gate, f"Active Go core directory missing: {go_dir}")

        # Also bind active ns-3 evaluation harness, Go bridge, transport shim, CLI, and runners to the cryptographic freeze!
        for extra_rel in (
            "ns3/sapex_v4_shootout.cc",
            "go-sapex/pkg/controller/v4bridge.go",
            "go-sapex/pkg/graph/graph.go",
            "go-sapex/pkg/snetshim/snet_transport.go",
            "go-sapex/pkg/snetshim/window.go",
            "go-sapex/pkg/snetshim/wire.go",
            "go-sapex/pkg/snetshim/ecn_linux.go",
            "go-sapex/pkg/mpquic/mpquic.go",
            "go-sapex/cmd/sapex-ng/main.go",
            "experiments/v4_eval/run_heldout_suite.py",
            "testbed/setup_scion_100paths.py",
            "testbed/run_v4_testbed_eval.py",
        ):
            if (repo_root / extra_rel).is_file():
                required_files.append(extra_rel)

        missing_frozen = [rf for rf in required_files if rf not in frozen_hashes]
        if missing_frozen:
            rep.fail(gate, f"code_files_sha256 omits active core file(s): {missing_frozen}.")

        mismatches = []
        for rel_path, expected_hash in frozen_hashes.items():
            fp = repo_root / rel_path
            if not fp.is_file():
                mismatches.append(f"{rel_path} (missing)")
            else:
                actual = sha256_file(fp)
                if actual != expected_hash:
                    mismatches.append(f"{rel_path} (MODIFIED after freeze!)")
        if mismatches:
            rep.fail(gate, "Post-freeze code drift detected (manifest BURNED): " + ", ".join(mismatches))
        else:
            manifest_rel = manifest_path.relative_to(repo_root).as_posix()
            code_list = sorted(frozen_hashes.keys())
            all_list = sorted(set(code_list) | {manifest_rel})
            try:
                untracked_in_head = []
                untracked_in_freeze = []
                for rf in all_list:
                    rc_cat = subprocess.run(
                        ["git", "-C", str(repo_root), "cat-file", "-e", f"HEAD:{rf}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    ).returncode
                    if rc_cat != 0:
                        untracked_in_head.append(rf)
                if commit_valid_ancestor:
                    for rf in code_list:
                        rc_frz = subprocess.run(
                            ["git", "-C", str(repo_root), "cat-file", "-e", f"{recorded_commit}:{rf}"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        ).returncode
                        if rc_frz != 0:
                            untracked_in_freeze.append(rf)
                    diff_post = subprocess.check_output(
                        ["git", "-C", str(repo_root), "diff", "--name-only", recorded_commit, "HEAD", "--", *code_list],
                        text=True,
                        stderr=subprocess.DEVNULL,
                    ).strip()
                else:
                    diff_post = ""
                status_out = subprocess.check_output(
                    ["git", "-C", str(repo_root), "status", "--porcelain", "--", *all_list],
                    text=True,
                    stderr=subprocess.DEVNULL,
                ).strip()
                if untracked_in_head:
                    rep.fail(gate, f"Frozen/manifest file(s) not committed to HEAD: {untracked_in_head}!")
                elif untracked_in_freeze:
                    rep.fail(gate, f"Frozen code file(s) absent from freeze commit {recorded_commit[:10]}: {untracked_in_freeze}!")
                elif diff_post:
                    rep.fail(gate, f"Post-freeze commit(s) modified frozen code file(s) after {recorded_commit[:10]}: {diff_post.splitlines()}!")
                elif status_out:
                    rep.fail(gate, f"Uncommitted/untracked working-tree changes on frozen/manifest files: {status_out.splitlines()[:3]}!")
                elif commit_valid_ancestor:
                    rep.ok(gate, f"All {len(frozen_hashes)} frozen code files + manifest match SHA-256, zero post-freeze diff, and clean tracked HEAD tree.")
            except Exception as exc:
                rep.fail(gate, f"Failed to verify clean tracked git tree on frozen files: {exc}")

    unseen = data.get("unseen_topologies")
    if not isinstance(unseen, list) or len(unseen) == 0 or not all(isinstance(x, str) and x.strip() for x in unseen):
        rep.fail(gate, "HELDOUT_MANIFEST.json 'unseen_topologies' must be a non-empty list of non-empty strings.")

    scale_flows = data.get("scale_flows")
    req_scale = {1, 6, 10, 50, 100}
    if not isinstance(scale_flows, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in scale_flows):
        rep.fail(gate, f"HELDOUT_MANIFEST.json 'scale_flows' must be a list of integers covering {sorted(req_scale)}.")
    elif not req_scale.issubset(set(scale_flows)):
        rep.fail(gate, f"HELDOUT_MANIFEST.json 'scale_flows'={scale_flows} missing required scales {sorted(req_scale - set(scale_flows))}.")
    else:
        rep.ok(gate, f"Multi-flow scale sweep covers M={scale_flows}.")

    combined = data.get("combined_impairments")
    if not isinstance(combined, list) or len(combined) == 0 or not all(isinstance(x, str) and x.strip() for x in combined):
        rep.fail(gate, "HELDOUT_MANIFEST.json 'combined_impairments' must be a non-empty list of non-empty scenario strings.")

    required_baselines = {"mp_bbrv3_uncoupled", "rfc8382_sbd", "oracle_path", "oracle_sbd"}
    baselines_raw = data.get("baselines")
    if not isinstance(baselines_raw, list) or not all(isinstance(x, str) and x.strip() for x in baselines_raw):
        rep.fail(gate, "HELDOUT_MANIFEST.json 'baselines' must be a list of non-empty strings.")
    else:
        missing_b = sorted(required_baselines - set(baselines_raw))
        if missing_b:
            rep.fail(gate, f"HELDOUT_MANIFEST.json missing required matched/oracle baselines: {missing_b}.")
        else:
            rep.ok(gate, "Required matched (MP-BBRv3, RFC 8382) and oracle baselines declared.")

    abl_raw = data.get("single_factor_ablations")
    if not isinstance(abl_raw, list) or not all(isinstance(x, str) and x.strip() for x in abl_raw):
        rep.fail(gate, "HELDOUT_MANIFEST.json 'single_factor_ablations' must be a list of non-empty strings.")
    else:
        ablations = set(abl_raw)
        if "curation_ablation" not in ablations and "dpp_vs_disjoint" not in ablations:
            rep.fail(gate, "HELDOUT_MANIFEST.json missing curation single-factor ablation ('curation_ablation' / 'dpp_vs_disjoint').")

    # Verify heldout_v4.json (when present) matches this exact CLEAN manifest commit, seed, completeness, and coverage!
    ho_path = repo_root / "experiments" / "v4_eval" / "heldout_v4.json"
    if ho_path.is_file():
        try:
            ho = json.loads(ho_path.read_text(encoding="utf-8"))
            ho_commit = str(ho.get("manifest_git_commit", "")).strip()
            ho_seed = ho.get("heldout_seed")
            man_seed = data.get("heldout_seed")
            ho_errs = ho.get("errors", -1)
            ho_tot = ho.get("total_jobs", 0)
            ho_comp = ho.get("completed", -1)
            ho_recs = ho.get("records")
            ho_sum = ho.get("summary")
            ho_issues: list[str] = []
            if ho_commit != recorded_commit or ho_seed != man_seed:
                ho_issues.append(
                    f"provenance mismatch (commit={ho_commit[:10]}/seed={ho_seed} vs manifest commit={recorded_commit[:10]}/seed={man_seed})"
                )
            if ho_errs != 0 or not isinstance(ho_tot, int) or ho_tot <= 0 or ho_comp != ho_tot:
                ho_issues.append(f"incomplete run (completed={ho_comp}, total_jobs={ho_tot}, errors={ho_errs})")
            if not isinstance(ho_recs, list) or len(ho_recs) != ho_comp:
                ho_issues.append(f"records length mismatch (len={len(ho_recs) if isinstance(ho_recs, list) else 'NA'} vs completed={ho_comp})")
            if isinstance(ho_sum, dict):
                s_keys = list(ho_sum.keys())
                if isinstance(unseen, list):
                    miss_u = [u for u in unseen if not any(f"|{u}|" in k for k in s_keys)]
                    if miss_u:
                        ho_issues.append(f"missing unseen_topologies in summary: {miss_u}")
                if isinstance(combined, list):
                    miss_c = [c for c in combined if not any(f"|{c}|" in k for k in s_keys)]
                    if miss_c:
                        ho_issues.append(f"missing combined_impairments in summary: {miss_c}")
                if isinstance(scale_flows, list):
                    miss_s = [m for m in scale_flows if not any(f"S-SCALE|m{m}_" in k for k in s_keys)]
                    if miss_s:
                        ho_issues.append(f"missing scale_flows in summary: {miss_s}")
                if isinstance(baselines_raw, list):
                    miss_b = [b for b in baselines_raw if not any(k.endswith(f"|{b}") or f"|{b}|" in k for k in s_keys)]
                    if miss_b:
                        ho_issues.append(f"missing baselines in summary: {miss_b}")
            else:
                ho_issues.append("missing summary object")
            try:
                ho_rel = ho_path.relative_to(repo_root).as_posix()
                rc_ho_head = subprocess.run(
                    ["git", "-C", str(repo_root), "cat-file", "-e", f"HEAD:{ho_rel}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ).returncode
                st_ho = subprocess.check_output(
                    ["git", "-C", str(repo_root), "status", "--porcelain", "--", ho_rel],
                    text=True,
                    stderr=subprocess.DEVNULL,
                ).strip()
                if rc_ho_head != 0 or st_ho:
                    ho_issues.append("heldout_v4.json has uncommitted/untracked git state")
            except Exception as exc:
                ho_issues.append(f"git state check failed: {exc}")
            if ho_issues:
                rep.fail(gate, "heldout_v4.json verification failed: " + "; ".join(ho_issues))
            else:
                rep.ok(
                    gate,
                    f"heldout_v4.json verified ({ho_comp}/{ho_tot} ok, 0 errors, commit {recorded_commit[:10]}, seed={man_seed}, full manifest coverage, clean git state).",
                )
        except Exception as exc:
            rep.fail(gate, f"Failed to inspect heldout_v4.json provenance: {exc}")


def _extract_balanced_paren(code: str, open_idx: int) -> tuple[str, int] | None:
    """Given `code[open_idx] == '('`, return `(inner_text, idx_after_closing_paren)`."""
    if open_idx >= len(code) or code[open_idx] != "(":
        return None
    depth = 1
    i = open_idx + 1
    while i < len(code) and depth > 0:
        c = code[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return code[open_idx + 1 : i], i + 1
        i += 1
    return None


def _extract_pow_calls(code: str, lang: str = "cpp") -> list[tuple[str, str]]:
    """Balanced-parenthesis parser for std::pow<T> / (std::pow) / powf / powl / <alias>.Pow / Go dot-import Pow / pow(arg1, arg2)."""
    calls: list[tuple[str, str]] = []
    if lang == "go":
        pow_pat = r"(?:\(\s*)?(?:[A-Za-z_]\w*\s*\.\s*Pow|\bPow|\bpow[fl]?)(?:\s*\))?\s*\("
    else:
        pow_pat = r"(?:\(\s*)?(?:std\s*::\s*pow[fl]?|[A-Za-z_]\w*\s*\.\s*Pow|\bpow[fl]?)(?:\s*<[^>]+>)?(?:\s*\))?\s*\("
    for m in re.finditer(pow_pat, code):
        i = m.end()
        depth = 1
        comma_idx = -1
        start = i
        while i < len(code) and depth > 0:
            c = code[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    if comma_idx != -1:
                        calls.append((code[start:comma_idx].strip(), code[comma_idx + 1 : i].strip()))
                    break
            elif c == "," and depth == 1 and comma_idx == -1:
                comma_idx = i
            i += 1
    return calls


def _extract_exp_log_nc_calls(code: str, lang: str = "cpp") -> list[str]:
    """Balanced-paren scanner catching `exp/exp2/expm1(... log/log2/log10/log1p(... n_c ...))` (incl. Go dot-import `Exp`/`Log`) across newlines & casts."""
    hits: list[str] = []
    if lang == "go":
        exp_pat = r"(?:\(\s*)?(?:[A-Za-z_]\w*\s*\.\s*Exp(?:2|m1)?|\bExp(?:2|m1)?|\bexp(?:2|m1)?[fl]?)(?:\s*\))?\s*\("
        log_pat = r"(?:\(\s*)?(?:[A-Za-z_]\w*\s*\.\s*Log(?:2|10|1p)?|\bLog(?:2|10|1p)?|\blog(?:2|10|1p)?[fl]?)(?:\s*\))?\s*\("
    else:
        exp_pat = r"(?:\(\s*)?(?:std\s*::\s*exp(?:2|m1)?[fl]?|[A-Za-z_]\w*\s*\.\s*Exp(?:2|m1)?|\bexp(?:2|m1)?[fl]?)(?:\s*<[^>]+>)?(?:\s*\))?\s*\("
        log_pat = r"(?:\(\s*)?(?:std\s*::\s*log(?:2|10|1p)?[fl]?|[A-Za-z_]\w*\s*\.\s*Log(?:2|10|1p)?|\blog(?:2|10|1p)?[fl]?)(?:\s*<[^>]+>)?(?:\s*\))?\s*\("
    nc_re = re.compile(r"\b(?:n_?c|nc|nC)\b")
    for m in re.finditer(exp_pat, code):
        bal = _extract_balanced_paren(code, m.end() - 1)
        if bal is None:
            continue
        inner, _ = bal
        for lm in re.finditer(log_pat, inner):
            lbal = _extract_balanced_paren(inner, lm.end() - 1)
            if lbal is not None and nc_re.search(lbal[0]):
                hits.append(re.sub(r"\s+", " ", code[m.start() : m.end()] + inner[:80] + ")"))
                break
    return hits


def _has_blanket_sbl_loop(code: str, lang: str = "cpp") -> bool:
    """
    Balanced header + body scan catching blanket `sbl_edges`/`SBLEdges` mutation inside ANY
    `shared_u`/`sharedU`/`sharedEdges` `for`/`while` loop (C++ 3-clause `.size()`, `while`,
    `std::for_each`, Go multi-line 3-clause `;` & composite literals, range) OR loop-free bulk
    range-insert / assign / slice-spread (`sbl_edges.insert(shared_u...)`, `append(SBLEdges, sharedU...)`).
    """
    shared_re = re.compile(r"\b(?:shared_u|sharedU|sharedEdges)\b")
    sel_sbl = r"(?:(?:[A-Za-z_]\w*\s*(?:\.|->)\s*)*(?:sbl_edges|SBLEdges))"
    mut_re = re.compile(
        rf"\b{sel_sbl}\s*(?:\[|(?:\.|->)\s*(?:insert|insert_range|assign|append_range|emplace|emplace_hint|push_back|emplace_back|merge)\s*\()|\bappend\s*\(\s*{sel_sbl}\b"
    )
    # 1. Loop-free bulk range-insert / direct-assignment / copy / copy_if / move / transform / merge / slice-spread / std::for_each checks
    bulk_re = re.compile(
        rf"\b{sel_sbl}\s*(?:\.|->)\s*(?:insert|insert_range|assign|append_range|emplace|emplace_hint|merge)\s*\([^;]{{0,160}}\b(?:shared_u|sharedU|sharedEdges)\b"
        rf"|\b{sel_sbl}\s*=\s*(?:std\s*::\s*move\s*\(\s*)?(?:(?:[A-Za-z_]\w*\s*(?:\.|->)\s*)*(?:shared_u|sharedU|sharedEdges))\b"
        rf"|\bappend\s*\(\s*{sel_sbl}\s*,\s*(?:(?:[A-Za-z_]\w*\s*\.\s*)*(?:shared_u|sharedU|sharedEdges))(?:\s*\[[^\]]*\])?\s*\.\.\."
        rf"|\b(?:maps\s*\.\s*Copy|copy)\s*\(\s*{sel_sbl}\s*,\s*(?:(?:[A-Za-z_]\w*\s*\.\s*)*(?:shared_u|sharedU|sharedEdges))\b"
        rf"|\bstd\s*::\s*(?:ranges\s*::\s*)?(?:copy|copy_if|move|transform)\s*\([^;]{{0,240}}\b(?:shared_u|sharedU|sharedEdges)\b[^;]{{0,240}}\b{sel_sbl}\b",
        flags=re.DOTALL,
    )
    if bulk_re.search(code):
        return True
    if lang != "go":
        for fm in re.finditer(r"\bstd\s*::\s*(?:ranges\s*::\s*)?for_each\s*\(", code):
            bal = _extract_balanced_paren(code, fm.end() - 1)
            if bal is not None and shared_re.search(bal[0]) and mut_re.search(bal[0]):
                return True
        # C++ `do { ... } while (...);` scan (`S3-R12-P0-1`)
        n_c = len(code)
        for dm in re.finditer(r"\bdo\b", code):
            di = dm.end()
            while di < n_c and code[di].isspace():
                di += 1
            if di >= n_c:
                continue
            if code[di] == "{":
                d_dep = 1
                b_s = di + 1
                di += 1
                while di < n_c and d_dep > 0:
                    if code[di] == "{":
                        d_dep += 1
                    elif code[di] == "}":
                        d_dep -= 1
                    di += 1
                d_body = code[b_s : di - 1]
            else:
                semi = code.find(";", di)
                if semi == -1:
                    continue
                d_body = code[di : semi + 1]
                di = semi + 1
            while di < n_c and code[di].isspace():
                di += 1
            mw = re.match(r"while\s*\(", code[di:])
            if mw:
                wbal = _extract_balanced_paren(code, di + mw.end() - 1)
                if wbal is not None and (shared_re.search(wbal[0]) or shared_re.search(d_body)) and mut_re.search(d_body):
                    return True

    # 2. Balanced loop header + body scan (C++ `for`/`while` with nested calls & ISO C++20 alt tokens;
    #    Go `for` with type- & statement-aware composite-literal skipping across multi-line 3-clause headers!)
    n = len(code)
    loop_pat = r"\bfor\b" if lang == "go" else r"\b(?:for|while)\b"
    go_stmt_re = re.compile(
        r":=|(?<![=!<>])=(?!=)|\b(?:return|if|for|switch|select|defer|go|var|type|break|continue|fallthrough)\b|\+\+|--|;"
    )
    go_hdr_bad_kw_re = re.compile(r"\b(?:if|for|switch|select|return|var|func|defer|go)\b")
    for m in re.finditer(loop_pat, code):
        i = m.end()
        while i < n and code[i].isspace():
            i += 1
        if i >= n:
            continue
        if lang != "go" and code[i] == "(":
            bal = _extract_balanced_paren(code, i)
            if bal is None:
                continue
            header, i = bal
            while i < n and code[i].isspace():
                i += 1
        else:
            # In Go, skip balanced `{...}` composite literals inside `for` headers (`for _, x := range []T{...} {`
            # and multi-line 3-clause `for i, _ := 0, []int{1};\n i < len(sharedU); i++ {`) without misclassifying
            # a 1-clause loop body `{ ... }; a := 1; if a > 0 { ... }` as a composite literal (`S3-R11-P0-2`)!
            hdr_start = i
            j = i
            paren_d = 0
            semis_seen = 0
            brace = -1
            while j < n:
                ch = code[j]
                if ch == "(":
                    paren_d += 1
                elif ch == ")" and paren_d > 0:
                    paren_d -= 1
                elif ch == ";" and paren_d == 0:
                    semis_seen += 1
                elif ch == "{" and paren_d == 0:
                    depth_lit = 1
                    k = j + 1
                    while k < n and depth_lit > 0:
                        if code[k] == "{":
                            depth_lit += 1
                        elif code[k] == "}":
                            depth_lit -= 1
                        k += 1
                    lit_inner = code[j + 1 : k - 1]
                    clause_prefix = code[hdr_start:j].rsplit(";", 1)[-1].rstrip()
                    plausible_lit = (
                        (not go_stmt_re.search(lit_inner))
                        and bool(clause_prefix)
                        and (not clause_prefix.endswith(")"))
                        and (
                            clause_prefix.endswith("]")
                            or clause_prefix.endswith("}")
                            or bool(re.search(r"(?::=|(?<![=!<>])=(?!=)|,|\brange\b|\(|&|\[|==|!=|\+|-|\*|/)\s*(?:(?:\*|\[\s*\]|\[[^\]]+\]|map\s*\[[^\]]+\])\s*)*(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*$", clause_prefix))
                        )
                    )
                    is_comp_lit = False
                    if plausible_lit:
                        nl_pos = code.find("\n", k)
                        rest_ln = code[k : nl_pos if nl_pos != -1 else n]
                        # (a) Same-clause composite literal before `{` on the same line (no stmt keyword before `{`)
                        m_same = re.match(r"^\s*([^;}\n]*)\{", rest_ln)
                        if m_same and not go_hdr_bad_kw_re.search(m_same.group(1)):
                            is_comp_lit = True
                        # (b) 3-clause Go `for init; cond; post {` literal (may wrap across newlines AFTER `;`!)
                        need_semis = 2 - semis_seen
                        has_range = bool(re.search(r"\brange\b", code[hdr_start:j]))
                        if (not is_comp_lit) and (not has_range) and need_semis in (1, 2):
                            # Immediate continuation on same line must stay in the clause (comma/semi/op/dot/bracket/paren)
                            if re.match(r"^[ \t]*(?:;|,|\.|\[|\)|==|!=|<=|>=|<|>|\+|-|\*|/|&&|\|\|)", rest_ln):
                                p_scan = k
                                s_cnt = 0
                                p_pd = 0
                                valid_3c = False
                                while p_scan < n:
                                    c2 = code[p_scan]
                                    if c2 == "(":
                                        p_pd += 1
                                    elif c2 == ")" and p_pd > 0:
                                        p_pd -= 1
                                    elif c2 == ";" and p_pd == 0:
                                        s_cnt += 1
                                        if s_cnt > need_semis:
                                            break
                                    elif c2 == "{" and p_pd == 0:
                                        if s_cnt == need_semis and not go_hdr_bad_kw_re.search(code[k:p_scan]):
                                            valid_3c = True
                                            break
                                        # Nested composite literal inside remaining clauses: skip balanced `{...}`
                                        d2 = 1
                                        p_scan += 1
                                        while p_scan < n and d2 > 0:
                                            if code[p_scan] == "{":
                                                d2 += 1
                                            elif code[p_scan] == "}":
                                                d2 -= 1
                                            p_scan += 1
                                        continue
                                    elif c2 == "}" and p_pd == 0:
                                        break
                                    p_scan += 1
                                if valid_3c:
                                    is_comp_lit = True
                    if is_comp_lit:
                        j = k
                        continue
                    brace = j
                    break
                j += 1
            if brace == -1:
                continue
            header = code[hdr_start:brace]
            i = brace
        if not shared_re.search(header):
            continue
        if i >= n:
            continue
        if code[i] == "{":
            depth = 1
            start = i + 1
            i += 1
            while i < n and depth > 0:
                if code[i] == "{":
                    depth += 1
                elif code[i] == "}":
                    depth -= 1
                i += 1
            body = code[start : i - 1]
        else:
            # Handle braceless C++17/20 `for (...) if (init; cond) stmt else stmt2;` and `try {...} catch (...) {...}`!
            j_s = i
            while True:
                p_d = 0
                b_d = 0
                while j_s < n:
                    ch = code[j_s]
                    if ch == "(":
                        p_d += 1
                    elif ch == ")" and p_d > 0:
                        p_d -= 1
                    elif ch == "{" and p_d == 0:
                        b_d += 1
                    elif ch == "}" and p_d == 0:
                        b_d -= 1
                        if b_d <= 0:
                            k_after = j_s + 1
                            while k_after < n and code[k_after].isspace():
                                k_after += 1
                            # Continue past `do { ... } while (...);`, expression braces (`int{0}, ...;`),
                            # lambdas `[](){...}()`, and ISO C++20 alternative operators (`and`, `or`, `xor`, ...)
                            if k_after < n and (
                                re.match(r"(?:while|and|or|bitand|bitor|xor|not_eq)\b", code[k_after:])
                                or code[k_after] in ",;([.+-*/%&|^=!<>?:"
                            ):
                                b_d = 0
                                j_s += 1
                                continue
                            j_s += 1
                            break
                    elif ch == ";" and p_d == 0 and b_d == 0:
                        j_s += 1
                        break
                    j_s += 1
                k_ws = j_s
                while k_ws < n and code[k_ws].isspace():
                    k_ws += 1
                m_cont = re.match(r"(?:else|catch)\b", code[k_ws:])
                if m_cont:
                    j_s = k_ws + m_cont.end()
                    continue
                break
            body = code[i:j_s]
        if mut_re.search(body):
            return True
    return False


_FORB_MACRO_RHS_RE = re.compile(
    r"\b(?:LinearDetrend|linearDetrend|pow|powf|powl|"
    r"exp|expf|expl|exp2|exp2f|exp2l|expm1|expm1f|expm1l|"
    r"log|logf|logl|log2|log2f|log2l|log10|log10f|log10l|log1p|log1pf|log1pl|"
    r"sbl_edges|SBLEdges|n_c|nc|nC)\b"
)


def _parse_fn_macro_params(params_s: str) -> tuple[list[str], str | None]:
    """Parse C++20 function-like macro parameter list, returning `(fixed_params, variadic_name_or_None)`."""
    raw = [p.strip() for p in params_s.split(",") if p.strip()]
    if raw and raw[-1].endswith("..."):
        var_nm = raw[-1][:-3].strip() or "__VA_ARGS__"
        return raw[:-1], var_nm
    return raw, None


def _expand_fn_macro_calls(
    text: str,
    fn_aliases: dict[str, tuple[list[str], str | None, str]],
    only_if_forb_or_relevant: bool = False,
) -> str:
    """Expand C++20 function-like macros (0-arg, no-space, variadic `...`/`__VA_ARGS__`, `##` token paste, and higher-order call wrappers)."""
    out = text
    for name, (fixed_params, var_nm, body) in fn_aliases.items():
        body_always = (
            (not only_if_forb_or_relevant)
            or bool(_FORB_MACRO_RHS_RE.search(body))
            or ("##" in body)
            or any(re.search(rf"\b{re.escape(p)}\s*\(", body) for p in fixed_params)
        )
        pat = re.compile(rf"\b{re.escape(name)}\s*\(")
        pos = 0
        chunks: list[str] = []
        while True:
            m = pat.search(out, pos)
            if not m:
                chunks.append(out[pos:])
                break
            chunks.append(out[pos : m.start()])
            i = m.end()
            depth = 1
            args_raw: list[str] = []
            cur_start = i
            while i < len(out) and depth > 0:
                ch = out[i]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        args_raw.append(out[cur_start:i].strip())
                elif ch == "," and depth == 1:
                    args_raw.append(out[cur_start:i].strip())
                    cur_start = i + 1
                i += 1
            if not fixed_params and var_nm is None and args_raw == [""]:
                args_raw = []
            argc_ok = (depth == 0) and (
                (len(args_raw) >= len(fixed_params)) if var_nm is not None else (len(args_raw) == len(fixed_params))
            )
            args_joined = ", ".join(args_raw)
            if argc_ok and (body_always or bool(_FORB_MACRO_RHS_RE.search(args_joined))):
                repl = body
                for p_nm, a_val in zip(fixed_params, args_raw):
                    repl = re.sub(rf"\b{re.escape(p_nm)}\b", lambda _m, v=a_val: v, repl)
                if var_nm is not None:
                    va_list = args_raw[len(fixed_params) :]
                    if va_list == [""]:
                        va_list = []
                    va_str = ", ".join(va_list)
                    if not va_str:
                        repl = re.sub(rf",\s*##\s*\b(?:{re.escape(var_nm)}|__VA_ARGS__)\b", "", repl)
                    repl = re.sub(rf"\b(?:{re.escape(var_nm)}|__VA_ARGS__)\b", lambda _m, v=va_str: v, repl)
                # Collapse ISO C++20 `##` token pasting after parameter substitution (`CAT(p,ow)` -> `pow`)!
                if "##" in repl:
                    repl = re.sub(r"\s*##\s*", "", repl)
                chunks.append(repl)
                pos = i
            else:
                chunks.append(out[m.start() : m.end()])
                pos = m.end()
        out = "".join(chunks)
    return out


def _expand_forbidden_cpp_macros(_raw_src: str, code_forb: str) -> str:
    """
    Lexical-order ISO C++20 `#define`/`%:define`/`#undef` expander operating strictly on already-lexed &
    `#if 0`-stripped `code_forb` (ZERO raw-string pre-splice hijack, ZERO `#if 0` overwrite, ZERO post-use
    `#undef` bypass; supports no-space `#define F(x)(...)`, variadic `...`/`__VA_ARGS__`, `##` token paste,
    and higher-order call-wrapper macros `APPLY(std::pow, n_c, 2.4)` — `S3-R15-FA2`)!
    """
    pp_def = r"(?:#|%:)\s*define"
    pp_undef = r"(?:#|%:)\s*undef"
    re_fn = re.compile(rf"^\s*{pp_def}\s+([A-Za-z_]\w*)\(([^)]*)\)\s*(.+?)\s*$")
    re_obj = re.compile(rf"^\s*{pp_def}\s+([A-Za-z_]\w*)\s+(.+?)\s*$")
    re_undef = re.compile(rf"^\s*{pp_undef}\s+([A-Za-z_]\w*)\b")

    cur_obj: dict[str, str] = {}
    cur_fn: dict[str, tuple[list[str], str | None, str]] = {}
    out_segments: list[str] = []
    pending_lines: list[str] = []

    def _flush_segment() -> None:
        if not pending_lines:
            return
        seg = "\n".join(pending_lines)
        pending_lines.clear()
        if not cur_obj and not cur_fn:
            out_segments.append(seg)
            return
        resolved_obj = dict(cur_obj)
        resolved_fn = dict(cur_fn)
        for _ in range(8):
            changed = False
            for nm, body in list(resolved_obj.items()):
                nb = body
                for o_nm, o_body in resolved_obj.items():
                    if o_nm != nm:
                        nb = re.sub(rf"\b{re.escape(o_nm)}\b", lambda _m, b=o_body: b, nb)
                nb = _expand_fn_macro_calls(nb, {k: v for k, v in resolved_fn.items() if k != nm})
                if "##" in nb:
                    nb = re.sub(r"\s*##\s*", "", nb)
                if nb != body and len(nb) <= 2048:
                    resolved_obj[nm] = nb
                    changed = True
            for nm, (fp, vn, body) in list(resolved_fn.items()):
                nb = body
                p_set = set(fp) | ({vn, "__VA_ARGS__"} if vn else set())
                for o_nm, o_body in resolved_obj.items():
                    if o_nm != nm and o_nm not in p_set:
                        nb = re.sub(rf"\b{re.escape(o_nm)}\b", lambda _m, b=o_body: b, nb)
                nb = _expand_fn_macro_calls(nb, {k: v for k, v in resolved_fn.items() if k != nm and k not in p_set})
                if nb != body and len(nb) <= 2048:
                    resolved_fn[nm] = (fp, vn, nb)
                    changed = True
            if not changed:
                break
        obj_aliases = {k: v for k, v in resolved_obj.items() if _FORB_MACRO_RHS_RE.search(v)}
        for _ in range(12):
            prev = seg
            for name, body in obj_aliases.items():
                seg = re.sub(rf"\b{re.escape(name)}\b", lambda _m, b=body: b, seg)
            if resolved_fn:
                seg = _expand_fn_macro_calls(seg, resolved_fn, only_if_forb_or_relevant=True)
            if seg == prev or len(seg) > max(len(code_forb) * 8, 2_000_000):
                break
        out_segments.append(seg)

    for ln in code_forb.splitlines():
        m_fn = re_fn.match(ln)
        if m_fn:
            _flush_segment()
            name, params_s, body = m_fn.group(1), m_fn.group(2), m_fn.group(3)
            fp, vn = _parse_fn_macro_params(params_s)
            cur_fn[name] = (fp, vn, body)
            cur_obj.pop(name, None)
            continue
        m_obj = re_obj.match(ln)
        if m_obj:
            _flush_segment()
            name, body = m_obj.group(1), m_obj.group(2)
            cur_obj[name] = body
            cur_fn.pop(name, None)
            continue
        m_ud = re_undef.match(ln)
        if m_ud:
            _flush_segment()
            nm = m_ud.group(1)
            cur_obj.pop(nm, None)
            cur_fn.pop(nm, None)
            continue
        pending_lines.append(ln)
    _flush_segment()
    return "\n".join(out_segments)


def _split_top_level_op(expr: str, op: str) -> list[str]:
    """Split `expr` by top-level binary operator `op` (e.g. `&&`, `||`, `;`) at paren/brace depth 0."""
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(expr)
    ol = len(op)
    while i < n:
        ch = expr[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and expr[i : i + ol] == op:
            # Avoid matching `|` inside `||` or `&` inside `&&` (op is 2 chars so safe)
            parts.append(expr[start:i])
            i += ol
            start = i
            continue
        i += 1
    parts.append(expr[start:])
    return parts


def _eval_bool_const(expr: str, lang: str = "cpp") -> bool | None:
    """Evaluate C++20/Go constant boolean condition including short-circuit `false && ...`, `0u`, `0.0`, `nullptr`, & C++20 `not`/`and`/`or`."""
    s = expr.strip()
    if not s:
        return None
    if lang == "cpp":
        s = re.sub(r"\band\b", "&&", s)
        s = re.sub(r"\bor\b", "||", s)
        s = re.sub(r"\bnot_eq\b", "!=", s)
        s = re.sub(r"\bnot\b", "!", s)
    ev = _eval_cpp_const_expr(s, allow_ext=True)
    if ev is not None:
        return ev
    # Short-circuit top-level `||` and `&&`
    disj = _split_top_level_op(s, "||")
    if len(disj) > 1:
        vals = [_eval_bool_const(p, lang=lang) for p in disj]
        if any(v is True for v in vals):
            return True
        if all(v is False for v in vals):
            return False
        return None
    conj = _split_top_level_op(s, "&&")
    if len(conj) > 1:
        vals = [_eval_bool_const(p, lang=lang) for p in conj]
        if any(v is False for v in vals):
            return False
        if all(v is True for v in vals):
            return True
        return None
    if s.startswith("(") and s.endswith(")"):
        depth = 0
        ok = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    ok = False
                    break
        if ok and depth == 0:
            return _eval_bool_const(s[1:-1], lang=lang)
    return None


def _strip_dead_cpp_switch_body(body_inner: str, target_val: int) -> str:
    """Given `switch (<const_int>) { body_inner }`, keep only the matching arm (incl. fallthrough) and strip dead arms (`S3-R15-FA3`)."""
    # Locate top-level `case <expr>:` and `default:` labels inside `body_inner`
    labels: list[tuple[int, int, str, int | None]] = []
    depth = 0
    i = 0
    n = len(body_inner)
    while i < n:
        ch = body_inner[i]
        if ch in "([{":
            depth += 1
            i += 1
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0:
            m_case = re.match(r"\bcase\b", body_inner[i:])
            if m_case and (i == 0 or not (body_inner[i - 1].isalnum() or body_inner[i - 1] == "_")):
                j = i + m_case.end()
                d2 = 0
                while j < n and not (body_inner[j] == ":" and d2 == 0):
                    if body_inner[j] in "([{":
                        d2 += 1
                    elif body_inner[j] in ")]}":
                        d2 = max(0, d2 - 1)
                    j += 1
                if j < n and body_inner[j] == ":":
                    c_expr = body_inner[i + m_case.end() : j].strip()
                    cv = _eval_cpp_const_value(c_expr, allow_ext=True)
                    labels.append((i, j + 1, "case", int(cv) if isinstance(cv, int) else None))
                    i = j + 1
                    continue
            m_def = re.match(r"\bdefault\s*:", body_inner[i:])
            if m_def and (i == 0 or not (body_inner[i - 1].isalnum() or body_inner[i - 1] == "_")):
                labels.append((i, i + m_def.end(), "default", None))
                i += m_def.end()
                continue
        i += 1
    if not labels:
        return body_inner
    # If any case label could not be evaluated (e.g., enum/macro), bail conservatively without stripping
    if any(kind == "case" and val is None for _, _, kind, val in labels):
        return body_inner
    # Determine which label matches `target_val`
    match_idx = -1
    default_idx = -1
    for li, (_, _, kind, val) in enumerate(labels):
        if kind == "case" and val == target_val:
            match_idx = li
            break
        if kind == "default":
            default_idx = li
    start_idx = match_idx if match_idx >= 0 else default_idx
    if start_idx < 0:
        return " "
    # Keep from `start_idx` forward until a top-level `break;` / `return` / `throw` terminates fallthrough
    kept: list[str] = []
    for li in range(start_idx, len(labels)):
        arm_start = labels[li][1]
        arm_end = labels[li + 1][0] if li + 1 < len(labels) else n
        arm_txt = body_inner[arm_start:arm_end]
        kept.append(arm_txt)
        if re.search(r"\b(?:break|return|throw|goto)\b", arm_txt):
            break
    return " ".join(kept)


def _scan_balanced_paren(code: str, open_idx: int) -> int:
    """Given `code[open_idx] == '('`, return index just past matching `')'`, or -1."""
    depth = 1
    i = open_idx + 1
    n = len(code)
    while i < n and depth > 0:
        if code[i] == "(":
            depth += 1
        elif code[i] == ")":
            depth -= 1
        i += 1
    return i if depth == 0 else -1


def _scan_stmt_or_block(code: str, start_idx: int) -> tuple[int, int]:
    """Return `(body_start, body_end)` for a `{...}` block or single `;`-terminated statement."""
    i = start_idx
    n = len(code)
    while i < n and code[i].isspace():
        i += 1
    if i >= n:
        return i, i
    if code[i] == "{":
        depth = 1
        j = i + 1
        while j < n and depth > 0:
            if code[j] == "{":
                depth += 1
            elif code[j] == "}":
                depth -= 1
            j += 1
        return i, j
    # Single statement (may contain nested parens before `;`)
    depth = 0
    j = i
    while j < n:
        ch = code[j]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == ";" and depth == 0:
            return i, j + 1
        j += 1
    return i, n


def _strip_const_false_branches(code: str, lang: str = "cpp") -> str:
    """
    Fixpoint stripper for unreachable constant-false branches in C++20 and Go (`S3-R13-FA2`, `S3-R14-A2`):
      - C++20: `if [constexpr] (<const_false>)`, `if [constexpr] (<const_true>) {...} else {...}`,
        `while (<const_false>)`, `for (...; <const_false>; ...)` (arbitrary nested parens / const exprs).
      - Go: `if <const_false> {...}`, `if <const_true> {...} else {...}`, `for <const_false> {...}`,
        `for ...; <const_false>; ... {...}` (including parenthesized `(false)` & `1 == 0`).
    """
    out = code
    if lang == "cpp":
        kw_pat = re.compile(r"\b(if\s*(?:constexpr\b)?|while|for|switch)\s*\(")
        for _ in range(2000):
            changed = False
            pos = 0
            while True:
                m = kw_pat.search(out, pos)
                if not m:
                    break
                kw_raw = m.group(1).split()[0]
                open_p = m.end() - 1
                close_p = _scan_balanced_paren(out, open_p)
                if close_p == -1:
                    pos = m.end()
                    continue
                inner = out[open_p + 1 : close_p - 1]
                if kw_raw == "switch":
                    semi = _split_top_level_op(inner, ";")
                    sw_expr = semi[-1].strip() if semi else ""
                    sw_val = _eval_cpp_const_value(sw_expr, allow_ext=True)
                    if isinstance(sw_val, int):
                        b_start, b_end = _scan_stmt_or_block(out, close_p)
                        if b_start < b_end and out[b_start] == "{" and out[b_end - 1] == "}":
                            kept = _strip_dead_cpp_switch_body(out[b_start + 1 : b_end - 1], sw_val)
                            out = out[: m.start()] + " { " + kept + " } " + out[b_end:]
                            changed = True
                            break
                    pos = close_p
                    continue
                if kw_raw == "for":
                    semi = _split_top_level_op(inner, ";")
                    ev = _eval_bool_const(semi[1], lang="cpp") if len(semi) == 3 and semi[1].strip() else None
                elif kw_raw == "if":
                    # C++17/20 init-statement `if [constexpr] (init; cond)` (`S3-R15-FA3`)
                    semi = _split_top_level_op(inner, ";")
                    ev = _eval_bool_const(semi[-1], lang="cpp") if semi else None
                else:
                    ev = _eval_bool_const(inner, lang="cpp")
                if ev is False:
                    _, body_end = _scan_stmt_or_block(out, close_p)
                    if kw_raw == "if":
                        m_el = re.match(r"\s*else\b", out[body_end:])
                        if m_el:
                            # Keep the live `else` branch, drop dead `if (false) ... else`
                            out = out[: m.start()] + " " + out[body_end + m_el.end() :]
                            changed = True
                            break
                    out = out[: m.start()] + " " + out[body_end:]
                    changed = True
                    break
                if ev is True and kw_raw == "if":
                    _, body_end = _scan_stmt_or_block(out, close_p)
                    m_el = re.match(r"\s*else\b", out[body_end:])
                    if m_el:
                        _, else_end = _scan_stmt_or_block(out, body_end + m_el.end())
                        out = out[:body_end] + " " + out[else_end:]
                        changed = True
                        break
                pos = close_p
            if not changed:
                break
        return out

    # Go fixpoint stripper (`if` / `for` without mandatory parens, block body `{...}`, incl. multiline binary ops!)
    go_kw_pat = re.compile(r"\b(if|for)\b")
    go_cont_end_re = re.compile(r"(?:&&|\|\||==|!=|<=|>=|<<|>>|[+\-*/%&|^<>,(\[!=])\s*$")
    for _ in range(2000):
        changed = False
        pos = 0
        while True:
            m = go_kw_pat.search(out, pos)
            if not m:
                break
            kw = m.group(1)
            # Scan header up to top-level `{` (continue across `\n` after Go line-continuing binary operators!)
            i = m.end()
            n = len(out)
            depth = 0
            brace_idx = -1
            while i < n:
                ch = out[i]
                if ch in "([":
                    depth += 1
                elif ch in ")]":
                    depth = max(0, depth - 1)
                elif ch == "{" and depth == 0:
                    brace_idx = i
                    break
                elif ch == "\n" and depth == 0:
                    if not go_cont_end_re.search(out[m.end() : i]):
                        break
                i += 1
            if brace_idx == -1:
                pos = m.end()
                continue
            hdr = out[m.end() : brace_idx].strip()
            if kw == "if":
                semi = _split_top_level_op(hdr, ";")
                cond_s = semi[-1].strip() if semi else ""
                ev = _eval_bool_const(cond_s, lang="go")
            else:
                semi = _split_top_level_op(hdr, ";")
                if len(semi) == 3:
                    ev = _eval_bool_const(semi[1], lang="go") if semi[1].strip() else None
                elif len(semi) == 1 and hdr:
                    ev = _eval_bool_const(hdr, lang="go")
                else:
                    ev = None
            if ev is False:
                _, body_end = _scan_stmt_or_block(out, brace_idx)
                if kw == "if":
                    m_el = re.match(r"\s*else\b", out[body_end:])
                    if m_el:
                        out = out[: m.start()] + " " + out[body_end + m_el.end() :]
                        changed = True
                        break
                out = out[: m.start()] + " " + out[body_end:]
                changed = True
                break
            if ev is True and kw == "if":
                _, body_end = _scan_stmt_or_block(out, brace_idx)
                m_el = re.match(r"\s*else\b", out[body_end:])
                if m_el:
                    # Handle both `else { ... }` and `else if ... { ... }`
                    el_start = body_end + m_el.end()
                    m_elif = re.match(r"\s*if\b", out[el_start:])
                    if m_elif:
                        # Advance to the `{` of the `else if`, then strip its `{...}`
                        k = el_start + m_elif.end()
                        d2 = 0
                        while k < len(out) and not (out[k] == "{" and d2 == 0):
                            if out[k] in "([":
                                d2 += 1
                            elif out[k] in ")]":
                                d2 = max(0, d2 - 1)
                            k += 1
                        _, else_end = _scan_stmt_or_block(out, k)
                    else:
                        _, else_end = _scan_stmt_or_block(out, el_start)
                    out = out[:body_end] + " " + out[else_end:]
                    changed = True
                    break
            pos = brace_idx + 1
        if not changed:
            break
    return out


def _scan_core_code(
    raw: str,
    label: str,
    rep: GateReport,
    gate: str,
    lang: str = "cpp",
    per_file_sources: list[str] | None = None,
    per_file_req_allowed: list[bool] | None = None,
) -> None:
    """
    Apply IDENTICAL M1, M2, M5, and M6 guards to stripped executable C++20 or Go code using
    DUAL conservative preprocessor views (conservative-live for forbidden checks with C++20
    `#define` alias expansion; conservative-dead for required symbol checks with constant-false
    dead-branch stripping, excluding Go-ignored/OS-arch-constrained files from required checks!).
    """
    if per_file_sources is not None:
        flags = per_file_req_allowed if per_file_req_allowed is not None else [True] * len(per_file_sources)
        file_codes_forb = [
            _expand_forbidden_cpp_macros(s, strip_c_go_comments_and_strings(s, lang=lang, unknown_live=True))
            if lang == "cpp"
            else strip_c_go_comments_and_strings(s, lang=lang, unknown_live=True)
            for s in per_file_sources
        ]
        file_codes_req = [
            _strip_const_false_branches(strip_c_go_comments_and_strings(s, lang=lang, unknown_live=False), lang=lang)
            if allow
            else ""
            for s, allow in zip(per_file_sources, flags)
        ]
        code_forb = "\n".join(file_codes_forb)
        code_req = "\n".join(file_codes_req)
    else:
        allow_single = per_file_req_allowed[0] if per_file_req_allowed else True
        code_forb_raw = strip_c_go_comments_and_strings(raw, lang=lang, unknown_live=True)
        code_forb = _expand_forbidden_cpp_macros(raw, code_forb_raw) if lang == "cpp" else code_forb_raw
        code_req = (
            _strip_const_false_branches(strip_c_go_comments_and_strings(raw, lang=lang, unknown_live=False), lang=lang)
            if allow_single
            else ""
        )
        file_codes_forb = [code_forb]
        file_codes_req = [code_req]

    # M1 guard: LinearDetrend (in conservative-live) without executable trend-orthogonal basis (in conservative-dead!)
    lin_re = re.compile(r"\b(?:LinearDetrend|linearDetrend)\s*\(")
    ortho_re = re.compile(
        r"\b(?:TrendOrthogonalIndices|trendOrthogonalIndices|GramSchmidt|gramSchmidt|BuildW16|buildW16|WalshOrthogonal|walshOrthogonal)\s*\("
    )
    m1_bad = any(lin_re.search(ff) and not ortho_re.search(fr) for ff, fr in zip(file_codes_forb, file_codes_req))
    if m1_bad:
        rep.fail(gate, f"[M1] {label}: LinearDetrend() called without unconditional executable trend-orthogonal basis / GramSchmidt.")
    else:
        rep.ok(gate, f"[M1] {label}: No unorthogonalized LinearDetrend() covariance violation in executable code.")

    # M1b guard: Unconditional executable e-process call/method invocation (conservative-dead view!)
    has_eprocess = bool(
        re.search(
            r"\b(?:UpdateEProcess|updateEProcess|ComputeV4EValue|computeV4EValue|NewStartTimeMixtureEProcess|NewLagMixtureEProcess)\s*\("
            r"|\b(?:StartTimeMixtureEProcess|LagMixtureEProcess)\b[^{;\n]*\{[^}]*\b(?:Update|update)\s*\(",
            code_req,
            flags=re.DOTALL,
        )
    )
    if not has_eprocess:
        rep.fail(gate, f"[M1] {label}: No unconditional executable anytime-valid e-process / supermartingale implementation found.")
    else:
        rep.ok(gate, f"[M1] {label}: Executable anytime-valid e-process symbols present.")

    # M2 guard: Balanced blanket sbl_edges/SBLEdges blacklisting (conservative-live) without unconditional exoneration (conservative-dead)
    blanket_sbl = _has_blanket_sbl_loop(code_forb, lang=lang)
    has_exoneration = bool(
        re.search(
            r"\b(?:ExonerateEdge|exonerateEdge|UpdateEdgeSuspicion|updateEdgeSuspicion)\s*\("
            r"|\b(?:edge_suspicion|edgeSuspicion|EdgeSuspicion)\s*(?:\[|\.)",
            code_req,
        )
    )
    if blanket_sbl and not has_exoneration:
        rep.fail(gate, f"[M2] {label}: Blanket sbl_edges/SBLEdges blacklisting without unconditional executable exoneration/suspicion.")
    else:
        rep.ok(gate, f"[M2] {label}: Shared-edge localization avoids unconditional blanket blacklisting.")

    # M5 guard (conservative-live): Balanced-paren pow() AND exp/exp2(... log/log2/log10(n_c)) across newlines!
    empirical_exps: list[str] = []
    nc_re = re.compile(r"\b(?:n_?c|nc|nC)\b")
    for arg1, arg2 in _extract_pow_calls(code_forb, lang=lang):
        if nc_re.search(arg1):
            if not re.fullmatch(r"[1-4](?:\.0+)?[fFlL]?", arg2):
                empirical_exps.append(arg2)
        elif nc_re.search(arg2):
            empirical_exps.append(f"pow({arg1}, {arg2})")
    empirical_exps.extend(_extract_exp_log_nc_calls(code_forb, lang=lang))
    if empirical_exps:
        rep.fail(gate, f"[M5] {label}: Found non-integer/empirical n_c power-law exponents {sorted(set(empirical_exps))} in executable code.")
    else:
        rep.ok(gate, f"[M5] {label}: No empirical fractional n_c power-law exponents in executable code.")

    # M6 guard (conservative-dead): Unconditional executable self-power witness + fail-closed UnderpoweredUnknown coupling!
    has_self_pwr = bool(
        re.search(
            r"\b(?:ComputeSelfPower|computeSelfPower|ComputeSelfZ|UpdateSelfPower|updateSelfPower)\s*\("
            r"|\b(?:mp_self|selfEProcess|SelfEProcess)\s*\.\s*(?:Update|update|Wealth|wealth)\s*\(",
            code_req,
        )
    )
    has_unknown_coupling = bool(
        re.search(
            r"\b(?:ComputeUnknownCouplingFactor|computeUnknownCouplingFactor)\s*\(",
            code_req,
        )
    ) and bool(
        re.search(
            r"\b(?:UnderpoweredUnknown|SbdUnderpoweredUnknown)\b",
            code_req,
        )
    )
    if not (has_self_pwr and has_unknown_coupling):
        rep.fail(
            gate,
            f"[M6] {label}: Missing unconditional executable self-power witness ({has_self_pwr}) "
            f"and/or fail-closed UnderpoweredUnknown coupling ({has_unknown_coupling}).",
        )
    else:
        rep.ok(gate, f"[M6] {label}: Executable self-power witness and fail-closed UnderpoweredUnknown coupling present.")


def check_gate3_core_code(repo_root: Path, core_override: Path | None, rep: GateReport) -> None:
    gate = "G3-CoreMethodGuards"
    if core_override is not None:
        if not core_override.is_file():
            rep.fail(gate, f"Core source file not found: {core_override}")
        else:
            rel_p = core_override.relative_to(repo_root) if core_override.is_relative_to(repo_root) else Path(core_override.name)
            rel = rel_p.as_posix()
            lang = "go" if core_override.suffix == ".go" else "cpp"
            req_ok = _is_go_unconditionally_built(rel_p) if lang == "go" else True
            _scan_core_code(core_override.read_text(encoding="utf-8"), rel, rep, gate, lang=lang, per_file_req_allowed=[req_ok])
        return

    cpp_target, go_dir = _active_core_paths(repo_root)
    if cpp_target.is_file():
        _scan_core_code(cpp_target.read_text(encoding="utf-8"), cpp_target.relative_to(repo_root).as_posix(), rep, gate, lang="cpp")
    else:
        rep.fail(gate, f"Core C++ file not found: {cpp_target}")

    if not go_dir.is_dir():
        rep.fail(gate, f"Core Go directory not found: {go_dir}")
        return
    go_files = sorted(p for p in go_dir.rglob("*.go") if not p.name.endswith("_test.go"))
    if not go_files:
        rep.fail(gate, f"Core Go directory {go_dir.relative_to(repo_root)} contains 0 non-test .go files.")
        return
    go_sources = [p.read_text(encoding="utf-8") for p in go_files]
    go_req_flags = [_is_go_unconditionally_built(p.relative_to(go_dir)) for p in go_files]
    combined_go = "\n".join(go_sources)
    _scan_core_code(
        combined_go,
        f"{go_dir.relative_to(repo_root).as_posix()}/**/*.go",
        rep,
        gate,
        lang="go",
        per_file_sources=go_sources,
        per_file_req_allowed=go_req_flags,
    )


def check_gate4_reconciliation(repo_root: Path, rep: GateReport) -> None:
    gate = "G4-SimLiveReconcile"
    rec_path = repo_root / "experiments" / "SIM_LIVE_RECONCILIATION.json"
    if not rec_path.is_file():
        rep.fail(gate, f"Missing {rec_path.relative_to(repo_root)} (controlled parameter-matched ns-3 vs. Linux emulation reconciliation).")
        return

    try:
        data = json.loads(rec_path.read_text(encoding="utf-8"))
    except Exception as exc:
        rep.fail(gate, f"Invalid JSON in SIM_LIVE_RECONCILIATION.json: {exc}")
        return

    pairs = data.get("matched_pairs", []) if isinstance(data, dict) else []
    if not isinstance(pairs, list) or not pairs:
        rep.fail(gate, "SIM_LIVE_RECONCILIATION.json has no matched_pairs entries.")
        return

    repo_resolved = repo_root.resolve()
    rec_resolved = rec_path.resolve()
    placeholder_re = re.compile(
        r"(?<![A-Za-z0-9])(?:placeholder|dummy|mock|fake|todo|tbd|stub|sample|example)\d*(?![A-Za-z0-9])",
        flags=re.IGNORECASE,
    )
    unexplained = []
    for item in pairs:
        if not isinstance(item, dict):
            unexplained.append("non-dict entry")
            continue
        raw_name = item.get("scenario")
        if not isinstance(raw_name, str) or not raw_name.strip():
            unexplained.append(f"missing/empty scenario name ({raw_name!r})")
            continue
        name = raw_name.strip()
        if placeholder_re.search(name):
            unexplained.append(f"{name} (placeholder scenario name rejected)")
            continue
        raw_sim = item.get("sim_value")
        raw_live = item.get("live_value")
        if not (_is_finite_real(raw_sim) and _is_finite_real(raw_live)):
            unexplained.append(f"{name} (missing/bool/non-finite sim_value={raw_sim!r} or live_value={raw_live!r})")
            continue
        sim_v = float(raw_sim)
        live_v = float(raw_live)
        denom = max(abs(sim_v), abs(live_v), 1e-9)
        rel_diff_pct = 100.0 * abs(sim_v - live_v) / denom

        # Require an existing, in-repo, non-self, non-placeholder verified raw JSON artifact for EVERY matched pair (`S3-R13-FA3`, `S3-R14-A3`)!
        raw_art = item.get("artifact_path")
        art = raw_art.strip() if isinstance(raw_art, str) else ""
        if art and placeholder_re.search(art):
            unexplained.append(f"{name} (placeholder artifact_path={art!r} rejected)")
            continue
        art_data: dict[str, object] | None = None
        if art:
            art_fp = (repo_root / art).resolve()
            if art_fp.is_relative_to(repo_resolved) and art_fp != rec_resolved and art_fp.is_file() and art_fp.stat().st_size > 0:
                try:
                    loaded = json.loads(art_fp.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        art_data = loaded
                except Exception:
                    art_data = None
        art_scen = art_data.get("scenario").strip() if (art_data and isinstance(art_data.get("scenario"), str)) else ""
        if art_data is None or art_scen != name:
            unexplained.append(f"{name} (missing or mismatched verified artifact_path={art!r})")
            continue

        # Verify pre-isolation sim_value/live_value against artifact (and raw arrays if present) on EVERY pair!
        a_sim = art_data.get("sim_value")
        a_live = art_data.get("live_value")
        if not (_is_finite_real(a_sim) and _is_finite_real(a_live)):
            unexplained.append(f"{name} (artifact {art!r} missing numeric sim_value/live_value)")
            continue
        as_v, al_v = float(a_sim), float(a_live)
        if abs(as_v - sim_v) > max(1e-6, 1e-4 * abs(sim_v)) or abs(al_v - live_v) > max(1e-6, 1e-4 * abs(live_v)):
            unexplained.append(f"{name} (artifact values sim={as_v}/live={al_v} do not match manifest sim={sim_v}/live={live_v})")
            continue
        def _extract_trial_metric(tr: object, mkey: str) -> float | None:
            if not isinstance(tr, dict):
                return None
            if mkey in tr and _is_finite_real(tr[mkey]):
                return float(tr[mkey])
            sub_m = tr.get("metrics")
            if isinstance(sub_m, dict) and mkey in sub_m and _is_finite_real(sub_m[mkey]):
                return float(sub_m[mkey])
            return None

        metric_name = str(art_data.get("metric") or item.get("metric") or "").strip()
        arr_failed = False
        for arr_key, tr_key, scalar_v in (("sim_vals", "sim_trials", as_v), ("live_vals", "live_trials", al_v)):
            arr = art_data.get(arr_key)
            if not (isinstance(arr, list) and arr and all(_is_finite_real(x) for x in arr)):
                unexplained.append(f"{name} (missing or invalid raw array {arr_key} in {art!r})")
                arr_failed = True
                break
            arr_mean = sum(float(x) for x in arr) / len(arr)
            if abs(arr_mean - scalar_v) > max(0.05, 5e-3 * abs(scalar_v)):
                unexplained.append(f"{name} (raw {arr_key} mean={arr_mean:.3f} != {scalar_v:.3f})")
                arr_failed = True
                break
            trials = art_data.get(tr_key)
            if not isinstance(trials, list) or len(trials) != len(arr):
                unexplained.append(f"{name} (missing or length-mismatched raw {tr_key} in {art!r})")
                arr_failed = True
                break
            if metric_name:
                for ti, (tv, tr_obj) in enumerate(zip(arr, trials)):
                    ext = _extract_trial_metric(tr_obj, metric_name)
                    if ext is None or abs(ext - float(tv)) > max(0.05, 5e-3 * abs(float(tv))):
                        unexplained.append(f"{name} ({tr_key}[{ti}].{metric_name}={ext} != {arr_key}[{ti}]={tv})")
                        arr_failed = True
                        break
                if arr_failed:
                    break
        if arr_failed:
            continue

        if rel_diff_pct > 10.0:
            raw_post = item.get("post_isolation_rel_diff_pct")
            post_diff = float(raw_post) if _is_finite_real(raw_post) else float("nan")
            p_sim = art_data.get("post_sim_value")
            p_live = art_data.get("post_live_value")
            art_verified = False
            if _is_finite_real(p_sim) and _is_finite_real(p_live):
                ps, pl = float(p_sim), float(p_live)
                recomp_pct = 100.0 * abs(ps - pl) / max(abs(ps), abs(pl), 1e-9)
                arr_ok = True
                for arr_key, tr_key, scalar_v in (("post_sim_vals", "post_sim_trials", ps), ("post_live_vals", "post_live_trials", pl)):
                    arr = art_data.get(arr_key)
                    if not (isinstance(arr, list) and arr and all(_is_finite_real(x) for x in arr)):
                        arr_ok = False
                        break
                    arr_mean = sum(float(x) for x in arr) / len(arr)
                    if abs(arr_mean - scalar_v) > max(0.05, 5e-3 * abs(scalar_v)):
                        arr_ok = False
                        break
                    trials = art_data.get(tr_key)
                    if not isinstance(trials, list) or len(trials) != len(arr):
                        arr_ok = False
                        break
                    if metric_name:
                        for tv, tr_obj in zip(arr, trials):
                            ext = _extract_trial_metric(tr_obj, metric_name)
                            if ext is None or abs(ext - float(tv)) > max(0.05, 5e-3 * abs(float(tv))):
                                arr_ok = False
                                break
                        if not arr_ok:
                            break
                art_verified = arr_ok and (0.0 <= recomp_pct <= 10.0) and math.isfinite(post_diff) and abs(recomp_pct - post_diff) <= 0.15
            if not (art_verified and math.isfinite(post_diff) and (0.0 <= post_diff <= 10.0)):
                unexplained.append(
                    f"{name} (sim={sim_v}, live={live_v}, delta={rel_diff_pct:.1f}%, post={post_diff}%, artifact_verified={art_verified})"
                )
    if unexplained:
        rep.fail(gate, "Unreconciled >10% sim-vs-emulation discrepancies: " + "; ".join(unexplained))
    else:
        rep.ok(gate, f"All {len(pairs)} matched sim-vs-emulation pairs reconciled within <=10% with verified artifacts.")


def _find_top_level_tabular_spans(src: str) -> list[tuple[int, int]]:
    """Balanced depth parser for `\\begin{tabular[*x]?}...\\end{tabular[*x]?}` handling nested IEEE headers (`S3-R11-P0-4`)."""
    tok_re = re.compile(r"\\(begin|end)\{tabular[*x]?\}")
    spans: list[tuple[int, int]] = []
    depth = 0
    start_idx = -1
    for m in tok_re.finditer(src):
        if m.group(1) == "begin":
            if depth == 0:
                start_idx = m.start()
            depth += 1
        else:
            if depth > 0:
                depth -= 1
                if depth == 0 and start_idx >= 0:
                    spans.append((start_idx, m.end()))
                    start_idx = -1
    return spans


def _grab_balanced_brace(s_in: str, p0: int) -> tuple[str, int] | None:
    """Grab balanced `{...}` starting at `s_in[p0] == '{'` (arbitrary depth, honoring escaped `\\{`/`\\}`)."""
    if p0 >= len(s_in) or s_in[p0] != "{":
        return None
    depth = 0
    j = p0
    while j < len(s_in):
        if s_in[j] == "\\" and j + 1 < len(s_in):
            j += 2
            continue
        if s_in[j] == "{":
            depth += 1
        elif s_in[j] == "}":
            depth -= 1
            if depth == 0:
                return s_in[p0 + 1 : j], j + 1
        j += 1
    return None


def _skip_tabular_header_args(s_in: str, pos: int, max_braces: int = 2) -> int:
    """Skip optional `[...]` and up to `max_braces` balanced `{...}` arguments after `\\begin{tabular[*x]?}`."""
    n = len(s_in)
    i = pos
    while i < n and s_in[i].isspace():
        i += 1
    if i < n and s_in[i] == "[":
        b_dep = 1
        i += 1
        while i < n and b_dep > 0:
            if s_in[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if s_in[i] == "[":
                b_dep += 1
            elif s_in[i] == "]":
                b_dep -= 1
            i += 1
    for _ in range(max_braces):
        j = i
        while j < n and s_in[j].isspace():
            j += 1
        if j < n and s_in[j] == "{":
            bal = _grab_balanced_brace(s_in, j)
            if bal is None:
                break
            i = bal[1]
        else:
            break
    return i


def _unwrap_nested_tabulars(body: str) -> str:
    """Flatten inner `\\begin{tabular}...\\end{tabular}` and `\\makecell`/`\\thead` multiline cells at arbitrary brace nesting depth (`S3-R12-P0-5`)."""
    cur = body
    # 1. Unwrap any inner tabular environments via balanced-depth span finder + balanced brace arg skipping
    for _ in range(8):
        spans = _find_top_level_tabular_spans(cur)
        if not spans:
            break
        parts: list[str] = []
        last = 0
        for s_i, e_i in spans:
            parts.append(cur[last:s_i])
            sub = cur[s_i:e_i]
            m_b = re.match(r"\\begin\{tabular[*x]?\}", sub)
            if m_b:
                i_start = _skip_tabular_header_args(sub, m_b.end(), max_braces=2)
                inner = re.sub(r"\\end\{tabular[*x]?\}$", "", sub[i_start:])
                inner_flat = re.sub(r"\\\\(?:\[[^\]]*\])?|\\tabularnewline\b", " ", inner).strip()
                parts.append(" " + inner_flat + " ")
            else:
                parts.append(sub)
            last = e_i
        parts.append(cur[last:])
        nxt = "".join(parts)
        if nxt == cur:
            break
        cur = nxt

    # 2. Unwrap `\makecell[...]{...}` and `\thead[...]{...}` balanced-brace arguments
    mc_re = re.compile(r"\\(?:makecell|thead)\b")
    for _ in range(8):
        m = mc_re.search(cur)
        if not m:
            break
        i_after = _skip_tabular_header_args(cur, m.end(), max_braces=0)
        while i_after < len(cur) and cur[i_after].isspace():
            i_after += 1
        bal = _grab_balanced_brace(cur, i_after)
        if bal is None:
            break
        inner_flat = re.sub(r"\\\\(?:\[[^\]]*\])?|\\tabularnewline\b", " ", bal[0]).strip()
        cur = cur[: m.start()] + " " + inner_flat + " " + cur[bal[1] :]
    return cur


def _extract_latex_table_rows(text_lines: str) -> list[list[str]]:
    """
    Extract logical rows from every balanced top-level `\\begin{tabular[*x]?}...\\end{tabular[*x]?}`
    block (unwrapping nested IEEE multiline header tabulars & `\\makecell`/`\\thead` before splitting
    on `\\\\` / `\\tabularnewline`), plus fallback for any standalone `&`-rows outside explicit tabulars.
    """
    tables: list[list[str]] = []
    consumed_spans = _find_top_level_tabular_spans(text_lines)
    for s_i, e_i in consumed_spans:
        body = text_lines[s_i:e_i]
        m_b = re.match(r"\\begin\{tabular[*x]?\}", body)
        if m_b:
            i_start = _skip_tabular_header_args(body, m_b.end(), max_braces=2)
            body = body[i_start:]
        body = re.sub(r"\\end\{tabular[*x]?\}$", "", body)
        body = _unwrap_nested_tabulars(body)
        raw_rows = re.split(r"\\\\(?:\[[^\]]*\])?|\\tabularnewline\b", body)
        rows = [re.sub(r"\s+", " ", r).strip() for r in raw_rows if "&" in r]
        if rows:
            tables.append(rows)

    # Also capture any bare `&` rows outside explicit tabular environments (e.g. \input fragments)
    outside = text_lines
    for s_i, e_i in reversed(consumed_spans):
        outside = outside[:s_i] + "\n" + outside[e_i:]
    if "&" in outside:
        raw_rows = re.split(r"\\\\(?:\[[^\]]*\])?|\\tabularnewline\b|\n\s*\n", outside)
        rows = [re.sub(r"\s+", " ", r).strip() for r in raw_rows if "&" in r]
        if rows:
            tables.append(rows)
    return tables


def check_gate5_manuscript(tex_path: Path, rep: GateReport) -> None:
    gate = "G5-ManuscriptAudit"
    if not tex_path.is_file():
        rep.fail(gate, f"Manuscript file not found: {tex_path}")
        return

    raw = tex_path.read_text(encoding="utf-8")
    cleaned_lines: list[str] = []
    for ln in raw.splitlines():
        if re.match(r"^\s*%", ln):
            continue
        cleaned_lines.append(re.sub(r"(?<!\\)((?:\\\\)*)%.*$", r"\1", ln))
    text_lines = "\n".join(cleaned_lines)
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", text_lines)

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
        window = text[max(0, m.start() - 250) : min(len(text), m.end() + 250)]
        if re.search(r"10\^\{?-|[1-9](?:\.\d+)?e-\d+|3\.97", window, flags=re.IGNORECASE):
            rep.fail(gate, "Manuscript claims 'bit-exact' alongside nonzero floating-point discrepancy.")
            break

    # 3. TAPS RFC 9621/9622 misattribution
    if re.search(
        r"(all\s+)?(five|5)\s+(?:canonical\s+)?(?:IETF\s+Transport\s+Services\s*\(TAPS\)|TAPS)\s+(?:traffic\s+)?classes"
        r"|canonical\s+TAPS\s+(traffic\s+)?classes",
        text,
        flags=re.IGNORECASE,
    ):
        rep.fail(gate, "Misattributes C1-C5 as 'all five / canonical TAPS classes' (RFCs 9621/9622 define properties, not 5 fixed classes).")

    # 4. Mathematical monotonicity verification (handles signed/negative/positive chains, both before & after `monotonic`, e.g./Fig./Sec.)
    mono_errors = []
    # Normalize common abbreviations so sentence boundary doesn't cut short at `e.g.`, `Fig.`, `Sec.`, etc.
    text_mono = re.sub(r"\b(e\.g|i\.e|Fig|Sec|Tab|Eq|vs|al)\.", lambda m: m.group(1).replace(".", "_") + "_", text)
    unit_tok = r"(?:(?:\s|\\,|~)*(?:\\(?:text|mathrm)\{[^}]*\}|\\%|%|ms|s|Mbps|Gbps))?"
    num_tok = rf"\$?[+-]?\d+(?:\.\d+)?{unit_tok}\$?"
    arrow_tok = r"\s*\$?\s*(?:\\rightarrow|\\to|->|→)\s*\$?\s*"
    chain_re = re.compile(rf"({num_tok}(?:{arrow_tok}{num_tok}){{2,}})")
    seen_chains: set[tuple[int, int]] = set()
    for m in re.finditer(r"monotonic\w*", text_mono, flags=re.IGNORECASE):
        # Scan the enclosing sentence (up to 240 chars before & 320 chars after `monotonic*`, stopping at sentence boundary)
        left_slice = text_mono[max(0, m.start() - 240) : m.start()]
        lm = re.search(r"(?:(?<!\d)\.\s|\n)(?!.*(?:(?<!\d)\.\s|\n))", left_slice)
        s_lo = (max(0, m.start() - 240) + lm.end()) if lm else max(0, m.start() - 240)
        right_slice = text_mono[m.end() : min(len(text_mono), m.end() + 320)]
        rm = re.search(r"(?<!\d)\.\s|\n", right_slice)
        s_hi = (m.end() + rm.start()) if rm else min(len(text_mono), m.end() + 320)
        snippet = text_mono[s_lo:s_hi]
        for cm in chain_re.finditer(snippet):
            span = (s_lo + cm.start(), s_lo + cm.end())
            if span in seen_chains:
                continue
            seen_chains.add(span)
            clean_chain = re.sub(r"\\(?:text|mathrm)\{[^}]*\}", "", cm.group(1))
            vals = [float(x) for x in re.findall(r"(?<![A-Za-z])[+-]?\d+(?:\.\d+)?", clean_chain)]
            if len(vals) >= 3:
                inc = all(vals[i] <= vals[i + 1] for i in range(len(vals) - 1))
                dec = all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))
                if not (inc or dec):
                    mono_errors.append(f"{vals} in '{cm.group(1).strip()}'")
    if mono_errors:
        rep.fail(gate, "Mathematically false monotonicity claim(s): " + "; ".join(mono_errors))
    else:
        rep.ok(gate, "All explicit arrow-chain monotonicity claims verified.")

    # 5. Zero/low-count FP denominator & LOCAL + EXACT numerical Clopper-Pearson verification!
    if re.search(
        r"(?:zero|0)\s+[^.\n]{0,45}(?:false positives?|FPs?)\s*(?:/|in|over|across|of)\s*\d+\s+(?:[a-z0-9-]+\s+){0,2}trials",
        text,
        flags=re.IGNORECASE,
    ):
        rep.fail(gate, "Zero-FP claim cites total 'trials' instead of eligible disjoint-SBD opportunity denominator.")

    pct_tok = r"(?:(?:\s|\\,|~)*(?:\\%|%))"
    hdr_ub_re = re.compile(rf"(?:1s\s*)?95{pct_tok}?\s*UB|\b(?:UB|CP|Clopper|upper\s+bound|95{pct_tok}\s*CI|CI)\b", flags=re.IGNORECASE)
    # Only exempt a top-level tabular block from `unbound_ratios` when an ACTUAL header row (before data ratios)
    # matches `hdr_ub_re`, preventing data cells like `CI traffic` from disabling `unbound_ratios` (`S3-R12-P0-5`)!
    ub_table_spans: list[tuple[int, int]] = []
    # Support comma-grouped integers (`0/1,080`, `0/1,100`) across all Gate 5 prose & table ratio checks (`S3-R13-FA3`)!
    num_tok = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
    def _parse_int(s_num: str) -> int:
        return int(s_num.replace(",", ""))

    for ts, te in _find_top_level_tabular_spans(text):
        sub_tbls = _extract_latex_table_rows(text[ts:te])
        has_hdr_ub = False
        if sub_tbls:
            for r_s in sub_tbls[0]:
                r_cells = [c.strip() for c in re.split(r"(?<!\\)&", r_s)]
                r_has_data = any(
                    _parse_int(rm.group(2)) >= 2 and 0 <= _parse_int(rm.group(1)) < _parse_int(rm.group(2))
                    for c in r_cells
                    for rm in re.finditer(rf"\b({num_tok})\s*/\s*({num_tok})\b", c)
                )
                if r_has_data:
                    break
                if any(hdr_ub_re.search(c) for c in r_cells):
                    has_hdr_ub = True
                    break
        if has_hdr_ub:
            ub_table_spans.append((ts, te))

    unbound_ratios = []
    cp_kw_re = re.compile(r"Clopper|CP\s*(?:UB|bound|CI)|upper\s+(?:confidence\s+)?bound|(?:1s\s*)?95\s*(?:\\%|%)?\s*(?:UB|CI|upper|CP|confidence\s+interval)|\bUB\s+at\s+(?:1s\s*)?95", flags=re.IGNORECASE)
    for m in re.finditer(rf"\b([0-3])\s*/\s*({num_tok})\b", text):
        if any(ts <= m.start() < te for ts, te in ub_table_spans):
            continue
        k_v, n_v = _parse_int(m.group(1)), _parse_int(m.group(2))
        if n_v >= 2 and k_v < n_v:
            win = text[max(0, m.start() - 120) : min(len(text), m.end() + 180)]
            if not cp_kw_re.search(win):
                unbound_ratios.append(f"{k_v}/{n_v}")
    if unbound_ratios:
        rep.fail(gate, f"Found low-count k/N ratio(s) without local Clopper-Pearson 95% bound: {unbound_ratios[:5]}.")

    # Strip integer confidence-level tokens (`95\%:`, `at 95\% conf.`, `1s 95\% CP`, `95\% exact CP`) before extracting UB percentages (`S3-R11..14`)
    _cp_qual = r"(?:(?:exact|1s|one[- ]sided|two[- ]sided)\s*)*"
    conf_lvl_re = re.compile(
        rf"(?:\bat\s+|\bfor\s+|\bwith\s+)?{_cp_qual}(?:90|95|99)(?!\.\d){pct_tok}\s*{_cp_qual}(?::|conf(?:idence)?\.?|CP\b|Clopper\b|UB\b|CI\b|upper\b|bound\b)",
        flags=re.IGNORECASE,
    )
    def _strip_conf_level(s_in: str) -> str:
        return conf_lvl_re.sub(" ", s_in)

    # Prose-safe confidence-level normalizer: strips `at 95\% conf(idence)` / `1s 95\%` / `95\% exact/1s/one-sided`
    # AND unwraps simple LaTeX formatting macros while PRESERVING leading commas (preventing point-estimate FP!)
    # and the `CP`/`Clopper–Pearson`/`UB`/`upper bound`/`CI` keyword (`S3-R12..R15`)!
    _cp_dash_re = r"Clopper[\s\-\u2013\u2014]+Pearson"
    prose_conf_before_kw_re = re.compile(
        rf"(?:\bat\s+|\bfor\s+|\bwith\s+)?{_cp_qual}(?:90|95|99)(?!\.\d){pct_tok}\s*{_cp_qual}(?:conf(?:idence)?\.?\s*)?(?=(?:CP|Clopper|UB|CI|upper\s+(?:confidence\s+)?bound)\b)",
        flags=re.IGNORECASE,
    )
    prose_conf_after_kw_re = re.compile(
        rf"(\b(?:CP|{_cp_dash_re}|UB|CI|upper\s+(?:confidence\s+)?bound|bound)\b(?:\s+(?:UB|bound|CI))?)\s*(?:,\s*)?(?:at\s+|for\s+|with\s+)?{_cp_qual}(?:90|95|99)(?!\.\d){pct_tok}(?:\s*conf(?:idence)?\.?)?",
        flags=re.IGNORECASE,
    )
    fmt_macro_re = re.compile(
        r"\\(?:textbf|emph|textit|textrm|mathrm|textsf|textsc|textsl|textmd|textup|underline|text|mathit|mathbf|texttt|mbox|hbox)\{([^{}]*)\}"
    )
    def _normalize_prose_cp(s_in: str) -> str:
        s_out = s_in
        for _ in range(8):
            nxt = fmt_macro_re.sub(r"\1", s_out)
            if nxt == s_out:
                break
            s_out = nxt
        s_out = prose_conf_after_kw_re.sub(r"\1", s_out)
        s_out = prose_conf_before_kw_re.sub(" ", s_out)
        return s_out

    # Numerical check on prose (handles post-ratio, pre-ratio, UB-before-ratio, natural-English `CP UB for k/N is X\%`, `[0, X]\%` CI, Unicode en-dash, and comma-grouped `k/N`!)
    bad_cp = []
    prose_span = rf"(?:(?!(?:\b{num_tok}\s*/\s*{num_tok}\b|(?<!\d)\.\s|\n)).){{0,120}}?"
    rel_tok = r"\s*(?:(?::|is|equals|of|=)\s*)?(?:at\s+most\s+)?(?:\(\s*)?\$?\s*(?:<=|<|\\leq|\\le|~|=)?\s*\$?\s*"
    _cp_kw_pat = rf"(?:(?:CP|{_cp_dash_re})\s+(?:UB|upper\s+(?:confidence\s+)?bound|bound)|upper\s+(?:confidence\s+)?bound|UB)"
    cp_post_re = re.compile(
        rf"\b({num_tok})\s*/\s*({num_tok}){prose_span}{_cp_kw_pat}{rel_tok}(\d+(?:\.\d+)?){pct_tok}",
        flags=re.IGNORECASE,
    )
    cp_pre_re = re.compile(
        rf"\b({num_tok})\s*/\s*({num_tok})(?:(?!(?:\b{num_tok}\s*/\s*{num_tok}\b|\n)).){{0,45}}?\$?(\d+(?:\.\d+)?){pct_tok}\$?\s+(?:(?:exact|1s|one[- ]sided)\s*)*(?:(?:CP|{_cp_dash_re})\s*(?:UB|bound|upper)|upper\s+(?:confidence\s+)?bound|\bUB\b)(?!\s*(?::|is|equals|of|=|<=|<|\\leq|\\le|~)\s*\$?\d)",
        flags=re.IGNORECASE,
    )
    cp_ci_re = re.compile(
        rf"\b({num_tok})\s*/\s*({num_tok}){prose_span}(?:(?:CP|{_cp_dash_re}|exact)\s*)?(?:CI|confidence\s+interval){rel_tok}[\[\(]\s*\d+(?:\.\d+)?{pct_tok}?\s*,\s*(\d+(?:\.\d+)?)\s*(?:{pct_tok}\s*[\]\)]|[\]\)]{pct_tok})\s*\$?",
        flags=re.IGNORECASE,
    )
    ub_before_span = rf"(?:(?!(?:\b{num_tok}\s*/\s*{num_tok}\b|(?<!\d)\.\s|;|\)|\n|,\s*(?:whereas|while|but|however|and\b|on\s+))).){{0,120}}?"
    cp_ub_before_re = re.compile(
        rf"(?:(?:CP|{_cp_dash_re})\s+(?:UB|upper\s+(?:confidence\s+)?bound|bound)|upper\s+(?:confidence\s+)?bound|CP\s*(?:UB|bound)){rel_tok}(\d+(?:\.\d+)?){pct_tok}{ub_before_span}\b({num_tok})\s*/\s*({num_tok})\b",
        flags=re.IGNORECASE,
    )
    cp_kw_ratio_val_re = re.compile(
        rf"(?:(?:CP|{_cp_dash_re})\s+(?:UB|upper\s+(?:confidence\s+)?bound|bound)|upper\s+(?:confidence\s+)?bound|CP\s*(?:UB|bound))\s+(?:for|on|of|at|from)\s+(?:(?!(?:\b{num_tok}\s*/\s*{num_tok}\b|(?<!\d)\.\s|;|\n)).){{0,40}}?\b({num_tok})\s*/\s*({num_tok})\b(?:(?!(?:\b{num_tok}\s*/\s*{num_tok}\b|(?<!\d)\.\s|;|\n)).){{0,40}}?(?:is|equals|=|:|<=|<|\\leq|\\le)\s*(?:at\s+most\s+)?\$?\s*(?:<=|<|\\leq|\\le|~|=)?\s*\$?\s*(\d+(?:\.\d+)?){pct_tok}",
        flags=re.IGNORECASE,
    )
    # Mask top-level tabular blocks out of prose CP regex scanning so prose regexes NEVER bleed across `\end{tabular}`!
    prose_only_lines = text_lines
    for ts_l, te_l in reversed(_find_top_level_tabular_spans(text_lines)):
        prose_only_lines = prose_only_lines[:ts_l] + "\n\n" + prose_only_lines[te_l:]
    prose_only = re.sub(r"(?<!\n)\n(?!\n)", " ", prose_only_lines)
    prose_mono = re.sub(r"\b(e\.g|i\.e|Fig|Sec|Tab|Eq|vs|al)\.", lambda m: m.group(1).replace(".", "_") + "_", prose_only)
    prose_norm = _normalize_prose_cp(prose_mono)
    for pat in (cp_post_re, cp_pre_re, cp_ci_re, cp_kw_ratio_val_re):
        for m in pat.finditer(prose_norm):
            k_v, n_v, ub_rep = _parse_int(m.group(1)), _parse_int(m.group(2)), float(m.group(3))
            if n_v >= 2 and k_v < n_v:
                exact_ub_pct = 100.0 * exact_clopper_pearson_ub_1s(k_v, n_v, alpha=0.05)
                if ub_rep + 0.15 < exact_ub_pct:
                    bad_cp.append(f"{k_v}/{n_v} reported UB={ub_rep:.2f}% < exact 1s 95% CP UB={exact_ub_pct:.2f}%")
    for m in cp_ub_before_re.finditer(prose_norm):
        ub_rep, k_v, n_v = float(m.group(1)), _parse_int(m.group(2)), _parse_int(m.group(3))
        if n_v >= 2 and k_v < n_v:
            exact_ub_pct = 100.0 * exact_clopper_pearson_ub_1s(k_v, n_v, alpha=0.05)
            if ub_rep + 0.15 < exact_ub_pct:
                bad_cp.append(f"{k_v}/{n_v} reported UB={ub_rep:.2f}% < exact 1s 95% CP UB={exact_ub_pct:.2f}%")

    # Helper expanding `\multicolumn{k}{align}{content}` into `k` logical columns WITH span provenance `(text, span_start, span_w)`!
    def _expand_latex_cols_meta(row_s: str, repeat_content: bool = False) -> list[tuple[str, int, int]]:
        raw_cols = [c.strip() for c in re.split(r"(?<!\\)&", row_s)]
        out_cols: list[tuple[str, int, int]] = []
        for cell in raw_cols:
            col_start = len(out_cols)
            mc_m = re.search(r"\\multicolumn\s*\{\s*(\d+)\s*\}\s*\{", cell)
            if not mc_m:
                out_cols.append((cell, col_start, 1))
                continue
            span_k = max(1, int(mc_m.group(1)))
            pos = mc_m.end() - 1
            al = _grab_balanced_brace(cell, pos)
            if al is None:
                out_cols.append((cell, col_start, 1))
                continue
            p_next = al[1]
            while p_next < len(cell) and cell[p_next].isspace():
                p_next += 1
            ct = _grab_balanced_brace(cell, p_next)
            inner = ct[0].strip() if ct is not None else cell
            if repeat_content:
                for _ in range(span_k):
                    out_cols.append((inner, col_start, span_k))
            else:
                out_cols.append((inner, col_start, span_k))
                for _ in range(span_k - 1):
                    out_cols.append(("", col_start, span_k))
        return out_cols

    # Column-aware multiline LaTeX table check (`S3-R8-P0-3`, `S3-R10-P0-1`, `S3-R12-P0-3/5`)
    if cp_kw_re.search(text) or ub_table_spans:
        ci_cell_re = re.compile(rf"[\[\(]\s*\d+(?:\.\d+)?{pct_tok}?\s*,\s*(\d+(?:\.\d+)?)\s*(?:{pct_tok}\s*[\]\)]|[\]\)]{pct_tok})")
        pct_cell_re = re.compile(rf"(\d+(?:\.\d+)?){pct_tok}")
        ub_lbl_pct_re = re.compile(rf"(?:UB|bound|CP|<=|\\leq|\\le)[^%\n]*?(\d+(?:\.\d+)?){pct_tok}", flags=re.IGNORECASE)
        bare_ub_re = re.compile(r"(?:\\(?:leq|le)|<=|<|~)?\s*(?:\\(?:textbf|mathrm|emph)\{)?\s*\$?\s*(\d+(?:\.\d+)?)")
        for tbl_rows in _extract_latex_table_rows(text_lines):
            # Map column index -> (span_start, span_width) of the header cell that marked it as a UB/CI column
            ub_col_prov: dict[int, tuple[int, int]] = {}
            seen_data = False
            for row_str in tbl_rows:
                raw_check = [c.strip() for c in re.split(r"(?<!\\)&", row_str)]
                has_data_ratio = any(
                    _parse_int(rm.group(2)) >= 2 and 0 <= _parse_int(rm.group(1)) < _parse_int(rm.group(2))
                    for c in raw_check
                    for rm in re.finditer(rf"\b({num_tok})\s*/\s*({num_tok})\b", c)
                )
                has_concrete_data_ratio = any(
                    (_parse_int(rm.group(2)) >= 3 and 0 <= _parse_int(rm.group(1)) < _parse_int(rm.group(2)))
                    or (
                        _parse_int(rm.group(2)) >= 2
                        and 0 <= _parse_int(rm.group(1)) < _parse_int(rm.group(2))
                        and (bool(pct_cell_re.search(_strip_conf_level(c))) or bool(ci_cell_re.search(c)))
                    )
                    for c in raw_check
                    for rm in re.finditer(rf"\b({num_tok})\s*/\s*({num_tok})\b", c)
                )
                is_header = (not has_data_ratio) or (
                    (not has_concrete_data_ratio)
                    and (not seen_data)
                    and any(hdr_ub_re.search(c) for c in raw_check)
                    and not any(
                        re.match(r"^\s*(?:\\(?:leq|le)|<=|<|~)?\s*\$?\s*\d+(?:\.\d+)?\s*(?:\\%|%)?\s*\$?\s*$", c)
                        for c in raw_check
                    )
                )
                meta = _expand_latex_cols_meta(row_str, repeat_content=is_header)
                cols = [m_t[0] for m_t in meta]
                if is_header:
                    found_hdr = [(ci, sp_s, sp_w) for ci, (cell, sp_s, sp_w) in enumerate(meta) if hdr_ub_re.search(cell)]
                    if found_hdr:
                        if seen_data:
                            ub_col_prov.clear()
                            seen_data = False
                        # Refine any previously recorded wider `\multicolumn` super-header overlapped by finer child hits!
                        for ci, sp_s, sp_w in found_hdr:
                            if ci in ub_col_prov and ub_col_prov[ci][1] > sp_w:
                                old_s, old_w = ub_col_prov[ci]
                                for k_old in range(old_s, old_s + old_w):
                                    if ub_col_prov.get(k_old) == (old_s, old_w):
                                        del ub_col_prov[k_old]
                        for ci, sp_s, sp_w in found_hdr:
                            if ci not in ub_col_prov or sp_w <= ub_col_prov[ci][1]:
                                ub_col_prov[ci] = (sp_s, sp_w)
                    continue
                seen_data = True
                ub_cols = sorted(ub_col_prov.keys())

                # Check EVERY k/N cell in this row (k>=4 and comma-grouped `0/1,080` included whenever table has explicit UB/CI columns!)
                ratio_pat = rf"\b({num_tok})\s*/\s*({num_tok})\b" if ub_cols else rf"\b([0-3])\s*/\s*({num_tok})\b"
                ratio_cells: list[tuple[int, int, int, int]] = []
                for ci, cell in enumerate(cols):
                    for rm in re.finditer(ratio_pat, cell):
                        k_v, n_v = _parse_int(rm.group(1)), _parse_int(rm.group(2))
                        if n_v >= 2 and 0 <= k_v < n_v:
                            ratio_cells.append((ci, k_v, n_v, rm.end()))
                for idx_r, (r_col, k_v, n_v, rm_end) in enumerate(ratio_cells):
                    next_r_col = ratio_cells[idx_r + 1][0] if idx_r + 1 < len(ratio_cells) else len(cols)
                    ub_rep: float | None = None
                    # 1. Check inline CI, dedicated/multicolumn same-cell UB, OR explicit inline UB/CP label in the same cell (`S3-R12-P0-3`, `S3-R15-FA5`)
                    explicit_right = [uc for uc in ub_cols if r_col < uc < next_r_col and uc < len(cols)]
                    explicit_dedicated_right = [uc for uc in explicit_right if ub_col_prov[uc][1] == 1]
                    mc_same = ci_cell_re.search(cols[r_col])
                    raw_tail = cols[r_col][rm_end:]
                    has_inline_ub_lbl = bool(hdr_ub_re.search(raw_tail))
                    if mc_same:
                        ub_rep = float(mc_same.group(1))
                    elif (
                        (r_col in ub_col_prov) or has_inline_ub_lbl
                    ) and not explicit_dedicated_right:
                        tail_c = _normalize_prose_cp(raw_tail)
                        ml_same = ub_lbl_pct_re.search(tail_c)
                        if ml_same:
                            ub_rep = float(ml_same.group(1))
                        elif (r_col in ub_col_prov and ub_col_prov[r_col][1] == 1) or (
                            r_col in ub_col_prov and bool(pct_cell_re.search(_strip_conf_level(raw_tail)))
                        ) or has_inline_ub_lbl:
                            all_mp = list(pct_cell_re.finditer(_strip_conf_level(raw_tail)))
                            if all_mp:
                                ub_rep = float(all_mp[-1].group(1))
                    # 2. Otherwise check explicit UB/CI column strictly between r_col and next_r_col
                    if ub_rep is None:
                        explicit_cand = explicit_right
                        cand = explicit_cand
                        if not cand:
                            cand = [ci for ci in range(r_col + 1, next_r_col) if ci_cell_re.search(cols[ci]) or pct_cell_re.search(_strip_conf_level(cols[ci]))]
                            if len(cand) > 1:
                                cand = [cand[-1]]
                        if cand:
                            cell_txt = _strip_conf_level(cols[cand[0]])
                            mc = ci_cell_re.search(cell_txt)
                            if mc:
                                ub_rep = float(mc.group(1))
                            else:
                                mp = pct_cell_re.search(cell_txt)
                                if mp:
                                    ub_rep = float(mp.group(1))
                                elif explicit_cand and not re.search(rf"\b{num_tok}\s*/\s*{num_tok}\b", cell_txt):
                                    # IEEE `1s 95% UB (%)` header with bare numeric cell (e.g. `0.10` or `\le 0.10`)
                                    mb = bare_ub_re.search(cell_txt)
                                    if mb:
                                        ub_rep = float(mb.group(1))
                    if ub_rep is not None:
                        exact_ub_pct = 100.0 * exact_clopper_pearson_ub_1s(k_v, n_v, alpha=0.05)
                        if ub_rep + 0.15 < exact_ub_pct:
                            bad_cp.append(f"table col {r_col} {k_v}/{n_v} UB={ub_rep:.2f}% < exact 1s 95% CP UB={exact_ub_pct:.2f}%")
                    elif ub_cols and k_v <= 3:
                        bad_cp.append(f"table col {r_col} {k_v}/{n_v} missing Clopper-Pearson 95% UB")

    if bad_cp:
        rep.fail(gate, "Understated Clopper-Pearson 95% UB(s): " + "; ".join(bad_cp))

    # 6. Lifetime FWER check
    if re.search(r"FWER", text) and not re.search(r"anytime[- ]valid|e-process|Ville|per-connection|per-hour|lifetime\s+FWER", text, flags=re.IGNORECASE):
        rep.fail(gate, "Manuscript reports FWER without addressing connection-lifetime / anytime-valid multi-epoch FWER.")

    # 7. Anonymized artifact check
    if re.search(r"(released|available|published)\s+upon\s+acceptance", text, flags=re.IGNORECASE) and not re.search(r"anonymiz", text, flags=re.IGNORECASE):
        rep.fail(gate, "Artifact deferred 'upon acceptance' without providing an anonymized review artifact.")


def main() -> int:
    parser = argparse.ArgumentParser(description="SAPEX-NG Scientific Gate Checker (HARDENED v16)")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent, help="Path to sapex-test repo")
    parser.add_argument("--core", type=Path, default=None, help="Override core C++ or Go file path")
    parser.add_argument("--tex", type=Path, default=None, help="Optional LaTeX manuscript path to audit")
    parser.add_argument("--dev", action="store_true", help="Development mode: run G1 ledger + G3 core guards only (skip pre-freeze G2/G4)")
    args = parser.parse_args()

    rep = GateReport()
    check_gate1_ledger(args.repo, rep)
    if not args.dev:
        check_gate2_heldout(args.repo, rep)
    check_gate3_core_code(args.repo, args.core, rep)
    if not args.dev:
        check_gate4_reconciliation(args.repo, rep)
    if args.tex is not None:
        check_gate5_manuscript(args.tex, rep)

    return rep.print_summary()


if __name__ == "__main__":
    sys.exit(main())
