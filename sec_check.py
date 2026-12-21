"""SEC EDGAR 접속 점검 (1단계: 접속·이력 확인만, 점수·화면 없음).

목적: AI 신용 바스켓(Oracle·CoreWeave·Nebius)의 부채를 공시 원문과 대조하고
새 차입 공시(8-K)를 메모로 띄울 수 있는지, GitHub Actions 에서 실제로 되는지 확인한다.
SoftBank 는 SEC 재무 공시 대상이 아니라 제외.

SEC 는 자동 접속에 연락처가 든 User-Agent 를 요구한다. 저장소가 공개이므로 연락처는
코드에 적지 않고, 필요하면 SEC_USER_AGENT secret 으로 넣는다. 없으면 일반 이름으로 시도한다.

결과는 docs/data/sec-diag.json 하나로 쓴다. 연락처 값은 기록하지 않는다.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

DEFAULT_UA = "market-data-check/1.0"
CIKS = {"ORCL": 1341439, "CRWV": 1769628, "NBIS": 1513845}
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
DEBT_TAG = re.compile(r"Debt|NotesPayable|Borrowings", re.I)
WATCH_FORMS = {"8-K", "10-Q", "10-K", "6-K", "20-F"}


def _get(url: str, ua: str) -> tuple[dict, dict | None]:
    """(진단, JSON) 을 돌려준다. 실패해도 예외를 던지지 않는다."""
    time.sleep(0.3)   # SEC 한도(초당 10회)보다 충분히 느리게
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return {"http": resp.status, "bytes": len(raw)}, json.loads(raw)
    except urllib.error.HTTPError as exc:
        return {"http": exc.code, "error": str(exc.reason)}, None
    except Exception as exc:
        return {"http": None, "error": f"{type(exc).__name__}: {exc}"[:200]}, None


# ── 카드 메모용 공시 (docs/data/sec-filings.json) ─────────────────
# 8-K 항목 번호 → 화면 문구. 신용과 관련이 적은 항목(2.02 실적, 5.07 주총, 7.01 설명자료)은
# 단독이면 메모에서 뺀다. 문구는 항목 분류일 뿐 공시 내용의 요약이 아니다.
CREDIT_ITEMS = {
    "2.03": "신규 차입·채무 발생",
    "2.04": "조기상환·채무 가속 사유",
    "1.03": "파산·법정관리",
    "3.01": "상장 유지 요건 통지",
    "1.01": "주요 계약 체결",
    "1.02": "주요 계약 종료",
    "8.01": "기타 주요 발표",
}
DEBT_ITEMS = {"2.03", "2.04", "1.03"}
PERIODIC_FORMS = {"10-Q", "10-K", "20-F"}
NAMES = {"ORCL": "Oracle", "CRWV": "CoreWeave", "NBIS": "Nebius"}
WINDOW_DAYS = 90


def filing_url(cik: int, accn: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/{accn}-index.htm"


def build_sec_filings(diag: dict, today: date | None = None) -> dict:
    """접속 결과(sec-diag)에서 최근 90일의 신용 관련 공시만 골라 화면용으로 만든다."""
    today = today or date.today()
    cutoff = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    rows, status = [], {}
    for tk, c in diag["companies"].items():
        filings = c["filings"]
        periodic = max((f["filed"] for f in filings if f["form"] in PERIODIC_FORMS), default=None)
        status[tk] = {"name": NAMES[tk], "ok": c["submissions"].get("http") == 200,
                      "last_filed": max((f["filed"] for f in filings), default=None),
                      "last_form": filings[0]["form"] if filings else None}
        for f in filings:
            items = [i for i in (f["items"] or "").split(",") if i in CREDIT_ITEMS]
            if f["form"] != "8-K" or not items or f["filed"] < cutoff:
                continue
            items.sort(key=list(CREDIT_ITEMS).index)
            debt = any(i in DEBT_ITEMS for i in items)
            rows.append({"symbol": tk, "name": NAMES[tk], "filed": f["filed"], "form": f["form"],
                         "labels": [CREDIT_ITEMS[i] for i in items], "debt": debt,
                         # 마지막 정기보고서 뒤에 나온 차입 공시는 재무제표 부채에 아직 안 보인다
                         "after_report": periodic if debt and periodic and f["filed"] > periodic else None,
                         "url": filing_url(c["cik"], f["accn"])})
    rows.sort(key=lambda r: (r["debt"], r["filed"]), reverse=True)   # 차입 공시를 맨 위로
    return {"generated": diag["generated"], "window_days": WINDOW_DAYS, "rows": rows, "status": status}


def recent_filings(sub: dict, limit: int = 40) -> list[dict]:
    r = (sub.get("filings") or {}).get("recent") or {}
    rows = zip(r.get("form", []), r.get("filingDate", []), r.get("items", []), r.get("accessionNumber", []))
    return [{"form": f, "filed": d, "items": i, "accn": a}
            for f, d, i, a in rows if f in WATCH_FORMS][:limit]


def debt_facts(facts: dict, today: date) -> list[dict]:
    """최근 400일 안의 시점(잔액) 부채 태그별 최신값과 제출일."""
    cutoff = (today - timedelta(days=400)).isoformat()
    out = []
    for taxonomy, tags in (facts.get("facts") or {}).items():
        for tag, body in tags.items():
            if not DEBT_TAG.search(tag):
                continue
            for unit, rows in (body.get("units") or {}).items():
                # start 가 있으면 기간(흐름) 값이라 잔액이 아니다
                rows = [x for x in rows if "start" not in x and x.get("end", "") >= cutoff]
                if not rows:
                    continue
                last = max(rows, key=lambda x: (x["end"], x.get("filed", "")))
                out.append({"tag": f"{taxonomy}:{tag}", "unit": unit, "value": last["val"],
                            "end": last["end"], "filed": last.get("filed"), "form": last.get("form")})
    return sorted(out, key=lambda x: (x["end"], abs(x["value"])), reverse=True)


def build_sec_diag(get=_get, today: date | None = None) -> dict:
    today = today or date.today()
    contact = os.environ.get("SEC_USER_AGENT", "").strip()
    ua = contact or DEFAULT_UA
    diag, tickers = get(TICKERS_URL, ua)
    listed = {v["ticker"]: v["cik_str"] for v in (tickers or {}).values()}
    companies, ok, total = {}, int(tickers is not None), 1
    for tk, cik in CIKS.items():
        s_diag, sub = get(SUBMISSIONS_URL.format(cik=cik), ua)
        f_diag, facts = get(FACTS_URL.format(cik=cik), ua)
        ok += (sub is not None) + (facts is not None)
        total += 2
        companies[tk] = {
            "cik": cik,
            "cik_matches": (listed.get(tk) == cik) if tickers else None,
            "name": (sub or facts or {}).get("name") or (facts or {}).get("entityName"),
            "submissions": s_diag, "facts": f_diag,
            "filings": recent_filings(sub) if sub else [],
            "debt": debt_facts(facts, today)[:25] if facts else [],
        }
    return {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "user_agent": "secret" if contact else "default",
            "summary": f"{ok}/{total} 성공", "tickers": diag, "companies": companies}
