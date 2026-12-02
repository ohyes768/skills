"""Negative test for scripts/verify_report.py.

The verifier is only useful if it actually fails on defective reports. This
mutates a known-good report.md in several ways and asserts each mutation is
caught. Run it after changing verify_report.py.

Usage:
    python3 test_verify_report.py <output-dir> "<full title>"
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
VERIFY = SKILL / "scripts/verify_report.py"


def run(dirpath: Path, title: str):
    r = subprocess.run([sys.executable, str(VERIFY), str(dirpath), title],
                       capture_output=True, text=True)
    return r.returncode, r.stdout


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: test_verify_report.py <output-dir> \"<full title>\"")
        return 2
    src = Path(sys.argv[1])
    title = sys.argv[2]
    original = (src / "report.md").read_text(encoding="utf-8")

    cases: list[tuple[str, str, bool]] = [
        ("inverted 走阔/收窄",
         original.replace("11-16→11-23 收窄 15.76bp", "11-16→11-23 走阔 15.76bp", 1), True),
        ("wrong 10Y window bp",
         original.replace("5.03bp", "7.77bp"), True),
        ("sign-flipped 2Y window bp",
         original.replace("-3.46bp", "+3.46bp"), True),
        ("wrong 10Y level",
         original.replace("1.5840%", "1.5940%"), True),
        ("overall direction word removed",
         original.replace("中性分化", "偏支持债券价格"), True),
        ("required section 复盘 removed",
         re.sub(r"复盘", "回顾", original), True),
        ("forbidden content 信用债 introduced",
         original.replace("**免责声明**", "## 信用债说明\n信用债优于利率债。\n\n**免责声明**", 1), True),
        ("clean report", original, False),
    ]

    failures = []
    for name, mutated, expect_fail in cases:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "case"
            shutil.copytree(src, work)
            (work / "report.md").write_text(mutated, encoding="utf-8")
            rc, out = run(work, title)
            detected = rc != 0
            ok = detected == expect_fail
            print(f"{'OK  ' if ok else 'FAIL'} {name}: "
                  f"{'detected' if detected else 'not detected'} (rc={rc})")
            if not ok:
                failures.append(name)
                for line in out.splitlines():
                    if "FAIL" in line:
                        print("      ", line.strip())

    print()
    if failures:
        print(f"RESULT: {len(failures)} FAILURES: {failures}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
