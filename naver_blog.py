#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
📝 naver_blog.py — 네이버 블로그 자동 발행 모듈 (Playwright)

처음 한 번만, PC 화면에 뜬 브라우저에서 네이버에 로그인하면
`data/naver_auth.json` 에 로그인 상태(쿠키)가 저장됩니다.
그다음부터는 여우비서가 글·사진을 올린 뒤 네이버 블로그에 직접 발행합니다.

명령창에서:
    python naver_blog.py --status
    python naver_blog.py --auth
    python naver_blog.py --logout
    python naver_blog.py --selftest
    python naver_blog.py --title "제목" --body-file drafts/naver-blog.md --images a.jpg b.jpg --publish

파이썬에서:
    import naver_blog
    result = naver_blog.publish_naver_blog(
        "제목", "본문...", image_paths=["data/generated_images/a.jpg"],
        tags=["김해", "나들이"], is_public=True,
    )
    print(result["url"])

⚠️ 알아 둘 것
  · 브라우저는 PC에 이미 있는 Edge(msedge)를 씁니다. 없으면 크롬(chromium)을 씁니다.
    다른 브라우저를 쓰고 싶으면 .env 에 NAVER_BROWSER_CHANNEL=chromium 처럼 적으세요.
  · 네이버가 캡차·본인인증을 띄우면 자동으로 뚫지 않고 멈춘 뒤 사용자에게 안내합니다.
    발행할 때는 기본적으로 브라우저 화면이 잠짐 보입니다(.env 의 NAVER_HEADLESS=1 로 숨길 수 있습니다).
  · 네이버 블로그 화면(스마트에디터 ONE)이 크게 바뀌면 글자 입력 위치를 못 찾을 수 있습니다.
    그때는 `python naver_blog.py --selftest` 로 어느 부분이 달라졌는지 확인하고,
    실패 화면은 data/naver_debug 폴더에 사진으로 남습니다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
AUTH_PATH = DATA_DIR / "naver_auth.json"          # 로그인 상태(쿠키) 저장 파일
META_PATH = DATA_DIR / "naver_blog.json"          # 블로그 아이디·마지막 발행 기록
DEBUG_DIR = DATA_DIR / "naver_debug"              # 실패 화면 사진

LOGIN_URL = "https://nid.naver.com/nidlogin.login"
LOGIN_QR_URL = LOGIN_URL + "?mode=qrcode"         # QR 코드 로그인 화면
NAVER_HOME_URL = "https://www.naver.com/"         # 로그인 전에 먼저 들르는 곳(쿠키·세션 만들기)

# 자동화 흔적(navigator.webdriver)을 지우는 스크립트. 페이지가 열릴 때마다 먼저 실행됩니다.
STEALTH_INIT_SCRIPT = (
    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    "try { Object.defineProperty(navigator, 'languages', "
    "{get: () => ['ko-KR', 'ko', 'en-US', 'en']}); } catch (e) {}"
)

# 네이버가 자동 접속을 의심하며 띄우는 안내 문구
BLOCK_PHRASES = (
    "네트워크 환경이 불안정",
    "다른 네트워크를 이용",
    "비정상적인 접근",
    "자동화된 접근",
)
WRITE_URL = "https://blog.naver.com/GoBlogWrite.naver"
MYBLOG_URL = "https://blog.naver.com/MyBlog.naver"
POST_VIEW = "https://blog.naver.com/PostView.naver?blogId={blog_id}&logNo={log_no}"

DEFAULT_BLOG_ID = ""                              # .env 의 NAVER_BLOG_ID 또는 로그인 때 자동 확인
EDITOR_TIMEOUT_MS = 30_000
PUBLISH_TIMEOUT_MS = 60_000

LOGIN_REQUIRED_MESSAGE = (
    "네이버 로그인이 풀렸어요. 텔레그램에서 /naver_login 을 입력해 PC 화면에서 다시 로그인해 주세요."
)

_RESERVED_BLOG_PATHS = {
    "myblog", "postlist", "postwriteform", "goblogwrite", "postview", "section",
    "main", "login", "join", "help", "api", "blog", "prologue", "popular",
}


class NaverBlogError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


class NaverLoginRequired(NaverBlogError):
    """저장된 로그인으로는 글쓰기 화면에 들어갈 수 없을 때."""


# ---------------------------------------------------------------------------
# 1. 설정·상태 파일
# ---------------------------------------------------------------------------


def _int_env(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _truthy(value: str | None, default: bool = True) -> bool:
    raw = (value or "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off", "n")


def login_timeout() -> int:
    """사용자가 로그인을 마칠 때까지 기다리는 시간(초)."""
    return max(30, _int_env("NAVER_LOGIN_TIMEOUT", 300))


def browser_channel() -> str:
    """브라우저 종류. 기본은 PC에 이미 있는 Edge. 'chromium' 이면 내장 크롬."""
    return (os.getenv("NAVER_BROWSER_CHANNEL") or "msedge").strip()


def default_headless() -> bool:
    """발행할 때 화면을 숨길지. 기본은 화면을 보여 주는 쪽(네이버가 자동화를 덜 막습니다)."""
    return _truthy(os.getenv("NAVER_HEADLESS"), default=False)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
    except Exception:
        pass


def has_auth() -> bool:
    """저장된 네이버 로그인이 있는지(파일이 있는지) 확인합니다."""
    try:
        return AUTH_PATH.exists() and AUTH_PATH.stat().st_size > 20
    except Exception:
        return False


def blog_id() -> str:
    """블로그 아이디. .env → 저장된 기록 순서로 찾습니다."""
    env = (os.getenv("NAVER_BLOG_ID") or "").strip().lstrip("@")
    if env:
        return env
    meta = _read_json(META_PATH)
    return str(meta.get("blog_id") or DEFAULT_BLOG_ID or "").strip()


def _remember(**kwargs) -> None:
    meta = _read_json(META_PATH)
    meta.update({k: v for k, v in kwargs.items() if v is not None})
    _write_json(META_PATH, meta)


def last_post() -> dict:
    return _read_json(META_PATH).get("last_post") or {}


def status() -> dict:
    meta = _read_json(META_PATH)
    return {
        "auth": has_auth(),
        "auth_path": str(AUTH_PATH) if has_auth() else None,
        "blog_id": blog_id(),
        "saved_at": meta.get("saved_at"),
        "last_post": meta.get("last_post"),
        "logged_in_checked": meta.get("logged_in_checked"),
    }


def status_text() -> str:
    info = status()
    lines = ["📝 네이버 블로그 연결 상태"]
    if info["blog_id"]:
        lines.append(f"- 블로그: {info['blog_id']} (https://blog.naver.com/{info['blog_id']})")
    else:
        lines.append("- 블로그: 아직 확인 전 (로그인하면 자동으로 알아냅니다)")
    if info["auth"]:
        lines.append("- 로그인 저장: 있음 ✅")
        if info.get("saved_at"):
            lines.append(f"  (마지막 로그인 {info['saved_at']})")
    else:
        lines.append("- 로그인 저장: 없음 → 텔레그램에서 /naver_login 을 보내 주세요")
    post = info.get("last_post") or {}
    if post.get("url"):
        when = f" ({post.get('published_at')})" if post.get("published_at") else ""
        lines.append(f"- 마지막 발행: {post.get('title', '')} — {post['url']}{when}")
    if not info["auth"]:
        lines.append("")
        lines.append(
            "처음 한 번만 하면 됩니다.\n"
            "1) 텔레그램에서 /naver_login 보내기\n"
            "2) PC 화면에 뜬 브라우저에서 네이버 로그인(QR 코드 또는 아이디)\n"
            "3) 로그인이 끝나면 자동으로 저장되고, 그다음부터는 알아서 발행합니다."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 2. 글 다듬기 (제목·본문·태그)
# ---------------------------------------------------------------------------

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")
_MD_QUOTE_RE = re.compile(r"^\s{0,3}>\s?")
_MD_BULLET_RE = re.compile(r"^\s*[-*+]\s+")


def clean_title(title: str, limit: int = 150) -> str:
    """제목을 한 줄로 다듬습니다. 너무 길면 자릅니다."""
    text = re.sub(r"\s+", " ", str(title or "")).strip()
    text = text.replace("**", "").strip("# ").strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def clean_tags(tags, limit: int = 30) -> list[str]:
    """태그 목록을 정리합니다('#', 쉼표, 중복 제거)."""
    if isinstance(tags, str):
        tags = re.split(r"[,，\s]+", tags)
    out: list[str] = []
    for tag in tags or []:
        name = str(tag or "").strip().lstrip("#").strip()
        name = name.replace("\n", " ")
        if not name or len(name) > 30:
            continue
        if name not in out:
            out.append(name)
    return out[:limit]


def clean_body_line(line: str) -> str:
    """마크다운 기호를 걷어 내고 네이버에 어울리는 한 줄로 만듭니다."""
    text = str(line or "").rstrip()
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_QUOTE_RE.sub("", text)
    text = _MD_BULLET_RE.sub("· ", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return text.strip()


def split_paragraphs(body: str) -> list[str]:
    """본문을 문단 목록으로 나눕니다. 빈 줄은 '' 로 남겨 문단 사이 여백으로 씁니다."""
    raw = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
    paragraphs: list[str] = []
    for line in raw.split("\n"):
        cleaned = clean_body_line(line)
        if not cleaned:
            if paragraphs and paragraphs[-1] != "":
                paragraphs.append("")
            continue
        paragraphs.append(cleaned)
    while paragraphs and paragraphs[-1] == "":
        paragraphs.pop()
    return paragraphs


def resolve_image_paths(image_paths) -> tuple[list[Path], list[str]]:
    """이미지 경로를 확인해 (있는 파일, 없는 파일 이름) 을 돌려줍니다."""
    if isinstance(image_paths, (str, Path)):
        image_paths = [image_paths]
    found: list[Path] = []
    missing: list[str] = []
    for raw in image_paths or []:
        text = str(raw or "").strip()
        if not text:
            continue
        path = Path(text)
        if not path.is_absolute():
            path = BASE_DIR / path
        if path.exists() and path.is_file() and path.stat().st_size > 0:
            found.append(path)
        else:
            missing.append(path.name)
    return found, missing


# ---------------------------------------------------------------------------
# 3. 브라우저 (Playwright)
# ---------------------------------------------------------------------------


def _import_playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception as exc:  # pragma: no cover - 설치 안내
        raise NaverBlogError(
            "네이버 블로그에 쓰려면 'playwright' 패키지가 필요해요.\n"
            "PC 에서 start.bat 을 한 번 실행하면 자동으로 설치됩니다.\n"
            "직접 하려면 명령창에서:  pip install -r requirements.txt  →  python -m playwright install chromium\n"
            f"(원래 오류: {type(exc).__name__})"
        ) from exc
    return sync_playwright


def _playwright_error():
    from playwright.sync_api import Error as PWError

    return PWError


def _snapshot(page, name: str) -> str | None:
    """문제가 생겼을 때 그 화면을 사진으로 남깁니다(사용자에게 보여 주기 좋게)."""
    if page is None:
        return None
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        path = DEBUG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{name}.png"
        page.screenshot(path=str(path), full_page=False)
        return str(path)
    except Exception:
        return None


# Playwright 가 기본으로 넣는 '자동화 중' 표시를 끕니다(네이버가 이걸 보고 막습니다).
IGNORE_DEFAULT_ARGS = ["--enable-automation"]


def _launch(chromium, **kwargs):
    """자동화 플래그를 뺀 채로 브라우저를 엽니다.

    (가짜 브라우저처럼 ignore_default_args 를 모르는 경우에는 빼고 한 번 더 시도합니다)
    """
    try:
        return chromium.launch(ignore_default_args=list(IGNORE_DEFAULT_ARGS), **kwargs)
    except TypeError as exc:
        if "ignore_default_args" not in str(exc):
            raise
        return chromium.launch(**kwargs)


def _launch_browser(pw, headless: bool):
    """PC에 있는 Edge 를 먼저 쓰고, 안 되면 내장 크롬을 씁니다."""
    args = [
        "--disable-blink-features=AutomationControlled",
        "--lang=ko-KR",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    channel = browser_channel()
    errors: list[str] = []
    if channel and channel.lower() not in ("chromium", "none", "off", "0"):
        try:
            return _launch(pw.chromium, channel=channel, headless=headless, args=args)
        except Exception as exc:
            errors.append(f"{channel}: {type(exc).__name__}")
    try:
        return _launch(pw.chromium, headless=headless, args=args)
    except Exception as exc:
        errors.append(f"chromium: {type(exc).__name__}")
        raise NaverBlogError(
            "네이버 블로그용 브라우저를 열지 못했어요. PC 에서 start.bat 을 다시 실행하면 "
            "브라우저를 준비합니다.\n"
            f"(시도 결과: {', '.join(errors)})"
        ) from exc


def _new_context(browser, use_auth: bool = True):
    kwargs = {
        "locale": "ko-KR",
        "timezone_id": "Asia/Seoul",
        "viewport": {"width": 1366, "height": 900},
    }
    if use_auth and has_auth():
        kwargs["storage_state"] = str(AUTH_PATH)
    context = browser.new_context(**kwargs)
    context.set_default_timeout(EDITOR_TIMEOUT_MS)
    # 페이지마다 자동화 흔적을 지우는 스크립트를 먼저 심습니다(모킹 객체엔 없을 수 있음).
    add_init_script = getattr(context, "add_init_script", None)
    if callable(add_init_script):
        try:
            add_init_script(STEALTH_INIT_SCRIPT)
        except Exception:
            pass
    return context


def _logged_in(context) -> bool:
    """네이버 로그인 쿠키(NID_AUT·NID_SES)가 있는지 확인합니다."""
    try:
        jar = {c.get("name"): c for c in context.cookies()}
    except Exception:
        return False
    return "NID_AUT" in jar and "NID_SES" in jar


def _blog_id_from_url(url: str) -> str:
    text = str(url or "")
    match = re.search(r"blog\.naver\.com/([A-Za-z0-9_\-]+)", text)
    if match:
        candidate = match.group(1)
        if candidate.lower() not in _RESERVED_BLOG_PATHS and not candidate.lower().endswith(".naver"):
            return candidate
    match = re.search(r"https?://([A-Za-z0-9_\-]+)\.blog\.me", text)
    if match and match.group(1).lower() not in _RESERVED_BLOG_PATHS:
        return match.group(1)
    return ""


def _detect_blog_id(page) -> str:
    """블로그 아이디를 화면에서 알아냅니다(로그인 직후나 상태 확인 때)."""
    for url in (page.url, ""):
        found = _blog_id_from_url(url)
        if found:
            return found
    try:
        page.goto(MYBLOG_URL, wait_until="domcontentloaded", timeout=PUBLISH_TIMEOUT_MS)
        page.wait_for_timeout(1500)
        found = _blog_id_from_url(page.url)
        if found:
            return found
        for link in page.query_selector_all('a[href*="blog.naver.com/"]'):
            href = link.get_attribute("href") or ""
            found = _blog_id_from_url(href)
            if found:
                return found
    except Exception:
        pass
    return ""


def _status_cb(on_status):
    def emit(text: str) -> None:
        if not on_status:
            return
        try:
            on_status(text)
        except Exception:
            pass

    return emit


# ---------------------------------------------------------------------------
# 4. 로그인 저장 / 해제 / 확인
# ---------------------------------------------------------------------------


def _visible_text(page, limit: int = 4000) -> str:
    """화면에 보이는 글자를 읽습니다(못 읽으면 빈 글자)."""
    try:
        return (page.inner_text("body") or "")[:limit]
    except Exception:
        return ""


def _block_phrase(page) -> str:
    """화면에 네이버의 차단 안내가 보이면 그 문구를, 없으면 빈 글자를 돌려줍니다."""
    text = _visible_text(page)
    for phrase in BLOCK_PHRASES:
        if phrase in text:
            return phrase
    return ""


def _open_login_page(page) -> None:
    """홈을 먼저 열어 쿠키·세션을 만든 뒤, 그 홈에서 온 것처럼 로그인 화면으로 넘어갑니다.

    로그인 화면(nidlogin.login)으로 곧바로 들어가면 네이버가 자동 접속으로 보고
    \"네트워크 환경이 불안정합니다\" 화면으로 막는 경우가 있습니다.
    """
    page.goto(NAVER_HOME_URL, wait_until="domcontentloaded", timeout=PUBLISH_TIMEOUT_MS)
    try:
        page.wait_for_timeout(1200)
    except Exception:
        time.sleep(1.2)
    page.goto(
        LOGIN_URL,
        referer=NAVER_HOME_URL,
        wait_until="domcontentloaded",
        timeout=PUBLISH_TIMEOUT_MS,
    )


def _back_to_home(page) -> None:
    """막힌 화면 대신 네이버 홈을 보여 줍니다(사용자가 'NAVER 로그인'을 직접 누를 수 있게)."""
    try:
        page.goto(NAVER_HOME_URL, wait_until="domcontentloaded", timeout=PUBLISH_TIMEOUT_MS)
    except Exception:
        pass


BLOCKED_GUIDE = (
    "네이버가 이 PC의 접속을 자동화로 보고 잠깐 막았어요.\n"
    "PC 화면에 뜬 브라우저에서 오른쪽 위 'NAVER 로그인' 버튼을 직접 눌러 주세요.\n"
    "(창을 닫지 마세요. 로그인이 끝나면 여우비서가 알아서 저장합니다.)"
)


def authorize(timeout: int | None = None, on_status=None) -> str:
    """PC 화면에 네이버 로그인 창을 띄우고, 로그인이 끝나면 상태를 저장합니다."""
    sync_playwright = _import_playwright()
    emit = _status_cb(on_status)
    wait_seconds = login_timeout() if timeout is None else max(30, int(timeout))

    emit("네이버 로그인 창을 여는 중…")
    with sync_playwright() as pw:
        browser = _launch_browser(pw, headless=False)
        try:
            context = _new_context(browser, use_auth=False)
            page = context.new_page()
            try:
                _open_login_page(page)
            except Exception as exc:
                raise NaverBlogError(
                    "네이버 로그인 화면을 열지 못했어요. 인터넷 연결을 확인하고 다시 시도해 주세요. "
                    f"({type(exc).__name__})"
                ) from exc

            blocked = _block_phrase(page)
            if blocked:
                # 막힌 화면을 띄워 둔 채로 두면 사용자가 할 수 있는 게 없습니다.
                # 홈으로 돌려 두고, 그 화면에서 직접 로그인 버튼을 누르시라고 안내합니다.
                _back_to_home(page)
                emit(BLOCKED_GUIDE)
            else:
                emit(
                    "PC 화면에 뜬 브라우저에서 네이버에 로그인해 주세요.\n"
                    "(휴대폰으로 하려면 화면의 'QR코드 로그인'을 누른 뒤 네이버 앱으로 찍어 주세요.\n"
                    " 아이디·비밀번호로 로그인해도 됩니다. 보안 문자·2단계 인증이 나오면 그대로 마저 진행해 주세요.)"
                )

            deadline = time.time() + wait_seconds
            ok = False
            blocked_told = bool(blocked)
            next_block_check = time.time() + 10
            while time.time() < deadline:
                if _logged_in(context):
                    ok = True
                    break
                try:
                    if page.is_closed():
                        break
                except Exception:
                    pass
                # 기다리는 동안 막힌 화면이 다시 뜨면 한 번만 안내합니다.
                if time.time() >= next_block_check:
                    next_block_check = time.time() + 10
                    if not blocked_told and _block_phrase(page):
                        blocked_told = True
                        _back_to_home(page)
                        emit(BLOCKED_GUIDE)
                time.sleep(1.0)
            if not ok:
                hint = (
                    "\n네이버가 자동 접속을 막고 있었어요. 브라우저의 네이버 홈 화면에서 "
                    "'NAVER 로그인'을 직접 눌러 다시 시도해 주세요."
                    if blocked_told
                    else ""
                )
                raise NaverBlogError(
                    f"{wait_seconds // 60}분 안에 네이버 로그인이 확인되지 않았어요. "
                    "다시 /naver_login 을 보내 주세요. (로그인 창을 닫았다면 다시 열어야 합니다)"
                    + hint
                )

            emit("로그인을 확인했어요. 블로그 정보를 확인하는 중…")
            found = _detect_blog_id(page)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            context.storage_state(path=str(AUTH_PATH))
            try:
                os.chmod(AUTH_PATH, 0o600)
            except Exception:
                pass
            _remember(
                blog_id=found or None,
                saved_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            )
            browser.close()
        except Exception:
            try:
                browser.close()
            except Exception:
                pass
            raise

    name = found or blog_id()
    lines = ["✅ 네이버 로그인을 저장했어요."]
    if name:
        lines.append(f"- 블로그: {name} (https://blog.naver.com/{name})")
    lines.append("- 저장 위치: 데이터 폴더의 naver_auth.json (이 파일은 남에게 보내지 마세요)")
    lines.append("이제 \"블로그에 이 글 올려 줘\"라고 하면 알아서 발행합니다.")
    return "\n".join(lines)


def logout() -> str:
    """저장된 네이버 로그인을 지웁니다(내 블로그에서 로그아웃되는 것은 아닙니다)."""
    if not has_auth():
        return "지울 네이버 로그인 정보가 없어요."
    try:
        AUTH_PATH.unlink()
    except Exception as exc:
        raise NaverBlogError(f"로그인 정보를 지우지 못했어요. ({type(exc).__name__})") from exc
    _remember(logged_in_checked=None)
    return "저장된 네이버 로그인을 지웠어요. 다시 발행하려면 /naver_login 으로 로그인해 주세요."


def check_login(headless: bool = True, on_status=None) -> dict:
    """저장된 로그인이 아직 살아 있는지 실제로 접속해서 확인합니다."""
    if not has_auth():
        return {"ok": False, "message": LOGIN_REQUIRED_MESSAGE}
    sync_playwright = _import_playwright()
    emit = _status_cb(on_status)
    emit("네이버 로그인 상태를 확인하는 중…")
    with sync_playwright() as pw:
        browser = _launch_browser(pw, headless=headless)
        try:
            context = _new_context(browser)
            page = context.new_page()
            page.goto(f"https://blog.naver.com/{blog_id() or 'MyBlog.naver'}", wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            alive = _logged_in(context) and "nidlogin" not in page.url
            if alive:
                _remember(logged_in_checked=datetime.now().strftime("%Y-%m-%d %H:%M"))
            return {"ok": alive, "blog_id": blog_id(), "message": "" if alive else LOGIN_REQUIRED_MESSAGE}
        finally:
            try:
                browser.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 5. 글쓰기 화면 다루기
# ---------------------------------------------------------------------------


class BlogEditor:
    """글쓰기 화면을 다루는 최소 인터페이스.

    실제 구현은 SmartEditor 이고, 테스트에서는 이 클래스를 흉내 낸 가짜 객체를 씁니다.
    """

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def open(self, blog_id: str = "") -> None:
        raise NotImplementedError

    def fill_title(self, title: str) -> None:
        raise NotImplementedError

    def add_images(self, paths: list[Path]) -> int:
        return 0

    def fill_body(self, paragraphs: list[str]) -> None:
        raise NotImplementedError

    def set_category(self, name: str) -> str:
        return ""

    def add_tags(self, tags: list[str]) -> int:
        return 0

    def publish(self, is_public: bool = True) -> str:
        raise NotImplementedError

    def save_draft(self) -> str:
        raise NotImplementedError

    def post_url(self) -> str:
        return ""


class SmartEditor(BlogEditor):
    """네이버 스마트에디터 ONE 화면을 실제로 다루는 구현."""

    TITLE_SELECTORS = (
        ".se-title-text .se-text-paragraph",
        ".se-title-text",
        ".se-documentTitle .se-text-paragraph",
        ".se-documentTitle",
        '[data-placeholder*="제목"]',
    )
    BODY_SELECTORS = (
        ".se-main-container .se-component-content",
        ".se-main-container .se-text-paragraph",
        ".se-text-paragraph",
        ".se-component.se-text .se-component-content",
    )
    PUBLISH_SELECTORS = (
        "button.se-publish",
        "a.se-publish",
        ".se-publish",
        'button[data-name="publish"]',
    )
    IMAGE_BUTTON_SELECTORS = (
        "button.se-image-toolbar-button",
        ".se-toolbar-item-image button",
        'button[data-name="image"]',
        'button[aria-label*="사진"]',
        'button[title*="사진"]',
    )

    def __init__(self, blog_id: str = "", headless: bool | None = None, on_status=None,
                 timeout_ms: int = EDITOR_TIMEOUT_MS, auth_path: Path | None = None):
        self.blog_id = blog_id or ""
        self.headless = default_headless() if headless is None else bool(headless)
        self.timeout_ms = timeout_ms
        self.emit = _status_cb(on_status)
        self.auth_path = Path(auth_path) if auth_path else AUTH_PATH
        self._sync = None
        self._pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.frame = None
        self.warnings: list[str] = []
        self.last_url = ""
        self.saved_tags = 0
        self.saved_images = 0
        self.category_applied = ""
        self._pending_tags: list[str] = []

    # 브라우저 열고 닫기 -----------------------------------------------------
    def __enter__(self):
        self._sync = _import_playwright()
        self._pw = self._sync().start()
        self.browser = _launch_browser(self._pw, headless=self.headless)
        kwargs = {
            "locale": "ko-KR",
            "timezone_id": "Asia/Seoul",
            "viewport": {"width": 1366, "height": 900},
        }
        if self.auth_path.exists():
            kwargs["storage_state"] = str(self.auth_path)
        self.context = self.browser.new_context(**kwargs)
        self.context.set_default_timeout(self.timeout_ms)
        self.page = self.context.new_page()
        return self

    def __exit__(self, *exc_info):
        for closer in (
            lambda: self.context and self.context.close(),
            lambda: self.browser and self.browser.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception:
                pass
        self._pw = None
        return False

    # 화면 찾기 -------------------------------------------------------------
    def open(self, blog_id: str = "") -> None:
        self.blog_id = blog_id or self.blog_id
        self.emit("네이버 블로그 글쓰기 화면을 여는 중…")
        try:
            self.page.goto(WRITE_URL, wait_until="domcontentloaded", timeout=PUBLISH_TIMEOUT_MS)
        except Exception as exc:
            raise NaverBlogError(
                f"네이버 블로그 글쓰기 화면을 열지 못했어요. 인터넷 연결을 확인해 주세요. ({type(exc).__name__})"
            ) from exc
        self._wait_editor()

    def _check_login_screen(self) -> None:
        url = ""
        try:
            url = self.page.url or ""
        except Exception:
            pass
        if "nidlogin" in url or "nid.naver.com" in url:
            raise NaverLoginRequired(LOGIN_REQUIRED_MESSAGE)
        if not _logged_in(self.context):
            raise NaverLoginRequired(LOGIN_REQUIRED_MESSAGE)

    def _find_editor_frame(self):
        """에디터가 들어 있는 화면(프레임)을 찾습니다."""
        frames = []
        try:
            frames.append(self.page.main_frame)
        except Exception:
            pass
        try:
            frames.extend(list(self.page.frames))
        except Exception:
            pass
        for frame in frames:
            for selector in (".se-main-container", ".se-title-text", ".se-documentTitle"):
                try:
                    if frame.query_selector(selector):
                        return frame
                except Exception:
                    continue
        return None

    def _wait_editor(self) -> None:
        deadline = time.time() + max(10, self.timeout_ms // 1000)
        captcha_seen = False
        while time.time() < deadline:
            self._check_login_screen()
            frame = self._find_editor_frame()
            if frame is not None:
                self.frame = frame
                self._dismiss_popups()
                return
            if self._captcha_visible():
                captcha_seen = True
                break
            self.page.wait_for_timeout(500)
        shot = _snapshot(self.page, "editor_not_found")
        if captcha_seen:
            raise NaverBlogError(
                "네이버가 보안 확인(캡차·본인인증)을 요청했어요. 자동으로 넘기지 않고 멈췄습니다.\n"
                "PC 화면에서 직접 확인을 마친 뒤 다시 시도해 주세요."
                + (f"\n(화면 사진: {shot})" if shot else "")
            )
        if self._login_link_visible():
            raise NaverLoginRequired(LOGIN_REQUIRED_MESSAGE)
        raise NaverBlogError(
            "네이버 글쓰기 화면을 알아보지 못했어요. 네이버가 화면을 바꿨을 수 있습니다.\n"
            "PC 명령창에서  python naver_blog.py --selftest  를 실행해 확인해 주세요."
            + (f"\n(화면 사진: {shot})" if shot else "")
        )

    def _login_link_visible(self) -> bool:
        """로그아웃 상태에서만 나오는 '로그인' 링크가 보이는지 확인합니다."""
        for selector in ('a[href*="nidlogin.login"]', 'a[href*="nidlogin"]'):
            try:
                element = self.page.query_selector(selector)
                if element and element.is_visible() and not _logged_in(self.context):
                    return True
            except Exception:
                continue
        return False

    def _captcha_visible(self) -> bool:
        for selector in ("#captcha", ".captcha", "img[alt*='캡차']", "iframe[src*='captcha']"):
            try:
                element = self.page.query_selector(selector)
                if element and element.is_visible():
                    return True
            except Exception:
                continue
        return False

    def _dismiss_popups(self) -> None:
        """'작성 중인 글' 같은 안내 창을 닫습니다."""
        for text in ("취소", "닫기", "새로 작성", "확인"):
            try:
                if self._click_text([text], exact=True, max_len=6, quiet=True):
                    self.page.wait_for_timeout(400)
            except Exception:
                continue

    # 클릭·입력 도우미 -------------------------------------------------------
    def _roots(self):
        roots = [self.frame] if self.frame is not None else []
        if self.page is not None:
            roots.append(self.page)
        out = []
        for root in roots:
            if root is not None and root not in out:
                out.append(root)
        return out

    def _query(self, selector: str):
        for root in self._roots():
            try:
                element = root.query_selector(selector)
            except Exception:
                element = None
            if element is not None:
                return element
        return None

    def _click_selector(self, selectors, quiet: bool = False) -> bool:
        for selector in selectors:
            element = self._query(selector)
            if element is None:
                continue
            try:
                element.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
            try:
                element.click(timeout=4000)
                self.page.wait_for_timeout(300)
                return True
            except Exception:
                continue
        if not quiet:
            self.warnings.append(f"누르지 못한 버튼: {selectors[0]}")
        return False

    def _click_text(self, texts, exact: bool = True, max_len: int = 15, quiet: bool = False) -> bool:
        """화면에서 글자가 같은 요소를 찾아 누릅니다(네이버 화면이 바뀌어도 견디게)."""
        wanted = [t for t in texts if t]
        for root in self._roots():
            try:
                elements = root.query_selector_all("button, a, label, li, span, strong, em")
            except Exception:
                continue
            for element in elements or []:
                try:
                    label = (element.inner_text() or "").strip()
                except Exception:
                    continue
                if not label or len(label) > max_len:
                    continue
                hit = any(label == w for w in wanted) if exact else any(w in label for w in wanted)
                if not hit:
                    continue
                try:
                    element.click(timeout=3000)
                    self.page.wait_for_timeout(300)
                    return True
                except Exception:
                    continue
        if not quiet:
            self.warnings.append(f"화면에서 찾지 못한 글자: {', '.join(wanted)}")
        return False

    def _focus_first(self, selectors, description: str) -> bool:
        for selector in selectors:
            element = self._query(selector)
            if element is None:
                continue
            try:
                element.click(timeout=4000)
                self.page.wait_for_timeout(200)
                return True
            except Exception:
                continue
        self.warnings.append(f"{description} 입력 위치를 찾지 못했습니다")
        return False

    def _type_text(self, text: str) -> None:
        """한글 입력. CDP insertText 로 빠르게 넣고, 안 되면 키보드로 한 글자씩."""
        chunk_size = 400
        for start in range(0, len(text), chunk_size):
            chunk = text[start:start + chunk_size]
            try:
                self.page.keyboard.insert_text(chunk)
            except Exception:
                self.page.keyboard.type(chunk, delay=1)
            self.page.wait_for_timeout(60)

    def _press(self, key: str) -> None:
        try:
            self.page.keyboard.press(key)
            self.page.wait_for_timeout(120)
        except Exception:
            pass

    # 제목·본문·사진 ---------------------------------------------------------
    def fill_title(self, title: str) -> None:
        if not self._focus_first(self.TITLE_SELECTORS, "제목"):
            raise NaverBlogError(
                "네이버 글쓰기 화면에서 제목 칸을 찾지 못했어요. "
                "python naver_blog.py --selftest 로 확인해 주세요."
            )
        self._type_text(title)
        self.page.wait_for_timeout(200)

    def add_images(self, paths: list[Path]) -> int:
        files = [str(p) for p in paths if p]
        if not files:
            return 0
        self.emit("사진을 올리는 중…")
        # 1) 화면에 이미 있는 파일 선택 상자에 바로 넣기
        for root in self._roots():
            try:
                inputs = root.query_selector_all('input[type="file"]')
            except Exception:
                inputs = []
            for element in inputs or []:
                try:
                    element.set_input_files(files)
                    if self._wait_images(len(files)):
                        self.saved_images = len(files)
                        return len(files)
                except Exception:
                    continue
        # 2) 사진 버튼을 눌러 파일 선택 창 띄우기
        try:
            with self.page.expect_file_chooser(timeout=8000) as chooser:
                if not self._click_selector(self.IMAGE_BUTTON_SELECTORS, quiet=True):
                    raise NaverBlogError("사진 버튼을 찾지 못했어요.")
            chooser.value.set_files(files)
            if self._wait_images(len(files)):
                self.saved_images = len(files)
                return len(files)
        except Exception as exc:
            self.warnings.append(f"사진을 올리지 못했습니다: {type(exc).__name__}")
        return self.saved_images

    def _wait_images(self, expected: int, seconds: int = 60) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline:
            count = 0
            for selector in (".se-component.se-image img", ".se-image-container img", ".se-module-image img"):
                try:
                    count = max(count, len(self.frame.query_selector_all(selector) or []))
                except Exception:
                    continue
            if count >= expected:
                self.page.wait_for_timeout(1200)  # 업로드 마무리 여유
                return True
            self.page.wait_for_timeout(700)
        self.warnings.append("사진 업로드가 끝나기를 기다리다 시간이 지났습니다")
        return False

    def fill_body(self, paragraphs: list[str]) -> None:
        if not paragraphs:
            return
        if not self._focus_body_end():
            raise NaverBlogError(
                "네이버 글쓰기 화면에서 본문 칸을 찾지 못했어요. "
                "python naver_blog.py --selftest 로 확인해 주세요."
            )
        first = True
        for paragraph in paragraphs:
            if paragraph == "":
                self._press("Enter")
                continue
            if not first:
                self._press("Enter")
            self._type_text(paragraph)
            first = False
            self.page.wait_for_timeout(80)

    def _focus_body_end(self) -> bool:
        """본문의 마지막 글자 컴포넌트를 눌러 커서를 둡니다(사진이 먼저 들어가도 안전)."""
        for selector in (".se-main-container .se-text-paragraph", ".se-text-paragraph"):
            try:
                items = self.frame.query_selector_all(selector) or []
            except Exception:
                items = []
            if items:
                try:
                    items[-1].click(timeout=4000)
                    self.page.wait_for_timeout(200)
                    return True
                except Exception:
                    continue
        for selector in (".se-main-container .se-component-content", ".se-component-content"):
            try:
                items = self.frame.query_selector_all(selector) or []
            except Exception:
                items = []
            if items:
                try:
                    items[-1].click(timeout=4000)
                    self.page.wait_for_timeout(200)
                    return True
                except Exception:
                    continue
        return False

    # 카테고리·태그 ---------------------------------------------------------
    def set_category(self, name: str) -> str:
        if not name:
            return ""
        self.emit(f"카테고리 '{name}' 를 고르는 중…")
        opened = self._click_selector(
            (".se-category", "button.se-category", ".se-documentTitle .se-category", ".se-toolbar-item-category"),
            quiet=True,
        )
        if not opened:
            self.warnings.append(f"카테고리는 자동으로 고르지 못했습니다('{name}'). 기본 카테고리로 올라갑니다")
            return ""
        self.page.wait_for_timeout(600)
        for root in self._roots():
            try:
                items = root.query_selector_all("li, button, a, span")
            except Exception:
                continue
            for item in items or []:
                try:
                    label = (item.inner_text() or "").strip()
                except Exception:
                    continue
                if label and label == name:
                    try:
                        item.click(timeout=3000)
                        self.page.wait_for_timeout(500)
                        self.category_applied = name
                        return name
                    except Exception:
                        continue
        self.warnings.append(f"카테고리 '{name}' 를 목록에서 찾지 못했습니다. 기본 카테고리로 올라갑니다")
        return ""

    def add_tags(self, tags: list[str]) -> int:
        if not tags:
            return 0
        for selector in (
            'input[placeholder*="태그"]',
            ".se-tag-input input",
            ".tag_input input",
            'input[aria-label*="태그"]',
            "#tagInput",
        ):
            element = self._query(selector)
            if element is None:
                continue
            for tag in tags:
                try:
                    element.fill(tag)
                    self.page.keyboard.press("Enter")
                    self.page.wait_for_timeout(150)
                    self.saved_tags += 1
                except Exception:
                    continue
            if self.saved_tags:
                return self.saved_tags
        self.warnings.append("태그 입력 칸을 찾지 못했습니다(본문 해시태그로 대신합니다)")
        return self.saved_tags

    # 발행 -----------------------------------------------------------------
    def _open_publish_layer(self) -> bool:
        if not self._click_selector(self.PUBLISH_SELECTORS, quiet=True):
            if not self._click_text(["발행"], exact=True, max_len=4, quiet=True):
                return False
        self.page.wait_for_timeout(1500)
        return True

    def publish(self, is_public: bool = True) -> str:
        self.emit("발행 화면을 여는 중…")
        if not self._open_publish_layer():
            shot = _snapshot(self.page, "publish_button")
            raise NaverBlogError(
                "발행 버튼을 찾지 못했어요. 네이버 화면이 바뀌었을 수 있습니다."
                " 글은 임시저장해 두지 못했으니, PC 화면을 확인해 주세요."
                + (f"\n(화면 사진: {shot})" if shot else "")
            )

        if not is_public:
            if not self._click_text(["비공개", "나만보기"], exact=False, max_len=8, quiet=True):
                self.warnings.append("'비공개' 선택을 찾지 못해 기본 설정으로 발행했습니다")

        self._publish_tags_inside_layer()
        self.emit("발행하는 중…")
        confirmed = (
            self._click_selector(("button.se-popup-button-confirm", ".se-popup-button-confirm"), quiet=True)
            or self._click_text(["발행"], exact=True, max_len=4, quiet=True)
        )
        if not confirmed:
            shot = _snapshot(self.page, "publish_confirm")
            raise NaverBlogError(
                "발행 창에서 최종 '발행' 버튼을 찾지 못했어요. 글은 올라가지 않았습니다."
                + (f"\n(화면 사진: {shot})" if shot else "")
            )

        return self._wait_published()

    def _publish_tags_inside_layer(self) -> None:
        """발행 창 안의 태그 입력 칸이 있으면 채웁니다(본문 해시태그와 별개)."""
        try:
            self.add_tags(self._pending_tags)
        except Exception:
            pass

    def _wait_published(self, seconds: int = 60) -> str:
        deadline = time.time() + seconds
        while time.time() < deadline:
            url = self.post_url()
            if url:
                self.last_url = url
                return url
            try:
                if self._captcha_visible():
                    raise NaverBlogError(
                        "발행을 누른 뒤 네이버가 보안 확인을 요청했어요. PC 화면에서 직접 확인해 주세요."
                    )
            except NaverBlogError:
                raise
            except Exception:
                pass
            self.page.wait_for_timeout(1000)
        self.warnings.append("발행은 눌렀지만 글 주소를 확인하지 못했습니다")
        return ""

    def post_url(self) -> str:
        try:
            url = self.page.url or ""
        except Exception:
            url = ""
        match = re.search(r"blog\.naver\.com/([A-Za-z0-9_\-]+)/(\d{6,})", url)
        if match:
            return f"https://blog.naver.com/{match.group(1)}/{match.group(2)}"
        # PostView.naver?blogId=...&logNo=... 형태
        log_no = re.search(r"[?&]logNo=(\d{6,})", url)
        if log_no:
            blog = self.blog_id
            if not blog:
                found = re.search(r"blogId=([A-Za-z0-9_\-]+)", url)
                blog = found.group(1) if found else ""
            if blog:
                return f"https://blog.naver.com/{blog}/{log_no.group(1)}"
            return f"https://blog.naver.com/PostView.naver?logNo={log_no.group(1)}"
        for selector in ('a[href*="PostView.naver"]', 'a:has-text("게시글 보기")', 'a:has-text("글 보기")'):
            element = self._query(selector)
            if element is None:
                continue
            href = element.get_attribute("href") or ""
            match = re.search(r"logNo=(\d{6,})", href)
            if match and self.blog_id:
                return f"https://blog.naver.com/{self.blog_id}/{match.group(1)}"
        return ""

    def save_draft(self) -> str:
        """임시저장. 발행하지 않고 내 블로그 '임시저장 글' 에 남깁니다."""
        self.emit("임시저장하는 중…")
        saved = False
        if self._click_text(["임시저장"], exact=True, max_len=6, quiet=True):
            saved = True
        else:
            if self._click_text(["저장"], exact=True, max_len=4, quiet=True):
                self.page.wait_for_timeout(800)
                saved = self._click_text(["임시저장"], exact=True, max_len=6, quiet=True) or True
        if not saved:
            shot = _snapshot(self.page, "save_draft")
            raise NaverBlogError(
                "임시저장 버튼을 찾지 못했어요. 글이 저장되지 않았을 수 있습니다. PC 화면을 확인해 주세요."
                + (f"\n(화면 사진: {shot})" if shot else "")
            )
        self.page.wait_for_timeout(2000)
        return self.post_url()


def _make_editor(*, blog_id: str = "", headless: bool | None = None, on_status=None) -> BlogEditor:
    """실제 에디터를 만듭니다(테스트에서는 이 함수를 가짜로 바꿉니다)."""
    return SmartEditor(blog_id=blog_id, headless=headless, on_status=on_status)


# ---------------------------------------------------------------------------
# 6. 발행
# ---------------------------------------------------------------------------


def _rss_latest_url(blog: str) -> str:
    """발행 뒤 글 주소를 못 받았을 때, 블로그 RSS 로 최신 글 주소를 찾습니다."""
    if not blog:
        return ""
    try:
        with urllib.request.urlopen(f"https://blog.rss.naver.com/{blog}.xml", timeout=15) as resp:
            xml = resp.read()
        root = ElementTree.fromstring(xml)
    except Exception:
        return ""
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        match = re.search(r"/(\d{6,})", link)
        if match:
            return f"https://blog.naver.com/{blog}/{match.group(1)}"
    return ""


def publish_naver_blog(
    title: str,
    body: str,
    image_paths=None,
    category: str | None = None,
    tags=None,
    is_public: bool = True,
    *,
    blog_id_override: str = "",
    headless: bool | None = None,
    on_status=None,
    editor: BlogEditor | None = None,
) -> dict:
    """네이버 블로그에 글을 올립니다.

    is_public=True  → 전체공개로 발행
    is_public=False → 발행하지 않고 '임시저장'

    돌려주는 값(성공):
      {"ok": True, "mode": "publish"|"draft", "url": "...", "title": "...", "blog_id": "...",
       "images": 2, "tags": 3, "category": "", "warnings": [...]}
    실패하면 {"ok": False, "message": "이유", "screenshot": "사진 경로 또는 None"}
    """
    clean = clean_title(title)
    if not clean:
        return {"ok": False, "message": "블로그에 올릴 제목이 비어 있어요. 제목을 먼저 정해 주세요.", "screenshot": None}

    paragraphs = split_paragraphs(body)
    if not paragraphs:
        return {"ok": False, "message": "블로그에 올릴 본문이 비어 있어요. 내용을 먼저 작성해 주세요.", "screenshot": None}

    images, missing = resolve_image_paths(image_paths)
    tag_list = clean_tags(tags)
    warnings: list[str] = []
    if missing:
        warnings.append("사진을 찾지 못해 빼고 올립니다: " + ", ".join(missing))

    if not has_auth():
        return {"ok": False, "message": LOGIN_REQUIRED_MESSAGE, "screenshot": None}

    target_blog = (blog_id_override or blog_id()).strip()

    session: BlogEditor
    try:
        session = _make_editor(blog_id=target_blog, headless=headless, on_status=on_status) if editor is None else editor
        with session as active:
            active.open(target_blog)
            active.fill_title(clean)
            if images:
                uploaded = active.add_images(images)
                if uploaded < len(images):
                    warnings.append("사진 일부만 올라갔습니다")
            active.fill_body(paragraphs)

            applied_category = ""
            if category:
                applied_category = active.set_category(str(category).strip()) or ""

            url = ""
            if is_public:
                try:
                    setattr(active, "_pending_tags", tag_list)
                except Exception:
                    pass
                url = active.publish(is_public=True) or ""
            else:
                url = active.save_draft() or ""

            warnings.extend(getattr(active, "warnings", []) or [])
            if not url and is_public and target_blog:
                url = _rss_latest_url(target_blog)
    except NaverLoginRequired as exc:
        return {"ok": False, "message": str(exc) or LOGIN_REQUIRED_MESSAGE, "screenshot": None}
    except NaverBlogError as exc:
        return {"ok": False, "message": str(exc), "screenshot": _screenshot_from(exc)}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "message": (
                "네이버 블로그 발행 중 문제가 생겼어요. "
                f"({type(exc).__name__}) {str(exc)[:300]}"
            ),
            "screenshot": _screenshot_from(exc),
        }

    mode = "publish" if is_public else "draft"
    published_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    result = {
        "ok": True,
        "mode": mode,
        "url": url,
        "title": clean,
        "blog_id": target_blog or _blog_id_from_url(url),
        "images": len(images),
        "tags": len(tag_list),
        "category": applied_category,
        "warnings": [w for w in dict.fromkeys(warnings) if w],
        "published_at": published_at,
        "paragraphs": len([p for p in paragraphs if p]),
    }
    if not url and mode == "publish":
        result["notice"] = "발행은 된 것 같지만 글 주소를 확인하지 못했습니다. 블로그에서 직접 확인해 주세요."
    _remember(
        blog_id=result["blog_id"] or None,
        last_post={
            "title": clean,
            "url": url,
            "mode": mode,
            "published_at": published_at,
        },
    )
    return result


def _screenshot_from(exc: Exception | str) -> str | None:
    """오류 문장 안에 적힌 화면 사진 경로를 꺼냅니다."""
    message = exc if isinstance(exc, str) else str(exc)
    match = re.search(r"화면 사진: ([^\n)]+)", message or "")
    if not match:
        return None
    path = match.group(1).strip()
    return path if Path(path).exists() else None


def publish_result_text(result: dict) -> str:
    """발행 결과를 텔레그램에 보여 줄 문장으로."""
    if not result.get("ok"):
        text = "❌ " + str(result.get("message") or "블로그 발행에 실패했어요.")
        if result.get("screenshot"):
            text += "\n(지금 화면 사진도 함께 보냈어요)"
        return text

    draft = result.get("mode") == "draft"
    lines = ["📝 네이버 블로그에 임시저장했어요." if draft else "✅ 네이버 블로그에 발행했어요!"]
    lines.append(f"- 제목: {result.get('title', '')}")
    if result.get("url"):
        lines.append(f"- 주소: {result['url']}")
    if result.get("category"):
        lines.append(f"- 카테고리: {result['category']}")
    if result.get("images"):
        lines.append(f"- 사진 {result['images']}장")
    if draft:
        lines.append("- 아직 공개되지 않았습니다. 블로그 '임시저장 글'에서 확인한 뒤 발행해 주세요.")
    elif not result.get("url") and result.get("notice"):
        lines.append("- " + result["notice"])
    for warning in result.get("warnings") or []:
        lines.append(f"- 참고: {warning}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 7. 화면 점검(셀프테스트)
# ---------------------------------------------------------------------------


def selftest(headless: bool = False) -> str:
    """글쓰기 화면을 열어 어디까지 알아보는지 확인합니다(글은 올리지 않습니다)."""
    if not has_auth():
        return "네이버 로그인이 없어요. 먼저 /naver_login (또는 python naver_blog.py --auth) 로 로그인해 주세요."
    try:
        return _selftest_inner(headless)
    except NaverLoginRequired as exc:
        return str(exc)
    except NaverBlogError as exc:
        return f"화면 점검 중 막혔어요.\n{exc}"
    except Exception as exc:  # noqa: BLE001
        return f"화면 점검 중 문제가 생겼어요. ({type(exc).__name__}) {str(exc)[:300]}"


def _selftest_inner(headless: bool) -> str:
    lines = ["🔎 네이버 블로그 화면 점검"]
    with _make_editor(blog_id=blog_id(), headless=headless) as editor:
        editor.open(blog_id())
        lines.append("- 글쓰기 화면: 열림 ✅")
        found_title = any(editor._query(sel) is not None for sel in SmartEditor.TITLE_SELECTORS)
        found_body = any(editor._query(sel) is not None for sel in SmartEditor.BODY_SELECTORS)
        found_publish = any(editor._query(sel) is not None for sel in SmartEditor.PUBLISH_SELECTORS)
        lines.append(f"- 제목 칸: {'찾음' if found_title else '못 찾음'}")
        lines.append(f"- 본문 칸: {'찾음' if found_body else '못 찾음'}")
        lines.append(f"- 발행 버튼: {'찾음' if found_publish else '못 찾음'}")
        try:
            inputs = len(editor.frame.query_selector_all('input[type="file"]') or [])
            lines.append(f"- 사진 선택 상자: {inputs}개")
        except Exception:
            lines.append("- 사진 선택 상자: 확인 못 함")
        shot = _snapshot(editor.page, "selftest")
        if shot:
            lines.append(f"- 화면 사진: {shot}")
        warnings = getattr(editor, "warnings", [])
        if warnings:
            lines.append("- 참고: " + " / ".join(dict.fromkeys(warnings)))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 8. 명령창(CLI)
# ---------------------------------------------------------------------------


def _cli() -> int:
    try:
        return _cli_main()
    except NaverBlogError as exc:
        print(str(exc))
        return 1
    except KeyboardInterrupt:
        print("\n중단했습니다.")
        return 1


def _cli_main() -> int:
    parser = argparse.ArgumentParser(description="네이버 블로그 자동 발행 도우미")
    parser.add_argument("--status", action="store_true", help="연동 상태 보기")
    parser.add_argument("--auth", "--login", dest="auth", action="store_true", help="네이버 로그인(브라우저 열림)")
    parser.add_argument("--logout", action="store_true", help="저장된 로그인 지우기")
    parser.add_argument("--selftest", action="store_true", help="글쓰기 화면 점검(글은 올리지 않음)")
    parser.add_argument("--title", default="", help="글 제목")
    parser.add_argument("--body", default="", help="본문 글")
    parser.add_argument("--body-file", default="", help="본문이 든 파일(.md/.txt)")
    parser.add_argument("--images", nargs="*", default=[], help="올릴 사진 경로들")
    parser.add_argument("--category", default="", help="카테고리 이름")
    parser.add_argument("--tags", default="", help="태그 (쉼표 또는 띄어쓰기)")
    parser.add_argument("--publish", action="store_true", help="전체공개로 바로 발행")
    parser.add_argument("--draft", action="store_true", help="발행하지 않고 임시저장")
    parser.add_argument("--show", action="store_true", help="발행할 때 브라우저 화면 보기")
    args = parser.parse_args()

    def status_cb(text: str) -> None:
        print(text, flush=True)

    if args.auth:
        print(authorize(on_status=status_cb))
        return 0
    if args.logout:
        print(logout())
        return 0
    if args.selftest:
        print(selftest(headless=not args.show))
        return 0
    if args.status or not (args.title or args.body or args.body_file):
        print(status_text())
        return 0

    body = args.body
    if args.body_file:
        try:
            body = Path(args.body_file).read_text(encoding="utf-8")
        except Exception as exc:
            print(f"본문 파일을 읽지 못했어요: {args.body_file} ({type(exc).__name__})")
            return 1

    result = publish_naver_blog(
        args.title,
        body,
        image_paths=args.images,
        category=args.category or None,
        tags=args.tags,
        is_public=not args.draft,
        headless=not args.show,
        on_status=status_cb,
    )
    print(publish_result_text(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(_cli())
