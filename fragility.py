"""Fragility 축 (TMRS v2 PR 6, 2026-12-08 합의).

월·분기 단위로 쌓이는 취약성. TMRS 합계에는 더하지 않고 Inverse Turkey 승수와
Fragility Regime Map 에 쓴다.

지표 점수 s(0~1) = ½ 수준 + ½ 속도
  수준: 과거 30년(가용 이력) 백분위. 50%ile → 0, 95%ile → 1
  속도: 전년 대비 변화가 지난 10년 평균에서 몇 σ 벗어났나. 0σ → 0, 2σ → 1
  밸류(Buffett·CAPE)는 수준만 쓴다 (2026-12-10).
  금액 시리즈(리볼빙·오토론 잔고)는 수준 백분위가 늘 최고라 의미가 없어 속도만 쓴다.
  비율 시리즈(연체율 등)의 전년 대비는 %p 차이, 금액은 % 변화.
  신용/GDP 갭은 바젤 기준 그대로: +2%p → 0, +10%p → 1.
묶음 점수 = 지표 s 평균. F = Σ 묶음 가중 × 묶음 점수 ÷ Σ (유효 묶음 가중).
"""
from __future__ import annotations

import math
import statistics
from datetime import date, datetime, timedelta

# 2026-12-10 재편: 레버리지 → 시장·금융 레버리지(25), 부채 잔고 30 → 25, BIS 갭 삭제.
# "참고" 묶음은 F 에 넣지 않는 cap 0 카드 (Z.1 ABS 발행체 부채).
GROUP_WEIGHTS = {"밸류": 30, "시장·금융 레버리지": 25, "부채 잔고": 25, "가계신용": 20}
LEV = "시장·금융 레버리지"

# key → 정의. src: ("fred", id) | ("ratio", num_id, den_id, scale) | ("table", table, col) | ("gap", id)
#             | ("splice", table, col, num_id, den_id, scale): 장기 비율 이력 + 최근 테이블 값
FRAG_SPEC: dict = {
    # 밸류는 수준만 본다 (2026-12-10): 버블은 수준의 문제 — 고점에서 머무는 상태를 속도 0 으로 깎지 않는다.
    # Buffett 은 일별(W5000/GDP, 2015~) 앞에 Fed Z.1 비금융기업 주식 시가총액/GDP(1945~)를 배율 맞춰 잇는다.
    "buffett":          {"name": "Buffett Indicator",       "group": "밸류",     "src": ("splice", "valuation_buffett", "buffett_pct", "NCBEILQ027S", "GDP", 0.1), "unit": "%",  "dir": 1,  "mode": "level", "chg": "pct", "freq": "M"},
    "cape":             {"name": "Shiller CAPE",            "group": "밸류",     "src": ("table", "valuation_cape", "cape_ratio"),     "unit": "",   "dir": 1,  "mode": "level", "chg": "pct", "freq": "M"},
    "margin_gdp":       {"name": "Margin Debt / GDP",       "group": LEV, "src": ("table", "leverage_margin_debt", "margin_gdp_pct"), "unit": "%", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "M"},
    "net_credit_ratio": {"name": "Net Credit Ratio",        "group": LEV, "src": ("table", "leverage_margin_debt", "net_credit_ratio"), "unit": "", "dir": -1, "mode": "level+speed", "chg": "pp", "freq": "M"},
    "fed_debt_gdp":     {"name": "연방부채 / GDP",           "group": "부채 잔고", "src": ("fred", "GFDEGDQ188S"),                    "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "fed_interest_rev": {"name": "연방 이자비용 / 세수",      "group": "부채 잔고", "src": ("ratio", "A091RC1Q027SBEA", "W006RC1Q027SBEA", 100.0), "unit": "%", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "corp_debt_gdp":    {"name": "비금융기업 부채 / GDP",     "group": "부채 잔고", "src": ("ratio", "BCNSDODNS", "GDP", 100.0),       "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "tdsp":             {"name": "가계 원리금상환비율 (DSR)",  "group": "부채 잔고", "src": ("fred", "TDSP"),                          "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "hh_debt_gdp":      {"name": "가계부채 / GDP",             "group": "부채 잔고", "src": ("ratio", "CMDEBT", "GDP", 100.0),          "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    # 밸류 추가 (수준만): 초과 CAPE 수익률(낮을수록 고평가), 가계 금융자산 중 직접 보유 주식 비중
    "ecy":              {"name": "초과 CAPE 수익률 (1/CAPE − 10Y 실질)", "group": "밸류", "src": ("ecy", "valuation_cape", "cape_ratio", "DFII10"), "unit": "%p", "dir": -1, "mode": "level", "chg": "pp", "freq": "M"},
    "hh_equity":        {"name": "가계 금융자산 중 주식 비중", "group": "밸류",   "src": ("ratio", "HNOCEAQ027S", "TFAABSHNO", 100.0), "unit": "%", "dir": 1, "mode": "level", "chg": "pp", "freq": "Q"},
    # 금융 레버리지 — 위험가중치 없는 총자산 ÷ 자기자본 (규제 SLR 은 쓰지 않음)
    "bank_lev":         {"name": "은행 레버리지 (총자산÷자본, H.8)", "group": LEV, "src": ("ratio", "TLAACBW027SBOG", "RALACBW027SBOG", 1.0), "unit": "배", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "W"},
    "dealer_lev":       {"name": "증권 딜러 레버리지 (Z.1)",  "group": LEV,  "src": ("lev", "BOGZ1FL664090005Q", "BOGZ1FL664190005Q"), "unit": "배", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "hf_lev":           {"name": "헤지펀드 레버리지 (GAV÷NAV, OFR)", "group": LEV, "src": ("ratio", "OFR:FPF-ALLQHF_GAV_SUM", "OFR:FPF-ALLQHF_NAV_SUM", 1.0), "unit": "배", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "nfci_lev":         {"name": "NFCI 레버리지 하위지수",     "group": LEV,  "src": ("fred", "NFCILEVERAGE"),                    "unit": "",   "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "W"},
    # 참고 카드 (F 미반영) — 몇 주 운영 뒤 점수 연결 여부 결정
    "abs_liab":         {"name": "ABS 발행체 부채 잔고 (Z.1)", "group": "참고",   "src": ("fred", "BOGZ1FL674190005Q"), "unit": "$B", "div": 1000.0, "dir": 1, "mode": "level+speed", "chg": "pct", "freq": "Q"},
    "cre_delinq":       {"name": "상업용 부동산 대출 연체율 (은행)", "group": "참고", "src": ("fred", "DRCRELEXFACBS"), "unit": "%", "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    # BOGZ1FL155035015Q = Z.1 B.101 가계 부동산 시가 (FL prefix = level in Z.1 convention)
    "home_equity_share":{"name": "주택 자기자본 비율 (Equity÷시가)", "group": "참고", "src": ("ratio", "OEHRENWBSHNO", "BOGZ1FL155035015Q", 100.0), "unit": "%", "dir": -1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "price_rent":       {"name": "주택가격 / 임대료 (Case-Shiller ÷ CPI Shelter)", "group": "참고", "src": ("ratio", "CSUSHPISA", "CUSR0000SEHA", 1.0), "unit": "배", "dir": 1,  "mode": "level",       "chg": "pct", "freq": "M"},
    # 뉴욕 연은 HHDC 90일+ 연체 잔액 비중 (참고, F 미반영 — TW님 12-29). 은행 보유분만 보는 위 연체율과 달리
    # 전 금융기관 대출(Equifax 표본). 분기, 공표 약 5~6주 뒤. 2003~.
    "nyfed_auto_90":    {"name": "오토론 90일+ 연체 비중 (뉴욕 연은)", "group": "참고", "src": ("fred", "NYFED:auto"),     "unit": "%", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "nyfed_card_90":    {"name": "카드 90일+ 연체 비중 (뉴욕 연은)",   "group": "참고", "src": ("fred", "NYFED:card"),     "unit": "%", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "nyfed_student_90": {"name": "학자금 90일+ 연체 비중 (뉴욕 연은)", "group": "참고", "src": ("fred", "NYFED:student"),  "unit": "%", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q",
                         "memo": "2020 2분기~2025 1분기는 상환 유예로 연체가 거의 보고되지 않아 값이 인위적으로 낮음 — 백분위·속도 해석 주의"},
    "nyfed_mortgage_90":{"name": "모기지 90일+ 연체 비중 (뉴욕 연은)", "group": "참고", "src": ("fred", "NYFED:mortgage"), "unit": "%", "dir": 1, "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "card_delinq":      {"name": "카드 연체율",               "group": "가계신용", "src": ("fred", "DRCCLACBS"),                      "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "card_chargeoff":   {"name": "카드 상각률",               "group": "가계신용", "src": ("fred", "CORCCACBS"),                      "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "mortgage_delinq":  {"name": "모기지 연체율 (은행, 단독주택)", "group": "가계신용", "src": ("fred", "DRSFRMACBS"),                "unit": "%",  "dir": 1,  "mode": "level+speed", "chg": "pp", "freq": "Q"},
    "revolving":        {"name": "리볼빙 잔고",               "group": "가계신용", "src": ("fred", "REVOLSL"),                        "unit": "$B", "div": 1000.0, "dir": 1,  "mode": "speed",       "chg": "pct", "freq": "M"},
    "new_car_sales":    {"name": "신차 판매 (연율, 백만대)",   "group": "가계신용", "src": ("fred", "TOTALSA"),                        "unit": "M",  "dir": -1, "mode": "speed",       "chg": "pct", "freq": "M"},
    "used_car_cpi":     {"name": "CPI 중고차",               "group": "가계신용", "src": ("fred", "CUSR0000SETA02"),                 "unit": "",   "dir": -1, "mode": "speed",       "chg": "pct", "freq": "M"},
}

def _fred_ids_of(src):
    """FRED 에서 받을 시리즈 id. "OFR:" 접두는 OFR API 에서 따로 받는다."""
    if src[0] in ("fred", "ratio", "gap", "lev"):
        ids = [x for x in src[1:] if isinstance(x, str)]
    elif src[0] == "splice":
        ids = [src[3], src[4]]
    elif src[0] == "ecy":
        ids = [src[3]]
    else:
        ids = []
    return [x for x in ids if ":" not in x]


OFR_IDS = sorted({x[4:] for v in FRAG_SPEC.values() for x in v["src"][1:]
                  if isinstance(x, str) and x.startswith("OFR:")})


FRED_IDS = sorted({sid for v in FRAG_SPEC.values() for sid in _fred_ids_of(v["src"])})

# 분기 자료 날짜는 분기 시작일 + 발표 시차(Z.1 약 2.5개월) → 다음 발표 직전 최대 ~270일
STALE_DAYS = {"W": 30, "M": 100, "Q": 300}
# 출처별 정상 공표 지연에 맞춘 예외 (감사 C4, 12-18 논의): H.8 은 정상 ~16일, Case-Shiller 는 정상 ~110일
STALE_DAYS_BY_KEY = {"bank_lev": 21, "price_rent": 130}


def stale_limit(key: str, freq: str) -> int:
    """Fragility 지표의 신선도 한도(달력일). 화면(app.py)도 이 값을 그대로 쓴다."""
    return STALE_DAYS_BY_KEY.get(key, STALE_DAYS.get(freq, 100))


def _d(s: str) -> date:
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def _lin(v, a, b):
    if v is None or a == b:
        return 0.0
    return max(0.0, min(1.0, (v - a) / (b - a)))


def _at_or_before(series, target: date):
    """series: [(date, value)] 오름차순. target 이하 마지막 값."""
    best = None
    for d, v in series:
        if d <= target:
            best = (d, v)
        else:
            break
    return best


def _change(v_now, v_then, how):
    if v_now is None or v_then is None:
        return None
    if how == "pct":
        return (v_now / v_then - 1) * 100 if v_then else None
    return v_now - v_then


def hp_trend_last(xs: list[float], lam: float = 400000.0) -> float:
    """Hodrick-Prescott 추세의 마지막 값 (단측 적용용: 시점 t 까지의 자료만 넣는다)."""
    import numpy as np
    n = len(xs)
    if n < 5:
        return xs[-1]
    D = np.zeros((n - 2, n))
    for i in range(n - 2):
        D[i, i], D[i, i + 1], D[i, i + 2] = 1.0, -2.0, 1.0
    A = np.eye(n) + lam * D.T @ D
    return float(np.linalg.solve(A, np.asarray(xs, dtype=float))[-1])


def score_series(series: list, spec: dict, today: date) -> dict | None:
    """series: [(date, value)] 오름차순."""
    if not series:
        return None
    series = [(d, v) for d, v in series if v is not None]
    if not series:
        return None
    d_now, v_now = series[-1]
    sign = spec["dir"]
    how = spec["chg"]
    out = {"value": round(v_now, 4), "date": d_now.isoformat()}

    # 직전·3개월·1년 전 대비 (표시용)
    prev = series[-2] if len(series) >= 2 else None
    q = _at_or_before(series, d_now - timedelta(days=88))
    y = _at_or_before(series, d_now - timedelta(days=360))
    out["chg_prev"] = round(_change(v_now, prev[1], how), 3) if prev else None
    out["chg_3m"] = round(_change(v_now, q[1], how), 3) if q and q[0] != d_now else None
    out["chg_1y"] = round(_change(v_now, y[1], how), 3) if y and y[0] != d_now else None
    out["chg_unit"] = "%" if how == "pct" else ("%p" if spec["unit"] in ("%", "%p") else "")

    if spec["mode"] == "gap":
        s = _lin(v_now, 2.0, 10.0)
        out.update(s=round(s, 4), s_level=None, s_speed=None)
        return out

    # 이력상 가장 나빴던 값 (표시용, 수준 지표만): dir +1 이면 최고, -1 이면 최저
    if "level" in spec["mode"]:
        rec_d, rec_v = (max if sign > 0 else min)(series, key=lambda dv: dv[1])
        out.update(rec_val=round(rec_v, 4), rec_date=rec_d.isoformat(), hist_from=series[0][0].isoformat())

    # 수준: 최근 30년 백분위
    s_level = None
    if "level" in spec["mode"]:
        hist = [v for d, v in series if d >= d_now - timedelta(days=365 * 30)]
        if len(hist) >= 8:
            pct = sum(1 for v in hist if (v <= v_now if sign > 0 else v >= v_now)) / len(hist) * 100
            out["pct_30y"] = round(pct, 1)
            s_level = _lin(pct, 50, 95)

    # 속도: 전년 대비 변화의 10년 분포 대비 z
    s_speed = None
    yoys = []
    for d, v in series:
        if d < d_now - timedelta(days=365 * 10):
            continue
        p = _at_or_before(series, d - timedelta(days=360))
        if p and p[0] < d:
            c = _change(v, p[1], how)
            if c is not None:
                yoys.append(c)
    if "speed" in spec["mode"] and len(yoys) >= 8 and out["chg_1y"] is not None:
        mu, sd = statistics.mean(yoys), statistics.pstdev(yoys)
        if sd > 0:
            z = (out["chg_1y"] - mu) / sd * sign
            out["speed_z"] = round(z, 2)
            s_speed = _lin(z, 0.0, 2.0)

    parts = [x for x in (s_level, s_speed) if x is not None]
    if not parts:
        return None
    out.update(s=round(sum(parts) / len(parts), 4),
               s_level=None if s_level is None else round(s_level, 4),
               s_speed=None if s_speed is None else round(s_speed, 4))
    return out


def ratio_series(num: list, den: list, scale: float) -> list:
    dm = dict(den)
    out = []
    for d, v in num:
        if d in dm and dm[d]:
            r = v / dm[d] * scale
            out.append((d, r))
    # 단위 자동 보정 (백만 달러 ÷ 십억 달러 같은 경우)
    if out and statistics.median(r for _, r in out) > 1000:
        out = [(d, r / 1000) for d, r in out]
    return out


def splice_series(recent: list, long_ser: list) -> tuple[list, dict]:
    """장기 분기 이력(long_ser) 앞부분 + 최근 고빈도 자료(recent)를 하나의 분기 시계열로 잇는다.

    두 자료의 정의가 조금 달라(W5000 vs Z.1 시가총액) 겹치는 분기의 비율 중앙값 k 로 장기 이력을 맞춘다.
    백분위가 최근 일별 자료에 쏠리지 않도록 최근 구간도 분기 시점 값으로 표본을 뽑고, 마지막에 최신값을 붙인다.
    """
    if not recent:
        return list(long_ser), {"k": None, "overlap": 0}
    r0 = recent[0][0]
    ks = []
    for d, v in long_ser:
        if d >= r0 and v:
            p = _at_or_before(recent, d)
            if p and (d - p[0]).days <= 10:
                ks.append(p[1] / v)
    if not ks:
        return list(recent), {"k": None, "overlap": 0}
    k = statistics.median(ks)
    out = [(d, v * k) for d, v in long_ser if d < r0]
    for d, _ in long_ser:
        if d >= r0:
            p = _at_or_before(recent, d)
            if p:
                out.append((d, p[1]))
    if recent[-1][0] > out[-1][0]:
        out.append(recent[-1])
    return out, {"k": round(k, 4), "overlap": len(ks), "long_from": long_ser[0][0].isoformat() if long_ser else None}


def lev_series(assets: list, liab: list) -> list:
    """총자산 ÷ (총자산 − 총부채). 자본이 0 이하인 시점은 제외."""
    lm = dict(liab)
    return [(d, a / (a - lm[d])) for d, a in assets if d in lm and a - lm[d] > 0]


def ecy_series(cape: list, real10: list) -> list:
    """초과 CAPE 수익률 = 100/CAPE − 10년 TIPS 실질금리 (월별, 그 달 1일 이전 마지막 금리)."""
    out = []
    for d, c in cape:
        r = _at_or_before(real10, d + timedelta(days=27))
        if c and r and (d - r[0]).days < 40:
            out.append((d, 100.0 / c - r[1]))
    return out


def gap_series(xs: list) -> list:
    """BIS 방식 신용/GDP 갭: 각 시점까지 자료로 단측 HP(λ=400,000) 추세를 구해 실제 − 추세. 최근 8분기만."""
    out = []
    vals = [v for _, v in xs]
    for i in range(max(40, len(xs) - 8), len(xs)):
        tr = hp_trend_last(vals[: i + 1])
        out.append((xs[i][0], vals[i] - tr))
    return out


def compute_fragility(get_series, get_table_series, today: date | None = None) -> dict:
    """get_series(fred_id) → [(date, value)], get_table_series(table, col) → [(date, value)]."""
    today = today or date.today()
    items: dict = {}
    for key, spec in FRAG_SPEC.items():
        src = spec["src"]
        try:
            if src[0] == "fred":
                ser = get_series(src[1])
                if spec.get("div"):  # 표시 단위 보정 (백만 달러 → 십억 달러)
                    ser = [(d, v / spec["div"]) for d, v in ser]
            elif src[0] == "ratio":
                ser = ratio_series(get_series(src[1]), get_series(src[2]), src[3])
            elif src[0] == "gap":
                ser = gap_series(get_series(src[1]))
            elif src[0] == "lev":
                ser = lev_series(get_series(src[1]), get_series(src[2]))
            elif src[0] == "ecy":
                ser = ecy_series(get_table_series(src[1], src[2]), get_series(src[3]))
            elif src[0] == "splice":
                recent = get_table_series(src[1], src[2])
                ser, sp = splice_series(recent,
                                        ratio_series(get_series(src[3]), get_series(src[4]), src[5]))
            else:
                ser = get_table_series(src[1], src[2])
        except Exception as exc:  # noqa: BLE001
            items[key] = {"name": spec["name"], "group": spec["group"], "error": str(exc)[:120]}
            continue
        r = score_series(ser, spec, today)
        if not r:
            continue
        if src[0] == "splice":
            r["splice"] = sp
            # 표시용 변화·기록은 분기 표본이 아니라 원래 일별 자료로 (분기 표본은 일중 고점을 놓친다)
            rr = score_series(recent, {**spec, "mode": "level"}, today) if recent else None
            if rr:
                for k in ("chg_prev", "chg_3m", "chg_1y"):
                    r[k] = rr.get(k)
                worse = (rr["rec_val"] > r["rec_val"]) if spec["dir"] > 0 else (rr["rec_val"] < r["rec_val"])
                if worse:
                    r["rec_val"], r["rec_date"] = rr["rec_val"], rr["rec_date"]
        r.update(name=spec["name"], group=spec["group"], unit=spec["unit"], freq=spec["freq"])
        if spec.get("memo"):
            r["memo"] = spec["memo"]
        r["stale"] = (today - _d(r["date"])).days > stale_limit(key, spec["freq"])
        items[key] = r

    groups = {}
    for g, w in GROUP_WEIGHTS.items():
        ss = [v["s"] for v in items.values() if v.get("group") == g and "s" in v and not v.get("stale")]
        groups[g] = {"weight": w, "score": round(sum(ss) / len(ss), 4) if ss else None, "n": len(ss)}
    tw = sum(g["weight"] for g in groups.values() if g["score"] is not None)
    F = round(sum(g["weight"] * g["score"] for g in groups.values() if g["score"] is not None) / tw, 4) if tw else None

    # 조합 신호: 카드 연체 상승 + 중고차 가격 하락
    cd, uc = items.get("card_delinq", {}), items.get("used_car_cpi", {})
    combo = bool(cd.get("chg_1y") is not None and uc.get("chg_1y") is not None
                 and cd["chg_1y"] > 0 and uc["chg_1y"] < 0)
    return {"value": F, "score100": None if F is None else round(F * 100, 1),
            "groups": groups, "items": items, "combo_card_usedcar": combo}
