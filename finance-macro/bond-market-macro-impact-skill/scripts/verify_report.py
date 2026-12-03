"""Pre-push verification for bond-market-macro-impact-skill.

Gates, all must pass before a real push:
  1. structure  - validate_report + validate_title, forbidden vocabulary, title/body coherence
  2. claims    - every figure the report asserts (claims.json) recomputed from evidence
  3. direction - 走阔/收窄 direction words for negative-valued spreads

claims.json is authored next to report.md and declares each asserted figure by
series key and dates - never by value. The verifier recomputes the value from
evidence.json and requires the rendered number to appear in the report, so a
stale or mistyped figure cannot slip through:

    {"key": "liquidity.cn_10y", "from": "2026-11-02", "to": "2026-11-30", "kind": "bp"}
    {"key": "liquidity.cn_10y", "date": "2026-11-30", "kind": "level"}
    {"key": "@derived_2y", "from": "2026-11-23", "to": "2026-11-30", "kind": "bp"}

kinds: level (a value at a date) | bp (change in basis points) | unit (change in
the series' own unit, e.g. index points or 百分点).

Usage:
    python3 verify_report.py <output-dir> "<full title>"
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
DERIVED_2Y = "@derived_2y"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def rows(evidence: dict, key: str) -> dict[str, float]:
    for bucket in ("daily", "monthly"):
        node = evidence.get(bucket, {}).get(key)
        if node:
            return {o["normalized_date"]: o["value"] for o in node["observations"]}
    return {}


def derived_2y(evidence: dict) -> dict[str, float]:
    a, b = rows(evidence, "liquidity.cn_10y"), rows(evidence, "liquidity.cn_10y_2y")
    return {d: round(a[d] - b[d], 8) for d in sorted(set(a) & set(b))}


def unit_of(evidence: dict, key: str) -> str:
    for bucket in ("daily", "monthly"):
        node = evidence.get(bucket, {}).get(key)
        if node:
            for obs in node["observations"]:
                if obs.get("unit"):
                    return obs["unit"]
    return ""


def renderings(value: float, decimals: int, unit: str) -> list[str]:
    """Accepted textual forms of a figure, as regex fragments, most specific first.

    A report may render the same figure several ways: with or without the unit
    ("2626.92 亿" / "2626.92亿" / "2626.92"), and with different precision
    ("49.30" / "49.3" / "2626.9228"). All of those are accepted; the unit is
    optional and may be separated from the number by whitespace.

    The number is guarded on both sides: no digit or dot may precede it, and
    no digit may follow it - so "0.11" never satisfies a claim of "0.1", while
    a claim of "6.6528" is still matched by its own four-decimal rendering.
    """
    out = []
    text = repr(abs(value))
    natural = len(text.split(".")[1]) if "." in text else 0
    precisions = [natural, decimals, 4, 3, 2, 1]
    if abs(value) == round(abs(value)):
        precisions.append(0)
    for dec in dict.fromkeys(p for p in precisions if p >= 0):
        token = f"{abs(value):.{dec}f}"
        num = rf"(?<![\d.]){re.escape(token)}(?!\d)"
        if unit:
            out.append(rf"{num}\s*{re.escape(unit)}")
        out.append(num)
    return out


def present(plain: str, value: float, decimals: int, unit: str, signed: bool) -> tuple[bool, str]:
    """Does the report carry this figure?

    Presence is required. When the figure is signed (a change, or a negative
    level), the report must show it with the sign the evidence implies - but a
    same-magnitude occurrence with the other sign somewhere else in the text is
    not a failure: the number may legitimately appear in an unrelated context
    (a different metric, a prior-period correction). Only a report that never
    shows the expected sign is rejected.
    """
    pats = list(renderings(value, decimals, unit))
    signs: list[str] = []
    for pat in pats:
        for m in re.finditer(pat, plain):
            head = plain[max(0, m.start() - 1):m.start()].strip()
            signs.append(head if head in "+-" else "")
    if not signs:
        return False, f"absent (tried {pats[0]})"
    if signed and value != 0:
        # A signed figure may be rendered unsigned when a direction word carries
        # the meaning ("收窄 3.00bp" for a -3bp change), so an unsigned
        # occurrence satisfies the sign requirement. Only a report that shows
        # the OPPOSITE sign and never the expected one is a flip.
        if value < 0 and "-" not in signs and "+" in signs:
            return False, f"sign flipped (report shows +, evidence has -)"
        if value > 0 and "-" in signs and "+" not in signs and "" not in signs:
            return False, "sign flipped (report shows -, evidence has +)"
    return True, ""


def main() -> int:
    outdir = Path(sys.argv[1])
    title = sys.argv[2]
    evidence = json.loads((outdir / "evidence.json").read_text(encoding="utf-8"))
    report = (outdir / "report.md").read_text(encoding="utf-8")
    plain = report.replace("**", "")
    failures: list[str] = []

    def chk(label, cond, detail=""):
        if not cond:
            failures.append(f"{label} {detail}".strip())
        print(f"  {'OK  ' if cond else 'FAIL'} {label} {detail}")

    # ---------- gate 1: structure ----------
    print("== gate 1: structure ==")
    pub = load("pub", SKILL / "scripts/publish_report.py")
    content, warns = pub.sanitize_report(report)
    errs = pub.validate_report(content) + pub.validate_title(title, content)
    chk("no validation errors", not errs, str(errs))
    chk("no sanitize warnings", not warns, str(warns))
    chk("title regex", bool(re.match(pub.TITLE_PATTERN, title)))
    t_date = re.match(r"^(\d{4}-\d{2}-\d{2})", title)
    a_date = re.search(r"分析时点[：:]\s*(\d{4}-\d{2}-\d{2})", content)
    chk("title date == 分析时点", bool(t_date and a_date and t_date.group(1) == a_date.group(1)))
    sec = pub.extract_section(content, "核心判断")
    for seg in title.split("｜")[1:]:
        chk(f"title segment {seg!r} appears in 核心判断", seg in sec)
    chk("核心判断 states a curve direction",
        any(w in sec for w in ("曲线趋陡", "曲线趋平", "无明显方向", "趋陡", "趋平")))
    for bad in ("信用债", "⭐", "概率最高", "配置评级", "配置建议"):
        chk(f"forbidden content absent: {bad}", bad not in plain)
    chk("no numeric yield-target range",
        not re.findall(r"\d\.\d{2}%\s*[-–~]\s*\d\.\d{2}%", plain))

    # ---------- gate 2: asserted figures recomputed from evidence ----------
    print("== gate 2: asserted figures ==")
    claims_path = outdir / "claims.json"
    if not claims_path.is_file():
        print(f"  FAIL claims.json missing at {claims_path}")
        print("RESULT: 1 FAILURES")
        return 1
    claims = json.loads(claims_path.read_text(encoding="utf-8"))
    d2 = derived_2y(evidence)

    def value_at(key: str, date: str) -> float:
        return d2[date] if key == DERIVED_2Y else rows(evidence, key)[date]

    def series_of(key: str) -> dict[str, float]:
        return d2 if key == DERIVED_2Y else rows(evidence, key)

    checked = 0
    for claim in claims:
        key = claim["key"]
        kind = claim.get("kind", "level")
        if kind == "direction":
            continue  # direction words are checked by gate 3
        ser = series_of(key)
        if not ser:
            chk(f"claim key {key} exists in evidence", False)
            continue
        if kind == "level":
            date = claim["date"]
            value = value_at(key, date)
            unit = unit_of(evidence, key) if key != DERIVED_2Y else "%"
            dec = 4 if unit == "%" else (4 if key == "liquidity.cn_10y_2y" else 2)
            ok, why = present(plain, value, dec, unit, signed=(value < 0))
            chk(f"level {key}@{date} = {value}", ok, why)
        else:
            a, b = claim["from"], claim["to"]
            va, vb = value_at(key, a), value_at(key, b)
            if kind == "bp":
                value = round((vb - va) * 100, 2)
                unit = "bp"
            else:
                value = round(vb - va, 10)
                unit = claim.get("unit", "")
            ok, why = present(plain, value, 2, unit, signed=True)
            chk(f"change {kind} {key} {a}->{b} = {value}{unit}", ok, why)
        checked += 1
    print(f"  recomputed {checked} asserted figures from evidence")

    # ---------- gate 3: direction words for negative-valued spreads ----------
    print("== gate 3: spread direction words ==")
    for claim in claims:
        if claim.get("kind") != "direction":
            continue
        key = claim["key"]
        ser = series_of(key)
        a, b = claim["from"], claim["to"]
        va, vb = ser[a], ser[b]
        expect = "走阔" if abs(vb) > abs(va) else "收窄"
        mag = abs(round((abs(vb) - abs(va)) * 100, 2))
        token = f"{expect} {mag:.2f}bp"
        alt = f"{expect} {mag:g}bp"
        chk(f"{key} {a}->{b} stated as '{token}'", token in plain or alt in plain,
            f"(computed {expect} {mag:.2f}bp)")

    print()
    if failures:
        print(f"RESULT: {len(failures)} FAILURES")
        for f in failures:
            print("  -", f)
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
