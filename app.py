"""
금융 지표 대시보드 — Flask 백엔드
- FRED API 연동 (HY OA Index, A2/P2 CP 금리)
- NY Fed API 연동 (EFFR, SOFR, RRP)
- KST(Asia/Seoul) 기준 시간 표시 (pytz)
- APScheduler: 지표별 개별 스케줄 설정
- SQLite 중복 저장 방지 (UNIQUE date + INSERT OR IGNORE)
"""
import os
import json
import sqlite3
import logging
import time
import threading
import urllib.request

try:
    import yfinance as yf
    _yf_available = True
except ImportError:
    _yf_available = False
import urllib.parse
import urllib.error
from datetime import datetime, timedelta, date as date_type
from functools import wraps

import pytz
from flask import Flask, render_template, jsonify, make_response, redirect, request
from flask_login import current_user
from werkzeug.middleware.proxy_fix import ProxyFix
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import jpy_scraper        # JPY 포워드 레이트 스크래퍼
import portfolio_scraper  # 종합 포트폴리오 시장 스크래퍼
import telegram_alerts    # 텔레그램 알람 엔진
from auth import auth_bp, init_auth, ALLOWED_EMAILS  # Google OAuth 인증

# ── 로깅: KST 기준 포맷터 ──────────────────────────────────────
KST = pytz.timezone("Asia/Seoul")


class KSTFormatter(logging.Formatter):
    """모든 로그 시각을 KST로 출력합니다."""
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, tz=KST)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S KST")


handler = logging.StreamHandler()
handler.setFormatter(KSTFormatter("%(asctime)s %(levelname)s %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[handler])
log = logging.getLogger(__name__)

# ── Flask ──────────────────────────────────────────────────────
app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True

# ── 보안 / 세션 설정 ────────────────────────────────────────────
app.secret_key = os.environ.get("SESSION_SECRET", os.urandom(32))
app.config["PERMANENT_SESSION_LIFETIME"]  = timedelta(days=30)
app.config["REMEMBER_COOKIE_DURATION"]    = timedelta(days=30)
app.config["REMEMBER_COOKIE_HTTPONLY"]    = True
app.config["REMEMBER_COOKIE_SECURE"]      = True
app.config["REMEMBER_COOKIE_SAMESITE"]    = "None"   # OAuth 리디렉션 시 쿠키 전달 필요
app.config["SESSION_COOKIE_SAMESITE"]     = "None"   # OAuth CSRF state 쿠키 전달 필요
app.config["SESSION_COOKIE_HTTPONLY"]     = True
app.config["SESSION_COOKIE_SECURE"]       = True

# Replit 리버스 프록시 환경 — HTTPS + 올바른 remote_addr 인식
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

DB_PATH = os.path.join(os.path.dirname(__file__), "data.db")
FRED_API_BASE = "https://api.stlouisfed.org/fred/series/observations"

# ── 버전 상수 ───────────────────────────────────────────────────
THRESHOLD_TABLE_VERSION = "v1.2026-04-01"  # Stage 1 패치 bump (기존 v1.2026-04)
SCORE_VERSION           = "v2.2"            # tmrs_scores 레코드 태깅용

# ── NY Fed API ─────────────────────────────────────────────────
NYFED_BASE = "https://markets.newyorkfed.org/api"
NYFED_HEADERS = {"Accept": "application/json"}

# ── JPY 만기별 일수 (Stage 2.0 인프라, Stage 2.4 점수화에서 사용) ─
# 기존 함수 내 로컬 변수(_JPY_PERIOD_DAYS, PERIOD_DAYS)와 동일한 값.
# 신규 save_jpy_daily_snapshot() 및 analyze_jpy_distribution.py 에서 참조.
JPY_PERIOD_DAYS: dict[str, int] = {
    "1M":  30,
    "3M":  90,
    "3Y":  1095,
    "7Y":  2555,
    "10Y": 3650,
}


# ══════════════════════════════════════════════════════════════
# 지표 레지스트리
# 각 지표마다 개별 스케줄을 설정합니다.
# 새로운 지표를 추가할 때 이 딕셔너리에 항목을 추가하세요.
#
# schedule 필드 설명 (APScheduler CronTrigger 형식):
#   hour      : 실행 시각 (KST 기준, 쉼표로 여러 시각 지정 가능)
#   minute    : 분 (기본값 0)
#   timezone  : 항상 "Asia/Seoul" 권장
# ══════════════════════════════════════════════════════════════
INDICATORS = {
    "BAMLH0A0HYM2": {
        "name": "HY OA Index",
        "description": "ICE BofA US High Yield Index Option-Adjusted Spread",
        "table": "hy_index",
        "color": "#4299e1",   # 차트 색상
        "schedule": {
            "hour": "7,22",   # KST 07:00 및 22:00
            "minute": "0",
            "timezone": "Asia/Seoul",
        },
    },
    "RIFSPPNA2P2D30NB": {
        "name": "A2/P2 비금융 CP 금리 (30일)",
        "description": "30-Day A2/P2 Nonfinancial Commercial Paper Interest Rate",
        "table": "cp_30d",
        "color": "#f6ad55",   # 차트 색상
        "schedule": {
            "hour": "7,22",   # KST 07:00 및 22:00 (HY OA 동일 주기)
            "minute": "0",
            "timezone": "Asia/Seoul",
        },
    },
    "VIXCLS": {
        "name": "VIX (CBOE)",
        "description": "CBOE Volatility Index — daily close via FRED",
        "table": "vix_index",
        "color": "#9f7aea",
        "schedule": {
            "hour": "7,22",
            "minute": "10",   # FRED/NY Fed 갱신(minute=0) 이후
            "timezone": "Asia/Seoul",
        },
    },
    # AA 30D CP: refresh_aa_cp() 가 FRED 후보 시리즈 자동 수집 (실패 시 aa_manual 수동 입력 폴백)
}


# ── DB ────────────────────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """등록된 모든 지표 테이블을 초기화합니다."""
    conn = get_db()
    for series_id, meta in INDICATORS.items():
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {meta['table']} (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                date       TEXT    NOT NULL UNIQUE,
                value      REAL    NOT NULL,
                fetched_at TEXT    NOT NULL
            )
        """)
        log.info(f"테이블 준비 완료: {meta['table']} ({series_id})")

    # NY Fed 전용 테이블 (EFFR / SOFR: rate + volume, RRP: accepted amount)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nyfed_effr (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            date           TEXT    NOT NULL UNIQUE,
            rate           REAL    NOT NULL,
            volume_billions REAL,
            fetched_at     TEXT    NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nyfed_sofr (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            date           TEXT    NOT NULL UNIQUE,
            rate           REAL    NOT NULL,
            volume_billions REAL,
            fetched_at     TEXT    NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nyfed_rrp (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT    NOT NULL UNIQUE,
            total_amt_billions REAL NOT NULL,
            fetched_at      TEXT    NOT NULL
        )
    """)
    # nyfed_effr에 target_low / target_high 컬럼 추가 (마이그레이션)
    for col in ("target_low", "target_high"):
        try:
            conn.execute(f"ALTER TABLE nyfed_effr ADD COLUMN {col} REAL")
            log.info(f"nyfed_effr: {col} 컬럼 추가 완료")
        except Exception:
            pass  # 이미 존재하는 경우 무시

    # ── Fed Operation 전용 테이블 ────────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fedop_soma (
            asof_date  TEXT NOT NULL PRIMARY KEY,
            total_bil  REAL NOT NULL,
            mbs_bil    REAL,
            fetched_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fedop_ambs (
            operation_id TEXT NOT NULL PRIMARY KEY,
            op_date      TEXT NOT NULL,
            direction    TEXT,
            accepted_bil REAL,
            op_type      TEXT,
            fetched_at   TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fedop_seclending (
            operation_id     TEXT NOT NULL PRIMARY KEY,
            op_date          TEXT NOT NULL,
            par_accepted_bil REAL,
            fetched_at       TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fedop_tsy (
            operation_id TEXT NOT NULL PRIMARY KEY,
            op_date      TEXT NOT NULL,
            direction    TEXT,
            accepted_bil REAL,
            op_type      TEXT,
            fetched_at   TEXT NOT NULL
        )
    """)
    # ── submitted_bil 컬럼 마이그레이션 (기존 테이블에 추가) ────
    for tbl, col in [
        ("fedop_ambs",       "submitted_bil"),
        ("fedop_seclending", "submitted_bil"),
        ("fedop_tsy",        "submitted_bil"),
    ]:
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} REAL")
            log.info(f"{tbl}: {col} 컬럼 추가 완료")
        except Exception:
            pass  # 이미 존재하는 경우 무시
    # seclending: par_accepted_bil → accepted_bil 통일 (신규 행은 accepted_bil 컬럼도 유지)
    try:
        conn.execute("ALTER TABLE fedop_seclending ADD COLUMN accepted_bil REAL")
    except Exception:
        pass

    # ── MOVE Index 테이블 ──────────────────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS move_index (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL,
            fetched_at TEXT    NOT NULL
        )
    """)

    # ── CBOE SKEW Index ───────────────────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skew_index (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL,
            fetched_at TEXT    NOT NULL
        )
    """)

    # ── Discount Window Primary Credit (FRED WLCFLPCL, $백만) ────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS discount_window (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL,
            fetched_at TEXT    NOT NULL
        )
    """)

    # ── TGA (Treasury General Account, FRED WTREGEN, $백만) ──────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tga_balance (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL,
            fetched_at TEXT    NOT NULL
        )
    """)

    # ── Reserve Balances (FRED WRESBAL, $백만) ───────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reserve_balances (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL,
            fetched_at TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_resbal_date ON reserve_balances(date)")

    # ── SOFR 90일 평균 (FRED SOFR90DAYAVG, %) ────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sofr_90d (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL,
            fetched_at TEXT    NOT NULL
        )
    """)
    log.info("Phase 2 지표 테이블 준비 완료 (skew_index, discount_window, tga_balance, sofr_90d)")

    # ── TMRS v2 (2026-12-08): IORB, AA CP (FRED 자동) ───────────
    for _t in ("iorb", "aa_fred", "term_premium"):
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {_t} (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                date       TEXT    NOT NULL UNIQUE,
                value      REAL,
                fetched_at TEXT    NOT NULL
            )
        """)

    # ── TMRS v2 PR 2: CCC OAS / yfinance 종가 / 국채 입찰 ─────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ccc_oas (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            oas_bp     REAL    NOT NULL,
            fetched_at TEXT    NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS yf_close (
            symbol     TEXT NOT NULL,
            date       TEXT NOT NULL,
            close      REAL NOT NULL,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (symbol, date)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_credit (
            date        TEXT NOT NULL,
            symbol      TEXT NOT NULL,
            dd          REAL,
            dd_pct      REAL,
            dd_p5       REAL,
            dd_sig_d    REAL,
            mi_m        INTEGER,
            mi_n        INTEGER,
            put_iv      REAL,
            sigma_e     REAL,
            equity      REAL,
            debt_point  REAL,
            put_strike  REAL,
            put_expiry  TEXT,
            currency    TEXT,
            fetched_at  TEXT NOT NULL,
            PRIMARY KEY (date, symbol)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS treasury_auctions (
            cusip          TEXT NOT NULL,
            auction_date   TEXT NOT NULL,
            term           TEXT NOT NULL,
            security_term  TEXT,
            bid_to_cover   REAL,
            dealer_pct     REAL,
            indirect_pct   REAL,
            direct_pct     REAL,
            high_yield     REAL,
            fetched_at     TEXT NOT NULL,
            PRIMARY KEY (cusip, auction_date)
        )
    """)

    # ── RP / RRP 오퍼레이션 결과 테이블 ─────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fedop_rrp (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            op_date             TEXT    NOT NULL UNIQUE,
            total_accepted_bil  REAL,
            total_submitted_bil REAL,
            fetched_at          TEXT    NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fedop_rp (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            op_date             TEXT    NOT NULL UNIQUE,
            total_accepted_bil  REAL,
            total_submitted_bil REAL,
            fetched_at          TEXT    NOT NULL
        )
    """)
    log.info("NY Fed 테이블 준비 완료 (nyfed_effr, nyfed_sofr, nyfed_rrp, fedop_*, fedop_rrp, fedop_rp)")

    # ── JPY 포워드 레이트 테이블 ──────────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jpy_swap_data (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            period     TEXT NOT NULL,
            bid        REAL,
            change_val REAL,
            spot_rate  REAL,
            fetched_at TEXT NOT NULL
        )
    """)
    # 기존 테이블에 spot_rate 컬럼이 없으면 추가 (마이그레이션)
    existing_cols = [r[1] for r in conn.execute("PRAGMA table_info(jpy_swap_data)").fetchall()]
    if "spot_rate" not in existing_cols:
        conn.execute("ALTER TABLE jpy_swap_data ADD COLUMN spot_rate REAL")
        log.info("jpy_swap_data: spot_rate 컬럼 추가 완료")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jpy_period_time ON jpy_swap_data(period, fetched_at)")

    # ── Stage 2.0: JPY 일별 Snapshot 테이블 ──────────────────────
    # 매일 KST 08:00 에 각 만기(1M/3M/3Y/7Y/10Y)의 bid + implied_yield 저장.
    # 30일 누적 후 Stage 2.4 에서 percentile 기반 임계 확정 및 TMRS 통합.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jpy_swap_daily (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            date             TEXT    NOT NULL,
            period           TEXT    NOT NULL,
            bid              REAL    NOT NULL,
            spot_rate        REAL    NOT NULL,
            implied_yield_pct REAL,
            snapshot_time    TEXT    NOT NULL,
            UNIQUE(date, period)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jpy_daily_date   ON jpy_swap_daily(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jpy_daily_period ON jpy_swap_daily(period)")
    log.info("Stage 2.0 신규 테이블 준비 완료 (jpy_swap_daily)")

    # ── Stage 3.5: Valuation 지표 테이블 ────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS valuation_erp (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            date         TEXT    NOT NULL UNIQUE,
            spy_pe       REAL,
            treasury_10y REAL,
            erp_pct      REAL,
            fetched_at   TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_erp_date ON valuation_erp(date)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS valuation_buffett (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            date         TEXT    NOT NULL UNIQUE,
            w5000        REAL,
            gdp_billions REAL,
            buffett_pct  REAL,
            percentile   REAL,
            fetched_at   TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_buffett_date ON valuation_buffett(date)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS valuation_cape (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            cape_ratio REAL    NOT NULL,
            fetched_at TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cape_date ON valuation_cape(date)")
    log.info("Stage 3.5 Valuation 테이블 준비 완료 (valuation_erp, valuation_buffett, valuation_cape)")

    # ── Stage 3.7: Leverage / Speculation 테이블 ─────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leverage_margin_debt (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT    NOT NULL UNIQUE,
            margin_debt_mil REAL    NOT NULL,
            free_credit_mil REAL,
            gdp_billions    REAL,
            margin_gdp_pct  REAL,
            net_credit_ratio REAL,
            fetched_at      TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_margin_date ON leverage_margin_debt(date)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leverage_put_call (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            date           TEXT    NOT NULL UNIQUE,
            put_call_ratio REAL    NOT NULL,
            fetched_at     TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pc_date ON leverage_put_call(date)")
    log.info("Stage 3.7 Leverage 테이블 준비 완료 (leverage_margin_debt, leverage_put_call)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS jpy_swap_status (
            id         INTEGER PRIMARY KEY DEFAULT 1,
            status     TEXT NOT NULL DEFAULT 'init',
            message    TEXT,
            updated_at TEXT NOT NULL
        )
    """)
    # 초기 상태 행 삽입 (없을 경우에만)
    conn.execute(
        "INSERT OR IGNORE INTO jpy_swap_status (id, status, updated_at) VALUES (1, 'init', ?)",
        (datetime.now(tz=KST).strftime("%Y-%m-%d %H:%M:%S KST"),),
    )
    log.info("JPY Swap 테이블 준비 완료")

    # ── 사용자(인증) 로그 테이블 ─────────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            email       TEXT NOT NULL PRIMARY KEY,
            name        TEXT,
            first_login TEXT NOT NULL,
            last_login  TEXT NOT NULL,
            last_ip     TEXT,
            login_count INTEGER NOT NULL DEFAULT 1
        )
    """)
    log.info("users 테이블 준비 완료")

    # ── AA 30D CP 수동 입력 테이블 ───────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS aa_manual (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            value      REAL    NOT NULL,
            note       TEXT,
            entered_at TEXT    NOT NULL
        )
    """)
    log.info("aa_manual 테이블 준비 완료")

    # ── TMRS 점수 이력 테이블 ─────────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tmrs_scores (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            calculated_at  TEXT    NOT NULL,
            trigger        TEXT    NOT NULL,
            total_score    REAL    NOT NULL,
            total_tier     TEXT    NOT NULL,
            l1_score       REAL,
            l2_score       REAL,
            l3_score       REAL,
            div_score      REAL,
            indicator_tiers TEXT,
            inverse_turkey INTEGER DEFAULT 0,
            interpretation TEXT,
            snapshot       TEXT,
            score_version  TEXT    DEFAULT 'v1.0'
        )
    """)
    # score_version 컬럼 마이그레이션 (기존 DB 호환)
    existing_tmrs_cols = [r[1] for r in conn.execute("PRAGMA table_info(tmrs_scores)").fetchall()]
    if "score_version" not in existing_tmrs_cols:
        conn.execute("ALTER TABLE tmrs_scores ADD COLUMN score_version TEXT DEFAULT 'v1.0'")
        conn.execute("UPDATE tmrs_scores SET score_version = 'v1.0' WHERE score_version IS NULL")
        log.info("tmrs_scores: score_version 컬럼 추가 + 기존 레코드 'v1.0' 태깅 완료")
    if "it_json" not in existing_tmrs_cols:
        conn.execute("ALTER TABLE tmrs_scores ADD COLUMN it_json TEXT")
    if "frag_json" not in existing_tmrs_cols:
        conn.execute("ALTER TABLE tmrs_scores ADD COLUMN frag_json TEXT")
    # Fragility 축(PR 6): 월·분기 FRED 시리즈 공용 저장소
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fred_series (
            series_id TEXT NOT NULL,
            date      TEXT NOT NULL,
            value     REAL,
            PRIMARY KEY (series_id, date)
        )
    """)
    log.info("tmrs_scores 테이블 준비 완료")

    # ── Stage 1: Layer 2 신규 지표 테이블 ───────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS single_b_oas (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            oas_bp     REAL    NOT NULL,
            fetched_at TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_single_b_oas_date ON single_b_oas(date)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS ig_oas (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL UNIQUE,
            oas_bp     REAL    NOT NULL,
            fetched_at TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ig_oas_date ON ig_oas(date)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS lqd_prices (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            date             TEXT    NOT NULL UNIQUE,
            close_price      REAL    NOT NULL,
            daily_change_pct REAL,
            fetched_at       TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lqd_prices_date ON lqd_prices(date)")

    log.info("Stage 1 신규 테이블 준비 완료 (single_b_oas, ig_oas, lqd_prices)")

    # ── Stage 2: HYG ETF 가격 테이블 ─────────────────────────────
    conn.execute("""
        CREATE TABLE IF NOT EXISTS hyg_prices (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            date             TEXT    NOT NULL UNIQUE,
            close_price      REAL    NOT NULL,
            daily_change_pct REAL,
            fetched_at       TEXT    NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_hyg_prices_date ON hyg_prices(date)")
    log.info("Stage 2 신규 테이블 준비 완료 (hyg_prices)")

    # ── Hotfix migration: BAMLH0A2HYBEY(Effective Yield) → BAMLH0A2HYB(OAS) ─
    # HYBEY는 국채금리+스프레드 합계(≈7%)이므로 bp 변환 시 700+bp — 항상 Crisis.
    # 올바른 HYB(OAS)는 현재 3.19% = 319bp (Normal).
    # 감지 조건: oas_bp > 650 레코드 삭제 (HYBEY 범위, 정상 OAS 이 범위 거의 없음)
    try:
        wrong_count = conn.execute(
            "SELECT COUNT(*) FROM single_b_oas WHERE oas_bp > 650"
        ).fetchone()[0]
        if wrong_count > 0:
            conn.execute("DELETE FROM single_b_oas WHERE oas_bp > 650")
            log.warning(
                f"[Single-B OAS] BAMLH0A2HYBEY 오류 데이터 {wrong_count}건 삭제 "
                "(Effective Yield → OAS 시리즈 마이그레이션)"
            )
    except Exception:
        pass  # 최초 실행 시 테이블 없을 수 있음 (무시)

    conn.commit()
    conn.close()


# ── FRED API ──────────────────────────────────────────────────

FRED_BREAKER_LIMIT = 4
_FRED_BREAKER = {"fails": 0, "open": False, "skipped": 0, "opened_at": 0.0}


def fetch_fred_observations(series_id: str, limit: int = 10, start: str = "2020-01-01") -> list | None:
    """
    FRED API에서 관측값을 가져옵니다.
    :param series_id: FRED 시리즈 코드 (예: BAMLH0A0HYM2)
    :param limit: 최근 몇 개 가져올지 (초기 로드 시 1000 사용)
    :return: observations 리스트 또는 None
    """
    api_key = os.environ.get("FRED_API_KEY")
    if not api_key:
        log.error("FRED_API_KEY 환경변수가 설정되지 않았습니다.")
        return None

    params = urllib.parse.urlencode({
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": limit,
        "observation_start": start,
    })
    url = f"{FRED_API_BASE}?{params}"

    # 연속 무응답 차단기 (감사 C6): FRED 서버가 응답하지 않는 시리즈가 연달아 나오면
    # 나머지 시리즈는 바로 건너뛴다. 시리즈마다 3회 × 15초를 기다리면 Actions 제한(20분)을 넘기 때문.
    if _FRED_BREAKER["open"]:
        if time.time() - _FRED_BREAKER["opened_at"] < 1800:  # 30분 뒤 다시 시도 (서버로 오래 띄울 때 대비)
            _FRED_BREAKER["skipped"] += 1
            return None
        _FRED_BREAKER.update(open=False, fails=0)

    _max_retries = 3
    _backoff = [2, 4, 8]  # 초 단위 대기 (지수 백오프)

    for attempt in range(1, _max_retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            observations = data.get("observations", [])
            log.info(f"[{series_id}] FRED에서 {len(observations)}개 관측값 수신")
            _FRED_BREAKER["fails"] = 0
            return observations
        except urllib.error.HTTPError as e:
            if e.code < 500:  # 400·404 등: 서버는 응답함(시리즈 문제) → 재시도·차단기 대상 아님
                log.error(f"[{series_id}] FRED API HTTP {e.code} — 재시도 생략")
                _FRED_BREAKER["fails"] = 0
                return None
            err = e
        except Exception as e:  # noqa: BLE001
            err = e
        wait = _backoff[attempt - 1] if attempt <= len(_backoff) else 8
        if attempt < _max_retries:
            log.warning(f"[{series_id}] FRED API 시도 {attempt}/{_max_retries} 실패: {err} — {wait}초 후 재시도")
            time.sleep(wait)
        else:
            log.error(f"[{series_id}] FRED API {_max_retries}회 모두 실패: {err}")
            _FRED_BREAKER["fails"] += 1
            if _FRED_BREAKER["fails"] >= FRED_BREAKER_LIMIT:
                _FRED_BREAKER.update(open=True, opened_at=time.time())
                log.error(f"[FRED] {FRED_BREAKER_LIMIT}개 시리즈 연속 무응답 — 이번 실행의 나머지 FRED 호출을 건너뜁니다")
            return None


def upsert_observations(table: str, observations: list) -> int:
    """
    관측값을 DB에 저장합니다.
    - 동일 날짜(UNIQUE date) 데이터는 INSERT OR IGNORE로 중복 저장 방지
    - '.' 값(결측치)은 건너뜁니다
    :return: 신규 저장된 건수
    """
    if not observations:
        return 0

    conn = get_db()
    inserted = 0
    fetched_at = now_kst_str()

    for obs in observations:
        date = obs.get("date", "")
        value_str = obs.get("value", ".")
        if value_str in (".", "") or not date:
            continue
        try:
            value = float(value_str)
        except ValueError:
            continue

        cursor = conn.execute(
            f"INSERT OR IGNORE INTO {table} (date, value, fetched_at) VALUES (?, ?, ?)",
            (date, value, fetched_at),
        )
        if cursor.rowcount > 0:
            inserted += 1

    conn.commit()
    conn.close()
    log.info(f"[{table}] 신규 저장: {inserted}건 (중복 무시)")
    return inserted


# ── 시간 유틸 ──────────────────────────────────────────────────

def now_kst() -> datetime:
    """현재 KST 시각을 반환합니다."""
    return datetime.now(tz=KST)


def now_kst_str() -> str:
    """현재 KST 시각을 문자열로 반환합니다."""
    return now_kst().strftime("%Y-%m-%d %H:%M:%S KST")


# ════════════════════════════════════════════════════════════════
# TMRS (TW Macro Risk Score) 엔진 — v1
# Layer 1(자금 45pt) + Layer 2(신용 30pt) + Layer 3(주식 15pt) + Divergence(10pt)
# ════════════════════════════════════════════════════════════════

_TIER_SCORE = {"normal": 0.00, "watch": 0.40, "stress": 0.75, "crisis": 1.00}
_TIER_META  = {
    "normal": {"ko": "정상",     "color": "#68d391", "emoji": "🟢"},
    "watch":  {"ko": "주의",     "color": "#f6ad55", "emoji": "🟡"},
    "stress": {"ko": "스트레스", "color": "#fc8181", "emoji": "🔴"},
    "crisis": {"ko": "위기",     "color": "#9b2c2c", "emoji": "🚨"},
}

# ── 지표별 해석 텍스트 (Signal Desk 상세 카드용) ─────────────────
# v1.0 통합문서 카테고리 3.4–3.6 요약
INDICATOR_INTERPRETATIONS: dict[str, str] = {
    "sofr_effr":      "담보(SOFR)·무담보(EFFR) 금리 괴리. 확대 시 단기 자금시장 스트레스 — 은행 간 신뢰 약화 신호.",
    "sofr_iorb":      "SOFR − 지준부리(IORB). SOFR 가 IORB 위로 올라가면 은행이 지준을 레포로 내보낼 유인이 생길 만큼 레포 자금이 귀한 상태 — 레포 배관 압력.",
    "srf_dw":         "SRF(상설 레포) 사용액 + Discount Window 주간 증가폭. 상시 잔액이 아니라 '새로 손을 벌리는 양'을 본다 — 은행·딜러의 긴급 조달 수요.",
    "term_premium":   "10년 국채 텀프리미엄(Kim-Wright, FRED THREEFYTP10). 장기채를 들고 있는 데 요구하는 보상 — 재정·인플레 불확실성과 국채 수요 약화를 반영. 수준(1%→2%)과 20영업일 상승폭(+0.10→+0.40%p) 중 큰 쪽으로 점수.",
    "auction":        "국채 입찰 수요(2·3·5·7·10·20·30년 이표채). 만기별 최신 입찰의 응찰률 하락, 프라이머리 딜러가 떠안은 비율 증가(Tail 대용)를 같은 만기 직전 6회 평균과 비교. 가장 약한 입찰이 점수, 다음 같은 만기 입찰까지 유지. 값은 0~100 수요 약화 지수.",
    "ai_credit":      "AI 인프라 차입자(CoreWeave, Nebius, Oracle, SoftBank) 신용위험. CDS 대신 주가·부채로 Merton 부도거리의 자기 과거 2년 백분위(중앙값 정상 → 하위 5% 위기)와 20% 외가격 풋 IV ÷ 실현변동성(1.0 → 1.6)을 7:3 으로 섞어 회사별 점수, 바스켓은 최약고리와 평균의 반반. 값은 가장 낮은 부도거리. 기사 CDS 는 data/manual/ai_cds.csv 에 넣으면 옆에 비교 표시(점수 미반영).",
    "ccc_oas":        "CCC 이하 등급 OAS. 가장 취약한 차입자의 조달 비용 — 부도 사이클이 가장 먼저 드러나는 곳.",
    "vix_term":       "VIX ÷ VIX3M. 평소엔 1 미만(중기 변동성이 더 비쌈). 1 이상 역전 = 당장의 공포가 중기보다 큼 — 헤지 수요 급증.",
    "vvix":           "VIX 의 변동성. VIX 자체는 낮아도 VVIX 가 오르면 꼬리 헤지 수요가 쌓이는 중.",
    "kre_spy":        "지역은행 ETF(KRE)의 S&P500 대비 20영업일 상대수익률. 예금 이탈·상업용 부동산 부실 등 은행 자금 압력이 주식시장에 반영되는 창.",
    "hyg_dd20":       "HYG 20거래일 고점 대비 낙폭. 일간 노이즈 대신 누적 하락 — HY 시장 유동성 압박의 지속성.",
    "cp_aa_spread":   "A2/P2 CP − AA 금리차. 확대 시 비은행 기업의 단기 조달 비용 급등 — CP 시장 경색.",
    "rrp":            "[참고 · cap=0] Fed RRP 잔고. QT 이후 0 근처가 새로운 정상이라 점수에서 제외하고 표시만 한다.",
    "sofr_term":      "[참고 · cap=0] SOFR 90일 평균 − 당일 SOFR. 금리 수준이 옮겨 가면 90일 평균이 늦게 따라오며 벌어지는 값이라 점수에서 제외하고 표시만 한다.",
    "discount_window": "Fed 긴급 창구 이용액. 급증 시 은행 시스템의 구조적 자금 조달 문제 — 최후 수단 사용.",
    "tga":            "재무부 현금 계좌(TGA) 주간 변화. 증가 = 시중 지준 흡수(점수 반영), 감소 = 유동성 공급(0점).",
    "hy_oas":         "고수익채권 OAS. 상승 시 Credit 시장 전반의 위험 회피 심화 — Funding stress 의 Credit 전이 신호.",
    "cp_effr":        "[보류 중 · cap=0] A2/P2 CP − EFFR 괴리. Stage 2.2 에서 A2/P2-AA 스프레드와 중복성 검토 후 정식 처리 예정.",
    "single_b_oas":   "Single-B 등급 OAS. HY 중 가장 위험한 등급. Credit 위험의 가장 민감한 선행 지표 — 319bp 이하는 정상.",
    "ig_oas":         "투자등급 OAS. 상승 시 우량 기업까지 Credit 스트레스 전이 — 최후 단계의 신호.",
    "lqd_daily":      "LQD 일간 변화율 (투자등급 채권 ETF). 급락 시 기관 투자자의 유동성 확보 매도 — IG 시장 경색.",
    "hyg_daily":      "[참고 · cap=0] HYG 일간 변화율. TMRS 점수는 20일 낙폭(hyg_dd20)으로 대체, Lindy Distance 입력으로만 사용.",
    "hyg_5day":       "HYG 5거래일 누적 변화율. 단기 노이즈를 줄인 HY 채권 시장 추세 — hyg_daily 의 확증 지표.",
    "move":           "채권 내재 변동성 (TMRS v2: Layer 1 배관으로 이동). 국채 담보가치·헤지비용 불안 — 금리발 자금 스트레스의 선행 신호.",
    "vix":            "주식 내재 변동성. 자금·신용 스트레스 대비 낮으면 Inverse Turkey 패턴 (시장 미반응 위험).",
    "skew":           "CBOE SKEW. 상승 시 꼬리 위험(tail risk) 프리미엄 급등 — 블랙스완 헤지 수요 증가.",
    "move_vix_ratio": "[참고 · cap=0] MOVE/VIX 비율. 채권 스트레스가 주식보다 앞설 때 상승 — Divergence 보조 지표.",
    # Stage 3.5 Valuation
    "erp":     "Equity Risk Premium = 주식 수익률(1/PE) − 10Y 국채. 낮을수록 주식이 채권 대비 비쌈. 금리 상승기 급락 경보.",
    "buffett": "Buffett Indicator = Wilshire 5000 / GDP × 100. 2015년 이후 percentile 기반 과대평가 척도.",
    "cape":    "Shiller CAPE (10년 평균 실질이익 기준 PE). 장기 평균 17, 닷컴 피크 44. 현재 수준이 역사적 어느 위치인지 판단.",
    # Stage 3.7 Leverage / Speculation
    "margin_gdp":       "Margin Debt / GDP. 경제 규모 대비 투자자 레버리지. 참고: 닷컴 정점 2.6%, 금융위기 직전 2.5%. 이력 최고치는 카드 메모에 데이터로 자동 표시. FINRA 는 전월 말 잔고를 다음 달 셋째 주쯤 공표.",
    "net_credit_ratio": "Net Credit Ratio = Free Credit / Margin Debt. 낮을수록 투자자 현금 소진 → 강제 청산 취약성 증대.",
    "put_call":         "[보류 중 · cap=0] CBOE Equity Put/Call Ratio. CBOE CDN Cloudflare 차단으로 현재 데이터 수집 불가. Nasdaq Data Link API key 등록 후 활성화 예정.",
}

# ── 지표별 임계값 설명 (단계별 텍스트, 상세 카드 표시용) ─────────
INDICATOR_THRESHOLDS: dict[str, list] = {
    # [normal_range, watch_range, stress_range, crisis_range]
    "sofr_effr":      ["< 0bp",     "0 ~ 3bp",    "3 ~ 8bp",     "> 8bp"],
    "sofr_iorb":      ["≤ 0bp",     "0 ~ 5bp",    "5 ~ 15bp",    "> 15bp"],
    "srf_dw":         ["< $0.5B",   "$0.5 ~ 5B",  "$5 ~ 20B",    "> $20B"],
    "term_premium":   ["s = 0",     "s < 0.4",    "s 0.4 ~ 1",   "≥ 2.0% 또는 20일 +0.40%p"],
    "auction":        ["평균 이상", "약간 약함",  "응찰률 −7.5% 또는 딜러 +5%p", "응찰률 −15% 또는 딜러 +10%p"],
    "ai_credit":      ["DD 백분위 ≥ 50", "s < 0.4",  "s 0.4 ~ 1",  "DD 하위 5%"],
    "ccc_oas":        ["< 900bp",   "900 ~ 1,100bp","1,100 ~ 1,500bp","> 1,500bp"],
    "vix_term":       ["< 0.90",    "0.90 ~ 1.00","1.00 ~ 1.10", "> 1.10"],
    "vvix":           ["< 90",      "90 ~ 110",   "110 ~ 140",   "> 140"],
    "kre_spy":        ["> -3%",     "-3 ~ -7%",   "-7 ~ -15%",   "< -15%"],
    "hyg_dd20":       ["> -1.0%",   "-1.0 ~ -2.5%","-2.5 ~ -5.0%","< -5.0%"],
    "cp_aa_spread":   ["< 20bp",    "20 ~ 35bp",  "35 ~ 50bp",   "> 50bp"],
    "rrp":            ["> $100B",   "$50 ~ 100B",  "$10 ~ 50B",   "< $10B"],
    "sofr_term":      ["< 5bp",     "5 ~ 15bp",   "15 ~ 30bp",   "> 30bp"],
    "discount_window":["$0",        "< $5,000M",  "< $50,000M",  "> $50,000M"],
    "tga":            ["증가 < $30B", "증가 $30 ~ 75B","증가 $75 ~ 150B","증가 > $150B"],
    "hy_oas":         ["< 3.0%",   "3.0 ~ 4.0%", "4.0 ~ 5.5%",  "> 5.5%"],
    "cp_effr":        ["< 0.30pp", "0.30 ~ 0.60pp","0.60 ~ 1.00pp","> 1.00pp"],
    "single_b_oas":   ["< 350bp",  "350 ~ 450bp","450 ~ 600bp",  "> 600bp"],
    "ig_oas":         ["< 100bp",  "100 ~ 130bp","130 ~ 180bp",  "> 180bp"],
    "lqd_daily":      ["> -0.5%",  "-0.5 ~ -1.0%","-1.0 ~ -2.0%","< -2.0%"],
    "hyg_daily":      ["> -0.3%",  "-0.3 ~ -0.7%","-0.7 ~ -1.5%","< -1.5%"],
    "hyg_5day":       ["< ±1.0%",  "±1.0 ~ 2.5%","±2.5 ~ 5.0%",  "> ±5.0%"],
    "move":           ["< 80",     "80 ~ 100",   "100 ~ 150",    "> 150"],
    "vix":            ["< 20",     "20 ~ 25",    "25 ~ 35",      "> 35"],
    "skew":           ["< 130",    "130 ~ 145",  "145 ~ 160",    "> 160"],
    "move_vix_ratio": ["< 4",      "4 ~ 5",      "5 ~ 6",        "> 6"],
    # Stage 3.5 Valuation
    "erp":     ["> 3.0%",    "1.5 ~ 3.0%",  "0.0 ~ 1.5%",   "< 0.0%"],
    "put_call":         ["≥ 0.60",   "0.50 ~ 0.60", "0.40 ~ 0.50",  "< 0.40"],
}
# Fragility 지표(버핏·CAPE·Margin/GDP·Net Credit 등)는 값 구간이 아니라 Fragility 점수(장기 백분위+속도)로
# 등급을 매긴다(_frag_tier). 카드 임계표도 같은 기준을 보여 준다(감사 B9: 표 '위기' vs 등급 '스트레스' 불일치).
_FRAG_TH_ROW = ["점수 < 0.25", "0.25 ~ 0.50", "0.50 ~ 0.75", "≥ 0.75"]

# LDS v2 는 아래 LDS_V2_SPEC / calculate_composite_lds 참고.


def _frag_keys() -> list:
    try:
        import fragility as _fr
        return list(_fr.FRAG_SPEC.keys())
    except Exception:
        return ["buffett", "cape", "margin_gdp", "net_credit_ratio"]


def _coverage_from_snapshot(snapshot: dict) -> dict:
    """TMRS_SPEC 기준 레이어별 커버리지 (유효 지표 수 / 정의된 지표 수).

    valid   : 데이터가 있고 stale 이 아닌 지표 수
    defined : TMRS_SPEC 에 정의된 지표 수
    stale   : 데이터는 있으나 오래되어 제외된 지표 키
    missing : 데이터가 없는 지표 키
    """
    result: dict = {}
    tot_valid = tot_def = 0
    for lyr in (1, 2, 3):
        keys = [k for k, v in TMRS_SPEC.items() if v["layer"] == lyr]
        valid   = [k for k in keys if k in snapshot and not snapshot[k].get("stale")]
        stale   = [k for k in keys if k in snapshot and snapshot[k].get("stale")]
        missing = [k for k in keys if k not in snapshot]
        result[str(lyr)] = {
            "valid": len(valid), "defined": len(keys),
            "pct": round(len(valid) / len(keys) * 100, 1) if keys else 0.0,
            "cap_valid": sum(TMRS_SPEC[k]["cap"] for k in valid),
            "cap_defined": sum(TMRS_SPEC[k]["cap"] for k in keys),
            "stale": stale, "missing": missing,
        }
        tot_valid += len(valid)
        tot_def   += len(keys)
    result["overall"] = round(tot_valid / tot_def * 100, 1) if tot_def else 0.0
    return result


# ── LDS v2 (2026-12-08 합의) ────────────────────────────────────────
#  σ거리 = (장벽 − 현재) / (σ × √20),  σ = max(최근 20일 일변화 σ, 장기 중앙값 σ)
#  LDS_i = min(σ거리 / 4, 1) (0 미만은 0) · 가중평균 + 최약고리 등급 하향
#  20일 도달확률 3종: 정규 2(1−Φ(d)), 팻테일 t3(분산 1), 최대무지 Beta(m+1, n−m) 중앙값·95% 상한
LDS_V2_SPEC: dict = {
    "single_b_oas": {"name": "Single-B OAS",          "barrier": 600.0,  "dir": "above", "w": 6, "unit": "bp"},
    "cp_aa_spread": {"name": "CP 스프레드",            "barrier": 50.0,   "dir": "above", "w": 6, "unit": "bp"},
    "ccc_oas":      {"name": "CCC OAS",               "barrier": 1500.0, "dir": "above", "w": 5, "unit": "bp"},
    "hy_oas":       {"name": "HY OAS",                "barrier": 7.0,    "dir": "above", "w": 4, "unit": "%"},
    "ai_credit":    {"name": "AI 신용 (최약 부도거리)", "barrier": None,   "dir": "below", "w": 4, "unit": "σ"},
    "hyg_dd20":     {"name": "HYG 20일 낙폭",          "barrier": -5.0,   "dir": "below", "w": 3, "unit": "%"},
}
LDS_HORIZON = 20


def _lds_series(conn, key: str) -> list[float]:
    """지표별 일별 값 (오래된 → 최신)."""
    if key in ("single_b_oas", "ccc_oas"):
        rows = conn.execute(f"SELECT oas_bp v FROM {key} ORDER BY date").fetchall()
        return [r["v"] for r in rows if r["v"] is not None]
    if key == "hy_oas":
        return [r["value"] for r in conn.execute("SELECT value FROM hy_index ORDER BY date").fetchall()
                if r["value"] is not None]
    if key == "cp_aa_spread":
        rows = conn.execute("SELECT (c.value - a.value) * 100 v FROM cp_30d c JOIN aa_fred a ON a.date = c.date "
                            "ORDER BY c.date").fetchall()
        if len(rows) < 30:
            rows = conn.execute("SELECT (c.value - a.value) * 100 v FROM cp_30d c JOIN aa_manual a "
                                "ON a.date = c.date ORDER BY c.date").fetchall()
        return [r["v"] for r in rows if r["v"] is not None]
    if key == "hyg_dd20":
        closes = [r["close_price"] for r in conn.execute(
            "SELECT close_price FROM hyg_prices WHERE close_price IS NOT NULL ORDER BY date").fetchall()]
        return [(closes[i] / max(closes[i - 20:i + 1]) - 1) * 100 for i in range(20, len(closes))]
    return []


def _daily_sigma(xs: list[float]) -> tuple[float | None, float | None]:
    """(최근 20일 일변화 σ, 롤링 20일 σ 의 장기 중앙값)."""
    import statistics
    d = [xs[i] - xs[i - 1] for i in range(1, len(xs))]
    if len(d) < 21:
        return None, None
    recent = statistics.pstdev(d[-20:])
    rolls = [statistics.pstdev(d[i - 20:i]) for i in range(20, len(d) + 1, 5)]
    return recent, (statistics.median(rolls) if rolls else None)


def _t3_sf(x: float) -> float:
    """분산 1 로 맞춘 Student-t(자유도 3) 의 상측 꼬리 P(X > x)."""
    import math
    t = x * math.sqrt(3.0)              # 분산 3 인 t3 로 환산
    u = t / math.sqrt(3.0)
    cdf = 0.5 + (u / (1 + u * u) + math.atan(u)) / math.pi
    return max(0.0, 1.0 - cdf)


def _betacf(a, b, x):
    import math
    MAXIT, EPS, FPMIN = 200, 3e-12, 1e-300
    qab, qap, qam = a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > FPMIN else FPMIN)
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d; d = FPMIN if abs(d) < FPMIN else d
        c = 1 + aa / c; c = FPMIN if abs(c) < FPMIN else c
        d = 1 / d; h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d; d = FPMIN if abs(d) < FPMIN else d
        c = 1 + aa / c; c = FPMIN if abs(c) < FPMIN else c
        d = 1 / d; de = d * c; h *= de
        if abs(de - 1) < EPS:
            break
    return h


def _betainc(a, b, x):
    import math
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x))
    if x < (a + 1) / (a + b + 2):
        return bt * _betacf(a, b, x) / a
    return 1 - bt * _betacf(b, a, 1 - x) / b


def beta_quantile(q: float, a: float, b: float) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if _betainc(a, b, mid) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _max_ignorance(xs: list[float], dist: float, sign: int) -> tuple[int, int]:
    """겹치지 않는 20일 구간 중 시작점 대비 장벽 방향으로 dist 이상 움직인 구간 수 (m, n)."""
    m = n = 0
    H = LDS_HORIZON
    for s in range(0, len(xs) - H, H):
        base = xs[s]
        worst = max(sign * (x - base) for x in xs[s + 1:s + H + 1])
        n += 1
        if worst >= dist:
            m += 1
    return m, n


def _hit_probs(sigma_d: float, m: int | None, n: int | None) -> dict:
    import math
    p_norm = min(1.0, 2 * (1 - _norm_cdf(sigma_d))) if sigma_d > 0 else 1.0
    p_t3 = min(1.0, 2 * _t3_sf(sigma_d)) if sigma_d > 0 else 1.0
    out = {"p_normal": round(p_norm, 4), "p_t3": round(p_t3, 4), "p_mi_med": None, "p_mi_hi": None,
           "mi_m": m, "mi_n": n}
    if n and n >= 10:
        out["p_mi_med"] = round(beta_quantile(0.5, m + 1, n - m), 4)
        out["p_mi_hi"] = round(beta_quantile(0.95, m + 1, n - m), 4)
    # ⚠ 판정은 실측 '중앙값'까지만 사용. 이력이 2~4년(20일 구간 30~60개)이라 0회 관측이어도
    # 95% 상한이 5~10% 로 나와 ⚠ 가 상시 켜지기 때문. 상한은 화면에 함께 표시.
    ps = [p for p in (out["p_normal"], out["p_t3"], out["p_mi_med"]) if p is not None]
    out["warn"] = bool(ps and max(ps) > 0.05)
    return out


def _lds_one(xs: list[float], barrier: float, direction: str) -> dict | None:
    import math
    if len(xs) < 41:
        return None
    sig_r, sig_l = _daily_sigma(xs)
    sig = max(s for s in (sig_r, sig_l) if s is not None) if (sig_r or sig_l) else None
    if not sig:
        return None
    x = xs[-1]
    sign = 1 if direction == "above" else -1
    dist = sign * (barrier - x)                       # 장벽까지 남은 거리 (원 단위)
    sigma_d = dist / (sig * math.sqrt(LDS_HORIZON))
    m, n = _max_ignorance(xs, dist, sign) if dist > 0 else (None, None)
    r = dict(value=round(x, 4), barrier=barrier, sigma_d=round(sigma_d, 3),
             lds=round(max(0.0, min(sigma_d / 4, 1.0)), 3),
             sigma_daily=round(sig, 5), sigma_recent=round(sig_r, 5) if sig_r else None,
             sigma_long=round(sig_l, 5) if sig_l else None)
    r.update(_hit_probs(sigma_d, m, n))
    return r


_LDS_TIERS = ["lindy", "pre_lindy", "hazard_rising", "absorption_imminent"]


def calculate_composite_lds(snapshot: dict) -> dict:
    """LDS v2: 지표별 σ거리 → LDS_i, 가중평균, 최약고리(LDS_i ≤ 0.25)가 있으면 등급 한 단계 하향."""
    individual: dict = {}
    conn = get_db()
    try:
        for key, cfg in LDS_V2_SPEC.items():
            if key == "ai_credit":
                rows = conn.execute(
                    "SELECT a.* FROM ai_credit a JOIN (SELECT symbol, MAX(date) d FROM ai_credit GROUP BY symbol) m "
                    "ON a.symbol = m.symbol AND a.date = m.d").fetchall()
                best = None
                for r in rows:
                    if r["dd"] is None or r["dd_p5"] is None or not r["dd_sig_d"]:
                        continue
                    import math
                    dist = r["dd"] - r["dd_p5"]
                    sd = dist / (r["dd_sig_d"] * math.sqrt(LDS_HORIZON))
                    cand = dict(value=r["dd"], barrier=round(r["dd_p5"], 3), sigma_d=round(sd, 3),
                                lds=round(max(0.0, min(sd / 4, 1.0)), 3), sigma_daily=r["dd_sig_d"],
                                company=AI_CREDIT_NAMES.get(r["symbol"], r["symbol"]))
                    cand.update(_hit_probs(sd, r["mi_m"], r["mi_n"]))
                    if best is None or sd < best["sigma_d"]:
                        best = cand
                if best:
                    best.update(name=cfg["name"] + f" · {best['company']}", unit=cfg["unit"], weight=cfg["w"])
                    individual[key] = best
                continue
            xs = _lds_series(conn, key)
            ind = snapshot.get(key) or {}
            if ind.get("value") is not None and xs and abs(xs[-1] - ind["value"]) > 1e-9:
                xs = xs + [ind["value"]]               # 스냅샷 값이 더 최신이면 이어 붙임
            r = _lds_one(xs, cfg["barrier"], cfg["dir"])
            if r:
                r.update(name=cfg["name"], unit=cfg["unit"], weight=cfg["w"])
                individual[key] = r
    finally:
        conn.close()

    tw = sum(v["weight"] for v in individual.values())
    composite = round(sum(v["lds"] * v["weight"] for v in individual.values()) / tw, 3) if tw else 0.0
    idx = 0 if composite > 0.50 else 1 if composite > 0.25 else 2 if composite > 0.10 else 3
    weakest = min(individual.items(), key=lambda kv: kv[1]["lds"]) if individual else None
    downgraded = bool(weakest and weakest[1]["lds"] <= 0.25 and idx < 3)
    if downgraded:
        idx += 1
    return {
        "version":    "v2",
        "composite":  composite,
        "individual": individual,
        "tier":       _LDS_TIERS[idx],
        "downgraded": downgraded,
        "weakest":    weakest[0] if weakest else None,
        "warn_any":   any(v.get("warn") for v in individual.values()),
        "alert":      _LDS_TIERS[idx] == "absorption_imminent",
    }


def calculate_valuation_composite(snapshot: dict) -> dict:
    """3개 Valuation 지표 (ERP/Buffett/CAPE) 의 가중 평균 normalized score.
    Regime Map Y축으로 사용. 0=저평가, 1=극단적 과대평가.
    """
    _VAL_SPEC = {
        "erp":     {"weight": 3, "normal": 3.0, "crisis": 0.0, "direction": "inverse"},
        "buffett": {"weight": 2, "normal": 50.0, "crisis": 90.0, "direction": "percentile"},
        "cape":    {"weight": 2, "normal": 20.0, "crisis": 36.0, "direction": "normal"},
    }
    weighted_sum = 0.0
    total_weight = 0
    individual: dict = {}

    for key, cfg in _VAL_SPEC.items():
        ind = snapshot.get(key, {})
        val = ind.get("value")
        if val is None:
            continue
        if cfg["direction"] == "inverse":
            norm = max(0.0, min(1.0, (cfg["normal"] - val) / (cfg["normal"] - cfg["crisis"])))
        elif cfg["direction"] == "percentile":
            pct = ind.get("percentile", 50.0) or 50.0
            norm = max(0.0, min(1.0, (pct - cfg["normal"]) / (cfg["crisis"] - cfg["normal"])))
        else:
            norm = max(0.0, min(1.0, (val - cfg["normal"]) / (cfg["crisis"] - cfg["normal"])))
        individual[key] = {"value": val, "norm": round(norm, 3), "tier": ind.get("tier", "normal")}
        weighted_sum += norm * cfg["weight"]
        total_weight += cfg["weight"]

    composite = round(weighted_sum / total_weight, 3) if total_weight > 0 else 0.0
    return {
        "composite":    composite,
        "individual":   individual,
        "regime_label": "high" if composite > 0.5 else "low",
        "data_count":   total_weight,
    }


def _tier(value: float, bounds: list) -> str:
    """bounds: [(upper_exclusive, tier), ..., (None, 'crisis')] 낮은 위험 → 높은 위험 순"""
    for upper, t in bounds:
        if upper is None or value < upper:
            return t
    return bounds[-1][1]


# ════════════════════════════════════════════════════════════════
# TMRS v2.0 — 2026-12-08 개편
#  · 지표 점수: 정상 경계 0 → 위기 경계 1 선형 연속 점수
#  · 레이어 점수 = 가중치 × Σ(cap·s) ÷ Σ(유효 지표 cap)  → 항상 100점 만점
#  · 결측·stale 지표는 분자·분모에서 함께 제외
#  · 레이어: L1 자금·금리 배관 45 / L2 신용 30 / L3 시장 반응 15 / Divergence 10
#  · layer "F" = Fragility(점수 미반영, 별도 축) — fragility.py 로 독립 점수화(IT 승수·Regime Map)
# ════════════════════════════════════════════════════════════════

LAYER_WEIGHTS = {1: 45.0, 2: 30.0, 3: 15.0}

# TMRS 점수에 들어가는 지표 정의 (key → layer, cap). 커버리지 계산 기준.

def move_vix_same_day(conn=None, n: int = 2) -> list:
    """MOVE ÷ VIX 를 두 지수가 모두 있는 날짜끼리 계산 (최근 n일, 최신 먼저).
    Signal Desk 와 Volatility 탭이 같은 함수를 써서 같은 값을 보이게 한다(감사 B1)."""
    own = conn is None
    conn = conn or get_db()
    try:
        rows = conn.execute(
            "SELECT m.date AS date, m.value AS move, v.value AS vix FROM move_index m "
            "JOIN vix_index v ON v.date = m.date WHERE v.value > 0 ORDER BY m.date DESC LIMIT ?",
            (n,)).fetchall()
    except Exception as e:
        log.warning(f"[MOVE/VIX] 같은 날짜 조회 실패: {e}")
        rows = []
    finally:
        if own:
            conn.close()
    return [{"date": r["date"], "move": r["move"], "vix": r["vix"], "ratio": r["move"] / r["vix"]} for r in rows]

TMRS_SPEC: dict = {
    # L1 자금·금리 배관
    "sofr_iorb":     {"layer": 1, "cap": 6},
    "cp_aa_spread":  {"layer": 1, "cap": 6},
    "srf_dw":        {"layer": 1, "cap": 5},
    "move":          {"layer": 1, "cap": 5},
    "tga":           {"layer": 1, "cap": 3},
    "sofr_term":     {"layer": 1, "cap": 0},   # 2026-12-28 cap 0: 금리 경로 흔적(감사 A4)
    "auction":       {"layer": 1, "cap": 4},
    "term_premium":  {"layer": 1, "cap": 4},
    # L2 신용
    "single_b_oas":  {"layer": 2, "cap": 6},
    "ccc_oas":       {"layer": 2, "cap": 5},
    "ai_credit":     {"layer": 2, "cap": 5},
    "hy_oas":        {"layer": 2, "cap": 4},
    "hyg_dd20":      {"layer": 2, "cap": 4},
    "ig_oas":        {"layer": 2, "cap": 3},
    "lqd_daily":     {"layer": 2, "cap": 2},
    # L3 시장 반응
    "vix":           {"layer": 3, "cap": 4},
    "vix_term":      {"layer": 3, "cap": 4},
    "vvix":          {"layer": 3, "cap": 3},
    "skew":          {"layer": 3, "cap": 3},
    "kre_spy":       {"layer": 3, "cap": 3},
}

# 데이터 신선도 한도 (달력일 기준)
_STALE_DAYS = {"D": 7, "W": 14, "M": 100, "Q": 300}


def _lin_score(value: float, normal: float, crisis: float) -> float:
    """정상 경계 → 0, 위기 경계 → 1 선형 보간 (0~1 클리핑). 방향은 normal/crisis 대소로 판단."""
    if value is None or normal == crisis:
        return 0.0
    s = (value - normal) / (crisis - normal)
    return round(max(0.0, min(1.0, s)), 4)


def _tier_from_s(s: float) -> str:
    """복합 지표용 색 등급: s=0 정상, 0~0.4 주의, 0.4~1 스트레스, 1 위기."""
    if s <= 0:
        return "normal"
    if s < 0.4:
        return "watch"
    if s < 1.0:
        return "stress"
    return "crisis"


# 야후 일봉으로 계산하는 미국 시장 지표 — 서로 날짜가 같아야 정상 (다르면 '지연' 표시)
US_DAILY_KEYS = ("vix", "vix_term", "vvix", "kre_spy", "hyg_dd20", "hyg_daily", "lqd_daily")


def _is_stale(date_str, freq: str) -> bool:
    if not date_str:
        return True
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    age = (now_kst().date() - d).days
    return age > _STALE_DAYS.get(freq, 7)


def _frag_dirs() -> dict:
    import fragility as _fr
    return {k: v["dir"] for k, v in _fr.FRAG_SPEC.items()}


FRAG_DIR = _frag_dirs()


def _frag_tier(s: float) -> str:
    """Fragility 지표 등급: 0.25 / 0.50 / 0.75."""
    return "normal" if s < 0.25 else "watch" if s < 0.50 else "stress" if s < 0.75 else "crisis"


def _compute_fragility_axis(conn) -> dict:
    """fragility.compute_fragility 를 DB 에 연결. 실패해도 TMRS 계산은 계속."""
    import fragility as _fr

    def _ser(rows):
        out = []
        for r in rows:
            try:
                out.append((datetime.strptime(str(r[0])[:10], "%Y-%m-%d").date(), float(r[1])))
            except (TypeError, ValueError):
                continue
        return out

    def get_series(sid):
        return _ser(conn.execute(
            "SELECT date, value FROM fred_series WHERE series_id=? ORDER BY date", (sid,)).fetchall())

    def get_table_series(table, col):
        return _ser(conn.execute(
            f"SELECT date, {col} FROM {table} WHERE {col} IS NOT NULL ORDER BY date").fetchall())

    try:
        return _fr.compute_fragility(get_series, get_table_series, today=now_kst().date())
    except Exception as exc:  # noqa: BLE001
        log.error(f"[Fragility] 계산 오류: {exc}")
        return {"value": None, "score100": None, "groups": {}, "items": {}, "error": str(exc)[:200]}


def _compute_tmrs(trigger: str = "manual") -> dict:
    """TMRS v2 점수를 계산하고 DB에 저장한 뒤 결과 dict를 반환합니다."""
    conn = get_db()
    inds: dict = {}

    def add(key, name, layer, cap, value, unit, tier, score, date, freq="D", **extra):
        inds[key] = dict(name=name, layer=layer, cap=cap, value=value, unit=unit,
                         tier=tier, score=score, date=date, freq=freq, **extra)

    # ── Layer 1: 자금·금리 배관 ────────────────────────────────────
    sofr = conn.execute("SELECT date, rate FROM nyfed_sofr ORDER BY date DESC LIMIT 1").fetchone()

    # 1-a. SOFR − IORB (bp) — 레포 압력. SOFR−EFFR 대체
    #      같은 날짜끼리 비교: SOFR 날짜 이하의 가장 최근 IORB (FOMC 직후 IORB 가 먼저 바뀌면 날짜가 어긋남)
    iorb = (conn.execute("SELECT date, value FROM iorb WHERE date <= ? ORDER BY date DESC LIMIT 1",
                         (sofr["date"],)).fetchone() if sofr else None)
    iorb_latest = conn.execute("SELECT date, value FROM iorb ORDER BY date DESC LIMIT 1").fetchone()
    FETCH_DIAG["sofr_iorb"] = {
        "sofr_date": sofr["date"] if sofr else None, "sofr": sofr["rate"] if sofr else None,
        "iorb_date": iorb["date"] if iorb else None, "iorb": iorb["value"] if iorb else None,
        "iorb_latest_date": iorb_latest["date"] if iorb_latest else None,
        "iorb_latest": iorb_latest["value"] if iorb_latest else None,
    }
    if sofr and iorb:
        v = round((sofr["rate"] - iorb["value"]) * 100, 2)
        note = [f"SOFR {sofr['rate']:.2f}% ({sofr['date']}) − IORB {iorb['value']:.2f}% ({iorb['date']})"]
        if iorb_latest and iorb_latest["value"] != iorb["value"]:
            note.append(f"IORB 변경: {iorb_latest['date']}부터 {iorb_latest['value']:.2f}% (SOFR 해당일 자료가 나오면 반영)")
        add("sofr_iorb", "SOFR − IORB", 1, 6, v, "bp",
            _tier(v, [(0, "normal"), (5, "watch"), (15, "stress"), (None, "crisis")]),
            _lin_score(v, 0, 15), sofr["date"], note=note)

    # 1-b. A2/P2 − AA CP 스프레드 (bp) — 같은 날짜끼리 비교. AA: FRED 자동 → 수동 입력 폴백
    cp_row = conn.execute(
        "SELECT c.date AS date, c.value AS cp, a.value AS aa FROM cp_30d c "
        "JOIN aa_fred a ON a.date = c.date ORDER BY c.date DESC LIMIT 1"
    ).fetchone()
    aa_src = "FRED"
    if not cp_row:
        cp_row = conn.execute(
            "SELECT c.date AS date, c.value AS cp, a.value AS aa FROM cp_30d c "
            "JOIN aa_manual a ON a.date = c.date ORDER BY c.date DESC LIMIT 1"
        ).fetchone()
        aa_src = "수동"
    if cp_row:
        v = round((cp_row["cp"] - cp_row["aa"]) * 100, 2)
        add("cp_aa_spread", "CP 스프레드 (A2/P2−AA)", 1, 6, v, "bp",
            _tier(v, [(20, "normal"), (35, "watch"), (50, "stress"), (None, "crisis")]),
            _lin_score(v, 20, 50), cp_row["date"], aa_source=aa_src)

    # 1-c. SRF + Discount Window ($B) — 주간 증가폭 + 최근 SRF 사용액
    dw_rows = conn.execute("SELECT date, value FROM discount_window ORDER BY date DESC LIMIT 2").fetchall()
    srf = conn.execute(
        "SELECT op_date, total_accepted_bil FROM fedop_rp ORDER BY op_date DESC LIMIT 1"
    ).fetchone()
    # 감사 A1: SRF 를 못 받은 날(기록 없음·오래됨)은 0 으로 두지 않고 지표 전체를 결측 처리한다.
    #          오퍼레이션이 있었고 사용액이 0 인 날은 0 (정상).
    srf_ok = bool(srf) and srf["total_accepted_bil"] is not None and not _is_stale(srf["op_date"], "D")
    if len(dw_rows) >= 2 and not srf_ok:
        log.warning("[TMRS] SRF 수집 없음 → srf_dw 결측 처리")
    if len(dw_rows) >= 2 and srf_ok:
        dw_chg = (dw_rows[0]["value"] - dw_rows[1]["value"]) / 1_000  # $백만 → $B
        srf_b = float(srf["total_accepted_bil"])
        v = round(max(0.0, dw_chg) + srf_b, 2)
        add("srf_dw", "SRF + Discount Window 증가", 1, 5, v, "$B",
            _tier(v, [(0.5, "normal"), (5, "watch"), (20, "stress"), (None, "crisis")]),
            _lin_score(v, 0.5, 20), dw_rows[0]["date"], freq="W",
            dw_level_b=round(dw_rows[0]["value"] / 1_000, 2), dw_chg_b=round(dw_chg, 2),
            srf_b=round(srf_b, 2))

    # 1-d. MOVE — L3 에서 이동 (채권 변동성 = 담보·금리 배관)
    mv = conn.execute("SELECT date, value FROM move_index ORDER BY date DESC LIMIT 1").fetchone()
    if mv and mv["value"]:
        v = mv["value"]
        add("move", "MOVE Index", 1, 5, v, "",
            _tier(v, [(80, "normal"), (100, "watch"), (150, "stress"), (None, "crisis")]),
            _lin_score(v, 80, 150), mv["date"])

    # 1-e. TGA 주간 증가 ($B) — 증가(지준 흡수)만 점수, 감소(유동성 공급)는 0
    tga_rows = conn.execute("SELECT date, value FROM tga_balance ORDER BY date DESC LIMIT 2").fetchall()
    if len(tga_rows) >= 2:
        v = round((tga_rows[0]["value"] - tga_rows[1]["value"]) / 1_000, 1)
        drain = max(0.0, v)
        add("tga", "TGA 주간변화 (주간 평균)", 1, 3, v, "$B",
            _tier(drain, [(30, "normal"), (75, "watch"), (150, "stress"), (None, "crisis")]),
            _lin_score(drain, 30, 150), tga_rows[0]["date"], freq="W")

    # 1-f. SOFR 90일 평균 괴리 (SOFR90DAYAVG − SOFR, bp) — 참고 표시만(cap 0, 2026-12-28 감사 A4)
    #      금리 수준이 옮겨 가면 90일 평균이 늦게 따라와 벌어지는 값이라 조달 스트레스 신호가 아니다.
    sofr_90 = conn.execute("SELECT date, value FROM sofr_90d ORDER BY date DESC LIMIT 1").fetchone()
    if sofr and sofr_90:
        v = round((sofr_90["value"] - sofr["rate"]) * 100, 2)
        add("sofr_term", "SOFR 90일 평균 괴리", 1, 0, v, "bp",
            _tier(abs(v), [(5, "normal"), (15, "watch"), (30, "stress"), (None, "crisis")]),
            _lin_score(abs(v), 5, 30), sofr["date"])

    # 1-g. 10Y 텀프리미엄 (Kim-Wright, %) — 수준 + 20영업일 변화
    tp_rows = conn.execute("SELECT date, value FROM term_premium ORDER BY date DESC LIMIT 21").fetchall()
    if tp_rows:
        lvl = tp_rows[0]["value"]
        chg = round(lvl - tp_rows[-1]["value"], 3) if len(tp_rows) >= 21 else None
        s_l = _lin_score(lvl, 1.0, 2.0)
        s_c = _lin_score(chg, 0.10, 0.40) if chg is not None else 0.0
        s = max(s_l, s_c)
        add("term_premium", "10Y 텀프리미엄", 1, 4, round(lvl, 3), "%",
            _tier_from_s(s), s, tp_rows[0]["date"], freq="W", chg20=chg,
            note=[f"수준 {lvl:.2f}% (s={s_l:.2f}) · 20영업일 변화 "
                  + (f"{chg:+.2f}%p (s={s_c:.2f})" if chg is not None else "—")])

    # 1-h. 국채 입찰 — 만기별 최신 입찰 중 가장 약한 것. 다음 같은 만기 입찰까지 유지
    panel = _auction_panel(conn)
    # 만기별 입찰은 월 1회 → 45일 넘은 결과는 다음 입찰 누락으로 보고 제외
    recent = [a for a in panel
              if (now_kst().date() - datetime.strptime(a["date"], "%Y-%m-%d").date()).days <= 45]
    if recent:
        worst = max(recent, key=lambda a: (a["s"], a["date"]))
        latest = max(recent, key=lambda a: a["date"])
        add("auction", "국채 입찰 수요", 1, 4, round(worst["s"] * 100, 1), "",
            _tier_from_s(worst["s"]), worst["s"], latest["date"], freq="M",
            worst_term=worst["term"],
            note=[a["memo"] for a in sorted(recent, key=lambda a: a["date"], reverse=True)],
            auctions=recent)

    # 참고: RRP 잔고 — 0 근처가 새로운 정상. 표시만 (cap 0)
    rrp = conn.execute("SELECT date, total_amt_billions FROM nyfed_rrp ORDER BY date DESC LIMIT 1").fetchone()
    if rrp and rrp["total_amt_billions"] is not None:
        v = rrp["total_amt_billions"]
        add("rrp", "RRP 잔고", 1, 0, v, "B$",
            _tier(-v, [(-100, "normal"), (-50, "watch"), (-10, "stress"), (None, "crisis")]),
            0.0, rrp["date"])

    # ── Layer 2: 신용 ─────────────────────────────────────────────
    hy = conn.execute("SELECT date, value FROM hy_index ORDER BY date DESC LIMIT 1").fetchone()
    if hy:
        v = hy["value"]
        add("hy_oas", "HY OAS", 2, 4, v, "%",
            _tier(v, [(3.0, "normal"), (4.0, "watch"), (5.5, "stress"), (None, "crisis")]),
            _lin_score(v, 3.0, 5.5), hy["date"])

    sb_row = conn.execute("SELECT date, oas_bp FROM single_b_oas ORDER BY date DESC LIMIT 1").fetchone()
    if sb_row and sb_row["oas_bp"]:
        v = sb_row["oas_bp"]
        add("single_b_oas", "Single-B OAS", 2, 6, v, "bp",
            _tier(v, [(350, "normal"), (450, "watch"), (600, "stress"), (None, "crisis")]),
            _lin_score(v, 350, 600), sb_row["date"])

    ccc_row = conn.execute("SELECT date, oas_bp FROM ccc_oas ORDER BY date DESC LIMIT 1").fetchone()
    if ccc_row and ccc_row["oas_bp"]:
        v = ccc_row["oas_bp"]
        add("ccc_oas", "CCC OAS", 2, 5, v, "bp",
            _tier(v, [(900, "normal"), (1100, "watch"), (1500, "stress"), (None, "crisis")]),
            _lin_score(v, 900, 1500), ccc_row["date"])

    ig_row = conn.execute("SELECT date, oas_bp FROM ig_oas ORDER BY date DESC LIMIT 1").fetchone()
    if ig_row and ig_row["oas_bp"]:
        v = ig_row["oas_bp"]
        add("ig_oas", "IG OAS", 2, 3, v, "bp",
            _tier(v, [(100, "normal"), (130, "watch"), (180, "stress"), (None, "crisis")]),
            _lin_score(v, 100, 180), ig_row["date"])

    lqd_row = conn.execute(
        "SELECT date, daily_change_pct FROM lqd_prices WHERE daily_change_pct IS NOT NULL "
        "ORDER BY date DESC LIMIT 1"
    ).fetchone()
    if lqd_row and lqd_row["daily_change_pct"] is not None:
        v = lqd_row["daily_change_pct"]
        add("lqd_daily", "LQD 일간 변화율", 2, 2, v, "%",
            _tier(-v, [(0.5, "normal"), (1.0, "watch"), (2.0, "stress"), (None, "crisis")]),
            _lin_score(-v, 0.5, 2.0), lqd_row["date"])

    # HYG 20일 고점 대비 낙폭 (%) — HYG 일간·5일 대체
    hyg_rows = conn.execute(
        "SELECT date, close_price, daily_change_pct FROM hyg_prices ORDER BY date DESC LIMIT 21"
    ).fetchall()
    if len(hyg_rows) >= 21:
        last  = hyg_rows[0]["close_price"]
        peak  = max(r["close_price"] for r in hyg_rows if r["close_price"])
        if last and peak:
            dd = round((last / peak - 1) * 100, 3)   # 0 이하
            add("hyg_dd20", "HYG 20일 고점 대비 낙폭", 2, 4, dd, "%",
                _tier(-dd, [(1.0, "normal"), (2.5, "watch"), (5.0, "stress"), (None, "crisis")]),
                _lin_score(-dd, 1.0, 5.0), hyg_rows[0]["date"])
    # 참고: HYG 일간 (Lindy Distance 입력용, cap 0) — PR 4 에서 20일 낙폭으로 대체 예정
    if hyg_rows and hyg_rows[0]["daily_change_pct"] is not None:
        v = hyg_rows[0]["daily_change_pct"]
        add("hyg_daily", "HYG 일간 변화율", 2, 0, v, "%",
            _tier(-v, [(0.3, "normal"), (0.7, "watch"), (1.5, "stress"), (None, "crisis")]),
            0.0, hyg_rows[0]["date"])

    # AI 신용 바스켓 — 회사별 최신 부도거리·풋 IV. 점수 = ½ 최약고리 + ½ 평균
    ai_rows = conn.execute(
        "SELECT a.* FROM ai_credit a JOIN (SELECT symbol, MAX(date) d FROM ai_credit GROUP BY symbol) m "
        "ON a.symbol = m.symbol AND a.date = m.d"
    ).fetchall()
    members = []
    for r in ai_rows:
        if r["dd"] is None and r["put_iv"] is None:
            continue
        s_i = _ai_credit_score(r["dd_pct"], r["put_iv"], r["sigma_e"])
        if s_i is None:
            log.warning(f"[AI 신용] {r['symbol']}: 부도거리 백분위·풋 IV 모두 없음 — 바스켓에서 제외")
            continue
        members.append(dict(symbol=r["symbol"], name=AI_CREDIT_NAMES.get(r["symbol"], r["symbol"]),
                            dd=r["dd"], dd_pct=r["dd_pct"], put_iv=r["put_iv"], sigma_e=r["sigma_e"], s=s_i, date=r["date"],
                            put_strike=r["put_strike"], put_expiry=r["put_expiry"]))
    if members:
        s_max = max(m["s"] for m in members)
        s_avg = sum(m["s"] for m in members) / len(members)
        s = round(0.5 * s_max + 0.5 * s_avg, 4)
        dds = [m["dd"] for m in members if m["dd"] is not None]
        v = min(dds) if dds else None
        cds = {c["name"]: c for c in load_ai_cds_manual()}
        notes = []
        for m in sorted(members, key=lambda m: -m["s"]):
            line = f"{m['name']}: 부도거리 {m['dd'] if m['dd'] is not None else '—'}σ"
            if m["dd_pct"] is not None:
                line += f" (자기 과거 {m['dd_pct']:.0f}%ile)"
            if m["put_iv"]:
                line += f", 20%↓ 풋 IV {m['put_iv']*100:.0f}% (실현 {m['sigma_e']*100:.0f}%)"
            line += f" → s={m['s']:.2f}"
            c = cds.get(m["symbol"])
            if c:
                line += f" | 기사 CDS {c.get('tenor','')} {c['cds_bp']:.0f}bp ({c.get('date','')}, {c.get('source','')})"
            notes.append(line)
        add("ai_credit", "AI 신용 바스켓 (최저 부도거리)", 2, 5, v, "σ",
            _tier_from_s(s), s, max(m["date"] for m in members),
            note=notes, members=members)

    conn.close()

    # ── Layer 3: 시장 반응 ────────────────────────────────────────
    # VIX — daily_08 → FRED DB, 그 외 yfinance ^VIX → FRED 폴백
    _vix_val, _vix_name, _vix_date = None, "VIX", None
    if trigger != "daily_08" and _yf_available:
        try:
            import threading as _th
            _result: list = []

            def _yf_fetch():
                hist = yf.Ticker("^VIX").history(period="5d", interval="1d")
                if not hist.empty:
                    _result.append((round(float(hist["Close"].iloc[-1]), 2), "VIX 현물",
                                    hist.index[-1].strftime("%Y-%m-%d")))

            _t = _th.Thread(target=_yf_fetch, daemon=True)
            _t.start()
            _t.join(timeout=10)
            if _result:
                _vix_val, _vix_name, _vix_date = _result[0]
            elif _t.is_alive():
                log.warning("[VIX] yfinance 타임아웃 (10s) — FRED DB 폴백")
        except Exception as _e:
            log.warning(f"[VIX] yfinance 실패 ({_e}) — FRED DB 폴백")
    if _vix_val is None:
        _vc = get_db()
        _vr = _vc.execute("SELECT date, value FROM vix_index ORDER BY date DESC LIMIT 1").fetchone()
        _vc.close()
        if _vr:
            _vix_val, _vix_name, _vix_date = _vr["value"], "VIX (FRED)", _vr["date"]
    if _vix_val is not None:
        add("vix", _vix_name, 3, 4, _vix_val, "",
            _tier(_vix_val, [(20, "normal"), (25, "watch"), (35, "stress"), (None, "crisis")]),
            _lin_score(_vix_val, 20, 35), _vix_date)

    _c = get_db()
    _skew = _c.execute("SELECT date, value FROM skew_index ORDER BY date DESC LIMIT 1").fetchone()
    if _skew and _skew["value"]:
        v = _skew["value"]
        add("skew", "CBOE SKEW", 3, 3, v, "",
            _tier(v, [(130, "normal"), (145, "watch"), (160, "stress"), (None, "crisis")]),
            _lin_score(v, 130, 160), _skew["date"])

    def _closes(sym, n):
        return _c.execute("SELECT date, close FROM yf_close WHERE symbol=? ORDER BY date DESC LIMIT ?",
                          (sym, n)).fetchall()

    # VIX ÷ VIX3M — 1 이상이면 기간구조 역전 (단기 공포 > 중기)
    vx = {r["date"]: r["close"] for r in _closes("^VIX", 10)}
    v3 = _closes("^VIX3M", 10)
    common = [r for r in v3 if r["date"] in vx and r["close"]]
    if common:
        d0 = common[0]["date"]
        v = round(vx[d0] / common[0]["close"], 3)
        add("vix_term", "VIX ÷ VIX3M", 3, 4, v, "",
            _tier(v, [(0.90, "normal"), (1.00, "watch"), (1.10, "stress"), (None, "crisis")]),
            _lin_score(v, 0.90, 1.10), d0,
            note=[f"VIX {vx[d0]:.2f} / VIX3M {common[0]['close']:.2f}" + (" · 역전" if v >= 1 else "")])

    vv = _closes("^VVIX", 1)
    if vv:
        v = round(vv[0]["close"], 2)
        add("vvix", "VVIX", 3, 3, v, "",
            _tier(v, [(90, "normal"), (110, "watch"), (140, "stress"), (None, "crisis")]),
            _lin_score(v, 90, 140), vv[0]["date"])

    # KRE ÷ SPY 20영업일 상대수익률 — 지역은행(예금·CRE) 압력
    spy = {r["date"]: r["close"] for r in _closes("SPY", 40)}
    kre = [r for r in _closes("KRE", 40) if r["date"] in spy and spy[r["date"]]]
    if len(kre) >= 21:
        r0 = kre[0]["close"] / spy[kre[0]["date"]]
        r20 = kre[20]["close"] / spy[kre[20]["date"]]
        v = round((r0 / r20 - 1) * 100, 2)
        add("kre_spy", "KRE ÷ SPY (20일)", 3, 3, v, "%",
            _tier(-v, [(3, "normal"), (7, "watch"), (15, "stress"), (None, "crisis")]),
            _lin_score(-v, 3, 15), kre[0]["date"],
            note=[f"지역은행 ETF가 S&P500 대비 20영업일간 {v:+.2f}%"])

    # 참고: MOVE/VIX 비율 — Divergence 보조 표시 (cap 0). 같은 날짜끼리 나눈다(감사 B1, Volatility 탭과 같은 값)
    _mv = move_vix_same_day()
    if _mv:
        ratio = round(_mv[0]["ratio"], 2)
        add("move_vix_ratio", "MOVE/VIX 비율", 3, 0, ratio, "",
            _tier(ratio, [(4, "normal"), (5, "watch"), (6, "stress"), (None, "crisis")]),
            0.0, _mv[0]["date"])

    # ── Fragility 축 (layer "F", cap 0 — TMRS 합계 미반영, IT 승수·Regime Map 용) ──
    frag = _compute_fragility_axis(_c)
    for key, it_ in (frag.get("items") or {}).items():
        if "s" not in it_:
            continue
        note = []
        parts = []
        u = it_.get("chg_unit", "")
        for lbl, k in (("직전", "chg_prev"), ("3개월", "chg_3m"), ("1년", "chg_1y")):
            if k == "chg_3m" and it_.get("freq") == "Q":
                continue  # 분기 자료는 직전 = 3개월
            if it_.get(k) is not None:
                parts.append(f"{lbl} {it_[k]:+.2f}{u}")
        if parts:
            note.append("변화: " + " · ".join(parts))
        sub = []
        if it_.get("pct_30y") is not None:
            # 실제 비교 구간을 표시 (최근 30년, 이력이 짧으면 이력 시작부터)
            y0 = max(int((it_.get("hist_from") or it_["date"])[:4]), int(it_["date"][:4]) - 30)
            sub.append(f"{y0}년~ 백분위 {it_['pct_30y']:.0f}%")
        if it_.get("speed_z") is not None:
            sub.append(f"1년 변화 속도 {it_['speed_z']:+.1f}σ")
        sub.append(f"취약성 점수 {it_['s']:.2f} ({it_['group']})")
        note.append(" · ".join(sub))
        sp = it_.get("splice") or {}
        if sp.get("k"):
            note.append(f"{sp['long_from'][:4]}년~ 이력은 Fed Z.1 비금융기업 주식 시가총액/GDP를 "
                        f"겹치는 {sp['overlap']}개 분기 배율(×{sp['k']:.2f})로 맞춰 연결 · 밸류는 수준만 반영")
        if it_.get("rec_val") is not None:
            worst = "최고" if FRAG_DIR.get(key, 1) > 0 else "최저"
            rv, uu = it_["rec_val"], it_.get("unit", "")
            fmt = (lambda x: f"{x:.2f}{uu}") if abs(rv) < 100 else (lambda x: f"{x:,.1f}{uu}")
            rd = it_["rec_date"]
            rd_s = (f"{rd[:4]}년 {(int(rd[5:7]) - 1) // 3 + 1}분기" if it_.get("freq") == "Q"
                    else f"{rd[:4]}년 {int(rd[5:7])}월")
            line = f"이력 {worst} {fmt(rv)} ({rd_s}, {it_['hist_from'][:4]}년 이후)"
            line += " ← 현재가 기록" if it_["rec_date"] == it_["date"] else f" · 현재 {fmt(it_['value'])}"
            note.append(line)
        if it_.get("memo"):
            note.append("⚠ " + it_["memo"])
        add(key, it_["name"], "F", 0, it_["value"], it_.get("unit", ""),
            _frag_tier(it_["s"]), it_["s"], it_["date"], freq=it_.get("freq", "M"),
            percentile=it_.get("pct_30y"), note=note, frag_stale=bool(it_.get("stale")))
    _c.close()

    # ── 신선도 판정 ───────────────────────────────────────────────
    for ind in inds.values():
        if ind.get("layer") == "F":  # Fragility 는 F 계산과 같은 기준(fragility.stale_limit)을 쓴다 (감사 C4)
            ind["stale"] = ind.pop("frag_stale", False)
        else:
            ind["stale"] = _is_stale(ind.get("date"), ind.get("freq", "D"))

    # ── 지연 표시: 야후 일봉 지표 중 다른 것보다 날짜가 늦은 것 (점수는 그대로) ──
    # 야후가 최신 일봉을 비워 보내고 다시 받아도 비었을 때. 점수에서 빼지 않고 화면에만 알린다.
    _us_daily = [k for k in US_DAILY_KEYS if k in inds and inds[k].get("date")]
    if _us_daily:
        _ref = max(str(inds[k]["date"])[:10] for k in _us_daily)
        for k in _us_daily:
            d = str(inds[k]["date"])[:10]
            inds[k]["lag"] = d < _ref
            if d < _ref:
                inds[k]["note"] = list(inds[k].get("note") or []) + [
                    f"⏳ 지연: 다른 미국 시장 지표는 {_ref}, 이 값은 {d} 기준 (야후 최신 일봉 비어 있음)"]
        # AI 신용은 회사별로 날짜를 본다 (지표 날짜는 가장 늦은 회사 기준이고, SoftBank 는 도쿄 일정이라 제외)
        _ai = inds.get("ai_credit")
        if _ai:
            _late = [m for m in _ai.get("members") or []
                     if not m["symbol"].endswith(".T") and str(m["date"])[:10] < _ref]
            _ai["lag"] = bool(_late)
            if _late:
                _ai["note"] = list(_ai.get("note") or []) + [
                    f"⏳ 지연: 다른 미국 시장 지표는 {_ref}, "
                    + ", ".join(f"{m['name']} {str(m['date'])[:10]}" for m in _late)
                    + " 일봉까지로 변동성 계산 (야후 최신 일봉 비어 있음)"]

    # ── 레이어 점수 (유효 cap 기준 100점 환산) ────────────────────
    layer_scores, hold_layers = tmrs_layer_scores(inds)
    l1, l2, l3 = (layer_scores[k] or 0.0 for k in (1, 2, 3))

    l1_sev = l1 / LAYER_WEIGHTS[1]
    l2_sev = l2 / LAYER_WEIGHTS[2]
    l3_sev = l3 / LAYER_WEIGHTS[3]
    l12_avg = (l1_sev + l2_sev) / 2

    # ── Inverse Turkey v2 — 아래(L1·L2) 대비 표면(L3) 의 괴리 게이지 + 3단계 ──
    it = inverse_turkey_v2(l12_avg, l3_sev, frag.get("value"), inds)
    if hold_layers:  # 감사 A2: 레이어 하나라도 커버리지 미달이면 아래·표면 비교 자체가 성립하지 않는다
        it.update(stage="hold", stage_ko="판정 보류", hold_layers=hold_layers)
    inv_turkey = it["stage"] == "detect"

    # ── Divergence (10) = IT 게이지 ÷ 10 — 같은 정보는 한 곳에서만 계산 ─────
    div = round(min(it["gauge"] / 10, 10.0), 2)
    total = round(l1 + l2 + l3 + div, 1)
    total_tier = _tier(total, [(20, "normal"), (40, "watch"), (60, "stress"), (None, "crisis")])
    if hold_layers:  # 감사 A2: 결측 때문에 '정상'으로 보이는 것을 막는다
        total_tier = "hold"

    interp = _tmrs_interpret(total, total_tier, l1, l2, l3, div, inv_turkey, inds)
    if hold_layers:
        interp = (f"⏸ 판정 보류: L{', L'.join(str(x) for x in hold_layers)} 의 유효 지표가 cap 기준 "
                  f"{int(COVERAGE_MIN * 100)}% 미만이라 등급을 매기지 않습니다. 점수는 남은 지표로만 계산한 참고값입니다. ") + interp
    if it["stage"] in ("observe", "alert"):
        interp = (f"🦃 Inverse Turkey {it['stage_ko']} (게이지 {it['gauge']:.0f}): 아래(자금·신용) {it['under']:.2f} > "
                  f"표면(시장 반응) {it['surface']:.2f}. ") + interp

    # ── DB 저장 ───────────────────────────────────────────────────
    tiers_j = json.dumps({k: v["tier"] for k, v in inds.items()}, ensure_ascii=False)
    snapshot_j = json.dumps(
        {k: {"value": v["value"], "tier": v["tier"], "name": v["name"],
             "cap": v.get("cap"), "unit": v.get("unit", ""), "layer": v.get("layer"),
             "percentile": v.get("percentile"), "date": v.get("date"),
             "score": v.get("score"), "pts": v.get("pts"), "stale": v.get("stale"),
             "freq": v.get("freq"),
             **{x: v[x] for x in ("aa_source", "dw_level_b", "dw_chg_b", "srf_b",
                                  "note", "chg20", "worst_term", "auctions", "members", "lag") if x in v}}
         for k, v in inds.items()},
        ensure_ascii=False,
    )
    c = get_db()
    c.execute(
        """INSERT INTO tmrs_scores
           (calculated_at, trigger, total_score, total_tier,
            l1_score, l2_score, l3_score, div_score,
            indicator_tiers, inverse_turkey, interpretation, snapshot,
            score_version, it_json, frag_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (now_kst_str(), trigger, total, total_tier,
         layer_scores[1], layer_scores[2], layer_scores[3], div, tiers_j, int(inv_turkey), interp, snapshot_j,
         SCORE_VERSION, json.dumps(it, ensure_ascii=False), json.dumps(frag, ensure_ascii=False)),
    )
    c.commit()
    c.close()
    log.info(f"[TMRS v2] 계산 완료: {total}점 ({total_tier}) | L1 {l1} L2 {l2} L3 {l3} Div {div} | trigger={trigger}")
    return {
        "total_score": total, "total_tier": total_tier,
        "l1_score": layer_scores[1], "l2_score": layer_scores[2], "l3_score": layer_scores[3], "div_score": div,
        "hold_layers": hold_layers,
        "indicators": inds, "inverse_turkey": inv_turkey, "it": it, "fragility": frag,
        "interpretation": interp, "calculated_at": now_kst_str(),
    }


IT_STAGES = ["none", "observe", "alert", "detect"]
IT_STAGE_KO = {"none": "없음", "observe": "관찰", "alert": "경계", "detect": "감지", "hold": "판정 보류"}

# 감사 A2 (2026-12-28 TW님 결정): 레이어별 유효 cap 이 정의된 cap 의 70% 미만이면 판정 보류
COVERAGE_MIN = 0.70


def tmrs_layer_scores(inds: dict) -> tuple[dict, list]:
    """레이어 점수(유효 cap 기준 환산)와 커버리지 미달 레이어 목록.
    유효 지표가 하나도 없으면 0 이 아니라 None (결측을 '안정'으로 읽지 않게)."""
    scores, hold = {}, []
    for lyr, w in LAYER_WEIGHTS.items():
        valid = [i for i in inds.values() if i["layer"] == lyr and i["cap"] > 0 and not i["stale"]]
        cap_sum = sum(i["cap"] for i in valid)
        cap_def = sum(v["cap"] for v in TMRS_SPEC.values() if v["layer"] == lyr)
        raw = sum(i["cap"] * i["score"] for i in valid)
        scores[lyr] = round(w * raw / cap_sum, 2) if cap_sum > 0 else None
        for i in valid:
            i["pts"] = round(w * i["cap"] * i["score"] / cap_sum, 2)
        if cap_def and cap_sum / cap_def < COVERAGE_MIN:
            hold.append(lyr)
    return scores, hold


def inverse_turkey_v2(under: float, surface: float, frag, inds: dict) -> dict:
    """IT 게이지 = max(0, 아래 − 표면) × (0.75 + 0.5F) × 100.  F 없으면 승수 1.0.

    단계: 관찰  아래 ≥ 0.20 & 아래 > 표면
          경계  아래 ≥ 0.30 & 표면 ≤ 0.35 & 아래 > 표면
          감지  아래 ≥ 0.40 & 표면 ≤ 0.25 & 아래 > 표면
          Fragility ≥ 0.70 이면 한 단계 상향(감지가 상한).
    """
    mult = 1.0 if frag is None else 0.75 + 0.5 * frag
    gauge = round(max(0.0, under - surface) * mult * 100, 1)
    idx = 0
    if under >= 0.20 and under > surface:
        idx = 1
    # 감사 A3: 경계·감지도 아래 > 표면(괴리)이 있어야 한다 → 게이지 0 이면 단계는 항상 없음
    if under >= 0.30 and surface <= 0.35 and under > surface:
        idx = 2
    if under >= 0.40 and surface <= 0.25 and under > surface:
        idx = 3
    upgraded = False
    if frag is not None and frag >= 0.70 and 0 < idx < 3:
        idx += 1
        upgraded = True
    top = sorted(((k, v) for k, v in inds.items()
                  if v.get("layer") in (1, 2) and (v.get("pts") or 0) > 0),
                 key=lambda kv: -kv[1]["pts"])[:3]
    return {
        "gauge": gauge, "under": round(under, 4), "surface": round(surface, 4),
        "fragility": frag, "multiplier": round(mult, 3),
        "stage": IT_STAGES[idx], "stage_ko": IT_STAGE_KO[IT_STAGES[idx]], "upgraded": upgraded,
        "top": [{"key": k, "name": v["name"], "pts": v["pts"], "layer": v["layer"]} for k, v in top],
    }


def _tmrs_interpret(total, tier, l1, l2, l3, div, inv_turkey, inds) -> str:
    """룰 기반 TMRS 해석 텍스트 (한국어)."""
    if not inds:
        return "데이터 수집 중입니다. 지표가 업데이트된 후 자동으로 평가됩니다."

    l1_sev = l1 / 45
    l2_sev = l2 / 30
    l3_sev = l3 / 15 if l3 > 0 else 0.0
    dom = max([("자금시장(Layer 1)", l1_sev, 1),
               ("신용시장(Layer 2)", l2_sev, 2),
               ("주식·변동성(Layer 3)", l3_sev, 3)], key=lambda x: x[1])
    # 우세 레이어의 지표만, 점수 높은 순 (감사 B11: 'Layer 2' 라면서 Layer 1 지표를 나열하던 문제)
    _live = [v for v in inds.values()
             if v.get("layer") == dom[2] and (v.get("cap") or 0) > 0 and not v.get("stale")]
    _live.sort(key=lambda v: v.get("score") or 0, reverse=True)
    stressed = [v["name"] for v in _live if v["tier"] in ("stress", "crisis")]
    if not stressed and tier == "watch":
        stressed = [v["name"] for v in _live if v["tier"] == "watch"]

    if inv_turkey:
        return (
            f"⚠️ Inverse Turkey 패턴 감지 (TMRS {total:.0f}점): "
            "자금·신용시장에서 심각한 이상 신호가 누적되고 있으나 주식시장은 아직 반응하지 않은 상태입니다. "
            "시장이 인식하지 못한 위험이 내재된 상황으로 각별한 주의가 필요합니다."
        )
    if tier == "normal":
        return (
            f"✅ 안정 구간 (TMRS {total:.0f}점): "
            "자금·신용·주식시장 전반적으로 정상 수준이 유지되고 있습니다. "
            "일상적인 모니터링을 지속합니다."
        )
    if tier == "watch":
        s = f"🟡 주의 구간 (TMRS {total:.0f}점): {dom[0]}에서 초기 경고 신호가 감지됩니다. "
        s += (f"{', '.join(stressed[:2])} 추이를 집중 모니터링하십시오."
              if stressed else "아직 스트레스 수준은 아니나 지속 관찰이 필요합니다.")
        return s
    if tier == "stress":
        s = f"🔴 스트레스 구간 (TMRS {total:.0f}점): "
        s += f"{', '.join(stressed[:3])} 등에서 명확한 이상 신호가 확인됩니다. " if stressed else ""
        s += f"{dom[0]}이 주요 스트레스 원인입니다."
        return s
    return (
        f"🚨 위기 구간 (TMRS {total:.0f}점): "
        "복합적인 위기 신호가 다수 레이어에서 동시 감지됩니다."
    )


def _tmrs_after_update():
    """지표 갱신 잡 완료 후 호출: TMRS 즉시 재계산 + Tier 변경 시 텔레그램 알림."""
    try:
        result = _compute_tmrs(trigger="indicator_update")
        # 이전 기록과 Tier 비교
        conn = get_db()
        rows = conn.execute(
            "SELECT total_tier FROM tmrs_scores ORDER BY calculated_at DESC LIMIT 2"
        ).fetchall()
        conn.close()
        if len(rows) == 2 and rows[0]["total_tier"] != rows[1]["total_tier"]:
            msg = (
                f"[Signal Desk] TMRS Tier 변경\n"
                f"{rows[1]['total_tier'].upper()} → {rows[0]['total_tier'].upper()}\n"
                f"점수: {result['total_score']}점\n"
                f"{result['interpretation']}"
            )
            telegram_alerts.send_message(msg)
            log.info(f"[TMRS] Tier 변경 알림 발송: {rows[1]['total_tier']} → {rows[0]['total_tier']}")
    except Exception as exc:
        log.error(f"[TMRS] 갱신 후 재계산 오류: {exc}")


# ── 스케줄 작업 ────────────────────────────────────────────────

def make_refresh_job(series_id: str, meta: dict):
    """
    특정 지표의 갱신 함수를 반환합니다.
    각 지표마다 독립적인 클로저를 생성합니다.
    갱신 후 텔레그램 알람 체크를 수행합니다.
    """
    # FRED series_id → telegram_alerts indicator_key 매핑
    _FRED_ALERT_KEYS = {
        "BAMLH0A0HYM2":     "hy_index",
        "RIFSPPNA2P2D30NB": "cp_30d",
    }

    def refresh_job():
        log.info(f"[{series_id}] 정기 갱신 시작 ({now_kst_str()})")
        observations = fetch_fred_observations(series_id, limit=10)
        if observations:
            count = upsert_observations(meta["table"], observations)
            log.info(f"[{series_id}] 정기 갱신 완료: {count}건 신규 저장")
            telegram_alerts.record_success(f"fred_{series_id}")

            # ── 알람 체크: 직전 2개 레코드 비교 ────────────────
            alert_key = _FRED_ALERT_KEYS.get(series_id)
            if alert_key and count > 0:
                try:
                    conn = get_db()
                    rows = conn.execute(
                        f"SELECT value FROM {meta['table']} ORDER BY date DESC LIMIT 2"
                    ).fetchall()
                    conn.close()
                    if len(rows) >= 2:
                        telegram_alerts.check_and_alert(
                            alert_key, rows[0]["value"], rows[1]["value"]
                        )
                except Exception as exc:
                    log.error(f"[{series_id}] 알람 체크 오류: {exc}")
            # TMRS 재계산 (지표 업데이트 시마다)
            _tmrs_after_update()
        else:
            log.warning(f"[{series_id}] 정기 갱신 실패 — FRED API 응답 없음")
            telegram_alerts.record_error(f"fred_{series_id}", "FRED API 응답 없음")

    refresh_job.__name__ = f"refresh_{series_id}"
    return refresh_job


_scheduler: BackgroundScheduler | None = None  # 전역 스케줄러 (refresh_jpy 재시도에 사용)


def start_scheduler() -> BackgroundScheduler:
    """
    INDICATORS에 등록된 각 지표에 대해 개별 스케줄을 등록합니다.
    새로운 지표를 INDICATORS에 추가하면 자동으로 스케줄이 등록됩니다.

    24시간 안정 운영 설정:
    - misfire_grace_time=300: 서버 재시작 등으로 실행 시각을 놓쳐도 5분 이내면 즉시 실행
    - coalesce=True: 여러 번 놓쳐도 한 번만 실행 (중복 방지)
    - max_instances=1: 동일 작업이 동시에 2개 이상 실행되지 않도록 제한
    """
    # 공통 잡 옵션
    _JOB_DEFAULTS = dict(
        misfire_grace_time=300,  # 5분 grace period
        coalesce=True,
        max_instances=1,
        replace_existing=True,
    )

    scheduler = BackgroundScheduler(
        timezone=KST,
        job_defaults=_JOB_DEFAULTS,
    )

    for series_id, meta in INDICATORS.items():
        sched = meta["schedule"]
        trigger = CronTrigger(
            hour=sched.get("hour", "8"),
            minute=sched.get("minute", "0"),
            timezone=sched.get("timezone", "Asia/Seoul"),
        )
        job_fn = make_refresh_job(series_id, meta)
        scheduler.add_job(job_fn, trigger=trigger, id=f"refresh_{series_id}")
        log.info(
            f"[{series_id}] 스케줄 등록: "
            f"매일 {sched.get('hour', '8')}시 {sched.get('minute', '0')}분 KST"
        )

    # NY Fed 갱신 스케줄 (매일 07:00 / 22:00 KST)
    scheduler.add_job(
        refresh_nyfed,
        trigger=CronTrigger(hour="7,22", minute="0", timezone="Asia/Seoul"),
        id="refresh_nyfed",
    )
    log.info("[NY Fed] 스케줄 등록: 매일 7,22시 0분 KST")

    # JPY 포워드 레이트: 매 1시간마다 갱신
    scheduler.add_job(
        refresh_jpy,
        trigger=IntervalTrigger(hours=1, timezone=KST),
        id="refresh_jpy_hourly",
    )
    log.info("[JPY] 스케줄 등록: 매 1시간")

    # Portfolio 종합 시장 데이터: 매 15분마다 갱신
    # (Playwright Chromium 메모리 누적 방지 — 5분 → 15분)
    scheduler.add_job(
        refresh_portfolio,
        trigger=IntervalTrigger(minutes=15, timezone=KST),
        id="refresh_portfolio",
    )
    log.info("[Portfolio] 스케줄 등록: 매 15분")

    # TMRS Signal Desk: 매일 08:00 KST 정기 계산
    scheduler.add_job(
        lambda: _compute_tmrs(trigger="daily_08"),
        trigger=CronTrigger(hour="8", minute="0", timezone="Asia/Seoul"),
        id="tmrs_daily", **_JOB_DEFAULTS,
    )
    log.info("[TMRS] 스케줄 등록: 매일 08:00 KST")

    # MOVE Index: 매일 07:00 / 22:00 KST (시장 마감 후 갱신)
    scheduler.add_job(
        refresh_move,
        trigger=CronTrigger(hour="7,22", minute="5", timezone="Asia/Seoul"),
        id="refresh_move",
    )
    log.info("[MOVE] 스케줄 등록: 매일 7,22시 5분 KST")

    # CBOE SKEW: 매일 07:10 / 22:10 KST
    scheduler.add_job(
        refresh_skew,
        trigger=CronTrigger(hour="7,22", minute="10", timezone="Asia/Seoul"),
        id="refresh_skew",
    )
    log.info("[SKEW] 스케줄 등록: 매일 7,22시 10분 KST")

    # SOFR 90일 평균: 매일 07:05 / 22:05 KST
    scheduler.add_job(
        refresh_sofr_90d,
        trigger=CronTrigger(hour="7,22", minute="5", timezone="Asia/Seoul"),
        id="refresh_sofr_90d",
    )
    log.info("[SOFR 90d] 스케줄 등록: 매일 7,22시 5분 KST")

    # TMRS v2: IORB / AA CP — 매일 07:06 / 22:06 KST
    scheduler.add_job(refresh_iorb, trigger=CronTrigger(hour="7,22", minute="6", timezone="Asia/Seoul"),
                      id="refresh_iorb")
    scheduler.add_job(refresh_ccc_oas, trigger=CronTrigger(hour="7,22", minute="7", timezone="Asia/Seoul"),
                      id="refresh_ccc_oas")
    scheduler.add_job(refresh_term_premium, trigger=CronTrigger(hour="7", minute="8", timezone="Asia/Seoul"),
                      id="refresh_term_premium")
    scheduler.add_job(refresh_fragility_fred, trigger=CronTrigger(hour="7", minute="4", timezone="Asia/Seoul"),
                      id="refresh_fragility_fred")
    scheduler.add_job(refresh_treasury_auctions, trigger=CronTrigger(hour="3,7", minute="9", timezone="Asia/Seoul"),
                      id="refresh_treasury_auctions")
    scheduler.add_job(refresh_ai_credit, trigger=CronTrigger(hour="7", minute="12", timezone="Asia/Seoul"),
                      id="refresh_ai_credit")
    scheduler.add_job(refresh_yf_closes, trigger=CronTrigger(hour="7,22", minute="10", timezone="Asia/Seoul"),
                      id="refresh_yf_closes")
    scheduler.add_job(refresh_aa_cp, trigger=CronTrigger(hour="7,22", minute="6", timezone="Asia/Seoul"),
                      id="refresh_aa_cp")

    # Discount Window + TGA + Reserve Balances: 매주 금요일 07:30 KST (H.4.1 목요일 발표 다음날)
    def _refresh_h41():
        refresh_discount_window()
        refresh_tga()
        refresh_reserve_balances()

    scheduler.add_job(
        _refresh_h41,
        trigger=CronTrigger(day_of_week="fri", hour="7", minute="30", timezone="Asia/Seoul"),
        id="refresh_h41_weekly",
    )
    log.info("[H4.1] 스케줄 등록: 매주 금요일 7시 30분 KST (Discount Window + TGA + Reserve Balances)")

    # Stage 1: Single-B OAS + IG OAS (FRED, 매일 07:15 / 22:15 KST)
    scheduler.add_job(
        refresh_single_b_oas,
        trigger=CronTrigger(hour="7,22", minute="15", timezone="Asia/Seoul"),
        id="refresh_single_b_oas",
        **_JOB_DEFAULTS,
    )
    log.info("[Single-B OAS] 스케줄 등록: 매일 7,22시 15분 KST")

    scheduler.add_job(
        refresh_ig_oas,
        trigger=CronTrigger(hour="7,22", minute="15", timezone="Asia/Seoul"),
        id="refresh_ig_oas",
        **_JOB_DEFAULTS,
    )
    log.info("[IG OAS] 스케줄 등록: 매일 7,22시 15분 KST")

    # Stage 1: LQD ETF (yfinance, 매일 07:20 / 22:20 KST)
    scheduler.add_job(
        refresh_lqd,
        trigger=CronTrigger(hour="7,22", minute="20", timezone="Asia/Seoul"),
        id="refresh_lqd",
        **_JOB_DEFAULTS,
    )
    log.info("[LQD] 스케줄 등록: 매일 7,22시 20분 KST")

    # Stage 2: HYG ETF (yfinance, 매일 07:20 / 22:20 KST)
    scheduler.add_job(
        refresh_hyg,
        trigger=CronTrigger(hour="7,22", minute="20", timezone="Asia/Seoul"),
        id="refresh_hyg",
        **_JOB_DEFAULTS,
    )
    log.info("[HYG] 스케줄 등록: 매일 7,22시 20분 KST")

    # Stage 2.0: JPY 일별 snapshot (매일 08:00 KST — NY 마감 직후, TMRS 배치와 동일 시각)
    scheduler.add_job(
        save_jpy_daily_snapshot,
        trigger=CronTrigger(hour="8", minute="0", timezone="Asia/Seoul"),
        id="jpy_daily_snapshot",
        **_JOB_DEFAULTS,
    )
    log.info("[JPY Daily] 스케줄 등록: 매일 08:00 KST")

    # Stage 3.5: Valuation 지표 (매일 07:30 / 22:30 KST)
    scheduler.add_job(
        refresh_erp,
        trigger=CronTrigger(hour="7,22", minute="30", timezone="Asia/Seoul"),
        id="refresh_erp",
        **_JOB_DEFAULTS,
    )
    log.info("[ERP] 스케줄 등록: 매일 7,22시 30분 KST")

    scheduler.add_job(
        refresh_buffett,
        trigger=CronTrigger(hour="7,22", minute="35", timezone="Asia/Seoul"),
        id="refresh_buffett",
        **_JOB_DEFAULTS,
    )
    log.info("[Buffett] 스케줄 등록: 매일 7,22시 35분 KST")

    scheduler.add_job(
        refresh_cape,
        trigger=CronTrigger(hour="7", minute="40", timezone="Asia/Seoul"),
        id="refresh_cape",
        **_JOB_DEFAULTS,
    )
    log.info("[CAPE] 스케줄 등록: 매일 07:40 KST (월별 갱신, 변경 시만 저장)")

    # Stage 3.7: Put/Call Ratio (일별, 07:45 + 22:45)
    scheduler.add_job(
        refresh_put_call,
        trigger=CronTrigger(hour="7,22", minute="45", timezone="Asia/Seoul"),
        id="refresh_put_call",
        **_JOB_DEFAULTS,
    )
    log.info("[Put/Call] 스케줄 등록: 매일 07:45/22:45 KST")

    # Stage 3.7: Margin Debt (월별, 매월 20일 08:00 KST)
    scheduler.add_job(
        refresh_margin_debt,
        trigger=CronTrigger(day="20", hour="8", minute="0", timezone="Asia/Seoul"),
        id="refresh_margin_debt",
        **_JOB_DEFAULTS,
    )
    log.info("[Margin] 스케줄 등록: 매월 20일 08:00 KST")

    scheduler.start()
    log.info("스케줄러 시작 완료 (misfire_grace=5분, coalesce=True, max_instances=1)")
    return scheduler


def initial_load():
    """앱 시작 시 DB가 비어있으면 FRED 이력 전체를 한 번 로드합니다."""
    for series_id, meta in INDICATORS.items():
        conn = get_db()
        count = conn.execute(f"SELECT COUNT(*) FROM {meta['table']}").fetchone()[0]
        conn.close()

        if count == 0:
            log.info(f"[{series_id}] DB 비어있음 — FRED 이력 전체 로드 중...")
            observations = fetch_fred_observations(series_id, limit=1000)
            if observations:
                saved = upsert_observations(meta["table"], observations)
                log.info(f"[{series_id}] 초기 로드 완료: {saved}건 저장")
            else:
                log.error(f"[{series_id}] 초기 로드 실패 — FRED_API_KEY를 확인하세요")
        else:
            log.info(f"[{series_id}] 기존 데이터 {count}건 존재 — 최신 데이터 갱신")
            observations = fetch_fred_observations(series_id, limit=10)
            if observations:
                upsert_observations(meta["table"], observations)

    # NY Fed 초기 로드 (이력 90일 + 최신 갱신)
    log.info("[NY Fed] 초기 데이터 로드 시작...")
    conn = get_db()
    effr_count = conn.execute("SELECT COUNT(*) FROM nyfed_effr").fetchone()[0]
    conn.close()

    # target_low가 모두 NULL이면 재로드 필요 (마이그레이션 이전 데이터)
    conn2 = get_db()
    null_target = conn2.execute(
        "SELECT COUNT(*) FROM nyfed_effr WHERE target_low IS NULL"
    ).fetchone()[0]
    conn2.close()

    if effr_count < 30 or null_target > 0:
        log.info(f"[NY Fed] 이력 로드 필요 (count={effr_count}, null_target={null_target}) — 90일치 로드 중...")
        for series, table in [("effr", "nyfed_effr"), ("sofr", "nyfed_sofr")]:
            hist = fetch_nyfed_rate_history(series, n=90)
            if hist:
                upsert_nyfed_rate_history(table, hist)
    else:
        log.info(f"[NY Fed] 기존 EFFR {effr_count}건 (target 정상) — 최신 갱신은 startup 스레드에서 수행")


# ── NY Fed API ─────────────────────────────────────────────────

def _nyfed_get(url: str) -> dict | None:
    """NY Fed API에 GET 요청을 보내고 JSON을 반환합니다."""
    try:
        req = urllib.request.Request(url, headers=NYFED_HEADERS)
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        log.error(f"[NY Fed] 요청 실패 {url}: {e}")
        return None


def fetch_nyfed_rate(series: str) -> dict | None:
    """
    EFFR 또는 SOFR 최신 값을 가져옵니다.
    EFFR은 targetRateFrom / targetRateTo(정책 범위)도 함께 반환합니다.
    :param series: 'effr' 또는 'sofr'
    :return: {'date', 'rate', 'volume_billions', ?'target_low', ?'target_high'} 또는 None
    """
    path_map = {
        "effr": f"{NYFED_BASE}/rates/unsecured/effr/last/1.json",
        "sofr": f"{NYFED_BASE}/rates/secured/sofr/last/1.json",
    }
    url = path_map.get(series)
    if not url:
        return None

    data = _nyfed_get(url)
    if not data:
        return None

    rates = data.get("refRates", [])
    if not rates:
        return None

    r = rates[0]
    result = {
        "date": r.get("effectiveDate"),
        "rate": r.get("percentRate"),
        "volume_billions": r.get("volumeInBillions"),
    }
    if series == "effr":
        result["target_low"]  = r.get("targetRateFrom")
        result["target_high"] = r.get("targetRateTo")
    return result


def fetch_nyfed_rate_history(series: str, n: int = 90) -> list | None:
    """
    EFFR / SOFR 최근 N일치 이력을 가져옵니다.
    EFFR은 정책 범위(target_low / target_high)도 포함합니다.
    """
    path_map = {
        "effr": f"{NYFED_BASE}/rates/unsecured/effr/last/{n}.json",
        "sofr": f"{NYFED_BASE}/rates/secured/sofr/last/{n}.json",
    }
    url = path_map.get(series)
    if not url:
        return None

    data = _nyfed_get(url)
    if not data:
        return None

    result = []
    for r in data.get("refRates", []):
        item = {
            "date": r.get("effectiveDate"),
            "rate": r.get("percentRate"),
            "volume_billions": r.get("volumeInBillions"),
        }
        if series == "effr":
            item["target_low"]  = r.get("targetRateFrom")
            item["target_high"] = r.get("targetRateTo")
        result.append(item)
    log.info(f"[NY Fed] {series.upper()} 이력 {len(result)}건 수신 (last {n}일)")
    return result


def fetch_nyfed_rrp() -> dict | None:
    """
    역레포(RRP) 최신 데이터를 가져옵니다.
    :return: {'date', 'total_amt_billions'} 또는 None
    """
    today = date_type.today()
    start = (today - timedelta(days=7)).isoformat()
    end = today.isoformat()
    url = (
        f"{NYFED_BASE}/rp/reverserepo/propositions/search.json"
        f"?startDate={start}&endDate={end}"
    )
    data = _nyfed_get(url)
    if not data:
        return None

    ops = data.get("repo", {}).get("operations", [])
    if not ops:
        return None

    # 최신 영업일 첫 번째 항목
    latest = ops[0]
    raw_amt = latest.get("totalAmtAccepted", 0)
    return {
        "date": latest.get("operationDate"),
        "total_amt_billions": round(raw_amt / 1e9, 4),
    }


def upsert_nyfed_rate(table: str, record: dict) -> int:
    """EFFR/SOFR 데이터를 DB에 저장합니다. EFFR은 target_low/high 포함."""
    if not record or not record.get("date") or record.get("rate") is None:
        return 0
    conn = get_db()
    if table == "nyfed_effr":
        cursor = conn.execute(
            "INSERT OR IGNORE INTO nyfed_effr "
            "(date, rate, volume_billions, target_low, target_high, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
            (record["date"], record["rate"], record.get("volume_billions"),
             record.get("target_low"), record.get("target_high"), now_kst_str()),
        )
    else:
        cursor = conn.execute(
            f"INSERT OR IGNORE INTO {table} (date, rate, volume_billions, fetched_at) VALUES (?, ?, ?, ?)",
            (record["date"], record["rate"], record.get("volume_billions"), now_kst_str()),
        )
    inserted = cursor.rowcount
    conn.commit()
    conn.close()
    log.info(f"[{table}] 신규 저장: {inserted}건 (date={record['date']})")
    return inserted


def upsert_nyfed_rate_history(table: str, records: list) -> int:
    """EFFR/SOFR 이력 데이터를 일괄 저장합니다."""
    if not records:
        return 0
    conn = get_db()
    inserted = 0
    fetched_at = now_kst_str()
    for rec in records:
        date = rec.get("date")
        rate = rec.get("rate")
        if not date or rate is None:
            continue
        if table == "nyfed_effr":
            # OR REPLACE: 기존 레코드가 있어도 target_low/high를 갱신
            cursor = conn.execute(
                "INSERT OR REPLACE INTO nyfed_effr "
                "(date, rate, volume_billions, target_low, target_high, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
                (date, rate, rec.get("volume_billions"),
                 rec.get("target_low"), rec.get("target_high"), fetched_at),
            )
        else:
            cursor = conn.execute(
                f"INSERT OR IGNORE INTO {table} (date, rate, volume_billions, fetched_at) VALUES (?, ?, ?, ?)",
                (date, rate, rec.get("volume_billions"), fetched_at),
            )
        if cursor.rowcount > 0:
            inserted += 1
    conn.commit()
    conn.close()
    log.info(f"[{table}] 이력 저장: {inserted}건 신규")
    return inserted


def upsert_nyfed_rrp(record: dict) -> int:
    """RRP 데이터를 DB에 저장합니다."""
    if not record or not record.get("date") or record.get("total_amt_billions") is None:
        return 0
    conn = get_db()
    cursor = conn.execute(
        "INSERT OR IGNORE INTO nyfed_rrp (date, total_amt_billions, fetched_at) VALUES (?, ?, ?)",
        (record["date"], record["total_amt_billions"], now_kst_str()),
    )
    inserted = cursor.rowcount
    conn.commit()
    conn.close()
    log.info(f"[nyfed_rrp] 신규 저장: {inserted}건 (date={record['date']})")
    return inserted


# ── MOVE Index 수집 (yfinance ^MOVE) ─────────────────────────────

def fetch_move_index(days: int = 35) -> list[dict]:
    """
    Yahoo Finance에서 ^MOVE (ICE BofA MOVE Index) 히스토리를 수집합니다.
    반환: [{'date': 'YYYY-MM-DD', 'value': float}, ...]  날짜 오름차순
    """
    try:
        import yfinance as yf
        conn     = get_db()
        existing = conn.execute("SELECT COUNT(*) FROM move_index").fetchone()[0]
        conn.close()
        t = yf.Ticker("^MOVE")
        if existing == 0:
            hist = t.history(start="2022-01-01")   # 첫 실행: 3년 backfill
        else:
            hist = t.history(period="10d")          # 증분 갱신
        if hist.empty:
            log.warning("[MOVE] yfinance 응답 없음")
            return []
        rows = []
        for ts, row in hist.iterrows():
            d = ts.date().isoformat()
            v = round(float(row["Close"]), 4)
            rows.append({"date": d, "value": v})
        rows.sort(key=lambda x: x["date"])
        log.info(f"[MOVE] {len(rows)}건 수집 (최신: {rows[-1]['date']} = {rows[-1]['value']:.2f})")
        return rows
    except Exception as exc:
        log.error(f"[MOVE] 수집 오류: {exc}")
        return []


def upsert_move_index(rows: list[dict]) -> int:
    """MOVE 지수를 DB에 저장합니다. 반환: 신규 저장 건수."""
    if not rows:
        return 0
    conn  = get_db()
    saved = 0
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO move_index (date, value, fetched_at) VALUES (?,?,?)",
            (r["date"], r["value"], now_kst_str()),
        )
        saved += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[move_index] 신규 저장: {saved}건")
    return saved


def refresh_move() -> int:
    """MOVE 지수 수집 → DB 저장 → 텔레그램 알람 체크."""
    rows = fetch_move_index()
    count = upsert_move_index(rows)
    if rows:
        telegram_alerts.record_success("move_index")
        if count > 0 and len(rows) >= 2:
            try:
                telegram_alerts.check_and_alert(
                    "move_index", rows[-1]["value"], rows[-2]["value"]
                )
            except Exception as exc:
                log.error(f"[MOVE] 알람 체크 오류: {exc}")
    else:
        telegram_alerts.record_error("move_index", "yfinance ^MOVE 응답 없음")
    return count


# ── CBOE SKEW Index 수집 (yfinance ^SKEW) ────────────────────────

def fetch_skew_index(days: int = 35) -> list[dict]:
    """Yahoo Finance에서 ^SKEW (CBOE SKEW Index) 히스토리를 수집합니다."""
    try:
        import yfinance as yf
        conn     = get_db()
        existing = conn.execute("SELECT COUNT(*) FROM skew_index").fetchone()[0]
        conn.close()
        t = yf.Ticker("^SKEW")
        if existing == 0:
            hist = t.history(start="2022-01-01")   # 첫 실행: 3년 backfill
        else:
            hist = t.history(period="10d")          # 증분 갱신
        if hist.empty:
            log.warning("[SKEW] yfinance 응답 없음")
            return []
        rows = []
        for ts, row in hist.iterrows():
            d = ts.date().isoformat()
            v = round(float(row["Close"]), 4)
            rows.append({"date": d, "value": v})
        rows.sort(key=lambda x: x["date"])
        log.info(f"[SKEW] {len(rows)}건 수집 (최신: {rows[-1]['date']} = {rows[-1]['value']:.2f})")
        return rows
    except Exception as exc:
        log.error(f"[SKEW] 수집 오류: {exc}")
        return []


def upsert_skew_index(rows: list[dict]) -> int:
    """SKEW 지수를 DB에 저장합니다."""
    if not rows:
        return 0
    conn  = get_db()
    saved = 0
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO skew_index (date, value, fetched_at) VALUES (?,?,?)",
            (r["date"], r["value"], now_kst_str()),
        )
        saved += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[skew_index] 신규 저장: {saved}건")
    return saved


def refresh_skew() -> int:
    """SKEW 지수 수집 → DB 저장."""
    rows  = fetch_skew_index()
    count = upsert_skew_index(rows)
    if not rows:
        telegram_alerts.record_error("skew_index", "yfinance ^SKEW 응답 없음")
    else:
        telegram_alerts.record_success("skew_index")
    return count


# ── Stage 1: Single-B OAS / IG OAS / LQD (Layer 2 응급 충실화) ──────

def _upsert_oas_table(table: str, rows: list, value_key: str = "oas_bp") -> int:
    """OAS 테이블 공통 upsert (single_b_oas, ig_oas)."""
    if not rows:
        return 0
    conn = get_db()
    saved = 0
    for r in rows:
        try:
            v = float(r.get("value", 0))
            if v <= 0 or r.get("value") == ".":
                continue
            # FRED는 % 단위 → bp 변환
            oas_bp = round(v * 100, 2)
            cur = conn.execute(
                f"INSERT OR IGNORE INTO {table} (date, oas_bp, fetched_at) VALUES (?,?,?)",
                (r["date"], oas_bp, now_kst_str()),
            )
            saved += cur.rowcount
        except Exception:
            continue
    conn.commit()
    conn.close()
    log.info(f"[{table}] 신규 저장: {saved}건")
    return saved


def refresh_single_b_oas() -> int:
    """FRED BAMLH0A2HYB (Single-B US HY OAS) 수집 → DB 저장.

    v1.0 문서 카테고리 3.5.1 / Layer 2 가중 7pt
    임계: Normal <350bp / Watch 350-450bp / Stress 450-600bp / Crisis >600bp

    주의: BAMLH0A2HYBEY (Effective Yield) 와 혼동 금지.
    - BAMLH0A2HYB  = OAS (스프레드만, ~3.19% = 319bp) ← 올바른 시리즈
    - BAMLH0A2HYBEY = Effective Yield (국채금리+OAS 합계, ~7.08% = 708bp) ← 오류
    """
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM single_b_oas").fetchone()[0]
    conn.close()

    limit = 1000 if count == 0 else 10
    if count == 0:
        log.info("[Single-B OAS] DB 비어있음 — 이력 로드 중...")

    rows = fetch_fred_observations("BAMLH0A2HYB", limit=limit)
    if rows:
        saved = _upsert_oas_table("single_b_oas", rows)
        if count == 0:
            log.info(f"[Single-B OAS] 초기 로드 완료: {saved}건")
        telegram_alerts.record_success("single_b_oas")
        return saved
    log.warning("[Single-B OAS] FRED 응답 없음")
    telegram_alerts.record_error("single_b_oas", "FRED BAMLH0A2HYB 응답 없음")
    return 0


def refresh_ig_oas() -> int:
    """FRED BAMLC0A0CM (IG US Corporate OAS) 수집 → DB 저장.

    v1.0 문서 카테고리 3.5.1 / Layer 2 가중 3pt
    임계: Normal <100bp / Watch 100-130bp / Stress 130-180bp / Crisis >180bp
    """
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM ig_oas").fetchone()[0]
    conn.close()

    limit = 1000 if count == 0 else 10
    if count == 0:
        log.info("[IG OAS] DB 비어있음 — 이력 로드 중...")

    rows = fetch_fred_observations("BAMLC0A0CM", limit=limit)
    if rows:
        saved = _upsert_oas_table("ig_oas", rows)
        if count == 0:
            log.info(f"[IG OAS] 초기 로드 완료: {saved}건")
        telegram_alerts.record_success("ig_oas")
        return saved
    log.warning("[IG OAS] FRED 응답 없음")
    telegram_alerts.record_error("ig_oas", "FRED BAMLC0A0CM 응답 없음")
    return 0


def refresh_lqd() -> int:
    """LQD ETF 일간 가격 + 변화율 수집 → DB 저장 (yfinance).

    v1.0 문서 카테고리 3.5.2 / Layer 2 가중 2pt
    임계(daily_change_pct): Normal >-0.5% / Watch -0.5~-1% / Stress -1~-2% / Crisis <-2%
    Direction: inverse (음수 클수록 stress)
    """
    if not _yf_available:
        log.warning("[LQD] yfinance 미설치 — 스킵")
        return 0
    try:

        # DB 비어있으면 3년 이력 전체 로드, 있으면 최근 10일만 갱신
        conn_chk = get_db()
        existing = conn_chk.execute("SELECT COUNT(*) FROM lqd_prices").fetchone()[0]
        conn_chk.close()
        if existing == 0:
            log.info("[LQD] DB 비어있음 — 이력 로드 중 (2022-01-01 ~)")
            hist = _yf_history_retry("LQD", expect=FETCH_DIAG.get("yf_close", {}).get("SPY"),
                                     start="2022-01-01", interval="1d")
        else:
            hist = _yf_history_retry("LQD", expect=FETCH_DIAG.get("yf_close", {}).get("SPY"),
                                     period="10d")

        if hist is None or hist.empty:
            log.warning("[LQD] yfinance 응답 없음")
            telegram_alerts.record_error("lqd_prices", "yfinance LQD 응답 없음")
            return 0

        conn  = get_db()
        saved = 0
        prev_close = None
        for ts, row in hist.iterrows():
            d     = ts.date().isoformat()
            close = round(float(row["Close"]), 4)
            chg_pct = None
            if prev_close is not None and prev_close > 0:
                chg_pct = round((close - prev_close) / prev_close * 100, 4)
            prev_close = close
            cur = conn.execute(
                """INSERT OR IGNORE INTO lqd_prices
                   (date, close_price, daily_change_pct, fetched_at)
                   VALUES (?,?,?,?)""",
                (d, close, chg_pct, now_kst_str()),
            )
            saved += cur.rowcount

        conn.commit()
        conn.close()
        log.info(f"[LQD] {saved}건 저장")
        telegram_alerts.record_success("lqd_prices")
        return saved
    except Exception as exc:
        log.error(f"[LQD] 수집 오류: {exc}")
        telegram_alerts.record_error("lqd_prices", str(exc))
        return 0


def refresh_hyg() -> int:
    """HYG ETF 일간 가격 + 변화율 수집 → DB 저장 (yfinance).

    v1.0 문서 카테고리 3.5.3 / Layer 2 가중 4pt
    임계(daily_change_pct): Normal >-0.3% / Watch -0.3~-0.7% / Stress -0.7~-1.5% / Crisis <-1.5%
    Direction: inverse (음수가 클수록 stress)
    5day 변화율 (cap 3pt): Normal <1% / Watch 1~2.5% / Stress 2.5~5% / Crisis >5% (절댓값 기준)
    """
    if not _yf_available:
        log.warning("[HYG] yfinance 미설치 — 스킵")
        return 0
    try:
        conn_chk = get_db()
        existing = conn_chk.execute("SELECT COUNT(*) FROM hyg_prices").fetchone()[0]
        conn_chk.close()
        if existing == 0:
            log.info("[HYG] DB 비어있음 — 이력 로드 중 (2022-01-01 ~)")
            hist = _yf_history_retry("HYG", expect=FETCH_DIAG.get("yf_close", {}).get("SPY"),
                                     start="2022-01-01", interval="1d")
        else:
            hist = _yf_history_retry("HYG", expect=FETCH_DIAG.get("yf_close", {}).get("SPY"),
                                     period="10d")
        if hist is None or hist.empty:
            log.warning("[HYG] yfinance 응답 없음")
            telegram_alerts.record_error("hyg_prices", "yfinance HYG 응답 없음")
            return 0

        conn  = get_db()
        saved = 0
        prev_close = None
        for ts, row in hist.iterrows():
            d     = ts.date().isoformat()
            close = round(float(row["Close"]), 4)
            chg_pct = None
            if prev_close is not None and prev_close > 0:
                chg_pct = round((close - prev_close) / prev_close * 100, 4)
            prev_close = close
            cur = conn.execute(
                """INSERT OR IGNORE INTO hyg_prices
                   (date, close_price, daily_change_pct, fetched_at)
                   VALUES (?,?,?,?)""",
                (d, close, chg_pct, now_kst_str()),
            )
            saved += cur.rowcount

        conn.commit()
        conn.close()
        log.info(f"[HYG] {saved}건 저장")
        telegram_alerts.record_success("hyg_prices")
        return saved
    except Exception as exc:
        log.error(f"[HYG] 수집 오류: {exc}")
        telegram_alerts.record_error("hyg_prices", str(exc))
        return 0


# ── Stage 3.5: Valuation 데이터 수집 ────────────────────────────────


def _http_get(url: str, timeout: int = 20) -> str | None:
    """urllib.request 기반 HTTP GET. 성공 시 본문 문자열, 실패 시 None."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        log.debug(f"[HTTP] GET {url} 실패: {e}")
        return None


def _http_get_bytes(url: str, timeout: int = 30) -> bytes | None:
    """urllib.request 기반 HTTP GET. 성공 시 raw bytes, 실패 시 None."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception as e:
        log.debug(f"[HTTP] GET bytes {url} 실패: {e}")
        return None


def _parse_multpl_table(body: str) -> list[tuple[str, float]]:
    """multpl.com 테이블 HTML 파싱 (내부 <a> 태그, HTML entity, † 등 대응).
    Returns [(YYYY-MM-01, float_value), ...]
    """
    import re as _re
    import html as _html
    from datetime import datetime as _dt

    _MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
    result = []
    for row_html in _re.findall(r"<tr[^>]*>(.*?)</tr>", body, _re.DOTALL):
        cells = _re.findall(r"<td[^>]*>(.*?)</td>", row_html, _re.DOTALL)
        if len(cells) < 2:
            continue
        date_text = _re.sub(r"<[^>]+>", "", cells[0]).strip()
        # HTML entity 디코딩 후 숫자/소수점/마이너스만 추출 (†, &#x2002;, \n 등 제거)
        val_raw   = _html.unescape(_re.sub(r"<[^>]+>", "", cells[1]))
        val_match = _re.search(r"-?[\d]+\.?[\d]*", val_raw)
        if not val_match:
            continue
        # 날짜 파싱: "Apr 1, 2024" 또는 "Apr 2024" 등
        m = _re.search(rf"({_MONTHS})\s+\d{{1,2}},?\s+(\d{{4}})", date_text)
        if not m:
            m = _re.search(rf"({_MONTHS})[a-z]*\.?\s+(\d{{4}})", date_text)
        if not m:
            continue
        try:
            d = _dt.strptime(date_text.strip(), "%b %d, %Y")
        except ValueError:
            try:
                d = _dt.strptime(f"01 {m.group(1)} {m.group(2)}", "%d %b %Y")
            except Exception:
                continue
        try:
            val = float(val_match.group())
            if val > 0:
                result.append((d.strftime("%Y-%m-01"), val))
        except Exception:
            continue
    return result


def _fetch_spy_pe() -> float | None:
    """S&P 500 PE 취득. SPY trailingPE (yfinance) → multpl.com 월별 fallback."""
    # Option A: yfinance SPY
    if _yf_available:
        try:
            import yfinance as yf
            info = yf.Ticker("SPY").info
            pe = info.get("trailingPE") or info.get("forwardPE")
            if pe and float(pe) > 0:
                log.info(f"[ERP] SPY trailingPE: {pe}")
                return float(pe)
        except Exception as e:
            log.debug(f"[ERP] yfinance SPY PE 실패: {e}")

    # Option B: multpl.com 월별 스크래핑
    body = _http_get("https://www.multpl.com/s-p-500-pe-ratio/table/by-month", timeout=15)
    if body:
        rows = _parse_multpl_table(body)
        if rows:
            pe = rows[0][1]  # 가장 최근
            log.info(f"[ERP] multpl.com PE fallback: {pe}")
            return pe

    log.warning("[ERP] PE 취득 실패 (yfinance + multpl.com 모두 실패)")
    return None


def _fetch_multpl_pe_history() -> list[tuple[str, float]]:
    """multpl.com 에서 S&P 500 PE 월별 이력 스크래핑. [(YYYY-MM-01, pe_value), ...]"""
    body = _http_get("https://www.multpl.com/s-p-500-pe-ratio/table/by-month", timeout=20)
    if not body:
        log.warning("[ERP] multpl.com PE 이력 스크래핑 실패 (네트워크)")
        return []
    rows = _parse_multpl_table(body)
    log.info(f"[ERP] multpl.com PE 이력: {len(rows)}건 파싱")
    return rows


def _fetch_gdp_history() -> dict[str, float]:
    """FRED GDP 분기별 이력 반환. {date: gdp_billions}"""
    # 1947년~ 전체: Buffett·Margin/GDP 장기 이력 (예전 기본값 start=2020 때문에 2020년 이전이 비어 있었음)
    rows = fetch_fred_observations("GDP", limit=400, start="1947-01-01")
    if not rows:
        return {}
    return {r["date"]: float(r["value"]) for r in rows if r.get("value") not in (None, ".")}


def _gdp_for_date(date_str: str, gdp_map: dict[str, float]) -> float | None:
    """특정 날짜에 유효한 직전 분기 GDP 반환 (forward-fill)."""
    if not gdp_map:
        return None
    sorted_dates = sorted(gdp_map.keys())
    result = None
    for d in sorted_dates:
        if d <= date_str:
            result = gdp_map[d]
        else:
            break
    return result


def _buffett_percentile(current_pct: float, conn) -> float:
    """현재 Buffett 비율의 2015년 이후 분포 내 percentile 산출."""
    rows = conn.execute(
        "SELECT buffett_pct FROM valuation_buffett "
        "WHERE date >= '2015-01-01' AND buffett_pct IS NOT NULL ORDER BY buffett_pct"
    ).fetchall()
    if len(rows) < 20:
        return 50.0
    ratios = [r[0] for r in rows]
    count_below = sum(1 for r in ratios if r <= current_pct)
    return round(count_below / len(ratios) * 100, 1)


def refresh_erp() -> int:
    """Equity Risk Premium = (1/PE)*100 - DGS10 일별 수집 → DB 저장.

    PE 소스: SPY trailingPE (yfinance) → multpl.com 월별 fallback.
    Backfill: existing==0 시 2015년부터 multpl.com PE + FRED DGS10 이력.
    """
    conn = get_db()
    try:
        existing = conn.execute("SELECT COUNT(*) FROM valuation_erp").fetchone()[0]
        saved = 0

        if existing == 0:
            log.info("[ERP] DB 비어있음 — 2015년부터 backfill 시작")
            pe_history = _fetch_multpl_pe_history()  # [(YYYY-MM-DD, pe), ...]
            dgs10_rows = fetch_fred_observations("DGS10", limit=1000) or []
            dgs10_map = {r["date"]: float(r["value"]) for r in dgs10_rows
                         if r.get("value") not in (None, ".", "") and r["date"] >= "2015-01-01"}

            pe_map = {d: pe for d, pe in pe_history if d >= "2015-01-01"}
            # PE는 월별, DGS10은 일별 → PE를 일별로 forward-fill하여 매칭
            for date_str, dgs10 in sorted(dgs10_map.items()):
                month_key = date_str[:7] + "-01"
                pe = pe_map.get(month_key)
                if pe is None:
                    continue
                erp = round((1.0 / pe) * 100 - dgs10, 3)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO valuation_erp (date, spy_pe, treasury_10y, erp_pct, fetched_at) "
                    "VALUES (?,?,?,?,?)",
                    (date_str, round(pe, 2), round(dgs10, 4), erp, now_kst_str()),
                )
                saved += cur.rowcount

            conn.commit()
            log.info(f"[ERP] backfill 완료: {saved}건")
        else:
            # 일별 갱신
            pe = _fetch_spy_pe()
            dgs10_rows = fetch_fred_observations("DGS10", limit=3) or []
            if not dgs10_rows:
                log.warning("[ERP] DGS10 취득 실패")
                return 0
            latest_row = max(dgs10_rows, key=lambda r: r["date"])
            dgs10 = float(latest_row["value"]) if latest_row.get("value") not in (None, ".") else None
            if dgs10 is None:
                log.warning("[ERP] DGS10 값 없음")
                return 0

            if pe is None:
                # PE 없음: 가장 최근 저장된 PE 재사용
                last = conn.execute(
                    "SELECT spy_pe FROM valuation_erp WHERE spy_pe IS NOT NULL ORDER BY date DESC LIMIT 1"
                ).fetchone()
                if last:
                    pe = last["spy_pe"]
                    log.info(f"[ERP] PE fallback → 최근 저장값 {pe}")
                else:
                    log.warning("[ERP] PE 취득 불가 — 스킵")
                    return 0

            erp = round((1.0 / pe) * 100 - dgs10, 3)
            date_str = latest_row["date"]
            cur = conn.execute(
                "INSERT OR REPLACE INTO valuation_erp (date, spy_pe, treasury_10y, erp_pct, fetched_at) "
                "VALUES (?,?,?,?,?)",
                (date_str, round(pe, 2), round(dgs10, 4), erp, now_kst_str()),
            )
            saved = cur.rowcount
            conn.commit()
            log.info(f"[ERP] 갱신: {date_str} PE={pe:.1f} DGS10={dgs10:.2f}% ERP={erp:.3f}%")

        return saved
    except Exception as exc:
        log.error(f"[ERP] 수집 오류: {exc}")
        return 0
    finally:
        conn.close()


def refresh_buffett() -> int:
    """Buffett Indicator = ^W5000 / GDP_billions * 100 일별 수집 → DB 저장.

    W5000: yfinance ^W5000 일별 이력.
    GDP: FRED GDP 분기별 (직전 분기 forward-fill).
    Tier: percentile 기반 (2015~).
    """
    if not _yf_available:
        log.warning("[Buffett] yfinance 미설치 — 스킵")
        return 0
    try:
        import yfinance as yf
        conn = get_db()
        existing = conn.execute("SELECT COUNT(*) FROM valuation_buffett").fetchone()[0]

        if existing == 0:
            log.info("[Buffett] DB 비어있음 — 2015년부터 backfill 시작")
            t = yf.Ticker("^W5000")
            hist = t.history(start="2015-01-01", interval="1d")
        else:
            t = yf.Ticker("^W5000")
            hist = t.history(period="10d", interval="1d")

        if hist.empty:
            log.warning("[Buffett] ^W5000 데이터 없음")
            conn.close()
            return 0

        gdp_map = _fetch_gdp_history()
        if not gdp_map:
            log.warning("[Buffett] FRED GDP 취득 실패")
            conn.close()
            return 0

        saved = 0
        rows_to_insert = []
        for ts, row in hist.iterrows():
            date_str = ts.date().isoformat()
            w5000 = round(float(row["Close"]), 2)
            gdp = _gdp_for_date(date_str, gdp_map)
            if gdp is None or gdp <= 0:
                continue
            buffett_pct = round(w5000 / gdp * 100, 2)
            rows_to_insert.append((date_str, w5000, round(gdp, 1), buffett_pct))

        for date_str, w5000, gdp, bpct in rows_to_insert:
            cur = conn.execute(
                "INSERT OR IGNORE INTO valuation_buffett "
                "(date, w5000, gdp_billions, buffett_pct, percentile, fetched_at) "
                "VALUES (?,?,?,?,?,?)",
                (date_str, w5000, gdp, bpct, None, now_kst_str()),
            )
            saved += cur.rowcount
        conn.commit()

        # percentile 재계산 (새로 삽입된 행 포함)
        all_rows = conn.execute(
            "SELECT date, buffett_pct FROM valuation_buffett "
            "WHERE date >= '2015-01-01' AND buffett_pct IS NOT NULL ORDER BY date"
        ).fetchall()
        all_vals = sorted([r["buffett_pct"] for r in all_rows])
        n = len(all_vals)
        if n >= 20:
            for r in all_rows:
                cnt = sum(1 for v in all_vals if v <= r["buffett_pct"])
                pct = round(cnt / n * 100, 1)
                conn.execute(
                    "UPDATE valuation_buffett SET percentile=? WHERE date=?",
                    (pct, r["date"]),
                )
            conn.commit()

        conn.close()
        log.info(f"[Buffett] {saved}건 저장 (총 {n + saved}건, percentile 재계산 완료)")
        return saved
    except Exception as exc:
        log.error(f"[Buffett] 수집 오류: {exc}")
        return 0


def refresh_cape() -> int:
    """Shiller CAPE 월별 수집 → DB 저장 (2026-12-10: 장기 이력 + 소스 병합 + 진단).

    세 소스를 모두 시도해 날짜별로 합친다 (뒤 소스가 같은 달을 덮어씀 = 더 최신 자료 우선).
    1. GitHub datasets/s-and-p-500 monthly.csv (PE10, 1881~, 갱신이 늦을 수 있음)
    2. Yale Shiller 원자료 ie_data.xls (CAPE 열, xlrd 필요)
    3. multpl.com Shiller PE 월별 표 (최근값 보강)
    결과는 FETCH_DIAG["cape"] 에 소스별 건수·마지막 달로 남긴다.
    """
    from datetime import datetime as _dt

    merged: dict[str, float] = {}
    diag: dict = {}

    def _put(src, rows):
        ok = [(d, c) for d, c in rows if 5 < c < 200]
        for d, c in ok:
            merged[d] = c
        diag[src] = {"n": len(ok), "last": max((d for d, _ in ok), default=None)}

    # 소스 1: GitHub datasets CSV
    rows1: list = []
    for url in ("https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv",
                "https://raw.githubusercontent.com/datasets/s-and-p-500/master/data/monthly.csv"):
        body = _http_get(url, timeout=20)
        if not body:
            continue
        lines = [l.strip() for l in body.strip().split("\n") if l.strip()]
        header = [h.strip().strip('"').upper() for h in lines[0].split(",")] if lines else []
        dc = next((i for i, h in enumerate(header) if h in ("DATE", "YEAR", "MONTH")), None)
        cc = next((i for i, h in enumerate(header) if h in ("PE10", "CAPE", "P/E10", "SHILLER PE")), None)
        if dc is None or cc is None:
            diag.setdefault("datasets_csv_header", header[:10])
            continue
        for line in lines[1:]:
            parts = line.split(",")
            try:
                d_raw = parts[dc].strip().strip('"').replace(".", "-")
                if len(d_raw) == 7:
                    d_raw += "-01"
                rows1.append((_dt.strptime(d_raw[:10], "%Y-%m-%d").strftime("%Y-%m-01"), float(parts[cc])))
            except Exception:
                continue
        if rows1:
            break
    _put("datasets_csv", rows1)

    # 소스 2: Yale Shiller ie_data.xls
    rows2: list = []
    try:
        import xlrd as _xlrd  # noqa: F401
        raw = _http_get_bytes("http://www.econ.yale.edu/~shiller/data/ie_data.xls", timeout=40)
        if raw:
            sh = _xlrd.open_workbook(file_contents=raw).sheet_by_name("Data")
            hdr_row, cc = None, None
            for r in range(min(sh.nrows, 15)):
                vals = [str(v).strip().upper() for v in sh.row_values(r)]
                if "CAPE" in vals:
                    hdr_row, cc = r, vals.index("CAPE")
                    break
            if hdr_row is not None:
                for r in range(hdr_row + 1, sh.nrows):
                    dv, cv = sh.cell_value(r, 0), sh.cell_value(r, cc)
                    try:
                        dv, cv = float(dv), float(cv)
                    except (TypeError, ValueError):
                        continue
                    y = int(dv)
                    m = int(round((dv - y) * 100))   # 1871.1 = 10월, 1871.01 = 1월
                    if 1 <= m <= 12:
                        rows2.append((f"{y:04d}-{m:02d}-01", cv))
            else:
                diag["yale_header"] = "CAPE 열 없음"
        else:
            diag["yale_http"] = "실패"
    except ImportError:
        diag["yale_xlrd"] = "미설치"
    except Exception as exc:  # noqa: BLE001
        diag["yale_err"] = str(exc)[:120]
    _put("yale_xls", rows2)

    # 소스 3: multpl.com
    body = _http_get("https://www.multpl.com/shiller-pe/table/by-month", timeout=20)
    _put("multpl", _parse_multpl_table(body) if body else [])
    if not body:
        diag["multpl_http"] = "실패"

    FETCH_DIAG["cape"] = diag
    if not merged:
        log.warning(f"[CAPE] 모든 소스 실패 — {diag}")
        return 0

    conn = get_db()
    saved = 0
    for date_str, cape in sorted(merged.items()):
        cur = conn.execute(
            "INSERT OR REPLACE INTO valuation_cape (date, cape_ratio, fetched_at) VALUES (?,?,?)",
            (date_str, round(cape, 2), now_kst_str()),
        )
        saved += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[CAPE] {saved}건 저장 · {diag}")
    return saved


# ── Stage 3.7: Leverage / Speculation 데이터 수집 ────────────────────


def refresh_margin_debt() -> int:
    """FINRA 마진 통계 Excel → GDP 조인 → leverage_margin_debt DB 저장.

    FINRA URL 패턴: https://www.finra.org/sites/default/files/{YYYY-MM}/margin-statistics.xlsx
    전략 A: FINRA 페이지 HTML 파싱으로 최신 링크 탐색.
    전략 B (fallback): 최근 6개월 순차 시도.
    """
    import io as _io
    try:
        import openpyxl as _openpyxl
    except ImportError:
        log.warning("[Margin] openpyxl 미설치 — 자동 설치 시도 중...")
        try:
            import subprocess as _sp
            _sp.check_call(["pip", "install", "openpyxl", "--quiet"])
            import openpyxl as _openpyxl
            log.info("[Margin] openpyxl 설치 완료")
        except Exception as _pip_exc:
            log.error(f"[Margin] openpyxl 자동 설치 실패: {_pip_exc}")
            return 0

    FINRA_PAGE = "https://www.finra.org/investors/learn-to-invest/advanced-investing/margin-statistics"

    xlsx_bytes: bytes | None = None

    # 전략 A: HTML 파싱으로 링크 탐색 (날짜 기준 최신 링크 선택)
    page_html = _http_get(FINRA_PAGE, timeout=30)
    if page_html:
        import re as _re
        # href 내 상대/절대 경로 모두 수집
        raw_links = _re.findall(r'href="([^"]*margin-statistics\.xlsx[^"]*)"', page_html, _re.I)
        # 절대 URL 패턴도 추가 탐색
        raw_links += _re.findall(
            r'(https://www\.finra\.org/sites/default/files/\d{4}-\d{2}/margin-statistics\.xlsx)',
            page_html, _re.I
        )
        # 절대 URL 정규화 + 날짜 파싱 → 최신순 정렬
        dated_links: list[tuple[str, str]] = []  # (YYYY-MM, url)
        for lnk in raw_links:
            url_full = lnk if lnk.startswith("http") else f"https://www.finra.org{lnk}"
            m = _re.search(r"/(\d{4}-\d{2})/margin-statistics\.xlsx", url_full)
            if m:
                dated_links.append((m.group(1), url_full))
        dated_links.sort(key=lambda x: x[0], reverse=True)  # 최신 날짜 우선
        log.info(f"[Margin] 전략 A: xlsx 링크 {len(dated_links)}개 발견: {[d for d,_ in dated_links[:4]]}")
        for _date_label, xlsx_url in dated_links:
            log.info(f"[Margin] 전략 A: {_date_label} Excel 시도 → {xlsx_url}")
            xlsx_bytes = _http_get_bytes(xlsx_url, timeout=60)
            if xlsx_bytes and len(xlsx_bytes) > 5000:
                log.info(f"[Margin] 전략 A 성공: {_date_label}")
                break
            xlsx_bytes = None

    # 전략 B: 순차 월 fallback (최근 6개월)
    if not xlsx_bytes:
        log.info("[Margin] 전략 A 실패 → 전략 B (순차 월 탐색) 시작")
        from datetime import date as _date, timedelta as _td
        today = _date.today()
        for delta_months in range(0, 6):
            # 역순 월 계산
            year = today.year
            month = today.month - delta_months
            while month <= 0:
                month += 12
                year -= 1
            url = f"https://www.finra.org/sites/default/files/{year:04d}-{month:02d}/margin-statistics.xlsx"
            log.debug(f"[Margin] 전략 B 시도: {url}")
            data = _http_get_bytes(url, timeout=60)
            if data and len(data) > 5000:
                xlsx_bytes = data
                log.info(f"[Margin] 전략 B 성공: {url}")
                break

    if not xlsx_bytes:
        log.warning("[Margin] 모든 소스 실패 — FINRA Excel 다운로드 불가")
        return 0

    # Excel 파싱
    try:
        wb = _openpyxl.load_workbook(_io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        log.info(f"[Margin] Excel 로드 완료: {len(rows)}행, 열 수={len(rows[0]) if rows else 0}")
    except Exception as exc:
        log.error(f"[Margin] Excel 파싱 오류: {exc}")
        return 0

    # 첫 5행 덤프 (구조 파악용)
    for _di, _dr in enumerate(rows[:5]):
        log.info(f"[Margin] Excel row[{_di}]: {[str(c)[:30] if c is not None else None for c in _dr]}")

    # 헤더 탐색: Month/Year, Debit Balances (Margin), Free Credit (최대 15행 탐색)
    header_row_idx = None
    header = []
    for i, row in enumerate(rows[:15]):
        cells = [str(c).strip().upper() if c is not None else "" for c in row]
        if any("DEBIT" in c or "MARGIN" in c or "MONTH" in c or "PERIOD" in c for c in cells):
            header_row_idx = i
            header = cells
            log.info(f"[Margin] 헤더 행 발견 row[{i}]: {cells}")
            break

    if header_row_idx is None:
        log.warning("[Margin] 헤더 행 탐색 실패")
        return 0

    # 열 인덱스 탐색 — 헤더가 멀티행일 경우 다음 행과 결합해 재탐색
    def _find_col(cells: list[str], *keywords_groups: tuple[str, ...]) -> int | None:
        for kws in keywords_groups:
            idx = next((i for i, c in enumerate(cells) if all(k in c for k in kws)), None)
            if idx is not None:
                return idx
        return None

    # 첫 번째 헤더 행 시도
    combined_header = header[:]
    # 멀티행 헤더: 다음 행도 병합 (빈 셀이면 위 행 값 이어받기)
    if header_row_idx + 1 < len(rows):
        next_row = [str(c).strip().upper() if c is not None else "" for c in rows[header_row_idx + 1]]
        combined_header = [
            (h if h else next_row[i]) if i < len(next_row) else h
            for i, h in enumerate(combined_header)
        ]

    date_col = _find_col(combined_header,
        ("MONTH",), ("YEAR",), ("DATE",), ("PERIOD",))
    debit_col = _find_col(combined_header,
        ("DEBIT", "MARGIN"), ("DEBIT", "CUSTOMER"), ("DEBIT",))
    credit_col = _find_col(combined_header,
        ("FREE", "CREDIT"), ("CREDIT", "FREE"), ("FREE CREDIT",))

    log.info(f"[Margin] combined_header={combined_header[:8]}")
    log.info(f"[Margin] 컬럼 인덱스 → date={date_col}, debit={debit_col}, credit={credit_col}")

    if date_col is None or debit_col is None:
        log.warning(f"[Margin] 필수 컬럼 탐색 실패 (전체 헤더: {combined_header})")
        return 0

    # GDP 데이터 로드: _fetch_gdp_history() 재사용 (FRED GDP 분기별, $billion)
    gdp_map = _fetch_gdp_history()
    log.info(f"[Margin] GDP 이력 {len(gdp_map)}건 로드 (분기별)")

    import re as _re2
    from datetime import datetime as _dt2

    # 데이터 시작: 헤더 행 + 1 (멀티행 헤더면 +2)
    data_start = header_row_idx + 1
    if header_row_idx + 1 < len(rows):
        # 첫 데이터 행이 숫자 없고 텍스트면 서브헤더 → 건너뜀
        _candidate = rows[data_start]
        _cand_cells = [str(c).strip() if c is not None else "" for c in _candidate]
        if _cand_cells[date_col] and not any(ch.isdigit() for ch in _cand_cells[date_col]):
            data_start += 1
            log.info(f"[Margin] 서브헤더 행 건너뜀 (row[{header_row_idx+1}])")
    data_rows = rows[data_start:]
    log.info(f"[Margin] 데이터 행 {len(data_rows)}개 (시작 row[{data_start}])")
    conn = get_db()
    saved = 0
    for row in data_rows:
        try:
            raw_date = row[date_col]
            raw_debit = row[debit_col]
            raw_credit = row[credit_col] if credit_col is not None else None

            if raw_date is None or raw_debit is None:
                continue

            # 날짜 파싱: "Jan-2026", "2026-01", datetime 객체 등
            if hasattr(raw_date, "strftime"):
                ym = raw_date.strftime("%Y-%m")
            else:
                s = str(raw_date).strip()
                # "Month YYYY" or "Mon-YYYY" or "YYYY-MM"
                m2 = _re2.search(r"(\d{4})-(\d{1,2})", s)
                if m2:
                    ym = f"{m2.group(1)}-{int(m2.group(2)):02d}"
                else:
                    m3 = _re2.search(r"([A-Za-z]+)[- ](\d{4})", s)
                    if m3:
                        dt_p = _dt2.strptime(f"{m3.group(1)[:3]} {m3.group(2)}", "%b %Y")
                        ym = dt_p.strftime("%Y-%m")
                    else:
                        continue

            date_str = f"{ym}-01"

            # 금액 파싱 ($백만 단위)
            debit_mil = float(str(raw_debit).replace(",", "").replace("$", "").strip())
            credit_mil = None
            if raw_credit is not None:
                try:
                    credit_mil = float(str(raw_credit).replace(",", "").replace("$", "").strip())
                except Exception:
                    pass

            # GDP 조인: 모듈 레벨 _gdp_for_date(date_str, gdp_map) 사용
            gdp_b = _gdp_for_date(date_str, gdp_map)
            margin_gdp = round((debit_mil / 1000) / gdp_b * 100, 4) if gdp_b else None
            net_credit = round(credit_mil / debit_mil, 4) if (credit_mil is not None and debit_mil > 0) else None

            cur = conn.execute(
                """INSERT OR IGNORE INTO leverage_margin_debt
                   (date, margin_debt_mil, free_credit_mil, gdp_billions, margin_gdp_pct, net_credit_ratio, fetched_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (date_str, round(debit_mil, 2), round(credit_mil, 2) if credit_mil else None,
                 round(gdp_b, 2) if gdp_b else None, margin_gdp, net_credit, now_kst_str()),
            )
            saved += cur.rowcount
        except Exception as exc:
            log.debug(f"[Margin] 행 파싱 오류: {exc} | row={row}")

    conn.commit()
    conn.close()
    log.info(f"[Margin] {saved}건 신규 저장")
    return saved


def _parse_cboe_pc_csv(body: str, source_label: str) -> list[tuple[str, float]]:
    """CBOE Put/Call CSV 본문 파싱. [(YYYY-MM-DD, ratio), ...] 반환."""
    from datetime import datetime as _dt3

    lines = [l.strip() for l in body.splitlines() if l.strip()]
    if len(lines) < 2:
        log.warning(f"[Put/Call] {source_label} CSV 행 부족")
        return []

    # 면책 문구 건너뛰기 — DATE 컬럼 포함 행을 헤더로 탐색
    header_row_idx = None
    header: list[str] = []
    for i, line in enumerate(lines):
        cols = [h.strip().strip('"').upper() for h in line.split(",")]
        if any(c == "DATE" or c.startswith("DATE") for c in cols):
            header_row_idx = i
            header = cols
            break

    if header_row_idx is None:
        log.warning(f"[Put/Call] {source_label} 헤더 행(DATE) 탐색 실패")
        return []

    date_col = next((i for i, h in enumerate(header) if h == "DATE" or h.startswith("DATE")), None)
    pc_col = next((i for i, h in enumerate(header) if "P/C" in h or "PUT/CALL" in h or "RATIO" in h), None)
    if pc_col is None:
        pc_col = len(header) - 1

    log.info(f"[Put/Call] {source_label} header={header}, date_col={date_col}, pc_col={pc_col}")

    results: list[tuple[str, float]] = []
    data_lines = lines[header_row_idx + 1:]
    for line in data_lines:
        parts = [p.strip().strip('"') for p in line.split(",")]
        if len(parts) <= max(date_col, pc_col):
            continue
        try:
            raw_date = parts[date_col].strip()
            raw_pc = parts[pc_col].strip()
            if not raw_date or not raw_pc or raw_pc in ("", ".", "NA", "N/A"):
                continue
            for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
                try:
                    date_str = _dt3.strptime(raw_date, fmt).strftime("%Y-%m-%d")
                    break
                except ValueError:
                    continue
            else:
                continue
            results.append((date_str, round(float(raw_pc), 4)))
        except Exception as exc:
            log.debug(f"[Put/Call] {source_label} 행 파싱 오류: {exc} | {line}")

    if results:
        dates = [r[0] for r in results]
        log.info(f"[Put/Call] {source_label}: {len(results)}행, 날짜 범위 {min(dates)} ~ {max(dates)}")
    return results


def refresh_put_call() -> int:
    """CBOE Equity Put/Call Ratio 수집 → DB 저장.

    소스 1 (현재): https://cdn.cboe.com/api/global/us_indices/daily_prices/EQUITY_PC_RATIOS.csv
    소스 2 (이력): https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/equitypc.csv
    두 소스 모두 파싱하여 합산 저장.
    """
    CBOE_SOURCES = [
        # 현재 데이터 (2020+)
        ("current", "https://cdn.cboe.com/api/global/us_indices/daily_prices/EQUITY_PC_RATIOS.csv"),
        # 이력 데이터 (2006~2019)
        ("history", "https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/equitypc.csv"),
    ]

    all_records: list[tuple[str, float]] = []
    for label, url in CBOE_SOURCES:
        body = _http_get(url, timeout=30)
        if not body:
            log.warning(f"[Put/Call] {label} CSV 다운로드 실패: {url}")
            continue
        records = _parse_cboe_pc_csv(body, label)
        all_records.extend(records)

    if not all_records:
        log.warning("[Put/Call] 모든 소스 실패 — 데이터 없음")
        return 0

    conn = get_db()
    saved = 0
    for date_str, pc_ratio in all_records:
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO leverage_put_call (date, put_call_ratio, fetched_at) VALUES (?,?,?)",
                (date_str, pc_ratio, now_kst_str()),
            )
            saved += cur.rowcount
        except Exception as exc:
            log.debug(f"[Put/Call] DB 저장 오류: {exc} | {date_str}")

    conn.commit()
    conn.close()
    log.info(f"[Put/Call] {saved}건 신규 저장")
    return saved


# ── Discount Window / TGA / SOFR90d (FRED API) ───────────────────

def refresh_discount_window() -> int:
    """FRED WLCFLPCL (Primary Credit 잔액, $백만) 수집 → DB 저장."""
    rows = fetch_fred_observations("WLCFLPCL", limit=60)
    if rows:
        count = upsert_observations("discount_window", rows)
        log.info(f"[Discount Window] {count}건 신규 저장")
        return count
    log.warning("[Discount Window] FRED 응답 없음")
    return 0


def refresh_tga() -> int:
    """FRED WTREGEN (TGA 잔액, $백만) 수집 → DB 저장."""
    rows = fetch_fred_observations("WTREGEN", limit=60)
    if rows:
        count = upsert_observations("tga_balance", rows)
        log.info(f"[TGA] {count}건 신규 저장")
        return count
    log.warning("[TGA] FRED 응답 없음")
    return 0


def refresh_reserve_balances() -> int:
    """FRED WRESBAL (지급준비금 잔액, $백만) 수집 → DB 저장."""
    rows = fetch_fred_observations("WRESBAL", limit=60)
    if rows:
        count = upsert_observations("reserve_balances", rows)
        log.info(f"[Reserve] {count}건 신규 저장")
        return count
    log.warning("[Reserve] FRED 응답 없음")
    return 0


# FRED AA 비금융 30일 CP 금리 — 시리즈 후보를 순서대로 시도 (첫 성공 사용)
AA_CP_SERIES_CANDIDATES = ("DCPN30", "RIFSPPNAAD30NB")


def refresh_iorb(limit: int = 60) -> int:
    """FRED IORB (지준부리, %) 수집 → DB 저장. SOFR − IORB 계산용."""
    rows = fetch_fred_observations("IORB", limit=limit)
    if rows:
        return upsert_observations("iorb", rows)
    log.warning("[IORB] FRED 응답 없음")
    return 0


def refresh_aa_cp(limit: int = 60) -> int:
    """FRED AA 비금융 30일 CP 금리 자동 수집 → aa_fred. 실패 시 aa_manual 폴백 유지.
    비어 있으면 LDS σ 계산용으로 이력 1000건 로드."""
    conn = get_db()
    if conn.execute("SELECT COUNT(*) FROM aa_fred").fetchone()[0] == 0:
        limit = 1000
    conn.close()
    for sid in AA_CP_SERIES_CANDIDATES:
        rows = fetch_fred_observations(sid, limit=limit)
        if rows and any(r.get("value") not in (".", "", None) for r in rows):
            n = upsert_observations("aa_fred", rows)
            log.info(f"[AA CP] {sid} 사용 — {n}건 신규")
            return n
        log.warning(f"[AA CP] {sid} 응답 없음 — 다음 후보 시도")
    log.warning("[AA CP] 모든 FRED 후보 실패 — 수동 입력(aa_manual) 폴백")
    return 0


# ── TMRS v2 PR 2: 신규 시장 데이터 ───────────────────────────────

def refresh_ccc_oas() -> int:
    """FRED BAMLH0A3HYC (CCC 이하 US HY OAS, %) → ccc_oas (bp)."""
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM ccc_oas").fetchone()[0]
    conn.close()
    rows = fetch_fred_observations("BAMLH0A3HYC", limit=1000 if count == 0 else 10)
    if rows:
        return _upsert_oas_table("ccc_oas", rows)
    log.warning("[CCC OAS] FRED 응답 없음")
    return 0


def refresh_term_premium() -> int:
    """FRED THREEFYTP10 (Kim-Wright 10년 텀프리미엄, %) → term_premium."""
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM term_premium").fetchone()[0]
    conn.close()
    rows = fetch_fred_observations("THREEFYTP10", limit=1000 if count == 0 else 40)
    if rows:
        return upsert_observations("term_premium", rows)
    log.warning("[Term Premium] FRED THREEFYTP10 응답 없음")
    return 0


def refresh_fragility_fred() -> int:
    """Fragility 축 FRED 시리즈 → fred_series. 비어 있으면 1960년부터 전체 이력(BIS 갭은 긴 이력 필요)."""
    import fragility as _fr
    conn = get_db()
    total = 0
    diag = {}
    for sid in _fr.FRED_IDS:
        n0 = conn.execute("SELECT COUNT(*) FROM fred_series WHERE series_id=?", (sid,)).fetchone()[0]
        rows = (fetch_fred_observations(sid, limit=5000, start="1960-01-01") if n0 == 0
                else fetch_fred_observations(sid, limit=24, start="2015-01-01"))
        ins = 0
        for o in rows or []:
            v = o.get("value")
            if v in (None, ".", ""):
                continue
            try:
                conn.execute("INSERT OR REPLACE INTO fred_series (series_id, date, value) VALUES (?,?,?)",
                             (sid, o["date"], float(v)))
                ins += 1
            except (TypeError, ValueError, KeyError):
                continue
        conn.commit()
        r = conn.execute("SELECT COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last FROM fred_series "
                         "WHERE series_id=?", (sid,)).fetchone()
        diag[sid] = {"fetched": len(rows) if rows is not None else None, "n": r["n"],
                     "first": r["first"], "last": r["last"]}
        total += ins
    # OFR Hedge Fund Monitor (Form PF) — fred_series 에 "OFR:<mnemonic>" 으로 저장
    for mn in _fr.OFR_IDS:
        sid = "OFR:" + mn
        fetched = None
        try:
            body = _http_get("https://data.financialresearch.gov/hf/v1/series/timeseries?"
                             + urllib.parse.urlencode({"mnemonic": mn, "remove_nulls": "true"}), timeout=30)
            pairs = json.loads(body) if body else []
            fetched = len(pairs)
            for d, v in pairs:
                if v is None:
                    continue
                conn.execute("INSERT OR REPLACE INTO fred_series (series_id, date, value) VALUES (?,?,?)",
                             (sid, str(d)[:10], float(v)))
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            log.error(f"[Fragility] OFR {mn} 수집 오류: {exc}")
        r = conn.execute("SELECT COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last FROM fred_series "
                         "WHERE series_id=?", (sid,)).fetchone()
        diag[sid] = {"fetched": fetched, "n": r["n"], "first": r["first"], "last": r["last"]}
    # 뉴욕 연은 HHDC 90일+ 연체 비중 (분기 엑셀) — fred_series 에 "NYFED:<key>" 로 저장, 참고 카드용
    try:
        import hhdc as _hh
        ser, hd = _hh.fetch_series(now_kst().date())
        for k, rows in ser.items():
            for d, v in rows:
                conn.execute("INSERT OR REPLACE INTO fred_series (series_id, date, value) VALUES (?,?,?)",
                             ("NYFED:" + k, d, float(v)))
        conn.commit()
        FETCH_DIAG["nyfed_hhdc"] = {"url": hd.get("url"), "summary": hd.get("summary"), "keys": hd.get("keys"),
                                    "sheet": (hd.get("table") or {}).get("sheet"),
                                    "tried": [(t["url"].rsplit("/", 1)[-1], t["status"]) for t in hd.get("tried", [])]}
    except Exception as exc:  # noqa: BLE001
        log.error(f"[Fragility] 뉴욕 연은 HHDC 수집 오류: {exc}")
        FETCH_DIAG["nyfed_hhdc"] = {"error": str(exc)[:200]}
    conn.close()
    FETCH_DIAG["fragility_fred"] = diag
    log.info(f"[Fragility] FRED {len(diag)}개 시리즈 갱신, {total}건")
    return total


# L3 시장 반응 + 향후 LDS σ 계산용 종가. 비어 있으면 2년 backfill.
YF_CLOSE_SYMBOLS = ("^VIX", "^VIX3M", "^VVIX", "KRE", "SPY")


def _yf_history_retry(sym: str, expect: str | None = None, **kw):
    """yfinance 일봉. 최신 일봉이 비어 있으면 잠시 뒤 최근 5일치를 한 번 더 받아 채운다.

    야후는 미국 장 마감 몇 시간 뒤에 마지막 일봉의 종가를 비우거나 줄을 빼고 보낼 때가 있다
    (2026-12-23 12:21 KST 실행: KRE·SPY 12/22 종가 비어 있음, HYG·LQD 12/22 줄 없음).
    비었다고 보는 경우: 마지막 줄 종가가 비어 있거나, 종가 있는 마지막 날짜가 expect
    (먼저 받은 다른 종목의 최신 날짜)보다 이르다. 다시 받아도 비면 그대로 두고,
    signal desk 가 그 지표에 '지연'(lag) 표시를 붙인다.
    반환값에는 종가가 빈 줄이 없다.
    """
    import yfinance as yf
    import pandas as pd
    hist = yf.Ticker(sym).history(**kw)
    if hist is None or hist.empty:
        return hist
    last_idx = hist.index[-1].date()
    hist = hist.dropna(subset=["Close"])
    last_ok = hist.index[-1].date() if not hist.empty else None
    if last_ok is not None and last_ok >= last_idx and not (expect and str(last_ok) < expect):
        return hist
    log.warning(f"[yf] {sym}: 최신 일봉 비어 있음 (받은 마지막 {last_idx}, 종가 있는 마지막 {last_ok}"
                f"{', 기준 ' + expect if expect else ''}) — 다시 받기")
    time.sleep(3)
    try:
        again = yf.Ticker(sym).history(period="5d", interval="1d")
    except Exception as exc:
        log.warning(f"[yf] {sym}: 다시 받기 실패 ({exc})")
        again = None
    if again is not None and not again.empty:
        again = again.dropna(subset=["Close"])
        hist = pd.concat([hist, again])
        hist = hist[~hist.index.duplicated(keep="last")].sort_index()
    new_last = hist.index[-1].date() if not hist.empty else None
    FETCH_DIAG.setdefault("yf_retry", {})[sym] = {"before": str(last_ok), "after": str(new_last)}
    log.info(f"[yf] {sym}: 다시 받은 뒤 종가 있는 마지막 {new_last}")
    return hist


def refresh_yf_closes(symbols=YF_CLOSE_SYMBOLS) -> int:
    """yfinance 일별 종가 → yf_close (symbol, date). 최근 값은 덮어써서 장중 값 교정."""
    if not _yf_available:
        log.warning("[yf_close] yfinance 미설치")
        return 0
    total = 0
    latest_seen = None   # 앞서 받은 종목의 최신 날짜 — 이보다 이르면 다시 받는다
    for sym in symbols:
        try:
            conn = get_db()
            n = conn.execute("SELECT COUNT(*) FROM yf_close WHERE symbol=?", (sym,)).fetchone()[0]
            conn.close()
            hist = _yf_history_retry(sym, expect=latest_seen,
                                     period="2y" if n == 0 else "1mo", interval="1d")
            if hist is None or hist.empty:
                log.warning(f"[yf_close] {sym} 응답 없음")
                continue
            conn = get_db()
            for ts, row in hist.iterrows():
                c = row.get("Close")
                if c is None or c != c:   # NaN
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO yf_close (symbol, date, close, fetched_at) VALUES (?,?,?,?)",
                    (sym, ts.date().isoformat(), round(float(c), 4), now_kst_str()),
                )
                total += 1
            conn.commit()
            conn.close()
            last_ok = str(hist.index[-1].date())   # _yf_history_retry 가 종가 빈 줄을 뺀 뒤의 마지막 날짜
            log.info(f"[yf_close] {sym}: {len(hist)}건 (종가 있는 최신 {last_ok})")
            FETCH_DIAG.setdefault("yf_close", {})[sym] = last_ok
            latest_seen = max(latest_seen or last_ok, last_ok)
        except Exception as exc:
            log.error(f"[yf_close] {sym} 수집 오류: {exc}")
    return total


# 수집 진단 (signal-desk.json 의 fetch_diag 로 노출 — Actions 로그 없이 검증용)
FETCH_DIAG: dict = {}

# 국채 입찰 — 이표채(명목) 만기만. TIPS·FRN 제외. 재발행은 원 만기로 묶음.
AUCTION_TERMS = ("2-Year", "3-Year", "5-Year", "7-Year", "10-Year", "20-Year", "30-Year")
_FISCALDATA_AUCTIONS = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
                        "v1/accounting/od/auctions_query")


def _pick(rec: dict, *keys):
    """FiscalData(snake_case)·TreasuryDirect(camelCase) 필드명 차이를 흡수."""
    for k in keys:
        v = rec.get(k)
        if v not in (None, "", "null", "N/A"):
            return v
    return None


def _fuzzy(rec: dict, *parts, exclude=()):
    """키 이름에 parts 가 모두 들어 있는 첫 필드 값 (TreasuryDirect 'auctioned' 신형 스키마 대응)."""
    for k, v in rec.items():
        kl = k.lower()
        if all(p in kl for p in parts) and not any(x in kl for x in exclude) and v not in (None, "", "null"):
            return v
    return None


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _parse_auction(rec: dict) -> dict | None:
    if str(_pick(rec, "inflation_index_security", "tips") or "").lower() in ("yes", "y", "true"):
        return None
    if str(_pick(rec, "floating_rate", "floatingRate") or "").lower() in ("yes", "y", "true"):
        return None
    if str(_pick(rec, "security_type", "securityType") or "") not in ("Note", "Bond"):
        return None
    term = _pick(rec, "original_security_term", "originalSecurityTerm", "security_term", "securityTerm")
    if term not in AUCTION_TERMS:
        return None
    btc = _num(_pick(rec, "bid_to_cover_ratio", "bidToCoverRatio"))
    if not btc:
        return None   # 아직 결과가 안 나온 예정 입찰
    pd_ = _num(_pick(rec, "primary_dealer_accepted", "primaryDealerAccepted")
               or _fuzzy(rec, "primarydealer", "competitive", "awarded", exclude=("noncompetitive",)))
    ind = _num(_pick(rec, "indirect_bidder_accepted", "indirectBidderAccepted")
               or _fuzzy(rec, "indirectbidder", "competitive", "awarded", exclude=("noncompetitive",)))
    dr  = _num(_pick(rec, "direct_bidder_accepted", "directBidderAccepted")
               or _fuzzy(rec, "directbidder", "competitive", "awarded", exclude=("noncompetitive", "indirect")))
    comp = sum(x for x in (pd_, ind, dr) if x)
    if not comp or pd_ is None:
        return None
    adate = str(_pick(rec, "auction_date", "auctionDate") or _pick(rec, "competitiveAuctionCloseDate"))[:10]
    return {
        "cusip": _pick(rec, "cusip"), "auction_date": adate, "term": term,
        "security_term": _pick(rec, "security_term", "securityTerm"),
        "bid_to_cover": round(btc, 3),
        "dealer_pct": round(pd_ / comp * 100, 2),
        "indirect_pct": round((ind or 0) / comp * 100, 2),
        "direct_pct": round((dr or 0) / comp * 100, 2),
        "high_yield": _num(_pick(rec, "high_yield", "highYield")),
    }


def fetch_treasury_auctions(days: int = 800) -> list[dict]:
    """Treasury FiscalData 입찰 결과 (기본 ~2년). 실패 시 TreasuryDirect API 폴백."""
    start = (now_kst().date() - timedelta(days=days)).isoformat()
    recs: list = []
    page = 1
    while page <= 10:
        q = urllib.parse.urlencode({
            "filter": f"auction_date:gte:{start},security_type:in:(Note,Bond)",
            "sort": "-auction_date", "page[size]": "500", "page[number]": str(page),
        }, safe=":,()[]")
        body = _http_get(f"{_FISCALDATA_AUCTIONS}?{q}", timeout=30)
        if not body:
            break
        try:
            j = json.loads(body)
        except ValueError:
            break
        data = j.get("data") or []
        recs.extend(data)
        if page == 1 and data:
            log.info(f"[Auctions] FiscalData 필드 예: {sorted(data[0].keys())[:60]}")
        if len(data) < 500:
            break
        page += 1
    fd = [a for a in (_parse_auction(r) for r in recs) if a]

    # TreasuryDirect — 입찰 당일 결과가 올라오는 원천. FiscalData 공표 지연을 메우기 위해 항상 합침
    td_raw: list = []
    td_err: list = []
    td_urls = ["https://www.treasurydirect.gov/TA_WS/securities/auctioned?"
               + urllib.parse.urlencode({"format": "json", "type": t, "days": "120"}) for t in ("Note", "Bond")]
    td_urls += ["https://www.treasurydirect.gov/TA_WS/securities/search?"
                + urllib.parse.urlencode({"type": t, "startDate": start, "format": "json",
                                          "dateFieldName": "auctionDate"}) for t in ("Note", "Bond")]
    for url in td_urls:
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/120 Safari/537.36", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body)
            td_raw.extend(data if isinstance(data, list) else [])
        except Exception as e:
            td_err.append(f"{url.split('/TA_WS/')[1][:40]}: {str(e)[:120]}")
    td = [a for a in (_parse_auction(r) for r in td_raw) if a]
    if td_raw and not td:
        smp = td_raw[0]
        td_err.append("parse0 keys: " + ",".join(sorted(smp.keys()))[:2500])
        td_err.append("parse0 vals: " + json.dumps({k: smp.get(k) for k in smp
                                                     if any(x in k.lower() for x in
                                                            ("term", "type", "tips", "dealer", "cover"))})[:900])

    merged: dict = {}
    for a in fd + td:   # 같은 (cusip, 입찰일)이면 TreasuryDirect 값이 덮어씀
        merged[(a["cusip"], a["auction_date"])] = a
    out = list(merged.values())
    latest = lambda xs: max((a["auction_date"] for a in xs), default=None)
    log.info(f"[Auctions] FiscalData {len(fd)}건(최신 {latest(fd)}) + TreasuryDirect {len(td)}건(최신 {latest(td)})")
    FETCH_DIAG["auctions"] = {"fiscaldata": len(fd), "fiscaldata_latest": latest(fd),
                              "treasurydirect": len(td), "treasurydirect_raw": len(td_raw),
                              "treasurydirect_latest": latest(td), "treasurydirect_errors": td_err,
                              "merged": len(out)}
    return out


def refresh_treasury_auctions() -> int:
    conn = get_db()
    n = conn.execute("SELECT COUNT(*) FROM treasury_auctions").fetchone()[0]
    conn.close()
    rows = fetch_treasury_auctions(800 if n == 0 else 60)
    if not rows:
        log.warning("[Auctions] 입찰 결과 없음")
        return 0
    conn = get_db()
    for a in rows:
        conn.execute(
            "INSERT OR REPLACE INTO treasury_auctions (cusip, auction_date, term, security_term, "
            "bid_to_cover, dealer_pct, indirect_pct, direct_pct, high_yield, fetched_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (a["cusip"] or "", a["auction_date"], a["term"], a["security_term"], a["bid_to_cover"],
             a["dealer_pct"], a["indirect_pct"], a["direct_pct"], a["high_yield"], now_kst_str()),
        )
    conn.commit()
    conn.close()
    return len(rows)


def _auction_panel(conn) -> list[dict]:
    """만기별 최신 입찰을 직전 6회 평균과 비교해 점수·메모 생성.

    s = max( 응찰률 하락률 0%→15% , 딜러 비율 증가 0→+10%p ) 선형.
    딜러가 떠안은 비율 = Tail 대용 (WI 금리 무료 데이터 없음).
    """
    panel = []
    for term in AUCTION_TERMS:
        rows = conn.execute(
            "SELECT * FROM treasury_auctions WHERE term=? ORDER BY auction_date DESC LIMIT 7", (term,)
        ).fetchall()
        if len(rows) < 4:
            continue
        cur, prev = rows[0], rows[1:]
        avg = lambda k: sum(r[k] for r in prev if r[k] is not None) / max(1, sum(1 for r in prev if r[k] is not None))
        a_btc, a_dl, a_in = avg("bid_to_cover"), avg("dealer_pct"), avg("indirect_pct")
        btc_drop = (a_btc - cur["bid_to_cover"]) / a_btc * 100 if a_btc else 0.0
        dl_up = cur["dealer_pct"] - a_dl
        s = max(_lin_score(btc_drop, 0, 15), _lin_score(dl_up, 0, 10))
        if s >= 0.5:
            verdict = "수요 약함"
        elif s >= 0.15:
            verdict = "다소 약함"
        elif btc_drop < 0 and dl_up < 0:
            verdict = "수요 양호"
        else:
            verdict = "평이"
        arrow = lambda x, a: "↑" if x > a else "↓" if x < a else "="
        lbl = term.replace("-Year", "Y")
        md = cur["auction_date"][5:].replace("-", "/")
        memo = (f"{lbl} {md}: 응찰률 {cur['bid_to_cover']:.2f} (평균 {a_btc:.2f}) {arrow(cur['bid_to_cover'], a_btc)}, "
                f"딜러 {cur['dealer_pct']:.0f}% (평균 {a_dl:.0f}%) {arrow(cur['dealer_pct'], a_dl)}, "
                f"Indirect {cur['indirect_pct']:.0f}% (평균 {a_in:.0f}%) {arrow(cur['indirect_pct'], a_in)} → {verdict}")
        panel.append(dict(term=lbl, date=cur["auction_date"], btc=cur["bid_to_cover"], btc_avg=round(a_btc, 3),
                          dealer=cur["dealer_pct"], dealer_avg=round(a_dl, 2), indirect=cur["indirect_pct"],
                          indirect_avg=round(a_in, 2), high_yield=cur["high_yield"], s=round(s, 4),
                          verdict=verdict, memo=memo))
    return panel


# ── TMRS v2 PR 3: AI 신용 바스켓 (Merton 부도거리 + 외가격 풋 IV) ──────
# CDS 는 무료 자동 수집이 안 되므로 주가·재무제표·옵션으로 신용위험을 대신 잰다.
AI_CREDIT_NAMES = {
    "CRWV":   "CoreWeave",
    "NBIS":   "Nebius",
    "ORCL":   "Oracle",
    "9984.T": "SoftBank Group",
}
AI_CDS_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "manual", "ai_cds.csv")


def _norm_cdf(x: float) -> float:
    import math
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def merton_dd(equity: float, debt_point: float, sigma_e: float, mu: float = 0.04, T: float = 1.0) -> float | None:
    """Bharath-Shumway(2008) 단순 Merton 부도거리.

    V = E + F, σD = 0.05 + 0.25σE, σV = (E/V)σE + (F/V)σD
    DD = [ln(V/F) + (μ − ½σV²)T] / (σV√T)
    F(부도점) = 단기부채 + ½ 장기부채 (KMV 관례). μ 는 과거 수익률 대신 4% 고정 — AI 주 급등이 DD 를 부풀리지 않게.
    """
    import math
    if not equity or not debt_point or not sigma_e or equity <= 0 or debt_point <= 0 or sigma_e <= 0:
        return None
    V = equity + debt_point
    sigma_d = 0.05 + 0.25 * sigma_e
    sigma_v = (equity / V) * sigma_e + (debt_point / V) * sigma_d
    return round((math.log(V / debt_point) + (mu - 0.5 * sigma_v ** 2) * T) / (sigma_v * math.sqrt(T)), 3)


def _bs_put(S, K, T, r, sig):
    import math
    d1 = (math.log(S / K) + (r + 0.5 * sig * sig) * T) / (sig * math.sqrt(T))
    d2 = d1 - sig * math.sqrt(T)
    return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)


def implied_vol_put(price, S, K, T, r=0.04) -> float | None:
    """풋 가격 → Black-Scholes IV (이분법). yfinance 의 impliedVolatility 는 장외 시간에 0.125 같은
    자리표시값을 주는 경우가 있어 호가 중간값으로 직접 계산한다."""
    if not price or price <= 0 or T <= 0:
        return None
    intrinsic = max(K * __import__("math").exp(-r * T) - S, 0.0)
    if price <= intrinsic + 1e-9:
        return None
    lo, hi = 0.01, 5.0
    if _bs_put(S, K, T, r, hi) < price:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if _bs_put(S, K, T, r, mid) > price:
            hi = mid
        else:
            lo = mid
    return round((lo + hi) / 2, 4)


def _bs_row(df, *names):
    for n in names:
        if n in df.index:
            for v in df.loc[n].tolist():
                if v is not None and v == v:
                    return float(v)
    return None


def _fetch_ai_credit_one(sym: str) -> dict | None:
    import math
    t = yf.Ticker(sym)
    # 최신 일봉이 비면 다시 받는다. 미국 종목은 SPY 날짜와도 비교 (도쿄 상장 SoftBank 는 휴장일이 달라 제외)
    expect = None if sym.endswith(".T") else FETCH_DIAG.get("yf_close", {}).get("SPY")
    hist = _yf_history_retry(sym, expect=expect, period="3y", interval="1d")
    if hist is None or len(hist) < 120:
        return None
    closes = [float(c) for c in hist["Close"].tolist() if c == c]
    all_rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]

    def _sig(rs):
        m = sum(rs) / len(rs)
        return math.sqrt(sum((x - m) ** 2 for x in rs) / (len(rs) - 1)) * math.sqrt(252)

    win = min(252, len(all_rets))
    sigma_e = _sig(all_rets[-win:])
    # 현재가는 시가총액·옵션 호가와 같은 시점이어야 한다. 일봉 종가가 비면 closes[-1] 은 하루 전 값이지만
    # fast_info 는 그때 시세(regularMarketPrice)로 채우고 시가총액도 같은 값으로 계산한다. 평소에는 두 값이 같다.
    price = closes[-1]
    try:
        spot = float(t.fast_info["last_price"])
        if spot > 0:
            price = spot
    except Exception:
        pass

    equity = None
    try:
        equity = float(t.fast_info["market_cap"])
    except Exception:
        pass
    if not equity:
        try:
            equity = float(t.info.get("marketCap") or 0) or None
        except Exception:
            equity = None

    bs = None
    for attr in ("quarterly_balance_sheet", "balance_sheet"):
        try:
            df = getattr(t, attr)
            if df is not None and not df.empty:
                bs = df
                break
        except Exception:
            continue
    debt_point = None
    if bs is not None:
        cur = _bs_row(bs, "Current Debt And Capital Lease Obligation", "Current Debt")
        lt = _bs_row(bs, "Long Term Debt And Capital Lease Obligation", "Long Term Debt")
        tot = _bs_row(bs, "Total Debt")
        # 한쪽이 비면 0 으로 두지 않고 Total Debt 에서 나머지를 뺀 값으로 채운다 (감사 C9)
        if cur is None and lt is not None and tot:
            cur = max(tot - lt, 0.0)
        elif lt is None and cur is not None and tot:
            lt = max(tot - cur, 0.0)
        if cur is not None and lt is not None:
            debt_point = cur + 0.5 * lt
        elif tot:
            debt_point = 0.75 * tot
        elif cur is not None or lt is not None:
            debt_point = (cur or 0) + 0.5 * (lt or 0)   # Total Debt 도 없을 때만: 아는 쪽만 반영
    dd = merton_dd(equity, debt_point, sigma_e) if equity and debt_point else None

    # 자기 과거 대비 위치: 같은 부채·주식수로 과거 주가와 롤링 σ 를 넣어 DD 이력을 만들고
    # 현재 DD 의 백분위를 구한다. AI 주는 변동성이 커서 절대 DD 가 늘 낮으므로 '변화'를 본다.
    dd_pct = dd_p5 = dd_sig_d = mi_m = mi_n = None
    if dd is not None and price > 0 and len(all_rets) >= 160:
        shares = equity / price
        w = min(252, len(all_rets) - 60)
        hist_dd = []
        for i in range(w, len(all_rets) + 1):
            d_i = merton_dd(shares * closes[i], debt_point, _sig(all_rets[i - w:i]))
            if d_i is not None:
                hist_dd.append(d_i)
        if len(hist_dd) >= 60:
            dd_pct = round(sum(1 for x in hist_dd if x <= dd) / len(hist_dd) * 100, 1)
            # LDS v2 용: 장벽 = 자기 과거 하위 5% DD, σ = max(최근 20일, 장기 중앙값) 일변화 σ
            srt = sorted(hist_dd)
            dd_p5 = srt[max(0, int(len(srt) * 0.05) - 1)]
            sr, sl = _daily_sigma(hist_dd + [dd])
            dd_sig_d = max(x for x in (sr, sl) if x) if (sr or sl) else None
            if dd > dd_p5:
                mi_m, mi_n = _max_ignorance(hist_dd + [dd], dd - dd_p5, -1)

    # 외가격 풋 IV: 만기 25~90일, 행사가 현재가 80% 근처. 호가 중간값으로 IV 직접 계산
    put_iv = put_strike = put_expiry = None
    try:
        today = now_kst().date()
        exps = [e for e in (t.options or [])
                if 25 <= (datetime.strptime(e, "%Y-%m-%d").date() - today).days <= 90]
        if exps:
            put_expiry = exps[0]
            T = (datetime.strptime(put_expiry, "%Y-%m-%d").date() - today).days / 365.0
            puts = t.option_chain(put_expiry).puts
            puts = puts[(puts["strike"] < price) & (puts["strike"] > 0.6 * price)]
            best = None
            for _, row in puts.iterrows():
                bid, ask, last = row.get("bid") or 0, row.get("ask") or 0, row.get("lastPrice") or 0
                px = (bid + ask) / 2 if bid > 0 and ask > 0 else last
                if not px or px <= 0:
                    continue
                gap = abs(row["strike"] - 0.8 * price)
                if best is None or gap < best[0]:
                    best = (gap, float(row["strike"]), float(px))
            if best:
                put_strike = best[1]
                put_iv = implied_vol_put(best[2], price, put_strike, T)
    except Exception as exc:
        log.debug(f"[AI credit] {sym} 옵션 조회 실패: {exc}")

    cur_code = None
    try:
        cur_code = t.fast_info["currency"]
    except Exception:
        pass
    return dict(date=hist.index[-1].date().isoformat(), symbol=sym, dd=dd, dd_pct=dd_pct, dd_p5=dd_p5, dd_sig_d=dd_sig_d,
                mi_m=mi_m, mi_n=mi_n, put_iv=put_iv,
                sigma_e=round(sigma_e, 4), equity=equity, debt_point=debt_point,
                put_strike=put_strike, put_expiry=put_expiry, currency=cur_code)


def refresh_ai_credit() -> int:
    if not _yf_available:
        return 0
    n = 0
    for sym in AI_CREDIT_NAMES:
        try:
            r = _fetch_ai_credit_one(sym)
        except Exception as exc:
            log.error(f"[AI credit] {sym} 오류: {exc}")
            FETCH_DIAG.setdefault("ai_credit", {})[sym] = f"error: {str(exc)[:120]}"
            continue
        if not r:
            FETCH_DIAG.setdefault("ai_credit", {})[sym] = "no data"
            continue
        FETCH_DIAG.setdefault("ai_credit", {})[sym] = {k: r[k] for k in ("date", "dd", "dd_pct", "put_iv",
                                                                         "put_strike", "sigma_e", "debt_point",
                                                                         "equity")}
        conn = get_db()
        conn.execute(
            "INSERT OR REPLACE INTO ai_credit (date, symbol, dd, dd_pct, dd_p5, dd_sig_d, mi_m, mi_n, put_iv, "
            "sigma_e, equity, debt_point, put_strike, put_expiry, currency, fetched_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["date"], sym, r["dd"], r["dd_pct"], r["dd_p5"], r["dd_sig_d"], r["mi_m"], r["mi_n"], r["put_iv"], r["sigma_e"], r["equity"], r["debt_point"],
             r["put_strike"], r["put_expiry"], r["currency"], now_kst_str()),
        )
        conn.commit()
        conn.close()
        n += 1
        log.info(f"[AI credit] {sym}: DD={r['dd']} putIV={r['put_iv']} σE={r['sigma_e']}")
    return n


def load_ai_cds_manual() -> list[dict]:
    """data/manual/ai_cds.csv — 기사에서 본 CDS. 점수 미반영, 비교 표시용. 이름별 최신 1건."""
    import csv
    latest: dict = {}
    try:
        with open(AI_CDS_CSV, encoding="utf-8") as f:
            for row in csv.DictReader(line for line in f if line.strip() and not line.startswith("#")):
                name = (row.get("name") or "").strip()
                if not name or not row.get("cds_bp"):
                    continue
                try:
                    row["cds_bp"] = float(row["cds_bp"])
                except ValueError:
                    continue
                if name not in latest or row["date"] > latest[name]["date"]:
                    latest[name] = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
    except FileNotFoundError:
        pass
    return list(latest.values())


def _ai_credit_score(dd_pct, put_iv, sigma_e) -> float | None:
    """회사별 s: 부도거리의 자기 과거 백분위 50→5 선형 70% + (풋 IV ÷ 실현변동성) 1.0→1.6 선형 30%.
    IV 없으면 DD 만. 절대 DD 는 표시만 (고변동 AI 주는 평소에도 1~3σ)."""
    s_dd = _lin_score(dd_pct, 50.0, 5.0) if dd_pct is not None else None
    s_iv = _lin_score(put_iv / sigma_e, 1.0, 1.6) if (put_iv and sigma_e) else None
    if s_dd is None:
        return s_iv   # 둘 다 없으면 None — 0(정상)으로 세지 않고 바스켓에서 뺀다 (감사 C9)
    if s_iv is None:
        return s_dd
    return round(0.7 * s_dd + 0.3 * s_iv, 4)


def refresh_sofr_90d() -> int:
    """FRED SOFR90DAYAVG (SOFR 90일 평균, %) 수집 → DB 저장."""
    rows = fetch_fred_observations("SOFR90DAYAVG", limit=60)
    if rows:
        count = upsert_observations("sofr_90d", rows)
        log.info(f"[SOFR 90d] {count}건 신규 저장")
        return count
    log.warning("[SOFR 90d] FRED 응답 없음")
    return 0


# ── RP / RRP 오퍼레이션 결과 수집 ────────────────────────────────

def _fetch_one_rprp(kind: str) -> dict | None:
    """
    kind: 'reverserepo'(RRP) 또는 'repo'(RP)
    NY Fed /api/rp/{kind}/results/lastTwoWeeks.json 에서 최신 1건 반환
    반환 형식: {op_date, total_accepted_bil, total_submitted_bil} 또는 None
    """
    # 2026-12-28 감사: 옛 주소(/rp/{kind}/results/…)로는 이력 전체에서 RP 가 한 번도 수집되지 않았다.
    # NY Fed API 는 /rp/{operationType}/{method}/results/… 형식으로 보여 method(all) 를 넣은 주소를 먼저 시도하고,
    # 결과는 FETCH_DIAG["rprp"] 에 남겨 Actions 한 번으로 확인한다.
    urls = [f"{NYFED_BASE}/rp/{kind}/all/results/lastTwoWeeks.json",
            f"{NYFED_BASE}/rp/{kind}/results/lastTwoWeeks.json"]
    diag = FETCH_DIAG.setdefault("rprp", {}).setdefault(kind, [])
    data = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=NYFED_HEADERS)
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read().decode("utf-8")
            js = json.loads(body)
            top = js.get("repo", js) if isinstance(js, dict) else {}
            n = len((top.get("operations") or top.get("propositions") or []) if isinstance(top, dict) else [])
            diag.append({"url": url.replace(NYFED_BASE, ""), "status": 200, "ops": n,
                         "keys": list(js.keys())[:5] if isinstance(js, dict) else None})
            if n:
                data = js
                break
        except urllib.error.HTTPError as e:
            diag.append({"url": url.replace(NYFED_BASE, ""), "status": e.code})
        except Exception as e:  # noqa: BLE001
            diag.append({"url": url.replace(NYFED_BASE, ""), "error": str(e)[:120]})
    if not data:
        log.warning(f"[{kind.upper()}] API 응답 없음 — {diag}")
        return None

    # 응답 구조 탐색: repo.operations 또는 최상위 operations
    repo_obj = data.get("repo", data)
    ops = repo_obj.get("operations") or []
    if not ops:
        # 일부 응답은 propositions 키에 들어오기도 함
        ops = repo_obj.get("propositions") or []
    if not ops:
        log.warning(f"[{kind.upper()}] 오퍼레이션 데이터 없음 — keys: {list(data.keys())}")
        return None

    # 날짜 기준 최신 오퍼레이션 1건
    ops_sorted = sorted(ops, key=lambda x: x.get("operationDate") or "", reverse=True)
    op = ops_sorted[0]
    op_date = op.get("operationDate")

    # 금액 필드: totalAmtAccepted / totalAmtSubmitted (달러)
    raw_accepted  = op.get("totalAmtAccepted")  or op.get("totalAccepted")  or 0
    raw_submitted = op.get("totalAmtSubmitted") or op.get("totalSubmitted") or 0

    rec = {
        "op_date":             op_date,
        "total_accepted_bil":  round(float(raw_accepted)  / 1e9, 4),
        "total_submitted_bil": round(float(raw_submitted) / 1e9, 4),
    }
    log.info(f"[{kind.upper()}] {op_date}: accepted={rec['total_accepted_bil']:.4f}B  submitted={rec['total_submitted_bil']:.4f}B")
    return rec


def fetch_fedop_rprp() -> dict:
    """
    RRP(역레포)와 RP(레포) 최신 오퍼레이션 결과를 각각 수집.
    반환: {'rrp': {...}, 'rp': {...}}
    """
    rrp_rec = _fetch_one_rprp("reverserepo")
    rp_rec  = _fetch_one_rprp("repo")
    return {"rrp": rrp_rec, "rp": rp_rec}


def upsert_fedop_rprp(rrp_rec: dict | None, rp_rec: dict | None) -> None:
    """RRP / RP 오퍼레이션 결과를 DB에 저장합니다."""
    conn = get_db()
    for table, rec in [("fedop_rrp", rrp_rec), ("fedop_rp", rp_rec)]:
        if not rec or not rec.get("op_date"):
            continue
        conn.execute(
            f"INSERT OR REPLACE INTO {table} "
            "(op_date, total_accepted_bil, total_submitted_bil, fetched_at) VALUES (?,?,?,?)",
            (rec["op_date"], rec["total_accepted_bil"], rec["total_submitted_bil"], now_kst_str()),
        )
        log.info(f"[{table}] 저장: {rec['op_date']}")
    conn.commit()
    conn.close()


# ── Fed Operation 데이터 수집 ──────────────────────────────────

FEDOP_AMBS_URL    = f"{NYFED_BASE}/ambs/all/results/details/last/30.json"
FEDOP_SECLEND_URL = f"{NYFED_BASE}/seclending/all/results/details/last/30.json"
FEDOP_TSY_URL     = f"{NYFED_BASE}/tsy/all/results/details/last/30.json"
FEDOP_SOMA_URL    = f"{NYFED_BASE}/soma/summary.json"


def fetch_fedop_soma() -> list[dict]:
    """SOMA 주간 보유 현황을 반환합니다. 반환: [{asof_date, total_bil, mbs_bil}, ...]"""
    data = _nyfed_get(FEDOP_SOMA_URL)
    if not data:
        return []
    items = data.get("soma", {}).get("summary", [])
    result = []
    for it in items:
        try:
            total = float(it.get("total") or 0)
            mbs   = float(it.get("mbs")   or 0)
            result.append({
                "asof_date": it["asOfDate"],
                "total_bil": round(total / 1e9, 4),
                "mbs_bil":   round(mbs   / 1e9, 4),
            })
        except Exception:
            continue
    return result


def fetch_fedop_ambs() -> list[dict]:
    """AMBS 낙찰 결과를 반환합니다. 반환: [{operation_id, op_date, direction, accepted_bil, op_type}, ...]"""
    data = _nyfed_get(FEDOP_AMBS_URL)
    if not data:
        return []
    auctions = data.get("ambs", {}).get("auctions", [])
    result = []
    for op in auctions:
        try:
            accepted_str  = op.get("totalAcceptedOrigFace") or op.get("totalAcceptedCurrFace") or "0"
            submitted_str = op.get("totalSubmittedOrigFace") or op.get("totalSubmittedCurrFace") or "0"
            accepted_bil  = round(float(accepted_str)  / 1e9, 6)
            submitted_bil = round(float(submitted_str) / 1e9, 6)
            result.append({
                "operation_id": op["operationId"],
                "op_date":      op["operationDate"],
                "direction":    op.get("operationDirection", ""),
                "accepted_bil": accepted_bil,
                "submitted_bil": submitted_bil,
                "op_type":      op.get("operationType", ""),
            })
        except Exception:
            continue
    return result


def fetch_fedop_seclending() -> list[dict]:
    """증권대여 낙찰 결과를 반환합니다. 반환: [{operation_id, op_date, accepted_bil, submitted_bil}, ...]"""
    data = _nyfed_get(FEDOP_SECLEND_URL)
    if not data:
        return []
    ops = data.get("seclending", {}).get("operations", [])
    result = []
    for op in ops:
        try:
            par_accepted  = float(op.get("totalParAmtAccepted")  or 0)
            par_submitted = float(op.get("totalParAmtSubmitted") or 0)
            result.append({
                "operation_id":  op["operationId"],
                "op_date":       op["operationDate"],
                "par_accepted_bil": round(par_accepted  / 1e9, 6),
                "accepted_bil":  round(par_accepted  / 1e9, 6),
                "submitted_bil": round(par_submitted / 1e9, 6),
            })
        except Exception:
            continue
    return result


def fetch_fedop_tsy() -> list[dict]:
    """국채 아웃라이트 낙찰 결과를 반환합니다. 반환: [{operation_id, op_date, direction, accepted_bil, submitted_bil, op_type}, ...]"""
    data = _nyfed_get(FEDOP_TSY_URL)
    if not data:
        return []
    auctions = data.get("treasury", {}).get("auctions", [])
    result = []
    for op in auctions:
        try:
            accepted  = float(op.get("totalParAmtAccepted")  or 0)
            submitted = float(op.get("totalParAmtSubmitted") or 0)
            result.append({
                "operation_id":  op["operationId"],
                "op_date":       op["operationDate"],
                "direction":     op.get("operationDirection", ""),
                "accepted_bil":  round(accepted  / 1e9, 6),
                "submitted_bil": round(submitted / 1e9, 6),
                "op_type":       op.get("operationType", ""),
            })
        except Exception:
            continue
    return result


def upsert_fedop_soma(records: list[dict]) -> int:
    """SOMA 주간 데이터를 DB에 저장합니다."""
    if not records:
        return 0
    conn  = get_db()
    now   = now_kst_str()
    count = 0
    for r in records:
        cur = conn.execute(
            "INSERT OR IGNORE INTO fedop_soma (asof_date, total_bil, mbs_bil, fetched_at) VALUES (?,?,?,?)",
            (r["asof_date"], r["total_bil"], r.get("mbs_bil"), now),
        )
        count += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[fedop_soma] 신규 저장: {count}건")
    return count


def upsert_fedop_ambs(records: list[dict]) -> int:
    conn  = get_db()
    now   = now_kst_str()
    count = 0
    for r in records:
        cur = conn.execute(
            "INSERT OR REPLACE INTO fedop_ambs "
            "(operation_id, op_date, direction, accepted_bil, submitted_bil, op_type, fetched_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (r["operation_id"], r["op_date"], r.get("direction"),
             r.get("accepted_bil"), r.get("submitted_bil"), r.get("op_type"), now),
        )
        count += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[fedop_ambs] 저장: {count}건 (submitted_bil 포함)")
    return count


def upsert_fedop_seclending(records: list[dict]) -> int:
    conn  = get_db()
    now   = now_kst_str()
    count = 0
    for r in records:
        cur = conn.execute(
            "INSERT OR REPLACE INTO fedop_seclending "
            "(operation_id, op_date, par_accepted_bil, accepted_bil, submitted_bil, fetched_at) "
            "VALUES (?,?,?,?,?,?)",
            (r["operation_id"], r["op_date"],
             r.get("par_accepted_bil"), r.get("accepted_bil"),
             r.get("submitted_bil"), now),
        )
        count += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[fedop_seclending] 저장: {count}건 (submitted_bil 포함)")
    return count


def upsert_fedop_tsy(records: list[dict]) -> int:
    conn  = get_db()
    now   = now_kst_str()
    count = 0
    for r in records:
        cur = conn.execute(
            "INSERT OR REPLACE INTO fedop_tsy "
            "(operation_id, op_date, direction, accepted_bil, submitted_bil, op_type, fetched_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (r["operation_id"], r["op_date"], r.get("direction"),
             r.get("accepted_bil"), r.get("submitted_bil"), r.get("op_type"), now),
        )
        count += cur.rowcount
    conn.commit()
    conn.close()
    log.info(f"[fedop_tsy] 신규 저장: {count}건")
    return count


def refresh_fedop():
    """Fed Operation 지표(SOMA, AMBS, SecLending, TSY)를 갱신합니다."""
    log.info("[FedOp] 갱신 시작")
    soma = fetch_fedop_soma()
    if soma:
        upsert_fedop_soma(soma)
    ambs = fetch_fedop_ambs()
    if ambs:
        upsert_fedop_ambs(ambs)
    seclend = fetch_fedop_seclending()
    if seclend:
        upsert_fedop_seclending(seclend)
    tsy = fetch_fedop_tsy()
    if tsy:
        upsert_fedop_tsy(tsy)
    # RP(SRF) / RRP 오퍼레이션 결과 — TMRS v2 'SRF + Discount Window' 입력
    try:
        rprp = fetch_fedop_rprp()
        upsert_fedop_rprp(rprp.get("rrp"), rprp.get("rp"))
    except Exception as exc:
        log.error(f"[FedOp] RP/RRP 오퍼레이션 수집 오류: {exc}")
    log.info("[FedOp] 갱신 완료")


def refresh_nyfed():
    """NY Fed 전체 지표(EFFR, SOFR, RRP, FedOp)를 한 번에 갱신합니다."""
    log.info(f"[NY Fed] 갱신 시작 ({now_kst_str()})")
    nyfed_ok = True
    for series, table in [("effr", "nyfed_effr"), ("sofr", "nyfed_sofr")]:
        rec = fetch_nyfed_rate(series)
        if rec:
            upsert_nyfed_rate(table, rec)
            telegram_alerts.record_success(f"nyfed_{series}")
            # ── 알람 체크: 직전 2개 레코드 비교 ────────────────
            try:
                conn = get_db()
                rows = conn.execute(
                    f"SELECT rate FROM {table} ORDER BY date DESC LIMIT 2"
                ).fetchall()
                conn.close()
                if len(rows) >= 2:
                    telegram_alerts.check_and_alert(series, rows[0]["rate"], rows[1]["rate"])
            except Exception as exc:
                log.error(f"[NY Fed] {series} 알람 체크 오류: {exc}")
        else:
            log.warning(f"[NY Fed] {series.upper()} 갱신 실패")
            telegram_alerts.record_error(f"nyfed_{series}", f"{series.upper()} API 응답 없음")
            nyfed_ok = False

    rrp = fetch_nyfed_rrp()
    if rrp:
        upsert_nyfed_rrp(rrp)
    else:
        log.warning("[NY Fed] RRP 갱신 실패")

    refresh_fedop()
    log.info(f"[NY Fed] 갱신 완료 ({now_kst_str()})")


# ── 텔레그램 알람 (telegram_alerts 모듈로 위임) ─────────────────
# 구 check_telegram_alert 함수는 telegram_alerts.py로 이전되었습니다.
# 기존 라우트 코드에서 참조하는 "alert" 키는 None으로 대체됩니다.


# ── 인증 미들웨어: 보호가 필요하지 않은 경로 목록 ─────────────
_PUBLIC_PREFIXES = (
    "/auth/", "/health", "/static/",
    "/data", "/signal-desk", "/nyfed", "/fedop",
    "/volatility", "/jpy", "/portfolio",
    "/indicator/", "/history", "/records", "/credit",
    "/aa-input", "/fetch-now", "/signal-desk/recalculate",
)

@app.before_request
def require_login():
    """로그인되지 않은 사용자는 /auth/login으로 리디렉션합니다."""
    # 공개 경로는 통과
    if any(request.path.startswith(p) for p in _PUBLIC_PREFIXES):
        return None
    if not current_user.is_authenticated:
        return redirect(f"/auth/login?next={request.path}")
    return None


def _admin_only(f):
    """관리자 전용 라우트 데코레이터."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin():
            return jsonify({"error": "관리자 권한이 필요합니다."}), 403
        return f(*args, **kwargs)
    return decorated


# ── 관리자 API ─────────────────────────────────────────────────

@app.route("/admin/users")
@_admin_only
def admin_users():
    """관리자 전용: 전체 사용자 로그인 이력을 반환합니다."""
    conn = get_db()
    rows = conn.execute(
        "SELECT email, name, first_login, last_login, last_ip, login_count "
        "FROM users ORDER BY last_login DESC"
    ).fetchall()
    conn.close()
    return jsonify({
        "users": [dict(r) for r in rows],
        "total": len(rows),
    })


# ── Flask 라우트 ───────────────────────────────────────────────

@app.route("/")
def index():
    resp = make_response(render_template("index.html"))
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    return resp


def _parse_fetched_at(raw: str) -> str:
    """fetched_at 문자열을 KST 포맷으로 통일합니다."""
    if not raw:
        return None
    if "KST" in raw:
        return raw
    try:
        utc_dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if utc_dt.tzinfo is None:
            utc_dt = pytz.utc.localize(utc_dt)
        return utc_dt.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    except Exception:
        return raw


def _build_indicator_payload(series_id: str) -> dict:
    """지표 하나의 데이터 페이로드를 만들어 반환합니다."""
    meta = INDICATORS[series_id]
    conn = get_db()
    rows = conn.execute(
        f"SELECT date, value, fetched_at FROM {meta['table']} ORDER BY date DESC LIMIT 60"
    ).fetchall()
    conn.close()

    records = [{"date": r["date"], "value": r["value"]} for r in rows]
    records_asc = list(reversed(records))

    current = records[0] if records else None
    previous = records[1] if len(records) > 1 else None

    change = change_pct = last_fetched_kst = None
    alert = None  # 알람은 make_refresh_job 내 스케줄 갱신 시점에 발송됨

    if rows:
        last_fetched_kst = _parse_fetched_at(rows[0]["fetched_at"])

    if current and previous:
        change = round(current["value"] - previous["value"], 4)
        change_pct = round((change / previous["value"]) * 100, 2)

    return {
        "series_id": series_id,
        "indicator_name": meta["name"],
        "description": meta.get("description", ""),
        "color": meta.get("color", "#4299e1"),
        "current": current,
        "previous": previous,
        "change": change,
        "change_pct": change_pct,
        "alert": alert,
        "records": records_asc,
        "total_count": len(records_asc),
        "observation_date": current["date"] if current else None,
        "last_fetched_at": last_fetched_kst,
        "next_schedule": _get_next_schedule_str(meta["schedule"]),
    }


@app.route("/data")
def get_data():
    """HY OA Index, A2/P2 CP, AA CP, A2/P2-AA 스프레드를 반환합니다."""
    hy = _build_indicator_payload("BAMLH0A0HYM2")
    cp = _build_indicator_payload("RIFSPPNA2P2D30NB")

    # AA: FRED 자동(aa_fred, DCPN30) 우선 → 없으면 수동 입력(aa_manual) 폴백
    _aa_conn = get_db()
    _aa_rows = _aa_conn.execute(
        "SELECT date, value, fetched_at AS entered_at FROM aa_fred WHERE value IS NOT NULL ORDER BY date DESC LIMIT 60"
    ).fetchall()
    _aa_auto = bool(_aa_rows)
    if not _aa_auto:
        _aa_rows = _aa_conn.execute(
            "SELECT date, value, entered_at FROM aa_manual ORDER BY date DESC LIMIT 60"
        ).fetchall()
    _aa_conn.close()
    _aa_records  = [{"date": r["date"], "value": r["value"]} for r in _aa_rows]
    _aa_current  = _aa_records[0] if _aa_records else None
    _aa_previous = _aa_records[1] if len(_aa_records) > 1 else None
    _aa_change = _aa_change_pct = None
    if _aa_current and _aa_previous and _aa_previous["value"]:
        _aa_change     = round(_aa_current["value"] - _aa_previous["value"], 4)
        _aa_change_pct = round((_aa_change / _aa_previous["value"]) * 100, 2)
    _aa_entered_at = _parse_fetched_at(_aa_rows[0]["entered_at"]) if _aa_rows else None
    aa = {
        "series_id":        "DCPN30" if _aa_auto else "AA_MANUAL",
        "source":           "fred" if _aa_auto else "manual",
        "indicator_name":   "AA 비금융 CP 금리 30일" + (" (FRED 자동)" if _aa_auto else " (수동)"),
        "description":      "AA-rated Nonfinancial Commercial Paper 30-Day Rate" + (" — FRED DCPN30" if _aa_auto else " (수동 입력)"),
        "color":            "#68d391",
        "current":          _aa_current,
        "previous":         _aa_previous,
        "change":           _aa_change,
        "change_pct":       _aa_change_pct,
        "alert":            None,
        "records":          list(reversed(_aa_records)),
        "total_count":      len(_aa_records),
        "observation_date": _aa_current["date"] if _aa_current else None,
        "last_fetched_at":  _aa_entered_at,
        "next_schedule":    "매일 자동 (FRED)" if _aa_auto else "수동 입력",
    }

    # ── A2/P2 - AA 스프레드 계산 (단위: bp) ─────────────────────
    spread_current_bp  = None
    spread_change_bp   = None
    spread_change_pct  = None
    spread_records     = []
    SPREAD_THRESHOLD   = 50  # bp

    cp_recs = cp.get("records", []) if cp else []
    aa_recs = aa.get("records", []) if aa else []

    if cp_recs and aa_recs:
        cp_dict = {r["date"]: r["value"] for r in cp_recs}
        aa_dict = {r["date"]: r["value"] for r in aa_recs}
        common  = sorted(set(cp_dict) & set(aa_dict), reverse=True)
        spread_records = [
            {"date": d, "value": round((cp_dict[d] - aa_dict[d]) * 100, 2)}
            for d in common
        ]
        if spread_records:
            spread_current_bp = spread_records[0]["value"]
            if len(spread_records) >= 2:
                prev_bp = spread_records[1]["value"]
                spread_change_bp  = round(spread_current_bp - prev_bp, 2)
                if prev_bp:
                    spread_change_pct = round((spread_change_bp / abs(prev_bp)) * 100, 2)

    return jsonify({
        # 기존 HY 필드 (하위 호환)
        "current": hy["current"],
        "previous": hy["previous"],
        "change": hy["change"],
        "change_pct": hy["change_pct"],
        "alert": hy["alert"],
        "records": hy["records"],
        "total_count": hy["total_count"],
        "observation_date": hy["observation_date"],
        "last_fetched_at": hy["last_fetched_at"],
        "next_schedule": hy["next_schedule"],
        "indicator_name": hy["indicator_name"],
        # A2/P2 CP
        "cp": cp,
        # AA CP (신규)
        "aa": aa,
        # A2/P2 - AA 스프레드 (신규)
        "spread": {
            "current_bp":   spread_current_bp,
            "change_bp":    spread_change_bp,
            "change_pct":   spread_change_pct,
            "records":      spread_records,
            "threshold_bp": SPREAD_THRESHOLD,
            "alert":        spread_current_bp is not None and spread_current_bp > SPREAD_THRESHOLD,
        },
        # Stage 1: Layer 2 신규 지표 최신값
        "single_b_oas":  _credit_latest("single_b_oas", "oas_bp"),
        "ig_oas":        _credit_latest("ig_oas", "oas_bp"),
        "lqd":           _credit_latest_lqd(),
        # Stage 2: HYG ETF
        "hyg":           _credit_latest_hyg(),
        # 공통
        "server_time_kst": now_kst_str(),
    })


def _credit_latest(table: str, val_col: str) -> dict | None:
    """OAS 테이블 최신 2개 레코드를 가져와 변화량 포함 dict 반환."""
    conn = get_db()
    rows = conn.execute(
        f"SELECT date, {val_col} AS value FROM {table} ORDER BY date DESC LIMIT 35"
    ).fetchall()
    conn.close()
    if not rows:
        return None
    latest = {"date": rows[0]["date"], "value": rows[0]["value"]}
    prev   = {"date": rows[1]["date"], "value": rows[1]["value"]} if len(rows) > 1 else None
    change = change_pct = None
    if prev and prev["value"]:
        change     = round(latest["value"] - prev["value"], 2)
        change_pct = round(change / prev["value"] * 100, 2)
    history = [{"date": r["date"], "value": r["value"]} for r in reversed(rows)]
    return {"latest": latest, "prev": prev, "change": change, "change_pct": change_pct, "history": history}


def _credit_latest_lqd() -> dict | None:
    """LQD 최신값 + 일간 변화율 포함 dict 반환."""
    conn = get_db()
    rows = conn.execute(
        "SELECT date, close_price, daily_change_pct FROM lqd_prices ORDER BY date DESC LIMIT 35"
    ).fetchall()
    conn.close()
    if not rows:
        return None
    latest = {"date": rows[0]["date"], "close": rows[0]["close_price"], "change_pct": rows[0]["daily_change_pct"]}
    history = [{"date": r["date"], "close": r["close_price"], "change_pct": r["daily_change_pct"]}
               for r in reversed(rows)]
    return {"latest": latest, "history": history}


def _credit_latest_hyg() -> dict | None:
    """HYG 최신값 + 일간 변화율 + 5일 변화율 포함 dict 반환."""
    conn = get_db()
    rows = conn.execute(
        "SELECT date, close_price, daily_change_pct FROM hyg_prices ORDER BY date DESC LIMIT 35"
    ).fetchall()
    conn.close()
    if not rows:
        return None
    latest = {"date": rows[0]["date"], "close": rows[0]["close_price"], "change_pct": rows[0]["daily_change_pct"]}
    chg_5day = None
    if len(rows) >= 6:
        c0 = rows[0]["close_price"]
        c5 = rows[5]["close_price"]
        if c5 and c5 > 0:
            chg_5day = round((c0 / c5 - 1) * 100, 4)
    history = [{"date": r["date"], "close": r["close_price"], "change_pct": r["daily_change_pct"]}
               for r in reversed(rows)]
    return {"latest": latest, "change_5day": chg_5day, "history": history}


@app.route("/signal-desk")
def signal_desk_data():
    """Signal Desk: 최신 TMRS 점수 + 이력 + prev/week snapshot 반환."""
    conn = get_db()
    latest = conn.execute(
        "SELECT * FROM tmrs_scores ORDER BY calculated_at DESC LIMIT 1"
    ).fetchone()
    history = conn.execute(
        "SELECT calculated_at, total_score, total_tier FROM tmrs_scores ORDER BY calculated_at DESC LIMIT 30"
    ).fetchall()
    # prev/week snapshot 추출 — tmrs_scores 이력에서 날짜 기준 탐색
    recent_snaps = conn.execute(
        "SELECT calculated_at, snapshot FROM tmrs_scores ORDER BY calculated_at DESC LIMIT 60"
    ).fetchall()
    conn.close()

    prev_snapshot: dict = {}
    week_snapshot: dict = {}
    if latest and recent_snaps:
        latest_date = latest["calculated_at"][:10]
        # prev: 가장 최근의 다른 날 snapshot
        for row in recent_snaps[1:]:
            if row["calculated_at"][:10] != latest_date:
                prev_snapshot = json.loads(row["snapshot"] or "{}")
                break
        # week: 7일 전 날짜에 가장 가까운 snapshot
        try:
            target = (datetime.strptime(latest_date, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
            best, best_diff = {}, None
            for row in recent_snaps:
                d = abs((datetime.strptime(row["calculated_at"][:10], "%Y-%m-%d")
                         - datetime.strptime(target, "%Y-%m-%d")).days)
                if best_diff is None or d < best_diff:
                    best_diff, best = d, json.loads(row["snapshot"] or "{}")
            week_snapshot = best
        except Exception:
            pass

    if latest:
        tiers    = json.loads(latest["indicator_tiers"] or "{}")
        snapshot = json.loads(latest["snapshot"] or "{}")
        raw_total = latest["total_score"] or 0.0
        coverage  = _coverage_from_snapshot(snapshot)
        lds           = calculate_composite_lds(snapshot)
        val_composite = calculate_valuation_composite(snapshot)
        l1_score_val  = latest["l1_score"] or 0.0
        frag = (json.loads(latest["frag_json"]) if "frag_json" in latest.keys() and latest["frag_json"] else None)
        # Regime Map: X = L1(배관 긴장), Y = Fragility F (없으면 기존 밸류 합성으로 폴백)
        y_val = frag["value"] if frag and frag.get("value") is not None else val_composite["composite"]
        x_val = l1_score_val / 45
        regime = {
            "l1_norm":       round(x_val, 3),
            "y":             y_val,
            "y_source":      "fragility" if frag and frag.get("value") is not None else "valuation",
            "val_composite": val_composite["composite"],
            "quadrant": (
                "fracture"         if x_val > 0.5 and y_val > 0.5 else   # 균열
                "quiet_fragile"    if x_val <= 0.5 and y_val > 0.5 else  # 🦃 조용한 취약
                "calm"             if x_val <= 0.5 and y_val <= 0.5 else # 평온
                "transient_stress"                                       # 일시적 긴장
            ),
            "individual": val_composite["individual"],
        }
        result = {
            "total_score":    raw_total,
            "total_tier":     latest["total_tier"],
            "l1_score":       latest["l1_score"],
            "l2_score":       latest["l2_score"],
            "l3_score":       latest["l3_score"],
            "div_score":      latest["div_score"],
            "inverse_turkey": bool(latest["inverse_turkey"]),
            "it": (json.loads(latest["it_json"]) if "it_json" in latest.keys() and latest["it_json"] else None),
            "fragility": frag,
            "interpretation": latest["interpretation"],
            "calculated_at":  latest["calculated_at"],
            "trigger":        latest["trigger"],
            "indicator_tiers":   tiers,
            "snapshot":          snapshot,
            "prev_snapshot":     prev_snapshot,
            "week_snapshot":     week_snapshot,
            "tier_meta":         _TIER_META,
            "interpretations":   INDICATOR_INTERPRETATIONS,
            "thresholds":        {**INDICATOR_THRESHOLDS, **{k: _FRAG_TH_ROW for k in _frag_keys()}},
            "layer_weights":     {str(k): v for k, v in LAYER_WEIGHTS.items()},
            "tmrs_spec":         TMRS_SPEC,
            "fetch_diag":        FETCH_DIAG,
            "score_version":     latest["score_version"] if "score_version" in latest.keys() else None,
            "coverage":          coverage,
            "hold_layers":       [int(k) for k in ("1", "2", "3") if (coverage.get(k) or {}).get("cap_defined")
                                  and coverage[k]["cap_valid"] / coverage[k]["cap_defined"] < COVERAGE_MIN],
            "coverage_min":      COVERAGE_MIN,
            "lds":               lds,
            "valuation":         val_composite,
            "regime":            regime,
            "history":           [dict(r) for r in history],
        }
    else:
        result = {"total_score": None, "calculated_at": None, "history": []}

    return jsonify(result)


@app.route("/indicator/<key>/timeseries")
def indicator_timeseries(key: str):
    """단일 지표의 30일 시계열 반환 — tmrs_scores.snapshot JSON 이력에서 추출."""
    days = request.args.get("days", 30, type=int)
    days = max(7, min(90, days))

    conn = get_db()
    rows = conn.execute(
        "SELECT calculated_at, snapshot FROM tmrs_scores ORDER BY calculated_at DESC LIMIT ?",
        (days * 4,),   # 하루 여러 번 계산 가능하므로 버퍼
    ).fetchall()
    conn.close()

    # 날짜별 중복 제거 (가장 최신 1건 유지)
    seen: dict = {}
    for row in rows:
        date = row["calculated_at"][:10]
        if date not in seen:
            snap = json.loads(row["snapshot"] or "{}")
            if key in snap:
                seen[date] = {
                    "date":  date,
                    "ts":    row["calculated_at"],
                    "value": snap[key].get("value"),
                    "tier":  snap[key].get("tier"),
                }

    result = sorted(seen.values(), key=lambda r: r["date"])[-days:]
    return jsonify(result)


@app.route("/signal-desk/recalculate", methods=["POST"])
def signal_desk_recalculate():
    """Signal Desk: 수동 TMRS 즉시 재계산."""
    if not current_user.is_authenticated:
        return jsonify({"error": "로그인이 필요합니다."}), 401
    try:
        result = _compute_tmrs(trigger="manual")
        return jsonify({"ok": True, "total_score": result["total_score"],
                        "total_tier": result["total_tier"],
                        "calculated_at": result["calculated_at"]})
    except Exception as e:
        log.error(f"[TMRS] 수동 재계산 오류: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/aa-input", methods=["POST"])
def aa_input():
    """AA 비금융 CP 금리 30일 수동 입력 엔드포인트."""
    if not current_user.is_authenticated:
        return jsonify({"error": "로그인이 필요합니다."}), 401
    body = request.get_json(silent=True) or {}
    date_str  = body.get("date", "").strip()
    value_str = str(body.get("value", "")).strip()
    note      = body.get("note", "").strip()
    if not date_str or not value_str:
        return jsonify({"error": "date와 value 필드가 필요합니다."}), 400
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "날짜 형식이 잘못됐습니다 (YYYY-MM-DD)."}), 400
    try:
        value = float(value_str)
    except ValueError:
        return jsonify({"error": "value는 숫자여야 합니다."}), 400
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO aa_manual (date, value, note, entered_at) VALUES (?, ?, ?, ?)",
        (date_str, value, note or None, now_kst_str()),
    )
    conn.commit()
    conn.close()
    log.info(f"[AA 수동] {date_str} = {value} (입력자: {getattr(current_user, 'email', 'unknown')})")
    return jsonify({"ok": True, "date": date_str, "value": value})


@app.route("/records")
def get_records():
    meta = INDICATORS["BAMLH0A0HYM2"]
    conn = get_db()
    rows = conn.execute(
        f"SELECT date, value, fetched_at FROM {meta['table']} ORDER BY date DESC LIMIT 30"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/history")
def get_history():
    """두 지표 모두의 누적 데이터(최신 순)를 반환합니다."""
    conn = get_db()
    result = {}
    for series_id, meta in INDICATORS.items():
        rows = conn.execute(
            f"SELECT date, value FROM {meta['table']} ORDER BY date DESC"
        ).fetchall()
        records = [{"date": r["date"], "value": r["value"]} for r in rows]
        # day-over-day change 계산 (최신 순이므로 i+1이 전일)
        enriched = []
        for i, rec in enumerate(records):
            prev = records[i + 1] if i + 1 < len(records) else None
            change = round(rec["value"] - prev["value"], 4) if prev else None
            change_pct = round((change / prev["value"]) * 100, 2) if prev and prev["value"] else None
            enriched.append({
                "date": rec["date"],
                "value": rec["value"],
                "change": change,
                "change_pct": change_pct,
            })
        result[series_id] = {
            "indicator_name": meta["name"],
            "description": meta.get("description", ""),
            "color": meta.get("color", "#4299e1"),
            "records": enriched,
            "total_count": len(enriched),
        }
    conn.close()
    return jsonify(result)


@app.route("/nyfed")
def get_nyfed():
    """NY Fed 최신 데이터 (EFFR, SOFR, RRP + Spread)를 반환합니다."""
    conn = get_db()
    fetched_at = now_kst_str()

    def _latest_rate(table: str):
        row = conn.execute(
            f"SELECT date, rate, volume_billions FROM {table} ORDER BY date DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def _latest_rrp():
        row = conn.execute(
            "SELECT date, total_amt_billions FROM nyfed_rrp ORDER BY date DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    effr = _latest_rate("nyfed_effr")
    sofr = _latest_rate("nyfed_sofr")
    rrp  = _latest_rrp()

    # ── 공통 날짜 기반 스프레드 계산 ─────────────────────────────
    # EFFR과 SOFR은 발표 시점이 달라 최신일이 다를 수 있으므로
    # 반드시 두 지표가 모두 존재하는 가장 최근 날짜를 찾아 계산합니다.
    spread      = None
    spread_date = None

    effr_dates = {r["date"] for r in conn.execute("SELECT DISTINCT date FROM nyfed_effr").fetchall()}
    sofr_dates = {r["date"] for r in conn.execute("SELECT DISTINCT date FROM nyfed_sofr").fetchall()}
    common_dates = sorted(effr_dates & sofr_dates, reverse=True)

    if common_dates:
        cdate = common_dates[0]
        er = conn.execute("SELECT rate FROM nyfed_effr WHERE date=?", (cdate,)).fetchone()
        sr = conn.execute("SELECT rate FROM nyfed_sofr WHERE date=?", (cdate,)).fetchone()
        if er and sr and er["rate"] is not None and sr["rate"] is not None:
            spread      = round(sr["rate"] - er["rate"], 4)   # SOFR - EFFR
            spread_date = cdate

    # SOFR 90일 평균 — SOFR Term Premium 계산용
    sofr_90_row = conn.execute("SELECT date, value FROM sofr_90d ORDER BY date DESC LIMIT 1").fetchone()
    sofr_90d = None
    if sofr_90_row:
        sofr_90d = {"date": sofr_90_row["date"], "rate": sofr_90_row["value"]}

    # SOFR 텀 프리미엄 (SOFR90DAYAVG − SOFR 익일물, bp)
    term_spread      = None
    term_spread_date = None
    if sofr_90d and sofr and sofr.get("rate") is not None:
        term_spread      = round((sofr_90d["rate"] - sofr["rate"]) * 100, 2)
        term_spread_date = sofr_90d["date"]

    conn.close()

    return jsonify({
        "effr": effr,
        "sofr": sofr,
        "rrp": rrp,
        "spread": spread,
        "spread_date": spread_date,
        "sofr_90d": sofr_90d,
        "term_spread": term_spread,
        "term_spread_date": term_spread_date,
        "server_time_kst": fetched_at,
    })


@app.route("/nyfed/history")
def get_nyfed_history():
    """EFFR/SOFR 90일 시계열 데이터를 반환합니다. (차트용)"""
    conn = get_db()
    effr_rows = conn.execute(
        "SELECT date, rate, volume_billions, target_low, target_high "
        "FROM nyfed_effr ORDER BY date ASC"
    ).fetchall()
    sofr_rows = conn.execute(
        "SELECT date, rate, volume_billions FROM nyfed_sofr ORDER BY date ASC"
    ).fetchall()
    conn.close()

    effr_data = [
        {
            "date": r["date"],
            "rate": r["rate"],
            "volume": r["volume_billions"],
            "target_low": r["target_low"],
            "target_high": r["target_high"],
        }
        for r in effr_rows
    ]
    sofr_data = [
        {"date": r["date"], "rate": r["rate"], "volume": r["volume_billions"]}
        for r in sofr_rows
    ]
    return jsonify({"effr": effr_data, "sofr": sofr_data})


@app.route("/fedop")
def get_fedop():
    """Fed Operation 최신 요약 (SOMA 주간 변화, AMBS, SecLending, TSY)을 반환합니다."""
    conn = get_db()

    # ── SOMA: 최신 2주 데이터로 주간 변화 계산 ──────────────────
    soma_rows = conn.execute(
        "SELECT asof_date, total_bil, mbs_bil FROM fedop_soma ORDER BY asof_date DESC LIMIT 2"
    ).fetchall()
    soma_latest  = dict(soma_rows[0]) if len(soma_rows) > 0 else None
    soma_prev    = dict(soma_rows[1]) if len(soma_rows) > 1 else None
    soma_change  = None
    if soma_latest and soma_prev:
        soma_change = round(soma_latest["total_bil"] - soma_prev["total_bil"], 4)

    # ── AMBS: 가장 최신 날짜 오퍼레이션 ─────────────────────────
    ambs_row = conn.execute(
        "SELECT op_date, direction, "
        "SUM(accepted_bil) as total_bil, SUM(submitted_bil) as total_submitted, "
        "GROUP_CONCAT(op_type, ' / ') as types "
        "FROM fedop_ambs GROUP BY op_date ORDER BY op_date DESC LIMIT 1"
    ).fetchone()
    ambs = None
    if ambs_row:
        ambs = dict(ambs_row)
        if ambs.get("total_submitted") and ambs["total_submitted"] > 0:
            ambs["accept_ratio"] = round(ambs["total_bil"] / ambs["total_submitted"] * 100, 1)
        else:
            ambs["accept_ratio"] = None

    # ── SecLending: 가장 최신 ────────────────────────────────────
    seclend_row = conn.execute(
        "SELECT op_date, SUM(par_accepted_bil) as total_bil, SUM(submitted_bil) as total_submitted "
        "FROM fedop_seclending GROUP BY op_date ORDER BY op_date DESC LIMIT 1"
    ).fetchone()
    seclending = None
    if seclend_row:
        seclending = dict(seclend_row)
        if seclending.get("total_submitted") and seclending["total_submitted"] > 0:
            seclending["accept_ratio"] = round(seclending["total_bil"] / seclending["total_submitted"] * 100, 1)
        else:
            seclending["accept_ratio"] = None

    # ── TSY Outright: 가장 최신 날짜 ────────────────────────────
    tsy_row = conn.execute(
        "SELECT op_date, direction, "
        "SUM(accepted_bil) as total_bil, SUM(submitted_bil) as total_submitted, "
        "GROUP_CONCAT(op_type, ' / ') as types "
        "FROM fedop_tsy GROUP BY op_date ORDER BY op_date DESC LIMIT 1"
    ).fetchone()
    tsy = None
    if tsy_row:
        tsy = dict(tsy_row)
        if tsy.get("total_submitted") and tsy["total_submitted"] > 0:
            tsy["accept_ratio"] = round(tsy["total_bil"] / tsy["total_submitted"] * 100, 1)
        else:
            tsy["accept_ratio"] = None

    # ── RRP (역레포): nyfed_rrp 테이블 활용 (최신 2건으로 전일 대비 변화) ──
    rrp_rows = conn.execute(
        "SELECT date AS op_date, total_amt_billions AS total_accepted_bil "
        "FROM nyfed_rrp ORDER BY date DESC LIMIT 2"
    ).fetchall()
    if rrp_rows:
        rrp_latest = dict(rrp_rows[0])
        rrp_prev   = dict(rrp_rows[1]) if len(rrp_rows) > 1 else None
        rrp_change = None
        if rrp_prev and rrp_latest["total_accepted_bil"] is not None and rrp_prev["total_accepted_bil"] is not None:
            rrp_change = round(rrp_latest["total_accepted_bil"] - rrp_prev["total_accepted_bil"], 4)
        rrp_data = {
            "op_date":             rrp_latest["op_date"],
            "total_accepted_bil":  rrp_latest["total_accepted_bil"],
            "total_submitted_bil": None,
            "accept_ratio":        None,
            "change_bil":          rrp_change,
            "prev_date":           rrp_prev["op_date"] if rrp_prev else None,
        }
    else:
        rrp_data = None

    # ── RP (레포): fedop_rp 테이블 (최근 RP 오퍼레이션 없으면 null) ──
    rp_rows = conn.execute(
        "SELECT op_date, total_accepted_bil, total_submitted_bil "
        "FROM fedop_rp ORDER BY op_date DESC LIMIT 2"
    ).fetchall()
    if rp_rows:
        rp_latest = dict(rp_rows[0])
        rp_prev   = dict(rp_rows[1]) if len(rp_rows) > 1 else None
        rp_change = None
        if rp_prev and rp_latest["total_accepted_bil"] is not None and rp_prev["total_accepted_bil"] is not None:
            rp_change = round(rp_latest["total_accepted_bil"] - rp_prev["total_accepted_bil"], 4)
        rp_ratio = None
        if rp_latest.get("total_submitted_bil") and rp_latest["total_submitted_bil"] > 0:
            rp_ratio = round(rp_latest["total_accepted_bil"] / rp_latest["total_submitted_bil"] * 100, 1)
        rp_data = {
            "op_date":             rp_latest["op_date"],
            "total_accepted_bil":  rp_latest["total_accepted_bil"],
            "total_submitted_bil": rp_latest.get("total_submitted_bil"),
            "accept_ratio":        rp_ratio,
            "change_bil":          rp_change,
            "prev_date":           rp_prev["op_date"] if rp_prev else None,
        }
    else:
        rp_data = None

    # ── Discount Window (FRED WLCFLPCL) ─────────────────────────
    dw_rows = conn.execute(
        "SELECT date, value FROM discount_window ORDER BY date DESC LIMIT 2"
    ).fetchall()
    dw_data = None
    if dw_rows:
        dw_latest = dict(dw_rows[0])
        dw_prev   = dict(dw_rows[1]) if len(dw_rows) > 1 else None
        dw_chg    = None
        if dw_prev and dw_latest["value"] is not None and dw_prev["value"] is not None:
            dw_chg = round(dw_latest["value"] - dw_prev["value"], 0)
        dw_data = {
            "date":        dw_latest["date"],
            "value_mil":   dw_latest["value"],
            "prev_date":   dw_prev["date"]  if dw_prev else None,
            "change_mil":  dw_chg,
        }

    # ── TGA (FRED WTREGEN) ───────────────────────────────────────
    tga_rows = conn.execute(
        "SELECT date, value FROM tga_balance ORDER BY date DESC LIMIT 2"
    ).fetchall()
    tga_data = None
    if tga_rows:
        tga_latest = dict(tga_rows[0])
        tga_prev   = dict(tga_rows[1]) if len(tga_rows) > 1 else None
        tga_chg    = None
        if tga_prev and tga_latest["value"] is not None and tga_prev["value"] is not None:
            tga_chg = round(tga_latest["value"] - tga_prev["value"], 0)
        tga_data = {
            "date":       tga_latest["date"],
            "value_mil":  tga_latest["value"],
            "prev_date":  tga_prev["date"]  if tga_prev else None,
            "change_mil": tga_chg,
        }

    # ── Reserve Balances (FRED WRESBAL) ─────────────────────────
    res_rows = conn.execute(
        "SELECT date, value FROM reserve_balances ORDER BY date DESC LIMIT 2"
    ).fetchall()
    reserve_data = None
    if res_rows:
        res_latest = dict(res_rows[0])
        res_prev   = dict(res_rows[1]) if len(res_rows) > 1 else None
        res_chg    = None
        if res_prev and res_latest["value"] is not None and res_prev["value"] is not None:
            res_chg = round(res_latest["value"] - res_prev["value"], 0)
        reserve_data = {
            "date":       res_latest["date"],
            "value_mil":  res_latest["value"],
            "prev_date":  res_prev["date"]  if res_prev else None,
            "change_mil": res_chg,
        }

    conn.close()
    return jsonify({
        "soma": {
            "latest_date": soma_latest["asof_date"] if soma_latest else None,
            "total_bil":   soma_latest["total_bil"]  if soma_latest else None,
            "prev_date":   soma_prev["asof_date"]    if soma_prev else None,
            "change_bil":  soma_change,
        } if soma_latest else None,
        "ambs":             ambs,
        "seclending":       seclending,
        "tsy":              tsy,
        "rrp":              rrp_data,
        "rp":               rp_data,
        "discount_window":  dw_data,
        "tga":              tga_data,
        "reserve_balances": reserve_data,
    })


@app.route("/volatility")
def get_volatility():
    """Volatility 탭 — MOVE Index + HY OAS 최신값 + 30일 스파크라인 데이터."""
    conn = get_db()

    def _vol_payload(table: str, date_col: str = "date", val_col: str = "value", n: int = 35):
        rows = conn.execute(
            f"SELECT {date_col} AS d, {val_col} AS v "
            f"FROM {table} ORDER BY {date_col} DESC LIMIT {n}"
        ).fetchall()
        if not rows:
            return None
        latest   = {"date": rows[0]["d"], "value": rows[0]["v"]}
        prev     = {"date": rows[1]["d"], "value": rows[1]["v"]} if len(rows) > 1 else None
        change     = None
        change_pct = None
        if prev and latest["value"] is not None and prev["value"] is not None:
            change     = round(latest["value"] - prev["value"], 4)
            change_pct = round(change / prev["value"] * 100, 2) if prev["value"] else None
        history = [{"date": r["d"], "value": r["v"]} for r in reversed(rows)]
        return {
            "latest":     latest,
            "prev":       prev,
            "change":     change,
            "change_pct": change_pct,
            "history":    history,
        }

    move_data  = _vol_payload("move_index")
    hy_data    = _vol_payload("hy_index")
    skew_data  = _vol_payload("skew_index")

    # MOVE/VIX 비율 — 같은 날짜끼리 (감사 B1: 예전엔 MOVE 12-24 ÷ VIX 최신일로 날짜가 어긋났음)
    move_vix_ratio = None
    _mv = move_vix_same_day(conn)
    if _mv:
        ratio_val  = round(_mv[0]["ratio"], 3)
        ratio_prev = round(_mv[1]["ratio"], 3) if len(_mv) > 1 else None
        move_vix_ratio = {
            "value":      ratio_val,
            "prev_value": ratio_prev,
            "change":     round(ratio_val - ratio_prev, 3) if ratio_prev is not None else None,
            "date":       _mv[0]["date"],
            "move":       _mv[0]["move"],
            "vix":        _mv[0]["vix"],
        }

    conn.close()
    return jsonify({
        "move":           move_data,
        "hy_oas":         hy_data,
        "skew":           skew_data,
        "move_vix_ratio": move_vix_ratio,
    })


@app.route("/fedop/history")
def get_fedop_history():
    """Fed Operation 차트용 이력 데이터를 반환합니다."""
    conn = get_db()

    # ── SOMA: 최근 16주 주간 변화 계산 ──────────────────────────
    soma_rows = conn.execute(
        "SELECT asof_date, total_bil FROM fedop_soma ORDER BY asof_date DESC LIMIT 16"
    ).fetchall()
    soma_weekly = []
    soma_sorted = sorted(soma_rows, key=lambda r: r["asof_date"])
    for i in range(1, len(soma_sorted)):
        curr = soma_sorted[i]
        prev = soma_sorted[i - 1]
        change = round(curr["total_bil"] - prev["total_bil"], 4)
        soma_weekly.append({
            "date":       curr["asof_date"],
            "total_bil":  curr["total_bil"],
            "change_bil": change,
        })

    # ── Daily Ops: AMBS + SecLending + TSY 날짜 병합 (낙찰비율 포함) ──
    ambs_rows = conn.execute(
        "SELECT op_date, SUM(accepted_bil) as ambs_bil, SUM(submitted_bil) as ambs_sub "
        "FROM fedop_ambs GROUP BY op_date ORDER BY op_date DESC LIMIT 30"
    ).fetchall()
    seclend_rows = conn.execute(
        "SELECT op_date, SUM(par_accepted_bil) as seclend_bil, SUM(submitted_bil) as seclend_sub "
        "FROM fedop_seclending GROUP BY op_date ORDER BY op_date DESC LIMIT 30"
    ).fetchall()
    tsy_rows = conn.execute(
        "SELECT op_date, SUM(accepted_bil) as tsy_bil, SUM(submitted_bil) as tsy_sub "
        "FROM fedop_tsy GROUP BY op_date ORDER BY op_date DESC LIMIT 30"
    ).fetchall()

    # ── Discount Window 이력 (최근 52주) ────────────────────────
    dw_hist_rows = conn.execute(
        "SELECT date, value FROM discount_window ORDER BY date DESC LIMIT 52"
    ).fetchall()
    dw_history = [{"date": r["date"], "value": r["value"]} for r in reversed(dw_hist_rows)]

    # ── TGA 이력 (최근 52주) ────────────────────────────────────
    tga_hist_rows = conn.execute(
        "SELECT date, value FROM tga_balance ORDER BY date DESC LIMIT 52"
    ).fetchall()
    tga_history = [{"date": r["date"], "value": r["value"]} for r in reversed(tga_hist_rows)]

    conn.close()

    def _ratio(accepted, submitted):
        try:
            if submitted and float(submitted) > 0:
                return round(float(accepted) / float(submitted) * 100, 1)
        except Exception:
            pass
        return None

    ambs_map    = {r["op_date"]: {"bil": r["ambs_bil"],    "ratio": _ratio(r["ambs_bil"],    r["ambs_sub"])}    for r in ambs_rows}
    seclend_map = {r["op_date"]: {"bil": r["seclend_bil"], "ratio": _ratio(r["seclend_bil"], r["seclend_sub"])} for r in seclend_rows}
    tsy_map     = {r["op_date"]: {"bil": r["tsy_bil"],     "ratio": _ratio(r["tsy_bil"],     r["tsy_sub"])}     for r in tsy_rows}

    all_dates = sorted(
        set(ambs_map) | set(seclend_map) | set(tsy_map), reverse=True
    )[:30]

    daily_ops = []
    for d in sorted(all_dates):
        a = ambs_map.get(d, {})
        s = seclend_map.get(d, {})
        t = tsy_map.get(d, {})
        daily_ops.append({
            "date":         d,
            "ambs_bil":     a.get("bil", 0) or 0,
            "ambs_ratio":   a.get("ratio"),
            "seclend_bil":  s.get("bil", 0) or 0,
            "seclend_ratio": s.get("ratio"),
            "tsy_bil":      t.get("bil", 0) or 0,
            "tsy_ratio":    t.get("ratio"),
        })

    return jsonify({
        "soma_weekly":     soma_weekly,
        "daily_ops":       daily_ops,
        "discount_window": dw_history,
        "tga":             tga_history,
    })


# ── JPY Swap 갱신 ─────────────────────────────────────────────

JPY_RETRY_MINUTES = 10   # 차단 시 재시도 간격(분)
_jpy_retry_job_id = "refresh_jpy_retry"


def _set_jpy_status(conn, status: str, message: str = "") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO jpy_swap_status (id, status, message, updated_at) VALUES (1, ?, ?, ?)",
        (status, message, now_kst_str()),
    )
    conn.commit()


def _save_jpy_data(forward_data: dict, spot_rate: float | None) -> int:
    """스크래핑 결과를 jpy_swap_data 테이블에 저장합니다."""
    conn = get_db()
    now = now_kst_str()
    count = 0
    for period, vals in forward_data.items():
        conn.execute(
            "INSERT INTO jpy_swap_data (period, bid, change_val, spot_rate, fetched_at) VALUES (?, ?, ?, ?, ?)",
            (period, vals.get("bid"), vals.get("change"), spot_rate, now),
        )
        count += 1
    conn.commit()
    conn.close()
    return count


def _jpy_annualized(bid: float | None, spot: float | None, days: int) -> float | None:
    """연율화 비용(%) = (bid / 100 / spot) × (360 / days) × 100"""
    if bid is None or spot is None or spot == 0:
        return None
    try:
        return round((bid / 100 / spot) * (360 / days) * 100, 4)
    except Exception:
        return None


def save_jpy_daily_snapshot() -> int:
    """매일 KST 08:00 에 JPY swap 5개 만기의 일별 snapshot 저장.

    Stage 2.0 인프라 구축 — Stage 2.4 에서 30일 누적 후 percentile 임계 확정.

    동작:
      1. 각 만기(1M/3M/3Y/7Y/10Y)별로 오늘 fetch 된 가장 최근 값 조회
         (오늘 데이터 없으면 DB 내 가장 최신 값으로 대체 + 경고)
      2. _jpy_annualized() 로 implied_yield_pct 계산
      3. jpy_swap_daily 에 INSERT OR REPLACE (같은 날 재실행 시 갱신)

    GPT 가이드 핵심: 분석 시 bid 의 절대값 변화 기준 사용
      - abs(bid) 감소 = 0 에 가까워짐 = carry 약화 (stress 신호)
      - abs(bid) 증가 = carry 강화 (normal)
    Stage 2.4 에서 scripts/analyze_jpy_distribution.py 로 분포 분석.
    """
    today_kst = datetime.now(tz=KST).strftime("%Y-%m-%d")
    now_iso   = datetime.now(tz=KST).isoformat()

    conn = get_db()
    saved_count    = 0
    missing_periods: list[str] = []

    for period, days in JPY_PERIOD_DAYS.items():
        # 오늘 KST 날짜 기준 최신 fetch 먼저 시도
        row = conn.execute(
            """SELECT bid, spot_rate FROM jpy_swap_data
               WHERE period = ? AND date(fetched_at) = ?
               ORDER BY fetched_at DESC LIMIT 1""",
            (period, today_kst),
        ).fetchone()

        if row is None:
            # 오늘 fetch 없으면 DB 내 가장 최신 값으로 fallback
            row = conn.execute(
                """SELECT bid, spot_rate FROM jpy_swap_data
                   WHERE period = ?
                   ORDER BY fetched_at DESC LIMIT 1""",
                (period,),
            ).fetchone()
            if row is None:
                missing_periods.append(period)
                continue
            log.debug(f"[JPY Daily] {period}: 오늘 fetch 없음 — 최신 값으로 대체")

        bid       = row["bid"]
        spot_rate = row["spot_rate"]
        implied   = _jpy_annualized(bid, spot_rate, days)

        conn.execute(
            """INSERT OR REPLACE INTO jpy_swap_daily
               (date, period, bid, spot_rate, implied_yield_pct, snapshot_time)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (today_kst, period, bid, spot_rate, implied, now_iso),
        )
        saved_count += 1

    conn.commit()
    conn.close()

    if missing_periods:
        log.warning(
            f"[JPY Daily] {today_kst} snapshot: {saved_count}/5 저장, "
            f"누락 만기: {missing_periods} (jpy_swap_data 미수집)"
        )
    else:
        log.info(f"[JPY Daily] {today_kst} snapshot 저장 완료 ({saved_count}/5 만기)")

    return saved_count


def refresh_jpy() -> None:
    """
    JPY 포워드 레이트 스크래핑 후 DB 저장.
    실패 시 10분 후 재시도 잡을 등록합니다.
    갱신 후 연율화 비용 변동 알람을 체크합니다.
    """
    _JPY_PERIOD_DAYS = {"1M": 30, "3M": 90, "3Y": 1095, "7Y": 2555, "10Y": 3650}

    log.info("[JPY] 갱신 시작")
    conn = get_db()
    try:
        result = jpy_scraper.scrape_jpy_forward()
        forward_data = result.get("forward") if result else None
        spot_rate    = result.get("spot_rate") if result else None
        if forward_data and len(forward_data) >= 3:
            spot_msg = f" / Spot={spot_rate}" if spot_rate else " / Spot 수신 실패"
            _set_jpy_status(conn, "ok", f"{len(forward_data)}개 기간 수신{spot_msg}")
            conn.close()
            saved = _save_jpy_data(forward_data, spot_rate)
            log.info(f"[JPY] 저장 완료: {saved}건 ({list(forward_data.keys())}) spot={spot_rate}")
            telegram_alerts.record_success("jpy")

            # ── 알람 체크: 각 만기별 연율화 비용 비교 ────────────
            if spot_rate:
                try:
                    conn2 = get_db()
                    for period, days in _JPY_PERIOD_DAYS.items():
                        rows = conn2.execute(
                            "SELECT bid, spot_rate FROM jpy_swap_data "
                            "WHERE period=? ORDER BY fetched_at DESC LIMIT 2",
                            (period,),
                        ).fetchall()
                        if len(rows) >= 2:
                            cur_yield = _jpy_annualized(
                                rows[0]["bid"],
                                rows[0]["spot_rate"] or spot_rate,
                                days,
                            )
                            prev_yield = _jpy_annualized(
                                rows[1]["bid"],
                                rows[1]["spot_rate"] or spot_rate,
                                days,
                            )
                            key = f"jpy_{period.lower()}"
                            telegram_alerts.check_and_alert(key, cur_yield, prev_yield)
                    conn2.close()
                except Exception as exc:
                    log.error(f"[JPY] 알람 체크 오류: {exc}")

            # 재시도 잡이 존재하면 제거
            if _scheduler is not None:
                try:
                    _scheduler.remove_job(_jpy_retry_job_id)
                    log.info("[JPY] 재시도 잡 제거")
                except Exception:
                    pass
        else:
            msg = "데이터 수신 실패 — 차단 또는 구조 변경"
            log.warning(f"[JPY] {msg}")
            _set_jpy_status(conn, "retry", msg)
            conn.close()
            telegram_alerts.record_error("jpy", msg)
            # 10분 후 재시도 잡 등록
            if _scheduler is not None:
                from datetime import datetime as _dt
                run_at = _dt.now(tz=KST) + timedelta(minutes=JPY_RETRY_MINUTES)
                try:
                    _scheduler.remove_job(_jpy_retry_job_id)
                except Exception:
                    pass
                _scheduler.add_job(
                    refresh_jpy,
                    trigger="date",
                    run_date=run_at,
                    id=_jpy_retry_job_id,
                    replace_existing=True,
                )
                log.info(f"[JPY] {JPY_RETRY_MINUTES}분 후 재시도 잡 등록")
    except Exception as exc:
        conn.close()
        log.error(f"[JPY] refresh_jpy 예외: {exc}")
        telegram_alerts.record_error("jpy", str(exc))


@app.route("/jpy")
def get_jpy():
    """JPY 포워드 레이트 최신 카드 데이터 + 상태 + 연율화 비용 반환."""
    conn = get_db()
    PERIODS = ["1M", "3M", "3Y", "7Y", "10Y"]
    PERIOD_DAYS = {"1M": 30, "3M": 90, "3Y": 1095, "7Y": 2555, "10Y": 3650}

    def _annualized_yield(bid: float | None, spot: float | None, days: int) -> float | None:
        """연율화 비용(%) = (포워드포인트 / 100 / Spot) × (360 / Days) × 100"""
        if bid is None or spot is None or spot == 0:
            return None
        try:
            return round((bid / 100 / spot) * (360 / days) * 100, 2)
        except Exception:
            return None

    # 각 기간의 최신 데이터
    result = {}
    for p in PERIODS:
        row = conn.execute(
            "SELECT bid, change_val, spot_rate, fetched_at FROM jpy_swap_data "
            "WHERE period = ? ORDER BY fetched_at DESC LIMIT 1",
            (p,),
        ).fetchone()
        if row:
            d = dict(row)
            d["annualized_yield"] = _annualized_yield(d["bid"], d["spot_rate"], PERIOD_DAYS[p])
            result[p] = d
        else:
            result[p] = None

    # 현재 상태
    status_row = conn.execute(
        "SELECT status, message, updated_at FROM jpy_swap_status WHERE id = 1"
    ).fetchone()
    conn.close()

    # spot_rate: 가장 최근에 수집된 값 사용
    spot_rate = None
    for p in PERIODS:
        if result[p] and result[p].get("spot_rate"):
            spot_rate = result[p]["spot_rate"]
            break

    # Japan 30Y JGB — 포트폴리오 캐시에서 추출
    japan30y = None
    with _portfolio_lock:
        cached = _portfolio_cache.get("data")
    if cached:
        for r in cached.get("rows", []):
            if r.get("symbol") == "Japan 30Y JGB":
                japan30y = {
                    "last":     r.get("last"),
                    "chg":      r.get("chg"),
                    "chg_pct":  r.get("chg_pct"),
                    "status":   r.get("status"),
                    "updated_at": r.get("updated_at"),
                }
                break

    return jsonify({
        "data":       result,
        "spot_rate":  spot_rate,
        "status":     dict(status_row) if status_row else {"status": "init", "message": "", "updated_at": ""},
        "japan30y":   japan30y,
    })


@app.route("/jpy/history")
def get_jpy_history():
    """JPY 1M & 3M 최근 24시간 Bid 이력 반환 (선 그래프용)."""
    conn = get_db()
    cutoff = (datetime.now(tz=KST) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S KST")

    history = {}
    for period in ["1M", "3M"]:
        rows = conn.execute(
            "SELECT bid, change_val, fetched_at FROM jpy_swap_data "
            "WHERE period = ? AND fetched_at >= ? ORDER BY fetched_at ASC",
            (period, cutoff),
        ).fetchall()
        history[period] = [dict(r) for r in rows]

    conn.close()
    return jsonify(history)


# ── Portfolio 종합 시장 데이터 ────────────────────────────────────

_portfolio_cache: dict = {"data": None, "updated_at": None}
_portfolio_lock = threading.Lock()
_PORTFOLIO_CACHE_TTL = 900  # 초 (15분) — 스케줄 주기와 일치시켜 Playwright 중복 실행 방지
_portfolio_refreshing = threading.Event()  # Playwright 이중 실행 방지


def refresh_portfolio() -> None:
    """Portfolio 데이터를 수집해 메모리 캐시에 저장합니다.
    수집 후 각 지표별 임계치 초과 시 텔레그램 알람을 발송합니다.
    """
    if _portfolio_refreshing.is_set():
        log.info("[Portfolio] 이미 갱신 중 — 중복 실행 건너뜀")
        return
    _portfolio_refreshing.set()
    log.info("[Portfolio] 갱신 시작")
    try:
        result = portfolio_scraper.fetch_all()
        with _portfolio_lock:
            _portfolio_cache["data"]       = result
            _portfolio_cache["updated_at"] = datetime.now(tz=KST)
        rows = result.get("rows", [])
        log.info(f"[Portfolio] 캐시 갱신 완료: {len(rows)}개 지표")
        telegram_alerts.record_success("portfolio")

        # ── 알람 체크: chg_pct가 임계치 초과인 지표 ───────────────
        for row in rows:
            try:
                telegram_alerts.check_portfolio_row(
                    symbol   = row.get("symbol", ""),
                    chg_pct  = row.get("chg_pct"),
                    current  = row.get("last"),
                    previous = None,  # yfinance chg_pct 사용 (previous 불필요)
                )
            except Exception as exc_r:
                log.debug(f"[Portfolio] 행 알람 체크 오류 {row.get('symbol')}: {exc_r}")

    except Exception as exc:
        log.error(f"[Portfolio] refresh_portfolio 오류: {exc}")
        telegram_alerts.record_error("portfolio", str(exc))
    finally:
        _portfolio_refreshing.clear()  # 완료 후 플래그 해제


@app.route("/portfolio")
def get_portfolio():
    """
    종합 시장 지표 반환.
    - 캐시가 60초 이내이면 즉시 반환
    - 캐시가 없거나 만료됐으면 실시간 fetch 후 반환
    """
    now = datetime.now(tz=KST)
    force = request.args.get('force') == 'true'
    with _portfolio_lock:
        cached = _portfolio_cache.get("data")
        updated = _portfolio_cache.get("updated_at")

    cache_fresh = (
        not force and
        cached is not None and
        updated is not None and
        (now - updated).total_seconds() < _PORTFOLIO_CACHE_TTL
    )

    if not cache_fresh:
        if not _portfolio_refreshing.is_set():
            log.info(f"[Portfolio] {'강제 갱신' if force else '캐시 미스'} — 백그라운드 갱신 요청")
            threading.Thread(target=refresh_portfolio, daemon=True, name="portfolio_bg").start()

    if not cached:
        return jsonify({"rows": [], "updated_at": now_kst_str(), "status": "loading"})

    # force 시 갱신 중 상태 반환 → 클라이언트가 8초 후 재시도
    if force:
        return jsonify({**cached, "status": "refreshing"})

    return jsonify({**cached, "status": "ok"})


@app.route("/fetch-now")
def fetch_now():
    """수동으로 FRED 데이터를 즉시 갱신합니다."""
    results = {}
    for series_id, meta in INDICATORS.items():
        observations = fetch_fred_observations(series_id, limit=10)
        if observations:
            count = upsert_observations(meta["table"], observations)
            results[series_id] = {"success": True, "new_records": count}
        else:
            results[series_id] = {"success": False, "message": "FRED API 호출 실패"}

    return jsonify({
        "results": results,
        "fetched_at": now_kst_str(),
    })


def _get_next_schedule_str(sched_cfg: dict) -> str:
    """다음 스케줄 예정 시각을 사람이 읽기 쉬운 형태로 반환합니다."""
    hours = sched_cfg.get("hour", "8").split(",")
    minute = sched_cfg.get("minute", "0").zfill(2)
    return " / ".join(f"매일 {h.strip()}:{minute} KST" for h in hours)


# ── 헬스체크 엔드포인트 ────────────────────────────────────────

@app.route("/health")
def health():
    """
    서버 및 스케줄러 상태 확인 엔드포인트.
    모니터링 도구, Replit 헬스체크, 외부 ping 서비스에서 활용합니다.
    """
    sched_running = _scheduler is not None and _scheduler.running
    jobs = []
    if sched_running:
        for job in _scheduler.get_jobs():
            jobs.append({
                "id":       job.id,
                "next_run": job.next_run_time.strftime("%Y-%m-%d %H:%M:%S KST")
                            if job.next_run_time else None,
            })

    portfolio_age_sec = None
    with _portfolio_lock:
        ptf_updated = _portfolio_cache.get("updated_at")
    if ptf_updated:
        portfolio_age_sec = int((datetime.now(tz=KST) - ptf_updated).total_seconds())

    status = "ok" if sched_running else "degraded"
    return jsonify({
        "status":            status,
        "server_time_kst":   now_kst_str(),
        "scheduler_running": sched_running,
        "scheduler_jobs":    jobs,
        "portfolio_cache_age_sec": portfolio_age_sec,
        "version":           "1.0",
    }), 200 if status == "ok" else 503


# ── 앱 초기화 (Gunicorn + 직접 실행 공용) ──────────────────────

def _startup_full_refresh() -> None:
    """
    앱 시작 시 모든 API에서 즉시 최신 데이터를 수집하고 알람을 체크합니다.
    스케줄러 정기 갱신과 동일한 로직(알람 포함)으로 순차 실행됩니다.
    """
    log.info("[Startup] 전체 초기 수집 시작 (FRED → NYFed → JPY → Portfolio)")

    # 1. FRED 지표: 최신 데이터 갱신 + 알람 체크
    _FRED_ALERT_KEYS = {
        "BAMLH0A0HYM2":     "hy_index",
        "RIFSPPNA2P2D30NB": "cp_30d",
    }
    for series_id, meta in INDICATORS.items():
        try:
            obs = fetch_fred_observations(series_id, limit=10)
            if obs:
                upsert_observations(meta["table"], obs)
                telegram_alerts.record_success(f"fred_{series_id}")
                alert_key = _FRED_ALERT_KEYS.get(series_id)
                if alert_key:
                    conn = get_db()
                    rows = conn.execute(
                        f"SELECT value FROM {meta['table']} ORDER BY date DESC LIMIT 2"
                    ).fetchall()
                    conn.close()
                    if len(rows) >= 2:
                        telegram_alerts.check_and_alert(
                            alert_key, rows[0]["value"], rows[1]["value"]
                        )
            else:
                telegram_alerts.record_error(f"fred_{series_id}", "FRED API 응답 없음")
        except Exception as exc:
            log.error(f"[Startup] FRED {series_id} 오류: {exc}")

    # 2. NY Fed 갱신 + 알람
    try:
        refresh_nyfed()
    except Exception as exc:
        log.error(f"[Startup] NYFed 갱신 오류: {exc}")

    # 3. JPY 갱신 + 알람
    try:
        refresh_jpy()
    except Exception as exc:
        log.error(f"[Startup] JPY 갱신 오류: {exc}")

    # 4. Portfolio — startup 시 즉시 실행 생략 (Playwright OOM 방지)
    # 첫 수집은 스케줄러 15분 주기 잡이 담당
    log.info("[Startup] Portfolio 초기 수집 생략 — 스케줄러 첫 실행 시 자동 수집")

    # 5. MOVE Index 갱신 + 알람 (DB 비어있으면 3개월치 초기 로드)
    try:
        conn = get_db()
        move_count = conn.execute("SELECT COUNT(*) FROM move_index").fetchone()[0]
        conn.close()
        if move_count == 0:
            log.info("[MOVE] DB 비어있음 — 3개월 이력 초기 로드")
        refresh_move()
    except Exception as exc:
        log.error(f"[Startup] MOVE 갱신 오류: {exc}")

    # 6. CBOE SKEW 초기 로드
    try:
        conn = get_db()
        skew_count = conn.execute("SELECT COUNT(*) FROM skew_index").fetchone()[0]
        conn.close()
        refresh_skew()
        if skew_count == 0:
            log.info("[SKEW] DB 비어있음 — 3개월 이력 초기 로드 완료")
    except Exception as exc:
        log.error(f"[Startup] SKEW 갱신 오류: {exc}")

    # 7. SOFR 90일 평균 초기 로드
    try:
        conn = get_db()
        s90_count = conn.execute("SELECT COUNT(*) FROM sofr_90d").fetchone()[0]
        conn.close()
        if s90_count == 0:
            log.info("[SOFR 90d] DB 비어있음 — 이력 로드 중...")
            upsert_observations("sofr_90d", fetch_fred_observations("SOFR90DAYAVG", limit=500) or [])
        else:
            refresh_sofr_90d()
    except Exception as exc:
        log.error(f"[Startup] SOFR 90d 갱신 오류: {exc}")

    # 7b. TMRS v2: IORB / AA CP (FRED 자동)
    try:
        refresh_iorb()
    except Exception as exc:
        log.error(f"[Startup] IORB 갱신 오류: {exc}")
    try:
        refresh_aa_cp()
    except Exception as exc:
        log.error(f"[Startup] AA CP 갱신 오류: {exc}")

    # 7c. TMRS v2 PR 2: CCC OAS / 텀프리미엄 / 국채 입찰 / yfinance 종가
    for _fn in (refresh_ccc_oas, refresh_term_premium, refresh_treasury_auctions, refresh_yf_closes,
                refresh_ai_credit, refresh_fragility_fred):
        try:
            _fn()
        except Exception as exc:
            log.error(f"[Startup] {_fn.__name__} 오류: {exc}")

    # 8. Discount Window 초기 로드
    try:
        conn = get_db()
        dw_count = conn.execute("SELECT COUNT(*) FROM discount_window").fetchone()[0]
        conn.close()
        if dw_count == 0:
            log.info("[Discount Window] DB 비어있음 — 이력 로드 중...")
            upsert_observations("discount_window",
                fetch_fred_observations("WLCFLPCL", limit=500) or [])
        else:
            refresh_discount_window()
    except Exception as exc:
        log.error(f"[Startup] Discount Window 갱신 오류: {exc}")

    # 9. TGA 초기 로드
    try:
        conn = get_db()
        tga_count = conn.execute("SELECT COUNT(*) FROM tga_balance").fetchone()[0]
        conn.close()
        if tga_count == 0:
            log.info("[TGA] DB 비어있음 — 이력 로드 중...")
            upsert_observations("tga_balance",
                fetch_fred_observations("WTREGEN", limit=500) or [])
        else:
            refresh_tga()
    except Exception as exc:
        log.error(f"[Startup] TGA 갱신 오류: {exc}")

    # 9b. Reserve Balances 초기 로드 (FRED WRESBAL, H.4.1 주간)
    try:
        conn = get_db()
        res_count = conn.execute("SELECT COUNT(*) FROM reserve_balances").fetchone()[0]
        conn.close()
        if res_count == 0:
            log.info("[Reserve] DB 비어있음 — 최근 1년 이력 로드 중...")
            upsert_observations("reserve_balances",
                fetch_fred_observations("WRESBAL", limit=60) or [])
        else:
            refresh_reserve_balances()
    except Exception as exc:
        log.error(f"[Startup] Reserve Balances 갱신 오류: {exc}")

    # 10. Single-B OAS 초기 로드 (Stage 1)
    try:
        refresh_single_b_oas()
    except Exception as exc:
        log.error(f"[Startup] Single-B OAS 갱신 오류: {exc}")

    # 11. IG OAS 초기 로드 (Stage 1)
    try:
        refresh_ig_oas()
    except Exception as exc:
        log.error(f"[Startup] IG OAS 갱신 오류: {exc}")

    # 12. LQD ETF 초기 로드 (Stage 1)
    try:
        refresh_lqd()
    except Exception as exc:
        log.error(f"[Startup] LQD 갱신 오류: {exc}")

    # 13. HYG ETF 초기 로드 (Stage 2)
    try:
        refresh_hyg()
    except Exception as exc:
        log.error(f"[Startup] HYG 갱신 오류: {exc}")

    # 14. JPY 일별 snapshot 초기 저장 (Stage 2.0)
    # jpy_swap_data 에 데이터가 있는 경우에만 저장 (없으면 0건 저장 + 경고 로그)
    try:
        saved = save_jpy_daily_snapshot()
        log.info(f"[Startup] JPY daily snapshot: {saved}/5 만기 저장")
    except Exception as exc:
        log.error(f"[Startup] JPY daily snapshot 오류: {exc}")

    # 15. Stage 3.5: Valuation 지표 초기 로드 (ERP / Buffett / CAPE)
    try:
        conn = get_db()
        erp_count = conn.execute("SELECT COUNT(*) FROM valuation_erp").fetchone()[0]
        buf_count = conn.execute("SELECT COUNT(*) FROM valuation_buffett").fetchone()[0]
        cpe_count = conn.execute("SELECT COUNT(*) FROM valuation_cape").fetchone()[0]
        conn.close()
        if erp_count == 0:
            log.info("[Startup] ERP DB 비어있음 — 2015년부터 backfill 시작")
        refresh_erp()
        if buf_count == 0:
            log.info("[Startup] Buffett DB 비어있음 — 2015년부터 backfill 시작")
        refresh_buffett()
        if cpe_count == 0:
            log.info("[Startup] CAPE DB 비어있음 — 이력 로드 시작")
        refresh_cape()
    except Exception as exc:
        log.error(f"[Startup] Valuation 초기 로드 오류: {exc}")

    # 16. Valuation 수집 완료 후 TMRS 재계산 (snapshot 에 ERP/Buffett/CAPE 반영)
    try:
        log.info("[Startup] Valuation 수집 완료 → TMRS 재계산 시작")
        _compute_tmrs(trigger="startup_valuation")
        log.info("[Startup] TMRS 재계산 완료 (Valuation 포함)")
    except Exception as exc:
        log.error(f"[Startup] TMRS 재계산 오류: {exc}")

    # 17. Stage 3.7: Leverage 지표 초기 로드 (Margin Debt / Put-Call)
    try:
        conn = get_db()
        mg_count = conn.execute("SELECT COUNT(*) FROM leverage_margin_debt").fetchone()[0]
        pc_count = conn.execute("SELECT COUNT(*) FROM leverage_put_call").fetchone()[0]
        conn.close()
        if mg_count == 0:
            log.info("[Startup] Margin Debt DB 비어있음 — FINRA 초기 로드 시작")
        refresh_margin_debt()
        if pc_count == 0:
            log.info("[Startup] Put/Call DB 비어있음 — CBOE 초기 로드 시작")
        refresh_put_call()
    except Exception as exc:
        log.error(f"[Startup] Leverage 초기 로드 오류: {exc}")

    # 18. Leverage 수집 완료 후 TMRS 재계산 (snapshot에 Margin/PC 반영)
    try:
        log.info("[Startup] Leverage 수집 완료 → TMRS 재계산 시작")
        _compute_tmrs(trigger="startup_leverage")
        log.info("[Startup] TMRS 재계산 완료 (Leverage 포함)")
    except Exception as exc:
        log.error(f"[Startup] TMRS 재계산 오류: {exc}")

    log.info("[Startup] 전체 초기 수집 및 알람 체크 완료 (Stage 3.7 포함)")


def _startup() -> None:
    """DB 초기화 → 인증 초기화 → 이력 로드 → 스케줄러 시작 → 전체 초기 수집 스레드 실행."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return  # 이미 초기화됨 (Gunicorn 멀티 worker 재진입 방지)

    init_db()

    # Google OAuth + Flask-Login 초기화
    app.register_blueprint(auth_bp)
    init_auth(app, DB_PATH)
    log.info("[Auth] Google OAuth 인증 초기화 완료")

    initial_load()  # DB 비어있을 때 이력 전체 로드

    _scheduler = start_scheduler()

    import threading
    threading.Thread(target=_startup_full_refresh, daemon=True, name="startup_refresh").start()
    log.info("[Startup] 전체 초기 수집 스레드 시작 (FRED + NYFed + JPY + Portfolio)")


import signal as _signal

def _shutdown_handler(signum, frame):
    log.info(f"[Shutdown] 시그널 {signum} 수신 — 스케줄러 종료 중...")
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    log.info("[Shutdown] 완료")

_signal.signal(_signal.SIGTERM, _shutdown_handler)
_signal.signal(_signal.SIGINT,  _shutdown_handler)

# Gunicorn 이 모듈을 import할 때 자동 초기화
# GENERATE_SNAPSHOT=1 이면 스케줄러/OAuth 없이 데이터 갱신만 수행
if not os.environ.get('GENERATE_SNAPSHOT'):
    _startup()


# ── 직접 실행 (python app.py) ──────────────────────────────────

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
