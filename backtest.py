"""과거 위기 백테스트 — 지금의 TMRS 산식(v2.2)을 2008·2020-03·2022-09·2023-03 에 그대로 적용해 본다.

감사(2026-12-28) 의견 5 · TW님 결정: 과거 점수는 다시 계산하지 않되, 임계값이 위기 때 어떻게 반응했을지
장기 이력으로 따로 확인한다. 당시 없던 지표는 '없음'으로 표시하고 점수에서 뺀다(지금의 판정 보류 규칙 그대로).

- 점수 함수·cap·레이어 환산·판정 보류·Inverse Turkey 는 app.py 의 것을 그대로 부른다
  (_lin_score, _tier, TMRS_SPEC, tmrs_layer_scores, inverse_turkey_v2).
- 지표 값 계산식(임계값 포함)은 app._compute_tmrs 의 해당 부분을 옮겨 적었다. 산식이 바뀌면 여기도 같이 고친다.
- IG OAS 는 2023-12 이전 FRED 자료가 없어 BAA10Y 로 대신한다(PROXIES, 백테스트 전용).
- 재현 못 하는 것: 국채 입찰(만기별 과거 입찰 결과를 이 경로로 받지 않음), AI 신용 바스켓(2023 이전 회사 없음),
  SRF(2021-07 상설화 이전엔 제도 없음 → DW 주간 증가만), Fragility F(분기 장기 이력 계산은 범위 밖 → IT 승수 1.0).
- 데이터: FRED(키 필요) + Yahoo. Actions 에서만 돈다(scripts/generate_snapshot.py 가 backtest/ 브랜치에서 호출).
"""
from __future__ import annotations

import bisect
import logging
from datetime import date, datetime, timedelta

log = logging.getLogger("backtest")

START = "2006-06-01"
END = "2023-07-31"

# 위기 창: (id, 이름, 창 시작, 창 끝, 사건일, 사건 설명)
CRISES = [
    ("2008", "2008 금융위기", "2007-06-01", "2009-06-30", "2008-09-15", "리먼 파산"),
    ("2020", "2020-03 코로나 자금시장 경색", "2019-09-01", "2020-06-30", "2020-03-16", "연준 긴급 제로금리·국채시장 경색"),
    ("2022", "2022-09 영국 길트 사태", "2022-06-01", "2022-12-30", "2022-09-28", "영란은행 긴급 국채 매입"),
    ("2023", "2023-03 미국 지역은행 위기", "2022-12-01", "2023-06-30", "2023-03-10", "SVB 파산"),
    ("2017", "평시 비교 (2017)", "2017-01-02", "2017-12-29", None, "큰 사건 없음 — 오경보 확인용"),
]

FRED_IDS = ["SOFR", "IORB", "IOER", "RIFSPPNA2P2D30NB", "DCPN30", "WLCFLPCL", "WTREGEN",
            "THREEFYTP10", "BAMLH0A0HYM2", "BAMLH0A2HYB", "BAMLH0A3HYC", "BAMLC0A0CM", "VIXCLS", "BAA10Y"]
YF_IDS = ["^MOVE", "LQD", "HYG", "^VIX", "^VIX3M", "^VVIX", "^SKEW", "KRE", "SPY"]

# L2 대용 후보(백테스트 전용) — 기준값은 실제 분포를 본 뒤 정한다. 지금은 분포만 기록하고 점수에 넣지 않는다.
PROXY_IDS = {"BAA10Y": "1986-01-02", "AAA10Y": "1986-01-02"}

# IG OAS 대용 BAA10Y 기준(bp): 정상·주의·위기 — 주의는 중간값
BAA_PROXY = (230, 290, 350)
PROXIES = {"ig_oas": "BAA10Y(Moody's Baa − 10년 국채) — IG OAS 가 없는 날만, 정상 230bp · 위기 350bp"}

STALE = {"D": 7, "W": 14}
UNAVAILABLE = {
    "auction": "국채 입찰 — 과거 입찰 결과를 이 경로로 재구성하지 않음",
    "ai_credit": "AI 신용 바스켓 — 2023 이전엔 대상 회사 대부분 비상장",
}


class Series:
    def __init__(self, rows):
        rows = sorted((d, v) for d, v in rows if v is not None)
        self.d = [r[0] for r in rows]
        self.v = [r[1] for r in rows]

    def __len__(self):
        return len(self.d)

    def upto(self, day: str, n: int = 1) -> list:
        """day 이하 마지막 n개 (최신 먼저)."""
        i = bisect.bisect_right(self.d, day)
        return [(self.d[j], self.v[j]) for j in range(i - 1, max(i - 1 - n, -1), -1)]

    def get(self, day: str):
        i = bisect.bisect_left(self.d, day)
        return self.v[i] if i < len(self.d) and self.d[i] == day else None


def _age(a: str, b: str) -> int:
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


def load_data(fetch_fred, fetch_yf) -> tuple[dict, dict]:
    """fetch_fred(id) → [(YYYY-MM-DD, float)], fetch_yf(sym) → [(YYYY-MM-DD, close)]."""
    S, diag = {}, {}
    for sid in FRED_IDS:
        try:
            S[sid] = Series(fetch_fred(sid) or [])
        except Exception as exc:  # noqa: BLE001
            S[sid] = Series([])
            diag[sid] = f"오류 {str(exc)[:80]}"
    for sym in YF_IDS:
        try:
            S[sym] = Series(fetch_yf(sym) or [])
        except Exception as exc:  # noqa: BLE001
            S[sym] = Series([])
            diag[sym] = f"오류 {str(exc)[:80]}"
    for k, s in S.items():
        diag.setdefault(k, {"n": len(s), "first": s.d[0] if s.d else None, "last": s.d[-1] if s.d else None})
    # IORB(2021-07~) 이전 구간은 IOER(2008-10~2021-07)로 잇는다 — 같은 '지준 부리 금리'
    iorb = S["IORB"]
    first = iorb.d[0] if iorb.d else "9999"
    S["IORB*"] = Series([(d, v) for d, v in zip(S["IOER"].d, S["IOER"].v) if d < first]
                        + list(zip(iorb.d, iorb.v)))
    return S, diag


def compute_inds(S: dict, day: str, app) -> dict:
    """app._compute_tmrs 의 지표 계산을 과거 day 시점으로 재현. 값이 없거나 오래되면 그 지표는 빠진다."""
    L, T = app._lin_score, app._tier
    inds = {}

    def add(key, layer, value, tier, score, d, freq="D", **extra):
        if _age(d, day) > STALE[freq]:
            return
        inds[key] = dict(name=key, layer=layer, cap=app.TMRS_SPEC[key]["cap"], value=value, tier=tier,
                         score=score, date=d, stale=False, **extra)

    # L1 ── SOFR − IORB
    so = S["SOFR"].upto(day)
    if so:
        io = S["IORB*"].upto(so[0][0])
        if io:
            v = round((so[0][1] - io[0][1]) * 100, 2)
            add("sofr_iorb", 1, v, T(v, [(0, "normal"), (5, "watch"), (15, "stress"), (None, "crisis")]), L(v, 0, 15), so[0][0])
    # CP 스프레드 — 같은 날짜끼리
    cp = S["RIFSPPNA2P2D30NB"].upto(day, 15)
    for d, c in cp:
        a = S["DCPN30"].get(d)
        if a is not None:
            v = round((c - a) * 100, 2)
            add("cp_aa_spread", 1, v, T(v, [(20, "normal"), (35, "watch"), (50, "stress"), (None, "crisis")]), L(v, 20, 50), d)
            break
    # SRF + DW 주간 증가 — SRF 는 2021-07 이전 제도 없음. 백테스트는 DW 만(이후 구간도 SRF 사용은 거의 0)
    dw = S["WLCFLPCL"].upto(day, 2)
    if len(dw) == 2:
        v = round(max(0.0, (dw[0][1] - dw[1][1]) / 1_000), 2)
        add("srf_dw", 1, v, T(v, [(0.5, "normal"), (5, "watch"), (20, "stress"), (None, "crisis")]), L(v, 0.5, 20),
            dw[0][0], freq="W", note="SRF 제외(DW만)")
    mv = S["^MOVE"].upto(day)
    if mv:
        v = mv[0][1]
        add("move", 1, v, T(v, [(80, "normal"), (100, "watch"), (150, "stress"), (None, "crisis")]), L(v, 80, 150), mv[0][0])
    tg = S["WTREGEN"].upto(day, 2)
    if len(tg) == 2:
        v = round((tg[0][1] - tg[1][1]) / 1_000, 1)
        drain = max(0.0, v)
        add("tga", 1, v, T(drain, [(30, "normal"), (75, "watch"), (150, "stress"), (None, "crisis")]), L(drain, 30, 150),
            tg[0][0], freq="W")
    tp = S["THREEFYTP10"].upto(day, 21)
    if tp:
        lvl = tp[0][1]
        chg = round(lvl - tp[-1][1], 3) if len(tp) >= 21 else None
        s = max(L(lvl, 1.0, 2.0), L(chg, 0.10, 0.40) if chg is not None else 0.0)
        add("term_premium", 1, round(lvl, 3), app._tier_from_s(s), s, tp[0][0], freq="W")

    # L2
    hy = S["BAMLH0A0HYM2"].upto(day)
    if hy:
        v = hy[0][1]
        add("hy_oas", 2, v, T(v, [(3.0, "normal"), (4.0, "watch"), (5.5, "stress"), (None, "crisis")]), L(v, 3.0, 5.5), hy[0][0])
    for key, sid, lo, mid, hi_, top in (("single_b_oas", "BAMLH0A2HYB", 350, 450, 600, None),
                                        ("ccc_oas", "BAMLH0A3HYC", 900, 1100, 1500, None),
                                        ("ig_oas", "BAMLC0A0CM", 100, 130, 180, None)):
        r = S[sid].upto(day)
        if r:
            v = round(r[0][1] * 100, 1)   # FRED 는 %, 앱은 bp
            add(key, 2, v, T(v, [(lo, "normal"), (mid, "watch"), (hi_, "stress"), (None, "crisis")]), L(v, lo, hi_), r[0][0])
    # IG OAS 가 없는 과거(2023-12 이전)만 BAA10Y 로 대신한다 — 백테스트 전용, 앱 점수에는 쓰지 않음.
    # 기준(TW님 12-29, PR #83 실제 분포): 정상 230bp(2006~ 중앙값 2.26%p) · 위기 350bp(상위 5% 3.47%p)
    if "ig_oas" not in inds and "BAA10Y" in S:
        r = S["BAA10Y"].upto(day)
        if r:
            v = round(r[0][1] * 100, 1)
            add("ig_oas", 2, v, T(v, [(BAA_PROXY[0], "normal"), (BAA_PROXY[1], "watch"), (BAA_PROXY[2], "stress"), (None, "crisis")]),
                L(v, BAA_PROXY[0], BAA_PROXY[2]), r[0][0], proxy="BAA10Y")
    lq = S["LQD"].upto(day, 2)
    if len(lq) == 2 and lq[1][1]:
        v = round((lq[0][1] / lq[1][1] - 1) * 100, 3)
        add("lqd_daily", 2, v, T(-v, [(0.5, "normal"), (1.0, "watch"), (2.0, "stress"), (None, "crisis")]), L(-v, 0.5, 2.0), lq[0][0])
    hg = S["HYG"].upto(day, 21)
    if len(hg) >= 21:
        dd = round((hg[0][1] / max(x[1] for x in hg) - 1) * 100, 3)
        add("hyg_dd20", 2, dd, T(-dd, [(1.0, "normal"), (2.5, "watch"), (5.0, "stress"), (None, "crisis")]), L(-dd, 1.0, 5.0), hg[0][0])

    # L3
    vx = S["VIXCLS"].upto(day)
    if vx:
        v = vx[0][1]
        add("vix", 3, v, T(v, [(20, "normal"), (25, "watch"), (35, "stress"), (None, "crisis")]), L(v, 20, 35), vx[0][0])
    sk = S["^SKEW"].upto(day)
    if sk:
        v = sk[0][1]
        add("skew", 3, v, T(v, [(130, "normal"), (145, "watch"), (160, "stress"), (None, "crisis")]), L(v, 130, 160), sk[0][0])
    for d, v3 in S["^VIX3M"].upto(day, 10):
        v0 = S["^VIX"].get(d)
        if v0 is not None and v3:
            v = round(v0 / v3, 3)
            add("vix_term", 3, v, T(v, [(0.90, "normal"), (1.00, "watch"), (1.10, "stress"), (None, "crisis")]), L(v, 0.90, 1.10), d)
            break
    vv = S["^VVIX"].upto(day)
    if vv:
        v = round(vv[0][1], 2)
        add("vvix", 3, v, T(v, [(90, "normal"), (110, "watch"), (140, "stress"), (None, "crisis")]), L(v, 90, 140), vv[0][0])
    kre = [(d, c) for d, c in S["KRE"].upto(day, 40) if S["SPY"].get(d)]
    if len(kre) >= 21:
        r0 = kre[0][1] / S["SPY"].get(kre[0][0])
        r20 = kre[20][1] / S["SPY"].get(kre[20][0])
        v = round((r0 / r20 - 1) * 100, 2)
        add("kre_spy", 3, v, T(-v, [(3, "normal"), (7, "watch"), (15, "stress"), (None, "crisis")]), L(-v, 3, 15), kre[0][0])
    return inds


def score_day(S: dict, day: str, app, drop: tuple = (), inds: dict | None = None) -> dict:
    inds = dict(inds if inds is not None else compute_inds(S, day, app))
    for k in drop:   # 변형 실험: 특정 지표를 뺀 채 점수 (예: SKEW)
        inds.pop(k, None)
    layer, hold = app.tmrs_layer_scores(inds)
    l1, l2, l3 = (layer[k] or 0.0 for k in (1, 2, 3))
    W = app.LAYER_WEIGHTS
    it = app.inverse_turkey_v2((l1 / W[1] + l2 / W[2]) / 2, l3 / W[3], None, inds)
    div = round(min(it["gauge"] / 10, 10.0), 2)
    total = round(l1 + l2 + l3 + div, 1)
    tier = app._tier(total, [(20, "normal"), (40, "watch"), (60, "stress"), (None, "crisis")])
    cov = {}
    for lyr in (1, 2, 3):
        cdef = sum(v["cap"] for v in app.TMRS_SPEC.values() if v["layer"] == lyr)
        cval = sum(i["cap"] for i in inds.values() if i["layer"] == lyr and i["cap"] > 0)
        cov[lyr] = round(cval / cdef, 3) if cdef else None
    return {
        "date": day, "total": total, "tier": tier, "hold": hold, "tier_gated": "hold" if hold else tier,
        "l1": layer[1], "l2": layer[2], "l3": layer[3], "div": div, "cov": cov,
        "it_stage": it["stage"], "it_gauge": it["gauge"], "under": it["under"], "surface": it["surface"],
        "ind": {k: {"v": i["value"], "s": i["score"], "t": i["tier"]} for k, i in inds.items() if i["cap"] > 0},
    }


def _bdays(a: str, b: str):
    d, e = datetime.strptime(a, "%Y-%m-%d").date(), datetime.strptime(b, "%Y-%m-%d").date()
    while d <= e:
        if d.weekday() < 5:
            yield d.isoformat()
        d += timedelta(days=1)


TIER_RANK = {"normal": 0, "watch": 1, "stress": 2, "crisis": 3}
IT_RANK = {"none": 0, "observe": 1, "alert": 2, "detect": 3}


def _first(rows, cond, before=None):
    for r in rows:
        if before and r["date"] > before:
            return None
        if cond(r):
            return r["date"]
    return None


def run(S: dict, app) -> dict:
    out = {"generated": date.today().isoformat(), "score_version": app.SCORE_VERSION,
           "unavailable": UNAVAILABLE, "proxies": PROXIES, "crises": []}
    for cid, name, a, b, ev, ev_ko in CRISES:
        rows = [score_day(S, d, app) for d in _bdays(a, b)]
        rows = [r for r in rows if r["cov"][1] or r["cov"][2] or r["cov"][3]]
        if not rows:
            out["crises"].append({"id": cid, "name": name, "error": "데이터 없음"})
            continue
        peak = max(rows, key=lambda r: r["total"])
        at_ev = next((r for r in rows if ev and r["date"] >= ev), None)
        ever = {k for r in rows for k in r["ind"]}
        summary = {
            "id": cid, "name": name, "window": [a, b], "event": ev, "event_ko": ev_ko,
            "peak": {k: peak[k] for k in ("date", "total", "tier", "l1", "l2", "l3", "it_stage")},
            "at_event": ({k: at_ev[k] for k in ("date", "total", "tier", "hold", "l1", "l2", "l3", "cov", "it_stage", "it_gauge")}
                         if at_ev else None),
            "first_watch": _first(rows, lambda r: TIER_RANK[r["tier"]] >= 1, ev),
            "first_stress": _first(rows, lambda r: TIER_RANK[r["tier"]] >= 2, ev),
            "first_it_observe": _first(rows, lambda r: IT_RANK.get(r["it_stage"], 0) >= 1, ev),
            "days": {t: sum(1 for r in rows if r["tier"] == t) for t in TIER_RANK},
            "hold_days": sum(1 for r in rows if r["hold"]),
            "available": sorted(ever),
            "missing": sorted(k for k, v in app.TMRS_SPEC.items() if v["cap"] > 0 and k not in ever),
        }
        out["crises"].append({**summary, "series": [
            {k: r[k] for k in ("date", "total", "tier", "hold", "l1", "l2", "l3", "div", "it_stage", "it_gauge", "cov")}
            for r in rows]})
        # 사건일 주변 지표 값(앞 60영업일·사건일)만 남긴다 — 파일 크기
        if at_ev:
            i = rows.index(at_ev)
            out["crises"][-1]["ind_at_event"] = at_ev["ind"]
            out["crises"][-1]["ind_60d_before"] = rows[max(0, i - 60)]["ind"]
    return out


def _pct(vals: list, q: float):
    if not vals:
        return None
    v = sorted(vals)
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 3)


def proxy_study(P: dict, S: dict) -> dict:
    """대용 후보(BAA10Y·AAA10Y, %p)의 실제 분포. 점수에는 쓰지 않는다.

    - 전체(1986~)와 2006~ 백분위, 최고·최저
    - 위기 창별: 사건 60영업일 전, 사건일, 창 안 최고(날짜)
    - 지금 L2 OAS(IG BAMLC0A0CM, HY BAMLH0A0HYM2)와 겹치는 기간(2023-12~)의 상관·비율 — 대응 관계 참고
    """
    qs = (0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99)
    out = {}
    for sid, s in P.items():
        if not len(s):
            out[sid] = {"error": "데이터 없음"}
            continue
        allv = s.v
        since = [v for d, v in zip(s.d, s.v) if d >= START]
        imax = max(range(len(allv)), key=lambda i: allv[i])
        imin = min(range(len(allv)), key=lambda i: allv[i])
        r = {"n": len(s), "first": s.d[0], "last": s.d[-1],
             "pct_all": {f"p{int(q*100)}": _pct(allv, q) for q in qs},
             "pct_2006": {f"p{int(q*100)}": _pct(since, q) for q in qs},
             "max": [s.d[imax], allv[imax]], "min": [s.d[imin], allv[imin]],
             "last_value": allv[-1], "crises": {}}
        for cid, _n, a, b, ev, _k in CRISES:
            win = [(d, v) for d, v in zip(s.d, s.v) if a <= d <= b]
            if not win:
                continue
            c = {"window_max": list(max(win, key=lambda x: x[1])),
                 "window_min": list(min(win, key=lambda x: x[1]))}
            if ev:
                at = s.upto(ev)
                pre = [x for x in win if x[0] < ev]
                c["at_event"] = list(at[0]) if at else None
                c["d60_before"] = list(pre[-60]) if len(pre) >= 60 else (list(pre[0]) if pre else None)
            r["crises"][cid] = c
        for oid in ("BAMLC0A0CM", "BAMLH0A0HYM2"):
            o = S.get(oid)
            if not o or not len(o):
                continue
            pairs = [(v, o.get(d)) for d, v in zip(s.d, s.v)]
            pairs = [(a, b) for a, b in pairs if b is not None]
            if len(pairs) < 30:
                continue
            xs, ys = [a for a, _ in pairs], [b for _, b in pairs]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            cov = sum((a - mx) * (b - my) for a, b in pairs)
            vx = sum((a - mx) ** 2 for a in xs) ** 0.5
            vy = sum((b - my) ** 2 for b in ys) ** 0.5
            r[f"vs_{oid}"] = {"n": len(pairs), "corr": round(cov / (vx * vy), 3) if vx and vy else None,
                              "ratio_median": _pct([b / a for a, b in pairs if a], 0.5),
                              "proxy_range": [min(xs), max(xs)], "oas_range": [min(ys), max(ys)]}
        out[sid] = r
    return out


# ── 전 기간 분석 (TW님 12-29): '주의' 지속 구간의 이후 결과 · SKEW 유무 · Inverse Turkey ──────────
FULL_START, FULL_END = "2006-07-03", END
VARIANTS = {"base": (), "noskew": ("skew",)}
EP_GAP = 3            # 주의 사이 '정상'이 3영업일 이하면 같은 구간으로 본다 (12-10 같은 하루 빠짐)
HORIZONS = (63, 126)  # 3개월·6개월 (영업일)
DUR_LEVELS = (5, 10, 13, 20, 40, 60)
CALM_YEARS = ("2013", "2014", "2017", "2019", "2021")  # 큰 위기 창 밖 비교용 해(2019는 9월 레포 포함)


def _episodes(dates, ranks):
    """주의 이상(rank≥1) 구간. 사이 정상이 EP_GAP 이하면 잇는다. [(i0, i1)] 포함 인덱스."""
    eps, i, n = [], 0, len(ranks)
    while i < n:
        if ranks[i] >= 1:
            j, last = i, i
            while j + 1 < n:
                k = j + 1
                if ranks[k] >= 1:
                    last = j = k
                    continue
                # 정상 구간 길이
                g = k
                while g < n and ranks[g] == 0:
                    g += 1
                if g < n and g - k <= EP_GAP:
                    j = g
                    last = g
                else:
                    break
            eps.append((i, last))
            i = last + 1
        else:
            i += 1
    return eps


def _variant_stats(dates, totals, ranks, it_stages, events):
    n = len(dates)
    eps = _episodes(dates, ranks)
    ep_rows = []
    for i0, i1 in eps:
        r = {"start": dates[i0], "end": dates[i1], "len": i1 - i0 + 1,
             "max_total": max(totals[i0:i1 + 1]),
             "max_rank": max(ranks[i0:i1 + 1])}
        for h in HORIZONS:
            seg = ranks[i0:min(n, i0 + h)]
            r[f"stress_{h}"] = max(seg) >= 2 if seg else None
            r[f"complete_{h}"] = i0 + h <= n
        r["event_6m"] = next((ev for ev in events if dates[i0] <= ev <= (dates[min(n - 1, i0 + 126)])), None)
        ep_rows.append(r)
    # '이미 L일 지속된 시점'에서 앞으로 3·6개월 안에 스트레스 이상이 나왔나 (그 시점 이후만 봄)
    dur = {}
    for L in DUR_LEVELS:
        rows = []
        for i0, i1 in eps:
            if i1 - i0 + 1 < L:
                continue
            t = i0 + L - 1
            row = {"start": dates[i0], "at": dates[t], "already_stress": max(ranks[i0:t + 1]) >= 2}
            for h in HORIZONS:
                seg = ranks[t + 1:min(n, t + 1 + h)]
                row[f"stress_next_{h}"] = (max(seg) >= 2) if seg else None
                row[f"complete_{h}"] = t + 1 + h <= n
            rows.append(row)
        def share(h, only_not_yet=False):
            rr = [x for x in rows if x[f"complete_{h}"] and (not only_not_yet or not x["already_stress"])]
            return {"n": len(rr), "hit": sum(1 for x in rr if x[f"stress_next_{h}"])}
        dur[str(L)] = {"episodes": len(rows), **{f"next_{h}": share(h) for h in HORIZONS},
                       **{f"next_{h}_not_yet": share(h, True) for h in HORIZONS}, "list": rows}
    # 기준선: 아무 날에서나 앞으로 3·6개월 안 스트레스 이상 비율
    base = {}
    for h in HORIZONS:
        ok = [i for i in range(n) if i + 1 + h <= n]
        base[str(h)] = round(sum(1 for i in ok if max(ranks[i + 1:i + 1 + h]) >= 2) / len(ok), 3) if ok else None
    calm = {y: {"days": sum(1 for d in dates if d[:4] == y),
                "watch_plus": sum(1 for d, r in zip(dates, ranks) if d[:4] == y and r >= 1),
                "stress_plus": sum(1 for d, r in zip(dates, ranks) if d[:4] == y and r >= 2)} for y in CALM_YEARS}
    crises = {}
    for cid, _n, a, b, ev, _k in CRISES:
        if not ev:
            continue
        idx = [i for i, d in enumerate(dates) if a <= d < ev]
        crises[cid] = {"first_watch": next((dates[i] for i in idx if ranks[i] >= 1), None),
                       "first_stress": next((dates[i] for i in idx if ranks[i] >= 2), None),
                       "first_it": next((dates[i] for i in idx if IT_RANK.get(it_stages[i], 0) >= 1), None),
                       "at_event": next((totals[i] for i, d in enumerate(dates) if d >= ev), None)}
    it_days = {k: sum(1 for x in it_stages if x == k) for k in IT_RANK}
    it_calm = {y: sum(1 for d, x in zip(dates, it_stages) if d[:4] == y and IT_RANK.get(x, 0) >= 1) for y in CALM_YEARS}
    return {"n_days": n, "days": {t: sum(1 for x in ranks if x == r) for t, r in TIER_RANK.items()},
            "episodes": ep_rows, "duration": dur, "base_rate_stress": base, "calm_years": calm,
            "crises": crises, "it_days": it_days, "it_calm_years": it_calm}


def run_full(S: dict, app) -> dict:
    events = sorted(ev for *_x, ev, _k in [(c[0], c[1], c[2], c[3], c[4], c[5]) for c in CRISES] if ev)
    dates = list(_bdays(FULL_START, FULL_END))
    cols = {v: {"t": [], "r": [], "it": [], "g": []} for v in VARIANTS}
    keep, skew_s = [], []
    for d in dates:
        inds = compute_inds(S, d, app)
        if not inds:
            continue
        keep.append(d)
        sk = inds.get("skew")
        skew_s.append(round(sk["score"], 3) if sk else None)
        for v, drop in VARIANTS.items():
            r = score_day(S, d, app, drop=drop, inds=inds)
            c = cols[v]
            c["t"].append(r["total"]); c["r"].append(TIER_RANK[r["tier"]])
            c["it"].append(r["it_stage"]); c["g"].append(r["it_gauge"])
    out = {"window": [FULL_START, FULL_END], "events": events, "ep_gap": EP_GAP, "horizons": HORIZONS,
           "dates": keep, "skew_s": skew_s, "variants": {}}
    for v, c in cols.items():
        st = _variant_stats(keep, c["t"], c["r"], c["it"], events)
        st["series"] = {"total": c["t"], "it": c["it"]}
        out["variants"][v] = st
    # SKEW 자체: 점수 0.5 이상인 날 뒤 3·6개월 스트레스 비율 vs 기준선 (base 변형 등급 기준)
    rk = cols["base"]["r"]
    n = len(keep)
    sk = {}
    for h in HORIZONS:
        hi = [i for i, s in enumerate(skew_s) if s is not None and s >= 0.5 and i + 1 + h <= n]
        lo = [i for i, s in enumerate(skew_s) if s is not None and s < 0.5 and i + 1 + h <= n]
        f = lambda ix: round(sum(1 for i in ix if max(rk[i + 1:i + 1 + h]) >= 2) / len(ix), 3) if ix else None
        sk[str(h)] = {"skew_hi_n": len(hi), "skew_hi_rate": f(hi), "skew_lo_n": len(lo), "skew_lo_rate": f(lo)}
    out["skew_forward"] = sk
    return out
