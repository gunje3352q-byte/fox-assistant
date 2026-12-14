#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🌐 web_browser.py — 실제 PC 브라우저(Playwright)로 사이트를 직접 열어 읽기

`read_webpage` 는 주소로 받은 HTML 글자만 긁습니다. 그래서 당근·마트 전단·쇼핑몰처럼
화면을 자바스크립트로 그리는 사이트는 빈 화면만 보입니다.
이 모듈은 PC에 이미 있는 Edge(없으면 내장 크롬)를 실제로 띄워, 화면이 다 그려진 뒤의
글자와 링크를 읽어 옵니다. 네이버 블로그 발행(naver_blog.py)과 같은 브라우저를 씁니다.

파이썬에서:
    import web_browser
    print(web_browser.browse_url("https://www.daangn.com/kr/"))
    print(web_browser.search_daangn("갤럭시 S25", region="김해시"))

명령창에서:
    python web_browser.py --url https://www.daangn.com/kr/
    python web_browser.py --daangn "갤럭시 S25" --region 김해시

⚠️ 알아 둘 것
  · 조회만 합니다. 로그인·글쓰기·결제·끌올 같은 일은 하지 않습니다.
  · 당근은 PC 웹에서 매물 조회까지만 됩니다. 결제(당근페이), 직거래 현장 확인,
    끌올·가격 수정 같은 앱 전용 기능은 브라우저로도 할 수 없습니다.
  · 브라우저 화면을 보고 싶으면 .env 에 WEB_BROWSER_HEADLESS=0 을 넣으세요.
    (자동 로그인·캡차가 뜰 때 확인용. 평소에는 숨긴 채로 빠르게 읽습니다)
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sys
import time
from contextlib import contextmanager
from urllib.parse import quote, unquote, urljoin, urlparse

DEFAULT_MAX_CHARS = 8000
PAGE_TIMEOUT_MS = 30_000          # 페이지 한 장 여는 데 기다리는 시간
NETWORK_IDLE_MS = 8_000           # 화면이 잠잠해질 때까지 (안 잠잠해도 넘어감)
SETTLE_MS = 800                   # 다 그려진 뒤 한 번 더 기다리는 시간
SCROLL_PX = 1200
MAX_LINKS = 25

DAANGN_BASE = "https://www.daangn.com"
DAANGN_SEARCH_URL = DAANGN_BASE + "/kr/search/buy-sell/?q={query}"
DAANGN_DEFAULT_REGION = "김해시"
# '김해시'처럼 시·군 이름만 주면 이 동네를 먼저 고릅니다(기본 동네).
DAANGN_PREFERRED_DONG = "내외동"
DAANGN_MAX_ITEMS = 15
DAANGN_SCAN_FACTOR = 3             # 타지역을 걸러도 남도록 limit 의 몇 배까지 훑어볼지
DAANGN_SCAN_MAX = 60               # 한 번에 훑어볼 매물 카드 최대 수
DAANGN_REGION_WAIT_MS = 20_000      # 지역을 고른 뒤 화면이 바뀔 때까지
DAANGN_INPUT_WAIT_MS = 4_000        # 지역 검색창이 뜰 때까지
DAANGN_OPTION_WAIT_MS = 8_000       # 지역 목록이 뜰 때까지

# 윈도우 크롬/엣지와 비슷하게 보이게 합니다. 기본 'HeadlessChrome' 이름은
# 일부 사이트가 자동 접속으로 보고 막기 때문입니다.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0"
)

BROWSER_REQUIRED_MESSAGE = (
    "브라우저로 여는 데 필요한 'playwright' 를 쓰지 못했어요. "
    "PC 에서 start.bat 을 한 번 실행하면 자동으로 준비됩니다. "
    "(직접 하려면: pip install -r requirements.txt → python -m playwright install chromium)"
)


class BrowserError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


# ---------------------------------------------------------------------------
# 1. 설정 · 브라우저 열기
# ---------------------------------------------------------------------------

def browser_channel() -> str:
    """브라우저 종류. 기본은 PC에 이미 있는 Edge. 'chromium' 이면 내장 크롬."""
    return (os.getenv("WEB_BROWSER_CHANNEL") or os.getenv("NAVER_BROWSER_CHANNEL") or "msedge").strip()


def default_headless() -> bool:
    raw = (os.getenv("WEB_BROWSER_HEADLESS") or "").strip().lower()
    if not raw:
        return True
    return raw not in ("0", "false", "no", "off", "n")


def _sync_playwright():
    """Playwright 를 불러옵니다. 테스트에서는 이 함수를 가짜로 바꿔 끼웁니다."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - 설치 안내
        raise BrowserError(BROWSER_REQUIRED_MESSAGE + f" (원래 오류: {type(exc).__name__})") from exc
    return sync_playwright


def _launch(chromium, **kwargs):
    """'자동화 중' 표시(Playwright 기본 --enable-automation)를 뺀 채로 엽니다.

    사이트가 자동 접속으로 보고 막는 걸 줄입니다.
    (가짜 브라우저처럼 이 옵션을 모르면 빼고 한 번 더 시도합니다)
    """
    try:
        return chromium.launch(ignore_default_args=["--enable-automation"], **kwargs)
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
    errors: list[str] = []
    channel = browser_channel()
    if channel and channel.lower() not in ("chromium", "none", "off", "0"):
        try:
            return _launch(pw.chromium, channel=channel, headless=headless, args=args)
        except Exception as exc:
            errors.append(f"{channel}: {type(exc).__name__}")
    try:
        return _launch(pw.chromium, headless=headless, args=args)
    except Exception as exc:
        errors.append(f"chromium: {type(exc).__name__}")
        raise BrowserError(
            "브라우저를 열지 못했어요. PC 에서 start.bat 을 한 번 실행해 브라우저를 준비해 주세요.\n"
            f"(시도 결과: {', '.join(errors)})"
        ) from exc


@contextmanager
def _browser_page(headless: bool | None = None):
    """브라우저 한 개를 열어 page 를 빌려 주고, 끝나면 반드시 닫습니다."""
    sync_playwright = _sync_playwright()
    pw = None
    browser = None
    context = None
    try:
        pw = sync_playwright().start()
        browser = _launch_browser(pw, default_headless() if headless is None else bool(headless))
        context = browser.new_context(
            locale="ko-KR",
            timezone_id="Asia/Seoul",
            viewport={"width": 1366, "height": 900},
            user_agent=USER_AGENT,
        )
        try:
            context.set_default_timeout(PAGE_TIMEOUT_MS)
        except Exception:
            pass
        # 자동화 흔적(navigator.webdriver)을 지우는 스크립트를 먼저 심습니다.
        add_init_script = getattr(context, "add_init_script", None)
        if callable(add_init_script):
            try:
                add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
            except Exception:
                pass
        page = context.new_page()
        yield page
    finally:
        for closer in (
            lambda: context and context.close(),
            lambda: browser and browser.close(),
            lambda: pw and pw.stop(),
        ):
            try:
                closer()
            except Exception:
                pass


def _settle(page) -> None:
    """화면이 다 그려질 때까지 기다립니다. networkidle 이 안 되면 짧게만 기다립니다."""
    try:
        page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_MS)
    except Exception:
        pass
    try:
        page.mouse.wheel(0, SCROLL_PX)      # 아래쪽에 늦게 뜨는 내용까지 한 번 내려 봄
        page.wait_for_timeout(SETTLE_MS)
        page.mouse.wheel(0, -SCROLL_PX)
    except Exception:
        pass
    try:
        page.wait_for_timeout(300)
    except Exception:
        pass


def _inner_text(element) -> str:
    try:
        return (element.inner_text() or "").strip()
    except Exception:
        return ""


def _attr(element, name: str) -> str:
    try:
        return (element.get_attribute(name) or "").strip()
    except Exception:
        return ""


def _title(page) -> str:
    try:
        return (page.title() or "").strip()
    except Exception:
        return ""


def _page_url(page, fallback: str) -> str:
    try:
        return str(page.url or fallback)
    except Exception:
        return fallback


# ---------------------------------------------------------------------------
# 2. 주소 확인
# ---------------------------------------------------------------------------

def _looks_local_url(url: str) -> bool:
    """집 안 주소(localhost·사설 IP)는 열지 않습니다. (남의 페이지 글에 속아 내부 주소를 열지 않게)"""
    host = (urlparse(url).hostname or "").strip().lower().strip("[]")
    if not host or host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def normalize_url(url: str) -> str:
    """주소를 http(s) 형식으로 맞춥니다. 열면 안 되는 주소면 BrowserError."""
    raw = str(url or "").strip().strip("<>").strip()
    if not raw:
        raise BrowserError("읽을 주소가 비어 있습니다. http:// 또는 https:// 로 시작하는 주소를 넣어 주세요.")
    if not re.match(r"^https?://", raw, re.I):
        if re.match(r"^[\w.-]+\.[A-Za-z]{2,}", raw):
            raw = "https://" + raw
        else:
            raise BrowserError(f"주소 형식이 올바르지 않습니다: {str(url)[:200]}")
    if _looks_local_url(raw):
        raise BrowserError("집 안(내부) 주소는 열지 않습니다. 인터넷에 공개된 http/https 주소만 열 수 있어요.")
    return raw


# ---------------------------------------------------------------------------
# 3. 화면 글자·링크 뽑기
# ---------------------------------------------------------------------------

# 화면에 실제로 보이는 글자(innerText)를 씁니다. 숨은 메뉴 글자는 innerText 에서 빠집니다.
_EXTRACT_JS = """
() => {
  const pickRoot = () => {
    const sels = ['article', 'main', '[role="main"]', '#content', '#main'];
    for (const sel of sels) {
      const found = [...document.querySelectorAll(sel)].filter((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && (el.innerText || '').trim().length > 200;
      });
      if (found.length) {
        found.sort((a, b) => (b.innerText || '').length - (a.innerText || '').length);
        return found[0];
      }
    }
    return document.body;
  };
  const root = pickRoot();
  const raw = root ? (root.innerText || root.textContent || '') : '';
  const lines = [];
  for (const piece of raw.split('\\n')) {
    const line = piece.replace(/[ \\t\\u00a0]+/g, ' ').trim();
    if (!line) continue;
    if (lines.length && lines[lines.length - 1] === line) continue;
    lines.push(line);
  }
  const links = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href || '';
    if (!/^https?:/i.test(href) || seen.has(href)) continue;
    const label = (a.innerText || a.getAttribute('aria-label') || a.title || '')
      .replace(/\\s+/g, ' ').trim();
    if (!label || label.length > 80) continue;
    seen.add(href);
    links.push({text: label, href});
    if (links.length >= 40) break;
  }
  return {title: document.title || '', text: lines.join('\\n'), links};
}
"""


def _extract_page(page) -> dict:
    try:
        data = page.evaluate(_EXTRACT_JS)
    except Exception as exc:
        raise BrowserError(f"화면 글자를 읽지 못했어요. ({type(exc).__name__})") from exc
    return data if isinstance(data, dict) else {}


def _format_browse(url: str, data: dict, max_chars: int) -> str:
    title = str(data.get("title") or "").strip()
    body = re.sub(r"\n{3,}", "\n\n", str(data.get("text") or "")).strip()
    links = [ln for ln in (data.get("links") or []) if isinstance(ln, dict)]
    if not body:
        return (
            "브라우저로 열었지만 화면에 읽을 글자가 없습니다. 사진·동영상만 있는 페이지이거나 "
            f"로그인이 필요한 화면일 수 있어요. (주소: {url[:200]})"
        )

    head: list[str] = []
    if title:
        head.append(f"[제목] {title[:200]}")
    head.append(f"[주소] {url}")
    head.append("[브라우저] 실제 브라우저로 화면을 그린 뒤 읽은 글자입니다.")

    text = body[:max_chars].rstrip()
    out = "\n".join(head) + "\n[본문]\n" + text
    if len(body) > max_chars:
        out += (
            f"\n\n(본문 {len(body)}자 중 {max_chars}자까지만 보여 줍니다. "
            "더 필요하면 max_chars 를 늘려 주세요.)"
        )

    shown: list[str] = []
    seen: set[str] = set()
    for link in links:
        href = str(link.get("href") or "").strip()
        label = re.sub(r"\s+", " ", str(link.get("text") or "")).strip()
        if not href or href in seen:
            continue
        if href.startswith("javascript:"):
            continue
        seen.add(href)
        shown.append(f"- {label[:70]} → {href}")
        if len(shown) >= MAX_LINKS:
            break
    if shown:
        out += "\n[주요 링크]\n" + "\n".join(shown)
    return out


# ---------------------------------------------------------------------------
# 4. 사이트 열어 읽기 (browse_url)
# ---------------------------------------------------------------------------

def browse_url(url: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """주소를 실제 브라우저로 열어 화면 글자와 주요 링크를 돌려줍니다.

    자바스크립트로 그려지는 사이트(당근·쇼핑몰·마트 행사 페이지)에서 `read_webpage`
    대신 씁니다. 실패해도 예외 대신 한국어 안내 문장을 돌려줍니다.
    """
    try:
        target = normalize_url(url)
    except BrowserError as exc:
        return str(exc)

    try:
        limit = int(max_chars or DEFAULT_MAX_CHARS)
    except (TypeError, ValueError):
        limit = DEFAULT_MAX_CHARS
    limit = max(500, min(20000, limit))

    try:
        with _browser_page() as page:
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            except Exception as exc:
                return (
                    f"브라우저로 페이지를 열지 못했어요({type(exc).__name__}). "
                    "인터넷 연결을 확인하거나 다른 주소를 써 보세요."
                )
            _settle(page)
            data = _extract_page(page)
            if not data.get("title"):
                data["title"] = _title(page)
            return _format_browse(_page_url(page, target), data, limit)
    except BrowserError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001
        return f"브라우저로 페이지를 읽는 중 문제가 생겼어요. ({type(exc).__name__}) {str(exc)[:200]}"


# ---------------------------------------------------------------------------
# 5. 당근 중고거래 조회 (search_daangn)
# ---------------------------------------------------------------------------

_PRICE_RE = re.compile(r"^(?:\d[\d,]*\s*원|나눔|무료나눔)$")
_TIME_RE = re.compile(
    r"^(?:끌올\s*)?(?:방금\s*전|\d+\s*(?:초|분|시간|일|주|개월|년)\s*전)$"
)
_DONG_RE = re.compile(r"^[가-힣A-Za-z0-9·.\s]{1,15}(?:동|읍|면|가|리)$")


def _region_label(text: str) -> str:
    """'지역 선택: 서울특별시 중구 신당동' → '서울특별시 중구 신당동'."""
    label = re.sub(r"\s+", " ", str(text or "")).strip()
    if ":" in label:
        label = label.split(":", 1)[1].strip()
    return label


# 당근 매물 카드에는 '내외동'처럼 동네 이름만 나옵니다. 그래서 카드의 동네가
# 아래 목록에 없으면 다른 지역(예: 목포 '하당동') 매물로 봅니다.
# 김해시 읍·면·행정동·법정동 이름입니다(2026년 기준, 법정동 34곳 + 행정동 이름).
DAANGN_KNOWN_DONGS = {
    "김해시": frozenset({
        # 읍·면
        "진영읍",
        "주촌면", "진례면", "한림면", "생림면", "상동면", "대동면",
        # 행정동
        "동상동", "회현동", "부원동", "내외동", "북부동", "칠산서부동",
        "활천동", "삼안동", "불암동", "장유1동", "장유2동", "장유3동",
        # 법정동 (회현동: 봉황·서상 / 내외동: 내·외 / 북부동: 구산·대성·삼계 …)
        "봉황동", "서상동", "내동", "외동", "구산동", "대성동", "삼계동",
        "강동", "명법동", "이동", "전하동", "풍유동", "화목동", "흥동",
        "삼정동", "어방동", "삼방동", "안동", "지내동",
        "유하동", "내덕동", "무계동", "부곡동", "신문동",
        "삼문동", "대청동",
        "관동동", "율하동", "장유동", "응달동", "수가동",
    }),
}

_REGION_NAME_RE = re.compile(r"^[가-힣A-Za-z0-9·\s]{2,25}(?:동|읍|면|가|리|시|군|구)$")
_DONG_TAIL_RE = re.compile(r"^[가-힣A-Za-z0-9·]{1,10}(?:동|읍|면)$")


def _looks_like_region_name(text: str) -> bool:
    """'경상남도 김해시 내외동'처럼 지역 이름으로 보이는 글자인지."""
    label = _region_label(text)
    if not label or len(label) > 25:
        return False
    if any(word in label for word in ("필터", "현재 위치", "정렬", "검색")):
        return False
    return bool(_REGION_NAME_RE.match(label))


def _dong_token(text: str) -> str:
    """'경상남도 김해시 내외동' → '내외동'. 동네 이름이 아니면 빈 글자."""
    parts = [p for p in re.split(r"\s+", _region_label(text)) if p]
    if not parts:
        return ""
    token = parts[-1]
    return token if _DONG_TAIL_RE.match(token) else ""


def _city_token(region: str) -> str:
    """'경상남도 김해시 내외동' → '김해시'. 시·군 이름이 없으면 마지막 낱말."""
    parts = [p for p in re.split(r"\s+", _region_label(region)) if p]
    for part in reversed(parts):
        if part.endswith(("시", "군")) and len(part) <= 10:
            return part
    return parts[-1] if parts else ""


def _known_dongs(city: str) -> set:
    """기본으로 들고 있는 그 시·군의 동네 이름 집합. 모르는 곳이면 빈 집합.

    '김해'처럼 시·군을 빼고 넣어도 '김해시' 목록을 찾습니다.
    """
    city = str(city or "").strip()
    if not city:
        return set()
    if city in DAANGN_KNOWN_DONGS:
        return set(DAANGN_KNOWN_DONGS[city])
    for key, names in DAANGN_KNOWN_DONGS.items():
        if key.startswith(city) or city.startswith(key.rstrip("시군").rstrip("광역")):
            return set(names)
    return set()


def _collect_region_dongs(page, city: str) -> set:
    """지역 변경 창에 뜬 '경상남도 김해시 ○○동' 버튼에서 그 시·군의 동네 이름을 모읍니다."""
    found: set = set()
    if not city:
        return found
    try:
        buttons = page.query_selector_all("button")
    except Exception:
        return found
    for element in buttons or []:
        text = _region_label(_inner_text(element))
        if not text or city not in text:
            continue
        token = _dong_token(text)
        if token:
            found.add(token)
    return found


def _find_region_button(page):
    """지역 변경 버튼을 찾습니다. (당근은 화면 글자가 '서울특별시 중구 신당동',
    읽어 주는 이름(aria-label)이 '지역 선택: ...' 인 경우가 있습니다)"""
    try:
        buttons = page.query_selector_all("button")
    except Exception:
        return None
    fallback = None
    for element in buttons or []:
        text = _inner_text(element)
        aria = _attr(element, "aria-label") or _attr(element, "title")
        hay = f"{aria} {text}".strip()
        if "지역 선택" in hay or hay.startswith("지역 변경"):
            return element, (text or _region_label(aria))
        if fallback is None and _looks_like_region_name(text):
            fallback = (element, text)
    return fallback


def _current_region(page) -> str:
    """지금 화면에 잡혀 있는 지역(예: '경상남도 김해시 내외동')."""
    found = _find_region_button(page)
    return found[1] if found else ""


def _click_button_containing(page, needles: list[str], timeout_ms: int = 6000) -> str:
    """글자가 들어간 버튼을 찾아 누릅니다(화면 글자와 읽어 주는 이름 둘 다 봅니다)."""
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        try:
            buttons = page.query_selector_all("button")
        except Exception:
            buttons = []
        for element in buttons or []:
            text = _inner_text(element)
            hay = f"{_attr(element, 'aria-label')} {text}".strip()
            if not hay:
                continue
            if any(needle and needle in hay for needle in needles):
                try:
                    element.click(timeout=4000)
                    return text or hay
                except Exception:
                    continue
        try:
            page.wait_for_timeout(300)
        except Exception:
            break
    return ""


def _find_region_input(page):
    for selector in (
        'input[placeholder*="지역"]',
        'input[aria-label*="지역"]',
        'dialog input[type="search"]',
        "dialog input",
    ):
        try:
            element = page.query_selector(selector)
        except Exception:
            element = None
        if element is not None:
            return element
    return None


def _pick_region_button(page, region: str):
    """검색으로 나온 지역 목록에서 고를 버튼을 찾습니다. (김해시 → 내외동 우선)"""
    try:
        buttons = page.query_selector_all("button")
    except Exception:
        return None
    candidates = []
    for element in buttons or []:
        text = _inner_text(element)
        if not text or not _looks_like_region_name(text):
            continue
        if region in text:
            candidates.append((element, text))
    if not candidates:
        return None
    if DAANGN_PREFERRED_DONG and DAANGN_PREFERRED_DONG not in region:
        for element, text in candidates:
            if DAANGN_PREFERRED_DONG in text:
                return element, text
    return candidates[0]


def _wait_region_applied(page, chosen: str, timeout_ms: int | None = None) -> bool:
    """지역을 고른 뒤 화면이 그 지역으로 바뀔 때까지 기다립니다."""
    wait_ms = DAANGN_REGION_WAIT_MS if timeout_ms is None else timeout_ms
    key = ""
    parts = [p for p in str(chosen or "").split() if p]
    if parts:
        key = parts[-1]                      # 보통 '내외동'
    deadline = time.time() + wait_ms / 1000
    while time.time() < deadline:
        current = _current_region(page)
        if current and (key and key in current):
            return True
        if current and not key and chosen and chosen in current:
            return True
        try:
            page.wait_for_timeout(400)
        except Exception:
            break
    return False


def _select_region(page, region: str) -> tuple[str, str, set]:
    """지역 변경 창에서 region 을 골라 적용합니다.

    돌려주는 값: (실제로 고른 지역 이름, 안내 문장, 그 시·군 동네 이름 집합).
    실패하면 ('', 이유, 모은 동네 이름).
    """
    if not region:
        return "", "", set()
    found = _find_region_button(page)
    if found is None:
        return "", "지역 변경 버튼을 찾지 못했습니다", set()
    element, _label = found
    try:
        element.click(timeout=5000)
    except Exception:
        if not _click_button_containing(page, ["지역 선택"]):
            return "", "지역 변경 버튼을 누르지 못했습니다", set()
    try:
        page.wait_for_timeout(700)
        box = _find_region_input(page)
        deadline = time.time() + DAANGN_INPUT_WAIT_MS / 1000
        while box is None and time.time() < deadline:
            page.wait_for_timeout(300)
            box = _find_region_input(page)
        if box is None:
            return "", "지역 검색창을 찾지 못했습니다", set()
        try:
            box.fill(region)
        except Exception:
            try:
                box.click(timeout=3000)
                page.keyboard.type(region, delay=30)
            except Exception:
                return "", "지역 이름을 입력하지 못했습니다", set()
        page.wait_for_timeout(800)

        deadline = time.time() + DAANGN_OPTION_WAIT_MS / 1000
        picked = None
        while time.time() < deadline and picked is None:
            picked = _pick_region_button(page, region)
            if picked is None:
                page.wait_for_timeout(300)
        # 지역 목록에 함께 뜬 그 시·군의 동네 이름을 모아 둡니다(타지역 매물을 가릴 기준).
        dongs = _collect_region_dongs(page, _city_token(region))
        if picked is None:
            return "", f"지역 목록에서 '{region}' 를 찾지 못했습니다", dongs
        element, chosen = picked
        try:
            element.click(timeout=5000)
        except Exception:
            return "", "지역을 고르는 버튼을 누르지 못했습니다", dongs
        token = _dong_token(chosen)
        if token and (not _city_token(region) or _city_token(region) in chosen):
            dongs.add(token)
        if not _wait_region_applied(page, chosen):
            current = _current_region(page)
            return "", (
                f"'{region}' 로 바꾸려 했지만 화면에서 바뀐 것을 확인하지 못했습니다"
                + (f" (지금 지역: {current})" if current else "")
                + ". 아래 목록은 지금 설정된 지역 기준일 수 있습니다."
            ), dongs
        return chosen, "", dongs
    except Exception as exc:  # noqa: BLE001
        return "", f"지역 변경 중 오류({type(exc).__name__})", set()


def _parse_daangn_card(text: str, url: str) -> dict:
    """매물 카드 한 장의 글자에서 제목·가격·동네·시간을 뽑습니다.

    '바로구매' 표기가 있으면 is_parcel=True 로 남깁니다. 당근은 지역을 좁혀도
    전국 '바로구매(택배거래)' 매물을 함께 보여 주기 때문에, 이 표시와 동네 이름을
    함께 봐야 김해 동네 매물인지 가려낼 수 있습니다.
    """
    lines = []
    is_parcel = False
    for raw in str(text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        if "바로구매" in line:
            is_parcel = True
            line = line.replace("바로구매", "").strip(" ·/|,.")
        if not line or line in ("·", "판매완료"):
            continue
        if line.lower().startswith("thumbnail"):
            line = line[len("thumbnail"):].strip()
            if not line:
                continue
        lines.append(line)

    item = {
        "title": "", "price": "", "region": "", "time": "",
        "url": url, "is_parcel": is_parcel,
    }
    rest: list[str] = []
    for line in lines:
        if not item["price"] and _PRICE_RE.match(line):
            item["price"] = line
            continue
        if not item["time"] and _TIME_RE.match(line):
            item["time"] = line
            continue
        if not item["region"] and _DONG_RE.match(line):
            item["region"] = line
            continue
        rest.append(line)
    if rest:
        item["title"] = rest[0][:120]
    elif item["price"] or item["region"]:
        item["title"] = "(제목 없음)"
    if not item["title"]:
        return {}
    return item


# /kr/buy-sell/ 뒤에 와도 매물이 아닌 목록·검색 경로 이름입니다.
_DAANGN_SLUG_RESERVED = frozenset({
    "search", "categories", "category", "brand", "brands",
    "keyword", "keywords", "region", "regions", "nearby",
    "popular", "recommend", "recommended",
})


def _daangn_slug(href: str) -> str:
    """매물 링크에서 `/kr/buy-sell/` 뒤 마지막 슬러그를 뽑습니다.

    목록·검색 경로(`/kr/buy-sell/`, `/kr/buy-sell/search/?q=...`,
    `/kr/buy-sell/categories/...`)이거나 슬러그가 비어 있으면 빈 문자열입니다.

    당근 매물 주소는 `/kr/buy-sell/<슬러그>/` 모양이고, 슬러그는
    `25-pvhf41zyzey8`처럼 숫자로 시작하기도 하지만
    `갤럭시-s25-실버-abc123`처럼 한글·영문으로 시작하거나
    `%EA%B0%A4%EB%9F%AD%EC%8B%9C-...`처럼 URL 인코딩된 쪽이 더 많습니다.
    숫자로 시작하는 주소만 받으면 이런 매물을 전부 버리므로,
    어떤 글자로 시작하든 마지막 세그먼트를 슬러그로 봅니다.
    돌려주는 값은 URL 인코딩을 푼 형태라, 같은 매물이 인코딩만 다르게
    두 번 걸려도 같은 슬러그 하나로 묶입니다(중복 제거용).
    """
    href = str(href or "").strip()
    if not href:
        return ""
    try:
        path = urlparse(urljoin(DAANGN_BASE, href)).path
    except ValueError:
        return ""
    match = re.search(r"/kr/buy-sell/([^/?#]+)", path)
    if not match:
        return ""
    try:
        slug = unquote(match.group(1)).strip()
    except Exception:  # noqa: BLE001 - 이상한 인코딩이면 원문 그대로 씁니다
        slug = match.group(1).strip()
    if not slug or slug.lower() in _DAANGN_SLUG_RESERVED:
        return ""
    return slug


def _daangn_items(page, limit: int) -> list[dict]:
    try:
        anchors = page.query_selector_all('a[href*="/kr/buy-sell/"]')
    except Exception:
        anchors = []
    items: list[dict] = []
    seen: set[str] = set()
    for anchor in anchors or []:
        try:
            href = anchor.get_attribute("href") or ""
        except Exception:
            href = ""
        slug = _daangn_slug(href)
        if not slug or slug in seen:
            continue
        seen.add(slug)
        item = _parse_daangn_card(_inner_text(anchor), urljoin(DAANGN_BASE, href))
        if item:
            items.append(item)
        if len(items) >= limit:
            break
    return items


def _region_dong_set(region: str, chosen: str = "", collected=None) -> tuple[set, str, str]:
    """어느 동네까지를 '그 지역'으로 볼지 정합니다.

    돌려주는 값: (동네 이름 집합, 시·군 이름, 기준을 밝히는 안내 문장)
    · '김해시 삼계동'처럼 동네까지 말했으면 그 동네만 봅니다.
    · '김해시'처럼 시·군만 말했으면 지역 창에서 모은 동네 + 기본 목록을 씁니다.
    """
    region = str(region or "").strip()
    chosen = str(chosen or "").strip()
    city = _city_token(region) or _city_token(chosen)

    explicit = _dong_token(region)
    if explicit:
        return {explicit}, city, ""

    dongs = set(collected or set())
    dongs |= _known_dongs(city)
    token = _dong_token(chosen)
    if token and (not city or city in chosen):
        dongs.add(token)              # 요청한 시·군일 때만 고른 동네를 더합니다
    if dongs:
        return dongs, city, ""

    # 아는 동네가 하나도 없으면 지역 구분 없이 보여 주고, 그 사실을 숨기지 않습니다.
    return set(), city, (
        f"'{city or region}' 동네 목록을 확인하지 못해 타지역을 가려내지 못했습니다. "
        "아래 동네 이름은 판매자가 적은 그대로입니다."
    )


def _is_local_item(item: dict, city: str, dongs: set) -> bool:
    """이 매물이 요청한 시·군 안의 동네 매물인지 살펴봅니다."""
    region_text = re.sub(r"\s+", " ", str(item.get("region") or "")).strip()
    if not region_text:
        return False
    if city and city in region_text:
        return True
    if not dongs:
        return True                      # 가려낼 동네 목록이 없으면 예전처럼 다 보여 줌
    if region_text in dongs:
        return True
    token = _dong_token(region_text)
    return bool(token and token in dongs)


def _dong_sample(dongs: set, limit: int = 6) -> str:
    """사람이 알아보기 쉬운 동네 이름 몇 개를 골라 '·'로 잇습니다."""
    preferred = [
        DAANGN_PREFERRED_DONG, "삼계동", "율하동", "장유1동", "진영읍", "부원동",
    ]
    picked = [name for name in preferred if name and name in dongs]
    for name in sorted(dongs):
        if len(picked) >= limit:
            break
        if name not in picked:
            picked.append(name)
    return "·".join(picked[:limit])


def _other_label(item: dict) -> str:
    """타지역 매물 앞에 붙일 표시."""
    if item.get("is_parcel"):
        return "[타지역/택배]"
    if item.get("region"):
        return "[타지역]"
    return "[지역 확인 안 됨]"


def _format_daangn_items(items: list[dict], prefix="") -> list[str]:
    """매물 목록을 '번호. 제목 · 가격 / 동네 / 시간' 모양으로 만듭니다.

    prefix 에 글자를 넣거나, 매물마다 다른 표시를 붙이려면 함수를 넣습니다.
    """
    mark = prefix if callable(prefix) else (lambda _item: prefix)
    out: list[str] = []
    for index, item in enumerate(items, start=1):
        meta = [x for x in (item.get("region"), item.get("time")) if x]
        head = item.get("title") or "(제목 없음)"
        if item.get("price"):
            head += f" · {item['price']}"
        if meta:
            head += " / " + " / ".join(meta)
        label = mark(item) or ""
        out.append(f"{index}. {label + ' ' if label else ''}{head}")
        if item.get("url"):
            out.append(f"   {item['url']}")
    return out


def search_daangn(query: str, region: str = DAANGN_DEFAULT_REGION,
                  max_items: int = DAANGN_MAX_ITEMS) -> str:
    """당근 중고거래를 실제 브라우저로 열어 매물 목록을 돌려줍니다.

    query  : 검색어 (예: '갤럭시 S25')
    region : 찾을 지역 (예: '김해시', '김해시 내외동', '부산광역시'). 기본 김해시.
             시·군 이름만 주면 '내외동'처럼 그 안의 동네를 골라 좁혀 봅니다.
    max_items : 최대 몇 건 (기본 15)

    당근은 지역을 좁혀도 전국 '바로구매(택배거래)' 매물을 함께 보여 줍니다.
    그래서 카드의 동네 이름을 그 시·군의 동네 목록과 맞춰 보고,
    그 지역 동네 매물만 먼저 보여 드립니다. 한 건도 없으면 없다고 먼저 밝힙니다.

    조회만 합니다. 결제·끌올·글 수정은 하지 않습니다(당근 앱에서만 됩니다).
    """
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return "당근에서 찾을 검색어가 비어 있습니다. 예: '갤럭시 S25'처럼 넣어 주세요."
    region = re.sub(r"\s+", " ", str(region or "")).strip() or DAANGN_DEFAULT_REGION
    try:
        limit = int(max_items or DAANGN_MAX_ITEMS)
    except (TypeError, ValueError):
        limit = DAANGN_MAX_ITEMS
    limit = max(1, min(40, limit))
    # 타지역 매물이 섞여도 동네 매물이 limit 만큼 남도록 넉넉히 훑어봅니다.
    scan = max(limit * DAANGN_SCAN_FACTOR, limit + 5)
    scan = min(scan, DAANGN_SCAN_MAX)

    url = DAANGN_SEARCH_URL.format(query=quote(q))
    try:
        with _browser_page() as page:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            except Exception as exc:
                return (
                    f"당근 검색 화면을 열지 못했어요({type(exc).__name__}). "
                    "인터넷 연결을 확인하고 다시 시도해 주세요."
                )
            _settle(page)
            chosen, region_note, collected_dongs = _select_region(page, region)
            _settle(page)
            items = _daangn_items(page, scan)
            current = _current_region(page)
            page_url = _page_url(page, url)
    except BrowserError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001
        return f"당근을 읽는 중 문제가 생겼어요. ({type(exc).__name__}) {str(exc)[:200]}"

    dongs, city, dong_note = _region_dong_set(region, chosen, collected_dongs)
    city_label = city or region
    explicit_dong = _dong_token(region)
    scope = f"{city_label} {explicit_dong}" if explicit_dong else f"{city_label} 동네"
    excluded_label = "다른 동네·타지역" if explicit_dong else "타지역·택배"
    local: list[dict] = []
    others: list[dict] = []
    for item in items:
        (local if _is_local_item(item, city, dongs) else others).append(item)

    where = chosen or current or "알 수 없음"
    lines = [f"[당근 중고거래] '{q}' 검색 결과"]
    lines.append(f"[주소] {page_url}")
    if chosen:
        lines.append(f"[지역] {where}")
    else:
        lines.append(f"[지역] {where} (요청한 '{region}'로 바꾸지 못했습니다)")
    if region_note:
        lines.append(f"[참고] {region_note}")
    if dongs:
        sample = _dong_sample(dongs)
        tail = f"({sample} 등)" if len(dongs) > 1 else f"({sample})"
        lines.append(
            f"[동네 기준] {city_label} 동네 이름 {len(dongs)}곳{tail}을 "
            "기준으로 골랐습니다."
        )
    if dong_note:
        lines.append(f"[참고] {dong_note}")

    if not items:
        lines.append("")
        lines.append(f"{scope} 직거래 매물은 현재 0건입니다")
        lines.append(
            "지역을 넓히거나 다른 검색어로 다시 찾아 볼 수 있어요. "
            "화면에 매물이 없거나, 당근이 자동 접속을 잠시 막았을 수 있습니다."
        )
        return "\n".join(lines)

    if local:
        shown = local[:limit]
        lines.append("")
        lines.append(f"[{scope} 매물] {len(shown)}건")
        if len(local) > len(shown):
            lines.append(f"(훑어본 {len(local)}건 중 {len(shown)}건만 보여 드립니다)")
        lines.extend(_format_daangn_items(shown))
        if others:
            lines.append("")
            lines.append(
                f"[참고] {excluded_label} 매물 {len(others)}건은 빼고 보여 드렸습니다."
            )
        return "\n".join(lines)

    # 그 지역 동네 매물이 한 건도 없을 때 — 있는 척하지 않고 먼저 밝힙니다.
    lines.append("")
    lines.append(f"{scope} 직거래 매물은 현재 0건입니다")
    lines.append(
        f"아래는 {scope} 밖의 타지역·택배 매물입니다. "
        "직접 만나 거래하기 어려우니 결제 전에 판매자에게 지역과 거래 방법을 꼭 확인하세요."
    )
    lines.append("")
    lines.append(f"[타지역 매물] {min(len(others), limit)}건")
    lines.extend(_format_daangn_items(others[:limit], prefix=_other_label))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 6. 명령창(CLI)
# ---------------------------------------------------------------------------

def _cli() -> int:
    parser = argparse.ArgumentParser(description="실제 브라우저로 사이트를 열어 읽습니다")
    parser.add_argument("--url", default="", help="열어서 읽을 주소")
    parser.add_argument("--daangn", default="", help="당근 중고거래 검색어")
    parser.add_argument("--region", default=DAANGN_DEFAULT_REGION, help="당근 지역 (기본 김해시)")
    parser.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="본문 최대 글자 수")
    parser.add_argument("--show", action="store_true", help="브라우저 화면을 보면서 실행")
    args = parser.parse_args()

    if args.show:
        os.environ["WEB_BROWSER_HEADLESS"] = "0"
    if args.daangn:
        print(search_daangn(args.daangn, region=args.region))
        return 0
    if args.url:
        print(browse_url(args.url, max_chars=args.max_chars))
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(_cli())
