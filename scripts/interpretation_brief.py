"""Signal Desk 해석용 브리프: 어제 마지막 업데이트와 지금을 비교한 사실만 모은다.

    python scripts/interpretation_brief.py            # 브리프 JSON 출력
    python scripts/interpretation_brief.py --needed   # 점수가 새로 계산됐는데 해석이 없으면 "필요"
    python scripts/interpretation_brief.py --check    # docs/data/interpretation.json 검사

Claude 는 이 출력과 data/interpretation/guide.md, materials/*.md 를 읽고
docs/data/interpretation.json 을 쓴다. --check 는 형식, 기준 시각, 행동 권유 표현,
브리프에 없는 숫자를 찾아낸다. 해석이 옳은지는 검사하지 못한다.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
GUIDE_DIR = ROOT / "data" / "interpretation"
TREND_KEYS = ("sofr_iorb", "cp_aa_spread", "srf_dw", "move", "hy_oas", "single_b_oas", "ccc_oas",
              "ai_credit", "vix", "vix_term", "skew", "kre_spy")
SCORES = ("total_score", "total_tier", "l1", "l2", "l3", "div", "it_gauge", "it_stage", "it_under", "frag", "lds")
ACTION_WORDS = re.compile(r"매수|매도|사야|팔아|비중\s*(확대|축소)|진입|청산하|손절|익절")


def _load(name: str):
    p = DATA / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _diff(a, b):
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    return round(b - a, 4) if num(a) and num(b) else None


def build_brief(prev_signal: dict | None = None) -> dict:
    sd, hist = _load("signal-desk.json"), _load("score-history.json")
    day = sd["calculated_at"][:10]
    now = next(h for h in hist if h["date"] == day)
    prev = [h for h in hist if h["date"] < day][-1]
    prev_snap = (prev_signal or {}).get("snapshot") or prev["snap"]

    indicators = {}
    for k, v in sd["snapshot"].items():
        old = prev_snap.get(k) or {}
        indicators[k] = {
            "name": v["name"], "layer": v["layer"], "cap": v["cap"], "unit": v.get("unit"),
            "prev": old.get("value"), "now": v.get("value"), "change": _diff(old.get("value"), v.get("value")),
            "tier_prev": old.get("tier"), "tier_now": v.get("tier"),
            "s": v.get("score"), "pts_now": v.get("pts"), "pts_change": _diff(old.get("pts"), v.get("pts")),
            "date": v.get("date"), "stale": v.get("stale"), "note": v.get("note"),
        }
    prev_lds = ({k: v["lds"] for k, v in prev_signal["lds"]["individual"].items()} if prev_signal
                else prev.get("lds_ind") or {})
    lds = {k: {"name": v["name"], "prev": prev_lds.get(k), "now": v["lds"],
               "barrier": v["barrier"], "value": v["value"], "unit": v["unit"]}
           for k, v in sd["lds"]["individual"].items()}
    it = {k: v for k, v in sd["it"].items() if k != "history"}
    frag = sd.get("fragility") or {}
    liq, sec = _load("liquidity.json") or {}, _load("sec-filings.json") or {}
    return {
        "based_on": sd["calculated_at"], "compare_to": prev["calculated_at"],
        "scores": {k: {"prev": prev.get(k), "now": now.get(k), "change": _diff(prev.get(k), now.get(k))}
                   for k in SCORES},
        "indicators": indicators, "lindy": lds, "inverse_turkey": it,
        "fragility": {"value": frag.get("value"), "groups": frag.get("groups"),
                      "quadrant": (sd.get("regime") or {}).get("quadrant")},
        "liquidity": {"verdict": liq.get("verdict"), "checklist": liq.get("checklist")},
        "sec_filings": sec.get("rows"),
        "trend": [{"date": h["date"], **{k: h.get(k) for k in ("total_score", "l1", "l2", "l3", "it_stage", "lds")},
                   **{k: (h["snap"].get(k) or {}).get("value") for k in TREND_KEYS}} for h in hist[-20:]],
        "guide": str((GUIDE_DIR / "guide.md").relative_to(ROOT)),
        "materials": [str(p.relative_to(ROOT)) for p in sorted((GUIDE_DIR / "materials").glob("*.md"))
                      if p.name != "README.md"],
    }


def _numbers(obj) -> set[float]:
    if isinstance(obj, bool) or obj is None:
        return set()
    if isinstance(obj, (int, float)):
        return {abs(float(obj))}
    if isinstance(obj, str):
        return {float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", obj) if x.strip(",.")}
    if isinstance(obj, dict):
        return set().union(*map(_numbers, obj.values())) if obj else set()
    return set().union(*map(_numbers, obj)) if obj else set()


def check(doc: dict, brief: dict) -> list[str]:
    errs = []
    for key in ("generated", "based_on", "compare_to", "headline", "sections", "counter", "watch", "guide_version"):
        if not doc.get(key):
            errs.append(f"빠진 칸: {key}")
    if errs:
        return errs
    for key in ("based_on", "compare_to"):
        if doc[key] != brief[key]:
            errs.append(f"{key} 불일치: {doc[key]} ≠ {brief[key]}")
    if not 1 <= len(doc["sections"]) <= 4 or not all(s.get("title") and s.get("body") for s in doc["sections"]):
        errs.append("sections 는 title·body 가 있는 1~4개여야 함")
    text = "\n".join([doc["headline"], doc["counter"], *doc["watch"],
                      *(s.get("title", "") + "\n" + s.get("body", "") for s in doc["sections"])])
    if m := ACTION_WORDS.search(text):
        errs.append(f"행동 권유 표현: {m.group(0)}")
    # 기준 문서와 자료에 적힌 숫자(점수 기준 등)도 근거로 인정한다
    known = _numbers(brief)
    for p in [GUIDE_DIR / "guide.md", *(ROOT / m for m in brief["materials"])]:
        known |= _numbers(p.read_text(encoding="utf-8"))
    body = re.sub(r"\d{1,2}[/월]\s?\d{1,2}일?|\d+(?=[개일주년월]|분기|영업일|가지|배수)|L[123]", " ", text)
    for tok in re.findall(r"\d[\d,]*(?:\.\d+)?", body):
        dec = len(tok.split(".")[1]) if "." in tok else 0
        val = float(tok.replace(",", ""))
        if not any(abs(round(k, dec) - val) < 1e-9 for k in known):
            errs.append(f"브리프에 없는 숫자: {tok}")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--needed", action="store_true")
    ap.add_argument("--prev-signal", help="어제 마지막 signal-desk.json (이력에 점수 기여가 없을 때만)")
    args = ap.parse_args()
    if args.needed:
        done = (_load("interpretation.json") or {}).get("based_on")
        latest = _load("signal-desk.json")["calculated_at"]
        print("최신" if done == latest else f"필요: 점수 {latest}, 해석 {done}")
        return 0
    prev = json.loads(Path(args.prev_signal).read_text(encoding="utf-8")) if args.prev_signal else None
    brief = build_brief(prev)
    if not args.check:
        print(json.dumps(brief, ensure_ascii=False, indent=1))
        return 0
    errs = check(_load("interpretation.json") or {}, brief)
    print("\n".join(errs) if errs else "통과")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
