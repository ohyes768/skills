"""Pre-push verification for bond-market-macro-impact-skill.

Three gates, all must pass before a real push:
  1. structure   - validate_report + validate_title (SKILL pitfall #14)
  2. numbers     - recompute every derived figure from evidence.json (#20)
  3. semantics   - direction words for negative-valued spreads (#28)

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


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def series(evidence, key):
    return {o["normalized_date"]: o["value"] for o in evidence["daily"][key]["observations"]}


def monthly(evidence, key):
    return {o["normalized_date"][:7]: o["value"] for o in evidence["monthly"][key]["observations"]}


def main() -> int:
    outdir = Path(sys.argv[1])
    title = sys.argv[2]
    evidence = json.load(open(outdir / "evidence.json"))
    raw = json.load(open(outdir / "raw_snapshots.json"))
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
    chk("date matches 分析时点", bool(re.search(r"分析时点[：:]\s*(\d{4}-\d{2}-\d{2})", content)
                                    and re.match(r"^(\d{4}-\d{2}-\d{2})", title)
                                    and re.match(r"^(\d{4}-\d{2}-\d{2})", title).group(1)
                                    == re.search(r"分析时点[：:]\s*(\d{4}-\d{2}-\d{2})", content).group(1)))
    sec = pub.extract_section(content, "核心判断")
    for seg in title.split("｜")[1:]:
        chk(f"title segment {seg!r} appears in 核心判断", seg in sec)
    # the curve direction word must be stated in 核心判断 too (validate_title only
    # checks part[1]; a curve word missing here would slip through)
    chk("核心判断 states the curve direction word",
        any(w in sec for w in ["曲线趋陡", "曲线趋平", "无明显方向", "趋陡", "趋平"]),
        "")
    for bad in ["信用债", "⭐", "概率最高", "配置评级", "配置建议"]:
        chk(f"forbidden content absent: {bad}", bad not in plain)
    chk("no numeric yield target range", not re.findall(r"\d\.\d{2}%\s*[-–~]\s*\d\.\d{2}%", plain))

    # ---------- gate 2: numbers ----------
    print("== gate 2: numbers ==")
    def bp(a, b):
        return round((a - b) * 100, 2)

    dr1, dr7 = series(evidence, "liquidity.dr001"), series(evidence, "liquidity.dr007")
    y10, sp = series(evidence, "liquidity.cn_10y"), series(evidence, "liquidity.cn_10y_2y")
    dates = sorted(y10)
    y2 = {d: round(y10[d] - sp[d], 8) for d in dates}
    layer = {d: bp(dr7[d], dr1[d]) for d in dates}

    first, last = dates[0], dates[-1]
    prev = dates[-2]
    print(f"  series: {dates}")

    # every computed figure below must appear verbatim in the report
    derived = {
        "DR007 recent bp": bp(dr7[last], dr7[prev]),
        "DR001 recent bp": bp(dr1[last], dr1[prev]),
        "DR007 window bp": bp(dr7[last], dr7[first]),
        "DR001 window bp": bp(dr1[last], dr1[first]),
        "layer last bp": layer[last],
        "10Y recent bp": bp(y10[last], y10[prev]),
        "10Y window bp": bp(y10[last], y10[first]),
        "2Y derived recent bp": bp(y2[last], y2[prev]),
        "2Y derived window bp": bp(y2[last], y2[first]),
        "slope recent bp": bp(sp[last], sp[prev]),
        "slope window bp": bp(sp[last], sp[first]),
    }
    for label, val in derived.items():
        # The magnitude must appear as a bp token with the exact value.
        # Use a regex so "5.03" cannot be satisfied by an unrelated number.
        mag = abs(val)
        pats = [rf"(?<![\d.]){val:.2f}bp", rf"(?<![\d.]){val:+.2f}bp"]
        if abs(val - round(val, 1)) < 1e-9:
            pats += [rf"(?<![\d.]){val:.1f}bp", rf"(?<![\d.]){val:+.1f}bp"]
        pats += [rf"(?<![\d.])\+?{mag:.2f}bp"]
        if abs(val - round(val, 1)) < 1e-9:
            pats += [rf"(?<![\d.])\+?{mag:.1f}bp"]
        chk(f"{label} = {val} present as bp token",
            any(re.search(p, plain) for p in pats),
            f"(tried {pats[:3]})")
        # a sign-flipped variant of the same magnitude must NOT appear
        if val < 0:
            flipped_pats = [rf"(?<![\d.])\+{mag:.2f}bp"]
            if abs(val - round(val, 1)) < 1e-9:
                flipped_pats += [rf"(?<![\d.])\+{mag:.1f}bp"]
            chk(f"{label} sign not flipped", not any(re.search(p, plain) for p in flipped_pats))

    # levels of the key series (not just changes) must appear
    levels = {
        "cn_10y level": f"{y10[last]:.4f}%",
        "2Y derived level": f"{y2[last]:.4f}%",
        "slope level": f"{sp[last]:.4f}",
        "DR007 level": f"{dr7[last]:.4f}%",
        "DR001 level": f"{dr1[last]:.4f}%",
    }
    for label, token in levels.items():
        chk(f"{label} = {token} present in report", token in plain)

    # derived 2Y must equal 10Y - spread, and the report must carry the level
    chk("2Y derived = 10Y - spread",
        abs(y2[last] - (y10[last] - sp[last])) < 1e-9)

    chk("2Y derived is a series extremum", min(y2.values()) == y2[last] or max(y2.values()) == y2[last])
    chk("DR007 is a series extremum", min(dr7.values()) == dr7[last] or max(dr7.values()) == dr7[last])
    chk("DR001 is a series extremum", min(dr1.values()) == dr1[last] or max(dr1.values()) == dr1[last])
    chk("10Y is a series extremum", min(y10.values()) == y10[last] or max(y10.values()) == y10[last])

    # monthly values quoted must match evidence
    mons = {
        "pmi": monthly(evidence, "entity_economy.pmi_manufacturing"),
        "m1": monthly(evidence, "money_supply.m1_yoy"),
        "m2": monthly(evidence, "money_supply.m2_yoy"),
        "cpi": monthly(evidence, "inflation.cpi_yoy"),
        "ppi": monthly(evidence, "inflation.ppi_yoy"),
    }
    for name, vals in mons.items():
        latest = list(vals)[0]
        chk(f"{name} latest {latest} = {vals[latest]} in report", str(vals[latest]) in plain)

    # backfill detection: latest month identical to previous month
    for key in ["entity_economy.industrial_yoy", "entity_economy.fai_yoy",
                "entity_economy.retail_yoy"]:
        vals = monthly(evidence, key)
        keys = list(vals)
        same = len(keys) >= 2 and vals[keys[0]] == vals[keys[1]]
        if same:
            chk(f"backfill disclosed for {key.split('.')[-1]} ({vals[keys[0]]})",
                "回填" in plain)

    # ---------- gate 3: semantics for negative-valued spreads ----------
    # Only direction words the report ACTUALLY states are checked. For each stated
    # (verb, magnitude) pair we find the matching computed segment and require the
    # verb to agree. Magnitudes that match no segment (e.g. they refer to another
    # metric or to a prior-period correction) are reported but not failed.
    print("== gate 3: spread direction semantics ==")
    for key, name in [("external_pressure.cn_us_10y_spread", "cn_us_10y_spread"),
                      ("external_pressure.ted_spread", "ted_spread")]:
        s = series(evidence, key)
        if not s:
            continue
        ds = sorted(s)
        computed = []
        for a, b in zip(ds, ds[1:]):
            w = round((abs(s[b]) - abs(s[a])) * 100, 2)
            computed.append((f"{a}->{b}", "走阔" if w > 0 else "收窄", abs(w)))
        computed.append((f"{ds[0]}->{ds[-1]}(window)", "走阔"
                        if abs(s[ds[-1]]) > abs(s[ds[0]]) else "收窄",
                        abs(round((abs(s[ds[-1]]) - abs(s[ds[0]])) * 100, 2))))
        # every stated direction word in the report
        stated = [(m.group(1), float(m.group(2)))
                  for m in re.finditer(r"(走阔|收窄)\s*([\d.]+)bp", plain)]
        matched = 0
        for verb, mag in stated:
            cands = [c for c in computed if abs(c[2] - mag) < 0.011]
            if not cands:
                continue
            matched += 1
            expect = cands[0][1]
            chk(f"{name} stated '{verb} {mag:.2f}bp' matches computed {expect} "
                f"({cands[0][0]})", verb == expect)
        print(f"  {name}: {matched}/{len(stated)} stated direction words matched to a computed segment")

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
