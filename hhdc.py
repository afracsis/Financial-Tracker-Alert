"""뉴욕 연은 가계부채·신용 보고서(HHDC) 90일 이상 연체 비중 — Fragility '참고' 카드용 (점수 미반영).

TW님 12-29 결정: 가계신용 점수(은행 카드 연체율)에는 오토론·학자금 연체가 빠져 있어,
뉴욕 연은의 '대출 종류별 90일+ 연체 잔액 비중'을 점수 미반영 참고 카드로 넣을 수 있는지 먼저 확인한다.

- 출처: https://www.newyorkfed.org/microeconomics/databank 의 'Data Underlying Report'
  파일 이름 hhd_c_report_YYYYqN.xlsx (분기 공표, 분기 끝 약 5~6주 뒤). 최신 분기부터 거꾸로 찾는다.
- 시트 이름은 분기마다 바뀔 수 있어 제목 글자('90' + 'Delinquent' + 'Loan Type')로 찾는다.
- 1단계(PR #84) 진단: Actions 에서 2026Q3 파일 수신·Page 12 Data 읽기 확인.
- 2단계: app.refresh_fragility_fred 가 fetch_series() 로 받아 fred_series 에 "NYFED:<key>" 로 저장,
  fragility.FRAG_SPEC 의 '참고' 묶음 카드(F 미반영)가 읽는다. 진단은 signal-desk.json fetch_diag.nyfed_hhdc.
"""
from __future__ import annotations

import io
import re
import urllib.error
import urllib.request
from datetime import date

BASE = "https://www.newyorkfed.org/medialibrary/interactives/householdcredit/data/xls/"
NAMES = ("hhd_c_report_{y}q{q}.xlsx", "HHD_C_Report_{y}Q{q}.xlsx")
# 엑셀 머리글 → fred_series id 접미사
COLS = {"AUTO": "auto", "CC": "card", "STUDENT LOAN": "student", "MORTGAGE": "mortgage"}
QROW = re.compile(r"^\s*(\d{2}):?\s*Q([1-4])\s*$", re.I)


def _quarters(today: date, n: int = 6):
    y, q = today.year, (today.month - 1) // 3 + 1
    for _ in range(n):
        yield y, q
        q -= 1
        if q == 0:
            y, q = y - 1, 4


def _get(url: str, timeout: int = 40):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # noqa: BLE001
        return f"오류 {type(e).__name__}: {str(e)[:80]}", None


def _cells(ws, max_rows=None):
    for row in ws.iter_rows(values_only=True, max_row=max_rows):
        yield [c for c in row]


def _find_table(wb, full: bool = False) -> dict:
    """제목에 90 + Delinquent + Loan Type 이 있는 시트를 찾아 머리글과 분기 행을 읽는다."""
    found = []
    for ws in wb.worksheets:
        head = [str(c) for row in _cells(ws, 6) for c in row if c is not None]
        text = " ".join(head)
        if "90" in text and re.search(r"delinquen", text, re.I) and re.search(r"loan type", text, re.I):
            found.append(ws)
    if not found:
        return {"error": "제목에 90·Delinquent·Loan Type 이 함께 있는 시트 없음"}
    # 잔액 비중(Percent of Balance)을 우선, 없으면 첫 번째
    def score(ws):
        t = " ".join(str(c) for row in _cells(ws, 6) for c in row if c is not None).lower()
        return (("percent" in t or "%" in t) and "balance" in t, "transition" not in t)
    ws = max(found, key=score)
    header, rows = None, []
    for row in _cells(ws):
        first = row[0] if row else None
        if first is not None and QROW.match(str(first)):
            rows.append(row)
        elif header is None and sum(1 for c in row if isinstance(c, str) and c.strip()) >= 4:
            header = [str(c).strip() if c is not None else "" for c in row]
    out = {"sheet": ws.title, "candidates": [w.title for w in found], "title_cells":
           [str(c) for row in _cells(ws, 4) for c in row if c is not None][:6], "header": header, "n_rows": len(rows)}
    if not rows or not header:
        out["error"] = "머리글 또는 분기 행을 못 찾음"
        return out

    def qlabel(s):
        m = QROW.match(str(s))
        yy = int(m.group(1))
        return f"{2000 + yy if yy < 90 else 1900 + yy}Q{m.group(2)}"

    series, full_ser = {}, {}
    for j, name in enumerate(header):
        if j == 0 or not name:
            continue
        vals = []
        for r in rows:
            v = r[j] if j < len(r) else None
            if isinstance(v, (int, float)):
                vals.append((qlabel(r[0]), round(float(v), 3)))
        if vals:
            full_ser[name] = vals
            mx = max(vals, key=lambda x: x[1])
            series[name] = {"first": vals[0][0], "last": vals[-1], "prev_q": vals[-2] if len(vals) > 1 else None,
                            "year_ago": vals[-5] if len(vals) > 4 else None, "max": list(mx),
                            "recent8": vals[-8:]}
    out["series"] = series
    if full:
        out["_full"] = full_ser
    return out


def build_hhdc_diag(today: date | None = None, full: bool = False) -> dict:
    today = today or date.today()
    tried, data, url_ok = [], None, None
    for y, q in _quarters(today):
        for pat in NAMES:
            url = BASE + pat.format(y=y, q=q)
            status, body = _get(url)
            tried.append({"url": url, "status": status, "bytes": len(body) if body else 0})
            if body and body[:2] == b"PK":   # xlsx(zip) 확인 — 오류 페이지 HTML 걸러냄
                data, url_ok = body, url
                break
        if data:
            break
    out = {"generated": today.isoformat(), "tried": tried, "url": url_ok}
    if not data:
        out["summary"] = "엑셀을 받지 못함"
        return out
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        out["summary"] = f"엑셀 열기 실패: {e}"
        return out
    out["sheets"] = wb.sheetnames
    t = _find_table(wb, full)
    out["table"] = t
    if t.get("series"):
        last = {k: v["last"] for k, v in t["series"].items()}
        out["summary"] = f"{t['sheet']} · " + ", ".join(f"{k} {v[1]}({v[0]})" for k, v in last.items())
    else:
        out["summary"] = t.get("error", "표 없음")
    return out


def _qstart(label: str) -> str:
    """'2026Q3' → '2026-07-01' (다른 분기 자료처럼 분기 시작일)."""
    y, q = int(label[:4]), int(label[-1])
    return f"{y}-{3 * (q - 1) + 1:02d}-01"


def fetch_series(today: date | None = None) -> tuple[dict, dict]:
    """{'auto': [(YYYY-MM-DD, %)...], 'card': ..., 'student': ..., 'mortgage': ...}, 진단."""
    d = build_hhdc_diag(today, full=True)
    out = {}
    for col, key in COLS.items():
        ser = ((d.get("table") or {}).get("_full") or {}).get(col)
        if ser:
            out[key] = [(_qstart(q), v) for q, v in ser]
    if d.get("table"):
        d["table"].pop("_full", None)
    d["keys"] = {k: len(v) for k, v in out.items()}
    return out, d
