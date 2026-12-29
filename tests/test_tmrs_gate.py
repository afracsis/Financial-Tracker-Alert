"""감사 A2·A3 회귀 테스트 (2026-12-28): 결측이 '정상'으로 보이지 않는지.

12-28 스냅샷(감사 기준 커밋 9dec21e)의 지표 점수로 결측 사례를 만든다.
실행: python -m unittest tests/test_tmrs_gate.py
"""
import unittest

import app  # noqa: E402

# 12-28 스냅샷: key → (layer, cap, score)
SNAP = {
    "sofr_iorb": (1, 6, 0.2667), "cp_aa_spread": (1, 6, 0.8), "srf_dw": (1, 5, 0.0), "move": (1, 5, 0.039),
    "tga": (1, 3, 0.0), "sofr_term": (1, 0, 0.676), "auction": (1, 4, 0.1388), "term_premium": (1, 4, 0.0),
    "single_b_oas": (2, 6, 0.184), "ccc_oas": (2, 5, 0.72), "ai_credit": (2, 5, 0.8274), "hy_oas": (2, 4, 0.22),
    "hyg_dd20": (2, 4, 0.0), "ig_oas": (2, 3, 0.0), "lqd_daily": (2, 2, 0.0),
    "vix": (3, 4, 0.0), "vix_term": (3, 4, 0.0), "vvix": (3, 3, 0.0), "skew": (3, 0, 0.7457), "kre_spy": (3, 3, 0.9408),
}
FRED = {"cp_aa_spread", "tga", "sofr_term", "term_premium", "single_b_oas", "ccc_oas", "hy_oas", "ig_oas"}
YAHOO = {"move", "lqd_daily", "hyg_dd20", "ai_credit", "vix_term", "vvix", "skew", "kre_spy"}


def inds(drop=()):
    return {k: {"layer": l, "cap": c, "score": s, "stale": False, "name": k}
            for k, (l, c, s) in SNAP.items() if k not in drop}


class GateTest(unittest.TestCase):
    def test_full_snapshot_matches_published(self):
        sc, hold = app.tmrs_layer_scores(inds())
        self.assertEqual(hold, [])
        # v2.1 게시값 26.0 (L1 11.47) → v2.2 SOFR 괴리 cap 0: L1 = 45 × 7.150/33 = 9.75
        self.assertAlmostEqual(sc[1], 9.75, delta=0.01)
        # v2.3 SKEW cap 0 (2026-12-29): L3 = 15 × (3×0.9408)/14 = 3.02 (v2.2 4.46), 총점 24.3 → 22.9
        self.assertAlmostEqual(sc[3], 3.02, delta=0.01)
        self.assertAlmostEqual(sc[1] + sc[2] + sc[3], 22.9, delta=0.1)

    def test_skew_is_reference_only(self):
        self.assertEqual(app.TMRS_SPEC["skew"]["cap"], 0)
        self.assertEqual(app.SCORE_VERSION, "v2.3")
        # SKEW 값이 바뀌어도 레이어 점수는 같다
        a = inds(); b = inds(); b["skew"]["score"] = 0.0
        self.assertEqual(app.tmrs_layer_scores(a)[0], app.tmrs_layer_scores(b)[0])

    def test_fred_missing_is_hold_not_normal(self):
        sc, hold = app.tmrs_layer_scores(inds(FRED))
        self.assertIn(2, hold)  # L2 는 FRED 없으면 cap 11/29

    def test_all_missing_is_hold_and_none(self):
        sc, hold = app.tmrs_layer_scores({})
        self.assertEqual(sorted(hold), [1, 2, 3])
        self.assertTrue(all(v is None for v in sc.values()))

    def test_yahoo_missing_is_hold(self):
        _, hold = app.tmrs_layer_scores(inds(YAHOO))
        self.assertIn(3, hold)

    def test_srf_only_missing_still_judged(self):
        _, hold = app.tmrs_layer_scores(inds({"srf_dw"}))
        self.assertEqual(hold, [])  # L1 cap 28/33 = 85%


class InverseTurkeyTest(unittest.TestCase):
    def test_no_gap_no_stage(self):
        # 12-17 사례: 아래 ≈ 표면인데 '경계' 로 기록됐던 것
        it = app.inverse_turkey_v2(0.31, 0.33, 0.45, {})
        self.assertEqual(it["gauge"], 0.0)
        self.assertEqual(it["stage"], "none")

    def test_gauge_zero_always_none(self):
        for under, surface in [(0.45, 0.20), (0.35, 0.30), (0.25, 0.10)]:
            it = app.inverse_turkey_v2(under, under + 0.01, 0.9, {})
            self.assertEqual(it["stage"], "none")

    def test_stages_with_gap(self):
        self.assertEqual(app.inverse_turkey_v2(0.25, 0.10, 0.4, {})["stage"], "observe")
        self.assertEqual(app.inverse_turkey_v2(0.32, 0.20, 0.4, {})["stage"], "alert")
        self.assertEqual(app.inverse_turkey_v2(0.45, 0.20, 0.4, {})["stage"], "detect")


if __name__ == "__main__":
    unittest.main()
