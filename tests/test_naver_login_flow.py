#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""네이버 로그인 창(/naver_login)이 차단당하지 않도록 고친 부분 테스트.

확인하는 것
  1) 브라우저를 열 때 Playwright 의 '자동화 중' 플래그(--enable-automation)를 빼는지
  2) 페이지마다 navigator.webdriver 를 지우는 스크립트를 심는지(없는 모킹 객체에서도 안 죽는지)
  3) 로그인 화면으로 곧바로 가지 않고 www.naver.com 을 먼저 거쳐 referer 를 붙이는지
  4) "네트워크 환경이 불안정합니다" 화면이 뜨면 홈으로 되돌리고 직접 로그인하라고 안내하는지
  5) ignore_default_args 를 모르는 가짜 브라우저에서도 예전처럼 열리는지

실행:  python -m pytest tests/test_naver_login_flow.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_naver_login.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import naver_blog  # noqa: E402


class FakePage:
    def __init__(self, url="", texts=None, cookies_ok=False, closed=False):
        self.url = url
        self.texts = list(texts or [])
        self.cookies_ok = cookies_ok
        self.closed = closed
        self.calls: list[tuple] = []

    # 이동 ---------------------------------------------------------------
    def goto(self, url, wait_until=None, timeout=None, referer=None):
        self.calls.append(("goto", url, referer))
        self.url = url
        return None

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    def inner_text(self, selector):
        self.calls.append(("inner_text", selector))
        return self.texts.pop(0) if self.texts else ""

    def is_closed(self):
        return self.closed

    def query_selector(self, selector):
        return None

    def query_selector_all(self, selector):
        return []


class FakeContext:
    def __init__(self, page: FakePage, with_init_script: bool = True):
        self.page = page
        self.init_scripts: list[str] = []
        self.saved_state = ""
        self.options: dict = {}
        if with_init_script:
            self.add_init_script = self._add_init_script
        # with_init_script=False 면 add_init_script 가 아예 없는 예전/가짜 객체 흉내

    def _add_init_script(self, script=None, path=None):
        self.init_scripts.append(script or "")

    def set_default_timeout(self, ms):
        pass

    def new_page(self):
        return self.page

    def cookies(self):
        if self.page.cookies_ok:
            return [{"name": "NID_AUT"}, {"name": "NID_SES"}]
        return []

    def storage_state(self, path):
        self.saved_state = str(path)
        Path(path).write_text('{"cookies": []}', encoding="utf-8")


class FakeBrowser:
    def __init__(self, context: FakeContext):
        self.context = context
        self.closed = False

    def new_context(self, **kwargs):
        self.context.options = kwargs
        return self.context

    def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, browser: FakeBrowser):
        self.browser = browser
        self.launches: list[dict] = []

    def launch(self, **kwargs):
        self.launches.append(kwargs)
        return self.browser


class FakePlaywright:
    def __init__(self, chromium: FakeChromium):
        self.chromium = chromium

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class LoginFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        self.old = (naver_blog.AUTH_PATH, naver_blog.META_PATH, naver_blog._import_playwright)
        naver_blog.AUTH_PATH = self.root / "naver_auth.json"
        naver_blog.META_PATH = self.root / "naver_blog.json"
        self.addCleanup(self._restore)

        self.statuses: list[str] = []

    def _restore(self):
        naver_blog.AUTH_PATH, naver_blog.META_PATH, naver_blog._import_playwright = self.old
        self.tmp.cleanup()

    def install(self, page: FakePage, with_init_script: bool = True) -> tuple[FakeChromium, FakeContext]:
        context = FakeContext(page, with_init_script=with_init_script)
        chromium = FakeChromium(FakeBrowser(context))
        naver_blog._import_playwright = lambda: (lambda: FakePlaywright(chromium))
        return chromium, context

    def status(self, text):
        self.statuses.append(str(text))

    # ------------------------------------------------------------------
    def test_login_page_reached_through_home_and_automation_hidden(self):
        page = FakePage(url="https://blog.naver.com/example_blog_id", cookies_ok=True)
        chromium, context = self.install(page)

        result = naver_blog.authorize(timeout=30, on_status=self.status)

        self.assertIn("네이버 로그인을 저장했어요", result)
        # 1) 자동화 플래그 제거
        self.assertEqual(chromium.launches[0]["ignore_default_args"], ["--enable-automation"])
        # 2) webdriver 흔적 제거 스크립트
        self.assertTrue(any("webdriver" in s for s in context.init_scripts))
        # 3) 홈 → 로그인(홈을 referer 로)
        gotos = [c for c in page.calls if c[0] == "goto"]
        self.assertEqual(gotos[0][1], "https://www.naver.com/")
        self.assertIsNone(gotos[0][2])
        self.assertEqual(gotos[1][1], naver_blog.LOGIN_URL)
        self.assertEqual(gotos[1][2], "https://www.naver.com/")
        # 한 번도 ?mode=qrcode 로 곧바로 들어가지 않는다
        self.assertFalse(any(c[1] == naver_blog.LOGIN_QR_URL for c in gotos))
        # 로그인 상태가 파일로 저장됨
        self.assertTrue(naver_blog.AUTH_PATH.exists())

    def test_block_page_sends_user_back_home_with_guide(self):
        page = FakePage(
            url=naver_blog.LOGIN_URL,
            texts=["접속하신 네트워크 환경이 불안정합니다. 다른 네트워크를 이용하시거나 잠시 후 다시 시도하세요."],
            closed=True,
        )
        chromium, _ = self.install(page)

        with self.assertRaises(naver_blog.NaverBlogError) as caught:
            naver_blog.authorize(timeout=30, on_status=self.status)

        self.assertTrue(any("NAVER 로그인" in s for s in self.statuses))
        self.assertIn("자동 접속을 막고", str(caught.exception))
        # 막힌 화면에 그대로 두지 않고 홈으로 되돌린다
        self.assertEqual(page.calls[-1][1], "https://www.naver.com/")

    def test_context_without_add_init_script_still_works(self):
        browser = FakeBrowser(FakeContext(FakePage(), with_init_script=False))

        context = naver_blog._new_context(browser, use_auth=False)

        self.assertIs(context, browser.context)
        self.assertEqual(context.options.get("locale"), "ko-KR")

    def test_launch_falls_back_when_option_not_supported(self):
        class OldChromium:
            def __init__(self):
                self.calls: list[dict] = []

            def launch(self, **kwargs):
                self.calls.append(kwargs)
                if "ignore_default_args" in kwargs:
                    raise TypeError(
                        "launch() got an unexpected keyword argument 'ignore_default_args'"
                    )
                return "browser"

        chromium = OldChromium()
        self.assertEqual(naver_blog._launch(chromium, headless=False), "browser")
        self.assertEqual(len(chromium.calls), 2)
        self.assertIn("ignore_default_args", chromium.calls[0])
        self.assertNotIn("ignore_default_args", chromium.calls[1])

    def test_calls_without_ignore_default_args_are_not_retried(self):
        class Broken:
            def launch(self, **kwargs):
                raise TypeError("something else broke")

        with self.assertRaises(TypeError):
            naver_blog._launch(Broken(), headless=False)


if __name__ == "__main__":
    unittest.main()
