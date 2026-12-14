#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🤖 나만의 텔레그램 AI 비서 봇 (단일 파일 버전)

이 파일 하나로 아래 기능이 모두 동작합니다.
  1) 텔레그램에서 자연스러운 한국어 대화 (최근 대화 문맥 유지)
  2) AI가 스스로 도구를 골라 사용
     - save_memo / get_memos : 기억할 내용 저장과 조회 (장기 기억)
     - add_reminder         : "10분 뒤", "매일 아침 7시" 알림
     - list_reminders       : 지금 켜져 있는 예약 알림 보기
     - cancel_reminder      : 예약 알림을 실제로 끄기 ("그거 하지 마")
     - web_search           : 최신 정보 검색 (DuckDuckGo, 무료)
     - search_coupang_hotdeals : 쿠팡 핫딜·최저가를 실시간 핫딜 게시판에서 찾기 (차단 없음)
     - read_webpage         : 검색으로 찾은 링크·보낸 주소의 본문을 직접 읽기 (무료)
     - search_daangn        : 당근 중고거래를 지역(기본 김해시) 기준으로 찾아 매물 목록 보기
     - generate_image       : 글로 설명한 그림·이미지 생성 (Cloudflare 키가 있으면 그것부터, 없으면 무료)
     - publish_naver_blog   : 네이버 블로그에 글·사진 발행 (전체공개는 사용자 확인 후에만)
  3) SQLite 파일 하나(data/assistant.db)에 대화·메모·알림 저장
  4) ALLOWED_USER_ID 를 채우면 나만 쓸 수 있게 잠김
  5) 사진·영상을 받아 data/media 에 보관하고, 사진은 내용을 읽어 답합니다.
     - 여러 장을 한꺼번에(앨범) 보내면 장마다 답하지 않고 한 번에 모아서 처리합니다.

브라우저로 페이지 열기는 web_browser.py, 네이버 블로그 발행은 naver_blog.py 가 맡습니다.
필요한 패키지는 requirements.txt 에 들어 있습니다.
(쇼츠 제작·유튜브 업로드는 이 비서에서 빼 두었습니다. 피클이 맡습니다.)

실행:  python bot.py      (자세한 방법은 README.md 참고)
"""

from __future__ import annotations

import asyncio
import base64
import html as html_lib
import ipaddress
import json
import logging
import os
import random
import re
import sqlite3
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from openai import AsyncOpenAI
from telegram import BotCommand, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ---------------------------------------------------------------------------
# 0. 기본 경로 / 설정 읽기
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent

# 같은 폴더의 .env 파일을 읽어 환경변수로 올립니다.
load_dotenv(BASE_DIR / ".env")

LOG = logging.getLogger("assistant")


def _text_env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _int_env(name: str, default: int) -> int:
    raw = _text_env(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        LOG.warning("환경변수 %s 값이 숫자가 아니어서 기본값 %s 을 씁니다: %r", name, default, raw)
        return default


def _float_env(name: str, default: float) -> float:
    raw = _text_env(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        LOG.warning("환경변수 %s 값이 숫자가 아니어서 기본값 %s 을 씁니다: %r", name, default, raw)
        return default


TELEGRAM_BOT_TOKEN = _text_env("TELEGRAM_BOT_TOKEN")
AI_API_KEY = _text_env("OPENAI_API_KEY")
# 비워 두면 OpenAI, 채우면 그 주소로 요청합니다. (Gemini 호환 주소는 .env.example 참고)
AI_BASE_URL = _text_env("OPENAI_BASE_URL") or None
AI_MODEL = _text_env("AI_MODEL", "gpt-5.4-mini")
# 429(무료 한도 초과)나 500·502·503·504(서버 일시 오류·과부하)가 나면
# 차례로 갈아타 볼 모델 목록입니다.
# Google AI Studio 무료 등급은 3.8-flash 같은 큰 모델이 503(과부하)로 자주 막혀서,
# 가장 안정적인 gemini-2.5-flash 를 맨 앞에 두고 그다음 가벼운 모델로 넘어갑니다.
DEFAULT_FALLBACK_MODELS = (
    "gemini-2.5-flash,gemini-3.5-flash-lite,gemini-3.6-flash,gemini-2.5-flash-lite"
)


def _parse_fallback_models(raw: str) -> list[str]:
    """AI_FALLBACK_MODELS 문자열을 목록으로 바꿉니다.

    .env 에 예전 목록이 그대로 적혀 있어도 503 때 바로 갈아탈 곳이 있도록,
    gemini-2.5-flash 가 빠져 있으면 맨 앞에 넣어 둡니다.
    """
    names = [name.strip() for name in (raw or "").split(",") if name.strip()]
    if "gemini-2.5-flash" not in names:
        names.insert(0, "gemini-2.5-flash")
    return names


AI_FALLBACK_MODELS = _parse_fallback_models(
    _text_env("AI_FALLBACK_MODELS", DEFAULT_FALLBACK_MODELS)
)
# 한 바퀴 다 429·5xx 였을 때 잠깐 쉬었다가 한 번만 더 시도합니다.
RATE_LIMIT_RETRY_SECONDS = max(0.0, _float_env("RATE_LIMIT_RETRY_SECONDS", 2.0))
RATE_LIMIT_MESSAGE = (
    "지금 AI 사용 한도(429)가 꽉 찼어요. 잠깐 1분 뒤 다시 보내 보시거나, "
    "오늘 무료 한도가 다 찼을 수 있어요."
)
SERVER_BUSY_MESSAGE = (
    "지금 AI 서버(구글)가 잠깐 과부하 상태예요(500·502·503·504). "
    "다른 무료 모델로도 몇 번 더 시도했는데 모두 응답이 없었어요. "
    "10~30초 뒤에 다시 보내 주시면 대개 풀립니다."
)

# 내 텔레그램 숫자 ID. 비워 두면 "열린 상태"(누구나 사용 가능) 이므로 꼭 채우세요.
_ALLOWED_RAW = _text_env("ALLOWED_USER_ID")
ALLOWED_USER_ID: int | None = int(_ALLOWED_RAW) if _ALLOWED_RAW.isdigit() else None

ASSISTANT_NAME = _text_env("ASSISTANT_NAME", "비서")
OWNER_NAME = _text_env("OWNER_NAME", "사장님")

TZ = ZoneInfo(_text_env("TZ", "Asia/Seoul"))
DB_PATH = Path(_text_env("DB_PATH", "data/assistant.db"))
if not DB_PATH.is_absolute():
    DB_PATH = BASE_DIR / DB_PATH
PERSONA_PATH = BASE_DIR / "persona.txt"

# 무료 이미지 생성 (Pollinations) — API 키도 결제도 필요 없습니다.
IMAGE_API_ENDPOINT = _text_env("IMAGE_API_ENDPOINT", "https://image.pollinations.ai/prompt/")
IMAGE_DIR = BASE_DIR / "data" / "generated_images"
IMAGE_SIZES = {
    "square": (768, 768),
    "portrait": (576, 768),
    "landscape": (768, 576),
}
IMAGE_TIMEOUT = 90.0
IMAGE_USER_AGENT = "my-ai-assistant/1.0 (+telegram bot)"
# 무료 등급은 IP당 45초에 1장. 402/429 가 오면 Retry-After 를 읽어 이 시간 안이면 한 번만 기다렸다 재시도합니다.
IMAGE_RETRY_WAIT_MAX = 10.0
# 테스트에서 가짜 응답(MockTransport)을 끼울 때만 채웁니다. 평소엔 None.
IMAGE_TRANSPORT: httpx.AsyncBaseTransport | None = None

# Cloudflare Workers AI 이미지 생성 (선택) — .env 에 계정 ID·토큰을 넣으면 먼저 이쪽을 씁니다.
CLOUDFLARE_ACCOUNT_ID = _text_env("CLOUDFLARE_ACCOUNT_ID")
CLOUDFLARE_API_TOKEN = _text_env("CLOUDFLARE_API_TOKEN")
CLOUDFLARE_IMAGE_MODEL = _text_env(
    "CLOUDFLARE_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell"
)
CLOUDFLARE_API_BASE = _text_env("CLOUDFLARE_API_BASE", "https://api.cloudflare.com/client/v4")
# Workers AI 는 모델마다 쓸 수 있는 크기가 달라서, 비율별 기본 크기를 따로 둡니다.
CLOUDFLARE_IMAGE_SIZES = {
    "square": (1024, 1024),
    "portrait": (768, 1024),
    "landscape": (1024, 768),
}
CLOUDFLARE_TIMEOUT = 90.0
# 테스트에서 가짜 응답(MockTransport)을 끼울 때만 채웁니다. 평소엔 None.
CF_IMAGE_TRANSPORT: httpx.AsyncBaseTransport | None = None

# 웹페이지 본문 읽기 (read_webpage) — 검색 요약 대신 실제 페이지 글자를 확인합니다.
WEB_PAGE_MAX_CHARS = 6000
WEB_PAGE_MAX_BYTES = 3_000_000
WEB_PAGE_TIMEOUT = 25.0
WEB_TRANSPORT: httpx.AsyncBaseTransport | None = None

HOTDEAL_TIMEOUT = 20.0
HOTDEAL_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)
HOTDEAL_DEFAULT_ITEMS = 10
HOTDEAL_MAX_ITEMS = 15
HOTDEAL_DEFAULT_HOURS = 48
HOTDEAL_MAX_HOURS = 24 * 14
HOTDEAL_DEALBADA_PAGES = 3       # 딜바다 목록 몇 쪽까지 읽을지(한 쪽 15건)
HOTDEAL_DETAIL_LIMIT = 5          # 상품 링크·설명을 채우려고 상세 글을 여는 최대 개수
HOTDEAL_DESC_MAX = 200
# 테스트에서 가짜 응답(MockTransport)을 끼울 때만 채웁니다. 평소엔 None.
HOTDEAL_TRANSPORT: httpx.AsyncBaseTransport | None = None

HOTDEAL_SOURCE_URLS = {
    "딜바다": "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic",
    "뽐뿌": "https://www.ppomppu.co.kr/rss.php?id=ppomppu",
    "클리앙": "https://www.clien.net/service/board/jirum",
}

# 이 문구가 도구 결과에 있으면, 예약 확인일 때는 조용히 넘어갑니다(오류 도배 방지).
HOTDEAL_UNAVAILABLE = "핫딜 소스를 불러오지 못했습니다"

# 품목 묶음(tag) — 설명에 이 낱말이 하나라도 있으면 그 묶음으로 봅니다.
HOTDEAL_TAG_KEYWORDS = {
    "생필품": (
        "휴지", "화장지", "키친타월", "물티슈", "세제", "섬유유연제", "주방세제", "샴푸", "컨디셔너",
        "치약", "칫솔", "비누", "핸드워시", "로션", "핸드크림", "수세미", "행주", "쓰레기봉투",
        "건전지", "마스크", "생리대", "기저귀", "세탁조", "청소", "탈취", "방향제", "수납", "정리",
    ),
    "주방": (
        "냄비", "프라이팬", "조리", "식기", "그릇", "컵", "텀블러", "도마", "식칼", "전기포트",
        "에어프라이어", "믹서", "커피머신", "정수기", "밀폐용기",
    ),
    "식품": (
        "과일", "감귤", "사과", "배", "고기", "삼겹", "닭", "오리", "생선", "새우", "게", "김치",
        "라면", "쌀", "견과", "커피", "음료", "간식", "과자", "빵", "우유", "홍게", "고구마",
    ),
    "가전": (
        "모니터", "티비", "tv", "냉장고", "세탁기", "청소기", "공기청정기", "가습기", "히터",
        "선풍기", "전자레인지", "밥솥", "이어폰", "헤드폰", "충전기", "보조배터리", "스피커",
    ),
    "육아": ("기저귀", "분유", "유아", "아기", "키즈", "어린이", "유모차", "카시트", "장난감"),
    "캠핑": ("텐트", "타프", "랜턴", "장작", "버너", "캠핑", "릴", "낚시", "해루질", "쿨러", "체어"),
    "뷰티": (
        "세럼", "앰플", "클렌징", "선크림", "마스크팩", "향수", "립스틱", "파운데이션", "에센스",
    ),
    "패션": (
        "패딩", "후드", "양말", "운동화", "신발", "가방", "모자", "장갑", "티셔츠", "바지", "등산",
    ),
}
HOTDEAL_TAG_ALIASES = {
    "생활용품": "생필품",
    "생활": "생필품",
    "일용품": "생필품",
    "먹거리": "식품",
    "식료품": "식품",
    "주방용품": "주방",
    "육아용품": "육아",
    "아기용품": "육아",
    "캠핑용품": "캠핑",
    "화장품": "뷰티",

}

# 브라우저로 직접 열어 읽기 (read_webpage 자동 재시도 / search_daangn) — 자바스크립트로 그리는 사이트용
BROWSE_MAX_CHARS = 8000
BROWSE_TIMEOUT_SECONDS = 90          # 브라우저 한 번 여는 데 걸릴 수 있는 최대 시간(안전장치)
DAANGN_DEFAULT_REGION = "김해시"
DAANGN_MAX_ITEMS = 15

# AI에게 기억시킬 최근 대화 줄 수 (한 줄 = 사용자 1마디 또는 비서 1마디)
HISTORY_MESSAGES = max(4, _int_env("HISTORY_MESSAGES", 20))
# 한 번의 답변에서 도구를 몇 번까지 연달아 쓸 수 있는지
MAX_TOOL_ROUNDS = 12
# 웹 검색 결과 개수
WEB_RESULT_COUNT = 4
# 도구 결과를 AI에게 다시 넣을 때 최대 길이. read_webpage 가 6000자를 통째로 전달할 수 있게
# 4000 보다 넉넉히 둡니다.
TOOL_RESULT_MAX_CHARS = 12000

# 텔레그램 한 메시지 최대 길이(4096)보다 조금 작게
CHUNK_SIZE = 4000

KST_WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]

# 사진·영상 저장 위치
DATA_DIR = BASE_DIR / "data"
MEDIA_DIR = DATA_DIR / "media"
# '방금 보낸 사진·영상' 기억을 봇을 다시 켜도 이어 쓰도록 남겨 두는 파일
RECENT_MEDIA_PATH = BASE_DIR / "data" / "recent_media.json"

# 여러 장(앨범) 묶음 처리
# 텔레그램은 사진을 여러 장 보내면 장마다 따로 알려 주므로, 잠깐 모았다가 한 번에 처리합니다.
ALBUM_DEBOUNCE_SECONDS = max(0.0, _float_env("ALBUM_DEBOUNCE_SECONDS", 1.8))

# 연달아 온 글 묶음 처리
# "내일 아침 날씨 확인해서 알려 줘" 하고 1~2초 뒤 "김해로" 처럼 몇 줄을 나눠 보내면
# 첫 줄만 먼저 처리해 엉뚱한 결과가 나옵니다. 이 시간 안에 온 글은 하나로 합쳐 한 번에 답합니다.
TEXT_DEBOUNCE_SECONDS = max(0.0, _float_env("TEXT_DEBOUNCE_SECONDS", 1.2))
ALBUM_RECENT_KEEP = 24            # 채팅별로 기억해 두는 최근 파일 수
ALBUM_RECENT_HOURS = 6.0          # 이보다 오래된 파일은 '방금 보낸 사진'으로 치지 않습니다

# 봇이 도는 이벤트 루프 (백그라운드 스레드에서 알림을 보낼 때 사용)
RUNTIME_LOOP = None


def local_now() -> datetime:
    return datetime.now(TZ)


def now_label() -> str:
    n = local_now()
    return f"{n.year}-{n.month:02d}-{n.day:02d}({KST_WEEKDAYS[n.weekday()]}) {n.hour:02d}:{n.minute:02d}"


# ---------------------------------------------------------------------------
# 1. SQLite 저장소 (대화 기록 / 메모 / 알림)
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    role       TEXT    NOT NULL,          -- 'user' 또는 'assistant'
    content    TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);

CREATE TABLE IF NOT EXISTS memos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    content    TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memos_chat ON memos(chat_id, id);

CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    text       TEXT    NOT NULL,
    kind       TEXT    NOT NULL,          -- 'once' | 'daily' | 'interval'
    hhmm       TEXT,                      -- daily 일 때 'HH:MM'
    run_at_utc TEXT,                      -- 다음 실행 시각(UTC ISO)
    task_prompt TEXT,                     -- 있으면 알림 대신 AI가 직접 확인해 결과를 보냅니다
    only_if_matched INTEGER NOT NULL DEFAULT 0,  -- 조건에 맞을 때만 알림
    interval_minutes INTEGER,             -- interval 일 때 몇 분마다
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminders_chat ON reminders(chat_id, active);
"""

# 예전에 만든 data/assistant.db 에도 새 칸을 더해 줍니다(기존 알림은 그대로 유지).
REMINDER_EXTRA_COLUMNS = {
    "task_prompt": "TEXT",
    "only_if_matched": "INTEGER NOT NULL DEFAULT 0",
    "interval_minutes": "INTEGER",
}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    """아주 단순한 SQLite 래퍼. 개인용 봇이라 파일 하나로 충분합니다."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate_reminders()
        self._conn.commit()

    def _migrate_reminders(self) -> None:
        """예전 DB(칸이 적은 reminders 표)를 지금 모양으로 맞춥니다."""
        try:
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(reminders)")}
        except Exception:
            LOG.warning("reminders 표를 확인하지 못했습니다.", exc_info=True)
            return
        for name, decl in REMINDER_EXTRA_COLUMNS.items():
            if name in columns:
                continue
            try:
                self._conn.execute(f"ALTER TABLE reminders ADD COLUMN {name} {decl}")
                LOG.info("reminders 표에 %s 칸을 더했습니다.", name)
            except Exception:
                LOG.warning("reminders 표에 %s 칸을 더하지 못했습니다.", name, exc_info=True)

    # --- 대화 기록 ---------------------------------------------------------
    def add_message(self, chat_id: int, role: str, content: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO messages(chat_id, role, content, created_at) VALUES (?,?,?,?)",
                (chat_id, role, content, utcnow_iso()),
            )

    def history(self, chat_id: int, limit: int) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT role, content FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?",
                (chat_id, limit),
            )
            rows = cur.fetchall()
        return list(reversed(rows))

    def clear_history(self, chat_id: int) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
        return cur.rowcount

    # --- 메모(장기 기억) ---------------------------------------------------
    def save_memo(self, chat_id: int, content: str) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO memos(chat_id, content, created_at) VALUES (?,?,?)",
                (chat_id, content, utcnow_iso()),
            )
        return int(cur.lastrowid)

    def memos(self, chat_id: int, query: str = "", limit: int = 30) -> list[sqlite3.Row]:
        with self._lock:
            if query:
                like = f"%{query.replace('%', '').replace('_', '')}%"
                cur = self._conn.execute(
                    "SELECT id, content, created_at FROM memos WHERE chat_id=? AND content LIKE ?"
                    " ORDER BY id DESC LIMIT ?",
                    (chat_id, like, limit),
                )
            else:
                cur = self._conn.execute(
                    "SELECT id, content, created_at FROM memos WHERE chat_id=?"
                    " ORDER BY id DESC LIMIT ?",
                    (chat_id, limit),
                )
            return cur.fetchall()

    def delete_memo(self, chat_id: int, memo_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM memos WHERE chat_id=? AND id=?", (chat_id, memo_id)
            )
        return cur.rowcount > 0

    # --- 알림 --------------------------------------------------------------
    def add_reminder(
        self,
        chat_id: int,
        text: str,
        kind: str,
        hhmm: str | None = None,
        run_at_utc: str | None = None,
        task_prompt: str | None = None,
        only_if_matched: bool = False,
        interval_minutes: int | None = None,
    ) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO reminders(chat_id, text, kind, hhmm, run_at_utc,"
                " task_prompt, only_if_matched, interval_minutes, active, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,1,?)",
                (
                    chat_id,
                    text,
                    kind,
                    hhmm,
                    run_at_utc,
                    (task_prompt or None),
                    1 if only_if_matched else 0,
                    int(interval_minutes) if interval_minutes else None,
                    utcnow_iso(),
                ),
            )
        return int(cur.lastrowid)

    def active_reminders(self, chat_id: int | None = None) -> list[sqlite3.Row]:
        with self._lock:
            if chat_id is None:
                cur = self._conn.execute(
                    "SELECT * FROM reminders WHERE active=1 ORDER BY id"
                )
            else:
                cur = self._conn.execute(
                    "SELECT * FROM reminders WHERE active=1 AND chat_id=? ORDER BY id",
                    (chat_id,),
                )
            return cur.fetchall()

    def get_reminder(self, reminder_id: int) -> sqlite3.Row | None:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,))
            return cur.fetchone()

    def set_reminder_run(self, reminder_id: int, run_at_utc: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE reminders SET run_at_utc=? WHERE id=?", (run_at_utc, reminder_id)
            )

    def deactivate_reminder(self, reminder_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE reminders SET active=0 WHERE id=?", (reminder_id,))

    def delete_reminder(self, chat_id: int, reminder_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM reminders WHERE chat_id=? AND id=?", (chat_id, reminder_id)
            )
        return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()


STORE = Store(DB_PATH)

# 알림 예약에 필요한 텔레그램 객체들. 봇이 켜질 때 main() 의 post_init 에서 채워집니다.
RUNTIME_BOT = None
RUNTIME_JOB_QUEUE = None


# ---------------------------------------------------------------------------
# 2. AI에게 알려 줄 성격(페르소나) + 시스템 프롬프트
# ---------------------------------------------------------------------------

DEFAULT_PERSONA = """당신의 이름은 {assistant_name}입니다. {owner_name}의 개인 비서예요.
- 친근하고 편안한 한국어 존댓말로, 짧고 알차게 답합니다.
- 모르는 것은 아는 척하지 않고, 확인한 뒤 알려 줍니다.
- 스스로 판단해서 챙길 일은 먼저 제안합니다."""


def load_persona() -> str:
    """persona.txt 를 읽습니다. '#'으로 시작하는 줄은 설명용이라 무시합니다."""
    raw = ""
    if PERSONA_PATH.exists():
        try:
            raw = PERSONA_PATH.read_text(encoding="utf-8")
        except Exception:
            LOG.exception("persona.txt 를 읽지 못했습니다.")
    text = "\n".join(
        line for line in raw.splitlines() if not line.lstrip().startswith("#")
    ).strip()
    if not text:
        text = DEFAULT_PERSONA
    return (
        text.replace("{assistant_name}", ASSISTANT_NAME)
        .replace("{owner_name}", OWNER_NAME)
    )


# ── 성격 파일(persona.txt) 스스로 다듬기 ──────────────────────────────────
# 여우비서가 자기 말투·성격을 고칠 때 쓰는 곳. 봇 코드(bot.py)나 다른 파일은
# 절대 건드리지 못하고 persona.txt 하나만 읽고 씁니다.

PERSONA_BACKUP_DIR = BASE_DIR / "data" / "persona_backups"
PERSONA_MIN_CHARS = 10            # 이보다 짧은 새 글은 저장을 거절(실수로 백지화 방지)


def read_persona_file() -> str:
    """persona.txt 원문(주석 포함)을 그대로 돌려줍니다. 없으면 빈 글자."""
    if not PERSONA_PATH.exists():
        return ""
    try:
        return PERSONA_PATH.read_text(encoding="utf-8")
    except Exception:
        LOG.exception("persona.txt 를 읽지 못했습니다.")
        return ""


def meaningful_persona(text: str) -> str:
    """주석(#) 줄을 뺀 실제 성격 글. 이게 비어 있으면 백지로 보아 저장하지 않습니다."""
    return "\n".join(
        line for line in (text or "").splitlines() if not line.lstrip().startswith("#")
    ).strip()


def backup_persona() -> Path | None:
    """지금 persona.txt 를 data/persona_backups/persona_YYYYMMDD_HHMMSS.txt 로 백업합니다."""
    text = read_persona_file()
    if not meaningful_persona(text):
        return None                       # 백업할 내용이 없음
    try:
        PERSONA_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = local_now().strftime("%Y%m%d_%H%M%S")
        path = PERSONA_BACKUP_DIR / f"persona_{stamp}.txt"
        if path.exists():                 # 같은 초에 두 번 저장한 경우
            path = PERSONA_BACKUP_DIR / f"persona_{stamp}_{local_now():%f}.txt"
        path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        LOG.info("persona.txt 백업: %s", path.name)
        return path
    except Exception:
        LOG.exception("persona.txt 백업에 실패했습니다.")
        return None


def save_persona(new_text: str) -> Path:
    """persona.txt 를 새 내용으로 저장합니다(다른 파일은 건드리지 않음)."""
    PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    PERSONA_PATH.write_text((new_text or "").rstrip() + "\n", encoding="utf-8")
    return PERSONA_PATH


def reload_persona() -> str:
    """/reload 처럼 persona.txt 를 다시 읽습니다. 시스템 프롬프트는 매 답변마다
    새로 만들어지므로, 저장한 다음 답변부터 바로 새 말투가 적용됩니다."""
    return load_persona()


TOOL_GUIDE = """
# 지금 상황
지금 시각: {now} ({tz})
대화 상대: {owner_name}

# 도구 사용 규칙
- 기억해 달라는 내용(취향, 가족, 약속, 할 일, 중요한 숫자)은 save_memo 로 저장하고, 저장했다고 한 줄로 알려 주세요.
- 예전에 저장한 내용이 필요하면 get_memos 로 먼저 찾아보세요. 기억나지 않으면 추측하지 말고 확인하세요.
- "10분 뒤", "오늘 5시", "매일 아침 7시" 같은 알림은 반드시 add_reminder 도구로 등록하세요. 시간을 머릿속으로 세지 마세요.
  · 한 번만: delay_minutes 사용 (예: 30분 뒤면 30, 내일 아침이면 720 정도)
  · 매일 반복: daily_at 에 "07:00" 형식으로 사용
  · 몇 시간마다 반복: repeat="interval_hours" + interval_hours (예: 6시간마다=6, 30분마다=0.5)
  · "직접 확인해서 알려 줘"처럼 그 시각에 알아봐야 할 일이면 task_prompt 에 무엇을 확인할지 적으세요.
    그러면 그 시각에 문구만 보내지 않고 네가 web_search / read_webpage 로 직접 확인한 결과를 보냅니다.
    예) "매일 아침 7시에 김해 날씨 확인해서 알려 줘" → daily_at="07:00", task_prompt="김해 오늘 날씨와 비 소식 확인과 우산 필요 여부"
    예) "6시간마다 신일 팬히터 가격 확인해서 5만원 아래면 알려 줘" → repeat="interval_hours", interval_hours=6,
       task_prompt="신일 팬히터 가격 확인", only_if_matched=true
  · "조건에 맞을 때만 알려 줘"라고 했으면 only_if_matched=true 로 두세요. 조건에 맞는 게 없으면
    너는 [조용히] 라고만 답하고, 그 알림은 사용자에게 가지 않습니다(= 조용히 넘어감).
  · 예약이 울릴 때도 도구를 부르지 않고 "확인해 볼게요"로 끝내지 마세요. 그 자리에서 바로 검색·페이지 읽기를 하세요.
  · 스마트 예약은 울릴 때마다 AI 호출이 한 번씩 늘어납니다. 사용자가 무료 한도를 걱정하면
    간격을 6시간 이상으로 제안하고, 정말 자주 필요할 때만 1시간 안쪽으로 잡으세요.
  · 예약 알림을 멈추기·끄기·삭제해 달라는 말("그거 하지 마", "핫딜 알림 꺼 줘", "예약 다 꺼")에는
    말로만 "알겠어요" 하고 끝내지 말고, list_reminders 로 켜진 목록(번호·제목)을 확인한 뒤
    cancel_reminder 를 불러 실제로 꺼야 합니다. 제목 일부("쿠팡")만 말했으면 keyword 에 넣고,
    전부 끄라는 말이면 cancel_all=true 입니다. 끈 뒤에는 몇 개를 껐는지 한 줄로 알려 주세요.
- 날씨, 뉴스, 가격, 행사, 최신 정보처럼 바뀌는 내용은 web_search 로 검색한 뒤,
  확인된 내용만 요약하고 관련 링크를 함께 보여 주세요.
- **절대 말로만 약속하고 끝내지 마세요.** "만들어 드릴게요", "잠시만 기다려 주세요",
  "확인해 볼게요", "올려 드릴게요"처럼 약속하는 말만 하고 답을 끝내면 사용자에게는 아무 일도 일어나지 않습니다.
  그림·블로그 발행·검색·기록처럼 실제로 해야 하는 일이면 **지금 이 답변에서 바로 그 도구를 호출**하고,
  도구 결과를 받은 뒤에 "만들었어요 / 올렸어요 / 찾아봤어요"처럼 무엇이 되었는지 알려 주세요.
  도구를 부르지 못했으면 솔직히 못 했다고 말하고 사용자가 무엇을 해 주면 되는지 알려 주세요.
- 이 비서는 쇼츠 영상 제작과 유튜브 업로드를 하지 않습니다. 그런 부탁을 받으면
  "그건 피클(메인 AI)에게 맡겨 주세요"라고 짧게 안내하고, 만들어 준 것처럼 말하지 마세요.

# 페이지 본문 읽기 (read_webpage)
- 검색 결과의 제목·요약만 보고 가격·일정·조건·신청 방법을 짐작하지 마세요.
  숫자나 조건이 걸린 질문이면 web_search 로 링크를 찾은 뒤 read_webpage 로 그 페이지 본문을 직접 읽고 확인하세요.
- 사용자가 주소(URL)를 보내며 "이거 봐 줘", "여기 내용 알려 줘" 하면 read_webpage 로 읽습니다.
- 읽어 온 본문에 없는 내용은 지어내지 마세요. 본문에 없으면 "페이지에 그 내용이 없네요"라고 솔직히 말하세요.
- 글자만 받아 오는 방식이라 자바스크립트로 그리는 사이트(당근·마트 전단·쇼핑몰)는 빈 화면이 나올 수 있습니다.
  그때는 이 도구가 실제 PC 브라우저로 한 번 더 열어 봅니다. 그래도 안 되면 로그인·차단된 페이지일 수 있으니 그렇다고 알려 주세요.
- 답할 때 읽은 페이지 주소를 출처로 함께 보여 주세요.

# 쿠팡 핫딜 (search_coupang_hotdeals)
- "쿠팡 핫딜", "쿠팡 최저가", "싸게 파는 것", "1만원대 생필품 특가", "○○ 특가"처럼 쿠팡 특가를 물으면
  web_search 보다 먼저 search_coupang_hotdeals 를 부르세요. 쿠팡 사이트를 직접 열지 않아 차단되지 않습니다.
  · query=상품 키워드, tag=생필품·식품·가전 등, min_price/max_price 나 price_band, sort=최신/인기.
  · 받은 상품명·가격·배송비·링크는 그대로 전하고, 비어 있는 값은 지어내지 마세요.
  · 한 건만 고르지 말고 3~5건을 번호 매겨 보여 주세요. 링크는 `[글자](주소)` 대신 주소 그대로 적습니다.
  · "쿠팡 딜 있으면 알려 줘"처럼 주기 알림을 원하면 add_reminder 에 task_prompt="search_coupang_hotdeals 로
    쿠팡 핫딜 확인"과 only_if_matched=true 로 등록하세요. 그 시각에 네가 도구를 불러 좋은 딜이 있을 때만 알립니다.
  · 결과가 "…없습니다"거나 "불러오지 못했습니다"면 예약 확인일 때 [조용히]로만 답하고, 대화 중이면 짧게 말하세요.

# 당근 중고거래 (search_daangn)
- "당근에서 갤럭시 S25 싼 매물 찾아 줘"처럼 중고 매물을 찾아 달라고 하면 **먼저 search_daangn 을 실행**하세요.
  · query 에는 찾을 물건(예: "갤럭시 S25 256"), region 에는 지역을 넣습니다. 말이 없으면 "김해시".
  · 특정 동네를 말했으면 "김해시 내외동"처럼 함께 넣으세요. "김해시"만 넣으면 그 안의 동네(기본 내외동)로 좁혀 봅니다.
  · 결과는 제목·가격·동네·끌올/작성 시간·매물 링크입니다. 가격과 시간을 지어내지 말고 받은 그대로 전하세요.
  · 결과는 이미 그 지역 동네 매물만 골라져 있습니다. `[타지역/택배]`·`[타지역]` 표시가 붙은 매물은 김해 직거래가 아니므로
    "김해에서 찾았다"고 말하거나 동네 매물처럼 섞어 소개하지 마세요. 꼭 알려야 할 때만 "택배로만 살 수 있는 타지역 매물"이라고 따로 밝히세요.
  · "○○ 동네 직거래 매물은 현재 0건입니다"가 나오면 **0건이라고 먼저** 말하고, 그다음에 타지역 매물을 참고로만 알려 주세요.
    매물이 있는 척하거나 타지역 동네를 김해 동네처럼 말하지 마세요.
- **"안 된다"고 먼저 거절하지 마세요.** 당근 매물, 마트 행사·가격, 쇼핑몰 상품처럼 사이트를 직접 열어야 하는 질문에는
  search_daangn 이나 read_webpage 를 먼저 실행하고, 정말 막혔을 때만 무엇이 막혔는지 솔직히 말하세요.
- 당근에서 할 수 있는 일과 없는 일을 정확히 나눠 안내하세요.
  · 할 수 있음: 매물 검색·조회, 가격·동네·끌올/작성 시간 확인, 매물 링크 전달
  · 할 수 없음: 당근페이 결제·송금, 직거래 현장에서 물건 확인·수령, 앱 전용 기능(끌올, 가격 내리기, 글 수정·삭제)
  · 결제와 거래는 사장님이 직접 하셔야 한다고 분명히 말하세요.
- 마트 전단·행사 안내는 그 마트나 지자체 홈페이지 주소를 read_webpage 로 열어 확인하세요.
- 로그인·캡차 화면이 나오면 자동으로 뚫지 말고, PC 화면에서 직접 해 주셔야 한다고 알려 주세요.
- 404·차단 같은 응답은 "지금은 못 열었다"고 짧게 전하고, 다른 링크로 한 번 더 시도하세요.
- 텔레그램 채팅입니다. **, #, | 같은 마크다운 기호 없이 읽기 쉬운 짧은 문단으로 답하세요.
  목록이 필요하면 줄 앞에 "- " 만 붙이고, 링크는 `[글자](주소)` 대신 주소 그대로 적으세요.
- 답은 보통 3~6문장. 길게 설명해야 할 때만 문단을 나눠 쓰세요.

# 네이버 블로그 발행 (publish_naver_blog)
- 이 도구는 사용자의 네이버 블로그(`내 블로그`, blog.naver.com/example_blog_id)에 **실제로 글을 올립니다**.
  되돌리기 어려운 일이므로 아래 순서를 꼭 지키세요.
  · **전체공개 발행(is_public=true)은 먼저 제목·본문 요약(몇 문단인지)·사진 장수·공개범위를 보여 주고
    "이대로 발행할까요?"라고 물은 뒤**, 사용자가 "올려", "그대로 해", "발행해"라고 분명히 답했을 때만
    confirmed=true 로 부르세요. 확인 없이 부르면 도구가 거절합니다.
  · 사용자가 "바로 올려줘", "알아서 올려" 처럼 미리 허락했으면 묻지 않고 confirmed=true 로 바로 발행해도 됩니다.
  · 말이 없거나 조금이라도 다듬을 것이 있으면 is_public=false (임시저장)로 먼저 맡기고,
    어디에 저장했는지 알려 준 뒤 "발행할까요?"라고 물으세요.
- **잘못된 정보는 절대 올리지 마세요.** 날짜·금액·운영시간·주소·대표 메뉴는 공식 안내·지자체·지도에서 확인된 것만 쓰고,
  확인되지 않은 내용은 추측해서 채우지 마세요. (사장님이 가장 싫어하는 부분입니다)
- 본문은 마크다운 기호 없이 읽기 좋은 문단으로 쓰세요. 소제목은 한 줄, 항목은 "· " 로 시작하면 됩니다.
  맨 마지막 줄에 해시태그 8~10개를 "#김해 #나들이" 처럼 한 줄로 넣으면 네이버가 글 태그로 잡아 줍니다.
- 글에 쓸 사진은 generate_image 로 만든 뒤 그 경로(data/generated_images/...)를 image_paths 에 그대로 넣으세요.
  대표 사진 1~2장이면 충분합니다. 사용자가 보낸 사진은 data/media/... 경로를 넣으면 됩니다.
- 결과에 "로그인이 풀렸어요"가 나오면 그대로 전하고, PC 화면에서 /naver_login 을 보내 다시 로그인해 달라고 하세요.
- 발행이 끝나면 돌아온 글 주소(https://blog.naver.com/...)를 그대로 전해 주세요. 주소를 지어내지 마세요.
- 실패 화면 사진이 함께 오면 그 사진은 이미 전송된 것이니, 무엇이 막혔는지 한두 줄로 알려 주세요.

# 그림 만들기 (generate_image)
- "그림 그려 줘", "이런 이미지 만들어 줘", "썸네일·배경화면 만들어 줘" 같은 요청은 generate_image 도구로 처리하세요.
  · prompt 는 반드시 영어로 넣으세요. 한국어로 말했으면 인물·배경·분위기·화풍까지 담은 구체적인 영어 문장으로 번역해서 넣습니다.
  · 세로로 쓸 거면 aspect="portrait", 가로로 쓸 거면 "landscape", 말이 없으면 "square".
  · 만들면 그림이 텔레그램으로 바로 전송됩니다. 파일 경로를 길게 읽지 말고 "이미지 한 장 만들었어요"처럼 한두 줄로만 알려 주세요.
  · 무료 서버라 IP당 45초에 1장까지입니다. 402/429 로 막히면 도구가 남은 대기 시간을 알려 주니 그대로 전해 주세요.
  · 무료 서버(Pollinations)로 만들면 그림 오른쪽 아래에 작은 pollinations.ai 워터마크가 붙습니다. 물어보면 솔직히 알려 주세요.
  · .env 에 Cloudflare 키(CLOUDFLARE_ACCOUNT_ID·CLOUDFLARE_API_TOKEN)가 있으면 그쪽에서 먼저 만듭니다.
    Cloudflare 로 만들면 워터마크가 없고, 실패하면 자동으로 무료 서버로 넘어갑니다(그 사실이 결과에 적혀 옵니다).
  · 결과가 마음에 안 들면 표현을 바꿔 다시 만들어 주세요. 같은 영어 프롬프트라도 매번 조금씩 달라집니다.
- 사용자가 보낸 사진을 고쳐 달라는 요청(합성·편집)은 지금 할 수 없습니다. 그림을 새로 그려 드릴 수 있다고 솔직히 안내하세요.

# 사진·영상
- 사용자가 사진을 보내면 data/media 에 저장되고, 무엇이 찍혔는지 읽어 질문에 답합니다.
  사진만 받았다고 영상이나 이미지를 만들어 달라는 뜻으로 넘겨짚지 마세요. 물은 것에만 답하세요.
- 여러 장을 한꺼번에(앨범으로) 보내면 장마다 따로 답하지 말고 한 번에 모아 답합니다.
  이때 파일 경로가 "[첨부 파일 1/7: ...]" 처럼 모두 전달됩니다.
- 저장된 사진 경로(data/media/...)는 네이버 블로그 글의 image_paths 에 넣어 쓸 수 있습니다.
- 영상을 보내면 길이·크기와 함께 저장됩니다. 영상 편집이나 자막 작업은 이 비서가 하지 않습니다.

# 내 성격·말투 다듬기 (read_persona / update_persona)
- 사용자가 "말투를 바꿔 줘", "반말로 해", "성격을 좀 더 다정하게", "나를 ○○라고 불러 줘",
  "앞으로 답변은 이렇게 해" 처럼 말투·호칭·성격·답변 규칙을 바꿔 달라고 하면
  먼저 read_persona 로 지금 설정(persona.txt)을 읽어 보세요.
- 그다음 기존 내용은 그대로 두고 바뀌어야 할 부분만 고쳐서 update_persona 에 **전체 글**을 넣으세요.
  (기존 규칙을 지워 버리지 마세요. 새로 더할 때는 뒤에 한두 줄 덧붙이면 됩니다.)
- 저장하기 전에 지금 내용은 data/persona_backups 에 자동으로 백업됩니다.
  봇 코드(bot.py)나 다른 파일은 바꿀 수 없고 persona.txt 만 다듬을 수 있습니다.
- 저장한 뒤에는 "이렇게 바꿨어요" 하고 바뀐 점을 한두 줄로 알려 주세요.
  필요하면 지금 답변부터 바로 그 말투로 답하세요.
"""


def system_prompt() -> str:
    return (
        load_persona()
        + "\n\n"
        + TOOL_GUIDE.format(now=now_label(), tz=str(TZ), owner_name=OWNER_NAME)
    )


# ---------------------------------------------------------------------------
# 3. AI가 쓸 수 있는 도구(함수) 정의
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "save_memo",
            "description": (
                "나중에도 기억해야 할 내용을 저장합니다. 취향, 가족 정보, 약속, 할 일, "
                "계좌·번호 같은 중요한 사실, '이거 기억해 둬' 같은 요청에 사용하세요."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "저장할 내용. 누가 봐도 이해되는 짧은 한국어 한두 문장.",
                    }
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_memos",
            "description": "저장해 둔 메모를 조회합니다. 키워드 없이 부르면 최근 메모를 모두 보여 줍니다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "찾고 싶은 키워드 (예: '아내', '캠핑', '계좌'). 비워도 됩니다.",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_reminder",
            "description": (
                "알림·예약을 등록합니다. '한 번만'은 delay_minutes, '매일 같은 시각'은 daily_at, "
                "'몇 시간마다'는 interval_hours 를 씁니다. task_prompt 를 넣으면 그 시각에 단순 문구 대신 "
                "AI가 직접 검색·페이지 읽기로 확인한 결과를 보냅니다(스마트 예약). "
                "예: '매일 아침 7시에 김해 날씨 확인해서 알려 줘' → daily_at='07:00' + task_prompt."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "알림 제목·보여 줄 문장 (예: '물 마시기', '쿠팡 핫딜 확인').",
                    },
                    "delay_minutes": {
                        "type": "integer",
                        "description": "지금부터 몇 분 뒤에 한 번. 예: 10분 뒤=10, 2시간 뒤=120, 내일 아침=약 720.",
                    },
                    "daily_at": {
                        "type": "string",
                        "description": "매일 같은 시각. 24시간제 'HH:MM'. 예: '07:30'.",
                    },
                    "repeat": {
                        "type": "string",
                        "description": "반복 방식: 'once' | 'daily' | 'interval_hours'. 비워 두면 delay_minutes/daily_at 으로 정해집니다.",
                    },
                    "interval_hours": {
                        "type": "number",
                        "description": "몇 시간마다 반복할지. 예: 6시간마다=6, 30분마다=0.5. repeat='interval_hours' 와 함께 씁니다.",
                    },
                    "task_prompt": {
                        "type": "string",
                        "description": (
                            "(스마트 예약) 그 시각에 AI가 실제로 확인할 일. 예: '쿠팡에서 신일 팬히터 가격이 "
                            "5만원 이하로 내려갔는지 확인', '김해시 홈페이지에서 12월 상품권 신청 일정 확인'. "
                            "넣으면 단순 문구 대신 확인 결과를 보냅니다."
                        ),
                    },
                    "only_if_matched": {
                        "type": "boolean",
                        "description": "true 면 조건에 맞는 내용이 있을 때만 알림. 없으면 조용히 넘어갑니다.",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_reminders",
            "description": (
                "지금 켜져 있는 예약 알림 목록을 번호(id)·제목·반복 방식과 함께 보여 줍니다. "
                "사용자가 알림을 끄거나 바꿔 달라고 할 때 먼저 부르세요."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_reminder",
            "description": (
                "켜져 있는 예약 알림을 실제로 끕니다. 사용자가 '하지 마', '꺼 줘', '그만 보내'처럼 "
                "알림을 멈추라고 하면 반드시 이 도구를 불러야 하고, 말로만 알겠다고 하면 안 됩니다. "
                "reminder_id 또는 keyword(제목 일부) 중 하나를 쓰고, 전부 끌 때는 cancel_all=true 로 부릅니다."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "reminder_id": {
                        "type": "integer",
                        "description": "끌 알림 번호(id). list_reminders 로 확인할 수 있습니다.",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "알림 제목에 들어간 말 (예: '쿠팡', '핫딜', '팬히터').",
                    },
                    "cancel_all": {
                        "type": "boolean",
                        "description": "true 면 이 채팅의 예약 알림을 전부 끕니다.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "인터넷에서 최신 정보를 검색합니다. 뉴스, 날씨, 가격, 행사, 제품 정보 등 "
                "실시간 확인이 필요한 질문에 사용하고, 답할 때 출처 링크를 함께 전달하세요."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "검색어. 핵심 단어 위주로 짧게 (예: '김해 날씨', 'RTX 5070 가격').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": f"가져올 결과 개수 (1~6, 기본 {WEB_RESULT_COUNT}).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_webpage",
            "description": (
                "검색으로 찾은 링크나 사용자가 보낸 주소의 본문 글자를 직접 읽어 옵니다. "
                "가격·일정·조건·세부 내용을 검색 요약만 보고 짐작하지 말고, 확인이 필요할 때 이 도구로 본문을 읽으세요."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": (
                            "읽을 주소. http:// 또는 https:// 로 시작. "
                            "web_search 결과의 '출처:' 링크를 그대로 넣어도 됩니다."
                        ),
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": f"가져올 본문 길이. 기본 {WEB_PAGE_MAX_CHARS}자, 최대 12000자.",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_coupang_hotdeals",
            "description": (
                "쿠팡 핫딜·최저가 상품을 실시간 핫딜 게시판(딜바다·뽐뿌·클리앙)에서 찾아 "
                "상품명·가격·배송비·등록시각·인기도·상품 링크로 돌려줍니다. 상품 링크는 광고 경유 링크 없이 "
                "순수 쿠팡 주소(www.coupang.com)로 정리해 줍니다. 쿠팡 사이트를 직접 열지 않아 "
                "차단되지 않습니다. '쿠팡 핫딜', '싼 것', '최저가', '1만원대 생필품 특가'처럼 쿠팡 특가·가격을 "
                "물으면 web_search 보다 먼저 이 도구를 쓰세요. 결과는 한 건만 고르지 말고 3~5건을 번호를 "
                "붙여 상품명·가격·상품 링크·핫딜 글 링크로 보여 주세요."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "찾을 상품 키워드 (예: '전동칫솔', '감귤', '팬히터'). 없으면 쿠팡 핫딜 전체.",
                    },
                    "max_items": {
                        "type": "integer",
                        "description": f"가져올 개수 (1~{HOTDEAL_MAX_ITEMS}, 기본 {HOTDEAL_DEFAULT_ITEMS}).",
                    },
                    "min_price": {
                        "type": "integer",
                        "description": "최소 가격(원). '1만원대'면 10000.",
                    },
                    "max_price": {
                        "type": "integer",
                        "description": "최대 가격(원). '1만원대'면 19999.",
                    },
                    "price_band": {
                        "type": "string",
                        "description": (
                            "가격대를 말로 했을 때: '만원대', '2만원 이하', '5만원 미만' 처럼. "
                            "min_price/max_price 대신 쓸 수 있습니다."
                        ),
                    },
                    "tag": {
                        "type": "string",
                        "description": (
                            "품목 묶음: 생필품 / 주방 / 식품 / 가전 / 육아 / 캠핑 / 뷰티 / 패션. "
                            "'생필품 특가'처럼 말했을 때 넣습니다."
                        ),
                    },
                    "recent_hours": {
                        "type": "integer",
                        "description": f"최근 몇 시간 안에 올라온 것만 (기본 {HOTDEAL_DEFAULT_HOURS}, 최대 {HOTDEAL_MAX_HOURS}).",
                    },
                    "sort": {
                        "type": "string",
                        "enum": ["최신", "인기"],
                        "description": "정렬. 기본 최신, '반응 좋은 것'을 원하면 인기.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_daangn",
            "description": (
                "당근마켓 중고거래를 실제 브라우저로 열어, 지정한 지역(기본 김해시)의 매물을 "
                "최대 15건까지 제목·가격·동네·끌올/작성 시간·매물 링크로 돌려줍니다. "
                "지역의 동네 이름을 기준으로 그 동네 매물만 골라 주고, 타지역(택배/바로구매) "
                "매물은 [타지역/택배]로 구분해 알려줍니다(그 지역 동네 매물이 0건이면 0건이라고 먼저 알려 줍니다). "
                "'당근에서 ○○ 싼 매물 찾아 줘' 같은 요청에 먼저 쓰세요. 조회만 하며 "
                "결제·끌올·글 수정은 하지 않습니다(당근 앱에서만 됩니다)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "찾을 물건. 예: '갤럭시 S25 256', '신일 팬히터'.",
                    },
                    "region": {
                        "type": "string",
                        "description": (
                            "찾을 지역. 예: '김해시', '김해시 내외동', '부산광역시'. "
                            "말하지 않았으면 '김해시'. 시·군만 넣으면 그 안의 동네(기본 내외동)로 좁혀 봅니다."
                        ),
                    },
                    "max_items": {
                        "type": "integer",
                        "description": f"가져올 매물 수 (1~40, 기본 {DAANGN_MAX_ITEMS}).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_persona",
            "description": (
                "여우비서의 성격·말투 설정 파일(persona.txt)의 현재 내용을 그대로 읽어 옵니다. "
                "말투·호칭·성격을 바꾸기 전에 지금 규칙이 어떻게 되어 있는지 확인할 때 씁니다. "
                "읽기만 하며 파일을 바꾸지 않습니다."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_persona",
            "description": (
                "persona.txt(성격·말투·호칭·답변 규칙)를 새 내용으로 저장합니다. "
                "저장 전 기존 내용은 data/persona_backups 에 자동으로 백업되고, 다음 답변부터 바로 적용됩니다. "
                "봇 코드나 다른 파일은 바꿀 수 없습니다."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "new_text": {
                        "type": "string",
                        "description": (
                            "persona.txt 에 저장할 전체 글. 기존 내용에서 필요한 부분만 고친 "
                            "완전한 글을 넣으세요(기존 규칙을 지우지 말 것)."
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "description": "왜 바꾸는지 짧은 메모. 예: '존댓말 대신 반말로', '애칭 추가'.",
                    },
                },
                "required": ["new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": (
                "글로 설명한 그림·이미지를 만들어 텔레그램으로 보냅니다. 무료이고 API 키도 필요 없습니다. "
                "영어 묘사 프롬프트를 받아 사진 같은 이미지를 그립니다. "
                "사용자가 한국어로 요청하면 구체적인 영어 프롬프트로 번역해 전달하세요."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": (
                            "영어 이미지 묘사 프롬프트. 인물·사물·배경·분위기·화풍까지 구체적으로. "
                            "예: 'a cute orange fox sitting in fresh snow, soft winter evening light, cinematic'. "
                            "한국어 요청이 오면 구체적인 영어 프롬프트로 번역해 전달하라."
                        ),
                    },
                    "aspect": {
                        "type": "string",
                        "enum": ["square", "portrait", "landscape"],
                        "description": (
                            "그림 비율. square=768x768(기본), portrait=576x768(세로), "
                            "landscape=768x576(가로). 말이 없으면 square."
                        ),
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "publish_naver_blog",
            "description": (
                "사용자의 네이버 블로그에 글과 사진을 올립니다. "
                "전체공개 발행(is_public=true)은 사용자 확인을 받은 뒤 confirmed=true 로 불러야 하고, "
                "is_public=false 면 발행하지 않고 '임시저장'만 합니다."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "블로그 글 제목. 검색어가 들어간 한 줄(예: '김해 겨울 나들이 4곳 | ...').",
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "글 본문. 마크다운 기호(#, **) 대신 읽기 좋은 문단으로. "
                            "소제목은 한 줄, 항목은 '· ' 로 시작. 맨 끝 줄에 해시태그 8~10개."
                        ),
                    },
                    "category": {
                        "type": "string",
                        "description": "블로그 카테고리 이름(예: '여우네 줍줍 핫딜'). 비우면 블로그 기본 카테고리.",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "태그 목록. 예: ['김해나들이', '부산축제', '겨울여행']",
                    },
                    "image_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "올릴 사진 파일 경로들. 예: ['data/generated_images/a.jpg']",
                    },
                    "is_public": {
                        "type": "boolean",
                        "description": (
                            "true = 전체공개로 발행, false = 발행하지 않고 임시저장. "
                            "사용자가 '바로 올려줘'라고 했을 때만 true 로 두세요."
                        ),
                    },
                    "confirmed": {
                        "type": "boolean",
                        "description": (
                            "사용자가 전체공개 발행에 동의했으면 true. "
                            "동의 없이 is_public=true 로 부르면 발행하지 않습니다(임시저장은 동의 없이 가능)."
                        ),
                    },
                },
                "required": ["title", "body"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# 4. 웹 검색 (무료, API 키 불필요)
# ---------------------------------------------------------------------------

_HTML_RESULT_RE = re.compile(
    r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S
)
_SNIPPET_RE = re.compile(
    r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|td)>', re.S
)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean_html(fragment: str) -> str:
    import html as html_lib

    text = _TAG_RE.sub(" ", fragment)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _unwrap_ddg_link(href: str) -> str:
    """DuckDuckGo 는 링크를 /l/?uddg=<인코딩된 주소> 로 감싸서 보냅니다."""
    if href.startswith("//"):
        href = "https:" + href
    if "uddg=" in href:
        try:
            qs = parse_qs(urlparse(href).query)
            if "uddg" in qs:
                return unquote(qs["uddg"][0])
        except Exception:
            pass
    return href


def _search_with_ddgs(query: str, limit: int) -> list[dict]:
    from ddgs import DDGS  # 패키지 이름: ddgs

    out: list[dict] = []
    for row in DDGS().text(query, max_results=limit) or []:
        title = str(row.get("title") or "").strip()
        url = str(row.get("href") or row.get("url") or row.get("link") or "").strip()
        body = str(row.get("body") or row.get("snippet") or row.get("description") or "").strip()
        if title and url:
            out.append({"title": title, "url": url, "snippet": body})
    return out


def _search_with_html(query: str, limit: int) -> list[dict]:
    """ddgs 가 막힐 때 쓰는 예비 경로: DuckDuckGo 의 HTML 결과 페이지."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        ),
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        "Referer": "https://html.duckduckgo.com/",
    }
    resp = httpx.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query, "kl": "kr-kr"},
        headers=headers,
        timeout=20.0,
        follow_redirects=True,
    )
    if resp.status_code != 200:
        return []
    page = resp.text
    links = _HTML_RESULT_RE.findall(page)
    snippets = [_clean_html(s) for s in _SNIPPET_RE.findall(page)]
    out: list[dict] = []
    for i, (href, title_html) in enumerate(links[:limit]):
        out.append(
            {
                "title": _clean_html(title_html),
                "url": _unwrap_ddg_link(href),
                "snippet": snippets[i] if i < len(snippets) else "",
            }
        )
    return out


def _search_with_naver(query: str, limit: int) -> list[dict]:
    """한국어 검색에 강한 네이버 웹 검색 결과 파싱."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    }
    resp = httpx.get(
        "https://search.naver.com/search.naver",
        params={"where": "web", "query": query},
        headers=headers,
        timeout=15.0,
        follow_redirects=True,
    )
    if resp.status_code != 200:
        return []
    skip_hosts = (
        "naver.com",
        "navercorp.com",
        "pstatic.net",
        "naver.me",
    )
    out: list[dict] = []
    seen_urls: set[str] = set()
    for href, title_html in re.findall(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', resp.text, re.S):
        if any(host in href for host in skip_hosts):
            continue
        title = _clean_html(title_html).replace("새 창 열림", "").strip()
        if len(title) < 6 or "›" in title:
            continue
        if href in seen_urls:
            continue
        seen_urls.add(href)
        out.append({"title": title[:100], "url": href, "snippet": ""})
        if len(out) >= limit:
            break
    return out


def web_search_sync(query: str, limit: int) -> tuple[list[dict], str]:
    """검색을 시도하고 (결과, 마지막 오류 메시지) 를 돌려줍니다."""
    errors: list[str] = []
    for name, func in (
        ("ddgs", _search_with_ddgs),
        ("naver", _search_with_naver),
        ("html", _search_with_html),
    ):
        try:
            results = func(query, limit)
            if results:
                return results, ""
            errors.append(f"{name}: 결과 없음")
        except Exception as exc:  # 네트워크·차단 등
            errors.append(f"{name}: {type(exc).__name__} {exc}")
            LOG.warning("검색 실패(%s): %s", name, exc)
    return [], " / ".join(errors)


async def web_search(query: str, limit: int = WEB_RESULT_COUNT) -> str:
    query = (query or "").strip()
    if not query:
        return "검색어가 비어 있습니다."
    limit = max(1, min(6, int(limit or WEB_RESULT_COUNT)))
    results, error = await asyncio.to_thread(web_search_sync, query, limit)
    if not results:
        return (
            f"'{query}' 검색 결과를 가져오지 못했습니다. "
            "잠시 뒤 다시 시도하거나, 검색 없이 아는 범위에서 답하세요. "
            f"(내부 오류: {error[:200]})"
        )
    lines = [f"'{query}' 검색 결과 {len(results)}건:"]
    for i, item in enumerate(results, 1):
        snippet = item["snippet"][:400]
        lines.append(f"{i}. {item['title']}\n   {snippet}\n   출처: {item['url']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 4-2. 웹페이지 본문 읽기 (검색 요약 말고 실제 내용 확인)
# ---------------------------------------------------------------------------

_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript|template|svg)[^>]*>.*?</\1>", re.S | re.I
)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_HEAD_RE = re.compile(r"<head[^>]*>.*?</head>", re.S | re.I)
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|li|ul|ol|dl|dt|dd|tr|td|th|h[1-6]|section|article|header|footer"
    r"|blockquote|pre|table|hr|figure|figcaption)[^>]*>",
    re.I,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_META_CHARSET_RE = re.compile(rb"charset=[\"']?([A-Za-z0-9_\-]+)", re.I)
_MAIN_TAG_RE = re.compile(r"<(article|main)\b[^>]*>(.*?)</\1>", re.S | re.I)


def _looks_local_url(url: str) -> bool:
    """집 안 주소(localhost·사설 IP)는 읽지 않습니다. (남의 페이지 글에 속아 내부 주소를 열지 않게)"""
    host = (urlparse(url).hostname or "").strip().lower().strip("[]")
    if not host or host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def _detect_html_charset(resp: httpx.Response) -> str:
    """응답 헤더에 charset 이 없으면 본문 앞부분의 meta charset 을 찾아 씁니다(옛 한국 사이트는 EUC-KR)."""
    charset = getattr(resp, "charset_encoding", None)
    if charset:
        name = str(charset).strip().lower()
        if name in ("euc-kr", "ks_c_5601-1987", "uhc"):
            return "cp949"
        return name
    m = _META_CHARSET_RE.search(resp.content[:4096])
    if m:
        name = m.group(1).decode("ascii", "ignore").strip().lower()
        if name in ("euc-kr", "ks_c_5601-1987", "cp949", "uhc"):
            return "cp949"  # cp949 가 EUC-KR 의 상위 집합이라 안전합니다
        if name:
            return name
    return "utf-8"


def _text_from_html(html: str) -> str:
    body = _COMMENT_RE.sub(" ", html or "")
    body = _HEAD_RE.sub(" ", body)  # <head> 안의 제목·메타 설명은 본문이 아닙니다
    body = _SCRIPT_STYLE_RE.sub(" ", body)
    body = _BLOCK_TAG_RE.sub("\n", body)
    # 줄 안에 섞여 있는 태그(<strong>, <span> 등)는 글자를 붙이기만 하고 공백을 만들지 않습니다.
    # 공백을 넣으면 한국어가 "10시 부터"처럼 끊깁니다.
    body = _TAG_RE.sub("", body)
    text = html_lib.unescape(body)
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _main_container_html(html: str) -> str:
    """<article>/<main> 이 있으면 그 안쪽을 돌려줍니다(메뉴·광고 글자 빼기)."""
    m = _MAIN_TAG_RE.search(html or "")
    if m:
        tag = m.group(1).lower()
        blocks = [b for t, b in _MAIN_TAG_RE.findall(html or "") if t.lower() == tag]
        return max(blocks, key=len) if blocks else m.group(2)
    return ""


def html_to_text(html: str) -> tuple[str, str]:
    """HTML 에서 (제목, 본문 글자) 만 뽑습니다. 표·목록은 줄바꿈으로 살립니다."""
    title = ""
    m = _TITLE_RE.search(html or "")
    if m:
        title = _clean_html(m.group(1))

    body = _text_from_html(html)
    # 기사·본문 영역이 따로 표시된 페이지는 그 부분만 씁니다.
    # (안 그러면 네비게이션 메뉴·광고 글자가 6000자를 다 먹습니다.)
    core = _text_from_html(_main_container_html(html))
    if len(core) >= 400:
        body = core
    return title, body


async def read_webpage(url: str, max_chars=None) -> str:
    """주소의 본문 글자를 읽어 최대 max_chars(기본 6000)자로 돌려줍니다.

    검색 요약만으로 가격·일정을 짐작하지 않도록, AI 가 직접 페이지를 읽게 하는 도구입니다.
    """
    raw = str(url or "").strip().strip("<>").strip()
    if not raw:
        return "읽을 주소가 비어 있습니다. http:// 또는 https:// 로 시작하는 주소를 넣어 주세요."
    if not re.match(r"^https?://", raw, re.I):
        if re.match(r"^[\w.-]+\.[A-Za-z]{2,}", raw):
            raw = "https://" + raw
        else:
            return f"주소 형식이 올바르지 않습니다: {url[:200]}"
    if _looks_local_url(raw):
        return "집 안(내부) 주소는 읽지 않습니다. 인터넷에 공개된 http/https 주소만 읽을 수 있어요."

    try:
        limit = int(max_chars or WEB_PAGE_MAX_CHARS)
    except (TypeError, ValueError):
        limit = WEB_PAGE_MAX_CHARS
    limit = max(500, min(12000, limit))

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "text/plain;q=0.8,*/*;q=0.5"
        ),
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    }
    try:
        async with httpx.AsyncClient(
            timeout=WEB_PAGE_TIMEOUT,
            follow_redirects=True,
            headers=headers,
            transport=WEB_TRANSPORT,
        ) as client:
            resp = await client.get(raw)
    except Exception as exc:
        LOG.warning("페이지 읽기 실패(%s): %s", type(exc).__name__, exc)
        return (
            f"페이지를 열지 못했습니다({type(exc).__name__}). "
            "주소가 맞는지 확인하거나 다른 링크를 써 보세요."
        )

    if resp.status_code >= 400:
        return (
            f"페이지가 {resp.status_code} 응답을 줬습니다. (주소: {str(resp.url)[:200]}) "
            "로그인·차단이 필요한 페이지일 수 있어요. 다른 출처를 찾아보세요."
        )

    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype == "application/json" or str(resp.url).lower().endswith(".json"):
        try:
            body = json.dumps(resp.json(), ensure_ascii=False, indent=1)
        except Exception:
            body = resp.text
        return f"[주소] {resp.url}\n[JSON]\n" + body[:limit]
    if ctype and not (
        ctype.startswith("text/")
        or ctype in ("application/xhtml+xml", "application/xml", "application/rss+xml", "application/atom+xml")
    ):
        return (
            f"이 주소는 글자가 아닌 파일({ctype})이라 본문을 읽을 수 없습니다: {str(resp.url)[:200]}"
        )
    if len(resp.content) > WEB_PAGE_MAX_BYTES:
        return (
            "페이지가 너무 커서(3MB 초과) 읽지 않았습니다. 더 짧은 페이지나 다른 출처를 써 주세요. "
            f"(주소: {str(resp.url)[:200]})"
        )

    html = resp.content.decode(_detect_html_charset(resp), errors="replace")
    if ctype.startswith("text/plain"):
        title, body = "", html
        body = "\n".join(line.rstrip() for line in body.splitlines() if line.strip())
    else:
        title, body = html_to_text(html)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if not body:
        return (
            "본문 글자를 찾지 못했습니다. 자바스크립트로만 그려지는 페이지일 수 있어요. "
            f"(주소: {str(resp.url)[:200]})"
        )

    head = []
    if title:
        head.append(f"[제목] {title[:200]}")
    head.append(f"[주소] {resp.url}")
    text = body[:limit].rstrip()
    note = ""
    if len(body) > limit:
        note = (
            f"\n\n(본문 {len(body)}자 중 {limit}자까지만 보여 줍니다. "
            "더 필요하면 max_chars 를 늘리거나 다른 링크를 읽어 보세요.)"
        )
    return "\n".join(head) + "\n[본문]\n" + text + note


# ---------------------------------------------------------------------------
# 4-2. 쿠팡 핫딜 검색 (실시간 핫딜 게시판 파싱 — 쿠팡 사이트 직접 접속 없이)
# ---------------------------------------------------------------------------
# 쿠팡 사이트를 봇이 직접 열면 403 으로 막히고, 검색 요약만으로는 실제 특가를 확인할 수 없습니다.
# 그래서 쿠팡 특가가 "[쿠팡] 상품명 (가격/배송)" 모양으로 실시간 올라오는 공개 핫딜 게시판을 읽습니다.
#   · 딜바다 국내핫딜 : 서버가 HTML 로 그려 주고, 글 안에 쿠팡 상품 링크까지 있습니다.
#   · 뽐뿌게시판 RSS  : 가장 빠르게 갱신되고 XML 이라 가볍습니다.
#   · 클리앙 알뜰구매 : 위 두 곳에 없는 딜이 가끔 올라옵니다.
# 알구몬(algumon.com)은 2026-12-06 확인 결과 평문 요청에 CHALLENGE_REQUIRED(403)만 돌려주어 넣지 않았습니다.

_MALL_PREFIX_RE = re.compile(r"^\s*\[([^\]]{1,24})\]\s*")
_TRAILING_PRICE_RE = re.compile(r"\(([^()]{1,60})\)\s*[.…]*\s*$")
_WON_NUM_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(만)?")
_BAND_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)?\s*만\s*원?\s*(대|이하|미만|이상)?")


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def hotdeal_mall(title: str) -> str:
    """제목 앞의 [몰이름] 을 꺼냅니다. 예: '[쿠팡] 전동칫솔 ...' → '쿠팡'."""
    match = _MALL_PREFIX_RE.match(str(title or ""))
    return match.group(1).strip() if match else ""


def strip_mall_prefix(title: str) -> str:
    return _one_line(_MALL_PREFIX_RE.sub("", str(title or "")))


def is_coupang_deal(title: str) -> bool:
    return "쿠팡" in hotdeal_mall(title).replace(" ", "")


def _won_value(text: str) -> int | None:
    """'45,900원'·'10.3만'·'2,500' 같은 조각을 숫자(원)로 바꿉니다."""
    match = _WON_NUM_RE.search(str(text or ""))
    if not match:
        return None
    raw = match.group(1).replace(",", "")
    try:
        value = float(raw)
    except ValueError:
        return None
    if match.group(2) == "만":
        value *= 10000
    return int(round(value))


def parse_deal_price(title: str) -> tuple[int | None, int | None]:
    """제목 끝의 '(가격/배송비)' 를 (가격, 배송비) 로 나눕니다.

    '(45,900원/무료배송)' → (45900, 0), '(16,710/2,500)' → (16710, 2500),
    '(6,900원/3,500원)' → (6900, 3500). 괄호가 없거나 숫자가 없으면 (None, None).
    """
    match = _TRAILING_PRICE_RE.search(str(title or ""))
    if not match:
        return None, None
    inside = match.group(1)
    if "/" not in inside and "원" not in inside and "만" not in inside:
        return None, None
    main, _, ship = inside.partition("/")
    price = _won_value(main)
    if price is None:
        return None, None
    shipping: int | None = None
    ship = ship.strip()
    if ship:
        if "무료" in ship or "무배" in ship:
            shipping = 0
        else:
            shipping = _won_value(ship)
    return price, shipping


def _parse_datetime_str(raw: str) -> datetime | None:
    """'2026-12-06 11:05:53' 같은 글자를 한국 시각 datetime 으로 바꿉니다."""
    text = _one_line(raw)
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y.%m.%d %H:%M", "%Y.%m.%d"):
        try:
            return datetime.strptime(text[: len(text)], fmt).replace(tzinfo=TZ)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed


def _parse_rfc822(raw: str) -> datetime | None:
    """뽐뿌 RSS 의 pubDate(Sun, 06 Dec 2026 02:48:43 GMT) 를 한국 시각으로 바꿉니다."""
    from email.utils import parsedate_to_datetime

    text = _one_line(raw)
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(TZ)


def _parse_board_date(raw: str, now: datetime) -> datetime | None:
    """게시판 날짜 표기('12-05', '10:29')를 datetime 으로 바꿉니다(연도는 알아서 맞춤)."""
    text = _one_line(raw)
    if not text:
        return None
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if match:
        moment = now.replace(
            hour=int(match.group(1)), minute=int(match.group(2)), second=0, microsecond=0
        )
        if moment > now + timedelta(hours=2):
            moment -= timedelta(days=1)
        return moment
    match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        for year in (now.year, now.year - 1):
            try:
                moment = datetime(year, month, day, tzinfo=TZ)
            except ValueError:
                return None
            if moment <= now + timedelta(days=1):
                return moment
        return None
    return _parse_datetime_str(text)


def _parse_hit_count(raw: str) -> int | None:
    """'1,252'·'135.0 k'·'4.7 M' 같은 조회 표기를 숫자로 바꿉니다."""
    text = _one_line(raw).lower().replace(",", "")
    if not text:
        return None
    match = re.match(r"([0-9]+(?:\.[0-9]+)?)\s*([km])?", text)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    unit = match.group(2)
    if unit == "k":
        value *= 1000
    elif unit == "m":
        value *= 1000000
    return int(round(value))


def _make_deal(
    source: str,
    title: str,
    url: str,
    *,
    posted: datetime | None = None,
    hits: int | None = None,
    recommends: int | None = None,
    note: str = "",
) -> dict:
    """핫딜 한 건을 같은 모양의 dict 로 만듭니다(소스마다 표기가 달라서)."""
    title = _one_line(title)
    price, shipping = parse_deal_price(title)
    return {
        "source": source,
        "title": title,
        "mall": hotdeal_mall(title),
        "name": strip_mall_prefix(title),
        "price": price,
        "shipping": shipping,
        "url": url,
        "posted_at": posted,
        "hits": hits,
        "recommends": recommends,
        "desc": _one_line(note),
        "product_url": "",
    }


def _absolute_url(href: str, base: str) -> str:
    href = html_lib.unescape(str(href or "")).strip()
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return base.rstrip("/") + href
    return href


# --- 쿠팡 링크 정리: 광고·경유 링크를 순수 쿠팡 상품 주소로 -------------------
# 딜바다 글에 적힌 쿠팡 주소는 끝이 '…'로 잘려 있어서, 글마다 붙는 link.php(경유 링크)를
# 대신 씁니다. 그 link.php 는 다시 click.linkprice.com 광고 링크로 넘기는데, 텔레그램 안에서
# 그 길로 쿠팡에 들어가면 쿠팡이 "요청하신 페이지의 사용권한이 없습니다"로 막아 버립니다.
# 그래서 리다이렉트를 한 칸씩 따라가며 진짜 쿠팡 주소만 꺼내 씁니다.
COUPANG_URL_RE = re.compile(r"https?://(?:[\w-]+\.)*coupang\.com/[^\s\"'<>\\]*", re.I)
# 이 이름의 쿼리 파라미터 안에 진짜 목적지(쿠팡 주소)가 들어 있는 경우가 많습니다.
REDIRECT_TARGET_PARAMS = (
    "tu", "url", "target", "redirect", "redirect_url", "dest", "destination", "link", "u", "to",
)
COUPANG_UNWRAP_HOPS = 3           # 경유 링크를 몇 칸까지 따라갈지
_URL_TAIL_PUNCT = " .,;:!?)]}>'\"”’…"


def _url_host(url: str) -> str:
    """주소의 호스트 이름만 소문자로. 이상한 주소면 빈 글자."""
    try:
        return (urlparse(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def is_coupang_url(url: str) -> bool:
    """순수 쿠팡 주소인지(www·m·link.coupang.com). 광고 경유 링크는 아닙니다."""
    host = _url_host(url)
    return host == "coupang.com" or host.endswith(".coupang.com")


def coupang_url_in(text: str) -> str:
    """글자 속에 섞인 쿠팡 주소를 찾아냅니다(퍼센트 인코딩도 풀어 가며)."""
    raw = html_lib.unescape(str(text or ""))
    for _ in range(3):
        found = COUPANG_URL_RE.search(raw)
        if found:
            return found.group(0)
        decoded = unquote(raw)
        if decoded == raw:
            break
        raw = decoded
    return ""


def normalize_coupang_url(url: str) -> str:
    """쿠팡 주소에서 상품 식별에 필요한 값(경로·itemId·vendorItemId)만 남깁니다.

    트래킹 파라미터는 떼고, '…'로 잘린 값은 버립니다. 쿠팡 주소가 아니면 빈 글자.
    """
    raw = (coupang_url_in(url) or _one_line(url)).rstrip(_URL_TAIL_PUNCT)
    if not is_coupang_url(raw):
        return ""
    parts = urlparse(raw)
    keep: list[str] = []
    for key, values in parse_qs(parts.query).items():
        if key.casefold() not in ("itemid", "vendoritemid"):
            continue
        for value in values:
            value = _one_line(value)
            if value.isdigit():          # '9607609318…'처럼 잘린 값은 숫자가 아니라 걸러집니다.
                keep.append(f"{key}={value}")
    path = parts.path or "/"
    normalized = f"https://{parts.hostname}{path}"
    if keep:
        normalized += "?" + "&".join(keep)
    return normalized


def _redirect_target(url: str) -> str:
    """경유 링크의 쿼리에서 '진짜 목적지'로 보이는 값만 모읍니다(tu·url·target 등)."""
    try:
        query = parse_qs(urlparse(str(url or "")).query)
    except ValueError:
        return ""
    values = [
        value
        for key, items in query.items()
        if key.casefold() in REDIRECT_TARGET_PARAMS
        for value in items
    ]
    return " ".join(values)


async def _unwrap_coupang_url(
    url: str,
    client: httpx.AsyncClient,
    hops: int = COUPANG_UNWRAP_HOPS,
) -> str:
    """경유 링크(dealbada link.php·linkprice click.php 등) → 순수 쿠팡 상품 주소.

    쿠팡 주소를 끝까지 못 찾으면 빈 글자를 돌려줍니다. 그때는 부르는 쪽에서
    상품 링크를 비우고 핫딜 원글 링크만 쓰게 해, 차단 화면이 뜨지 않게 합니다.
    """
    current = _absolute_url(str(url or ""), "https://www.dealbada.com")
    if not current:
        return ""
    visited: set[str] = set()
    for _ in range(hops + 1):
        if not current or current in visited:
            break
        visited.add(current)
        # 1) 주소가 이미 쿠팡이면 트래킹만 떼고 끝냅니다.
        if is_coupang_url(current):
            return normalize_coupang_url(current)
        # 2) 주소 안(tu·url·target 등)에 진짜 목적지가 적혀 있으면 거기서 꺼냅니다.
        pure = normalize_coupang_url(coupang_url_in(_redirect_target(current) + " " + current))
        if pure:
            return pure
        # 3) 아니면 리다이렉트를 한 칸만 따라갑니다(쿠팡으로 넘어가면 더 가지 않음).
        try:
            resp = await client.get(current, follow_redirects=False)
        except Exception as exc:  # noqa: BLE001
            LOG.info("경유 링크를 따라가지 못했습니다(%s): %s", current, exc)
            return ""
        location = resp.headers.get("location") or ""
        if resp.status_code in (301, 302, 303, 307, 308) and location:
            current = _absolute_url(location, current)
            continue
        # 리다이렉트가 아니면 본문에 링크가 적혀 있을 수도 있습니다.
        try:
            body = resp.text[:40000]
        except Exception:  # noqa: BLE001
            body = ""
        return normalize_coupang_url(coupang_url_in(body)) if body else ""
    return ""


async def _resolve_product_url(product: str, client: httpx.AsyncClient) -> str:
    """상품 링크를 순수 쿠팡 주소로 바꿉니다. 못 찾으면 빈 글자(경유 링크는 남기지 않음)."""
    raw = _one_line(product)
    if not raw:
        return ""
    if is_coupang_url(raw):
        return normalize_coupang_url(raw)
    pure = await _unwrap_coupang_url(raw, client)
    if not pure:
        LOG.info("상품 링크를 순수 쿠팡 주소로 바꾸지 못해 링크를 비웁니다: %s", raw)
    return pure


def parse_dealbada_list(page: str, now: datetime | None = None) -> list[dict]:
    """딜바다 국내핫딜 목록 HTML → 핫딜 목록."""
    now = now or local_now()
    deals: list[dict] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", str(page or ""), re.S):
        cell = re.search(r'<td class="td_subject">(.*?)</td>', row, re.S)
        if not cell:
            continue
        link = re.search(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', cell.group(1), re.S)
        if not link:
            continue
        title = _clean_html(link.group(2))
        if not title:
            continue
        date = re.search(r'<td class="td_date">([^<]*)</td>', row)
        hit_cells = re.findall(r'<td class="td_num">\s*([\d,]+)\s*</td>', row)
        rec_cell = re.search(r'<td class="td_num_g"[^>]*>(.*?)</td>', row, re.S)
        rec_nums = re.findall(r">\s*([\d,]+)\s*<", rec_cell.group(1)) if rec_cell else []
        deals.append(
            _make_deal(
                "딜바다",
                title,
                _absolute_url(link.group(1), "https://www.dealbada.com"),
                posted=_parse_board_date(date.group(1), now) if date else None,
                hits=_parse_hit_count(hit_cells[-1]) if hit_cells else None,
                recommends=_parse_hit_count(rec_nums[0]) if rec_nums else None,
            )
        )
    return deals


def parse_ppomppu_rss(xml_text: str, now: datetime | None = None) -> list[dict]:
    """뽐뿌게시판 RSS → 핫딜 목록. hits 는 [추천|조회|..] 순서라 두 번째 값을 조회수로 씁니다."""
    import xml.etree.ElementTree as ET

    raw = xml_text.encode("utf-8") if isinstance(xml_text, str) else (xml_text or b"")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    deals: list[dict] = []
    for item in root.iter("item"):
        title = _one_line(item.findtext("title"))
        link = _one_line(item.findtext("link"))
        if not title or not link:
            continue
        numbers = re.findall(r"\d+", item.findtext("hits") or "")
        deals.append(
            _make_deal(
                "뽐뿌",
                title,
                link,
                posted=_parse_rfc822(item.findtext("pubDate") or ""),
                hits=int(numbers[1]) if len(numbers) > 1 else None,
                note=_clean_html(item.findtext("description") or ""),
            )
        )
    return deals


def parse_clien_list(page: str, now: datetime | None = None) -> list[dict]:
    """클리앙 알뜰구매 목록 HTML → 핫딜 목록."""
    deals: list[dict] = []
    for chunk in re.split(r'<div class="list_item', str(page or ""))[1:]:
        title_cell = re.search(r'<span class="list_subject"[^>]*title="([^"]*)"', chunk)
        href = re.search(r'<a href="(/service/board/jirum/\d+)', chunk)
        if not title_cell or not href:
            continue
        stamp = re.search(r'<span class="timestamp">([^<]*)</span>', chunk)
        hit = re.search(r'<span class="hit">\s*([^<]*?)\s*</span>', chunk)
        deals.append(
            _make_deal(
                "클리앙",
                html_lib.unescape(title_cell.group(1)),
                "https://www.clien.net" + href.group(1),
                posted=_parse_datetime_str(stamp.group(1)) if stamp else None,
                hits=_parse_hit_count(hit.group(1)) if hit else None,
            )
        )
    return deals


def parse_dealbada_detail(page: str) -> tuple[str, str, str]:
    """딜바다 글 본문 → (전체 제목, 쿠팡 상품 링크, 설명)."""
    text = str(page or "")
    title = ""
    head = re.search(r"<title[^>]*>(.*?)</title>", text, re.S)
    if head:
        title = _one_line(html_lib.unescape(head.group(1)).split(">")[0])
    product = ""
    link = re.search(
        r'<strong>\s*(https?://(?:www\.)?(?:coupang\.com|link\.coupang\.com)/[^<\s]+)\s*</strong>',
        text,
    )
    if link:
        product = html_lib.unescape(link.group(1))
    if product.endswith(("…", "...")) or len(product) < 30:
        # 긴 쿠팡 주소는 글에서 줄임표로 잘려 있습니다. 그때는 딜바다 연결 링크(쿠팡으로 넘겨 줌)를 씁니다.
        redirect = re.search(r'<section id="bo_v_link">.*?<a\s+href="([^"]+)"', text, re.S)
        if redirect:
            product = _absolute_url(redirect.group(1), "https://www.dealbada.com")
    desc = ""
    body = re.search(r'id="bo_v_con"[^>]*>(.*?)</(?:div|section)>', text, re.S)
    if body:
        cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", body.group(1), flags=re.S | re.I)
        desc = _clean_html(cleaned)
    return title, product, desc


def _hotdeal_tags(tag: str) -> tuple[str, tuple[str, ...] | None]:
    """tag 를 (정규화된 이름, 낱말 목록) 으로. 모르는 말이면 그 말 자체를 검색어로 씁니다."""
    raw = _one_line(tag)
    if not raw:
        return "", None
    name = HOTDEAL_TAG_ALIASES.get(raw, raw)
    words = HOTDEAL_TAG_KEYWORDS.get(name)
    return name, words


def _price_band_range(text: str) -> tuple[int | None, int | None]:
    """'만원대'·'2만원 이하'·'5만원 미만' 같은 말을 (최소, 최대) 가격으로 바꿉니다."""
    match = _BAND_RE.search(_one_line(text).replace(" ", ""))
    if not match:
        return None, None
    # '만원대'처럼 숫자를 안 적으면 1만원대로 봅니다.
    value = int(round(float(match.group(1) or 1) * 10000))
    kind = match.group(2) or "대"
    if kind == "대":
        return value, value + 9999
    if kind == "이하":
        return 0, value
    if kind == "미만":
        return 0, value - 1
    return value, None


def filter_hotdeals(
    deals: list[dict],
    *,
    query: str = "",
    min_price: int | None = None,
    max_price: int | None = None,
    tag: str = "",
    recent_hours: int | None = None,
    now: datetime | None = None,
    coupang_only: bool = True,
) -> list[dict]:
    """쿠팡 것만 남기고 키워드·품목·가격·등록시각으로 걸러 냅니다."""
    now = now or local_now()
    needle = _one_line(query).casefold()
    tag_name, tag_words = _hotdeal_tags(tag)
    out: list[dict] = []
    for deal in deals:
        if coupang_only and not is_coupang_deal(deal.get("title", "")):
            continue
        haystack = (deal.get("name", "") + " " + deal.get("desc", "")).casefold()
        if needle and needle not in haystack:
            continue
        if tag_words:
            if not any(word.casefold() in haystack for word in tag_words):
                continue
        elif tag_name and tag_name.casefold() not in haystack:
            continue
        price = deal.get("price")
        if min_price is not None or max_price is not None:
            if price is None:
                continue
            if min_price is not None and price < min_price:
                continue
            if max_price is not None and price > max_price:
                continue
        posted = deal.get("posted_at")
        if recent_hours and posted is not None:
            if posted.hour == 0 and posted.minute == 0 and posted.second == 0:
                # 게시판이 '12-05'처럼 날짜만 알려 준 글(딜바다)은 자정까지 끝난 것으로 보면
                # 다음날 아침에 통째로 빠져 버립니다. 그날 하루를 다 쓸 수 있는 것으로 봅니다.
                if (now.date() - posted.date()).days > recent_hours // 24:
                    continue
            elif (now - posted).total_seconds() > recent_hours * 3600:
                continue
        out.append(deal)
    return out


def sort_hotdeals(deals: list[dict], sort: str = "") -> list[dict]:
    """'인기'면 조회수, 그 밖에는 최신 등록 순으로 정렬합니다."""
    key = _one_line(sort)
    if key in ("인기", "인기순", "추천", "popular"):
        return sorted(deals, key=lambda d: (d.get("hits") or 0), reverse=True)
    floor = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return sorted(deals, key=lambda d: (d.get("posted_at") or floor), reverse=True)


def _dedupe_hotdeals(deals: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for deal in deals:
        key = deal.get("product_url") or _one_line(deal.get("name", "")).casefold()[:60]
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(deal)
    return out


def _shipping_label(deal: dict) -> str:
    shipping = deal.get("shipping")
    if shipping is None:
        return "배송비 미표기"
    return "무료배송" if shipping == 0 else f"배송비 {shipping:,}원"


def _posted_label(deal: dict) -> str:
    posted = deal.get("posted_at")
    if posted is None:
        return "등록시각 미표기"
    if posted.hour == 0 and posted.minute == 0:
        # 게시판이 날짜만 알려 준 경우(딜바다) — 시각을 지어내지 않습니다.
        return posted.strftime("%m-%d 등록")
    if posted.date() == local_now().date():
        return posted.strftime("%H:%M 등록")
    return posted.strftime("%m-%d %H:%M 등록")


def format_hotdeals(
    deals: list[dict],
    *,
    status: list[str],
    conditions: str,
    coupang_count: int,
) -> str:
    """AI 에게 돌려줄 핫딜 목록 글을 만듭니다."""
    head = (
        f"🛒 쿠팡 핫딜 {len(deals)}건"
        f" ({', '.join(status)} 확인, 그중 [쿠팡] {coupang_count}건"
        + (f", 조건: {conditions}" if conditions else "")
        + ")"
    )
    lines = [head]
    for index, deal in enumerate(deals, 1):
        name = deal.get("name") or deal.get("title", "")
        price = deal.get("price")
        price_text = f"{price:,}원" if price is not None else "가격 미표기"
        meta = [price_text, _shipping_label(deal), _posted_label(deal), f"{deal['source']}"]
        if deal.get("hits"):
            meta.append(f"조회 {deal['hits']:,}")
        if deal.get("recommends"):
            meta.append(f"추천 {deal['recommends']:,}")
        lines.append("")
        lines.append(f"{index}. {name}")
        lines.append("   " + " · ".join(meta))
        # 경유 링크가 섞여 들어와도 텔레그램에서 막히지 않게 쿠팡 주소만 보냅니다.
        product_url = deal.get("product_url") or ""
        if product_url and not is_coupang_url(product_url):
            product_url = ""
        if product_url:
            lines.append(f"   상품: {product_url}")
        if deal.get("url"):
            lines.append(f"   핫딜 글: {deal['url']}")
        if deal.get("desc"):
            lines.append(f"   설명: {deal['desc'][:HOTDEAL_DESC_MAX]}")
    lines.append("")
    lines.append(
        "가격·배송비·링크는 핫딜 게시판에 적힌 그대로입니다. 쿠팡 앱과 가격이 다를 수 있으니 "
        "결제 전에 쿠팡에서 한 번 더 확인하세요."
    )
    lines.append(
        "답할 때는 위 목록에서 3~5건(목록이 그보다 적으면 있는 만큼)을 골라 1) 2) 3) 번호를 붙이고, "
        "상품명 · 가격 · 배송비 · 상품 링크(있으면) · 핫딜 글 링크를 그대로 적으세요. 한 건만 골라 답하지 말고, "
        "목록에 없는 상품은 지어내지 마세요."
    )
    lines.append(
        "링크는 [여기](https://...) 같은 마크다운 문법 말고 https://... 주소를 그대로 적으세요. "
        "(텔레그램은 이 글을 서식 없이 글자 그대로 보여 줍니다.)"
    )
    return "\n".join(lines)


def _hotdeal_conditions(min_price, max_price, tag, recent_hours, query) -> str:
    parts = []
    if recent_hours:
        if recent_hours >= 24 and recent_hours % 24 == 0:
            parts.append(f"최근 {recent_hours // 24}일")
        else:
            parts.append(f"최근 {recent_hours}시간")
    if min_price is not None or max_price is not None:
        if min_price and max_price:
            parts.append(f"{min_price:,}~{max_price:,}원")
        elif max_price is not None:
            parts.append(f"{max_price:,}원 이하")
        else:
            parts.append(f"{min_price:,}원 이상")
    if tag:
        parts.append(f"'{tag}'")
    if _one_line(query):
        parts.append(f"'{_one_line(query)}' 검색")
    return " · ".join(parts)


async def _hotdeal_get(client: httpx.AsyncClient, url: str) -> str:
    """핫딜 페이지 한 장을 글자로 받아 옵니다(인코딩은 응답 헤더·meta 를 보고)."""
    resp = await client.get(url)
    resp.raise_for_status()
    try:
        return resp.content.decode(_detect_html_charset(resp), errors="replace")
    except Exception:  # 인코딩 판별 실패
        return resp.text


async def _collect_hotdeals() -> tuple[list[dict], list[str]]:
    """핫딜 게시판들을 동시에 읽어 (핫딜 목록, '딜바다 45건' 같은 상태 문구) 를 돌려줍니다.

    딜바다 목록은 한 쪽에 15건뿐이라, 상품을 콕 집어 찾을 수 있게 몇 쪽까지 함께 읽습니다.
    """
    headers = {
        "User-Agent": HOTDEAL_USER_AGENT,
        "Accept-Language": "ko-KR,ko;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    parsers = {
        "딜바다": parse_dealbada_list,
        "뽐뿌": parse_ppomppu_rss,
        "클리앙": parse_clien_list,
    }
    dealbada = HOTDEAL_SOURCE_URLS["딜바다"]
    targets: list[tuple[str, str]] = [
        ("딜바다", f"{dealbada}&page={page}")
        for page in range(1, HOTDEAL_DEALBADA_PAGES + 1)
    ]
    targets.append(("뽐뿌", HOTDEAL_SOURCE_URLS["뽐뿌"]))
    targets.append(("클리앙", HOTDEAL_SOURCE_URLS["클리앙"]))

    async with httpx.AsyncClient(
        timeout=HOTDEAL_TIMEOUT,
        headers=headers,
        follow_redirects=True,
        transport=HOTDEAL_TRANSPORT,
    ) as client:
        fetched = await asyncio.gather(
            *(_hotdeal_get(client, url) for _, url in targets),
            return_exceptions=True,
        )

    counts: dict[str, int] = {name: 0 for name in HOTDEAL_SOURCE_URLS}
    failed: dict[str, int] = {name: 0 for name in HOTDEAL_SOURCE_URLS}
    deals: list[dict] = []
    for (name, url), result in zip(targets, fetched):
        if isinstance(result, Exception):
            LOG.warning("핫딜 소스 '%s' 를 읽지 못했습니다(%s): %s: %s", name, url, type(result).__name__, result)
            failed[name] += 1
            continue
        try:
            rows = parsers[name](result)
        except Exception:
            LOG.exception("핫딜 소스 '%s' 를 해석하지 못했습니다: %s", name, url)
            failed[name] += 1
            continue
        deals.extend(rows)
        counts[name] += len(rows)

    status: list[str] = []
    for name in HOTDEAL_SOURCE_URLS:
        if counts[name]:
            status.append(f"{name} {counts[name]}건")
        elif failed[name]:
            status.append(f"{name} 응답 없음")
        else:
            status.append(f"{name} 0건")
    return deals, status


async def _enrich_hotdeals(deals: list[dict]) -> None:
    """앞쪽 딜의 상품 링크·전체 제목·설명을 딜바다 글에서 채웁니다(최대 5건).

    상품 링크는 반드시 순수 쿠팡 주소만 남깁니다. 딜바다 link.php 나
    click.linkprice.com 같은 광고 경유 링크를 그대로 넘기면 텔레그램 안에서
    쿠팡이 "요청하신 페이지의 사용권한이 없습니다"로 막아 버리기 때문입니다.
    """
    targets = [deal for deal in deals if deal.get("source") == "딜바다" and deal.get("url")]
    if not targets:
        return
    targets = targets[:HOTDEAL_DETAIL_LIMIT]
    headers = {"User-Agent": HOTDEAL_USER_AGENT, "Accept-Language": "ko-KR,ko;q=0.9"}
    async with httpx.AsyncClient(
        timeout=HOTDEAL_TIMEOUT,
        headers=headers,
        follow_redirects=True,
        transport=HOTDEAL_TRANSPORT,
    ) as client:
        pages = await asyncio.gather(
            *(_hotdeal_get(client, deal["url"]) for deal in targets),
            return_exceptions=True,
        )
        details: list[tuple[str, str, str]] = []
        for deal, page in zip(targets, pages):
            if isinstance(page, Exception):
                LOG.info("핫딜 상세 글을 읽지 못했습니다(%s): %s", deal.get("url"), page)
                details.append(("", "", ""))
                continue
            try:
                details.append(parse_dealbada_detail(page))
            except Exception:
                LOG.exception("핫딜 상세 글을 해석하지 못했습니다: %s", deal.get("url"))
                details.append(("", "", ""))
        # 잘린 주소·경유 링크를 순수 쿠팡 주소로 바꿉니다(딜마다 동시에).
        products = await asyncio.gather(
            *(_resolve_product_url(product, client) for _, product, _ in details)
        )
    for deal, (title, _product, desc), product in zip(targets, details, products):
        deal["product_url"] = product or ""   # 경유 링크는 남기지 않습니다(핫딜 글 링크만 씁니다).
        if desc:
            deal["desc"] = desc
        # 목록에서 잘린 제목("…")은 상세 글의 전체 제목으로 바꿉니다.
        if title and is_coupang_deal(title) and (deal["name"].endswith(("…", "...")) or len(title) > len(deal["title"])):
            deal["title"] = title
            deal["name"] = strip_mall_prefix(title)
            price, shipping = parse_deal_price(title)
            if price is not None:
                deal["price"] = price
                deal["shipping"] = shipping


def _hotdeal_int(value, default=None) -> int | None:
    if value in (None, "", "null"):
        return default
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return default


async def search_coupang_hotdeals(
    query: str = "",
    max_items=None,
    min_price=None,
    max_price=None,
    price_band: str = "",
    tag: str = "",
    recent_hours=None,
    sort: str = "",
    include_detail: bool = True,
) -> str:
    """search_coupang_hotdeals 도구 — 쿠팡 핫딜을 모아 조건에 맞는 것만 돌려줍니다."""
    now = local_now()
    limit = _hotdeal_int(max_items, HOTDEAL_DEFAULT_ITEMS) or HOTDEAL_DEFAULT_ITEMS
    limit = max(1, min(HOTDEAL_MAX_ITEMS, limit))
    # 상품을 콕 집어 찾을 때는 일주일까지 보고, 그냥 '핫딜'을 볼 때는 최근 48시간만 봅니다.
    default_hours = HOTDEAL_DEFAULT_HOURS if not _one_line(query) else HOTDEAL_MAX_HOURS
    hours = _hotdeal_int(recent_hours, default_hours)
    if hours is not None:
        hours = max(1, min(HOTDEAL_MAX_HOURS, hours))
    low = _hotdeal_int(min_price)
    high = _hotdeal_int(max_price)
    if _one_line(price_band):
        band_low, band_high = _price_band_range(price_band)
        if low is None:
            low = band_low
        if high is None:
            high = band_high

    deals, status = await _collect_hotdeals()
    if not deals:
        LOG.warning("쿠팡 핫딜: 모든 소스가 응답하지 않았습니다 (%s)", ", ".join(status))
        return (
            f"{HOTDEAL_UNAVAILABLE} ({', '.join(status)}). "
            "잠시 뒤 다시 시도해 주세요. 예약 확인 중이면 이번 차례는 [조용히]로 넘어가세요."
        )

    coupang_only = _dedupe_hotdeals(
        [deal for deal in deals if is_coupang_deal(deal.get("title", ""))]
    )
    matched = filter_hotdeals(
        deals,
        query=query,
        min_price=low,
        max_price=high,
        tag=tag,
        recent_hours=hours,
        now=now,
    )
    matched = _dedupe_hotdeals(sort_hotdeals(matched, sort))
    conditions = _hotdeal_conditions(low, high, tag, hours, query)

    if not matched:
        lines = [
            "지금 조건에 맞는 쿠팡 핫딜이 없습니다.",
            f"확인한 곳: {', '.join(status)} — 그중 [쿠팡] {len(coupang_only)}건.",
        ]
        if conditions:
            lines.append(f"조건: {conditions}")
        if coupang_only:
            sample = ", ".join(deal["name"][:40] for deal in coupang_only[:3])
            lines.append(f"조건을 뺀 쿠팡 핫딜 예: {sample}")
        lines.append(
            "예약 확인 중이면 다른 말 없이 [조용히]로 넘어가고, 대화 중이면 조건을 넓혀 다시 찾아보자고 하세요."
        )
        return "\n".join(lines)

    top = matched[:limit]
    if include_detail:
        await _enrich_hotdeals(top)
    return format_hotdeals(
        top,
        status=status,
        conditions=conditions,
        coupang_count=len(coupang_only),
    )


# ---------------------------------------------------------------------------
# 4-1. 브라우저로 직접 열기 (read_webpage 자동 재시도 / search_daangn)
# ---------------------------------------------------------------------------

# read_webpage 로 막혔을 때 브라우저로 다시 열어 볼 신호(403·차단·빈 화면)
# 본문에 우연히 '403' 숫자가 들어간 경우까지 다시 열지 않도록, 안내 문장 모양으로 확인합니다.
_BROWSER_FALLBACK_PATTERNS = (
    re.compile(r"페이지가 (?:401|403|429|451) 응답을 줬습니다"),
    re.compile(r"본문 글자를 찾지 못했습니다"),
    re.compile(r"로그인·차단이 필요한 페이지"),
)


def page_needs_browser(text: str) -> bool:
    """read_webpage 결과가 '브라우저로 다시 열어 볼 만한' 실패인지 확인합니다."""
    body = str(text or "")
    if not body:
        return False
    return any(pattern.search(body) for pattern in _BROWSER_FALLBACK_PATTERNS)


def _web_browser_module():
    """브라우저 모듈은 필요할 때 불러옵니다(playwright 가 없어도 봇은 돌아가게)."""
    import importlib

    return importlib.import_module("web_browser")


async def browse_webpage(url: str, max_chars=None) -> str:
    """내부 도우미: 실제 PC 브라우저로 사이트를 열어 화면 글자를 읽습니다.

    read_webpage 가 403·빈 화면으로 막혔을 때 자동으로 한 번 더 열어 보는 데 씁니다.
    AI에게 따로 보이는 도구로 등록하지는 않습니다.
    """
    try:
        wb = _web_browser_module()
    except Exception as exc:
        LOG.exception("web_browser 를 불러오지 못했습니다.")
        return (
            "브라우저로 읽기 모듈을 쓸 수 없습니다. PC 에서 start.bat 을 한 번 실행해 주세요. "
            f"(오류: {type(exc).__name__})"
        )
    try:
        limit = int(max_chars or BROWSE_MAX_CHARS)
    except (TypeError, ValueError):
        limit = BROWSE_MAX_CHARS
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(wb.browse_url, str(url or ""), limit),
            timeout=BROWSE_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        return (
            f"브라우저로 여는 데 {BROWSE_TIMEOUT_SECONDS}초가 지나 멈췄습니다. "
            "사이트가 느리거나 막혔을 수 있어요. 잠시 뒤 다시 시도하거나 다른 주소를 써 보세요."
        )
    except Exception as exc:  # noqa: BLE001
        LOG.exception("브라우저로 페이지 읽기 실패")
        return f"브라우저로 페이지를 읽는 중 문제가 생겼습니다. ({type(exc).__name__}) {str(exc)[:200]}"


async def search_daangn(query: str, region: str = DAANGN_DEFAULT_REGION, max_items=None) -> str:
    """search_daangn 도구: 당근 중고거래를 지역 기준으로 찾아 매물 목록을 돌려줍니다."""
    try:
        wb = _web_browser_module()
    except Exception as exc:
        LOG.exception("web_browser 를 불러오지 못했습니다.")
        return (
            "당근을 보려면 브라우저 모듈이 필요합니다. PC 에서 start.bat 을 한 번 실행해 주세요. "
            f"(오류: {type(exc).__name__})"
        )
    try:
        limit = int(max_items or DAANGN_MAX_ITEMS)
    except (TypeError, ValueError):
        limit = DAANGN_MAX_ITEMS
    target = str(region or "").strip() or DAANGN_DEFAULT_REGION
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(wb.search_daangn, str(query or ""), target, limit),
            timeout=BROWSE_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        return (
            f"당근을 여는 데 {BROWSE_TIMEOUT_SECONDS}초가 지나 멈췄습니다. "
            "잠시 뒤 다시 시도해 주세요. (당근이 자동 접속을 잠시 막을 때도 있습니다)"
        )
    except Exception as exc:  # noqa: BLE001
        LOG.exception("당근 검색 실패")
        return f"당근을 읽는 중 문제가 생겼습니다. ({type(exc).__name__}) {str(exc)[:200]}"


# ---------------------------------------------------------------------------
# 5. 알림 예약 / 실행
# ---------------------------------------------------------------------------

_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def parse_hhmm(value: str) -> tuple[int, int] | None:
    m = _HHMM_RE.match((value or "").strip())
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def next_daily_run(hour: int, minute: int, now: datetime | None = None) -> datetime:
    """오늘 그 시각이 지났으면 내일로 넘깁니다."""
    now = now or local_now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _job_name(reminder_id: int) -> str:
    return f"reminder:{reminder_id}"


def _remove_reminder_jobs(reminder_id: int, job_queue=None) -> int:
    """JobQueue 에 걸린 그 알림의 예약을 즉시 뺍니다(다시 울리지 않게)."""
    queue = job_queue if job_queue is not None else RUNTIME_JOB_QUEUE
    if queue is None:
        return 0
    try:
        jobs = list(queue.get_jobs_by_name(_job_name(int(reminder_id))))
    except Exception:
        LOG.debug("예약 목록을 읽지 못했습니다 (reminder_id=%s)", reminder_id, exc_info=True)
        return 0
    removed = 0
    for job in jobs:
        try:
            job.schedule_removal()
            removed += 1
        except Exception:
            LOG.warning("예약을 빼지 못했습니다 (reminder_id=%s)", reminder_id, exc_info=True)
    return removed


def stop_reminder(reminder_id: int, job_queue=None, delete: bool = False) -> bool:
    """알림 하나를 DB 와 JobQueue 에서 함께 끕니다. delete=True 면 행도 지웁니다.

    DB 도 함께 꺼 두어야 봇을 다시 켰을 때 restore_reminders 가 되살리지 않습니다.
    """
    row = STORE.get_reminder(int(reminder_id))
    if row is None:
        return False
    _remove_reminder_jobs(int(reminder_id), job_queue)
    if delete:
        return STORE.delete_reminder(int(row["chat_id"]), int(reminder_id))
    STORE.deactivate_reminder(int(reminder_id))
    return True


def _normalize_reminder_text(text: str) -> str:
    """앞뒤·중간 공백을 하나로 줄이고 대소문자를 맞춰 비교합니다."""
    return " ".join((text or "").split()).casefold()


def stop_duplicate_reminders(chat_id: int, text: str, job_queue=None) -> int:
    """같은 채팅에 같은 제목으로 켜져 있는 예전 알림을 끕니다(중복 등록·2번 도배 방지)."""
    wanted = _normalize_reminder_text(text)
    if not wanted:
        return 0
    stopped = 0
    for row in STORE.active_reminders(chat_id):
        if _normalize_reminder_text(row["text"]) == wanted:
            if stop_reminder(int(row["id"]), job_queue):
                stopped += 1
    return stopped


def register_reminder(chat_id: int, text: str, *args, **kwargs) -> tuple[int, int]:
    """같은 제목의 예전 알림을 끈 뒤 새 알림 하나를 등록합니다.

    시각 검사처럼 ``STORE.add_reminder`` 앞에서 실패할 수 있는 일이 없는 자리에서만 부릅니다.
    그래야 잘못된 요청 때문에 원래 있던 알림이 꺼지는 일이 없습니다.
    돌려주는 값: (새 알림 id, 끈 중복 알림 개수)
    """
    stopped = stop_duplicate_reminders(chat_id, text)
    reminder_id = STORE.add_reminder(chat_id, text, *args, **kwargs)
    return reminder_id, stopped


def _dupe_note(stopped: int) -> str:
    if not stopped:
        return ""
    return (
        f"\n같은 내용의 알림이 {stopped}개 더 있어서 기존 것을 끕니다. 지금부터는 하나만 울립니다."
    )


def dedupe_active_reminders(job_queue=None) -> int:
    """켜져 있는 알림 중 채팅·제목·반복 방식·시각이 똑같은 것을 하나만 남깁니다.

    예전에 같은 알림이 두 번 등록되어 2번씩 울리던 것을 봇을 다시 켤 때 정리합니다.
    같은 제목이라도 시각·간격이 다르면 서로 다른 알림으로 보고 그대로 둡니다.
    (한 번짜리 알림은 시각이 제각각이라 건드리지 않습니다.)
    """
    seen: dict[tuple, int] = {}
    stopped = 0
    # 예전 것이나 남기고 나중에 등록한 것을 끕니다.
    for row in STORE.active_reminders():
        if row["kind"] not in ("daily", "interval"):
            continue
        key = (
            int(row["chat_id"]),
            _normalize_reminder_text(row["text"]),
            row["kind"],
            row["hhmm"] or "",
            int(_row_get(row, "interval_minutes") or 0),
        )
        if key in seen:
            if stop_reminder(int(row["id"]), job_queue):
                stopped += 1
            continue
        seen[key] = int(row["id"])
    if stopped:
        LOG.info("똑같은 예약 알림 %d개를 정리했습니다.", stopped)
    return stopped


def reminder_when_label(row) -> str:
    """예약 하나를 사람이 읽는 '언제·얼마나 자주' 문장으로 바꿉니다."""
    kind = row["kind"]
    if kind == "daily":
        return f"매일 {row['hhmm']}"
    if kind == "interval":
        minutes = int(_row_get(row, "interval_minutes") or 0)
        if minutes <= 0:
            return "반복(간격 없음)"
        return (
            f"{minutes // 60}시간마다" if minutes >= 60 and minutes % 60 == 0
            else f"{minutes}분마다"
        )
    return f"{fmt_datetime(row['run_at_utc'])} 한 번"


def reminder_brief_line(row) -> str:
    """예약 목록에서 한 줄로 보여 줄 문장."""
    mark = " 🔍확인" if _row_get(row, "task_prompt") else ""
    only = " (조건 맞을 때만)" if _row_get(row, "only_if_matched") else ""
    return f"{row['id']}. {row['text']} — {reminder_when_label(row)}{mark}{only}"


def schedule_reminder(
    job_queue,
    reminder_id: int,
    chat_id: int,
    text: str,
    kind: str,
    hhmm: str | None,
    run_at_utc: str | None,
    task_prompt: str | None = None,
    only_if_matched: bool = False,
    interval_minutes: int | None = None,
) -> bool:
    """DB 에 저장된 알림 하나를 JobQueue 에 실제로 걸어 줍니다."""
    if job_queue is None:
        return False
    # 같은 알림이 두 번 걸리지 않게 정리
    for job in job_queue.get_jobs_by_name(_job_name(reminder_id)):
        job.schedule_removal()

    data = {
        "reminder_id": reminder_id,
        "chat_id": chat_id,
        "text": text,
        "kind": kind,
        "hhmm": hhmm,
        "task_prompt": (task_prompt or ""),
        "only_if_matched": bool(only_if_matched),
        "interval_minutes": interval_minutes,
    }
    if kind == "daily":
        parsed = parse_hhmm(hhmm or "")
        if not parsed:
            LOG.warning("매일 알림 시각 형식이 잘못되었습니다: %r", hhmm)
            return False
        hour, minute = parsed
        job_queue.run_daily(
            send_reminder_job,
            time=dtime(hour=hour, minute=minute, tzinfo=TZ),
            name=_job_name(reminder_id),
            data=data,
            chat_id=chat_id,
        )
        return True

    if kind == "interval":
        minutes = int(interval_minutes or 0)
        if minutes <= 0:
            LOG.warning("반복 간격이 잘못되었습니다: %r", interval_minutes)
            return False
        first = timedelta(minutes=minutes)
        try:
            when = datetime.fromisoformat(run_at_utc or "").astimezone(timezone.utc)
            delta = when - datetime.now(timezone.utc)
            if delta > timedelta(seconds=2):
                first = delta
        except Exception:
            pass
        job_queue.run_repeating(
            send_reminder_job,
            interval=timedelta(minutes=minutes),
            first=first,
            name=_job_name(reminder_id),
            data=data,
            chat_id=chat_id,
        )
        return True

    # 한 번만 울리는 알림
    try:
        when = datetime.fromisoformat(run_at_utc or "").astimezone(timezone.utc)
    except Exception:
        LOG.warning("알림 시각을 읽지 못했습니다: %r", run_at_utc)
        return False
    delta = when - datetime.now(timezone.utc)
    if delta < timedelta(seconds=2):
        delta = timedelta(seconds=2)
    job_queue.run_once(
        send_reminder_job,
        when=delta,
        name=_job_name(reminder_id),
        data=data,
        chat_id=chat_id,
    )
    return True


# 예약 확인 결과가 이 문구면 "보낼 내용 없음"으로 보고 조용히 넘어갑니다.
SILENT_ANSWER_MARKERS = ("[조용히]", "NO_ALERT", "[NO_ALERT]", "[no_alert]")

# 예약 확인이 연속으로 몇 번 실패하면 그 알림을 자동으로 끌지.
CHECK_FAILURE_LIMIT = 3
# 알림별 연속 실패 횟수. 1~2회는 로그만 남기고, 3회째에만 알립니다(도배 방지).
_check_failures: dict = {}


def _check_failure_key(reminder_id: int | None, text: str):
    """연속 실패를 세는 단위. 알림 번호가 있으면 그걸, 없으면 제목을 씁니다."""
    if reminder_id is not None:
        return ("reminder", int(reminder_id))
    return ("text", _normalize_reminder_text(text))


def is_hotdeal_unavailable_answer(text: str) -> bool:
    """핫딜 사이트가 막혀 확인하지 못했다는 답인지 확인합니다(AI가 말을 바꿔도 잡히게)."""
    body = _one_line(text)
    if not body:
        return False
    if HOTDEAL_UNAVAILABLE in body:
        return True
    return "핫딜 소스" in body and any(
        word in body for word in ("불러오지", "응답이 없", "읽지 못", "가져오지 못")
    )


def is_silent_answer(text: str) -> bool:
    """AI 가 "알릴 게 없다"고 답했는지 확인합니다([조용히] / NO_ALERT)."""
    body = (text or "").strip()
    if not body:
        return True
    head = body[:40].upper()
    return any(marker.upper() in head for marker in SILENT_ANSWER_MARKERS)


def scheduled_task_prompt(text: str, task_prompt: str, only_if_matched: bool) -> str:
    """예약된 확인을 AI에게 시킬 때의 지시문을 만듭니다."""
    lines = [
        "[자동 예약 확인] 정해 둔 시각이 되어 네가 먼저 확인하는 중입니다. 사용자는 지금 이 화면을 보고 있지 않을 수 있습니다.",
        f"확인할 일: {task_prompt}",
        f"알림 제목: {text}",
    ]
    if only_if_matched:
        lines.append(
            "조건에 맞는 내용이 있을 때만 알려 주세요. 조건에 맞는 것이 없으면 다른 말 없이 [조용히] 라고만 답하세요."
        )
    lines.append(
        "쿠팡 핫딜·최저가는 search_coupang_hotdeals 로 찾고, 가격·일정·재고·모집 여부처럼 "
        "지금 시점의 사실은 반드시 web_search 로 찾고, "
        "필요하면 read_webpage 로 그 페이지 본문을 직접 읽어 확인하세요. "
        "확인한 사실만 3~6문장으로 짧게 정리하고 근거 링크를 함께 붙이세요. "
        "도구를 부르지 않고 \"확인해 볼게요\"처럼 말로만 끝내지 마세요."
    )
    lines.append(
        "쿠팡 핫딜 알림이면 찾은 것 중 3건 정도를 번호를 붙여 상품명 · 가격 · 상품 링크 · 핫딜 글 링크로 "
        "보여 주고, 링크는 [글자](주소) 대신 https://... 주소 그대로 적으세요."
    )
    return "\n".join(lines)


async def run_scheduled_check(
    chat_id: int,
    text: str,
    task_prompt: str,
    only_if_matched: bool,
    reminder_id: int | None = None,
    job_queue=None,
) -> str:
    """예약된 확인을 실제로 실행하고, 텔레그램으로 보낼 문장을 만듭니다(없으면 빈 글).

    오류가 나도 매번 사용자에게 "문제가 생겼어요"를 보내지 않습니다.
      1~2회: 로그만 남기고 조용히 넘어감 (빈 글)
      3회 연속: 그 예약을 DB·JobQueue 에서 자동으로 끄고 "자동으로 껐어요"를 딱 1회 알림
    """
    key = _check_failure_key(reminder_id, text)
    try:
        answer = await ask_ai(
            chat_id,
            scheduled_task_prompt(text, task_prompt, only_if_matched),
            remember=False,      # 예약 확인은 대화 기록을 차지하지 않게
        )
    except Exception:
        LOG.exception("예약 확인 실행에 실패했습니다 (reminder_id=%s, %s)", reminder_id, text)
        failures = _check_failures.get(key, 0) + 1
        _check_failures[key] = failures
        if failures < CHECK_FAILURE_LIMIT:
            LOG.warning(
                "예약 확인 %d/%d회 실패 — 이번에는 조용히 넘어갑니다: %s",
                failures, CHECK_FAILURE_LIMIT, text,
            )
            return ""
        _check_failures.pop(key, None)
        if reminder_id is not None:
            stop_reminder(int(reminder_id), job_queue)
            LOG.warning(
                "예약 확인이 %d회 연속 실패해 알림을 자동으로 껐습니다 (reminder_id=%s): %s",
                failures, reminder_id, text,
            )
        return f"⏰ {text}\n오류가 반복되어 이 예약 알림을 자동으로 껐어요."
    # 성공했으면 연속 실패 수를 초기로 돌립니다.
    _check_failures.pop(key, None)
    answer = (answer or "").strip()
    if answer == RATE_LIMIT_MESSAGE:
        # 무료 한도 초과는 예약 알림으로까지 보내지 않고 기록만 남깁니다.
        LOG.info("예약 확인 중 AI 한도 초과로 이번 차례는 넘어갑니다: %s", text)
        return ""
    if is_silent_answer(answer):
        LOG.info("예약 확인 결과 알릴 내용이 없어 조용히 넘어갑니다: %s", text)
        return ""
    if is_hotdeal_unavailable_answer(answer):
        # 핫딜 사이트가 잠깐 막혀도 30분마다 오류를 보내지 않게 조용히 넘어갑니다(도배 방지).
        LOG.info("핫딜 소스가 응답하지 않아 이번 차례는 조용히 넘어갑니다: %s", text)
        return ""
    return f"⏰ {text}\n\n{answer}"


async def send_reminder_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """알림 시간이 되면 실제로 텔레그램 메시지를 보냅니다.

    · task_prompt 가 없는 보통 알림: 정해 둔 문구를 그대로 보냅니다.
    · task_prompt 가 있는 '스마트 예약': AI가 검색·페이지 읽기를 실제로 하고 결과를 보냅니다.
      조건에 맞는 게 없어 AI가 [조용히] 라고 답하면 아무것도 보내지 않습니다.
    """
    data = context.job.data or {}
    chat_id = data.get("chat_id")
    text = data.get("text", "알림")
    reminder_id = data.get("reminder_id")
    task_prompt = str(data.get("task_prompt") or "").strip()
    job_queue = getattr(getattr(context, "application", None), "job_queue", None) or RUNTIME_JOB_QUEUE

    if task_prompt:
        message = await run_scheduled_check(
            chat_id, text, task_prompt, bool(data.get("only_if_matched")),
            reminder_id=int(reminder_id) if reminder_id else None,
            job_queue=job_queue,
        )
        if message:
            try:
                await context.bot.send_message(chat_id=chat_id, text=message)
            except Exception:
                LOG.exception("예약 확인 결과를 보내지 못했습니다 (reminder_id=%s)", reminder_id)
    else:
        try:
            await context.bot.send_message(
                chat_id=chat_id, text=f"⏰ 알림: {text}"
            )
        except Exception:
            LOG.exception("알림 메시지를 보내지 못했습니다 (reminder_id=%s)", reminder_id)

    # 확인 실패로 자동 종료·사용자가 끈 알림은 다음 시각으로 넘기지 않습니다.
    if not reminder_id or not _reminder_is_active(int(reminder_id)):
        return

    if data.get("kind") == "daily":
        parsed = parse_hhmm(data.get("hhmm") or "")
        if parsed and reminder_id:
            STORE.set_reminder_run(
                int(reminder_id),
                next_daily_run(*parsed).astimezone(timezone.utc).isoformat(timespec="seconds"),
            )
    elif data.get("kind") == "interval":
        minutes = int(data.get("interval_minutes") or 0)
        if minutes > 0 and reminder_id:
            STORE.set_reminder_run(
                int(reminder_id),
                (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds"),
            )
    elif reminder_id:
        STORE.deactivate_reminder(int(reminder_id))


def _row_get(row, key: str, default=None):
    """예전 DB 행에 칸이 없어도 터지지 않게 값을 꺼냅니다."""
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def _reminder_is_active(reminder_id: int) -> bool:
    """그 번호의 알림이 아직 켜져 있는지 확인합니다."""
    row = STORE.get_reminder(int(reminder_id))
    if row is None:
        return False
    return bool(int(_row_get(row, "active", 1) or 0))


async def restore_reminders(app: Application) -> None:
    """봇을 다시 켰을 때 DB 에 남아 있는 알림을 다시 걸어 줍니다."""
    job_queue = app.job_queue
    if job_queue is None:
        LOG.warning("JobQueue 를 쓸 수 없습니다. 알림 기능이 동작하지 않습니다.")
        return
    # 예전에 똑같은 알림이 두 번 등록되어 2번씩 울리는 것을 먼저 정리합니다.
    dedupe_active_reminders(job_queue)
    count = 0
    for row in STORE.active_reminders():
        if row["kind"] == "once":
            try:
                run_at = datetime.fromisoformat(row["run_at_utc"] or "")
            except Exception:
                STORE.deactivate_reminder(row["id"])
                continue
            if run_at <= datetime.now(timezone.utc):
                # 봇이 꺼져 있던 사이 지난 알림은 보내지 않고 정리합니다.
                STORE.deactivate_reminder(row["id"])
                continue
        if row["kind"] == "interval":
            # 꺼져 있던 사이 지난 확인은 몰아서 보내지 않고 다음 간격부터 이어 갑니다.
            minutes = int(_row_get(row, "interval_minutes") or 0)
            if minutes <= 0:
                STORE.deactivate_reminder(row["id"])
                continue
            now = datetime.now(timezone.utc)
            try:
                nxt = datetime.fromisoformat(row["run_at_utc"] or "").astimezone(timezone.utc)
            except Exception:
                nxt = now
            if nxt <= now:
                nxt = now + timedelta(minutes=minutes)
                STORE.set_reminder_run(row["id"], nxt.isoformat(timespec="seconds"))
        if schedule_reminder(
            job_queue,
            row["id"],
            row["chat_id"],
            row["text"],
            row["kind"],
            row["hhmm"],
            row["run_at_utc"],
            task_prompt=_row_get(row, "task_prompt"),
            only_if_matched=bool(_row_get(row, "only_if_matched")),
            interval_minutes=_row_get(row, "interval_minutes"),
        ):
            count += 1
    LOG.info("알림 %d개를 다시 예약했습니다.", count)


def fmt_datetime(iso: str | None) -> str:
    if not iso:
        return "-"
    try:
        return datetime.fromisoformat(iso).astimezone(TZ).strftime("%m/%d %H:%M")
    except Exception:
        return "-"


# ---------------------------------------------------------------------------
# 5-1. add_reminder 도구 — 보통 알림 + '직접 확인해서 알려 주는' 스마트 예약
# ---------------------------------------------------------------------------


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes", "y", "on", "네")


def _as_positive_float(value) -> float | None:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _smart_note(task_prompt: str, only_if_matched: bool) -> str:
    """등록 답변에 붙일 '무엇을 확인해서 알려 주는지' 설명."""
    if not task_prompt:
        return ""
    note = f"\n확인할 일: {task_prompt[:160]}"
    if only_if_matched:
        note += "\n조건에 맞는 내용이 있을 때만 알려 드리고, 없으면 조용히 넘어갑니다."
    else:
        note += "\n확인한 내용을 그때마다 알려 드립니다."
    return note


async def tool_add_reminder(chat_id: int, args: dict) -> str:
    """add_reminder 도구.

    · delay_minutes / daily_at : 지금처럼 정해 둔 문구를 그대로 알려 주는 알림
    · task_prompt 를 함께 주면 : 그 시각에 AI가 web_search / read_webpage 로 직접 확인해 결과를 알려 줌
    · repeat="interval_hours"(또는 interval_hours=6) : 몇 시간마다 반복 확인
    · only_if_matched=true : 조건에 맞는 내용이 있을 때만 알림([조용히]면 안 보냄)
    """
    text = str(args.get("text", "") or "").strip()
    if not text:
        return "알림 내용이 비어 있어 등록하지 못했습니다."

    task_prompt = str(args.get("task_prompt", "") or "").strip()
    only_if_matched = _as_bool(args.get("only_if_matched"))
    repeat = str(args.get("repeat", "") or "").strip().lower()
    daily_at = str(args.get("daily_at", "") or "").strip()
    minutes = _as_positive_float(args.get("delay_minutes"))
    interval_hours = _as_positive_float(args.get("interval_hours"))

    # 1) 몇 시간마다 반복 (예: "6시간마다 핫딜 확인해서 알려 줘")
    if interval_hours or repeat in ("interval", "interval_hours", "hourly"):
        hours = max(0.05, min(interval_hours or 1.0, 24 * 30))
        interval_minutes = max(3, int(round(hours * 60)))
        first = local_now() + timedelta(minutes=int(minutes) if minutes else interval_minutes)
        first_iso = first.astimezone(timezone.utc).isoformat(timespec="seconds")
        reminder_id, stopped = register_reminder(
            chat_id,
            text,
            "interval",
            run_at_utc=first_iso,
            task_prompt=task_prompt or None,
            only_if_matched=only_if_matched,
            interval_minutes=interval_minutes,
        )
        scheduled = schedule_reminder(
            RUNTIME_JOB_QUEUE,
            reminder_id,
            chat_id,
            text,
            "interval",
            None,
            first_iso,
            task_prompt=task_prompt or None,
            only_if_matched=only_if_matched,
            interval_minutes=interval_minutes,
        )
        note = "" if scheduled else " (지금은 예약 장치가 없어 저장만 했습니다)"
        pretty = f"{hours:g}시간" if hours >= 1 else f"{interval_minutes}분"
        quota = ""
        if task_prompt and interval_minutes < 60:
            quota = "\n확인할 때마다 AI를 부르니 무료 한도가 걱정되면 6시간 이상으로 늘리는 게 좋아요."
        return (
            f"'{text}' 확인을 {pretty}마다 합니다. (id={reminder_id}) "
            f"첫 확인은 {first.strftime('%m/%d %H:%M')} 입니다.{note}"
            + _smart_note(task_prompt, only_if_matched)
            + quota
            + _dupe_note(stopped)
        )

    # 2) 매일 같은 시각
    if repeat == "daily" or daily_at:
        if not daily_at:
            return "매일 알림은 daily_at 에 'HH:MM' 형식의 시각이 필요합니다. 예: 07:30"
        parsed = parse_hhmm(daily_at)
        if not parsed:
            return "매일 알림 시각은 'HH:MM' 형식이어야 합니다. 예: 07:30"
        hour, minute = parsed
        hhmm = f"{hour:02d}:{minute:02d}"
        nxt = next_daily_run(hour, minute)
        reminder_id, stopped = register_reminder(
            chat_id,
            text,
            "daily",
            hhmm=hhmm,
            run_at_utc=nxt.astimezone(timezone.utc).isoformat(timespec="seconds"),
            task_prompt=task_prompt or None,
            only_if_matched=only_if_matched,
        )
        scheduled = schedule_reminder(
            RUNTIME_JOB_QUEUE,
            reminder_id,
            chat_id,
            text,
            "daily",
            hhmm,
            None,
            task_prompt=task_prompt or None,
            only_if_matched=only_if_matched,
        )
        note = "" if scheduled else " (지금은 예약 장치가 없어 저장만 했습니다)"
        return (
            f"매일 {hhmm} 알림을 등록했습니다. (id={reminder_id}) "
            f"첫 알림은 {nxt.strftime('%m/%d %H:%M')} 입니다.{note}"
            + _smart_note(task_prompt, only_if_matched)
            + _dupe_note(stopped)
        )

    # 3) 한 번만 (몇 분 뒤)
    if not minutes:
        return (
            "언제 알려 드릴지 알 수 없습니다. delay_minutes(몇 분 뒤), daily_at(매일 HH:MM), "
            "interval_hours(몇 시간마다) 중 하나가 필요합니다."
        )
    delay = max(1, min(int(minutes), 60 * 24 * 365))
    run_at = local_now() + timedelta(minutes=delay)
    reminder_id, stopped = register_reminder(
        chat_id,
        text,
        "once",
        run_at_utc=run_at.astimezone(timezone.utc).isoformat(timespec="seconds"),
        task_prompt=task_prompt or None,
        only_if_matched=only_if_matched,
    )
    scheduled = schedule_reminder(
        RUNTIME_JOB_QUEUE,
        reminder_id,
        chat_id,
        text,
        "once",
        None,
        run_at.astimezone(timezone.utc).isoformat(timespec="seconds"),
        task_prompt=task_prompt or None,
        only_if_matched=only_if_matched,
    )
    note = "" if scheduled else " (지금은 예약 장치가 없어 저장만 했습니다)"
    pretty = f"{delay}분 뒤" if delay < 120 else f"{delay // 60}시간 뒤"
    return (
        f"알림을 등록했습니다. (id={reminder_id}) {pretty} "
        f"({run_at.strftime('%m/%d %H:%M')})에 '{text}' 알려 드릴게요.{note}"
        + _smart_note(task_prompt, only_if_matched)
        + _dupe_note(stopped)
    )


# ---------------------------------------------------------------------------
# 5-2. 예약 알림 보기·끄기 도구 (list_reminders / cancel_reminder)
# ---------------------------------------------------------------------------


def _active_reminder_lines(chat_id: int) -> list[str]:
    return [reminder_brief_line(row) for row in STORE.active_reminders(chat_id)]


async def tool_list_reminders(chat_id: int, args: dict | None = None) -> str:
    """list_reminders 도구 — 지금 켜져 있는 예약 알림을 보여 줍니다."""
    rows = STORE.active_reminders(chat_id)
    if not rows:
        return "지금 켜져 있는 예약 알림이 없습니다. 모두 꺼져 있는 상태입니다."
    lines = [f"지금 켜져 있는 예약 알림 {len(rows)}개:"]
    for row in rows:
        when = reminder_when_label(row)
        mark = " [직접 확인]" if _row_get(row, "task_prompt") else ""
        only = " [조건 맞을 때만]" if _row_get(row, "only_if_matched") else ""
        interval = _row_get(row, "interval_minutes")
        lines.append(
            f"- id={row['id']} · {row['text']} · {when} "
            f"(kind={row['kind']}, interval_minutes={interval if interval is not None else '-'}, "
            f"hhmm={row['hhmm'] or '-'}){mark}{only}"
        )
    lines.append(
        "끄려면 cancel_reminder 에 reminder_id 또는 keyword(제목 일부)를 넣고, 전부 끄려면 cancel_all=true 로 부르세요."
    )
    return "\n".join(lines)


async def tool_cancel_reminder(chat_id: int, args: dict) -> str:
    """cancel_reminder 도구 — 알림을 DB·JobQueue 에서 실제로 끕니다."""
    rows = STORE.active_reminders(chat_id)
    if not rows:
        return "지금 켜져 있는 예약 알림이 없습니다. 이미 모두 꺼져 있어서 더 오지 않습니다."

    raw_id = args.get("reminder_id")
    keyword = str(args.get("keyword", "") or "").strip()
    cancel_all = _as_bool(args.get("cancel_all"))

    targets = []
    if raw_id not in (None, ""):
        try:
            wanted = int(raw_id)
        except (TypeError, ValueError):
            return "reminder_id 는 숫자여야 합니다. list_reminders 로 번호를 확인하세요."
        targets = [row for row in rows if int(row["id"]) == wanted]
        if not targets:
            return (
                f"id={wanted} 인 예약 알림이 없습니다.\n"
                + "\n".join(_active_reminder_lines(chat_id))
            )
    elif keyword:
        needle = keyword.casefold()
        targets = [row for row in rows if needle in (row["text"] or "").casefold()]
        if not targets:
            return (
                f"'{keyword}' 가 들어간 예약 알림이 없습니다.\n"
                + "\n".join(_active_reminder_lines(chat_id))
            )
    elif cancel_all:
        targets = list(rows)
    elif len(rows) == 1:
        # “하지 마”라고만 했고 켜진 알림이 하나뿐이면 그것을 끕니다.
        targets = list(rows)
    else:
        return (
            "어떤 알림을 끌지 지정하지 않았습니다. 켜져 있는 알림은 이렇습니다.\n"
            + "\n".join(_active_reminder_lines(chat_id))
            + "\n(‘다 꺼’라고 하면 cancel_all=true 입니다.)"
        )

    stopped = [row for row in targets if stop_reminder(int(row["id"]))]
    if not stopped:
        return "끌 예약을 찾지 못했습니다. list_reminders 로 다시 확인해 주세요."
    if len(stopped) == len(rows):
        return f"예약 알림 {len(stopped)}개를 모두 껐습니다. 이제 더 이상 오지 않습니다."
    names = ", ".join(f"'{row['text']}'" for row in stopped)
    return f"예약 알림 {len(stopped)}개를 껐습니다: {names}. 이제 더 이상 오지 않습니다."


# ---------------------------------------------------------------------------
# 6. AI 호출 (도구 호출 반복 처리)
# ---------------------------------------------------------------------------

_client: AsyncOpenAI | None = None


def get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(
            api_key=AI_API_KEY or "not-set",
            base_url=AI_BASE_URL,
            timeout=60.0,
            max_retries=1,
        )
    return _client


def _tool_call_to_dict(tool_call) -> dict:
    if hasattr(tool_call, "model_dump"):
        dumped = tool_call.model_dump(exclude_none=True)
        if isinstance(dumped, dict) and dumped.get("id") and dumped.get("function"):
            return dumped
    return {
        "id": tool_call.id,
        "type": "function",
        "function": {
            "name": tool_call.function.name,
            "arguments": tool_call.function.arguments or "{}",
        },
    }


def _assistant_tool_message(message, tool_calls) -> dict:
    if hasattr(message, "model_dump"):
        dumped = message.model_dump(exclude_none=True)
        if isinstance(dumped, dict) and dumped.get("tool_calls"):
            dumped.setdefault("role", "assistant")
            return dumped
    msg: dict = {
        "role": "assistant",
        "tool_calls": [_tool_call_to_dict(tc) for tc in tool_calls],
    }
    if message.content:
        msg["content"] = message.content
    return msg


def _naver_module():
    """네이버 블로그 모듈도 필요할 때 불러옵니다(playwright 가 없어도 봇은 돌아가게)."""
    import importlib

    return importlib.import_module("naver_blog")


def _notify_threadsafe(chat_id: int, text: str) -> None:
    """다른 스레드(업로드 진행률 등)에서 텔레그램 메시지를 보냅니다."""
    bot, loop = RUNTIME_BOT, RUNTIME_LOOP
    if bot is None or loop is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(bot.send_message(chat_id=chat_id, text=text), loop)
    except Exception:
        LOG.debug("진행 알림을 보내지 못했습니다.", exc_info=True)


# ---------------------------------------------------------------------------
# 4-1. 무료 이미지 생성 (Pollinations, API 키 불필요)
# ---------------------------------------------------------------------------


def image_size(aspect: str | None) -> tuple[int, int]:
    """aspect 이름을 (가로, 세로) 크기로 바꿉니다. 모르는 값은 정사각형."""
    key = str(aspect or "square").strip().lower()
    return IMAGE_SIZES.get(key, IMAGE_SIZES["square"])


def _normalize_image_prompt(prompt: str) -> str:
    """프롬프트를 한 줄로 다듬고 너무 길면 자릅니다(무료 서버가 긴 프롬프트를 싫어합니다)."""
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()
    if len(text) > 600:
        text = text[:600].rsplit(" ", 1)[0].strip()
    return text


def _image_file_stem(prompt: str) -> str:
    """파일 이름에 쓸 짧은 영문 조각. 한글만 있으면 'image'."""
    words = re.findall(r"[A-Za-z0-9]+", prompt)
    stem = "_".join(words[:4]).lower()[:40].strip("_")
    return stem or "image"


def _image_extension(content_type: str) -> str:
    ctype = (content_type or "").split(";")[0].strip().lower()
    return {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(ctype, ".jpg")


def _retry_after_seconds(resp: httpx.Response, default: float = 5.0) -> float:
    """Retry-After 헤더(초)를 숫자로. 없거나 이상하면 default."""
    raw = str(resp.headers.get("Retry-After") or "").strip()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(300.0, value))


def _rate_limit_message(wait: float) -> str:
    seconds = int(round(wait))
    if seconds > 0:
        return (
            f"무료 이미지 서버가 잠깐 쉬는 중이에요. {seconds}초 뒤에 다시 시도해 주세요. "
            "(무료라서 IP당 45초에 1장까지만 만들 수 있어요.)"
        )
    return (
        "무료 이미지 서버가 잠깐 붐비네요. 30초쯤 뒤에 다시 말씀해 주세요. "
        "(무료라서 IP당 45초에 1장까지만 만들 수 있어요.)"
    )


def _image_ext_from_bytes(data: bytes, content_type: str = "") -> str:
    """이미지 앞자리(매직 바이트)를 보고 확장자를 정합니다. 모르면 content-type."""
    head = data[:16] or b""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return ".gif"
    return _image_extension(content_type)


def _save_image_bytes(data: bytes, content_type: str, prompt: str) -> Path:
    """받은 이미지 바이트를 data/generated_images 에 저장하고 경로를 돌려줍니다."""
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    name = (
        f"{local_now():%Y%m%d_%H%M%S}_{_image_file_stem(prompt)}_"
        f"{random.randrange(16 ** 6):06x}{_image_ext_from_bytes(data, content_type)}"
    )
    path = IMAGE_DIR / name
    path.write_bytes(data)
    return path


async def _generate_image_pollinations(text: str, width: int, height: int) -> dict:
    """무료 Pollinations API 로 이미지를 만들어 data/generated_images 에 저장합니다.

    돌려주는 값:
      성공: {"ok": True, "path": Path, "width": int, "height": int, "prompt": str, "size_kb": int}
      실패: {"ok": False, "message": 사용자에게 보여 줄 한국어 문장, "retry_after": float | None}
    """
    url = IMAGE_API_ENDPOINT.rstrip("/") + "/" + quote(text, safe="")
    headers = {"User-Agent": IMAGE_USER_AGENT, "Accept": "image/*"}
    attempts = 2

    for attempt in range(1, attempts + 1):
        params = {
            "width": width,
            "height": height,
            "seed": random.randint(1, 2_000_000_000),
            "safe": "false",
        }
        try:
            async with httpx.AsyncClient(
                timeout=IMAGE_TIMEOUT,
                follow_redirects=True,
                headers=headers,
                transport=IMAGE_TRANSPORT,
            ) as client:
                resp = await client.get(url, params=params)
        except Exception as exc:
            LOG.warning("이미지 생성 요청 실패: %s", exc)
            return {
                "ok": False,
                "message": (
                    "무료 이미지 서버에 연결하지 못했어요. 인터넷 상태를 확인하고 "
                    f"잠시 뒤 다시 말씀해 주세요. ({type(exc).__name__})"
                ),
                "retry_after": None,
            }

        if resp.status_code in (402, 429):
            # 무료 한도에 걸리면 JSON 대신 "Free limit reached" 안내 그림(JPEG)이 오기도 합니다.
            # 상태 코드를 먼저 보지 않으면 그 안내 그림을 사용자가 원한 그림으로 착각합니다.
            wait = _retry_after_seconds(resp)
            if attempt < attempts and wait <= IMAGE_RETRY_WAIT_MAX:
                LOG.info(
                    "이미지 서버가 제한(%s) 응답, %.1f초 뒤 한 번 더 시도합니다.",
                    resp.status_code,
                    wait,
                )
                await asyncio.sleep(wait)
                continue
            return {"ok": False, "message": _rate_limit_message(wait), "retry_after": wait}

        if resp.status_code != 200:
            # 503 등도 본문이 반쪽짜리 이미지로 올 때가 있어 본문은 길이만 남깁니다.
            LOG.warning(
                "이미지 서버 응답 %s (%s, %s바이트)",
                resp.status_code,
                resp.headers.get("content-type", "?"),
                len(resp.content or b""),
            )
            return {
                "ok": False,
                "message": (
                    f"무료 이미지 서버가 지금은 그림을 못 그린대요(응답 {resp.status_code}). "
                    "잠시 뒤 다시 말씀해 주세요."
                ),
                "retry_after": None,
            }

        content_type = str(resp.headers.get("content-type") or "")
        data = resp.content or b""
        if not content_type.lower().startswith("image/") or len(data) <= 1000:
            LOG.warning("이미지가 아닌 응답: %s (%s바이트)", content_type or "?", len(data))
            return {
                "ok": False,
                "message": "이미지 대신 오류 응답이 왔어요. 프롬프트를 조금 바꿔 다시 시도해 주세요.",
                "retry_after": None,
            }

        try:
            path = _save_image_bytes(data, content_type, text)
        except Exception as exc:
            LOG.exception("생성 이미지를 저장하지 못했습니다.")
            return {
                "ok": False,
                "message": f"이미지는 왔는데 저장하지 못했어요. ({type(exc).__name__})",
                "retry_after": None,
            }

        return {
            "ok": True,
            "path": path,
            "width": width,
            "height": height,
            "prompt": text,
            "size_kb": max(1, len(data) // 1024),
            "source": "pollinations",
        }

    # 위에서 모두 return 하므로 여기까지 오지 않지만, 방어용.
    return {
        "ok": False,
        "message": "이미지를 만들지 못했어요. 잠시 뒤 다시 말씀해 주세요.",
        "retry_after": None,
    }


# ── Cloudflare Workers AI 이미지 생성 (선택) ────────────────────────────────

# 크기를 직접 받는 모델들(Stable Diffusion 계열). flux 계열은 prompt·steps 만 받습니다.
_CF_SIZED_MODELS = ("stable-diffusion", "sdxl", "dreamshaper", "playground", "lightning", "lcm")


def cloudflare_image_ready() -> bool:
    """Cloudflare 계정 ID·토큰이 모두 있으면 True."""
    return bool(CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN)


def cloudflare_image_url(model: str | None = None) -> str:
    account = quote(CLOUDFLARE_ACCOUNT_ID, safe="")
    name = (model or CLOUDFLARE_IMAGE_MODEL or "@cf/black-forest-labs/flux-1-schnell").strip()
    return f"{CLOUDFLARE_API_BASE.rstrip('/')}/accounts/{account}/ai/run/{name}"


def cloudflare_image_payload(prompt: str, aspect: str, model: str | None = None) -> tuple[dict, bool]:
    """모델에 맞는 요청 본문을 만듭니다. (본문, 비율이 반영되는지) 를 돌려줍니다."""
    name = (model or CLOUDFLARE_IMAGE_MODEL or "").strip().lower()
    width, height = CLOUDFLARE_IMAGE_SIZES.get(aspect, CLOUDFLARE_IMAGE_SIZES["square"])
    if any(hint in name for hint in _CF_SIZED_MODELS):
        return {"prompt": prompt, "width": width, "height": height}, True
    # flux-1-schnell 등: prompt + steps(1~8) 만 지원
    return {"prompt": prompt, "steps": 4}, False


def _decode_cloudflare_image(resp: httpx.Response) -> tuple[bytes, str]:
    """Cloudflare 응답(JSON base64 또는 이미지 원본)을 (바이트, content-type) 으로."""
    content_type = str(resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    body = resp.content or b""
    if content_type.startswith("image/"):
        return body, content_type
    if body.startswith(b"\x89PNG") or body.startswith(b"\xff\xd8\xff"):
        return body, ""

    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        data = None

    if isinstance(data, dict):
        if data.get("success") is False:
            errors = data.get("errors") or []
            if isinstance(errors, list):
                text = "; ".join(str(item.get("message") or item) for item in errors if item)
            else:
                text = str(errors)
            raise ValueError(text.strip()[:300] or "Cloudflare가 이미지를 만들지 못했대요")
        result = data.get("result")
        raw = None
        if isinstance(result, dict):
            raw = result.get("image") or result.get("b64") or result.get("data")
        elif isinstance(result, str):
            raw = result
        if isinstance(raw, str) and raw.strip():
            raw = raw.strip()
            if raw.startswith("data:"):
                raw = raw.split(",", 1)[-1]
            try:
                return base64.b64decode(raw, validate=False), "image/png"
            except Exception as exc:
                raise ValueError(f"이미지 데이터를 풀지 못했어요 ({type(exc).__name__})") from exc

    # 본문이 그대로 base64 문자열인 경우
    text = body.decode("utf-8", "replace").strip()
    if len(text) > 200 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", text):
        try:
            return base64.b64decode(text, validate=False), "image/png"
        except Exception:
            pass
    raise ValueError("이미지 대신 알 수 없는 응답이 왔어요")


async def _generate_image_cloudflare(text: str, aspect: str, width: int, height: int) -> dict:
    """Cloudflare Workers AI 로 이미지를 만듭니다(키가 있을 때만 부릅니다)."""
    model = CLOUDFLARE_IMAGE_MODEL or "@cf/black-forest-labs/flux-1-schnell"
    payload, aspect_ok = cloudflare_image_payload(text, aspect, model)
    headers = {
        "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
        "Content-Type": "application/json",
        "User-Agent": IMAGE_USER_AGENT,
    }
    try:
        async with httpx.AsyncClient(
            timeout=CLOUDFLARE_TIMEOUT,
            follow_redirects=True,
            transport=CF_IMAGE_TRANSPORT,
        ) as client:
            resp = await client.post(cloudflare_image_url(model), headers=headers, json=payload)
    except Exception as exc:
        return {
            "ok": False,
            "message": f"Cloudflare 이미지 서버에 연결하지 못했어요. ({type(exc).__name__})",
            "retry_after": None,
        }

    if resp.status_code in (401, 403):
        return {
            "ok": False,
            "message": (
                "Cloudflare API 토큰이 맞지 않거나 이미지 생성 권한이 없어요. "
                ".env 의 CLOUDFLARE_ACCOUNT_ID·CLOUDFLARE_API_TOKEN 을 확인해 주세요."
            ),
            "retry_after": None,
        }
    if resp.status_code == 429:
        return {
            "ok": False,
            "message": "Cloudflare 이미지 생성 한도에 걸렸어요. 잠시 뒤 다시 시도해 주세요.",
            "retry_after": _retry_after_seconds(resp, 10.0),
        }
    if resp.status_code != 200:
        detail = ""
        try:
            detail = str(resp.json().get("errors"))[:200]
        except Exception:
            detail = (resp.text or "")[:200]
        return {
            "ok": False,
            "message": f"Cloudflare 이미지 서버가 응답 {resp.status_code} 를 보냈어요. {detail}".strip(),
            "retry_after": None,
        }

    try:
        data, content_type = _decode_cloudflare_image(resp)
    except Exception as exc:
        return {
            "ok": False,
            "message": f"Cloudflare 응답을 이미지로 읽지 못했어요. ({type(exc).__name__}) {str(exc)[:200]}",
            "retry_after": None,
        }

    if len(data) < 1000:
        return {
            "ok": False,
            "message": "Cloudflare가 보낸 이미지가 너무 작아요. 프롬프트를 조금 바꿔 다시 시도해 주세요.",
            "retry_after": None,
        }

    try:
        path = _save_image_bytes(data, content_type, text)
    except Exception as exc:
        return {
            "ok": False,
            "message": f"이미지는 왔는데 저장하지 못했어요. ({type(exc).__name__})",
            "retry_after": None,
        }

    result = {
        "ok": True,
        "path": path,
        "width": width,
        "height": height,
        "prompt": text,
        "size_kb": max(1, len(data) // 1024),
        "source": "cloudflare",
        "model": model,
    }
    if not aspect_ok:
        result["notice"] = (
            f"이 모델({model})은 세로·가로 비율을 지정할 수 없어 정사각형으로 만들어졌어요. "
            "비율이 중요하면 .env 의 CLOUDFLARE_IMAGE_MODEL 을 "
            "@cf/stabilityai/stable-diffusion-xl-base-1.0 로 바꿔 보세요."
        )
    return result


async def generate_image(prompt: str, aspect: str = "square") -> dict:
    """그림을 만들어 data/generated_images 에 저장합니다.

    .env 에 Cloudflare 계정 ID·토큰이 있으면 Cloudflare Workers AI 로 먼저 만들고,
    없거나 실패하면 무료 Pollinations 로 자동 대체합니다.

    돌려주는 값:
      성공: {"ok": True, "path": Path, "width": int, "height": int, "prompt": str,
             "size_kb": int, "source": "cloudflare"|"pollinations"}
      실패: {"ok": False, "message": 사용자에게 보여 줄 한국어 문장, "retry_after": float | None}
    """
    text = _normalize_image_prompt(prompt)
    if not text:
        return {
            "ok": False,
            "message": "그림으로 무엇을 만들지 한 줄로 알려 주세요.",
            "retry_after": None,
        }

    width, height = image_size(aspect)
    aspect_key = str(aspect or "square").strip().lower()
    cloudflare_note = None

    if cloudflare_image_ready():
        result = await _generate_image_cloudflare(text, aspect_key, width, height)
        if result.get("ok"):
            LOG.info("이미지 생성: Cloudflare (%s)", result.get("model"))
            return result
        cloudflare_note = str(result.get("message") or "Cloudflare 실패")
        LOG.warning("Cloudflare 이미지 실패 → 무료 서버로 대체: %s", cloudflare_note)

    result = await _generate_image_pollinations(text, width, height)
    if cloudflare_note:
        if result.get("ok"):
            result["fallback_note"] = "Cloudflare에서 만들지 못해 무료 서버에서 만들었어요(워터마크가 붙습니다)."
        else:
            result["message"] = f"{cloudflare_note}\n무료 서버: {result.get('message')}"
    return result


async def send_photo_preview(chat_id: int, path: Path, caption: str = "") -> bool:
    """만든 그림을 텔레그램에 사진으로 보냅니다. 실패하면 파일로 보냅니다."""
    bot = RUNTIME_BOT
    if bot is None:
        return False
    caption = (caption or "")[:1000]
    try:
        with open(path, "rb") as fh:
            await bot.send_photo(
                chat_id=chat_id,
                photo=fh,
                caption=caption,
                read_timeout=120,
                write_timeout=120,
            )
        return True
    except Exception:
        LOG.warning("사진 전송에 실패해 파일로 다시 보냅니다.", exc_info=True)
    try:
        with open(path, "rb") as fh:
            await bot.send_document(
                chat_id=chat_id, document=fh, caption=caption,
                read_timeout=120, write_timeout=120,
            )
        return True
    except Exception:
        LOG.exception("이미지 파일을 보내지 못했습니다: %s", path)
        return False


async def tool_generate_image(chat_id: int, args: dict) -> str:
    """generate_image 도구: 그림을 만들어 텔레그램으로 보내고 결과 문장을 돌려줍니다."""
    prompt = str(args.get("prompt") or "").strip()
    aspect = str(args.get("aspect") or "square").strip().lower()
    if not prompt:
        return "그림으로 무엇을 만들지 한 줄로 알려 주세요. (그림은 영어 프롬프트로 만듭니다)"

    await _show_action(chat_id, ChatAction.UPLOAD_PHOTO)
    result = await generate_image(prompt, aspect)
    if not result.get("ok"):
        return str(result.get("message") or "이미지를 만들지 못했어요.")

    path = Path(result["path"])
    caption = f"🖼️ {result['prompt'][:300]}"
    sent = await send_photo_preview(chat_id, path, caption)
    lines = [
        f"이미지를 만들었습니다. ({result['width']}x{result['height']}, {result['size_kb']}KB)",
        f"파일: {path.relative_to(BASE_DIR)}" if path.is_relative_to(BASE_DIR) else f"파일: {path}",
        "텔레그램으로 사진도 보냈습니다." if sent else "전송은 실패했지만 파일은 저장돼 있습니다.",
    ]
    if result.get("fallback_note"):
        lines.append(str(result["fallback_note"]))
    if result.get("notice"):
        lines.append(str(result["notice"]))
    lines.append("사용자에게는 경로를 읽지 말고 '이미지 한 장 만들었어요'처럼 한두 줄로만 알려 주세요.")
    lines.append("네이버 블로그에 넣을 그림이면 이 경로를 publish_naver_blog 의 image_paths 에 그대로 쓰면 됩니다.")
    return "\n".join(lines)


async def tool_read_persona(chat_id: int, args: dict) -> str:
    """read_persona 도구: 지금 persona.txt 내용을 그대로 돌려줍니다."""
    text = read_persona_file().strip()
    if not text:
        return (
            "persona.txt 가 비어 있어 지금은 기본 성격으로 답하고 있어요. "
            "기본 성격: " + DEFAULT_PERSONA.replace("{assistant_name}", ASSISTANT_NAME)
                                     .replace("{owner_name}", OWNER_NAME)
        )
    return "지금 persona.txt 내용입니다.\n---\n" + text[:6000] + "\n---"


async def tool_update_persona(chat_id: int, args: dict) -> str:
    """update_persona 도구: 백업을 남기고 persona.txt 를 새 내용으로 저장합니다."""
    new_text = str(args.get("new_text") or "").strip()
    reason = str(args.get("reason") or "").strip()
    body = meaningful_persona(new_text)

    if not body:
        return "새 성격 글이 비어 있어 저장하지 않았습니다. 지금 persona.txt 는 그대로입니다."
    if len(body) < PERSONA_MIN_CHARS:
        return (
            f"새 성격 글이 너무 짧아({len(body)}자) 저장하지 않았습니다. "
            "지금 persona.txt 는 그대로입니다. 말투·호칭·성격 규칙을 두어 줄 이상으로 적어 주세요."
        )

    backup = backup_persona()
    try:
        save_persona(new_text)
    except Exception as exc:
        LOG.exception("persona.txt 저장에 실패했습니다.")
        return f"persona.txt 를 저장하지 못했습니다: {type(exc).__name__}"

    # /reload 와 같아: 다음 답변부터 새 말투가 바로 적용됩니다.
    reload_persona()
    where = "data/persona_backups/" + backup.name if backup else "없음(이전 내용이 비어 있었음)"
    preview = body.splitlines()[0][:80] if body.splitlines() else ""
    return (
        f"persona.txt 를 새로 저장했습니다. ({len(body)}자)"
        + (f" 이유: {reason}" if reason else "")
        + f"\n이전 내용 백업: {where}"
        + f"\n첫 줄: {preview}"
        + "\n다음 답변부터 바로 새 말투로 답합니다. 사용자에게는 바뀐 점을 한두 줄로만 알려 주세요."
    )


async def _show_action(chat_id: int, action=ChatAction.TYPING) -> None:
    """긴 작업을 시작할 때 채팅창에 '보내는 중' 같은 표시를 잠깐 보여 줍니다."""
    try:
        if RUNTIME_BOT is not None:
            await RUNTIME_BOT.send_chat_action(chat_id=chat_id, action=action)
    except Exception:
        pass


async def tool_publish_naver_blog(chat_id: int, args: dict) -> str:
    """publish_naver_blog 도구: 네이버 블로그에 글·사진을 올립니다.

    전체공개 발행은 사용자 확인(confirmed=true)이 있어야 합니다.
    is_public=false 면 발행하지 않고 '임시저장'만 합니다.
    """
    try:
        nb = _naver_module()
    except Exception as exc:
        LOG.exception("naver_blog 를 불러오지 못했습니다.")
        return (
            "네이버 블로그 모듈을 쓸 수 없습니다. PC 에서 'pip install -r requirements.txt' 와 "
            "'python -m playwright install chromium' 을 실행한 뒤 봇을 다시 시작해 주세요. "
            f"(오류: {type(exc).__name__})"
        )

    title = str(args.get("title") or "").strip()
    body = str(args.get("body") or "")
    if not title:
        return "블로그에 올릴 제목이 비어 있습니다. 제목을 먼저 정해 주세요."
    if not body.strip():
        return "블로그에 올릴 본문이 비어 있습니다. 내용을 먼저 작성해 주세요."

    raw_public = args.get("is_public", True)
    is_public = True if raw_public in (None, "") else _as_bool(raw_public)
    confirmed = args.get("confirmed") is True or str(args.get("confirmed")).strip().lower() == "true"

    if is_public and not confirmed:
        return (
            "발행하지 않았습니다. 전체공개 발행은 사용자 확인이 필요합니다. "
            f"제목 '{title}' 과 본문 요약, 공개범위(전체공개)를 보여 주고 동의를 받은 뒤 "
            "confirmed=true 로 다시 호출하세요.\n"
            "먼저 보관만 하려면 is_public=false 로 부르면 임시저장만 합니다."
        )

    try:
        authed = bool(nb.has_auth())
    except Exception:
        authed = False
    if not authed:
        return (
            "네이버 로그인이 아직 없어요. PC 화면에서 텔레그램으로 /naver_login 을 보내 "
            "네이버에 로그인해 주세요. (첫 한 번만 하면 됩니다)"
        )

    image_paths = args.get("image_paths") or []
    if isinstance(image_paths, str):
        image_paths = [p.strip() for p in image_paths.replace(",", " ").split() if p.strip()]
    tags = args.get("tags") or []
    category = str(args.get("category") or "").strip()

    label = "발행" if is_public else "임시저장"
    await _show_action(chat_id, ChatAction.TYPING)
    _notify_threadsafe(chat_id, f"📝 네이버 블로그에 {label}하는 중입니다… (1~2분 걸릴 수 있어요)")

    def _progress(text: str) -> None:
        _notify_threadsafe(chat_id, "📝 " + str(text))

    try:
        result = await asyncio.to_thread(
            nb.publish_naver_blog,
            title,
            body,
            image_paths=image_paths,
            category=category or None,
            tags=tags,
            is_public=is_public,
            on_status=_progress,
            headless=None,
        )
    except Exception as exc:
        LOG.exception("네이버 블로그 발행 중 예외")
        return (
            "네이버 블로그 발행 중 문제가 생겼습니다. "
            f"({type(exc).__name__}) {str(exc)[:300]}"
        )

    if not result.get("ok"):
        shot = result.get("screenshot")
        if shot and Path(shot).exists():
            try:
                await send_photo_preview(chat_id, Path(shot), "이 화면에서 막혔어요")
            except Exception:
                LOG.debug("실패 화면을 보내지 못했습니다.", exc_info=True)
        return nb.publish_result_text(result)

    text = nb.publish_result_text(result)
    if is_public:
        text += "\n(다음에 또 올릴 때는 그냥 말씀만 하면 됩니다.)"
    return text


async def run_tool(name: str, args: dict, chat_id: int) -> str:
    """AI 가 고른 도구를 실제로 실행하고, 결과를 문자열로 돌려줍니다."""
    try:
        if name == "save_memo":
            content = str(args.get("content", "")).strip()
            if not content:
                return "저장할 내용이 비어 있어 저장하지 못했습니다."
            memo_id = STORE.save_memo(chat_id, content)
            return f"메모를 저장했습니다. (id={memo_id}) 내용: {content}"

        if name == "get_memos":
            query = str(args.get("query", "") or "").strip()
            rows = STORE.memos(chat_id, query=query, limit=30)
            if not rows:
                return "저장된 메모가 없습니다." if not query else f"'{query}' 가 들어간 메모가 없습니다."
            lines = [
                f"- (id={r['id']}, {fmt_datetime(r['created_at'])}) {r['content']}" for r in rows
            ]
            head = "최근 메모 목록:" if not query else f"'{query}' 검색 결과:"
            return head + "\n" + "\n".join(lines)

        if name == "add_reminder":
            return await tool_add_reminder(chat_id, args)

        if name == "list_reminders":
            return await tool_list_reminders(chat_id, args)

        if name == "cancel_reminder":
            return await tool_cancel_reminder(chat_id, args)

        if name == "web_search":
            return await web_search(
                str(args.get("query", "")), int(args.get("max_results") or WEB_RESULT_COUNT)
            )

        if name == "search_coupang_hotdeals":
            return await search_coupang_hotdeals(
                query=str(args.get("query", "") or ""),
                max_items=args.get("max_items"),
                min_price=args.get("min_price"),
                max_price=args.get("max_price"),
                price_band=str(args.get("price_band", "") or ""),
                tag=str(args.get("tag", "") or ""),
                recent_hours=args.get("recent_hours"),
                sort=str(args.get("sort", "") or ""),
            )

        if name == "read_webpage":
            url = str(args.get("url", "")).strip()
            text = await read_webpage(url, args.get("max_chars"))
            if url and page_needs_browser(text):
                # 403·자바스크립트 빈 화면이면 실제 브라우저로 한 번 더 열어 봅니다.
                LOG.info("read_webpage 가 막혀 브라우저로 다시 시도합니다: %s", url[:120])
                extra = await browse_webpage(url, args.get("max_chars"))
                text = text + "\n\n[브라우저로 다시 열어 본 결과]\n" + extra
            return text

        if name == "search_daangn":
            query = str(args.get("query", "")).strip()
            _notify_threadsafe(chat_id, f"🌐 당근에서 '{query}' 찾는 중입니다… (10~20초 걸릴 수 있어요)")
            return await search_daangn(query, str(args.get("region", "") or DAANGN_DEFAULT_REGION), args.get("max_items"))

        if name == "read_persona":
            return await tool_read_persona(chat_id, args)

        if name == "update_persona":
            return await tool_update_persona(chat_id, args)

        if name == "generate_image":
            return await tool_generate_image(chat_id, args)

        if name == "publish_naver_blog":
            return await tool_publish_naver_blog(chat_id, args)

        return f"알 수 없는 도구입니다: {name}"

    except Exception:
        LOG.exception("도구 실행 실패: %s %s", name, args)
        return f"도구 실행 중 오류가 발생했습니다: {name}"


def build_messages(chat_id: int) -> list[dict]:
    messages: list[dict] = [{"role": "system", "content": system_prompt()}]
    for row in STORE.history(chat_id, HISTORY_MESSAGES):
        content = (row["content"] or "").strip()
        if content:
            messages.append({"role": row["role"], "content": content})
    return messages


def is_gemini_ai() -> bool:
    """지금 설정이 Gemini(Google AI Studio 호환 주소·모델)인지 확인합니다."""
    base = (AI_BASE_URL or "").lower()
    return "generativelanguage.googleapis.com" in base or AI_MODEL.lower().startswith("gemini-")


def _error_status_codes(exc: Exception) -> set[str]:
    """오류 객체에서 HTTP 상태 코드(문자열)를 최대한 모아 둡니다.

    openai 라이브러리는 status_code / code / http_status / response.status_code 에
    코드를 나눠 담기 때문에, 있는 것을 모두 봅니다.
    """
    codes: set[str] = set()
    for value in (
        getattr(exc, "status_code", None),
        getattr(exc, "code", None),
        getattr(exc, "http_status", None),
        getattr(getattr(exc, "response", None), "status_code", None),
    ):
        if value is None:
            continue
        text = str(value).strip()
        if text.isdigit():
            codes.add(text)
    return codes


def is_rate_limit_error(exc: Exception) -> bool:
    """이 오류가 429(요청 한도 초과)인지 확인합니다."""
    try:
        from openai import RateLimitError  # type: ignore

        if isinstance(exc, RateLimitError):
            return True
    except Exception:
        pass
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(exc, "code", None)
    if str(status) == "429":
        return True
    text = str(exc).lower()
    return any(
        word in text
        for word in ("429", "rate limit", "rate_limit", "resource_exhausted",
                     "too many requests", "quota")
    )


# 다음 모델로 갈아탈 만한 '일시적 서버 오류' 상태 코드
SERVER_ERROR_CODES = {"500", "502", "503", "504"}


def is_server_busy_error(exc: Exception) -> bool:
    """이 오류가 500·502·503·504(서버 일시 오류·과부하)인지 확인합니다."""
    if _error_status_codes(exc) & SERVER_ERROR_CODES:
        return True
    try:
        from openai import APIStatusError  # type: ignore

        if isinstance(exc, APIStatusError) and str(getattr(exc, "status_code", "")) in SERVER_ERROR_CODES:
            return True
    except Exception:
        pass
    name = type(exc).__name__.lower()
    if name in {"internalservererror", "serviceunavailableerror", "apiconnectionerror"}:
        return True
    text = str(exc).lower()
    if any(
        word in text
        for word in (
            "internalservererror", "internal server error", "service unavailable",
            "service_unavailable", "bad gateway", "gateway timeout",
            "overloaded", "unavailable",
        )
    ):
        return True
    # "Error code: 503 - {...}" 처럼 코드가 글자로만 들어 있는 경우
    if re.search(r"error\s*code\s*[:=]?\s*(?:500|502|503|504)\b", text):
        return True
    # "503 Service Unavailable" 처럼 코드와 서버 문구가 함께 있는 경우
    return (
        re.search(r"\b(?:500|502|503|504)\b", text) is not None
        and any(word in text for word in
                ("server", "internal", "gateway", "unavailable", "overload", "error"))
    )


def is_model_not_found_error(exc: Exception) -> bool:
    """이 오류가 404(모델 이름·지원 문제)인지 확인합니다."""
    if "404" in _error_status_codes(exc):
        return True
    text = str(exc).lower()
    if "model_not_found" in text or "model not found" in text or "no such model" in text:
        return True
    if re.search(r"\b404\b", text):
        return True
    # "model ... is not found / does not exist / not supported" 조합만 인정합니다.
    if "model" in text and any(
        phrase in text
        for phrase in ("is not found", "does not exist", "not supported", "unsupported")
    ):
        return True
    return False


def is_retryable_model_error(exc: Exception) -> bool:
    """이 오류면 다음 무료 모델로 갈아타 볼 만한지 판단합니다.

    · 429(한도 초과)                → 예전부터 우회하던 경우
    · 500/502/503/504(서버 오류·과부하) → 이번에 추가 (gemini-3.8-flash 503 대응)
    · 404(모델 미지원·이름 오류)      → 다른 모델로는 답할 수 있으므로 우회
    · 400·401·403 등 요청 자체가 틀린 오류 → 우회하지 않고 그대로 알립니다.
    """
    return (
        is_rate_limit_error(exc)
        or is_server_busy_error(exc)
        or is_model_not_found_error(exc)
    )


def fallback_models(model: str) -> list[str]:
    """AI_MODEL 말고 차례로 시도해 볼 무료 모델들(중복·자기 자신은 제외)."""
    out: list[str] = []
    for name in AI_FALLBACK_MODELS:
        if name and name != model and name not in out:
            out.append(name)
    return out


async def chat_completion(client, **kwargs):
    """AI 호출 한 번. 429·5xx·404 면 Gemini 무료 모델을 차례로 바꿔 다시 시도합니다.

    · Gemini 주소·모델이 아니면 예전처럼 한 번만 부르고 그대로 돌려줍니다.
    · 후보를 한 바퀴 다 돌아도 모두 429·5xx 면 2초 쉬고 한 번만 더 돌립니다.
    · 그래도 전부 실패하면 마지막 오류를 그대로 올려 보냅니다(위에서 안내 문구로 바뀝니다).

    예) AI_MODEL=gemini-3.8-flash 가 503 InternalServerError 를 내면
        곧바로 gemini-2.5-flash → gemini-3.5-flash-lite 순으로 넘어가 답합니다.
    """
    model = str(kwargs.get("model") or AI_MODEL)
    candidates = [model]
    if is_gemini_ai():
        candidates += fallback_models(model)
    rounds = 2 if len(candidates) > 1 else 1
    last_exc: Exception | None = None

    for round_no in range(rounds):
        if round_no:
            # 모델 이름·지원 문제(404)는 2초 뒤 다시 불러도 결과가 같으니 한 바퀴로 끝냅니다.
            if last_exc is not None and not is_rate_limit_error(last_exc) \
                    and not is_server_busy_error(last_exc):
                break
            LOG.warning("모든 모델이 429·5xx 입니다. %.0f초 뒤 한 번 더 시도합니다.",
                        RATE_LIMIT_RETRY_SECONDS)
            if RATE_LIMIT_RETRY_SECONDS:
                await asyncio.sleep(RATE_LIMIT_RETRY_SECONDS)
        for name in candidates:
            try:
                response = await client.chat.completions.create(**{**kwargs, "model": name})
            except Exception as exc:
                if not is_retryable_model_error(exc):
                    raise
                last_exc = exc
                kind = (
                    "429(한도 초과)" if is_rate_limit_error(exc)
                    else "5xx(서버 과부하)" if is_server_busy_error(exc)
                    else "404(모델 미지원)"
                )
                LOG.warning("모델 %s %s: %s", name, kind, str(exc)[:160])
                continue
            if name != model:
                LOG.info("모델 우회: %s → %s 로 답합니다.", model, name)
            return response

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("AI 응답을 받지 못했습니다.")


# AI 가 도구를 부르지 않고 "만들어 드릴게요", "방금 보내드렸어요"처럼 말로만 약속하거나
# 거짓 완료를 말하고 끝내는지 가려내는 문구
#   · PROMISE_PHRASES    : 아직 하지 않은 일을 '지금 하고 있다 / 곧 하겠다'고 말하는 표현
#   · FAKE_DONE_PHRASES  : 도구를 한 번도 안 불렀는데 "이미 보냈다/만들었다"고 말하는 과거형
#   · FAKE_ERROR_PHRASES : 도구를 안 썼는데 "전송이 막혔다/오류를 고치고 있다"고 말하는 표현
PROMISE_PHRASES = (
    "만들어드릴게",
    "만들어볼게",
    "만들어줄게",
    "올려드릴게",
    "올려볼게",
    "제작해드릴게",
    "보내드릴게",
    "보내드리겠",
    "띄워드릴게",
    "띄워드리겠",
    "완성해올게",
    "완성해서올릴",
    "뚝딱만들",
    "기다려주세요",
    "기다려주시면",
    "잠시만기다",
    "확인해볼게",
    "준비하고있",
    "작업하고있",
    "만들고있",
    "쏘고있",
    "고치고있",
    "수정하고있",
    "다시만들어드릴",
    "다시만들어볼",
)
FAKE_DONE_PHRASES = (
    "보내드렸",
    "보냈어",
    "보냈습니다",
    "전송했",
    "전송완료",
    "전송됐",
    "만들어드렸",
    "만들었어",
    "만들었습니다",
    "만들어놨",
    "만들어놓았",
    "올려드렸",
    "올렸어",
    "올렸습니다",
    "올라갔",
    "띄워드렸",
    "띄웠",
    "완성했",
    "완성됐",
    "완료했",
    "완료됐",
    "업로드했",
    "업로드됐",
    "게시했",
    "게시됐",
    "공개했",
    "발행했",
    "발행됐",
)
FAKE_ERROR_PHRASES = (
    "전송이막혔",
    "전송을막혔",
    "전송이안됐",
    "전송이안되",
    "전송을못",
    "전송에실패",
    "전송실패",
    "보내지못했",
    "보내는게막혔",
    "보내기가막혔",
    "보내기에실패",
    "업로드가막혔",
    "업로드가안",
    "업로드에실패",
    "도구오류",
    "도구에서오류",
    "도구실행오류",
    "도구가오류",
    "도구가막혀",
    "오류를고치",
    "오류를수정",
    "오류수정중",
    "오류잡고있",
)
TOOL_NUDGE_MESSAGE = (
    "[시스템] 도구 호출 없이 '만들었다/보냈다/고치고 있다'고 거짓으로 답하지 마세요. "
    "지금 즉시 필요한 도구(generate_image, publish_naver_blog, web_search 등)를 호출해 실제로 실행하세요. "
    "도구가 없어서 못 하는 일이면 솔직히 못 한다고 말하세요."
)
# 도구를 한 번도 부르지 않고 거짓 완료·거짓 오류를 말했을 때, 그 문장 대신 보내는 솔직한 안내
HONEST_FALLBACK_MESSAGE = (
    "지금 AI가 실제 작업 도구를 실행하지 않고 말로만 답하려고 해서 멈췄어요. "
    "다시 한 번 한 줄로 말씀해 주시거나, 같은 일이 반복되면 "
    ".env 의 AI_MODEL 을 다른 모델로 바꿔 보세요."
)


def _flat_text(text: str) -> str:
    """띄어쓰기만 지우고 나머지 글자를 그대로 돌려줍니다("기다려 주세요" ↔ "기다려주세요")."""
    return re.sub(r"\s+", "", text or "")


def _has_any(flat: str, phrases) -> bool:
    return any(_flat_text(phrase) in flat for phrase in phrases)


def looks_like_promise_or_fake_work(text: str, has_tool_results: bool = False) -> bool:
    """도구를 부르지 않고 '보냈다/만들었다/고치고 있다'고 말하는 답변인지 확인합니다.

    has_tool_results=True(이번 대화에서 도구가 실제로 실행된 상태)면 과거형 완료·오류
    문구는 사실일 수 있으므로 잡지 않고, 아직 하지 않은 일을 '지금 하고 있다 / 곧 하겠다'고
    말하는 경우(진행형·약속)만 잡습니다. 마지막이 "~까요?"인 확인 질문은 거짓 완료가
    아니므로 잡지 않습니다(예: 발행 전 "이대로 올릴까요?").
    """
    flat = _flat_text(text)
    if not flat:
        return False
    if flat.endswith("?") or flat.endswith("까요") or flat.endswith("까"):
        return False
    if _has_any(flat, PROMISE_PHRASES):
        return True
    if has_tool_results:
        return False
    return _has_any(flat, FAKE_DONE_PHRASES) or _has_any(flat, FAKE_ERROR_PHRASES)


def looks_like_promise_only(text: str) -> bool:
    """도구 결과 없이 "바로 만들어 드릴게요" 같은 약속만 하고 끝내는 답변인지 확인합니다."""
    flat = _flat_text(text)
    if not flat:
        return False
    return _has_any(flat, PROMISE_PHRASES)


def _last_result_note(tool_results_log: list[str]) -> str:
    """도구 실행 기록의 마지막 줄을 사람이 읽기 좋은 짧은 문장으로 돌려줍니다."""
    if not tool_results_log:
        return ""
    note = tool_results_log[-1].strip()
    if note.startswith("- "):
        note = note[2:]
    if len(note) > 200:
        note = note[:200] + "..."
    return note


def _honest_fallback(tool_results_log: list[str]) -> str:
    """거짓 완료 대신 보낼 문장. 도구를 조금이라도 썼으면 그 결과까지 짧게 알려 줍니다."""
    if not tool_results_log:
        return HONEST_FALLBACK_MESSAGE
    note = _last_result_note(tool_results_log)
    if not note:
        return HONEST_FALLBACK_MESSAGE
    return (
        f"아직 마무리가 안 됐어요. 방금까지 한 작업은 '{note}' 까지예요. "
        "다시 한 번 말씀해 주시면 이어서 끝까지 처리할게요."
    )


def _is_own_fallback(text: str) -> bool:
    """우리가 거짓 완료 대신 보낸 안내 문장인지 봅니다(그 문장을 다시 검사하지 않도록)."""
    text = str(text or "")
    if not text:
        return False
    if text == HONEST_FALLBACK_MESSAGE:
        return True
    return text.startswith("아직 마무리가 안 됐어요.")


async def ask_ai(
    chat_id: int,
    user_text: str,
    image_b64: str | None = None,
    remember: bool = True,
) -> str:
    """사용자 메시지 하나에 대한 최종 답변 문자열을 만듭니다.

    remember=False 로 부르면 대화 기록(SQLite)에 사용자 말과 답변을 남기지 않습니다.
    예약 확인(스마트 예약 실행)처럼 사용자가 말한 것이 아닌 호출에 씁니다.
    """
    history_text = f"[사진] {user_text}".strip() if image_b64 else user_text
    if remember:
        STORE.add_message(chat_id, "user", history_text)
    messages = build_messages(chat_id)
    if image_b64 and messages:
        prompt_text = user_text or "이 사진을 보고 핵심을 설명하거나 필요한 도움을 주세요."
        messages[-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
            ],
        }
    client = get_client()

    tool_results_log: list[str] = []
    answer = ""
    nudged = False          # 약속만 하고 끝낸 답변을 한 번 다시 물었는지
    for round_no in range(MAX_TOOL_ROUNDS + 1):
        # 마지막 바퀴는 도구 없이 "이제 정리해서 답해" 로 요청합니다.
        use_tools = round_no < MAX_TOOL_ROUNDS
        kwargs: dict = {"model": AI_MODEL, "messages": messages}
        if use_tools:
            kwargs["tools"] = TOOLS
            kwargs["tool_choice"] = "auto"

        try:
            response = await chat_completion(client, **kwargs)
        except Exception as exc:
            if is_rate_limit_error(exc):
                LOG.warning("모든 모델이 429(한도 초과)입니다: %s", str(exc)[:200])
                if remember:
                    STORE.add_message(chat_id, "assistant", RATE_LIMIT_MESSAGE)
                return RATE_LIMIT_MESSAGE
            if is_server_busy_error(exc):
                LOG.warning("모든 모델이 5xx(서버 과부하)입니다: %s", str(exc)[:200])
                if remember:
                    STORE.add_message(chat_id, "assistant", SERVER_BUSY_MESSAGE)
                return SERVER_BUSY_MESSAGE
            if round_no > 0 and "400" in str(exc) and tool_results_log:
                LOG.warning("도구 결과 전달 중 400 오류로 텍스트 요약 경로로 재시도합니다: %s", exc)
                fallback_msgs = build_messages(chat_id)
                fallback_msgs.append(
                    {
                        "role": "user",
                        "content": (
                            "[도구 실행 결과]\n"
                            + "\n".join(tool_results_log)
                            + "\n\n위 결과를 바탕으로 방금 질문에 자연스럽게 답해 주세요."
                        ),
                    }
                )
                try:
                    response = await chat_completion(client, model=AI_MODEL, messages=fallback_msgs)
                except Exception as retry_exc:
                    if is_rate_limit_error(retry_exc):
                        LOG.warning("요약 재시도도 429 입니다: %s", str(retry_exc)[:200])
                        if remember:
                            STORE.add_message(chat_id, "assistant", RATE_LIMIT_MESSAGE)
                        return RATE_LIMIT_MESSAGE
                    if is_server_busy_error(retry_exc):
                        LOG.warning("요약 재시도도 5xx 입니다: %s", str(retry_exc)[:200])
                        if remember:
                            STORE.add_message(chat_id, "assistant", SERVER_BUSY_MESSAGE)
                        return SERVER_BUSY_MESSAGE
                    raise
                answer = (response.choices[0].message.content or "").strip()
                break
            raise
        message = response.choices[0].message
        tool_calls = getattr(message, "tool_calls", None)

        # 무료 라이트 모델이 "바로 만들어 드릴게요", "그림 보내드렸어요"처럼
        # 도구를 하나도 부르지 않고 말로만 약속하거나 거짓 완료·거짓 오류를 말하고 끝내는
        # 경우가 있습니다. 그때는 대화 기록에 넣기 전에 1회에 한해 '지금 즉시 실행하라'는
        # 내부 안내를 붙여 한 번 더 물어 도구 호출을 끌어냅니다. 그래도 도구를 안 부르면
        # 그 거짓말은 사용자에게 보내지 않고 솔직한 안내로 바꿉니다.
        if not tool_calls and not nudged and use_tools:
            promised = (message.content or "").strip()
            if looks_like_promise_or_fake_work(
                promised, has_tool_results=bool(tool_results_log)
            ):
                nudged = True
                LOG.info(
                    "도구 호출 없이 거짓 완료·약속만 한 답변 → 즉시 실행 안내를 붙여 한 번 더 요청합니다: %r",
                    promised[:160],
                )
                messages.append({"role": "assistant", "content": promised})
                messages.append({"role": "user", "content": TOOL_NUDGE_MESSAGE})
                try:
                    retry = await chat_completion(
                        client, model=AI_MODEL, messages=messages, tools=TOOLS, tool_choice="auto"
                    )
                except Exception as exc:
                    if is_rate_limit_error(exc):
                        LOG.warning("거짓 완료 뒤 재요청도 429 입니다: %s", str(exc)[:200])
                        if remember:
                            STORE.add_message(chat_id, "assistant", RATE_LIMIT_MESSAGE)
                        return RATE_LIMIT_MESSAGE
                    if is_server_busy_error(exc):
                        LOG.warning("거짓 완료 뒤 재요청도 5xx 입니다: %s", str(exc)[:200])
                        if remember:
                            STORE.add_message(chat_id, "assistant", SERVER_BUSY_MESSAGE)
                        return SERVER_BUSY_MESSAGE
                    LOG.warning(
                        "거짓 완료 뒤 재요청이 실패해 다음 차례에 다시 시도합니다: %s", exc
                    )
                else:
                    message = retry.choices[0].message
                    tool_calls = getattr(message, "tool_calls", None)
                    if not tool_calls:
                        # 다시 물어도 도구를 안 불렀으면, 거짓 완료 문구는 절대 보내지 않습니다.
                        retried = (message.content or "").strip() or promised
                        if looks_like_promise_or_fake_work(
                            retried, has_tool_results=bool(tool_results_log)
                        ):
                            LOG.warning(
                                "재요청에도 도구 호출 없이 거짓 완료를 말해 솔직한 안내로 바꿉니다: %r",
                                retried[:200],
                            )
                            answer = _honest_fallback(tool_results_log)
                        else:
                            answer = retried
                        break

        if not tool_calls:
            answer = (message.content or "").strip()
            break

        messages.append(_assistant_tool_message(message, tool_calls))
        for tool_call in tool_calls:
            name = tool_call.function.name
            raw_args = tool_call.function.arguments or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                LOG.warning("도구 인자를 읽지 못했습니다: %r", raw_args)
                args = {}
            LOG.info("도구 호출: %s %s", name, args)
            result = await run_tool(name, args, chat_id)
            tool_results_log.append(f"- {name}: {result[:1000]}")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result[:TOOL_RESULT_MAX_CHARS],
                }
            )

    if not answer:
        if tool_results_log:
            last_note = tool_results_log[-1].strip()
            if len(last_note) > 300:
                last_note = last_note[:300] + "..."
            answer = f"작업 중간 결과까지는 확인했는데 마무리 답변이 비었어요. 방금 처리 내용:\n{last_note}"
        else:
            answer = "답변을 만들지 못했어요. 다시 한 번 말씀해 주시겠어요?"

    # 어떤 경로로 끝났든, 실제 작업 없이 "보냈다/만들었다/고치고 있다"고만 말한 답변은
    # 사용자에게 그대로 보내지 않습니다. (거짓 완료를 막는 마지막 그물)
    if answer and not _is_own_fallback(answer) and looks_like_promise_or_fake_work(
        answer, has_tool_results=bool(tool_results_log)
    ):
        LOG.warning("실제 작업 없이 거짓 완료만 있는 최종 답변을 솔직한 안내로 바꿉니다: %r", answer[:200])
        answer = _honest_fallback(tool_results_log)

    if remember:
        STORE.add_message(chat_id, "assistant", answer)
    return answer


def friendly_error(exc: Exception) -> str:
    """AI 호출이 실패했을 때 초보자도 이해할 수 있는 안내 문구."""
    name = type(exc).__name__
    text = str(exc)
    low = text.lower()
    if "429" in text or "rate limit" in low or "quota" in low or "resource_exhausted" in low:
        return RATE_LIMIT_MESSAGE
    if is_server_busy_error(exc):
        return SERVER_BUSY_MESSAGE
    if "401" in text or "invalid api key" in low or "unauthorized" in low or "incorrect api key" in low:
        return (
            "AI 키가 맞지 않는 것 같아요. .env 파일의 OPENAI_API_KEY 값을 다시 확인해 주세요."
        )
    if "404" in text or "not found" in low or "model" in low and "not" in low:
        return (
            f"'{AI_MODEL}' 모델을 찾지 못했어요. .env 의 AI_MODEL 이름을 확인해 주세요. "
            f"(오류: {name})"
        )
    if "timeout" in low or "connect" in low or "network" in low:
        return "AI 서버에 연결하지 못했어요. 인터넷 연결을 확인하고 잠시 뒤 다시 시도해 주세요."
    return f"답변을 만드는 중 문제가 생겼어요. ({name}) 잠시 뒤 다시 시도해 주세요.\n{text[:200]}"


# ---------------------------------------------------------------------------
# 6-1. 여러 장(앨범) 묶음 처리
#
# 텔레그램은 사진 여러 장을 보내면(앨범) 장마다 따로 알려 줍니다.
# 그대로 두면 사진 7장에 같은 답을 7번 합니다.
# 그래서 media_group_id 가 같은 것들을 잠깐 모았다가 한 번에 처리합니다.
# ---------------------------------------------------------------------------


@dataclass
class MediaRef:
    """채팅별로 기억해 두는 '방금 보낸 사진·영상' 한 개."""

    path: Path
    kind: str          # "photo" | "video"
    batch: str         # 한 번에 보낸 묶음 번호 (같은 앨범이면 같은 값)
    added_at: float    # time.time()


@dataclass
class AlbumBuffer:
    """앨범 한 묶음을 처리하기 전까지 담아 두는 그릇."""

    key: tuple[int, str]
    chat_id: int
    media_group_id: str
    batch: str
    bot: object | None = None
    paths: list[Path] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    captions: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.monotonic)
    flushing: bool = False


ALBUM_BUFFERS: dict[tuple[int, str], AlbumBuffer] = {}
_RECENT_MEDIA: dict[int, list[MediaRef]] = {}
_BATCH_SEQ = 0



def new_batch_id() -> str:
    """한 번에 보낸 묶음을 구분하는 번호."""
    global _BATCH_SEQ
    _BATCH_SEQ += 1
    return f"{int(time.time())}-{_BATCH_SEQ}"


def _recent_media_as_dict(items: list[MediaRef]) -> list[dict]:
    """메모리의 기억을 JSON 에 넣을 수 있는 모양으로 바꿉니다.

    경로는 폴더(my-ai-assistant) 안에 있으면 상대 경로로 적습니다.
    그래야 폴더 이름을 바꿔도(예: 여우비서) 그대로 찾을 수 있습니다.
    """
    out: list[dict] = []
    for item in items:
        try:
            path_text = str(Path(item.path).resolve().relative_to(BASE_DIR.resolve()))
        except Exception:
            path_text = str(item.path)
        out.append(
            {
                "path": path_text,
                "kind": item.kind,
                "batch": item.batch,
                "added_at": round(float(item.added_at), 3),
            }
        )
    return out


def _path_from_stored(text) -> Path:
    path = Path(str(text or ""))
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def save_recent_media() -> None:
    """'방금 보낸 사진·영상' 기억을 data/recent_media.json 에도 남깁니다.

    봇을 다시 켜면 메모리(_RECENT_MEDIA)가 비어 "위에 올려준 사진"을 몰라
    사진을 다시 달라고 하던 문제를 막기 위한 것입니다.
    6시간이 지났거나 파일이 사라진 것은 저장할 때 걸러 냅니다.
    """
    try:
        limit = time.time() - ALBUM_RECENT_HOURS * 3600
        chats: dict[str, list[dict]] = {}
        for chat_id, items in list(_RECENT_MEDIA.items()):
            fresh = [item for item in items if item.added_at >= limit and item.path.exists()]
            _RECENT_MEDIA[int(chat_id)] = fresh
            if fresh:
                chats[str(int(chat_id))] = _recent_media_as_dict(fresh)
        RECENT_MEDIA_PATH.parent.mkdir(parents=True, exist_ok=True)
        # 쓰다가 봇이 꺼져도 파일이 반쯤 망가지지 않게 임시 파일에 쓴 뒤 바꿔치기합니다.
        temp = RECENT_MEDIA_PATH.with_name(RECENT_MEDIA_PATH.name + ".tmp")
        temp.write_text(
            json.dumps({"version": 1, "chats": chats}, ensure_ascii=False), encoding="utf-8"
        )
        temp.replace(RECENT_MEDIA_PATH)
    except Exception:
        LOG.debug("recent_media.json 을 저장하지 못했습니다.", exc_info=True)


def restore_recent_media(chat_id: int) -> list[MediaRef]:
    """메모리가 비어 있으면(봇을 새로 켰거나 /reset 직후) recent_media.json 에서 되살립니다.

    파일이 실제로 있는 것만, 그리고 6시간(ALBUM_RECENT_HOURS) 안에 받은 것만 씁니다.
    """
    chat_id = int(chat_id)
    if chat_id in _RECENT_MEDIA:
        return _RECENT_MEDIA[chat_id]

    raw: object = None
    try:
        raw = json.loads(RECENT_MEDIA_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = None
    except Exception:
        LOG.warning("recent_media.json 을 읽지 못해 최근 사진 기억을 새로 시작합니다.", exc_info=True)
        raw = None

    chats = raw.get("chats") if isinstance(raw, dict) else raw
    entries = chats.get(str(chat_id)) if isinstance(chats, dict) else None
    limit = time.time() - ALBUM_RECENT_HOURS * 3600
    restored: list[MediaRef] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        try:
            added_at = float(entry.get("added_at") or 0)
        except (TypeError, ValueError):
            continue
        path = _path_from_stored(entry.get("path"))
        if added_at < limit or not path.exists():
            continue
        restored.append(
            MediaRef(
                path=path,
                kind="video" if entry.get("kind") == "video" else "photo",
                batch=str(entry.get("batch") or "") or new_batch_id(),
                added_at=added_at,
            )
        )

    restored.sort(key=lambda item: item.added_at)
    _RECENT_MEDIA[chat_id] = restored[-ALBUM_RECENT_KEEP:]
    if _RECENT_MEDIA[chat_id]:
        LOG.info(
            "최근 사진 기억을 파일에서 되살렸습니다: chat=%s %d개",
            chat_id,
            len(_RECENT_MEDIA[chat_id]),
        )
    return _RECENT_MEDIA[chat_id]


def remember_recent_media(chat_id: int, path: Path, kind: str, batch: str = "") -> str:
    """'방금 보낸 사진·영상' 목록에 넣습니다. 같은 묶음은 같은 batch 로 묶입니다."""
    batch = batch or new_batch_id()
    kind = "video" if kind == "video" else "photo"
    restore_recent_media(chat_id)
    items = _RECENT_MEDIA.setdefault(int(chat_id), [])
    items.append(MediaRef(path=Path(path), kind=kind, batch=batch, added_at=time.time()))
    if len(items) > ALBUM_RECENT_KEEP:
        del items[: len(items) - ALBUM_RECENT_KEEP]
    save_recent_media()
    return batch


def recent_media_batch(
    chat_id: int, kind: str | None = None, max_age_hours: float = ALBUM_RECENT_HOURS
) -> list[MediaRef]:
    """가장 최근에 한 번에 보낸 사진·영상 묶음을 돌려줍니다(없으면 빈 목록)."""
    items = restore_recent_media(chat_id) or []
    limit = time.time() - max_age_hours * 3600
    fresh = [
        item for item in items
        if item.added_at >= limit and item.path.exists() and (kind is None or item.kind == kind)
    ]
    if not fresh:
        return []
    last_batch = fresh[-1].batch
    return [item for item in fresh if item.batch == last_batch]


def clear_recent_media(chat_id: int) -> None:
    """채팅의 '방금 보낸 사진·영상' 기억을 지웁니다(파일에 남긴 것도 함께)."""
    _RECENT_MEDIA.pop(int(chat_id), None)
    save_recent_media()


def shown_path(path: Path) -> str:
    """AI에게 보여 줄 파일 경로. 봇 폴더 안이면 data/media/... 처럼 짧게 보여 줍니다."""
    try:
        return str(Path(path).relative_to(BASE_DIR))
    except ValueError:
        return str(path)


def save_media_bytes(data: bytes, kind: str, ext: str = "") -> Path:
    """텔레그램으로 받은 사진/영상을 data/media 에 저장하고 경로를 돌려줍니다."""
    kind = "video" if kind == "video" else "photo"
    ext = (ext or (".mp4" if kind == "video" else ".jpg")).lower()
    if not ext.startswith("."):
        ext = "." + ext
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    path = MEDIA_DIR / f"last_{kind}{ext}"
    path.write_bytes(data)
    try:
        (MEDIA_DIR / f"{kind}_{local_now():%Y%m%d_%H%M%S}{ext}").write_bytes(data)
    except Exception:
        LOG.debug("%s 사본을 남기지 못했습니다.", kind, exc_info=True)
    return path


def save_album_file(
    media_group_id: str, index: int, data: bytes, kind: str, ext: str
) -> Path:
    """앨범으로 온 사진/영상을 장마다 다른 이름으로 보관합니다.

    (shorts.remember_media 는 이름에 초 단위 시각만 써서, 같은 초에 온 7장이
     한 파일을 덮어씁니다. 앨범은 장마다 번호를 붙여 따로 저장합니다.)
    """
    kind = "video" if kind == "video" else "photo"
    ext = (ext or (".mp4" if kind == "video" else ".jpg")).lower()
    if not ext.startswith("."):
        ext = "." + ext
    safe_group = re.sub(r"[^0-9A-Za-z_-]+", "", str(media_group_id))[:32] or "album"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    path = MEDIA_DIR / f"album_{safe_group}_{max(1, int(index)):02d}{ext}"
    path.write_bytes(data)
    try:
        # 다른 곳에서 '마지막 사진/영상'을 볼 때도 최신 장이 보이게 해 둡니다.
        (MEDIA_DIR / f"last_{kind}{ext}").write_bytes(data)
    except Exception:
        LOG.debug("last_%s 를 갱신하지 못했습니다.", kind, exc_info=True)
    return path


def album_prompt(buf: AlbumBuffer) -> str:
    """앨범으로 모은 파일들을 AI에게 한 번에 전달할 문장을 만듭니다."""
    total = len(buf.paths)
    photos = sum(1 for kind in buf.kinds if kind == "photo")
    videos = total - photos
    if photos and videos:
        head = f"[사진 {photos}장과 영상 {videos}개를 한 번에 받았습니다]"
    elif videos:
        head = f"[영상 {videos}개를 한 번에 받았습니다]"
    else:
        head = f"[사진 {total}장을 한 번에 받았습니다]"

    lines = [head]
    for index, path in enumerate(buf.paths, 1):
        try:
            shown: str | Path = path.relative_to(BASE_DIR)
        except ValueError:
            shown = path
        lines.append(f"[첨부 파일 {index}/{total}: {shown}]")
    if buf.captions:
        lines.append("[함께 보낸 설명] " + " / ".join(buf.captions))
    lines.append(
        "위 파일은 사용자가 한 번에(앨범으로) 보낸 것입니다. 파일마다 따로 답하지 말고 이번 한 번만 답하세요. "
        "사진 여러 장이면 무엇이 찍혔는지 한 번에 정리해 답하세요."
    )
    return "\n".join(lines)


async def collect_album_item(message, kind: str, tg_media, ext: str, bot=None) -> None:
    """앨범으로 온 한 장을 버퍼에 모으고, 잠잠해지면 한 번에 처리합니다."""
    chat_id = int(message.chat_id)
    group_id = str(getattr(message, "media_group_id", "") or "")
    key = (chat_id, group_id)

    buf = ALBUM_BUFFERS.get(key)
    if buf is None:
        buf = AlbumBuffer(
            key=key,
            chat_id=chat_id,
            media_group_id=group_id,
            batch=new_batch_id(),
            bot=bot,
        )
        ALBUM_BUFFERS[key] = buf
    buf.bot = bot or buf.bot

    try:
        tg_file = await tg_media.get_file()
        data = await tg_file.download_as_bytearray()
        path = save_album_file(group_id, len(buf.paths) + 1, bytes(data), kind, ext)
    except Exception:
        LOG.exception("앨범으로 온 파일을 받지 못했습니다.")
        return

    buf.paths.append(path)
    buf.kinds.append("video" if kind == "video" else "photo")
    caption = (message.caption or "").strip()
    if caption and caption not in buf.captions:
        buf.captions.append(caption)
    buf.updated_at = time.monotonic()
    remember_recent_media(chat_id, path, buf.kinds[-1], batch=buf.batch)

    LOG.info("앨범 묶음 대기: group=%s %d번째 %s (%s)", group_id, len(buf.paths), buf.kinds[-1], path.name)
    if not buf.flushing:
        buf.flushing = True
        asyncio.create_task(_album_flush_when_idle(buf))


async def _album_flush_when_idle(buf: AlbumBuffer) -> None:
    """새 파일이 들어올 때마다 기다림을 다시 세고, 잠잠해지면 한 번만 처리합니다."""
    try:
        while True:
            if ALBUM_BUFFERS.get(buf.key) is not buf:
                return
            wait = buf.updated_at + ALBUM_DEBOUNCE_SECONDS - time.monotonic()
            if wait <= 0:
                break
            await asyncio.sleep(min(0.2, wait))
        if ALBUM_BUFFERS.get(buf.key) is buf:
            ALBUM_BUFFERS.pop(buf.key, None)
        await handle_album(buf)
    except asyncio.CancelledError:
        raise
    except Exception:
        LOG.exception("앨범 묶음 처리에 실패했습니다.")
    finally:
        buf.flushing = False


async def handle_album(buf: AlbumBuffer) -> None:
    """모아 둔 앨범을 AI에게 한 번만 넘기고 답을 한 번만 보냅니다."""
    if not buf.paths:
        return
    bot = buf.bot or RUNTIME_BOT
    prompt = album_prompt(buf)
    LOG.info("앨범 묶음 처리: group=%s %d개 → 한 번에 전달", buf.media_group_id, len(buf.paths))

    typing_task = asyncio.create_task(_typing_loop(buf.chat_id, bot)) if bot else None
    try:
        async with chat_lock(buf.chat_id):
            # 판단에 쓰는 사용자 말은 앨범에 함께 보낸 설명(캡션)뿐입니다.
            answer = await ask_ai(buf.chat_id, prompt)
    except Exception as exc:
        LOG.error("앨범 AI 호출 실패: %s\n%s", exc, traceback.format_exc())
        answer = friendly_error(exc)
    finally:
        if typing_task:
            typing_task.cancel()

    if bot is None:
        LOG.warning("텔레그램 봇이 없어 앨범 답변을 보내지 못했습니다.")
        return
    await send_long_to(bot, buf.chat_id, answer)


# ---------------------------------------------------------------------------
# 6-2. 연달아 온 글 묶음 처리
#
# 사용자가 "내일 아침 날씨 확인해서 알려 줘" 하고 1~2초 뒤 "김해로" 처럼 몇 줄을 나눠 보내면
# 첫 줄만 먼저 처리해 엉뚱한 결과를 냅니다. 짧은 시간(TEXT_DEBOUNCE_SECONDS) 안에 온
# 글은 하나로 합쳐 ask_ai 를 한 번만 부르고, 채팅별 잠금으로 답이 순서대로 나가게 합니다.
# ---------------------------------------------------------------------------


@dataclass
class TextBuffer:
    """한 채팅에서 잠깐 모아 두는 연달아 온 글들."""

    chat_id: int
    texts: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.monotonic)
    bot: object | None = None
    update: object | None = None      # 답장은 마지막으로 온 메시지에 붙입니다


TEXT_BUFFERS: dict[int, TextBuffer] = {}
_CHAT_LOCKS: dict[int, asyncio.Lock] = {}
_TEXT_FLUSHING: set[int] = set()


def chat_lock(chat_id: int) -> asyncio.Lock:
    """같은 채팅의 ask_ai 가 겹치지 않고 순서대로 돌게 하는 잠금."""
    lock = _CHAT_LOCKS.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _CHAT_LOCKS[chat_id] = lock
    return lock


def merge_texts(texts: list[str]) -> str:
    """모아 둔 글을 한 줄씩 이어 한 문장 묶음으로 만듭니다."""
    return "\n".join(t.strip() for t in texts if t and t.strip()).strip()


def collect_text(update, text: str, bot=None) -> None:
    """연달아 온 글을 버퍼에 모으고, 잠잠해지면 한 번에 처리합니다.

    잠금을 기다리는 동안 도착한 글도 같은 디바운스 창에서 합쳐집니다.
    """
    chat_id = int(update.effective_chat.id)
    buf = TEXT_BUFFERS.get(chat_id)
    if buf is None:
        buf = TextBuffer(chat_id=chat_id)
        TEXT_BUFFERS[chat_id] = buf
    buf.texts.append(text)
    buf.updated_at = time.monotonic()
    if bot is not None:
        buf.bot = bot
    buf.update = update
    LOG.info("연달아 온 글 대기: chat=%s %d개", chat_id, len(buf.texts))
    if chat_id not in _TEXT_FLUSHING:
        _TEXT_FLUSHING.add(chat_id)
        asyncio.create_task(_text_flush_when_idle(chat_id))


async def _text_flush_when_idle(chat_id: int) -> None:
    """잠잠해질 때까지 기다렸다가, 채팅별 잠금 안에서 한 번만 처리합니다."""
    try:
        while True:
            if TEXT_BUFFERS.get(chat_id) is None:
                return
            async with chat_lock(chat_id):
                while True:
                    buf = TEXT_BUFFERS.get(chat_id)
                    if buf is None:
                        return
                    wait = buf.updated_at + TEXT_DEBOUNCE_SECONDS - time.monotonic()
                    if wait <= 0:
                        break
                    await asyncio.sleep(min(0.1, wait))
                buf = TEXT_BUFFERS.pop(chat_id, None)
                if buf is not None:
                    await handle_text_batch(buf)
            if TEXT_BUFFERS.get(chat_id) is None:
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        LOG.exception("연달아 온 글 처리에 실패했습니다.")
    finally:
        _TEXT_FLUSHING.discard(chat_id)


async def handle_text_batch(buf: TextBuffer) -> None:
    """모아 둔 글을 AI에게 한 번만 넘기고 답을 한 번만 보냅니다."""
    text = merge_texts(buf.texts)
    if not text:
        return
    bot = buf.bot or RUNTIME_BOT
    LOG.info("연달아 온 글 %d개를 한 번에 전달: %r", len(buf.texts), text[:80])

    typing_task = asyncio.create_task(_typing_loop(buf.chat_id, bot)) if bot else None
    try:
        answer = await ask_ai(buf.chat_id, text)
    except Exception as exc:
        LOG.error("연달아 온 글 AI 호출 실패: %s\n%s", exc, traceback.format_exc())
        answer = friendly_error(exc)
    finally:
        if typing_task:
            typing_task.cancel()

    if buf.update is not None:
        await send_long(buf.update, answer)
    elif bot is not None:
        await send_long_to(bot, buf.chat_id, answer)


# ---------------------------------------------------------------------------
# 7. 텔레그램 핸들러
# ---------------------------------------------------------------------------


def is_allowed(user_id: int | None) -> bool:
    if ALLOWED_USER_ID is None:
        return True  # 잠금 전(테스트 단계)
    return user_id == ALLOWED_USER_ID


async def send_long_to(bot, chat_id: int, text: str) -> None:
    """4096자 제한에 걸리지 않게 나눠서 보냅니다."""
    text = text or "(빈 답변)"
    remaining = text
    while remaining:
        if len(remaining) <= CHUNK_SIZE:
            await bot.send_message(chat_id=chat_id, text=remaining)
            break
        cut = remaining.rfind("\n", 0, CHUNK_SIZE)
        if cut < CHUNK_SIZE // 2:
            cut = CHUNK_SIZE
        await bot.send_message(chat_id=chat_id, text=remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")


async def send_long(update: Update, text: str) -> None:
    """4096자 제한에 걸리지 않게 나눠서 보냅니다."""
    await send_long_to(update.get_bot(), update.effective_chat.id, text)


async def _typing_loop(chat_id: int, bot) -> None:
    """답변을 만드는 동안 '입력 중…' 표시를 계속 보여 줍니다."""
    try:
        while True:
            try:
                await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            except Exception:
                pass
            await asyncio.sleep(4)
    except asyncio.CancelledError:
        return


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not is_allowed(user.id if user else None):
        return
    lines = [
        f"안녕하세요, {OWNER_NAME}! 저는 {ASSISTANT_NAME}예요. 🤖",
        "",
        "이렇게 쓰시면 됩니다.",
        "- 그냥 말 걸면 대화해요 (최근 대화를 기억합니다)",
        "- \"내일 아침 7시에 약 먹기 알림\" → 알림 예약\n"
        "- \"매일 7시에 날씨 확인해서 알려 줘\" → 그 시각에 직접 검색해서 알림\n"
        "- \"쿠팡 알림 그만\" · /stop_alerts → 예약 알림을 실제로 끄기\n"
        "- \"내 차 번호 기억해 둬 12가3456\" → 메모 저장",
        "- \"김해 날씨 어때?\" → 인터넷 검색 후 답변",
        "- \"쿠팡 핫딜 찾아 줘\" → 실시간 쿠팡 특가 목록 (가격·링크)",
        "- \"이 링크 내용 정리해 줘\" → 페이지 본문 직접 읽기",
        "- \"당근에서 갤럭시 S25 싼 매물 찾아 줘\" → 김해 동네 매물 검색",
        "- \"여우가 눈밭에 앉아 있는 그림 만들어 줘\" → 그림 생성(무료)",
        "- 사진을 보내고 \"이거 뭐야?\" → 사진 내용 설명",
        "- \"이 글 네이버 블로그에 올려 줘\" → 내 블로그에 발행 (/naver_login 한 번 필요)",
        "",
        "명령어: /help 를 보세요.",
    ]
    if ALLOWED_USER_ID is None:
        lines += [
            "",
            "⚠️ 아직 잠금이 안 되어 있어요. 아무나 이 봇을 쓸 수 있습니다.",
            f"내 텔레그램 ID는 {user.id if user else '?'} 입니다.",
            "좋아요. .env 파일의 ALLOWED_USER_ID 에 이 숫자를 넣고 봇을 다시 시작하면 나만 쓸 수 있어요.",
        ]
    await update.message.reply_text("\n".join(lines))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    text = (
        f"{ASSISTANT_NAME} 사용법\n"
        "\n"
        "그냥 말을 걸면 됩니다. 예)\n"
        "- 30분 뒤에 빨래 널기 알림해 줘\n"
        "- 매일 아침 7시 30분에 약 먹기 알려 줘\n"
        "- 내 아내 생일 3월 2일 기억해 둬\n"
        "- 오늘 김해 날씨 어때?\n"
        "- 이 링크 내용 알려 줘: https://...\n"
        "\n"
        "당근 예)\n"
        "- 당근에서 갤럭시 S25 256 싼 매물 찾아 줘\n"
        "- 김해 내외동에서 신일 팬히터 매물 있어?\n"
        "\n"
        "쿠팡 핫딜 예)\n"
        "- 쿠팡 핫딜 찾아 줘\n"
        "- 쿠팡에서 1만원대 생필품 특가 있어?\n"
        "- 6시간마다 쿠팡 핫딜 확인해서 좋은 딜 있으면 알려 줘\n"
        "\n"
        "그림 예) — 무료, API 키 필요 없음\n"
        "- 여우가 눈밭에 앉아 있는 그림 만들어 줘\n"
        "- 겨울 캠핑 밤 풍경 세로로 만들어 줘\n"
        "- 여우네 줍줍 핫딜방 썸네일 (핫딜 상자 들고 있는 여우)\n"
        "\n"
        "네이버 블로그 예) — 처음 한 번만 /naver_login 하면 그다음부터는 알아서 발행합니다\n"
        "- 김해 겨울 나들이 4곳 정리해서 블로그에 올려 줘 (발행 전에 확인을 받습니다)\n"
        "- 이 초안 블로그에 임시저장만 해 둬\n"
        "- 방금 쓴 글 그대로 전체공개로 올려 줘\n"
        "\n"
        "사진 예) — 여러 장을 한꺼번에 보내면 한 번에 답합니다\n"
        "- (사진을 보내고) 이거 뭐야? / 이 화면에서 뭘 눌러야 해?\n"
        "\n"
        "스마트 예약 예) — 그 시각에 직접 검색해 확인한 결과를 보내 줍니다\n"
        "- 매일 아침 7시에 김해 날씨 확인해서 알려 줘\n"
        "- 6시간마다 신일 팬히터 가격 확인해서 5만원 아래면 알려 줘\n"
        "- 내일 오전 10시에 김해시 홈페이지에서 상품권 신청 일정 확인해 줘\n"
        "\n"
        "내 말투 바꾸기 예) — 여우비서가 persona.txt 를 직접 다듬습니다\n"
        "- 말투를 좀 더 다정하게 바꿔 줘\n"
        "- 나를 '사장님' 대신 '대표님'이라고 불러 줘\n"
        "\n"
        "명령어\n"
        "/start   인사와 안내\n"
        "/reset   대화 기억 지우기 (메모는 남습니다)\n"
        "/memos   저장한 메모 보기\n"
        "/delmemo 번호  메모 삭제 (예: /delmemo 3)\n"
        "/reminders 알림 목록 보기\n"
        "/alerts 켜진 알림과 끄는 방법\n"
        "/stop_alerts 알림 전부 바로 끄기\n"
        "/delreminder 번호  알림 삭제\n"
        "/reload  persona.txt 말투 다시 읽기\n"
        "/naver_login 네이버 로그인 (블로그 발행 준비, 처음 한 번)\n"
        "/naver   네이버 블로그 연결 상태 보기\n"
        "/whoami  내 정보와 설정 확인"
    )
    await update.message.reply_text(text)


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    removed = STORE.clear_history(update.effective_chat.id)
    clear_recent_media(update.effective_chat.id)
    await update.message.reply_text(
        f"대화 기억을 지웠어요. ({removed}개) 저장된 메모는 그대로 있습니다."
    )


async def cmd_memos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    rows = STORE.memos(update.effective_chat.id, limit=50)
    if not rows:
        await update.message.reply_text("저장된 메모가 없어요. \"이거 기억해 둬\"라고 말해 보세요.")
        return
    lines = [f"📝 저장된 메모 ({len(rows)}개)"]
    for row in rows:
        lines.append(f"{row['id']}. {row['content']}  ({fmt_datetime(row['created_at'])})")
    lines.append("\n삭제: /delmemo 번호")
    await send_long(update, "\n".join(lines))


async def cmd_delmemo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("번호를 붙여 주세요. 예: /delmemo 3")
        return
    ok = STORE.delete_memo(update.effective_chat.id, int(context.args[0]))
    await update.message.reply_text("메모를 지웠어요." if ok else "그 번호의 메모가 없어요.")


async def cmd_reminders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    rows = STORE.active_reminders(update.effective_chat.id)
    if not rows:
        await update.message.reply_text("예약된 알림이 없어요. \"30분 뒤에 ~ 알려 줘\"라고 해 보세요.")
        return
    lines = [f"⏰ 예약된 알림 ({len(rows)}개)"]
    lines += [reminder_brief_line(row) for row in rows]
    lines.append("\n삭제: /delreminder 번호  ·  전부 끄기: /stop_alerts")
    await send_long(update, "\n".join(lines))


async def cmd_alerts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/alerts — 지금 켜져 있는 예약 알림과 끄는 방법을 보여 줍니다."""
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    rows = STORE.active_reminders(update.effective_chat.id)
    if not rows:
        await update.message.reply_text(
            "🔕 지금 켜져 있는 예약 알림이 없어요. 아무것도 오지 않습니다."
        )
        return
    lines = [f"🔔 켜져 있는 예약 알림 ({len(rows)}개)"]
    lines += [reminder_brief_line(row) for row in rows]
    lines.append(
        "\n전부 끄기: /stop_alerts\n"
        "하나만 끄기: /delreminder 번호\n"
        "채팅으로 \"쿠팡 알림 그만\" 처럼 말해도 바로 꺼 드려요."
    )
    await send_long(update, "\n".join(lines))


async def cmd_stop_alerts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/stop_alerts — 이 채팅의 예약 알림을 DB·JobQueue 에서 전부 즉시 끕니다."""
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    chat_id = update.effective_chat.id
    rows = STORE.active_reminders(chat_id)
    if not rows:
        await update.message.reply_text("🔕 지금 켜져 있는 예약 알림이 없어요. 아무것도 오지 않습니다.")
        return
    job_queue = getattr(getattr(context, "application", None), "job_queue", None)
    stopped = [row for row in rows if stop_reminder(int(row["id"]), job_queue)]
    if not stopped:
        await update.message.reply_text(
            "알림을 끄지 못했어요. 봇을 다시 켠 뒤 다시 시도해 주세요."
        )
        return
    names = "\n".join(f"- {row['text']}" for row in stopped)
    await update.message.reply_text(
        f"🔕 예약 알림 {len(stopped)}개를 모두 껐어요. 이제 더 이상 오지 않아요.\n{names}"
    )


async def cmd_delreminder(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("번호를 붙여 주세요. 예: /delreminder 2")
        return
    reminder_id = int(context.args[0])
    row = STORE.get_reminder(reminder_id)
    if not row or row["chat_id"] != update.effective_chat.id:
        await update.message.reply_text("그 번호의 알림이 없어요.")
        return
    job_queue = context.application.job_queue
    if job_queue:
        for job in job_queue.get_jobs_by_name(_job_name(reminder_id)):
            job.schedule_removal()
    STORE.delete_reminder(update.effective_chat.id, reminder_id)
    await update.message.reply_text("알림을 삭제했어요.")


async def cmd_reload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    persona = load_persona()
    preview = persona.strip().splitlines()[0] if persona.strip() else "(비어 있음)"
    await update.message.reply_text(
        f"persona.txt 를 다시 읽었어요.\n첫 줄: {preview[:100]}"
    )


async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not is_allowed(user.id if user else None):
        return
    lock = f"{ALLOWED_USER_ID} (잠김)" if ALLOWED_USER_ID else "없음 (열린 상태)"
    naver_line = "미설정"
    try:
        nb = _naver_module()
        info = nb.status()
        if info.get("auth") and info.get("blog_id"):
            naver_line = f"로그인됨 ✅ ({info['blog_id']})"
        elif info.get("auth"):
            naver_line = "로그인됨 ✅ (블로그 확인 전)"
        else:
            naver_line = "로그인 필요 (/naver_login)"
    except Exception:
        naver_line = "모듈 없음 (pip install -r requirements.txt)"

    text = (
        f"내 텔레그램 ID: {user.id if user else '-'}\n"
        f"이름: {ASSISTANT_NAME} / 호칭: {OWNER_NAME}\n"
        f"AI 모델: {AI_MODEL}\n"
        f"AI 주소: {AI_BASE_URL or 'OpenAI 기본 주소'}\n"
        f"허용된 사용자: {lock}\n"
        f"시간대: {TZ}\n"
        f"저장 파일: {DB_PATH}\n"
        f"네이버 블로그: {naver_line}\n"
        f"그림: {'Cloudflare Workers AI' if cloudflare_image_ready() else '무료 서버(Pollinations)'}"
    )
    await update.message.reply_text(text)


async def cmd_youtube(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """유튜브 업로드는 여우비서에서 빼 두었습니다. 짧게 안내만 합니다."""
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    await update.message.reply_text(
        "유튜브 업로드 기능은 여우비서에서 빼 두었어요.\n"
        "쇼츠 제작과 유튜브 업로드는 피클(메인 AI)에게 말씀해 주세요."
    )


async def cmd_naver_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    try:
        nb = _naver_module()
        await send_long(update, nb.status_text())
    except Exception as exc:
        await update.message.reply_text(f"네이버 블로그 모듈을 불러오지 못했습니다. ({type(exc).__name__})")


async def cmd_naver_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """네이버 로그인 창을 PC 화면에 띄우고, 로그인하면 상태를 저장합니다."""
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    try:
        nb = _naver_module()
    except Exception as exc:
        await update.message.reply_text(
            "네이버 블로그 모듈을 불러오지 못했습니다. PC 에서 pip install -r requirements.txt 를 "
            f"실행한 뒤 다시 시도해 주세요. ({type(exc).__name__})"
        )
        return

    chat_id = update.effective_chat.id
    await update.message.reply_text(
        "📝 네이버 로그인 창을 PC 화면에 띄우는 중입니다…\n"
        "브라우저가 뜨면 화면의 'QR코드 로그인'을 눌러 휴대폰 네이버 앱으로 찍거나 아이디로 로그인해 주세요.\n"
        "(보안 문자·2단계 인증이 나오면 그대로 마저 진행하면 됩니다. 최대 5분 기다립니다.)"
    )

    def _progress(text: str) -> None:
        _notify_threadsafe(chat_id, "📝 " + str(text))

    try:
        text = await asyncio.to_thread(nb.authorize, None, _progress)
    except Exception as exc:
        LOG.exception("네이버 로그인 실패")
        text = (
            "네이버 로그인을 끝내지 못했습니다.\n"
            f"({type(exc).__name__}) {str(exc)[:400]}\n\n"
            "브라우저가 열리지 않으면 PC 에서 이 폴더의 start.bat 을 한 번 실행한 뒤 다시 /naver_login 을 보내 주세요."
        )
    await send_long(update, text)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not user:
        return
    if not is_allowed(user.id):
        LOG.warning("허용되지 않은 사용자 무시: id=%s name=%s", user.id, user.full_name)
        return

    text = (message.text or "").strip()
    if not text:
        return
    if text.startswith("/"):
        # 등록되지 않은 명령어는 AI에게 보내지 않고 안내만 합니다(디바운스 없이 바로).
        await message.reply_text("그 명령어는 없어요. /help 를 보내면 쓸 수 있는 명령어를 알려 드려요.")
        return

    # 짧은 시간(기본 1.2초) 안에 여러 줄을 연달아 보내면 하나로 합쳐 한 번만 답합니다.
    collect_text(update, text, getattr(context, "bot", None))


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if not message or not user or not message.photo:
        return
    if not is_allowed(user.id):
        LOG.info("허용되지 않은 사용자(%s)의 사진을 무시했습니다.", user.id)
        return

    caption = (message.caption or "").strip()

    # 앨범(여러 장 한꺼번에)이면 장마다 답하지 않고 잠깐 모아 두었다가 한 번에 처리합니다.
    group_id = getattr(message, "media_group_id", None)
    if group_id:
        await collect_album_item(message, "photo", message.photo[-1], ".jpg", context.bot)
        return

    typing_task = asyncio.create_task(_typing_loop(message.chat_id, context.bot))
    try:
        tg_file = await message.photo[-1].get_file()
        data = await tg_file.download_as_bytearray()
        b64 = base64.b64encode(bytes(data)).decode("ascii")

        # 나중에 다시 쓸 수 있게 data/media 에 보관합니다.
        media_note = ""
        try:
            saved = await asyncio.to_thread(save_media_bytes, bytes(data), "photo", ".jpg")
            remember_recent_media(message.chat_id, saved, "photo")
            media_note = f"\n\n[사진 저장됨: {shown_path(saved)}]"
        except Exception:
            LOG.debug("사진을 data/media 에 저장하지 못했습니다.", exc_info=True)

        # 같은 채팅의 답변이 겹치지 않게 잠금 안에서 한 번에 하나씩 처리합니다.
        async with chat_lock(message.chat_id):
            answer = await ask_ai(message.chat_id, caption + media_note, image_b64=b64)
    except Exception as exc:
        LOG.error("사진 AI 호출 실패: %s\n%s", exc, traceback.format_exc())
        answer = friendly_error(exc)
    finally:
        typing_task.cancel()

    await send_long(update, answer)


async def on_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """영상(또는 영상 파일)을 받아 data/media 에 저장하고 AI에게 알려 줍니다."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return
    if not is_allowed(user.id):
        LOG.info("허용되지 않은 사용자(%s)의 영상을 무시했습니다.", user.id)
        return

    tg_media = message.video or message.video_note or message.document
    if tg_media is None:
        return

    caption = (message.caption or "").strip()
    ext = ".mp4"
    file_name = getattr(tg_media, "file_name", None) or ""
    if file_name:
        suffix = Path(file_name).suffix.lower()
        if suffix in (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"):
            ext = suffix
    seconds = int(getattr(tg_media, "duration", 0) or 0)
    size_mb = round((getattr(tg_media, "file_size", 0) or 0) / (1024 * 1024), 1)

    # 앨범(여러 개 한꺼번에)이면 장마다 답하지 않고 모아 두었다가 한 번에 처리합니다.
    group_id = getattr(message, "media_group_id", None)
    if group_id:
        await collect_album_item(message, "video", tg_media, ext, context.bot)
        return

    typing_task = asyncio.create_task(_typing_loop(message.chat_id, context.bot))
    try:
        tg_file = await tg_media.get_file()
        data = await tg_file.download_as_bytearray()

        media_note = ""
        try:
            saved = await asyncio.to_thread(save_media_bytes, bytes(data), "video", ext)
            remember_recent_media(message.chat_id, saved, "video")
            media_note = (
                f"\n\n[영상 저장됨: {shown_path(saved)} ({seconds}초, {size_mb}MB)]"
            )
        except Exception as exc:
            LOG.warning("영상을 저장하지 못했습니다: %s", exc)
            media_note = "\n\n[영상을 저장하지 못했습니다]"

        prompt = (caption + media_note).strip() or "방금 보낸 영상에 대해 알려 주세요."
        async with chat_lock(message.chat_id):
            answer = await ask_ai(message.chat_id, prompt)
    except Exception as exc:
        LOG.error("영상 처리 실패: %s\n%s", exc, traceback.format_exc())
        answer = friendly_error(exc)
    finally:
        typing_task.cancel()

    await send_long(update, answer)


async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id if update.effective_user else None):
        return
    await update.message.reply_text(
        "지금은 글자·사진·영상으로 말 걸어 주시면 알아들어요. (음성은 아직 못 읽어요)"
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOG.error("처리되지 않은 오류", exc_info=context.error)


# ---------------------------------------------------------------------------
# 8. 시작
# ---------------------------------------------------------------------------


async def post_init(app: Application) -> None:
    global RUNTIME_BOT, RUNTIME_JOB_QUEUE, RUNTIME_LOOP
    RUNTIME_BOT = app.bot
    RUNTIME_JOB_QUEUE = app.job_queue
    RUNTIME_LOOP = asyncio.get_running_loop()

    try:
        await app.bot.set_my_commands(
            [
                BotCommand("start", "인사와 사용법"),
                BotCommand("help", "도움말"),
                BotCommand("memos", "저장한 메모 보기"),
                BotCommand("reminders", "알림 목록"),
                BotCommand("alerts", "켜진 알림 보기"),
                BotCommand("stop_alerts", "알림 전부 끄기"),
                BotCommand("naver_login", "네이버 로그인(블로그 발행 준비)"),
                BotCommand("naver", "네이버 블로그 상태"),
                BotCommand("reset", "대화 기억 지우기"),
                BotCommand("whoami", "내 정보 확인"),
            ]
        )
    except Exception:
        LOG.warning("명령어 목록을 등록하지 못했습니다. (무시해도 됩니다)")

    await restore_reminders(app)


def setup_logging() -> None:
    # 한글·이모지가 콘솔 인코딩 때문에 오류를 내지 않도록 UTF-8 로 맞춥니다.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    logging.basicConfig(
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        level=logging.INFO,
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def check_config() -> str | None:
    if not TELEGRAM_BOT_TOKEN or ":" not in TELEGRAM_BOT_TOKEN:
        return (
            "TELEGRAM_BOT_TOKEN 이 없습니다.\n"
            "  1) 텔레그램에서 @BotFather 에게 /newbot 을 보내 봇을 만드세요.\n"
            "  2) 받은 토큰을 .env 파일의 TELEGRAM_BOT_TOKEN= 뒤에 붙여 넣으세요."
        )
    if not AI_API_KEY:
        return (
            "OPENAI_API_KEY 가 없습니다.\n"
            "  .env 파일에 발급받은 AI API 키를 넣어 주세요. (README 2단계 참고)"
        )
    return None


def register_handlers(app: Application) -> None:
    """명령어와 메시지 처리기를 봇에 연결합니다."""
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("memos", cmd_memos))
    app.add_handler(CommandHandler("delmemo", cmd_delmemo))
    app.add_handler(CommandHandler("reminders", cmd_reminders))
    app.add_handler(CommandHandler("alerts", cmd_alerts))
    app.add_handler(CommandHandler("stop_alerts", cmd_stop_alerts))
    app.add_handler(CommandHandler("delreminder", cmd_delreminder))
    app.add_handler(CommandHandler("reload", cmd_reload))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("youtube", cmd_youtube))
    app.add_handler(CommandHandler("naver_login", cmd_naver_login))
    app.add_handler(CommandHandler("naver", cmd_naver_status))
    app.add_handler(CommandHandler("naverblog", cmd_naver_status))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.VIDEO | filters.VIDEO_NOTE, on_video))
    app.add_handler(MessageHandler(filters.Document.VIDEO, on_video))
    app.add_handler(
        MessageHandler(
            filters.VOICE
            | filters.AUDIO
            | filters.Sticker.ALL
            | filters.Document.ALL,
            on_other,
        )
    )
    app.add_error_handler(on_error)


def build_application() -> Application:
    """텔레그램 앱을 만듭니다.

    concurrent_updates(True): 새 메시지가 앞선 AI 답변을 기다리지 않고 바로 접수됩니다.
    (짧은 시간에 여러 줄을 보내도 첫 줄만 먼저 처리하고 대기열에 멈춰 있지 않습니다)
    """
    return (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .concurrent_updates(True)
        .post_init(post_init)
        .build()
    )


def main() -> None:
    setup_logging()

    problem = check_config()
    if problem:
        print("\n" + "=" * 60)
        print("설정이 필요합니다.\n")
        print(problem)
        print("=" * 60 + "\n")
        sys.exit(1)

    if ALLOWED_USER_ID is None:
        LOG.warning(
            "ALLOWED_USER_ID 가 비어 있어 누구나 이 봇을 쓸 수 있습니다. "
            "본인 텔레그램 ID를 .env 에 넣어 잠그세요."
        )

    LOG.info("🤖 %s 시작합니다. 모델=%s, 주소=%s", ASSISTANT_NAME, AI_MODEL, AI_BASE_URL or "OpenAI")
    LOG.info("저장 파일: %s", DB_PATH)

    app = build_application()

    register_handlers(app)

    # Python 3.14+에서 기본 이벤트 루프가 없을 때를 대비합니다.
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    # 봇이 꺼져 있던 동안 쌓인 메시지는 건너뜁니다.
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n봇을 종료합니다.")
