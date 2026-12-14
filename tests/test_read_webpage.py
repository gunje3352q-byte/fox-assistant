#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""read_webpage 도구 단위 테스트 (네트워크 없이 MockTransport 로 확인).

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_web.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

import bot  # noqa: E402

PAGE = """<!doctype html>
<html><head>
  <title>김해사랑상품권 &amp; 신청 안내</title>
  <meta charset="utf-8">
  <style>.hidden { display:none }</style>
  <script>var tracker = "이건 읽으면 안 됨";</script>
</head>
<body>
  <!-- 주석은 빼야 합니다 -->
  <h1>12월 발행 일정</h1>
  <p>신청은 <strong>12월 1일 오전 10시</strong>부터 시작합니다.</p>
  <div>할인율 10%, 1인당 30만원까지.</div>
  <ul><li>김해시 홈페이지</li><li>지역 농협 앱</li></ul>
  <noscript>자바스크립트를 켜 주세요</noscript>
</body></html>
"""


class HtmlToTextTest(unittest.TestCase):
    def test_title_and_body(self):
        title, body = bot.html_to_text(PAGE)
        self.assertEqual(title, "김해사랑상품권 & 신청 안내")
        self.assertIn("12월 발행 일정", body)
        self.assertIn("12월 1일 오전 10시부터 시작합니다", body)
        self.assertIn("1인당 30만원까지", body)
        self.assertIn("김해시 홈페이지", body)

    def test_scripts_styles_comments_removed(self):
        _, body = bot.html_to_text(PAGE)
        self.assertNotIn("tracker", body)
        self.assertNotIn("display:none", body)
        self.assertNotIn("자바스크립트를 켜", body)
        self.assertNotIn("주석은 빼야", body)

    def test_head_text_is_not_treated_as_body(self):
        title, body = bot.html_to_text(PAGE)
        self.assertEqual(title, "김해사랑상품권 & 신청 안내")
        self.assertNotIn("김해사랑상품권", body)  # 제목은 <head> 에만 있고 본문에는 없음
        self.assertTrue(body.startswith("12월 발행 일정"))

    def test_article_container_wins_over_menus(self):
        html = (
            "<html><head><title>기사</title></head><body>"
            "<nav>" + "메뉴 항목 " * 200 + "</nav>"
            "<article><h1>핫딜 소식</h1><p>이 램프는 12,900원이고 내일까지입니다.</p>"
            "<p>" + "본문 문장입니다. " * 40 + "</p></article>"
            "<footer>" + "회사 정보 " * 200 + "</footer>"
            "</body></html>"
        )
        _, body = bot.html_to_text(html)
        self.assertIn("12,900원이고 내일까지", body)
        self.assertNotIn("메뉴 항목", body)
        self.assertNotIn("회사 정보", body)

    def test_block_tags_become_lines(self):
        _, body = bot.html_to_text(PAGE)
        lines = body.splitlines()
        self.assertGreater(len(lines), 3)
        self.assertIn("12월 발행 일정", lines)
        self.assertIn("김해시 홈페이지", lines)


class ReadWebpageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.old = bot.WEB_TRANSPORT
        self.requests: list[httpx.Request] = []

    def tearDown(self):
        bot.WEB_TRANSPORT = self.old

    def use(self, status=200, body: bytes = PAGE.encode("utf-8"), headers=None):
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(status, headers=headers or {"content-type": "text/html"}, content=body)

        bot.WEB_TRANSPORT = httpx.MockTransport(handler)

    async def test_reads_page_body(self):
        self.use()
        text = await bot.read_webpage("https://example.com/gimhae")
        self.assertIn("[제목] 김해사랑상품권 & 신청 안내", text)
        self.assertIn("[주소] https://example.com/gimhae", text)
        self.assertIn("12월 1일 오전 10시", text)
        self.assertNotIn("tracker", text)
        self.assertEqual(self.requests[0].headers.get("User-Agent", "")[:8], "Mozilla/")

    async def test_short_page_has_no_truncation_note(self):
        self.use()
        text = await bot.read_webpage("https://example.com/gimhae")
        self.assertNotIn("자까지만 보여", text)

    async def test_long_page_is_truncated_to_6000(self):
        long_body = "<html><body>" + ("가나다라마 " * 3000) + "</body></html>"
        self.use(body=long_body.encode("utf-8"))
        text = await bot.read_webpage("https://example.com/long")
        body = text.split("[본문]\n", 1)[1].split("\n\n(본문", 1)[0]
        self.assertLessEqual(len(body), bot.WEB_PAGE_MAX_CHARS)
        self.assertIn("자까지만 보여 줍니다", text)

    async def test_max_chars_argument(self):
        self.use(body=("<p>" + "x" * 3000 + "</p>").encode("utf-8"))
        text = await bot.read_webpage("https://example.com/x", 800)
        body = text.split("[본문]\n", 1)[1].split("\n\n(본문", 1)[0]
        self.assertEqual(len(body), 800)

    async def test_max_chars_is_clamped(self):
        self.use(body=("<p>" + "y" * 300 + "</p>").encode("utf-8"))
        short = await bot.read_webpage("https://example.com/y", 1)
        self.assertIn("y" * 300, short.replace("\n", ""))  # 300자는 500자 하한에 그대로 들어옴

    async def test_url_without_scheme_gets_https(self):
        self.use()
        await bot.read_webpage("example.com/notice")
        self.assertEqual(str(self.requests[0].url), "https://example.com/notice")

    async def test_bad_url_is_refused(self):
        self.use()
        text = await bot.read_webpage("그냥 글자")
        self.assertIn("주소 형식이 올바르지 않습니다", text)
        self.assertEqual(self.requests, [])

    async def test_empty_url_is_refused(self):
        self.use()
        text = await bot.read_webpage("   ")
        self.assertIn("읽을 주소가 비어 있습니다", text)
        self.assertEqual(self.requests, [])

    async def test_local_urls_are_not_opened(self):
        self.use()
        for url in (
            "http://localhost:8000/admin",
            "http://127.0.0.1/",
            "http://192.168.0.10/router",
            "http://10.0.0.5/",
        ):
            text = await bot.read_webpage(url)
            self.assertIn("집 안(내부) 주소는 읽지 않습니다", text)
        self.assertEqual(self.requests, [])

    async def test_404_is_reported(self):
        self.use(status=404, body=b"not found")
        text = await bot.read_webpage("https://example.com/gone")
        self.assertIn("404", text)
        self.assertIn("다른 출처", text)

    async def test_pdf_is_refused(self):
        self.use(body=b"%PDF-1.4 ...", headers={"content-type": "application/pdf"})
        text = await bot.read_webpage("https://example.com/a.pdf")
        self.assertIn("글자가 아닌 파일", text)
        self.assertIn("application/pdf", text)

    async def test_json_is_shown_as_text(self):
        self.use(body=b'{"price": 12900, "name": "lamp"}', headers={"content-type": "application/json"})
        text = await bot.read_webpage("https://example.com/api.json")
        self.assertIn("[JSON]", text)
        self.assertIn('"price": 12900', text)

    async def test_plain_text(self):
        self.use(body="그냥 글".encode("utf-8"), headers={"content-type": "text/plain; charset=utf-8"})
        text = await bot.read_webpage("https://example.com/robots.txt")
        self.assertIn("그냥 글", text)

    async def test_euc_kr_page_is_decoded(self):
        html = (
            '<html><head><meta http-equiv="Content-Type" content="text/html; charset=euc-kr">'
            "<title>공지</title></head><body><p>김해시 지원금 신청 안내</p></body></html>"
        )
        self.use(body=html.encode("cp949"), headers={"content-type": "text/html"})
        text = await bot.read_webpage("https://example.com/old")
        self.assertIn("김해시 지원금 신청 안내", text)

    async def test_header_charset_euc_kr(self):
        self.use(
            body="<p>김해시 공고</p>".encode("cp949"),
            headers={"content-type": "text/html; charset=euc-kr"},
        )
        text = await bot.read_webpage("https://example.com/old2")
        self.assertIn("김해시 공고", text)

    async def test_huge_page_is_refused(self):
        self.use(body=b"<p>" + b"z" * (bot.WEB_PAGE_MAX_BYTES + 10) + b"</p>")
        text = await bot.read_webpage("https://example.com/huge")
        self.assertIn("너무 커서", text)

    async def test_network_error(self):
        def handler(request):
            raise httpx.ConnectTimeout("timeout", request=request)

        bot.WEB_TRANSPORT = httpx.MockTransport(handler)
        text = await bot.read_webpage("https://example.com/slow")
        self.assertIn("페이지를 열지 못했습니다", text)

    async def test_page_without_text(self):
        self.use(body=b"<html><body><div id='app'></div></body></html>")
        text = await bot.read_webpage("https://example.com/spa")
        self.assertIn("본문 글자를 찾지 못했습니다", text)


class ReadWebpageToolTest(unittest.TestCase):
    def test_tool_is_registered(self):
        spec = next(t for t in bot.TOOLS if t["function"]["name"] == "read_webpage")
        params = spec["function"]["parameters"]
        self.assertEqual(params["required"], ["url"])
        self.assertIn("본문", spec["function"]["description"])

    def test_guide_tells_ai_to_verify_body(self):
        prompt = bot.system_prompt()
        self.assertIn("read_webpage", prompt)
        self.assertIn("짐작하지 마세요", prompt)


class _FakeFunction:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _FakeToolCall:
    def __init__(self, name, arguments, cid="call_1"):
        self.id = cid
        self.type = "function"
        self.function = _FakeFunction(name, arguments)


class _FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _FakeResponse:
    def __init__(self, message):
        self.choices = [type("Choice", (), {"message": message})()]


class _FakeCompletions:
    def __init__(self, script):
        self.script = script
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.script[min(len(self.calls) - 1, len(self.script) - 1)]


class _FakeClient:
    def __init__(self, script):
        self.chat = type("Chat", (), {"completions": _FakeCompletions(script)})()


class AskAiToolResultTest(unittest.IsolatedAsyncioTestCase):
    """읽은 본문이 잘리지 않고 AI에게 전달되는지(4000자가 아니라 6000자까지)."""

    def setUp(self):
        self.old_transport = bot.WEB_TRANSPORT
        self.old_client = bot.get_client

    def tearDown(self):
        bot.WEB_TRANSPORT = self.old_transport
        bot.get_client = self.old_client

    async def test_long_page_reaches_ai_untruncated(self):
        body = "<article><p>" + ("가" * 3000) + "</p><p>" + ("나" * 3000) + "</p></article>"
        bot.WEB_TRANSPORT = httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"content-type": "text/html"}, content=body.encode("utf-8")
            )
        )
        tool_call = _FakeToolCall(
            "read_webpage", json.dumps({"url": "https://example.com/long", "max_chars": 6000})
        )
        fake = _FakeClient(
            [_FakeResponse(_FakeMessage(None, [tool_call])), _FakeResponse(_FakeMessage("다 읽었어요"))]
        )
        bot.get_client = lambda: fake

        answer = await bot.ask_ai(555, "이 페이지 읽어 줘")

        self.assertEqual(answer, "다 읽었어요")
        sent_messages = fake.chat.completions.calls[1]["messages"]
        tool_msg = next(m for m in sent_messages if m["role"] == "tool")
        self.assertGreater(len(tool_msg["content"]), 6000)
        self.assertIn("나" * 200, tool_msg["content"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
