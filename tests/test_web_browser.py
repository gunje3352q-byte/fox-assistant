#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""브라우저 조회 기능 단위 테스트 (Playwright 없이 가짜 브라우저로 확인).

확인하는 것
  1) browse_url — 화면 글자·링크 뽑기, 길이 자르기, Edge→크롬 순서, 안전한 주소 확인
  2) search_daangn — 지역 바꾸기(김해시→내외동), 매물 카드 해석, 결과가 없을 때 안내
  3) bot.py — browse_webpage / search_daangn 도구 등록·호출, read_webpage 403 폴백, 프롬프트 안내

실행:  python3 -m pytest -q      (또는 python -m unittest discover -s tests -v)
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_web_browser.db")
os.environ.setdefault("WEB_BROWSER_CHANNEL", "msedge")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
import web_browser  # noqa: E402


# ---------------------------------------------------------------------------
# 가짜 Playwright (진짜 브라우저를 띄우지 않습니다)
# ---------------------------------------------------------------------------

class FakeElement:
    def __init__(self, page, text: str = "", href: str | None = None, attrs=None):
        self.page = page
        self._text = text
        self._href = href
        self._attrs = attrs or {}

    def inner_text(self) -> str:
        return self._text

    def get_attribute(self, name: str):
        if name == "href":
            return self._href
        return self._attrs.get(name)

    def click(self, timeout=None) -> None:
        self.page.calls.append(("click", self._text))
        if self.page.on_click:
            self.page.on_click(self._text)

    def fill(self, text: str) -> None:
        self.page.calls.append(("fill", text))
        if self.page.on_fill:
            self.page.on_fill(text)


class FakeMouse:
    def __init__(self, page):
        self.page = page

    def wheel(self, x: int, y: int) -> None:
        self.page.calls.append(("wheel", (x, y)))


class FakePage:
    """browse_url / search_daangn 이 실제로 쓰는 메서드만 흉내 냅니다."""

    def __init__(self, *, url: str = "", title: str = "", body: str = "", links=None,
                 region: str = "서울특별시 중구 신당동", dialog_regions=None,
                 cards=None, region_input: bool = True, apply_region: bool = True,
                 evaluate_error: bool = False):
        self.url = url
        self._title = title
        self._body = body
        self._links = links or []
        self.region = region
        self.dialog = False
        self.typed = ""
        self.dialog_regions = dialog_regions or []
        self.cards = cards or []
        self.region_input = region_input
        self.apply_region = apply_region
        self.evaluate_error = evaluate_error
        self.calls: list[tuple] = []
        self.mouse = FakeMouse(self)
        self.closed = False

    # 이동·대기 -------------------------------------------------------------
    def goto(self, url, wait_until=None, timeout=None):
        self.calls.append(("goto", url))
        if not self.url:
            self.url = url

    def wait_for_load_state(self, state=None, timeout=None):
        self.calls.append(("load_state", state))

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    def set_default_timeout(self, ms):
        self.calls.append(("default_timeout", ms))

    def title(self):
        return self._title

    def evaluate(self, js):
        self.calls.append(("evaluate", js[:20]))
        if self.evaluate_error:
            raise RuntimeError("evaluate failed")
        return {"title": self._title, "text": self._body, "links": self._links}

    # 화면 찾기 -------------------------------------------------------------
    def query_selector(self, selector):
        self.calls.append(("query_selector", selector))
        if self.dialog and self.region_input and "지역" in selector:
            return FakeElement(self, "")
        return None

    def query_selector_all(self, selector):
        self.calls.append(("query_selector_all", selector))
        if selector == "button":
            # 실제 당근처럼: 화면 글자는 지역 이름, 읽어 주는 이름(aria-label)은 '지역 선택: ...'
            buttons = [
                FakeElement(
                    self,
                    self.region,
                    attrs={"aria-label": f"지역 선택: {self.region}"},
                )
            ]
            if self.dialog:
                names = self.dialog_regions if self.typed else ["소공동", "중앙동"]
                buttons += [FakeElement(self, name) for name in names]
            return buttons
        if "/kr/buy-sell/" in selector:
            return [FakeElement(self, card["text"], href=card["href"]) for card in self.cards]
        return []

    # 가짜 동작 -------------------------------------------------------------
    def on_click(self, text: str) -> None:
        if self.dialog:
            if text in self.dialog_regions:
                self.dialog = False
                if self.apply_region:
                    self.region = text
            return
        if text == self.region:
            self.dialog = True

    def on_fill(self, text: str) -> None:
        self.typed = text


class FakeContext:
    def __init__(self, page: FakePage):
        self.page = page
        self.options: dict = {}
        self.closed = False
        self.init_scripts: list[str] = []

    def set_default_timeout(self, ms):
        pass

    def add_init_script(self, script=None, path=None):
        self.init_scripts.append(script or "")

    def new_page(self):
        return self.page

    def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, page: FakePage):
        self.page = page
        self.context = FakeContext(page)
        self.closed = False

    def new_context(self, **kwargs):
        self.context.options = kwargs
        return self.context

    def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, page: FakePage, fail_channels=(), fail_all: bool = False):
        self.page = page
        self.fail_channels = set(fail_channels)
        self.fail_all = fail_all
        self.browser = FakeBrowser(page)
        self.launched: dict | None = None

    def launch(self, channel=None, headless=True, args=None, ignore_default_args=None):
        if self.fail_all:
            raise RuntimeError("no browser")
        if channel and channel in self.fail_channels:
            raise RuntimeError(f"{channel} 없음")
        self.launched = {
            "channel": channel,
            "headless": headless,
            "args": args or [],
            "ignore_default_args": ignore_default_args,
        }
        return self.browser


class FakePlaywright:
    def __init__(self, chromium: FakeChromium):
        self.chromium = chromium
        self.stopped = False

    def start(self):
        return self

    def stop(self):
        self.stopped = True


class FakePlaywrightTest(unittest.TestCase):
    """가짜 브라우저를 web_browser 에 끼워 넣고 원래대로 되돌립니다."""

    def install(self, page: FakePage, **launch_kwargs) -> FakeChromium:
        chromium = FakeChromium(page, **launch_kwargs)
        old = web_browser._sync_playwright
        # 실제 Playwright 처럼 '_sync_playwright() → 공장 함수 → .start()' 모양을 흥내 냅니다
        web_browser._sync_playwright = lambda: (lambda: FakePlaywright(chromium))
        self.addCleanup(lambda: setattr(web_browser, "_sync_playwright", old))
        return chromium

    def tearDown(self):
        os.environ.pop("WEB_BROWSER_HEADLESS", None)
        os.environ["WEB_BROWSER_CHANNEL"] = "msedge"


# ---------------------------------------------------------------------------
# 1. browse_url
# ---------------------------------------------------------------------------

class BrowseUrlTest(FakePlaywrightTest):
    def test_reads_rendered_text_and_links(self):
        page = FakePage(
            title="김해 하나로마트 전단",
            body="이번 주 전단\n삼겹살 1kg 9,900원\n내일까지",
            links=[{"text": "전단 보기", "href": "https://example.com/flyer"}],
        )
        self.install(page)

        text = web_browser.browse_url("https://example.com/mart")

        self.assertIn("[제목] 김해 하나로마트 전단", text)
        self.assertIn("[본문]", text)
        self.assertIn("삼겹살 1kg 9,900원", text)
        self.assertIn("[주요 링크]", text)
        self.assertIn("전단 보기 → https://example.com/flyer", text)
        self.assertEqual(page.calls[0], ("goto", "https://example.com/mart"))
    def test_waits_and_scrolls_for_lazy_content(self):
        page = FakePage(body="보이는 글")
        self.install(page)
        web_browser.browse_url("https://example.com/lazy")

        self.assertIn(("load_state", "networkidle"), page.calls)
        self.assertTrue(any(call[0] == "wheel" for call in page.calls))

    def test_long_page_is_truncated(self):
        page = FakePage(body="가" * 20000)
        self.install(page)

        text = web_browser.browse_url("https://example.com/long", max_chars=1000)

        body = text.split("[본문]\n", 1)[1].split("\n\n(본문", 1)[0]
        self.assertLessEqual(len(body), 1000)
        self.assertIn("자까지만 보여 줍니다", text)

    def test_uses_edge_first(self):
        page = FakePage(body="본문")
        chromium = self.install(page)

        web_browser.browse_url("https://example.com")

        self.assertEqual(chromium.launched["channel"], "msedge")
        self.assertTrue(chromium.launched["headless"] is True)

    def test_falls_back_to_chromium_when_edge_missing(self):
        page = FakePage(body="본문")
        chromium = self.install(page, fail_channels={"msedge"})

        text = web_browser.browse_url("https://example.com")

        self.assertIsNone(chromium.launched["channel"])
        self.assertIn("본문", text)

    def test_reports_when_no_browser_available(self):
        page = FakePage(body="본문")
        self.install(page, fail_all=True)

        text = web_browser.browse_url("https://example.com")

        self.assertIn("브라우저를 열지 못했어요", text)

    def test_headless_can_be_shown_by_env(self):
        page = FakePage(body="본문")
        chromium = self.install(page)
        os.environ["WEB_BROWSER_HEADLESS"] = "0"

        web_browser.browse_url("https://example.com")

        self.assertFalse(chromium.launched["headless"])

    def test_hides_automation_flag_and_webdriver(self):
        """사이트가 자동 접속으로 보고 막지 않도록 --enable-automation 을 빼고 연다."""
        page = FakePage(body="본문")
        chromium = self.install(page)

        web_browser.browse_url("https://example.com")

        self.assertEqual(chromium.launched["ignore_default_args"], ["--enable-automation"])
        self.assertTrue(
            any("webdriver" in script for script in chromium.browser.context.init_scripts)
        )

    def test_url_without_scheme_gets_https(self):
        page = FakePage(body="본문")
        self.install(page)

        web_browser.browse_url("example.com/notice")

        self.assertEqual(page.calls[0], ("goto", "https://example.com/notice"))

    def test_refuses_bad_and_local_urls(self):
        page = FakePage(body="본문")
        self.install(page)

        self.assertIn("주소 형식이 올바르지 않습니다", web_browser.browse_url("그냥 글자"))
        self.assertIn("읽을 주소가 비어 있습니다", web_browser.browse_url("   "))
        for url in ("http://localhost:8000/", "http://127.0.0.1/", "http://192.168.0.2/admin"):
            self.assertIn("집 안(내부) 주소는 열지 않습니다", web_browser.browse_url(url))
        self.assertFalse(any(call[0] == "goto" for call in page.calls))

    def test_empty_screen_is_reported(self):
        page = FakePage(body="")
        self.install(page)

        text = web_browser.browse_url("https://example.com/blank")

        self.assertIn("읽을 글자가 없습니다", text)

    def test_evaluate_error_is_reported_not_raised(self):
        page = FakePage(body="본문", evaluate_error=True)
        self.install(page)

        text = web_browser.browse_url("https://example.com/broken")

        self.assertIn("화면 글자를 읽지 못했어요", text)

    def test_browser_is_closed(self):
        page = FakePage(body="본문")
        chromium = self.install(page)

        web_browser.browse_url("https://example.com")

        self.assertTrue(chromium.browser.closed)
        self.assertTrue(chromium.browser.context.closed)


# ---------------------------------------------------------------------------
# 2. search_daangn
# ---------------------------------------------------------------------------

DAANGN_REGIONS = [
    "경상남도 김해시 진영읍",
    "경상남도 김해시 내외동",
    "경상남도 김해시 삼계동",
]

DAANGN_CARDS = [
    {
        "text": "갤럭시 S25 256GB\n550,000원\n내외동\n·\n끌올 3시간 전\n바로구매",
        "href": "/kr/buy-sell/123456789/",
    },
    {
        "text": "갤럭시 S25 플러스 256\n620,000원\n삼계동\n2일 전\n바로구매",
        "href": "https://www.daangn.com/kr/buy-sell/987654321/",
    },
]


class DaangnBase(FakePlaywrightTest):
    """당근 테스트 공통: 실패 경로에서 오래 기다리지 않도록 대기 시간을 줄입니다."""

    def setUp(self):
        # 실패 경로에서 20초씩 기다리지 않도록 대기 시간을 짧게 바꿉니다.
        self._saved = (
            web_browser.DAANGN_REGION_WAIT_MS,
            web_browser.DAANGN_INPUT_WAIT_MS,
            web_browser.DAANGN_OPTION_WAIT_MS,
            web_browser.DAANGN_MAX_ITEMS,
        )
        web_browser.DAANGN_REGION_WAIT_MS = 80
        web_browser.DAANGN_INPUT_WAIT_MS = 80
        web_browser.DAANGN_OPTION_WAIT_MS = 80

    def tearDown(self):
        (
            web_browser.DAANGN_REGION_WAIT_MS,
            web_browser.DAANGN_INPUT_WAIT_MS,
            web_browser.DAANGN_OPTION_WAIT_MS,
            web_browser.DAANGN_MAX_ITEMS,
        ) = self._saved
        super().tearDown()


class DaangnTest(DaangnBase):
    def test_searches_region_and_lists_items(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25")

        self.assertIn("갤럭시", text)
        self.assertIn("[지역] 경상남도 김해시 내외동", text)
        self.assertIn("1. 갤럭시 S25 256GB · 550,000원 / 내외동 / 끌올 3시간 전", text)
        self.assertIn("https://www.daangn.com/kr/buy-sell/123456789/", text)
        self.assertIn("2. 갤럭시 S25 플러스 256 · 620,000원 / 삼계동 / 2일 전", text)

    def test_builds_encoded_search_url(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS)
        self.install(page)

        web_browser.search_daangn("갤럭시 S25")

        self.assertIn("q=%EA%B0%A4%EB%9F%AD%EC%8B%9C%20S25", page.calls[0][1])
        self.assertIn(("fill", "김해시"), page.calls)

    def test_prefers_neigae_dong_for_city_name(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS)
        self.install(page)

        web_browser.search_daangn("갤럭시 S25", region="김해시")

        clicked = [text for kind, text in page.calls if kind == "click"]
        self.assertIn("경상남도 김해시 내외동", clicked)
        self.assertNotIn("경상남도 김해시 진영읍", clicked)

    def test_full_region_name_is_used_as_typed(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS)
        self.install(page)

        web_browser.search_daangn("갤럭시 S25", region="김해시 삼계동")

        self.assertIn(("fill", "김해시 삼계동"), page.calls)
        clicked = [text for kind, text in page.calls if kind == "click"]
        self.assertIn("경상남도 김해시 삼계동", clicked)

    def test_no_items_gives_guidance(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=[])
        self.install(page)

        text = web_browser.search_daangn("없는물건")

        self.assertIn("[지역] 경상남도 김해시 내외동", text)
        self.assertIn("다른 검색어", text)

    def test_region_dialog_missing_is_reported(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS, region_input=False)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25")

        self.assertIn("지역 검색창을 찾지 못했습니다", text)
        self.assertIn("바꾸지 못했습니다", text)
        self.assertIn("[지역] 서울특별시 중구 신당동", text)

    def test_region_change_not_applied_is_reported(self):
        """지역 버튼을 눌렀는데 화면이 안 바뀌면, 바뀐 척하지 않고 술직히 알립니다."""
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS, apply_region=False)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25", region="김해시")

        self.assertIn("바뀐 것을 확인하지 못했습니다", text)
        self.assertIn("[지역] 서울특별시 중구 신당동", text)

    def test_empty_query_is_refused(self):
        page = FakePage()
        self.install(page)

        text = web_browser.search_daangn("   ")

        self.assertIn("검색어가 비어 있습니다", text)
        self.assertFalse(page.calls)

    def test_item_limit(self):
        cards = [
            {"text": f"매물{i}\n{i},000원\n내외동\n1시간 전", "href": f"/kr/buy-sell/1000{i}/"}
            for i in range(1, 21)
        ]
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=cards)
        self.install(page)

        text = web_browser.search_daangn("매물", max_items=5)

        self.assertIn("5건", text)
        self.assertIn("5. 매물5", text)
        self.assertNotIn("6. 매물6", text)

    def test_parse_card_fields(self):
        item = web_browser._parse_daangn_card(
            "S.24. 256\n390,000원\n송죽동\n·\n끌올 5일 전\n바로구매",
            "https://www.daangn.com/kr/buy-sell/1/",
        )
        self.assertEqual(item["title"], "S.24. 256")
        self.assertEqual(item["price"], "390,000원")
        self.assertEqual(item["region"], "송죽동")
        self.assertEqual(item["time"], "끌올 5일 전")

    def test_parse_card_share_and_new_post(self):
        item = web_browser._parse_daangn_card("나눔 자전거\n나눔\n율하동\n41분 전", "u")
        self.assertEqual(item["price"], "나눔")
        self.assertEqual(item["title"], "나눔 자전거")
        self.assertEqual(item["region"], "율하동")
        self.assertEqual(item["time"], "41분 전")

    def test_goto_failure_is_reported(self):
        class BrokenPage(FakePage):
            def goto(self, url, wait_until=None, timeout=None):
                raise RuntimeError("net down")

        page = BrokenPage()
        self.install(page)

        text = web_browser.search_daangn("갤럭시")

        self.assertIn("당근 검색 화면을 열지 못했어요", text)


# ---------------------------------------------------------------------------
# 2-2. 매물 슬러그 알아보기 (한글·영문·URL 인코딩)
# ---------------------------------------------------------------------------

GALAXY_SLUG = "갤럭시-s25-실버-abc123"
GALAXY_SLUG_ENCODED = "%EA%B0%A4%EB%9F%AD%EC%8B%9C-s25-%EC%8B%A4%EB%B2%84-abc123"
IPHONE_SLUG_ENCODED = "%EC%95%84%EC%9D%B4%ED%8F%B0-15-pro-def456"
GALAXY_PLUS_SLUG_ENCODED = "%EA%B0%A4%EB%9F%AD%EC%8B%9C-s25-%ED%94%8C%EB%9F%AC%EC%8A%A4-def456"


class DaangnSlugTest(DaangnBase):
    r"""`/kr/buy-sell/<슬러그>/` 에서 숫자로 시작하지 않는 슬러그도 잡는지 봅니다.

    실제 김해 매물 주소는 `/kr/buy-sell/갤럭시-s25-실버-abc123/` 처럼 한글로
    시작하는 쪽이 대부분입니다. 예전 코드는 `\d+` 로만 찾아서 이런 매물을
    전부 버렸습니다.
    """

    def test_slug_from_number_korean_and_english_paths(self):
        self.assertEqual(web_browser._daangn_slug("/kr/buy-sell/25-pvhf41zyzey8/"),
                         "25-pvhf41zyzey8")
        self.assertEqual(
            web_browser._daangn_slug("https://www.daangn.com/kr/buy-sell/%s/" % GALAXY_SLUG),
            GALAXY_SLUG,
        )
        self.assertEqual(web_browser._daangn_slug("/kr/buy-sell/Galaxy-S25-abc123"),
                         "Galaxy-S25-abc123")

    def test_encoded_slug_is_decoded(self):
        """URL 인코딩된 슬러그는 같은 매물을 가리키므로 푼 모양으로 돌려줍니다."""
        self.assertEqual(web_browser._daangn_slug("/kr/buy-sell/%s/" % GALAXY_SLUG_ENCODED),
                         GALAXY_SLUG)
        self.assertEqual(web_browser._daangn_slug("/kr/buy-sell/%s/" % GALAXY_SLUG),
                         web_browser._daangn_slug("/kr/buy-sell/%s/" % GALAXY_SLUG_ENCODED))

    def test_query_and_fragment_are_ignored(self):
        self.assertEqual(web_browser._daangn_slug("/kr/buy-sell/%s/?q=1#top" % GALAXY_SLUG),
                         GALAXY_SLUG)

    def test_list_and_search_paths_are_not_items(self):
        for href in (
            "/kr/buy-sell/",
            "/kr/buy-sell",
            "/kr/buy-sell/?q=%EA%B0%A4%EB%9F%AD%EC%8B%9C",
            "/kr/buy-sell/search/?q=%EA%B0%A4%EB%9F%AD%EC%8B%9C",
            "/kr/buy-sell/search/%s/" % GALAXY_SLUG,
            "/kr/buy-sell/categories/1",
            "/kr/buy-sell/search/categories",
            "",
            "https://www.daangn.com/kr/",
        ):
            self.assertEqual(web_browser._daangn_slug(href), "", href)

    def test_korean_and_encoded_slug_items_are_collected(self):
        cards = [
            {"text": "갤럭시 S25 실버 256GB\n550,000원\n내외동\n3시간 전",
             "href": "/kr/buy-sell/%s/" % GALAXY_SLUG},
            {"text": "아이폰 15 프로 128GB\n900,000원\n삼계동\n1일 전",
             "href": "https://www.daangn.com/kr/buy-sell/%s/" % IPHONE_SLUG_ENCODED},
        ]
        page = FakePage(cards=cards)

        items = web_browser._daangn_items(page, 10)

        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "갤럭시 S25 실버 256GB")
        self.assertEqual(items[0]["price"], "550,000원")
        self.assertEqual(items[0]["region"], "내외동")
        self.assertEqual(items[0]["url"], "https://www.daangn.com/kr/buy-sell/%s/" % GALAXY_SLUG)
        self.assertEqual(items[1]["title"], "아이폰 15 프로 128GB")
        self.assertEqual(items[1]["url"], "https://www.daangn.com/kr/buy-sell/%s/" % IPHONE_SLUG_ENCODED)

    def test_same_post_is_removed_once_even_with_different_encoding(self):
        cards = [
            {"text": "갤럭시 S25 실버 256GB\n550,000원\n내외동\n3시간 전",
             "href": "/kr/buy-sell/%s/" % GALAXY_SLUG},
            {"text": "갤럭시 S25 실버 256GB\n550,000원\n내외동\n3시간 전",
             "href": "https://www.daangn.com/kr/buy-sell/%s/" % GALAXY_SLUG_ENCODED},
            {"text": "갤럭시 S25 실버 256GB\n550,000원\n내외동\n3시간 전",
             "href": "/kr/buy-sell/%s" % GALAXY_SLUG},
            {"text": "갤럭시 S25 실버 256GB\n550,000원\n내외동\n3시간 전",
             "href": "/kr/buy-sell/%s/" % GALAXY_SLUG_ENCODED},
            {"text": "갤럭시 S25 실버 512GB\n700,000원\n삼계동\n2일 전",
             "href": "/kr/buy-sell/갤럭시-s25-실버-xyz789/"},
        ]
        page = FakePage(cards=cards)

        items = web_browser._daangn_items(page, 10)

        self.assertEqual(len(items), 2, [item["url"] for item in items])
        self.assertEqual(items[0]["price"], "550,000원")
        self.assertEqual(items[1]["price"], "700,000원")

    def test_item_limit_still_applies_with_korean_slugs(self):
        cards = [
            {"text": "매물%d\n%d,000원\n내외동\n1시간 전" % (i, i),
             "href": "/kr/buy-sell/갤럭시-%d-abc%d/" % (i, i)}
            for i in range(1, 10)
        ]
        page = FakePage(cards=cards)

        items = web_browser._daangn_items(page, 3)

        self.assertEqual(len(items), 3)
        self.assertEqual([item["title"] for item in items], ["매물1", "매물2", "매물3"])

    def test_search_daangn_lists_korean_slug_items(self):
        """검색 전체 흐름에서도 한글 슬러그 매물이 목록에 나옵니다."""
        cards = [
            {"text": "갤럭시 S25 실버 256GB\n550,000원\n내외동\n3시간 전",
             "href": "/kr/buy-sell/%s/" % GALAXY_SLUG},
            {"text": "갤럭시 S25 플러스\n620,000원\n삼계동\n2일 전\n바로구매",
             "href": "/kr/buy-sell/%s/" % GALAXY_PLUS_SLUG_ENCODED},
        ]
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=cards)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25", region="김해시")

        self.assertIn("1. 갤럭시 S25 실버 256GB · 550,000원 / 내외동 / 3시간 전", text)
        self.assertIn("https://www.daangn.com/kr/buy-sell/%s/" % GALAXY_SLUG, text)
        self.assertIn("2. 갤럭시 S25 플러스 · 620,000원 / 삼계동 / 2일 전", text)


# ---------------------------------------------------------------------------
# 2-1. 김해 동네만 고르기 (타지역 '하당동' 탈배 매물 걸러내기)
# ---------------------------------------------------------------------------

# 실제로 화면에 섞였던 매물 모양입니다: 목포 '하당동' + 바로구매(택배).
DAANGN_CARDS_MIXED = [
    {
        "text": "갤럭시 S25 플러스 256\n620,000원\n내외동\n2일 전\n바로구매",
        "href": "/kr/buy-sell/111111111/",
    },
    {
        "text": "갤럭시 S25 플러스 256\n600,000원\n하당동\n끌올 1일 전\n바로구매",
        "href": "/kr/buy-sell/222222222/",
    },
    {
        "text": "갤럭시 S25 플러스 512\n650,000원\n하당동\n3시간 전\n바로구매",
        "href": "/kr/buy-sell/333333333/",
    },
    {
        "text": "갤럭시 S25 플러스 512\n700,000원\n삼계동\n5시간 전",
        "href": "/kr/buy-sell/444444444/",
    },
]

DAANGN_CARDS_OTHER_ONLY = [
    {
        "text": "갤럭시 S25 플러스 256\n600,000원\n하당동\n끌올 1일 전\n바로구매",
        "href": "/kr/buy-sell/222222222/",
    },
    {
        "text": "갤럭시 S25 플러스\n680,000원\n대연동\n1일 전",
        "href": "/kr/buy-sell/555555555/",
    },
]


class DaangnRegionFilterTest(DaangnBase):
    def test_gimhae_dong_list_covers_real_neighborhoods(self):
        """김해시 동네 목록에 실제 법정동·행정동이 다 들어 있고, 목포 동네는 없어야 한다."""
        dongs = web_browser.DAANGN_KNOWN_DONGS["김해시"]
        self.assertEqual(len(dongs), 50)
        for name in ("내외동", "내동", "외동", "삼계동", "율하동", "장유1동",
                     "장유3동", "진영읍", "주촌면", "봉황동", "서상동", "수가동"):
            self.assertIn(name, dongs)
        for name in ("하당동", "대연동", "상동"):
            self.assertNotIn(name, dongs)

    def test_parse_card_records_parcel_flag(self):
        """'바로구매' 표기가 있었는지 is_parcel 에 남긴다(제목에는 넣지 않는다)."""
        parcel = web_browser._parse_daangn_card(
            "갤럭시 S25+ 256\n600,000원\n하당동\n1일 전\n바로구매",
            "https://www.daangn.com/kr/buy-sell/1/",
        )
        self.assertTrue(parcel["is_parcel"])
        self.assertEqual(parcel["title"], "갤럭시 S25+ 256")
        self.assertEqual(parcel["region"], "하당동")

        local = web_browser._parse_daangn_card(
            "갤럭시 S25\n550,000원\n내외동\n3시간 전", "u"
        )
        self.assertFalse(local["is_parcel"])

    def test_only_gimhae_dong_items_are_shown(self):
        """김해 동네 매물이 있으면 목포 '하당동' 탈배 매물은 빼고 보여 준다."""
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS_MIXED)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25 플러스", region="김해시")

        self.assertIn("[김해시 동네 매물] 2건", text)
        self.assertIn("1. 갤럭시 S25 플러스 256 · 620,000원 / 내외동 / 2일 전", text)
        self.assertIn("2. 갤럭시 S25 플러스 512 · 700,000원 / 삼계동 / 5시간 전", text)
        # 타지역(하당동) 매물은 목록에 나오지 않는다.
        self.assertNotIn("하당동", text)
        self.assertNotIn("222222222", text)
        self.assertNotIn("333333333", text)
        self.assertIn("타지역·택배 매물 2건은 빼고 보여 드렸습니다", text)

    def test_says_zero_when_no_gimhae_dong_items(self):
        """김해 동네 매물이 0건이면 0건이라고 먼저 밝히고, 타지역은 표시해 구분한다."""
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS_OTHER_ONLY)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25 플러스", region="김해시")

        self.assertIn("김해시 동네 직거래 매물은 현재 0건입니다", text)
        self.assertLess(
            text.index("0건입니다"), text.index("하당동"),
            "0건 안내가 타지역 매물보다 먼저 나와야 합니다",
        )
        self.assertIn("1. [타지역/택배] 갤럭시 S25 플러스 256 · 600,000원 / 하당동", text)
        self.assertIn("2. [타지역] 갤럭시 S25 플러스 · 680,000원 / 대연동", text)

    def test_no_items_still_says_zero(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=[])
        self.install(page)

        text = web_browser.search_daangn("없는물건", region="김해시")

        self.assertIn("김해시 동네 직거래 매물은 현재 0건입니다", text)
        self.assertIn("다른 검색어", text)

    def test_dong_names_are_collected_from_region_dialog(self):
        """기본 목록에 없는 시·군은 지역 변경 창에 뜬 동네 이름으로 거른다."""
        page = FakePage(
            dialog_regions=["전라남도 목포시 하당동", "전라남도 목포시 상동"],
            cards=DAANGN_CARDS_OTHER_ONLY,
        )
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25 플러스", region="목포시")

        self.assertIn("[목포시 동네 매물] 1건", text)
        self.assertIn("1. 갤럭시 S25 플러스 256 · 600,000원 / 하당동", text)
        self.assertNotIn("대연동", text)
        self.assertIn("타지역·택배 매물 1건은 빼고", text)

    def test_explicit_dong_keeps_only_that_dong(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS_MIXED)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25 플러스", region="김해시 삼계동")

        self.assertIn("[김해시 삼계동 매물] 1건", text)
        self.assertIn("삼계동", text)
        self.assertNotIn("내외동", text)

    def test_unknown_dong_list_does_not_hide_items(self):
        """동네 목록을 전혀 모를 때는 매물을 숨기지 않고, 기준을 밝히지 못했다고 적는다."""
        page = FakePage(dialog_regions=[], cards=DAANGN_CARDS_MIXED, region_input=False)
        self.install(page)

        text = web_browser.search_daangn("갤럭시 S25 플러스", region="어딘가시")

        self.assertIn("동네 목록을 확인하지 못해", text)
        self.assertIn("갤럭시 S25 플러스 256", text)
        self.assertIn("하당동", text)

    def test_prompt_tells_ai_not_to_call_other_region_gimhae(self):
        """답변 지침에도 타지역을 김해라고 말하지 말라는 줄이 있어야 한다."""
        prompt = bot.system_prompt()
        self.assertIn("[타지역/택배]", prompt)
        self.assertIn("0건이라고 먼저", prompt)


# ---------------------------------------------------------------------------
# 3. bot.py 연결
# ---------------------------------------------------------------------------

class BotToolRegistrationTest(unittest.TestCase):
    def test_tools_are_registered(self):
        names = {tool["function"]["name"] for tool in bot.TOOLS}
        self.assertIn("search_daangn", names)
        # 다이어트: browse_webpage 도구는 없어지고 read_webpage 가 브라우저로 한 번 더 열어 봅니다.
        self.assertNotIn("browse_webpage", names)
        self.assertIn("read_webpage", names)

        daangn = next(t for t in bot.TOOLS if t["function"]["name"] == "search_daangn")
        params = daangn["function"]["parameters"]
        self.assertEqual(params["required"], ["query"])
        self.assertIn("region", params["properties"])
        self.assertIn("김해시", params["properties"]["region"]["description"])

    def test_prompt_tells_ai_not_to_refuse_first(self):
        prompt = bot.system_prompt()
        self.assertIn("search_daangn", prompt)
        self.assertIn("read_webpage", prompt)
        self.assertNotIn("browse_webpage", prompt)
        self.assertIn("안 된다", prompt)
        self.assertIn("끌올", prompt)
        self.assertIn("직거래", prompt)


class BotToolDispatchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.old_browse = bot.browse_webpage
        self.old_search = bot.search_daangn
        self.old_read = bot.read_webpage
        self.old_notify = bot._notify_threadsafe
        bot._notify_threadsafe = lambda chat_id, text: None
        self.calls: list[tuple] = []

    def tearDown(self):
        bot.browse_webpage = self.old_browse
        bot.search_daangn = self.old_search
        bot.read_webpage = self.old_read
        bot._notify_threadsafe = self.old_notify

    async def test_search_daangn_defaults_to_gimhae(self):
        async def fake_search(query, region=bot.DAANGN_DEFAULT_REGION, max_items=None):
            self.calls.append((query, region, max_items))
            return "당근 결과"

        bot.search_daangn = fake_search

        result = await bot.run_tool("search_daangn", {"query": "갤럭시 S25"}, 1)

        self.assertEqual(result, "당근 결과")
        self.assertEqual(self.calls, [("갤럭시 S25", "김해시", None)])

    async def test_read_webpage_403_falls_back_to_browser(self):
        async def fake_read(url, max_chars=None):
            return "페이지가 403 응답을 줬습니다. (주소: https://www.daangn.com/kr/)"

        async def fake_browse(url, max_chars=None):
            self.calls.append(("browse", url))
            return "[본문]\n당근 매물 목록"

        bot.read_webpage = fake_read
        bot.browse_webpage = fake_browse

        result = await bot.run_tool("read_webpage", {"url": "https://www.daangn.com/kr/"}, 1)

        self.assertIn("403", result)
        self.assertIn("[브라우저로 다시 열어 본 결과]", result)
        self.assertIn("당근 매물 목록", result)
        self.assertEqual(self.calls, [("browse", "https://www.daangn.com/kr/")])

    async def test_read_webpage_js_empty_falls_back_to_browser(self):
        async def fake_read(url, max_chars=None):
            return "본문 글자를 찾지 못했습니다. (주소: https://example.com/spa)"

        async def fake_browse(url, max_chars=None):
            return "[본문]\n화면 글자"

        bot.read_webpage = fake_read
        bot.browse_webpage = fake_browse

        result = await bot.run_tool("read_webpage", {"url": "https://example.com/spa"}, 1)

        self.assertIn("화면 글자", result)

    async def test_read_webpage_normal_page_is_not_reopened(self):
        async def fake_read(url, max_chars=None):
            return "[제목] 공지\n[주소] https://example.com\n[본문]\n정상 본문"

        async def fake_browse(url, max_chars=None):
            self.calls.append(("browse", url))
            return "안 불려야 함"

        bot.read_webpage = fake_read
        bot.browse_webpage = fake_browse

        result = await bot.run_tool("read_webpage", {"url": "https://example.com"}, 1)

        self.assertEqual(result, "[제목] 공지\n[주소] https://example.com\n[본문]\n정상 본문")
        self.assertEqual(self.calls, [])

    async def test_bot_browse_webpage_runs_browser_in_thread(self):
        page = FakePage(title="마트 전단", body="삼겹살 9,900원")
        old = web_browser._sync_playwright
        web_browser._sync_playwright = lambda: (lambda: FakePlaywright(FakeChromium(page)))
        try:
            text = await bot.browse_webpage("https://example.com/mart", 1000)
        finally:
            web_browser._sync_playwright = old
        self.assertIn("삼겹살 9,900원", text)

    async def test_bot_search_daangn_passes_region(self):
        page = FakePage(dialog_regions=DAANGN_REGIONS, cards=DAANGN_CARDS)
        old = web_browser._sync_playwright
        web_browser._sync_playwright = lambda: (lambda: FakePlaywright(FakeChromium(page)))
        try:
            text = await bot.search_daangn("갤럭시 S25", "김해시")
        finally:
            web_browser._sync_playwright = old
        self.assertIn("[당근 중고거래] '갤럭시 S25'", text)
        self.assertIn("경상남도 김해시 내외동", text)

    def test_page_needs_browser_markers(self):
        self.assertTrue(bot.page_needs_browser("페이지가 403 응답을 줬습니다."))
        self.assertTrue(bot.page_needs_browser("본문 글자를 찾지 못했습니다."))
        self.assertFalse(bot.page_needs_browser("[본문]\n정상"))
        self.assertFalse(bot.page_needs_browser("[본문]\n오류 코드 403 안내 페이지"))
        self.assertFalse(bot.page_needs_browser(""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
