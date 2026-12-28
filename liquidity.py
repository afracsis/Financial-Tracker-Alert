"""💧 Liquidity 탭 데이터 (2026-12-10 TW님 합의).

점수(TMRS·Fragility)에 넣지 않는 관찰용. "이 밸류를 무엇이 떠받치고 있고, 그게 빠지고 있는가"를 본다.
Actions 스냅샷에서 build_liquidity() 를 한 번 호출해 docs/data/liquidity.json 을 만든다.

데이터 (모두 무료·안정 출처):
- FRED: WALCL(연준 총자산, $M, 주간 2002-12~), WDTGAL(TGA 수요일 잔액, $M; 옛 구간은 WTREGEN 주간 평균), RRPONTSYD(역레포, $B, 일별),
        MTSDS133FMS(월간 재정수지, $M), GDP, TOTBKCR(은행 신용, $B), M2SL, WRMFNS(리테일 MMF),
        MMMFFAQ027S(MMF 총자산, Z.1), DPSACBW027SBOG(은행 예금), DFII10, THREEFYTP10, DTWEXBGS, USREC
- yfinance: ^W5000(미국 전체 시가총액 대용), ^NDX(나스닥100)
- 재무부 FiscalData MSPD table 1: 시장성 국채 잔고 구성(Bills/Notes/Bonds/TIPS/FRN)
"""
from __future__ import annotations

import json
import statistics
import urllib.parse
from datetime import date, datetime, timedelta

FRED_LIQ = {
    "WALCL": "1990-01-01", "WTREGEN": "1990-01-01", "WDTGAL": "1990-01-01", "RRPONTSYD": "2002-01-01",
    "MTSDS133FMS": "1979-01-01", "GDP": "1979-01-01", "TOTBKCR": "1990-01-01",
    "M2SL": "1959-01-01", "WRMFNS": "1990-01-01", "MMMFFAQ027S": "1990-01-01",
    "DPSACBW027SBOG": "1990-01-01", "DFII10": "2003-01-01", "THREEFYTP10": "2003-01-01",
    "DTWEXBGS": "2006-01-01", "USREC": "1959-01-01",
}
START = date(2003, 1, 1)      # 차트 시작 (순유동성 자료가 있는 시점, 2008년 이전 포함)
QE_QT_BAND = 5_000.0           # 연준 총자산 13주 평균 주간 변화 ±$50억 이상이면 QE/QT 띠 ($M)
TGA_REFILL = 100_000.0         # TGA 4주 +$1,000억 이상 = 재충전 ($M)
RRP_DEPLETED = 50.0            # 역레포 $500억 미만 = 완충 소진 ($B)
RRP_START = date(2013, 9, 23)  # 상설 역레포(ON RRP) 시작. 이전 공백만 0으로 본다 (감사 C2)
KST = timedelta(hours=9)


# ── 카드별 갱신 주기 (2026-12-17 TW님 요청) ─────────────────────────────
# interval = 데이터 간격, cadence = 공표 주기, max_lag = 데이터 날짜부터 오늘까지 정상으로 보는 최대 일수.
# max_lag 를 넘으면 화면에 ⚠ 갱신 지연. 다음 공표일은 FRED release/dates 로 받는다.
CARD_SCHEDULE = {
    "net_gdp":      {"sid": "WALCL",          "interval": "주간 값", "cadence": "매주 목 공표 (H.4.1)", "max_lag": 14},
    "m2_gdp":       {"sid": "M2SL",           "interval": "월간 값", "cadence": "월 1회 공표 (H.6)", "max_lag": 90},
    "m2":           {"sid": "M2SL",           "interval": "월간 값", "cadence": "월 1회 공표 (H.6)", "max_lag": 90},
    "mmf_retail":   {"sid": "WRMFNS",         "interval": "주간 값", "cadence": "월 1회 공표 (H.6)", "max_lag": 65},
    "mmf_total":    {"sid": "MMMFFAQ027S",    "interval": "분기 값", "cadence": "분기 1회 공표 (Z.1)", "max_lag": 260},
    "deposits":     {"sid": "DPSACBW027SBOG", "interval": "주간 값", "cadence": "매주 금 공표 (H.8)", "max_lag": 18},
    "real10":       {"sid": "DFII10",         "interval": "일간 값", "cadence": "매 영업일 공표 (H.15)", "max_lag": 6},
    "term_premium": {"sid": "THREEFYTP10",    "interval": "일간 값", "cadence": "주 1회 공표", "max_lag": 14},
    "dollar":       {"sid": "DTWEXBGS",       "interval": "일간 값", "cadence": "매주 월 공표 (H.10)", "max_lag": 14},
}


def _next_release(http_get, sid, today, api_key, cache):
    """FRED 에서 그 시리즈가 속한 발표의 다음 공표일 (YYYY-MM-DD). 실패하면 None."""
    if not api_key or http_get is None:
        return None
    try:
        base = "https://api.stlouisfed.org/fred"
        if sid not in cache:
            b = http_get(f"{base}/series/release?series_id={sid}&api_key={api_key}&file_type=json", timeout=20)
            rel = (json.loads(b or "{}").get("releases") or [{}])[0]
            cache[sid] = rel.get("id")
        rid = cache[sid]
        if rid is None:
            return None
        key = f"rid:{rid}"
        if key not in cache:
            q = urllib.parse.urlencode({"release_id": rid, "api_key": api_key, "file_type": "json",
                                        "realtime_start": today.isoformat(), "realtime_end": "9999-12-31",
                                        "include_release_dates_with_no_data": "true", "sort_order": "asc", "limit": 5})
            b = http_get(f"{base}/release/dates?{q}", timeout=20)
            ds = [r.get("date") for r in (json.loads(b or "{}").get("release_dates") or [])]
            cache[key] = next((x for x in ds if x and x >= today.isoformat()), None)
        return cache[key]
    except Exception:  # noqa: BLE001
        return None


def _apply_schedule(cards: dict, http_get, today: date, api_key: str | None) -> None:
    cache: dict = {}
    for k, c in cards.items():
        m = CARD_SCHEDULE.get(k)
        if not c or not m:
            continue
        lag = (today - _d(c["date"])).days if c.get("date") else None
        c["interval"], c["cadence"] = m["interval"], m["cadence"]
        c["lag_days"], c["max_lag"] = lag, m["max_lag"]
        c["stale"] = lag is not None and lag > m["max_lag"]
        c["next_release"] = _next_release(http_get, m["sid"], today, api_key, cache)


def _d(s) -> date:
    return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()


def _at(series, d):
    """series [(date, v)] 오름차순에서 d 이하 마지막 값."""
    lo, hi, best = 0, len(series) - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        if series[mid][0] <= d:
            best = series[mid]
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _yoy(series, d, days=365):
    now, then = _at(series, d), _at(series, d - timedelta(days=days))
    if not now or not then or not then[1]:
        return None
    return (now[1] / then[1] - 1) * 100


def _pct_rank(vals, v):
    vals = [x for x in vals if x is not None]
    return round(sum(1 for x in vals if x <= v) / len(vals) * 100, 1) if vals else None


def _r(x, n=2):
    return None if x is None else round(x, n)


def _thin(rows, n):
    """최대 n 개로 솎되 마지막 값은 남긴다."""
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    out = [rows[int(i * step)] for i in range(n)]
    if out[-1] != rows[-1]:
        out.append(rows[-1])
    return out


def _smooth(bands, gap_days=45, min_days=28):
    """6주 이내 끊김은 잇고, 4주 미만 구간은 버린다 (주간 노이즈로 띠가 잘게 쪼개지지 않게)."""
    out = []
    for a, b in bands:
        if out and (_d(a) - _d(out[-1][1])).days <= gap_days:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [x for x in out if (_d(x[1]) - _d(x[0])).days >= min_days]


def _bands(flags):
    """[(date, bool)] → [[start, end], ...] 연속 True 구간."""
    out, start, prev = [], None, None
    for d, f in flags:
        if f and start is None:
            start = d
        if not f and start is not None:
            out.append([start.isoformat(), prev.isoformat()])
            start = None
        prev = d
    if start is not None:
        out.append([start.isoformat(), prev.isoformat()])
    return out


def fetch_mspd(http_get) -> tuple[list, dict]:
    """재무부 MSPD table 1 — 월말 시장성 국채 잔고(Bills/Notes/Bonds/TIPS/FRN, $M)."""
    base = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/debt/mspd/mspd_table_1"
    rows, diag = [], {}
    for page in range(1, 8):
        q = urllib.parse.urlencode({
            "filter": "record_date:gte:2003-01-01,security_type_desc:eq:Marketable",
            "page[size]": "1000", "page[number]": str(page), "sort": "record_date",
        })
        body = http_get(f"{base}?{q}", timeout=40)
        if not body:
            diag["http"] = f"page {page} 실패"
            break
        try:  # JSON 이 아닌 응답(점검 페이지 등)이면 MSPD 만 비우고 Liquidity 나머지는 계속 (감사 C5)
            js = json.loads(body)
        except ValueError:
            diag["http"] = f"page {page} JSON 아님: {body[:60]!r}"
            break
        data = js.get("data") or []
        if page == 1 and data:
            diag["keys"] = sorted(data[0].keys())
        rows += data
        if len(data) < 1000:
            break
    out: dict = {}
    for r in rows:
        cls = (r.get("security_class_desc") or "").strip()
        amt = r.get("total_mil_amt") or r.get("debt_held_public_mil_amt")
        try:
            amt = float(amt)
        except (TypeError, ValueError):
            continue
        key = ("bills" if cls.startswith("Bill") else "notes" if cls.startswith("Note")
               else "bonds" if cls.startswith("Bond") else "tips" if "Inflation" in cls or "TIPS" in cls
               else "frn" if "Floating" in cls else None)
        if key:
            m = out.setdefault(r["record_date"][:7], {})
            m[key] = m.get(key, 0.0) + amt
    mix = []
    for ym in sorted(out):
        m = out[ym]
        tot = sum(m.values())
        if tot > 0 and "bills" in m:
            mix.append({"m": ym, **{k: round(v / tot * 100, 2) for k, v in m.items()}})
    diag.update(n_rows=len(rows), n_months=len(mix), last=mix[-1]["m"] if mix else None)
    return mix, diag


def build_liquidity(get_fred, get_yf_weekly, http_get, today: date | None = None) -> dict:
    """get_fred(id, start) → [(date, float)] 오름차순, get_yf_weekly(sym, start) → [(date, close)]."""
    today = today or (datetime.utcnow() + KST).date()   # Actions 는 UTC → KST 날짜 (감사 C3)
    diag: dict = {}
    S = {}
    for sid, st in FRED_LIQ.items():
        try:
            S[sid] = get_fred(sid, st) or []
        except Exception as exc:  # noqa: BLE001
            S[sid] = []
            diag[sid] = f"오류 {str(exc)[:80]}"
        diag.setdefault(sid, {"n": len(S[sid]), "first": S[sid][0][0].isoformat() if S[sid] else None,
                              "last": S[sid][-1][0].isoformat() if S[sid] else None})

    # ── 주간 순유동성 (연준 총자산 수요일 기준) ─────────────────────────
    # TGA: 연준 총자산(WALCL, 수요일 잔액)과 같은 시점인 수요일 잔액(WDTGAL)을 쓰고,
    #      그 시리즈가 없는 옛 구간만 주간 평균(WTREGEN)으로 채운다 (감사 C1)
    tga_w = S.get("WDTGAL") or []
    tga = sorted(tga_w + [x for x in S["WTREGEN"] if not tga_w or x[0] < tga_w[0][0]])
    walcl, rrp = S["WALCL"], S["RRPONTSYD"]
    weeks, rrp_gap = [], 0
    for d, a in walcl:
        if d < START - timedelta(days=120):
            continue
        t = _at(tga, d)
        r = _at(rrp, d)
        if r and (d - r[0]).days <= 10:
            rv = r[1] * 1000.0                      # $B → $M
        elif d < RRP_START:
            rv = 0.0                                # 상설 역레포 이전: 실제로 0
        else:
            rrp_gap += 1                            # 결측을 0(완충 소진)으로 읽지 않게 그 주는 뺀다
            continue
        if t and (d - t[0]).days <= 14:   # 오래된 TGA 로 순유동성을 만들지 않는다 (감사 02 문서 TGA 오래됨)
            weeks.append({"d": d, "walcl": a, "tga": t[1], "rrp": rv, "net": a - t[1] - rv})
    diag["rrp_gap_weeks"] = rrp_gap
    # QT 속도: 총자산 주간 변화의 13주 평균 ($M/주)
    for i, w in enumerate(weeks):
        w["qt13"] = (w["walcl"] - weeks[i - 13]["walcl"]) / 13 if i >= 13 else None
        w["net13"] = (w["net"] - weeks[i - 13]["net"]) if i >= 13 else None

    # 시가총액 (W5000) · 나스닥100
    w5 = get_yf_weekly("^W5000", START.isoformat()) or []
    ndx = get_yf_weekly("^NDX", START.isoformat()) or []
    diag["^W5000"] = {"n": len(w5), "first": w5[0][0].isoformat() if w5 else None, "last": w5[-1][0].isoformat() if w5 else None}
    diag["^NDX"] = {"n": len(ndx), "first": ndx[0][0].isoformat() if ndx else None, "last": ndx[-1][0].isoformat() if ndx else None}

    W = [w for w in weeks if w["d"] >= START]
    chart_a, gap_w5, gap_ndx = [], [], []
    for w in W:
        a = _at(w5, w["d"])
        b = _at(ndx, w["d"])
        a = a[1] if a and (w["d"] - a[0]).days <= 10 else None
        b = b[1] if b and (w["d"] - b[0]).days <= 10 else None
        chart_a.append({"d": w["d"].isoformat(), "net": round(w["net"] / 1e6, 4),   # $조
                        "walcl": round(w["walcl"] / 1e6, 4), "tga": round(w["tga"] / 1e6, 4),
                        "rrp": round(w["rrp"] / 1e6, 4), "w5000": _r(a, 1), "ndx": _r(b, 1),
                        "qt13": _r(w["qt13"] / 1000 if w["qt13"] is not None else None, 2)})   # $B/주
        gq = _at(S["GDP"], w["d"])                       # 명목 GDP (분기 시작일 기준, $B 연율) → 계단형
        if gq:
            chart_a[-1]["gdp"] = round(gq[1] / 1000, 4)  # $조
            chart_a[-1]["net_gdp"] = round(w["net"] / (gq[1] * 1000) * 100, 2)   # 순유동성 / 명목 GDP (%)
        if a and w["net"] > 0:
            gap_w5.append(a / (w["net"] / 1e3))          # W5000 포인트 ÷ 순유동성($B)
        else:
            gap_w5.append(None)
        gap_ndx.append(b / (w["net"] / 1e3) if b and w["net"] > 0 else None)
    for row, g1, g2 in zip(chart_a, gap_w5, gap_ndx):
        row["gap_w5"], row["gap_ndx"] = _r(g1, 4), _r(g2, 5)
    g1v = [g for g in gap_w5 if g is not None]
    g2v = [g for g in gap_ndx if g is not None]

    def _q(vals, p):
        v = sorted(vals)
        return v[min(len(v) - 1, int(len(v) * p))] if v else None

    # 2008년 이전은 지준이 희소한 다른 체제(연준 자산이 작음)라 비율이 구조적으로 높다 → QE 이후(2009~) 백분위를 함께 낸다
    post = [i for i, w in enumerate(W) if w["d"] >= date(2009, 1, 1)]
    g1p = [gap_w5[i] for i in post if gap_w5[i] is not None]
    g2p = [gap_ndx[i] for i in post if gap_ndx[i] is not None]
    gap = {
        "w5000": {"now": _r(g1v[-1], 4) if g1v else None, "pct": _pct_rank(g1v, g1v[-1]) if g1v else None,
                  "pct_2009": _pct_rank(g1p, g1p[-1]) if g1p else None,
                  "p50": _r(_q(g1p, 0.5), 4), "p90": _r(_q(g1p, 0.9), 4)},
        "ndx": {"now": _r(g2v[-1], 5) if g2v else None, "pct": _pct_rank(g2v, g2v[-1]) if g2v else None,
                "pct_2009": _pct_rank(g2p, g2p[-1]) if g2p else None,
                "p50": _r(_q(g2p, 0.5), 5), "p90": _r(_q(g2p, 0.9), 5)},
    }

    # 한 줄 판정: 순유동성 13주 변화
    last = weeks[-1] if weeks else None
    state = None
    if last and last.get("net13") is not None:
        ch = last["net13"] / last["net"] * 100
        state = "공급 중" if ch > 2 else "회수 중" if ch < -2 else "정체"
        verdict = {"state": state, "net": round(last["net"] / 1e6, 3), "date": last["d"].isoformat(),
                   "chg13w_b": round(last["net13"] / 1000, 1), "chg13w_pct": round(ch, 2),
                   "walcl": round(last["walcl"] / 1e6, 3), "tga": round(last["tga"] / 1e6, 3),
                   "rrp": round(last["rrp"] / 1e6, 3), "qt13_b": _r(last["qt13"] / 1000, 2)}
    else:
        verdict = {"state": None}

    # ── 월간: 재정적자 12개월 누적/GDP, M2 전년비, 은행신용 전년비, 재정적자 vs 순유동성 변화 ──
    mts, gdp = S["MTSDS133FMS"], S["GDP"]
    monthly = []
    for i in range(11, len(mts)):
        d = mts[i][0]
        s12 = sum(v for _, v in mts[i - 11:i + 1])       # 흑자 +, 적자 − ($M)
        g = _at(gdp, d)
        monthly.append({"m": d.isoformat()[:7], "deficit12_b": round(-s12 / 1000, 1),
                        "deficit12_gdp": round(-s12 / 1000 / g[1] * 100, 2) if g else None})
    # 순유동성 12개월 변화 (같은 달 말 기준)
    for row in monthly:
        d = _d(row["m"] + "-28")
        if d < START:
            continue
        a = [w for w in weeks if w["d"] <= d]
        b = [w for w in weeks if w["d"] <= d - timedelta(days=365)]
        if a and b:
            row["net12_b"] = round((a[-1]["net"] - b[-1]["net"]) / 1000, 1)
            row["walcl12_b"] = round((a[-1]["walcl"] - b[-1]["walcl"]) / 1000, 1)
    m2 = S["M2SL"]
    m2_yoy = [{"m": d.isoformat()[:7], "v": _r(_yoy(m2, d), 2)} for d, _ in m2 if _yoy(m2, d) is not None]
    bank = S["TOTBKCR"]
    bank_m = {}
    for d, v in bank:
        bank_m[d.isoformat()[:7]] = d
    bank_yoy = [{"m": m, "v": _r(_yoy(bank, d), 2)} for m, d in sorted(bank_m.items())
                if d >= date(1990, 1, 1) and _yoy(bank, d) is not None]

    mix, mspd_diag = fetch_mspd(http_get)
    diag["mspd"] = mspd_diag

    # ── 저수지 · 가격: 현재값 + 직전 · 1년 변화 ─────────────────────
    def card(sid, unit, scale=1.0, how="pct"):
        s = S.get(sid) or []
        if not s:
            return None
        d, v = s[-1]
        prev = s[-2][1] if len(s) > 1 else None
        y = _at(s, d - timedelta(days=365))
        ch = (lambda a, b: (a / b - 1) * 100 if b else None) if how == "pct" else (lambda a, b: a - b)
        return {"value": round(v * scale, 3), "date": d.isoformat(), "unit": unit,
                "chg_prev": _r(ch(v, prev), 2) if prev is not None else None,
                "chg_1y": _r(ch(v, y[1]), 2) if y else None, "chg_unit": "%" if how == "pct" else "%p",
                "spark": _thin([[x.isoformat(), round(val * scale, 3)] for x, val in s if x >= d - timedelta(days=3 * 365)], 160)}

    g = _at(gdp, m2[-1][0]) if m2 else None
    reservoir = {
        "m2_gdp": {"value": round(m2[-1][1] / g[1] * 100, 1), "date": m2[-1][0].isoformat(), "unit": "%"} if m2 and g else None,
        "m2": card("M2SL", "$T", 1 / 1000),
        "mmf_retail": card("WRMFNS", "$T", 1 / 1000),
        "mmf_total": card("MMMFFAQ027S", "$T", 1 / 1e6),
        "deposits": card("DPSACBW027SBOG", "$T", 1 / 1000),
    }
    # 순유동성 / 명목 GDP: 경제 규모 대비 유동성 (2009~ 백분위, 2003~ 최고치)
    ng = [(r["d"], r["net_gdp"]) for r in chart_a if r.get("net_gdp") is not None]
    if ng:
        dN, vN = ng[-1]
        y1 = [v for d_, v in ng if d_ <= (_d(dN) - timedelta(days=365)).isoformat()]
        post_ng = [v for d_, v in ng if d_ >= "2009-01-01"]
        pk = max(ng, key=lambda t: t[1])
        gl = S["GDP"][-1] if S["GDP"] else None
        reservoir["net_gdp"] = {
            "value": vN, "date": dN, "unit": "%", "chg_unit": "%p",
            "chg_prev": _r(vN - ng[-2][1], 2) if len(ng) > 1 else None,
            "chg_1y": _r(vN - y1[-1], 2) if y1 else None,
            "pct_2009": _pct_rank(post_ng, vN) if post_ng else None,
            "peak": pk[1], "peak_date": pk[0],
            "gdp_q": gl[0].isoformat() if gl else None, "gdp_t": round(gl[1] / 1000, 2) if gl else None,
            "spark": _thin([[d_, v] for d_, v in ng if d_ >= (_d(dN) - timedelta(days=3 * 365)).isoformat()], 160)}
    price = {
        "real10": card("DFII10", "%", how="pp"),
        "term_premium": card("THREEFYTP10", "%", how="pp"),
        "dollar": card("DTWEXBGS", ""),
    }

    # ── 회수 신호 체크리스트 ─────────────────────────────────────
    chk = []
    if last:
        chk.append({"key": "qt", "name": "QT 진행 중", "on": (last["qt13"] or 0) < -QE_QT_BAND,
                    "detail": f"연준 총자산 13주 평균 {last['qt13'] / 1000:+.1f}B/주" if last["qt13"] is not None else "—"})
        t4 = _at([(w["d"], w["tga"]) for w in weeks], last["d"] - timedelta(days=28))
        if t4:
            dt = last["tga"] - t4[1]
            chk.append({"key": "tga", "name": "TGA 재충전 (4주 +$1,000억↑)", "on": dt >= TGA_REFILL,
                        "detail": f"4주 {dt / 1000:+,.0f}B · 현재 ${last['tga'] / 1e6:.2f}T"})
        chk.append({"key": "rrp", "name": "역레포 완충 소진 ($500억↓)", "on": last["rrp"] / 1000 < RRP_DEPLETED,
                    "detail": f"${last['rrp'] / 1000:,.0f}B"})
    if len(monthly) >= 13:
        a, b = monthly[-1]["deficit12_b"], monthly[-13]["deficit12_b"]
        chk.append({"key": "deficit", "name": "재정적자 축소 (12개월 누적, 1년 전 대비)", "on": a < b,
                    "detail": f"{monthly[-1]['m']} ${a:,.0f}B (1년 전 ${b:,.0f}B)"})
    if m2_yoy:
        chk.append({"key": "m2", "name": "M2 감소 (전년비 < 0)", "on": (m2_yoy[-1]["v"] or 0) < 0,
                    "detail": f"{m2_yoy[-1]['m']} {m2_yoy[-1]['v']:+.1f}%"})
    if len(mix) >= 13:
        a, b = mix[-1].get("bills"), mix[-13].get("bills")
        if a is not None and b is not None:
            chk.append({"key": "bills", "name": "단기물 비중 하락 (1년 전 대비)", "on": a < b,
                        "detail": f"{mix[-1]['m']} {a:.1f}% (1년 전 {b:.1f}%)"})
    if price["real10"] and price["real10"]["chg_1y"] is not None:
        chk.append({"key": "real", "name": "실질금리 상승 (1년 전 대비)", "on": price["real10"]["chg_1y"] > 0,
                    "detail": f"{price['real10']['value']:.2f}% ({price['real10']['chg_1y']:+.2f}%p)"})

    # ── 배경 띠: 경기침체(USREC), QE/QT(연준 총자산 13주 평균 변화) ──────────
    rec = [(d, v >= 1) for d, v in S["USREC"]]
    qe = [(w["d"], (w["qt13"] or 0) > QE_QT_BAND) for w in W]
    qt = [(w["d"], (w["qt13"] or 0) < -QE_QT_BAND) for w in W]
    bands = {"recession": _bands(rec), "qe": _smooth(_bands(qe)), "qt": _smooth(_bands(qt))}

    import os
    _apply_schedule({**reservoir, **price}, http_get, today, os.environ.get("FRED_API_KEY"))

    return {
        "generated": today.isoformat(),
        "verdict": verdict,
        "gap": gap,
        "weekly": chart_a,
        "monthly": [r for r in monthly if r["m"] >= "1980-01"],
        "m2_yoy": [r for r in m2_yoy if r["m"] >= "1960-01"],
        "bank_yoy": bank_yoy,
        "bill_mix": mix,
        "reservoir": reservoir,
        "price": price,
        "checklist": chk,
        "bands": bands,
        "params": {"qe_qt_band_b": QE_QT_BAND / 1000, "tga_refill_b": TGA_REFILL / 1000, "rrp_depleted_b": RRP_DEPLETED},
        "diag": diag,
    }
