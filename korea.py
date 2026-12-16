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
