"""🇰🇷 한국 탭 1단계: 데이터 점검 (수집 가능 여부와 이력 길이만 확인, 점수·화면 없음).

결정 (2026-12-16, TW님):
- 게이지 셋(주식 과열·부동산 과열·부채 취약성) 모두 필요. 점검은 부채 → 부동산 → 주식 순.
- 부동산은 전국·서울 분리. 점수 기준은 2007·2021 고점, 2008·2022 저점으로 검증한 뒤 확정.
- TMRS·Fragility 에는 넣지 않는 관찰 전용 탭.
- API 키(ECOS·R-ONE·KOSIS·data.go.kr)는 TW님이 발급 예정. 키가 없으면 해당 출처는
  status="no_key" 로 건너뛰고, 키 없이 되는 출처(FRED BIS, Yahoo, pykrx)부터 점검한다.

결과는 docs/data/korea-diag.json 하나로 쓴다. 각 시리즈: 상태, 관측 수, 첫·마지막 날짜, 최신값.
"""
from __future__ import annotations

import json
import os
import urllib.parse
from datetime import date, datetime, timedelta

# ── 키 없이 되는 출처 ────────────────────────────────────────────
# FRED 에 올라온 BIS·IMF 한국 시리즈 (기존 FRED_API_KEY 사용).
# unverified=True 는 시리즈 ID 를 실제 실행으로 아직 확인하지 못한 것.
FRED_KR = [
    # 부채 취약성
    {"id": "QKRHAM770A", "label": "가계 신용 / GDP (BIS)",          "group": "debt"},
    {"id": "QKRNAM770A", "label": "비금융기업 신용 / GDP (BIS)",    "group": "debt"},
    {"id": "QKRPAM770A", "label": "민간 비금융 신용 / GDP (BIS)",   "group": "debt"},
    {"id": "QKRGAM770A", "label": "정부 신용 / GDP (BIS)",          "group": "debt"},
    {"id": "HDTGPDKRQ163N", "label": "가계부채 / GDP (IMF·BIS)",    "group": "debt"},
    # 부동산 (전국, BIS 주거용 부동산 가격)
    {"id": "QKRN628BIS", "label": "주택가격 명목 (BIS, 전국)",       "group": "housing"},
    {"id": "QKRR628BIS", "label": "주택가격 실질 (BIS, 전국)",       "group": "housing"},
    # 주식·거시 보조
    {"id": "NGDPRSAXDCKRQ", "label": "실질 GDP (분기)",              "group": "macro"},
    {"id": "KORCPIALLMINMEI", "label": "소비자물가 (OECD, 2023-11 중단 → ECOS로 대체 예정)", "group": "macro"},
]

YF_KR = [
    {"id": "^KS11",  "label": "KOSPI 지수 (Yahoo)",    "group": "equity"},
]

# ── 키가 필요한 출처 (발급 후 secret + 워크플로 env 한 줄) ──────────
KEYED_SOURCES = {
    "ecos":   {"env": "ECOS_API_KEY",    "name": "한국은행 ECOS"},
    "rone":   {"env": "REB_API_KEY",     "name": "한국부동산원 R-ONE"},
    "kosis":  {"env": "KOSIS_API_KEY",   "name": "통계청 KOSIS"},
    "datagokr": {"env": "DATA_GO_KR_KEY", "name": "공공데이터포털 (아파트 실거래가)"},
}

# ECOS 통계표 코드 (2026-12-16 실행으로 4개 모두 확인).
ECOS_SERIES = [
    {"stat": "722Y001", "item": "0101000",   "cycle": "M", "label": "한국은행 기준금리",       "group": "debt"},
    {"stat": "817Y002", "item": "010200000", "cycle": "D", "label": "국고채 3년",              "group": "debt"},
    {"stat": "817Y002", "item": "010300000", "cycle": "D", "label": "회사채 3년 AA−",          "group": "debt"},
    {"stat": "151Y001", "item": "1000000",   "cycle": "Q", "label": "가계신용 잔액",           "group": "debt"},
    # 2026-12-16 항목 목록으로 찾은 코드
    {"stat": "151Y005", "item": "11100A0",   "cycle": "M", "label": "주택관련대출 (예금취급기관)", "group": "debt"},
    {"stat": "151Y005", "item": "1120094",   "cycle": "M", "label": "예금은행 전세자금대출",   "group": "debt"},
    {"stat": "200Y105", "item": "1400",      "cycle": "Q", "label": "명목 GDP (원계열, 분기)", "group": "macro", "start": "1960Q1"},
    {"stat": "901Y014", "item": "1040000",   "cycle": "M", "label": "KOSPI 시가총액",          "group": "equity"},
    {"stat": "901Y014", "item": "1110000",   "cycle": "M", "label": "KOSPI PER",               "group": "equity"},
    {"stat": "901Y014", "item": "1100000",   "cycle": "M", "label": "KOSPI 배당수익률",        "group": "equity"},
    {"stat": "901Y014", "item": "1090000",   "cycle": "M", "label": "KOSPI 상장주식 회전율",   "group": "equity"},
    {"stat": "901Y014", "item": "1040000",   "cycle": "A", "label": "KOSPI 시가총액 (연간)",   "group": "equity", "start": "1984"},
    # 2026-12-18 부채 부담 후보 (PR #64 목록에서 찾은 코드, 다차원 표는 항목 순서 두 가지 시도)
    {"stat": "901Y054", "item": "MO3AB/AB", "cycle": "M", "label": "은행 가계대출 연체율 (1일+)", "group": "burden", "start": "200001"},
    {"stat": "901Y054", "item": "AB/MO3AB", "cycle": "M", "label": "은행 가계대출 연체율 (순서B)", "group": "burden", "start": "200001"},
    {"stat": "901Y054", "item": "MO3AC/AB", "cycle": "M", "label": "은행 신용카드대출 연체율", "group": "burden", "start": "200001"},
    {"stat": "901Y054", "item": "MO3AA/AB", "cycle": "M", "label": "은행 기업대출 연체율",     "group": "burden", "start": "200001"},
    {"stat": "901Y054", "item": "MO3AB/AB", "cycle": "A", "label": "은행 가계대출 연체율 (연간)", "group": "burden", "start": "1998"},
    {"stat": "121Y006", "item": "BECBLA03",   "cycle": "M", "label": "가계대출 금리 (신규)",   "group": "burden", "start": "199601"},
    {"stat": "121Y006", "item": "BECBLA0302", "cycle": "M", "label": "주담대 금리 (신규)",     "group": "burden", "start": "200101"},
    {"stat": "121Y015", "item": "BECBLB0202", "cycle": "M", "label": "가계대출 금리 (잔액)",   "group": "burden", "start": "200101"},
    {"stat": "151Y002", "item": "11A0000",    "cycle": "M", "label": "비은행 가계대출 잔액",   "group": "burden", "start": "200301"},
    {"stat": "151Y002", "item": "1111000",    "cycle": "M", "label": "예금은행 가계대출 잔액", "group": "burden", "start": "200301"},
    {"stat": "151Y001", "item": "11A0000",    "cycle": "Q", "label": "비은행 가계대출 (분기)", "group": "burden", "start": "2002Q1"},
    {"stat": "141Y005", "item": "R5AB00/X00", "cycle": "M", "label": "지역별 가계 연체율 전국 (1M+)", "group": "burden", "start": "201901"},
]


def _summ(obs: list[tuple[date, float]]) -> dict:
    if not obs:
        return {"n": 0}
    obs = sorted(obs)
    return {
        "n": len(obs),
        "first": obs[0][0].isoformat(),
        "last": obs[-1][0].isoformat(),
        "latest": round(obs[-1][1], 4),
        "years": round((obs[-1][0] - obs[0][0]).days / 365.25, 1),
        "stale_days": (date.today() - obs[-1][0]).days,
    }


def _status(s: dict) -> str:
    if s.get("n", 0) == 0:
        return "empty"
    return "ok"


def _check_fred(get_fred) -> list[dict]:
    out = []
    for spec in FRED_KR:
        row = {"source": "fred", **spec}
        try:
            obs = get_fred(spec["id"], "1960-01-01")
            s = _summ(obs)
            row.update(s, status=_status(s))
        except Exception as exc:  # noqa: BLE001
            row.update(status="error", error=str(exc)[:160])
        out.append(row)
    return out


def _check_yf(get_yf) -> list[dict]:
    out = []
    for spec in YF_KR:
        row = {"source": "yahoo", **spec}
        try:
            obs = get_yf(spec["id"], "1990-01-01")
            s = _summ(obs)
            row.update(s, status=_status(s))
        except Exception as exc:  # noqa: BLE001
            row.update(status="error", error=str(exc)[:160])
        out.append(row)
    return out


def _check_pykrx() -> list[dict]:
    """KRX(pykrx): KOSPI 시가총액·PER·PBR. Actions(미국 IP)·KRX 로그인 정책에 막힐 수 있어 점검 대상."""
    rows = [
        {"source": "pykrx", "id": "KOSPI_PER_PBR", "label": "KOSPI PER·PBR (KRX)", "group": "equity"},
        {"source": "pykrx", "id": "KOSPI_MCAP",    "label": "KOSPI 시가총액 (KRX)", "group": "equity"},
    ]
    try:
        from pykrx import stock  # type: ignore
    except Exception as exc:  # noqa: BLE001
        for r in rows:
            r.update(status="not_installed", error=str(exc)[:160])
        return rows

    end = date.today().strftime("%Y%m%d")
    # 1) 지수 PER·PBR (월말 표본으로 이력 길이 확인)
    try:
        # pykrx 최신판은 freq 인자가 없다 → 일별로 받고 월말만 남긴다
        df = stock.get_index_fundamental("20000101", end, "1001")
        obs = []
        if df is not None and len(df):
            col = "PER" if "PER" in df.columns else df.columns[-1]
            last_by_month = {}
            for ts, r in df.iterrows():
                v = r.get(col)
                if v == v and v:
                    last_by_month[(ts.year, ts.month)] = (ts.date(), float(v))
            obs = list(last_by_month.values())
        s = _summ(obs)
        rows[0].update(s, status=_status(s), columns=list(map(str, getattr(df, "columns", []))))
    except Exception as exc:  # noqa: BLE001
        rows[0].update(status="error", error=str(exc)[:160])
    # 2) 시가총액: 최근 영업일 하루치 합계만 (전 종목 이력은 무거우므로 2단계에서)
    try:
        d = date.today()
        total, got = None, None
        last_err = None
        for _ in range(10):
            ds = d.strftime("%Y%m%d")
            try:
                df = stock.get_market_cap(ds, market="KOSPI")
            except Exception as exc:  # noqa: BLE001  KRX 가 빈 응답을 주면 pykrx 내부에서 KeyError
                df, last_err = None, str(exc)[:120]
            if df is not None and len(df) and "시가총액" in df.columns:
                total, got = float(df["시가총액"].sum()), d
                break
            d -= timedelta(days=1)
        if not total and last_err:
            rows[1]["error"] = "KRX 빈 응답 (로그인 정책·IP 차단 추정): " + last_err
        if total:
            rows[1].update(status="ok", n=1, last=got.isoformat(), latest=round(total / 1e12, 1),
                           unit="조원")
        else:
            rows[1].update(status="empty", n=0)
    except Exception as exc:  # noqa: BLE001
        rows[1].update(status="error", error=str(exc)[:160])
    return rows


# ── 키 필요 출처 ────────────────────────────────────────────────
def _ecos(http_get, key: str) -> list[dict]:
    out = []
    today = date.today()
    for spec in ECOS_SERIES:
        row = {"source": "ecos", "id": f"{spec['stat']}/{spec['cycle']}/{spec['item']}", "label": spec["label"],
               "group": spec["group"]}
        cyc = spec["cycle"]
        start = spec.get("start") or {"D": "20000101", "M": "200001", "Q": "2000Q1", "A": "1980"}[cyc]
        end = {"D": today.strftime("%Y%m%d"), "M": today.strftime("%Y%m"),
               "Q": f"{today.year}Q4", "A": str(today.year)}[cyc]
        url = (f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/100000/"
               f"{spec['stat']}/{cyc}/{start}/{end}/{spec['item']}")
        try:
            body = http_get(url)
            if body is None:
                row.update(status="fetch_failed")
            else:
                js = json.loads(body)
                rows = (js.get("StatisticSearch") or {}).get("row") or []
                obs = []
                for r in rows:
                    t = r.get("TIME", "")
                    try:
                        if cyc == "D":
                            d = datetime.strptime(t, "%Y%m%d").date()
                        elif cyc == "M":
                            d = datetime.strptime(t, "%Y%m").date()
                        elif cyc == "A":
                            d = date(int(t[:4]), 12, 31)
                        else:
                            d = date(int(t[:4]), (int(t[-1]) - 1) * 3 + 1, 1)
                        obs.append((d, float(r["DATA_VALUE"])))
                    except (ValueError, KeyError):
                        continue
                s = _summ(obs)
                row.update(s, status=_status(s))
                if not rows:
                    row["api_msg"] = str(js.get("RESULT") or js)[:160]
        except Exception as exc:  # noqa: BLE001
            row.update(status="error", error=str(exc)[:160])
        out.append(row)
    return out


def _ping(http_get, source: str, url: str, label: str) -> dict:
    """키가 통하는지만 본다 (통계표 ID 는 키 발급 후 목록 조회로 확정)."""
    row = {"source": source, "id": "ping", "label": label, "group": "housing"}
    try:
        body = http_get(url)
        if body is None:
            row.update(status="fetch_failed")
        else:
            row.update(status="reachable", sample=body[:200])
    except Exception as exc:  # noqa: BLE001
        row.update(status="error", error=str(exc)[:160])
    return row


# ── 통계표 찾기 (키 연결 후 1회성 탐색, 결과는 diag["catalog"]) ─────────
RONE_KW = ["매매가격지수", "전세가격지수", "매매가격 대비 전세가격", "전세가율", "거래현황", "거래량", "미분양"]
ECOS_KW = ["주식", "시가총액", "신용융자", "예탁금", "주가", "가계신용", "가계대출", "주택담보", "주택가격", "소비자물가", "국내총생산", "명목"]
# 2026-12-18 부채 부담·레버리지 점검용 키워드 (대출금리·대출행태서베이·자금순환·연체 등)
ECOS_KW2 = ["대출금리", "가중평균", "대출행태", "서베이", "자금순환", "금융자산", "금융부채", "처분가능", "연체", "신용카드", "업권별"]
# BIS 부채상환비율(DSR): 가계(H)·비금융기업(N)·민간(P). 키 불필요, 두 API 버전을 모두 시도
BIS_DSR = {"H": "가계 DSR", "N": "비금융기업 DSR", "P": "민간 DSR"}

KOSIS_TERMS = ["미분양주택현황", "가계금융복지조사 가구소득", "주택가격 대비 소득", "아파트 실거래가격지수"]

RONE_PICK = {
    "T237973129847263": "미분양주택현황(월)",
}

# R-ONE 실제 수집 대상 (2026-12-16 탐색으로 CLS_ID 확인). (통계표, CLS_ID, ITM_ID, 이름, 지역)
RONE_SERIES = [
    ("A_2024_00045", 500001, None,   "아파트 매매가격지수", "전국"),
    ("A_2024_00045", 500008, None,   "아파트 매매가격지수", "서울"),
    ("A_2024_00050", 500001, None,   "아파트 전세가격지수", "전국"),
    ("A_2024_00050", 500008, None,   "아파트 전세가격지수", "서울"),
    ("A_2024_00072", 500001, None,   "아파트 매매가 대비 전세가(%)", "전국"),
    ("A_2024_00072", 500008, None,   "아파트 매매가 대비 전세가(%)", "서울"),
    ("A_2024_00554", 500001, 100001, "아파트 매매거래(호수)", "전국"),
    ("A_2024_00554", 500002, 100001, "아파트 매매거래(호수)", "서울"),
    ("T237973129847263", 50266, None, "미분양주택(호)", "전국"),   # 2000-12~
    ("T237973129847263", 50018, None, "미분양주택(호)", "서울"),
]


def _get(http_get, url, timeout=60):
    try:
        return http_get(url, timeout=timeout)
    except TypeError:
        return http_get(url)


def _rone_rows(http_get, key, sid, page=1, size=1000, cycle="MM", **flt):
    p = {"KEY": key, "Type": "json", "pIndex": page, "pSize": size, "STATBL_ID": sid, **flt}
    if cycle:
        p["DTACYCLE_CD"] = cycle
    url = f"https://www.reb.or.kr/r-one/openapi/SttsApiTblData.do?{urllib.parse.urlencode(p)}"
    body = None
    for _ in range(2):  # 간헐적 무응답 → 1회 재시도
        body = _get(http_get, url)
        if body:
            break
    js = json.loads(body or "{}").get("SttsApiTblData") or []
    head = next((b["head"] for b in js if "head" in b), [])
    rows = next((b["row"] for b in js if "row" in b), [])
    total = next((h.get("list_total_count") for h in head if "list_total_count" in h), None)
    return total, rows, (body or "<none>")[:200]


def _rone_probe(http_get, key: str) -> dict:
    """미분양 표 구조: 지역(CLS)·항목(ITM)·그룹(GRP) 이름과 ID."""
    res = {}
    for sid, nm in RONE_PICK.items():
        info = {"name": nm}
        try:
            total, rows, raw = _rone_rows(http_get, key, sid)
            if not rows:
                total, rows, raw = _rone_rows(http_get, key, sid, cycle=None)
                info["no_cycle_param"] = True
            info["total"] = total
            info["cls"] = sorted({(r.get("CLS_ID"), r.get("CLS_FULLNM") or r.get("CLS_NM")) for r in rows},
                                 key=lambda x: str(x))[:80]
            info["grp"] = sorted({(r.get("GRP_ID"), r.get("GRP_FULLNM") or r.get("GRP_NM")) for r in rows},
                                 key=lambda x: str(x))[:30]
            info["items"] = sorted({(r.get("ITM_ID"), r.get("ITM_FULLNM") or r.get("ITM_NM")) for r in rows},
                                   key=lambda x: str(x))[:30]
            t = sorted({r.get("WRTTIME_IDTFR_ID") or "" for r in rows})
            info["time_in_page"] = [t[0], t[-1]] if t else []
            info["sample"] = rows[:3]
            if not rows:
                info["raw"] = raw
        except Exception as exc:  # noqa: BLE001
            info["error"] = str(exc)[:160]
        res[sid] = info
    return res


def _rone_series(http_get, key: str) -> list[dict]:
    out = []
    for sid, cls_id, itm_id, label, region in RONE_SERIES:
        row = {"source": "rone", "id": f"{sid}/{cls_id}" + (f"/{itm_id}" if itm_id else ""),
               "label": f"{label} · {region}", "group": "housing", "region": region}
        try:
            flt = {"CLS_ID": cls_id}
            if itm_id:
                flt["ITM_ID"] = itm_id
            total, rows, raw = _rone_rows(http_get, key, sid, **flt)
            obs = []
            for r in rows:
                if itm_id and r.get("ITM_ID") not in (itm_id, str(itm_id)):
                    continue
                t, v = r.get("WRTTIME_IDTFR_ID") or "", r.get("DTA_VAL")
                try:
                    obs.append((date(int(t[:4]), int(t[4:6]), 1), float(v)))
                except (ValueError, TypeError):
                    continue
            s = _summ(obs)
            row.update(s, status=_status(s), api_total=total)
            if not rows:
                row["raw"] = raw
        except Exception as exc:  # noqa: BLE001
            row.update(status="error", error=str(exc)[:160])
        out.append(row)
    return out


ECOS_ITEM_TABLES = ["901Y014", "802Y001", "151Y005", "200Y105"]


def _ecos_items(http_get, key: str) -> dict:
    """ECOS 통계표의 항목 코드 목록 (시가총액·거래대금·주택담보대출·명목 GDP 항목 찾기)."""
    res = {}
    for stat in ECOS_ITEM_TABLES:
        body = _get(http_get, f"https://ecos.bok.or.kr/api/StatisticItemList/{key}/json/kr/1/300/{stat}", 60)
        try:
            rows = (json.loads(body or "{}").get("StatisticItemList") or {}).get("row") or []
            res[stat] = [{"grp": r.get("GRP_NAME"), "code": r.get("ITEM_CODE"), "name": r.get("ITEM_NAME"),
                          "cycle": r.get("CYCLE"), "start": r.get("START_TIME"), "end": r.get("END_TIME"),
                          "unit": r.get("UNIT_NAME")} for r in rows][:120]
            if not rows:
                res[stat] = [{"raw": (body or "<none>")[:200]}]
        except Exception as exc:  # noqa: BLE001
            res[stat] = [{"error": str(exc)[:120]}]
    return res

def _bis_dsr(http_get) -> dict:
    out = {}
    for sec, nm in BIS_DSR.items():
        tried = []
        for url in (f"https://stats.bis.org/api/v1/data/WS_DSR/Q.KR.{sec}/all?format=csv",
                    f"https://stats.bis.org/api/v2/data/dataflow/BIS/WS_DSR/1.0/Q.KR.{sec}?format=csv"):
            body = _get(http_get, url, 60)
            lines = [ln for ln in (body or "").splitlines() if ln.strip()]
            tried.append({"url": url.split("stats.bis.org")[1], "lines": len(lines), "head": (body or "<none>")[:200]})
            if len(lines) > 2:
                hdr = [h.strip('"') for h in lines[0].split(",")]
                ti = next((i for i, h in enumerate(hdr) if h.upper() in ("TIME_PERIOD", "TIME")), None)
                vi = next((i for i, h in enumerate(hdr) if h.upper() in ("OBS_VALUE", "VALUE")), None)
                obs = []
                for ln in lines[1:]:
                    c = [x.strip('"') for x in ln.split(",")]
                    try:
                        obs.append((c[ti], float(c[vi])))
                    except (TypeError, ValueError, IndexError):
                        continue
                if obs:
                    obs.sort()
                    out[sec] = {"name": nm, "status": "ok", "n": len(obs), "first": obs[0][0], "last": obs[-1][0],
                                "latest": obs[-1][1], "tail": obs[-6:]}
                    break
        out.setdefault(sec, {"name": nm, "status": "fail", "tried": tried})
    return out


def _ecos_burden(http_get, key: str, table_rows: list) -> dict:
    """새 키워드에 걸린 ECOS 통계표와 그 항목 목록(최대 16개 표, 자금순환·서베이·카드 우선, 연간 제외)."""
    hits = [r for r in table_rows if any(k in (r.get("STAT_NAME") or "") for k in ECOS_KW2)]
    res = {"matches": [{"id": r.get("STAT_CODE"), "name": r.get("STAT_NAME"), "cycle": r.get("CYCLE"),
                        "searchable": r.get("SRCH_YN")} for r in hits]}
    items = {}
    want = ["281Y002", "514Y001", "514Y002", "601Y003"]
    srch = [h for h in hits if h.get("SRCH_YN") == "Y"]
    srch = [h for h in srch if h.get("STAT_CODE") in want] + [h for h in srch if h.get("STAT_CODE") not in want]
    for r in srch[:16]:
        stat = r.get("STAT_CODE")
        body = _get(http_get, f"https://ecos.bok.or.kr/api/StatisticItemList/{key}/json/kr/1/300/{stat}", 60)
        try:
            rows = (json.loads(body or "{}").get("StatisticItemList") or {}).get("row") or []
            items[stat] = [{"grp": x.get("GRP_NAME"), "code": x.get("ITEM_CODE"), "name": x.get("ITEM_NAME"),
                            "cycle": x.get("CYCLE"), "start": x.get("START_TIME"), "end": x.get("END_TIME"),
                            "unit": x.get("UNIT_NAME")} for x in rows if x.get("CYCLE") != "A"][:300]
        except Exception as exc:  # noqa: BLE001
            items[stat] = [{"error": str(exc)[:120]}]
    res["items"] = items
    return res


def _catalog(http_get, env) -> dict:
    out: dict = {}
    key = env.get("REB_API_KEY", "").strip()
    if key:
        found, total = [], None
        for page in range(1, 4):
            q = urllib.parse.urlencode({"KEY": key, "Type": "json", "pIndex": page, "pSize": 1000})
            body = http_get(f"https://www.reb.or.kr/r-one/openapi/SttsApiTbl.do?{q}")
            if not body:
                break
            try:
                js = json.loads(body).get("SttsApiTbl") or []
                rows = next((b["row"] for b in js if "row" in b), [])
            except Exception:  # noqa: BLE001
                break
            if total is None:
                total = 0
            total += len(rows)
            for r in rows:
                nm = r.get("STATBL_NM", "")
                if any(k in nm for k in RONE_KW):
                    found.append({"id": r.get("STATBL_ID"), "name": nm, "cycle": r.get("DTACYCLE_CD")})
            if len(rows) < 1000:
                break
        out["rone"] = {"scanned": total, "matches": len(found)}
    key = env.get("ECOS_API_KEY", "").strip()
    if key:
        body = _get(http_get, f"https://ecos.bok.or.kr/api/StatisticTableList/{key}/json/kr/1/1000", 90)
        found, total = [], None
        out["ecos_raw"] = (body or "<none>")[:300]
        try:
            rows = (json.loads(body or "{}").get("StatisticTableList") or {}).get("row") or []
            total = len(rows)
            for r in rows:
                nm = r.get("STAT_NAME", "")
                if any(k in nm for k in ECOS_KW):
                    found.append({"id": r.get("STAT_CODE"), "name": nm, "cycle": r.get("CYCLE"),
                                  "searchable": r.get("SRCH_YN")})
        except Exception as exc:  # noqa: BLE001
            found.append({"error": str(exc)[:120]})
        out["ecos"] = {"scanned": total, "matches": found}
        out["ecos_items"] = _ecos_items(http_get, key)
        try:
            out["ecos_burden"] = _ecos_burden(http_get, key, rows)
        except Exception as exc:  # noqa: BLE001
            out["ecos_burden"] = {"error": str(exc)[:160]}
    key = env.get("KOSIS_API_KEY", "").strip()
    if key:
        res = {}
        for term in KOSIS_TERMS:
            q = urllib.parse.urlencode({"method": "getList", "apiKey": key, "searchNm": term,
                                        "format": "json", "jsonVD": "Y", "resultCount": 15})
            body = http_get(f"https://kosis.kr/openapi/statisticsSearch.do?{q}")
            out.setdefault("kosis_raw", {})[term] = (body or "<none>")[:300]
            try:
                rows = json.loads(body or "[]")
                if isinstance(rows, dict):
                    res[term] = [{"msg": str(rows)[:160]}]
                    continue
                res[term] = [{k: (str(v)[:80]) for k, v in r.items()
                              if k in ("ORG_ID", "ORG_NM", "TBL_ID", "TBL_NM", "STAT_ID", "STAT_NM",
                                       "STRT_PRD_DE", "END_PRD_DE", "PRD_SE")} for r in rows[:15]]
            except Exception as exc:  # noqa: BLE001
                res[term] = [{"error": str(exc)[:120], "raw": (body or "")[:120]}]
        out["kosis"] = res
    return out


def build_korea_diag(get_fred, get_yf, http_get, env=os.environ) -> dict:
    series: list[dict] = []
    series += _check_fred(get_fred)
    series += _check_yf(get_yf)
    series += _check_pykrx()

    sources = {"fred": {"name": "FRED (BIS·IMF·OECD)", "status": "key_ok" if env.get("FRED_API_KEY") else "no_key"},
               "yahoo": {"name": "Yahoo Finance", "status": "no_key_needed"},
               "pykrx": {"name": "KRX (pykrx)", "status": "no_key_needed"}}
    for k, meta in KEYED_SOURCES.items():
        key = env.get(meta["env"], "").strip()
        sources[k] = {"name": meta["name"], "env": meta["env"], "status": "key_set" if key else "no_key"}
        if not key:
            continue
        if k == "ecos":
            series += _ecos(http_get, key)
        elif k == "rone":
            series += _rone_series(http_get, key)
        elif k == "kosis":
            q = urllib.parse.urlencode({"method": "getList", "apiKey": key, "vwCd": "MT_ZTITLE",
                                        "parentListId": "", "format": "json", "jsonVD": "Y"})
            series.append(_ping(http_get, "kosis", f"https://kosis.kr/openapi/statisticsList.do?{q}",
                                "KOSIS 통계 목록"))
        elif k == "datagokr":
            ym = (date.today().replace(day=1) - timedelta(days=1)).strftime("%Y%m")
            q = urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": "11110", "DEAL_YMD": ym,
                                        "numOfRows": 5, "pageNo": 1})
            series.append(_ping(http_get, "datagokr",
                                "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade?" + q,
                                "아파트 실거래가 (서울 종로구, 전월)"))

    summary = {}
    for r in series:
        g = summary.setdefault(r["source"], {"ok": 0, "total": 0})
        g["total"] += 1
        if r.get("status") in ("ok", "reachable"):
            g["ok"] += 1

    out = {
        "generated": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stage": "1 · 데이터 점검 (화면·점수 없음)",
        "sources": sources,
        "summary": summary,
        "series": series,
    }
    try:
        out["bis_dsr"] = _bis_dsr(http_get)
    except Exception as exc:  # noqa: BLE001
        out["bis_dsr"] = {"error": str(exc)[:160]}
    try:
        out["catalog"] = _catalog(http_get, env)
    except Exception as exc:  # noqa: BLE001
        out["catalog"] = {"error": str(exc)[:160]}
    # 응답 본문·오류 문구에 키가 섞여 공개 저장소에 올라가지 않도록 가린다
    txt = json.dumps(out, ensure_ascii=False)
    for meta in KEYED_SOURCES.values():
        key = env.get(meta["env"], "").strip()
        if key:
            txt = txt.replace(key, "***")
    return json.loads(txt)


# ════════════════════════════════════════════════════════════════
# 🇰🇷 2단계: 관찰 탭 데이터 (docs/data/korea.json, 점수 없음)
# ════════════════════════════════════════════════════════════════
def _ecos_obs(http_get, key, stat, cycle, item, start):
    today = date.today()
    end = {"D": today.strftime("%Y%m%d"), "M": today.strftime("%Y%m"),
           "Q": f"{today.year}Q4", "A": str(today.year)}[cycle]
    url = (f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/100000/"
           f"{stat}/{cycle}/{start}/{end}/{item}")
    body = _get(http_get, url, 60)
    rows = (json.loads(body or "{}").get("StatisticSearch") or {}).get("row") or []
    out = {}
    for r in rows:
        t = r.get("TIME", "")
        try:
            if cycle == "D":
                d = datetime.strptime(t, "%Y%m%d").date()
            elif cycle == "M":
                d = datetime.strptime(t, "%Y%m").date()
            elif cycle == "Q":
                d = date(int(t[:4]), (int(t[-1]) - 1) * 3 + 1, 1)
            else:
                d = date(int(t[:4]), 12, 1)
            out[d] = float(r["DATA_VALUE"])
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _rone_obs(http_get, key, sid, cls_id, itm_id=None):
    flt = {"CLS_ID": cls_id}
    if itm_id:
        flt["ITM_ID"] = itm_id
    _, rows, _ = _rone_rows(http_get, key, sid, **flt)
    out = {}
    for r in rows:
        if itm_id and r.get("ITM_ID") not in (itm_id, str(itm_id)):
            continue
        t = r.get("WRTTIME_IDTFR_ID") or ""
        try:
            out[date(int(t[:4]), int(t[4:6]), 1)] = float(r.get("DTA_VAL"))
        except (ValueError, TypeError):
            continue
    return out


def _pct(series: dict, value) -> float | None:
    vals = [v for v in series.values() if v is not None]
    if value is None or len(vals) < 12:
        return None
    return round(sum(1 for v in vals if v <= value) / len(vals) * 100, 0)


def _yoy(series: dict) -> dict:
    out = {}
    for d, v in series.items():
        prev = series.get(date(d.year - 1, d.month, 1))
        if prev:
            out[d] = round((v / prev - 1) * 100, 2)
    return out


def _last(series: dict):
    if not series:
        return None, None
    d = max(series)
    return d.isoformat(), series[d]


def _ser(series: dict, nd=2) -> list:
    return [[d.isoformat()[:10], round(v, nd)] for d, v in sorted(series.items())]


def _equity_frame(mcap: dict, per: dict, buff: dict) -> dict:
    """버핏지표 분해: 버핏 = PER × (상장사 이익 ÷ GDP). 이익은 시총 ÷ PER 로 역산(12개월 실적 기준).
    정규화 PER(한국판 CAPE) = 시총 ÷ 최근 60개월 평균 이익(명목). '읽는 틀' 판정은 각 지표 자기 이력 백분위."""
    ks = sorted(k for k in set(mcap) & set(per) if per[k] and per[k] > 0)
    earn = {k: mcap[k] / per[k] for k in ks}
    eg = {k: buff[k] / per[k] for k in ks if k in buff}
    cape = {}
    for i, k in enumerate(ks):
        win = [earn[x] for x in ks[max(0, i - 59):i + 1]]
        if len(win) >= 60:
            cape[k] = mcap[k] / (sum(win) / len(win))

    def lv(p):
        return None if p is None else "높음" if p >= 70 else "낮음" if p <= 30 else "중간"

    b_d, b_v = _last(buff)
    p_d, p_v = _last(per)
    c_d, c_v = _last(cape)
    e_d, e_v = _last(eg)
    bp, pp, cp, ep = _pct(buff, b_v), _pct(per, p_v), _pct(cape, c_v), _pct(eg, e_v)
    B, P, Cc = lv(bp), lv(pp), lv(cp)
    rows = [
        {"key": "multiple", "b": "높음", "p": "높음", "c": "높음", "name": "전형적 거품 (멀티플 과열)",
         "text": "이익보다 가격이 앞서 간 상태. 이익이 유지돼도 배수가 내려오면 조정"},
        {"key": "peak_earn", "b": "높음", "p": "낮음", "c": "높음", "name": "이익 정점 의존형",
         "text": "지금 이익 기준으론 싸지만 평균 이익 기준으론 비쌈. 위험은 이익이 평균으로 돌아오는 것"},
        {"key": "structural", "b": "높음", "p": "낮음", "c": "낮음", "name": "구조적 이익 증가",
         "text": "평균 이익 기준으로도 비싸지 않음. 이익 체질이 바뀌었을 가능성"},
        {"key": "calm", "b": "중간·낮음", "p": "—", "c": "—", "name": "과열 신호 없음",
         "text": "경제 규모 대비 시장이 크지 않음"},
    ]
    cur = None
    if B in ("중간", "낮음"):
        cur = "calm"
    elif B == "높음":
        for r in rows[:3]:
            if P == r["p"] and Cc == r["c"]:
                cur = r["key"]
        if cur is None and Cc == "높음":
            cur = "peak_earn" if P != "높음" else "multiple"
    return {
        "series": {"earn_gdp": _ser(eg, 1), "cape5": _ser(cape, 1), "earn": _ser(earn, 0)},
        "now": {"buffett": {"date": b_d, "value": b_v and round(b_v, 1), "pct": bp, "lv": B},
                "per": {"date": p_d, "value": p_v, "pct": pp, "lv": P},
                "cape5": {"date": c_d, "value": c_v and round(c_v, 1), "pct": cp, "lv": Cc,
                          "since": min(cape).isoformat()[:7] if cape else None},
                "earn_gdp": {"date": e_d, "value": e_v and round(e_v, 1), "pct": ep}},
        "rows": rows, "current": cur,
    }



# ── ④ 부채 부담 (2026-12-18 점검 PR #64 로 확인한 코드) ─────────────
BIS_DSR_URLS = [
    "https://stats.bis.org/api/v1/data/WS_DSR/Q.KR.{sec}/all?format=csv",
    "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_DSR/1.0/Q.KR.{sec}?format=csv",
    "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_DSR/1.0/Q.KR.{sec}/all?format=csv",
    "https://stats.bis.org/api/v1/data/BIS,WS_DSR,1.0/Q.KR.{sec}/all?format=csv",
]
DSR_DIAG: dict = {}


def _status_of(url: str) -> str:
    """http_get 이 None 을 돌려줬을 때 원인(HTTP 코드·오류)만 다시 확인한다."""
    import urllib.request
    import urllib.error
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return f"200 ({len(r.read())} bytes)"
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return str(e)[:80]


def _bis_dsr_obs(http_get, sec: str) -> dict:
    """BIS 부채상환비율(DSR) 분기. sec: H 가계, N 비금융기업, P 민간.
    2026-12-23 부터 0건 → 시도한 주소별 결과를 DSR_DIAG 에 남기고 notes 로 노출한다."""
    tried = DSR_DIAG.setdefault(sec, [])
    for tmpl in BIS_DSR_URLS:
        url = tmpl.format(sec=sec)
        body = _get(http_get, url, 60)
        lines = [ln for ln in (body or "").splitlines() if ln.strip()]
        rec = {"url": url.split("stats.bis.org")[1], "lines": len(lines)}
        if body is None:
            rec["status"] = _status_of(url)
        elif len(lines) <= 2:
            rec["head"] = body[:160]
        tried.append(rec)
        if len(lines) <= 2:
            continue
        hdr = [h.strip('"') for h in lines[0].split(",")]
        ti = next((i for i, h in enumerate(hdr) if h.upper() in ("TIME_PERIOD", "TIME")), None)
        vi = next((i for i, h in enumerate(hdr) if h.upper() in ("OBS_VALUE", "VALUE")), None)
        if ti is None or vi is None:
            rec["head"] = lines[0][:160]
            continue
        out = {}
        for ln in lines[1:]:
            c = [x.strip('"') for x in ln.split(",")]
            try:
                t = c[ti]
                out[date(int(t[:4]), (int(t[-1]) - 1) * 3 + 1, 1)] = float(c[vi])
            except (TypeError, ValueError, IndexError):
                continue
        if out:
            rec["n"] = len(out)
            return out
    return {}


def _ecos_try(http_get, key, stat, cycle, items: list, start):
    """다차원 표는 항목 순서가 표마다 달라서, 데이터가 나오는 순서를 쓴다."""
    for it in items:
        obs = _ecos_obs(http_get, key, stat, cycle, it, start)
        if obs:
            return obs
    return {}


def _chg(series: dict, months=12):
    if not series:
        return None
    d = max(series)
    back = date(d.year - months // 12, d.month, 1)
    prev = [x for x in series if x <= back]
    return None if not prev else round(series[d] - series[max(prev)], 2)


BURDEN_ROWS = [
    # (key, 이름, 해석)
    ("stack",   "쌓임",  "빚의 크기 · 가계신용/GDP"),
    ("burden",  "부담",  "갚는 데 드는 몫 · 가계 DSR·대출금리"),
    ("tighten", "조임",  "은행이 보는 위험 · 대출행태서베이"),
    ("arrears", "연체",  "실제로 못 갚는 몫 · 가계·카드 연체율"),
]


def _burden_frame(S: dict) -> dict:
    """쌓임 → 부담 → 조임 → 연체 순서로 번지는지 본다 (관찰용, 점수 없음)."""
    def st(series, nd=2, up_bad=True):
        d, v = _last(series)
        c = _chg(series)
        p = _pct(series, v)
        lv = None if p is None else ("높음" if p >= 70 else "낮음" if p <= 30 else "중간")
        trend = None if c is None else ("상승" if c > 0 else "하락" if c < 0 else "보합")
        return {"date": d, "value": None if v is None else round(v, nd), "pct": p, "lv": lv, "chg1y": c, "trend": trend}

    now = {
        "stack":   st(S.get("bis_hh", {}), 1),
        "burden":  st(S.get("dsr_hh", {}), 1),
        "rate":    st(S.get("rate_hh_new", {}), 2),
        "tighten": st(S.get("svy_risk_hh", {}), 0),
        "attitude": st(S.get("svy_att_hh", {}), 0),
        "arrears": st(S.get("arr_hh", {}), 2),
        "arr_card": st(S.get("arr_card", {}), 2),
        "arr_corp": st(S.get("arr_corp", {}), 2),
    }
    up = lambda k: (now[k]["chg1y"] or 0) > 0  # noqa: E731
    b_up = up("burden") or up("rate")
    a_up = up("arrears") or up("arr_card")
    t_up = (now["tighten"]["value"] or 0) > 0
    if b_up and a_up:
        key = "spread"
    elif a_up:
        key = "arrears_only"
    elif b_up or t_up:
        key = "pre"
    else:
        key = "easing"
    verdicts = {
        "spread": ("부담이 연체로 번지는 중", "DSR·금리가 오르고 연체율도 1년 전보다 높습니다. 다음은 비은행·카드 쪽 확산 여부."),
        "arrears_only": ("부담은 안정, 연체만 상승", "갚는 몫은 늘지 않았는데 연체가 오릅니다. 소득 쪽(경기) 약화 신호일 수 있음."),
        "pre": ("부담 상승, 아직 연체 전", "DSR·금리 또는 은행의 위험 인식이 올라가는 단계. 연체는 보통 몇 분기 늦게 따라옴."),
        "easing": ("빚은 쌓였지만 부담은 완화", "잔고 수준과 별개로 DSR·금리·연체가 1년 전보다 낮거나 같습니다."),
    }
    why = []
    for k, nm in [("burden", "가계 DSR"), ("rate", "가계대출 금리"), ("arrears", "가계 연체율"), ("arr_card", "카드 연체율")]:
        c = now[k]["chg1y"]
        if c is not None:
            why.append(f"{nm} 1년 {'+' if c > 0 else ''}{c:g}{'%p' if k != 'tighten' else ''}")
    if now["tighten"]["value"] is not None:
        why.append(f"서베이 가계 신용위험 {now['tighten']['value']:+g} ({'위험 증가' if now['tighten']['value'] > 0 else '위험 감소'} 응답 우세)")
    missing = [nm for k, nm in [("stack", "가계신용/GDP"), ("burden", "가계 DSR"), ("rate", "대출금리"),
                                ("tighten", "서베이"), ("arrears", "연체율")] if now[k]["value"] is None]
    name, text = verdicts[key]
    if len(missing) >= 3:
        name, text = "판정 보류", f"{', '.join(missing)} 자료가 없어 판정하지 않습니다."
    elif missing:  # 감사 B4: 빠진 칸이 있으면 판정이 불완전하다는 것을 밝힌다
        name += " (자료 부족)"
        text = f"{', '.join(missing)} 자료가 없어 나머지로만 판정했습니다. " + text
    return {"now": now, "current": key, "name": name, "text": text, "why": why, "missing": missing,
            "steps": [list(r) for r in BURDEN_ROWS]}


def build_korea(get_fred, http_get, env=os.environ) -> dict:
    ek = env.get("ECOS_API_KEY", "").strip()
    rk = env.get("REB_API_KEY", "").strip()
    S, notes = {}, []

    def safe(name, fn):
        try:
            S[name] = fn() or {}
        except Exception as exc:  # noqa: BLE001
            S[name] = {}
            notes.append(f"{name}: {str(exc)[:80]}")

    # ── ECOS ──
    if ek:
        safe("mcap_m", lambda: {d: v / 1e9 for d, v in _ecos_obs(http_get, ek, "901Y014", "M", "1040000", "200001").items()})  # 천원→조원
        safe("mcap_a", lambda: {d: v / 1e9 for d, v in _ecos_obs(http_get, ek, "901Y014", "A", "1040000", "1980").items()})
        safe("per", lambda: _ecos_obs(http_get, ek, "901Y014", "M", "1110000", "200001"))
        safe("dy", lambda: _ecos_obs(http_get, ek, "901Y014", "M", "1100000", "200001"))
        safe("turn", lambda: _ecos_obs(http_get, ek, "901Y014", "M", "1090000", "200001"))
        safe("gdp_q", lambda: {d: v / 1e3 for d, v in _ecos_obs(http_get, ek, "200Y105", "Q", "1400", "1980Q1").items()})  # 십억원→조원
        safe("ktb3", lambda: _ecos_obs(http_get, ek, "817Y002", "D", "010200000", "20000101"))
        safe("aa3", lambda: _ecos_obs(http_get, ek, "817Y002", "D", "010300000", "20000101"))
        safe("hh_credit", lambda: {d: v / 1e3 for d, v in _ecos_obs(http_get, ek, "151Y001", "Q", "1000000", "2002Q1").items()})  # 십억원→조원
        safe("mort", lambda: {d: v / 1e3 for d, v in _ecos_obs(http_get, ek, "151Y005", "M", "11100A0", "200001").items()})
        safe("jeonse_loan", lambda: {d: v / 1e3 for d, v in _ecos_obs(http_get, ek, "151Y005", "M", "1120094", "201501").items()})
        # ④ 부채 부담
        safe("rate_hh_new", lambda: _ecos_obs(http_get, ek, "121Y006", "M", "BECBLA03", "199601"))
        safe("rate_mort_new", lambda: _ecos_obs(http_get, ek, "121Y006", "M", "BECBLA0302", "200101"))
        safe("rate_hh_bal", lambda: _ecos_obs(http_get, ek, "121Y015", "M", "BECBLB0202", "200101"))
        safe("arr_hh", lambda: _ecos_obs(http_get, ek, "901Y054", "M", "MO3AB/AB", "200001"))
        safe("arr_card", lambda: _ecos_obs(http_get, ek, "901Y054", "M", "MO3AC/AB", "200001"))
        safe("arr_corp", lambda: _ecos_obs(http_get, ek, "901Y054", "M", "MO3AA/AB", "200001"))
        safe("arr_hh_a", lambda: _ecos_obs(http_get, ek, "901Y054", "A", "MO3AB/AB", "1998"))
        safe("loan_bank", lambda: _ecos_obs(http_get, ek, "151Y002", "M", "1111000", "200301"))
        safe("loan_nonbank", lambda: _ecos_obs(http_get, ek, "151Y002", "M", "11A0000", "200301"))
        safe("svy_risk_hh", lambda: _ecos_obs(http_get, ek, "514Y002", "Q", "BB03", "2002Q1"))
        safe("svy_att_hh", lambda: _ecos_obs(http_get, ek, "514Y001", "Q", "AA03", "2002Q1"))
        for nm, acct, al in [("fa_hh", "F00B", "A"), ("fl_hh", "F00B", "L"), ("eq_hh", "F07ZZB", "A")]:
            safe(nm, lambda acct=acct, al=al: _ecos_try(http_get, ek, "281Y002", "Q",
                 [f"S14/{acct}/{al}", f"{acct}/S14/{al}", f"S14/{al}/{acct}", f"{al}/S14/{acct}"], "2008Q4"))
    else:
        notes.append("ECOS_API_KEY 없음")
    # ── R-ONE ──
    if rk:
        for name, sid, cid, itm in [("px_nat", "A_2024_00045", 500001, None), ("px_seo", "A_2024_00045", 500008, None),
                                    ("js_nat", "A_2024_00050", 500001, None), ("js_seo", "A_2024_00050", 500008, None),
                                    ("jr_nat", "A_2024_00072", 500001, None), ("jr_seo", "A_2024_00072", 500008, None),
                                    ("deal_nat", "A_2024_00554", 500001, 100001), ("deal_seo", "A_2024_00554", 500002, 100001),
                                    ("unsold_nat", "T237973129847263", 50266, 10001), ("unsold_seo", "T237973129847263", 50018, 10001)]:
            safe(name, lambda sid=sid, cid=cid, itm=itm: _rone_obs(http_get, rk, sid, cid, itm))
        # 미분양 전국: 표에 '전국' 분류가 없음(CLS 50266 은 2006-12 연말값만) → 시도별 '>계' 합으로 만든다
        if S.get("unsold_seo"):
            try:
                ym = max(S["unsold_seo"]).strftime("%Y%m")
                _, rows, _ = _rone_rows(http_get, rk, "T237973129847263", WRTTIME_IDTFR_ID=ym, ITM_ID=10001)
                sido = sorted({(str(r.get("CLS_ID")), r.get("CLS_FULLNM") or "") for r in rows
                               if (r.get("CLS_FULLNM") or "").endswith(">계")})
                tot, cnt = {}, {}
                for cid, _nm in sido:
                    for d, v in _rone_obs(http_get, rk, "T237973129847263", cid, 10001).items():
                        tot[d] = tot.get(d, 0) + v
                        cnt[d] = cnt.get(d, 0) + 1
                need = max(15, len(sido) - 2)  # 세종(2012~) 등 신설 시도 감안
                nat = {d: v for d, v in tot.items() if cnt[d] >= need}
                S["_unsold_sido"] = {"n_sido": len(sido), "names": [n for _, n in sido], "months": len(nat)}
                if len(nat) >= 24:
                    S["unsold_nat"] = nat
                else:
                    notes.append(f"미분양 전국 합계 부족: 시도 {len(sido)}개, {len(nat)}개월")
            except Exception as exc:  # noqa: BLE001
                notes.append(f"unsold_nat 시도합: {str(exc)[:80]}")
    else:
        notes.append("REB_API_KEY 없음")
    # ── FRED (BIS) ──
    for name, sid in [("bis_hh", "QKRHAM770A"), ("bis_corp", "QKRNAM770A")]:
        safe(name, lambda sid=sid: {date(d.year, d.month, 1): v for d, v in get_fred(sid, "1960-01-01")})
    # ── BIS DSR (stats.bis.org, 키 불필요) ──
    DSR_DIAG.clear()
    for name, sec in [("dsr_hh", "H"), ("dsr_corp", "N"), ("dsr_pnfs", "P")]:
        safe(name, lambda sec=sec: _bis_dsr_obs(http_get, sec))
    if not S.get("dsr_hh"):
        t = DSR_DIAG.get("H", [])
        notes.append("BIS DSR 0건: " + " | ".join(
            f"주소{i + 1} → {r.get('status') or ('%d줄' % r['lines'])}" for i, r in enumerate(t)) + " (주소는 dsr_diag)")

    # ── 파생 ──
    # 버핏지표: 월말 시총 ÷ 직전 4분기 명목 GDP 합 (분기 GDP 는 약 2개월 늦게 나옴 → 있는 최신 4분기 사용)
    gq = S.get("gdp_q", {})
    qs = sorted(gq)

    def gdp4(d):
        prior = [q for q in qs if q <= d]
        if len(prior) < 4:
            return None
        return sum(gq[q] for q in prior[-4:])

    buff = {}
    for d, v in S.get("mcap_m", {}).items():
        g = gdp4(d)
        if g:
            buff[d] = v / g * 100
    buff_a = {}
    for d, v in S.get("mcap_a", {}).items():
        ys = [gq[q] for q in qs if q.year == d.year]
        if len(ys) == 4:
            buff_a[d] = v / sum(ys) * 100
    # 회사채 스프레드: 주간(금요일 기준 마지막 값)
    wk_last = {}
    a, k = S.get("aa3", {}), S.get("ktb3", {})
    for d in sorted(set(a) & set(k)):
        wk_last[d - timedelta(days=d.weekday())] = d  # 주의 마지막 영업일
    spr = {d: a[d] - k[d] for d in wk_last.values()}
    px_seo_y, px_nat_y = _yoy(S.get("px_seo", {})), _yoy(S.get("px_nat", {}))

    def card(series, nd=2):
        d, v = _last(series)
        return {"date": d, "value": None if v is None else round(v, nd), "pct": _pct(series, v)}

    def chg(series, months=12):
        d, v = _last(series)
        if d is None:
            return None
        dd = date.fromisoformat(d)
        cands = [x for x in series if x <= date(dd.year - months // 12, dd.month, 28)]
        return None if not cands else round(v - series[max(cands)], 2)

    cards = {
        "buffett": card(buff, 1), "per": card(S.get("per", {})), "dy": card(S.get("dy", {})), "turn": card(S.get("turn", {})),
        "mcap": card(S.get("mcap_m", {}), 0),
        "px_seo_yoy": card(px_seo_y), "px_nat_yoy": card(px_nat_y),
        "jr_seo": card(S.get("jr_seo", {}), 1), "jr_nat": card(S.get("jr_nat", {}), 1),
        "deal_seo": card(S.get("deal_seo", {}), 0), "deal_nat": card(S.get("deal_nat", {}), 0),
        "unsold_nat": card(S.get("unsold_nat", {}), 0), "unsold_seo": card(S.get("unsold_seo", {}), 0),
        "bis_hh": card(S.get("bis_hh", {}), 1), "bis_corp": card(S.get("bis_corp", {}), 1),
        "bis_hh_chg1y": chg(S.get("bis_hh", {})),
        "hh_credit": card(S.get("hh_credit", {}), 0), "mort": card(S.get("mort", {}), 0),
        "spread": card(spr, 2),
    }

    # 상태 문구 (행동 뉘앙스 없음)
    def lvl(p):
        if p is None:
            return None
        return "이력 최고권" if p >= 90 else "높은 편" if p >= 70 else "낮은 편" if p <= 30 else "중간"

    b = cards["buffett"]
    sy = cards["px_seo_yoy"]["value"]
    hc = cards["bis_hh_chg1y"]
    badges = {
        "equity": (f"시총/GDP {lvl(b['pct'])}", "hi" if (b["pct"] or 0) >= 90 else "mid" if (b["pct"] or 0) >= 70 else "lo") if b["pct"] is not None else ("데이터 없음", "na"),
        "housing": (("서울 빠른 상승", "hi") if sy is not None and sy >= 5 else ("서울 상승", "mid") if sy is not None and sy > 0
                    else ("서울 하락", "lo") if sy is not None else ("데이터 없음", "na")),
        "debt": (("레버리지 확대", "hi") if hc is not None and hc > 1 else ("레버리지 둔화", "lo") if hc is not None and hc < -1
                 else ("레버리지 횡보", "mid") if hc is not None else ("데이터 없음", "na")),
    }

    charts = {
        "buff": _ser(buff, 1), "buff_a": _ser(buff_a, 1), "mcap": _ser(S.get("mcap_m", {}), 0), "per": _ser(S.get("per", {})), "dy": _ser(S.get("dy", {})),
        "px_seo": _ser(S.get("px_seo", {})), "px_nat": _ser(S.get("px_nat", {})),
        "px_seo_yoy": _ser(px_seo_y), "px_nat_yoy": _ser(px_nat_y),
        "jr_seo": _ser(S.get("jr_seo", {}), 1), "jr_nat": _ser(S.get("jr_nat", {}), 1),
        "deal_seo": _ser(S.get("deal_seo", {}), 0), "deal_nat": _ser(S.get("deal_nat", {}), 0),
        "unsold_nat": _ser(S.get("unsold_nat", {}), 0),
        "bis_hh": _ser(S.get("bis_hh", {}), 1), "bis_corp": _ser(S.get("bis_corp", {}), 1),
        "spread": _ser(spr, 2),
        "mort_yoy": _ser(_yoy(S.get("mort", {}))), "jeonse_loan_yoy": _ser(_yoy(S.get("jeonse_loan", {}))),
    }
    for kk in (ek, rk):
        if kk:
            notes = [n.replace(kk, "***") for n in notes]
    return {
        "generated": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "equity_frame": _equity_frame(S.get("mcap_m", {}), S.get("per", {}), buff),
        "burden": _burden_block(S),
        "cards": cards, "badges": badges, "charts": charts,
        "bands": {"hot": [["2007-06-01", "2008-09-30"], ["2021-01-01", "2021-12-31"]],
                  "cool": [["2008-10-01", "2009-06-30"], ["2022-06-01", "2023-06-30"]]},
        "counts": {k: len(v) for k, v in S.items() if not k.startswith("_")},
        "unsold_sido": S.get("_unsold_sido"),
        "notes": notes,
        "dsr_diag": DSR_DIAG,
    }


def _burden_block(S: dict) -> dict:
    lb, ln = S.get("loan_bank", {}), S.get("loan_nonbank", {})
    nb_share = {d: ln[d] / (ln[d] + lb[d]) * 100 for d in set(lb) & set(ln) if (ln[d] + lb[d])}
    fa, fl, eq = S.get("fa_hh", {}), S.get("fl_hh", {}), S.get("eq_hh", {})
    lev = {d: fl[d] / fa[d] * 100 for d in set(fa) & set(fl) if fa[d]}
    eqs = {d: eq[d] / fa[d] * 100 for d in set(fa) & set(eq) if fa[d]}
    out = {"frame": _burden_frame(S)}
    out["extra"] = {
        "nb_share": {"date": _last(nb_share)[0], "value": None if not nb_share else round(nb_share[max(nb_share)], 1),
                     "pct": _pct(nb_share, nb_share[max(nb_share)]) if nb_share else None, "chg1y": _chg(nb_share)},
        "hh_lev": {"date": _last(lev)[0], "value": None if not lev else round(lev[max(lev)], 1),
                   "pct": _pct(lev, lev[max(lev)]) if lev else None},
        "hh_eq": {"date": _last(eqs)[0], "value": None if not eqs else round(eqs[max(eqs)], 1),
                  "pct": _pct(eqs, eqs[max(eqs)]) if eqs else None},
    }
    out["charts"] = {
        "dsr_hh": _ser(S.get("dsr_hh", {}), 1), "dsr_corp": _ser(S.get("dsr_corp", {}), 1), "dsr_pnfs": _ser(S.get("dsr_pnfs", {}), 1),
        "rate_hh_new": _ser(S.get("rate_hh_new", {})), "rate_mort_new": _ser(S.get("rate_mort_new", {})),
        "rate_hh_bal": _ser(S.get("rate_hh_bal", {})),
        "arr_hh": _ser(S.get("arr_hh", {})), "arr_card": _ser(S.get("arr_card", {})), "arr_corp": _ser(S.get("arr_corp", {})),
        "arr_hh_a": _ser(S.get("arr_hh_a", {})),
        "svy_risk_hh": _ser(S.get("svy_risk_hh", {}), 0), "svy_att_hh": _ser(S.get("svy_att_hh", {}), 0),
        "nb_share": _ser(nb_share, 1), "hh_lev": _ser(lev, 1), "hh_eq": _ser(eqs, 1),
    }
    return out
