import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    'verify_report', Path(__file__).parents[1] / 'scripts/verify_report.py')
verify_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_report)

TITLE = '2026-11-30 利率债展望｜中性分化｜无明显方向'

FILLER = (
    '本节为占位说明，用于满足报告最小长度要求，内容均来自本期快照的可核验数据，'
    '不含任何未经来源确认的推断。资金面、增长、通胀三张卡片的最新期次与发布日已在'
    '正文开头逐项列明，缺失项按上期沿用并标注疑似回填，不把旧值冒充当期值。'
) * 20

REPORT = f"""# 利率债展望

**分析时点：2026-11-30｜未来四周窗口：2026-11-30 至 2026-12-28**

## 核心判断

整体：**中性分化**。短端中性，长端中性，曲线：**无明显方向**。
中债 10Y 1.5840%，较上期上行 1.10bp；北向 7 日均值 2626.92 亿。
中美利差走阔 3.00bp。

## 驱动

资金面平稳，增长与通胀证据有限，不构成单边定价依据。

## 未来四周情景

基准情形为震荡，来源见 https://example.com/macro/snapshot 。

## 观察清单

关注 10Y 收益率与资金利率的后续变化。

## 复盘

较上期维持中性分化判断。

{FILLER}
"""

EVIDENCE = {
    "daily": {
        "liquidity.cn_10y": {"observations": [
            {"normalized_date": "2026-11-30", "value": 1.584, "unit": "%"},
            {"normalized_date": "2026-11-23", "value": 1.573, "unit": "%"},
        ]},
        "external_pressure.north_7d_avg_yi": {"observations": [
            {"normalized_date": "2026-11-30", "value": 2626.92, "unit": "亿"},
            {"normalized_date": "2026-11-02", "value": 2000.0, "unit": "亿"},
        ]},
        "external_pressure.cn_us_10y_spread": {"observations": [
            {"normalized_date": "2026-11-30", "value": -0.35},
            {"normalized_date": "2026-11-23", "value": -0.32},
        ]},
    },
    "monthly": {},
}


def _write_fixture(tmp: Path, claims):
    (tmp / "evidence.json").write_text(json.dumps(EVIDENCE, ensure_ascii=False), encoding="utf-8")
    (tmp / "report.md").write_text(REPORT, encoding="utf-8")
    if claims is not None:
        (tmp / "claims.json").write_text(json.dumps(claims, ensure_ascii=False), encoding="utf-8")


class PresentTests(unittest.TestCase):
    """数字渲染的匹配口径：空格、单位省略、精度、符号。"""

    def test_unit_may_be_separated_by_whitespace(self):
        ok, why = verify_report.present("北向 7 日均值 2626.92 亿", 2626.92, 2, "亿", signed=False)
        self.assertTrue(ok, why)

    def test_unit_may_be_omitted(self):
        ok, why = verify_report.present("制造业 PMI 49.3", 49.3, 4, "%", signed=False)
        self.assertTrue(ok, why)

    def test_longer_number_does_not_satisfy_a_shorter_claim(self):
        ok, _ = verify_report.present("最近一段 +0.11", 0.1, 2, "", signed=True)
        self.assertFalse(ok)

    def test_value_is_matched_at_its_own_precision(self):
        ok, why = verify_report.present("美元指数 104.4438", 104.4438, 2, "", signed=False)
        self.assertTrue(ok, why)

    def test_unsigned_magnitude_is_accepted_for_a_signed_change(self):
        ok, why = verify_report.present("中美利差收窄 3.00bp", -3.0, 2, "bp", signed=True)
        self.assertTrue(ok, why)

    def test_opposite_sign_only_is_rejected(self):
        ok, why = verify_report.present("中美利差 +3.00bp", -3.0, 2, "bp", signed=True)
        self.assertFalse(ok)
        self.assertIn("sign flipped", why)


class MainTests(unittest.TestCase):
    """端到端：claims 驱动的数值闸门。"""

    def _run(self, claims):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write_fixture(tmp, claims)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = _main(str(tmp), TITLE)
            return code, buf.getvalue()

    def test_missing_claims_json_fails(self):
        code, out = self._run(None)
        self.assertEqual(code, 1)
        self.assertIn("claims.json missing", out)

    def test_matching_claims_pass(self):
        claims = [
            {"key": "liquidity.cn_10y", "date": "2026-11-30", "kind": "level"},
            {"key": "liquidity.cn_10y", "from": "2026-11-23", "to": "2026-11-30", "kind": "bp"},
            {"key": "external_pressure.north_7d_avg_yi", "date": "2026-11-30", "kind": "level"},
            {"key": "external_pressure.cn_us_10y_spread", "from": "2026-11-23",
             "to": "2026-11-30", "kind": "direction"},
        ]
        code, out = self._run(claims)
        self.assertEqual(code, 0, out)
        self.assertIn("ALL PASS", out)

    def test_figure_declared_but_absent_from_report_fails(self):
        claims = [
            {"key": "liquidity.cn_10y", "date": "2026-11-30", "kind": "level"},
            {"key": "external_pressure.north_7d_avg_yi", "date": "2026-11-02", "kind": "level"},
        ]
        code, out = self._run(claims)
        self.assertEqual(code, 1)
        self.assertIn("absent", out)


def _main(outdir, title):
    import sys
    old = sys.argv
    sys.argv = ["verify_report.py", outdir, title]
    try:
        return verify_report.main()
    finally:
        sys.argv = old


if __name__ == '__main__':
    unittest.main()
