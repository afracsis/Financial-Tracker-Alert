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

# 실행 시각(KST). 수집 실패가 있어도 실행은 찍히므로 '데이터 기준'이 아니라 '실행 시각'으로 표시 (감사 B5)
_KST = time.gmtime(time.time() + 9 * 3600)
generated_at = time.strftime('%Y-%m-%d %H:%M KST', _KST)
meta = {'generated_at': generated_at, 'run_at_kst': generated_at, 'failed': [], 'kept_previous': []}


# 덮어쓰기 전 최소 검증 (감사 B6): 정상 응답이어도 핵심 값이 비어 있으면 어제 파일을 지킨다
def _nonempty(x) -> bool:
    return x not in (None, {}, [], '')


def _has_data(x) -> bool:
    """안쪽 어딘가에 비어 있지 않은 목록이나 숫자가 하나라도 있으면 True."""
    if isinstance(x, list):
        return len(x) > 0
    if isinstance(x, dict):
        return any(_has_data(v) for v in x.values())
    return isinstance(x, (int, float)) and not isinstance(x, bool)


REQUIRED = {
    'main.json':        lambda d: _nonempty(d.get('current')),
    'signal-desk.json': lambda d: _nonempty(d.get('snapshot')),
    'nyfed.json':       lambda d: _nonempty(d.get('sofr')) or _nonempty(d.get('effr')),
    'fedop.json':       lambda d: any(_nonempty(v) for v in d.values()) if isinstance(d, dict) else False,
    'volatility.json':  lambda d: _nonempty((d.get('move') or {}).get('latest')),
    'nyfed-history.json': _has_data,
    'fedop-history.json': _has_data,
    'jpy.json':         lambda d: _has_data(d.get('data')) or d.get('spot_rate') is not None,
    'history.json':     lambda d: any(isinstance(v, dict) and v.get('records') for v in d.values()),
}
CORE = {'signal-desk.json'}


def _fail(name: str, why: str) -> None:
    meta['failed'].append({'file': name, 'why': why})
    if (OUT_DIR / name).exists():
        meta['kept_previous'].append(name)
    # Actions 실행 요약에 경고로 남긴다
    print(f"::warning::{name} 갱신 안 함 — {why}" + (" (이전 파일 유지)" if (OUT_DIR / name).exists() else ""))


for filename, endpoint in ENDPOINTS.items():
    try:
        resp = client.get(endpoint)
        if resp.status_code != 200:
            _fail(filename, f"HTTP {resp.status_code}")
            continue
        data = resp.get_json(force=True)
        check = REQUIRED.get(filename, _has_data)
        if not _nonempty(data) or not check(data):
            _fail(filename, "필수 값 비어 있음")
            continue
        out_path = OUT_DIR / filename
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        log.info(f"  ✓ {filename} ({out_path.stat().st_size:,} bytes)")
    except Exception as exc:
        _fail(filename, f"오류: {exc}")

meta['fred_breaker'] = dict(flask_app._FRED_BREAKER)

# ── 💧 Liquidity 탭 (관찰용, 점수 미반영) ─────────────────────────
def _write_liquidity() -> None:
    import liquidity
    from datetime import datetime as _dt

    def get_fred(sid, start):
        rows = flask_app.fetch_fred_observations(sid, limit=20000, start=start) or []
        out = []
        for o in rows:
            v = o.get("value")
            if v in (None, ".", ""):
                continue
            try:
                out.append((_dt.strptime(o["date"][:10], "%Y-%m-%d").date(), float(v)))
            except (KeyError, ValueError):
                continue
        return sorted(out)

    def get_yf_weekly(sym, start):
        try:
            import yfinance as yf
            h = yf.Ticker(sym).history(start=start, interval="1wk")
            return [(ts.date(), float(r["Close"])) for ts, r in h.iterrows() if r["Close"] == r["Close"]]
        except Exception as exc:  # noqa: BLE001
            log.warning(f"[Liquidity] {sym} 실패: {exc}")
            return []

    data = liquidity.build_liquidity(get_fred, get_yf_weekly, flask_app._http_get)
    if not data.get('weekly'):  # FRED 전멸 등으로 비었으면 어제 파일 유지 (감사 B6)
        _fail('liquidity.json', '주간 시계열 비어 있음')
        return
    path = OUT_DIR / 'liquidity.json'
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    log.info(f"  ✓ liquidity.json ({path.stat().st_size:,} bytes) · {data.get('verdict')}")


try:
    _write_liquidity()
except Exception as exc:
    _fail('liquidity.json', f"오류: {exc}")


# ── 🇰🇷 한국 탭 1단계: 데이터 점검 (화면·점수 없음) ──────────────
def _write_korea_diag() -> None:
    import korea
    from datetime import datetime as _dt

    def get_fred(sid, start):
        rows = flask_app.fetch_fred_observations(sid, limit=20000, start=start) or []
        out = []
        for o in rows:
            v = o.get("value")
            if v in (None, ".", ""):
                continue
            try:
                out.append((_dt.strptime(o["date"][:10], "%Y-%m-%d").date(), float(v)))
            except (KeyError, ValueError):
                continue
        return sorted(out)

    def get_yf(sym, start):
        import yfinance as yf
        h = yf.Ticker(sym).history(start=start, interval="1mo")
        return [(ts.date(), float(r["Close"])) for ts, r in h.iterrows() if r["Close"] == r["Close"]]

    data = korea.build_korea_diag(get_fred, get_yf, flask_app._http_get)
    path = OUT_DIR / 'korea-diag.json'
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    log.info(f"  ✓ korea-diag.json · {data.get('summary')}")


try:
    _write_korea_diag()
except Exception as exc:
    _fail('korea-diag.json', f"오류: {exc}")


# ── SEC EDGAR 공시 (sec-diag.json 점검, sec-filings.json 카드 메모, 점수 미반영) ──
def _write_sec_diag() -> None:
    import sec_check
    data = sec_check.build_sec_diag()
    path = OUT_DIR / 'sec-diag.json'
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    log.info(f"  ✓ sec-diag.json · {data['summary']}")
    filings = sec_check.build_sec_filings(data)
    (OUT_DIR / 'sec-filings.json').write_text(json.dumps(filings, ensure_ascii=False, indent=1), encoding='utf-8')
    log.info(f"  ✓ sec-filings.json · {len(filings['rows'])}건")


try:
    _write_sec_diag()
except Exception as exc:
    _fail('sec-diag.json', f"오류: {exc}")


# ── 🇰🇷 Korea 관찰 탭 (docs/data/korea.json, 점수 미반영) ──────────
def _write_korea() -> None:
    import korea
    from datetime import datetime as _dt

    def get_fred(sid, start):
        rows = flask_app.fetch_fred_observations(sid, limit=20000, start=start) or []
        out = []
        for o in rows:
            v = o.get("value")
            if v in (None, ".", ""):
                continue
            try:
                out.append((_dt.strptime(o["date"][:10], "%Y-%m-%d").date(), float(v)))
            except (KeyError, ValueError):
                continue
        return sorted(out)

    data = korea.build_korea(get_fred, flask_app._http_get)
    if not any((data.get('counts') or {}).values()):  # 모든 출처 0건이면 어제 파일 유지 (감사 B6)
        _fail('korea.json', '모든 시리즈 0건')
        return
    path = OUT_DIR / 'korea.json'
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    log.info(f"  ✓ korea.json · counts={data.get('counts')} notes={data.get('notes')}")


try:
    _write_korea()
except Exception as exc:
    _fail('korea.json', f"오류: {exc}")


# ── 일별 점수 이력 누적 (TMRS v2) ────────────────────────────────
# Actions 는 매일 빈 DB 로 시작하므로, 점수 요약을 docs/data/score-history.json 에
# 날짜별로 쌓아 두고 signal-desk.json 의 history / prev_snapshot / week_snapshot 을 채운다.
def _update_score_history() -> None:
    sd_path = OUT_DIR / 'signal-desk.json'
    hist_path = OUT_DIR / 'score-history.json'
    if not sd_path.exists():
        return
    sd = json.loads(sd_path.read_text(encoding='utf-8') or '{}')
    if sd.get('total_score') is None:
        return
    try:
        hist = json.loads(hist_path.read_text(encoding='utf-8')) if hist_path.exists() else []
    except Exception:
        hist = []
    day = (sd.get('calculated_at') or '')[:10]
    snap = sd.get('snapshot') or {}
    entry = {
        'date': day,
        'calculated_at': sd.get('calculated_at'),
        'score_version': sd.get('score_version'),
        'total_score': sd.get('total_score'),
        'total_tier': sd.get('total_tier'),
        'l1': sd.get('l1_score'), 'l2': sd.get('l2_score'),
        'l3': sd.get('l3_score'), 'div': sd.get('div_score'),
        'inverse_turkey': sd.get('inverse_turkey'),
        # 감사 A2: 그날 점수가 몇 % 의 지표로 만들어졌는지 함께 남긴다 (cap 기준, 레이어별)
        'coverage': {k: round((c.get('cap_valid') or 0) / c['cap_defined'], 3)
                     for k, c in (sd.get('coverage') or {}).items()
                     if isinstance(c, dict) and c.get('cap_defined')},
        'hold_layers': sd.get('hold_layers'),
        'it_gauge': (sd.get('it') or {}).get('gauge'),
        'it_stage': (sd.get('it') or {}).get('stage'),
        'it_under': (sd.get('it') or {}).get('under'),
        'frag': (sd.get('fragility') or {}).get('value'),
        'lds': (sd.get('lds') or {}).get('composite'),
        'lds_ind': {k: v.get('lds') for k, v in ((sd.get('lds') or {}).get('individual') or {}).items()},
        # pts(점수 기여)는 해석 브리프가 "무엇이 총점을 움직였나"를 나눌 때 쓴다
        'snap': {k: {'value': v.get('value'), 'tier': v.get('tier'),
                     **({'pts': v['pts']} if v.get('pts') is not None else {})} for k, v in snap.items()},
    }
    hist = [h for h in hist if h.get('date') != day] + [entry]
    hist.sort(key=lambda h: h.get('date') or '')
    hist = hist[-800:]
    hist_path.write_text(json.dumps(hist, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')

    # signal-desk.json 보강: 이력 차트 + 전일/7일전 비교
    from datetime import datetime as _dt, timedelta as _td
    past = [h for h in hist if h.get('date') and h['date'] < day]
    if past:
        sd['prev_snapshot'] = past[-1]['snap']
        try:
            target = (_dt.strptime(day, '%Y-%m-%d') - _td(days=7)).strftime('%Y-%m-%d')
            best = min(past, key=lambda h: abs((_dt.strptime(h['date'], '%Y-%m-%d')
                                                - _dt.strptime(target, '%Y-%m-%d')).days))
            sd['week_snapshot'] = best['snap']
        except Exception:
            pass
    # Inverse Turkey: 현재 단계 이상이 며칠째인지, 오늘 '아래' 점수가 지난 1년 중 어디인지
    it = sd.get('it')
    if isinstance(it, dict):
        order = ['none', 'observe', 'alert', 'detect']
        cur = order.index(it.get('stage', 'none')) if it.get('stage') in order else 0
        days = 0
        if cur > 0:
            for h in reversed(hist):
                st = h.get('it_stage')
                if st in order and order.index(st) >= cur:
                    days += 1
                else:
                    break
        it['days_in_stage'] = days
        try:
            cutoff = (_dt.strptime(day, '%Y-%m-%d') - _td(days=365)).strftime('%Y-%m-%d')
            yr = [h['it_under'] for h in hist if h.get('it_under') is not None and h.get('date', '') >= cutoff]
            if len(yr) >= 20 and it.get('under') is not None:
                it['under_pct_1y'] = round(sum(1 for u in yr if u <= it['under']) / len(yr) * 100, 1)
            it['under_hist_n'] = len(yr)
        except Exception:
            pass
        it['history'] = [{'date': h['date'], 'gauge': h.get('it_gauge'), 'stage': h.get('it_stage')}
                         for h in hist[-120:] if h.get('it_gauge') is not None]
        sd['it'] = it

    # Fragility Regime 궤적: 최근 60일 (X = L1 ÷ 45, Y = F)
    if isinstance(sd.get('regime'), dict):
        sd['regime']['trail'] = [
            {'date': h['date'], 'x': round((h.get('l1') or 0) / 45, 3), 'y': h['frag']}
            for h in hist[-60:] if h.get('frag') is not None and h.get('l1') is not None]

    sd['history'] = [
        {'calculated_at': h.get('calculated_at') or h['date'], 'total_score': h.get('total_score'),
         'total_tier': h.get('total_tier'), 'score_version': h.get('score_version')}
        for h in reversed(hist[-120:])
    ]
    sd_path.write_text(json.dumps(sd, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    log.info(f"  ✓ score-history.json ({len(hist)}일 누적)")


try:
    _update_score_history()
except Exception as exc:
    _fail('score-history.json', f"오류: {exc}")

# 새 해석이 덮어쓰기 전에, 지금 올라와 있는 Claude 해석을 날짜별로 남긴다
try:
    from archive_interpretation import archive_current
    log.info(f"  ✓ interpretation-history ({archive_current() or '저장할 해석 없음'})")
except Exception as exc:
    log.error(f"  ✗ interpretation-history 갱신 오류: {exc}")


# ── Trepp CMBS 연체율 (월간 누적) ─────────────────────────────
def _update_trepp() -> dict:
    """Trepp CMBS 연체율 월간 보고서를 TreppTalk 블로그에서 수집·누적한다.

    docs/data/trepp-cmbs.json 에 월별 한 줄씩 쌓는다. 수집 실패 시 기존 파일 유지.
    Returns: diag dict (signal-desk.json fetch_diag.trepp 에 기록됨)
    """
    import re, urllib.request, urllib.error
    from datetime import date as _date

    trepp_path = OUT_DIR / 'trepp-cmbs.json'

    try:
        records = json.loads(trepp_path.read_text(encoding='utf-8')) if trepp_path.exists() else []
    except Exception:
        records = []

    existing_months = {r['month'] for r in records}
    today = _date.today()

    # 대상 월: 전월 (Trepp은 전월 보고서를 당월 초에 발행)
    if today.month == 1:
        target_month = f"{today.year - 1}-12"
    else:
        target_month = f"{today.year}-{today.month - 1:02d}"

    diag: dict = {
        'target_month': target_month,
        'status': 'skipped',
        'latest_month': records[-1]['month'] if records else None,
        'latest_overall': records[-1]['overall'] if records else None,
    }

    if target_month in existing_months:
        diag['status'] = 'already_have'
        return diag

    # TreppTalk URL 패턴 순서대로 시도
    month_names = ['january','february','march','april','may','june',
                   'july','august','september','october','november','december']
    year = target_month[:4]
    mn = month_names[int(target_month[5:7]) - 1]
    urls = [
        f"https://www.trepp.com/trepptalk/cmbs-delinquency-rate-{mn}-{year}",
        f"https://www.trepp.com/trepptalk/cmbs-delinquency-report-{mn}-{year}",
        f"https://www.trepp.com/trepptalk/the-delinquency-report-{mn}-{year}",
    ]
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'}

    html = None
    fetched_url = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status == 200:
                    html = resp.read().decode('utf-8', errors='replace')
                    fetched_url = url
                    diag['http_status'] = 200
                    break
        except urllib.error.HTTPError as e:
            diag['last_error'] = f"HTTP {e.code}"
        except Exception as e:
            diag['last_error'] = str(e)[:120]

    if html is None:
        diag['status'] = 'fetch_failed'
        log.warning(f"[Trepp] 수집 실패 ({target_month}): {diag.get('last_error', 'unknown')}")
        return diag

    # 본문에서 연체율 파싱
    overall_m = re.search(r'(?:overall|total)[^.]{0,80}?(\d+\.\d+)\s*%', html, re.IGNORECASE)
    if not overall_m:
        overall_m = re.search(r'delinquency rate[^.]{0,40}?(\d+\.\d+)\s*%', html, re.IGNORECASE)
    office_m = re.search(r'office[^.]{0,80}?(\d+\.\d+)\s*%', html, re.IGNORECASE)
    mf_m     = re.search(r'(?:multifamily|multi.family)[^.]{0,80}?(\d+\.\d+)\s*%', html, re.IGNORECASE)

    if not overall_m:
        diag.update(status='parse_failed', url=fetched_url)
        log.warning(f"[Trepp] 파싱 실패: {fetched_url}")
        return diag

    record = {
        'month':       target_month,
        'overall':     round(float(overall_m.group(1)), 2),
        'office':      round(float(office_m.group(1)), 2) if office_m else None,
        'multifamily': round(float(mf_m.group(1)), 2) if mf_m else None,
        'url':         fetched_url,
        'fetched':     today.isoformat(),
    }

    records = [r for r in records if r['month'] != target_month] + [record]
    records.sort(key=lambda r: r['month'])
    records = records[-36:]  # 최대 3년치
    trepp_path.write_text(json.dumps(records, ensure_ascii=False, separators=(',', ':')),
                          encoding='utf-8')

    diag.update(status='ok', url=fetched_url,
                latest_month=record['month'], latest_overall=record['overall'])
    log.info(f"  ✓ Trepp CMBS {target_month}: {record['overall']}%")
    return diag


try:
    trepp_diag = _update_trepp()
    # signal-desk.json 에 진단 + cre_delinq trepp_note 주입
    sd_path = OUT_DIR / 'signal-desk.json'
    if sd_path.exists():
        sd = json.loads(sd_path.read_text(encoding='utf-8'))
        sd.setdefault('fetch_diag', {})['trepp'] = trepp_diag
        # trepp-cmbs.json 최신값 → fragility.items.cre_delinq.trepp_note
        tp = OUT_DIR / 'trepp-cmbs.json'
        if tp.exists():
            try:
                recs = json.loads(tp.read_text(encoding='utf-8'))
                if recs:
                    cdi = sd.get('fragility', {}).get('items', {}).get('cre_delinq')
                    if cdi is not None:
                        cdi['trepp_note'] = recs[-1]
            except Exception:
                pass
        sd_path.write_text(json.dumps(sd, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
except Exception as exc:
    _fail('trepp-cmbs.json', f"오류: {exc}")

# ── 과거 위기 백테스트 (backtest/ 브랜치에서만 · 결과는 docs/data/backtest.json) ──────────
def _write_backtest() -> None:
    import backtest

    def get_fred(sid, start=None):
        rows = flask_app.fetch_fred_observations(sid, limit=100000, start=start or backtest.START) or []
        out = []
        for o in rows:
            try:
                out.append((o["date"][:10], float(o["value"])))
            except (KeyError, ValueError, TypeError):
                continue
        return out

    def get_yf(sym):
        import yfinance as yf
        h = yf.Ticker(sym).history(start=backtest.START, end=backtest.END, auto_adjust=False)
        return [(ts.strftime("%Y-%m-%d"), float(r["Close"])) for ts, r in h.iterrows() if r["Close"] == r["Close"]]

    S, diag = backtest.load_data(get_fred, get_yf)
    data = backtest.run(S, flask_app)
    data["data_diag"] = diag
    # 전 기간 분석(주의 지속·SKEW 유무·IT) — 브랜치 이름에 full-period 가 있거나 RUN_BACKTEST_FULL=1 일 때만
    if 'full-period' in os.environ.get('GITHUB_REF_NAME', '') or os.environ.get('RUN_BACKTEST_FULL') == '1':
        try:
            full = backtest.run_full(S, flask_app)
            (OUT_DIR / 'backtest-full.json').write_text(json.dumps(full, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
            log.info(f"  ✓ backtest-full.json · {len(full['dates'])}일")
        except Exception as exc:
            _fail('backtest-full.json', f"오류: {exc}")
    # L2 대용 후보 분포(점수 미반영) — 기준값 결정용
    try:
        P = {sid: backtest.Series(get_fred(sid, st)) for sid, st in backtest.PROXY_IDS.items()}
        data["proxy_study"] = backtest.proxy_study(P, S)
    except Exception as exc:
        data["proxy_study"] = {"error": str(exc)[:200]}
    path = OUT_DIR / 'backtest.json'
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    log.info(f"  ✓ backtest.json ({path.stat().st_size:,} bytes) · "
             + " | ".join(f"{c['id']}: 최고 {c.get('peak', {}).get('total')}" for c in data["crises"]))


if os.environ.get('GITHUB_REF_NAME', '').startswith('backtest/') or os.environ.get('RUN_BACKTEST') == '1':
    try:
        _write_backtest()
    except Exception as exc:
        _fail('backtest.json', f"오류: {exc}")

# 메타 파일 저장 (HTML 에서 실행 시각·실패 항목 표시용)
with open(OUT_DIR / 'meta.json', 'w', encoding='utf-8') as f:
    json.dump(meta, f, ensure_ascii=False)
log.info(f"  ✓ meta.json (실행 {generated_at}, 실패 {len(meta['failed'])}건)")

# 임시 DB 삭제 (불필요한 파일 커밋 방지)
try:
    pathlib.Path(SNAPSHOT_DB).unlink(missing_ok=True)
except Exception:
    pass

log.info("스냅샷 생성 완료.")

# 핵심(Signal Desk) 파일을 못 만들었으면 실행을 실패로 끝낸다 → Actions 가 빨간색, 이전 데이터는 그대로 (감사 B6)
_core_failed = [f['file'] for f in meta['failed'] if f['file'] in CORE]
if _core_failed:
    print(f"::error::핵심 파일 갱신 실패: {', '.join(_core_failed)}")
    sys.exit(1)
