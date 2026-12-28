"""감사 PR 6 (C1·C2·C4·C9) 회귀 테스트. 네트워크 없이 실행."""
import os
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fragility  # noqa: E402
import liquidity  # noqa: E402


def _weekly(start, n, val):
    return [(start + timedelta(days=7 * i), val) for i in range(n)]


class LiquidityTest(unittest.TestCase):
    def _build(self, rrp, wdtgal=True):
        wed = date(2026, 9, 2)
        S = {"WALCL": _weekly(wed, 12, 6_600_000.0), "WTREGEN": _weekly(wed, 12, 900_000.0),
             "WDTGAL": _weekly(wed, 12, 850_000.0) if wdtgal else [], "RRPONTSYD": rrp}
        get = lambda sid, st: S.get(sid, [])  # noqa: E731
        return liquidity.build_liquidity(get, lambda *a: [], lambda *a, **k: None, today=date(2026, 11, 30))

    def test_rrp_missing_is_not_zero(self):
        d = self._build(rrp=[])
        self.assertEqual(d["weekly"], [])  # RRP 가 없으면 그 주를 빼고 0(완충 소진)으로 채우지 않는다

    def test_tga_uses_wednesday_level(self):
        rrp = [(date(2026, 9, 2) + timedelta(days=i), 5.0) for i in range(90)]
        d = self._build(rrp)
        w = d["weekly"][-1]
        self.assertAlmostEqual(w["net"], 6.6 - 0.85 - 0.005, places=3)  # 조$, WDTGAL 850B 사용


class StaleTest(unittest.TestCase):
    def test_per_source_limits(self):
        self.assertEqual(fragility.stale_limit("bank_lev", "W"), 21)
        self.assertEqual(fragility.stale_limit("price_rent", "M"), 130)
        self.assertEqual(fragility.stale_limit("margin_gdp", "M"), 100)


class AiCreditTest(unittest.TestCase):
    def test_no_inputs_is_none(self):
        import app
        self.assertIsNone(app._ai_credit_score(None, None, 0.5))
        self.assertGreater(app._ai_credit_score(5.0, None, 0.5), 0.9)


if __name__ == "__main__":
    unittest.main()
