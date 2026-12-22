"""지난 Claude 해석을 날짜별로 쌓는다.

대시보드 갱신(generate_snapshot.py) 때마다 지금 올라와 있는 docs/data/interpretation.json 을
docs/data/interpretation-history/YYYY-MM-DD.json 으로 옮겨 적고 index.json 목록을 고친다.
날짜는 해석이 기준으로 삼은 점수(based_on)의 날짜이고, 하루에 여러 번이면 마지막 것만 남긴다.
해석을 쓰는 예약 작업은 이 폴더를 건드리지 않는다.
"""
import json
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "docs" / "data"
INDEX = "index.json"


def _dump(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def archive(doc: dict, data_dir: Path = DATA_DIR) -> str | None:
    """해석 하나를 저장하고 날짜를 돌려준다. 형식이 틀리거나 더 새 것이 이미 있으면 None."""
    based_on = str(doc.get("based_on") or "")
    if not re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", based_on) or not doc.get("headline") or not doc.get("sections"):
        return None
    day = based_on[:10]
    out = data_dir / "interpretation-history"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{day}.json"
    if path.exists() and json.loads(path.read_text(encoding="utf-8"))["based_on"] > based_on:
        return None
    _dump(path, doc)
    days = sorted((p for p in out.glob("????-??-??.json")), reverse=True)
    _dump(out / INDEX, [{"date": p.stem, "headline": json.loads(p.read_text(encoding="utf-8"))["headline"]} for p in days])
    return day


def archive_current(data_dir: Path = DATA_DIR) -> str | None:
    path = data_dir / "interpretation.json"
    return archive(json.loads(path.read_text(encoding="utf-8")), data_dir) if path.exists() else None


if __name__ == "__main__":
    print(archive_current() or "저장할 해석 없음")
