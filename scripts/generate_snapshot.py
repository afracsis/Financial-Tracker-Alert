#!/usr/bin/env python3
"""
GitHub Actions 용 정적 스냅샷 생성 스크립트.
Flask 테스트 클라이언트로 각 엔드포인트를 호출하고
docs/data/*.json 으로 저장합니다.

사용법:
    FRED_API_KEY=xxx python scripts/generate_snapshot.py
"""
import os, sys, json, pathlib, logging, time

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("snapshot")

# 프로젝트 루트를 sys.path 에 추가
ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# 스케줄러/OAuth 자동 초기화 억제
os.environ.setdefault('GENERATE_SNAPSHOT', '1')
# SQLite DB 는 임시 경로 사용 (Actions 실행 중만 존재)
SNAPSHOT_DB = str(ROOT / 'snapshot_data.db')
os.environ.setdefault('DB_PATH', SNAPSHOT_DB)

log.info("app.py 불러오는 중 (스케줄러 없이)...")
import app as flask_app

# 최소 LoginManager 초기화 (공개 엔드포인트용)
from flask_login import LoginManager
_lm = LoginManager()
_lm.init_app(flask_app.app)

log.info("DB 초기화...")
flask_app.DB_PATH = SNAPSHOT_DB
flask_app.init_db()

log.info("이력 데이터 초기 로드 (initial_load)...")
try:
    flask_app.initial_load()
except Exception as exc:
    log.warning(f"initial_load 오류 (무시): {exc}")

log.info("전체 데이터 갱신 시작 (_startup_full_refresh)...")
try:
    flask_app._startup_full_refresh()
except Exception as exc:
    log.error(f"_startup_full_refresh 오류: {exc}")

log.info("Flask 테스트 클라이언트로 JSON 추출...")
client = flask_app.app.test_client()

OUT_DIR = ROOT / 'docs' / 'data'
OUT_DIR.mkdir(parents=True, exist_ok=True)

ENDPOINTS = {
    'main.json':            '/data',
    'signal-desk.json':     '/signal-desk',
    'nyfed.json':           '/nyfed',
    'nyfed-history.json':   '/nyfed/history',
    'fedop.json':           '/fedop',
    'fedop-history.json':   '/fedop/history',
    'volatility.json':      '/volatility',
    'jpy.json':             '/jpy',
    'history.json':         '/history',
}

generated_at = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())
meta = {'generated_at': generated_at}

for filename, endpoint in ENDPOINTS.items():
    try:
        resp = client.get(endpoint)
        if resp.status_code == 200:
            data = resp.get_json(force=True) or {}
            out_path = OUT_DIR / filename
            with open(out_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
            log.info(f"  ✓ {filename} ({out_path.stat().st_size:,} bytes)")
        else:
            log.warning(f"  ✗ {endpoint} → HTTP {resp.status_code}")
    except Exception as exc:
        log.error(f"  ✗ {endpoint} 오류: {exc}")

# 메타 파일 저장 (HTML 에서 갱신 시각 표시용)
with open(OUT_DIR / 'meta.json', 'w', encoding='utf-8') as f:
    json.dump(meta, f)
log.info(f"  ✓ meta.json (generated_at: {generated_at})")

# 임시 DB 삭제 (불필요한 파일 커밋 방지)
try:
    pathlib.Path(SNAPSHOT_DB).unlink(missing_ok=True)
except Exception:
    pass

log.info("스냅샷 생성 완료.")
