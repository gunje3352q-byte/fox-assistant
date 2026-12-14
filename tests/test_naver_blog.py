#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""네이버 블로그 자동 발행(naver_blog.py + publish_naver_blog 도구) 테스트.

확인하는 것
  1) 제목·본문·태그·문단 정리(마크다운 기호 제거, 해시태그는 유지)
  2) 로그인이 없을 때 /naver_login 안내를 돌려주는지
  3) 발행 흐름: 제목 → 사진 → 본문 → 발행 / 임시저장 흐름이 순서대로 도는지(가짜 에디터)
  4) 로그인이 풀렸을 때(에디터가 NaverLoginRequired) 안내가 오는지
  5) AI 도구 등록과 인자 검증, 사용자 확인(confirmed) 없이는 전체공개 발행을 막는지

실행:  python -m unittest discover -s tests -v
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
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_naver.db")
os.environ.pop("NAVER_BLOG_ID", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
import naver_blog  # noqa: E402


# ---------------------------------------------------------------------------
# 가짜 에디터 (실제 브라우저 없이 흐름만 확인)
# ---------------------------------------------------------------------------


class FakeEditor(naver_blog.BlogEditor):
    def __init__(self, *args, **kwargs):
        self.calls: list[tuple] = []
        self.warnings: list[str] = []
        self.saved_tags = 0
        self.saved_images = 0
        self.fail_with: Exception | None = None
        self.url = "https://blog.naver.com/example_blog_id/224499999999"
        self.opened_blog = ""

    def __enter__(self):
        self.calls.append(("enter",))
        return self

    def __exit__(self, *exc_info):
        self.calls.append(("exit",))
        return False

    def _maybe_fail(self):
        if self.fail_with:
            raise self.fail_with

    def open(self, blog_id: str = "") -> None:
        self.opened_blog = blog_id
        self.calls.append(("open", blog_id))
        self._maybe_fail()

    def fill_title(self, title: str) -> None:
        self.calls.append(("title", title))

    def add_images(self, paths) -> int:
        self.calls.append(("images", [Path(p).name for p in paths]))
        self.saved_images = len(paths)
        return len(paths)

    def fill_body(self, paragraphs) -> None:
        self.calls.append(("body", list(paragraphs)))

    def set_category(self, name: str) -> str:
        self.calls.append(("category", name))
        return name

    def add_tags(self, tags) -> int:
        self.calls.append(("tags", list(tags)))
        return len(tags)

    def publish(self, is_public: bool = True) -> str:
        self.calls.append(("publish", is_public))
        self._maybe_fail()
        return self.url

    def save_draft(self) -> str:
        self.calls.append(("save_draft",))
        self._maybe_fail()
        return ""

    def post_url(self) -> str:
        return self.url


class PublishTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.auth = self.root / "naver_auth.json"
        self.auth.write_text('{"cookies": [{"name": "NID_AUT"}], "origins": []}', encoding="utf-8")
        self.meta = self.root / "naver_blog.json"

        self.old = (
            naver_blog.AUTH_PATH,
            naver_blog.META_PATH,
            naver_blog.DEBUG_DIR,
            naver_blog._make_editor,
            naver_blog._rss_latest_url,
        )
        naver_blog.AUTH_PATH = self.auth
        naver_blog.META_PATH = self.meta
        naver_blog.DEBUG_DIR = self.root / "debug"
        naver_blog._rss_latest_url = lambda blog: "https://blog.naver.com/%s/224411112222" % blog

        self.editor = FakeEditor()
        naver_blog._make_editor = lambda **kwargs: self.editor

        self.image = self.root / "fox.jpg"
        self.image.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 2000)

    def tearDown(self):
        (
            naver_blog.AUTH_PATH,
            naver_blog.META_PATH,
            naver_blog.DEBUG_DIR,
            naver_blog._make_editor,
            naver_blog._rss_latest_url,
        ) = self.old
        self.tmp.cleanup()

    def published(self, **kwargs):
        return naver_blog.publish_naver_blog(
            kwargs.pop("title", "김해 겨울 나들이 4곳 | 가야테마파크부터 국립김해박물관까지"),
            kwargs.pop("body", "## 김해 겨울 나들이\n\n- 가야테마파크\n- 국립김해박물관\n\n#김해 #나들이"),
            **kwargs,
        )


# ---------------------------------------------------------------------------
# 1. 글 다듬기
# ---------------------------------------------------------------------------


class CleanTextTest(unittest.TestCase):
    def test_title_is_cleaned(self):
        self.assertEqual(naver_blog.clean_title("  ** 겨울  나들이 **  "), "겨울 나들이")
        self.assertLessEqual(len(naver_blog.clean_title("가" * 300)), 150)

    def test_tags_are_deduped_and_stripped(self):
        self.assertEqual(
            naver_blog.clean_tags("김해, 부산 #나들이 나들이"),
            ["김해", "부산", "나들이"],
        )
        self.assertEqual(naver_blog.clean_tags(["#캠핑", " 캠핑 ", ""]), ["캠핑"])
        self.assertEqual(len(naver_blog.clean_tags([f"태그{i}" for i in range(50)])), 30)

    def test_paragraphs_drop_markdown_but_keep_hashtags(self):
        paragraphs = naver_blog.split_paragraphs(
            "## 소제목\n\n- 항목1\n- 항목2\n\n[링크](https://example.com) 설명\n\n#김해 #나들이"
        )
        self.assertEqual(
            paragraphs,
            ["소제목", "", "· 항목1", "· 항목2", "", "링크 설명", "", "#김해 #나들이"],
        )

    def test_paragraphs_drop_trailing_blank(self):
        self.assertEqual(naver_blog.split_paragraphs("본문\n\n\n"), ["본문"])

    def test_missing_images_are_reported(self):
        found, missing = naver_blog.resolve_image_paths(["없는사진.jpg"])
        self.assertEqual(found, [])
        self.assertEqual(missing, ["없는사진.jpg"])


# ---------------------------------------------------------------------------
# 2. 발행 흐름
# ---------------------------------------------------------------------------


class PublishFlowTest(PublishTestBase):
    def test_login_required_without_auth_file(self):
        naver_blog.AUTH_PATH = self.root / "없는파일.json"
        result = self.published()
        self.assertFalse(result["ok"])
        self.assertIn("/naver_login", result["message"])
        self.assertEqual(self.editor.calls, [])

    def test_public_publish_flow(self):
        result = self.published(
            image_paths=[str(self.image)],
            tags=["김해", "나들이"],
            category="여우네 줍줍 핫딜",
            is_public=True,
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["mode"], "publish")
        self.assertEqual(result["url"], "https://blog.naver.com/example_blog_id/224499999999")
        self.assertEqual(result["images"], 1)
        self.assertEqual(result["category"], "여우네 줍줍 핫딜")

        steps = [call[0] for call in self.editor.calls if call[0] not in ("enter", "exit")]
        self.assertEqual(steps, ["open", "title", "images", "body", "category", "publish"])
        self.assertEqual(self.editor.calls[3], ("images", ["fox.jpg"]))
        self.assertEqual(self.editor.calls[2], ("title", "김해 겨울 나들이 4곳 | 가야테마파크부터 국립김해박물관까지"))
        body = dict(call for call in self.editor.calls if call[0] == "body")["body"]
        self.assertEqual(body[0], "김해 겨울 나들이")
        self.assertIn("· 가야테마파크", body)
        self.assertIn("#김해 #나들이", body)

    def test_draft_flow_does_not_publish(self):
        result = self.published(is_public=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["mode"], "draft")
        steps = [call[0] for call in self.editor.calls]
        self.assertIn("save_draft", steps)
        self.assertNotIn("publish", steps)
        self.assertIn("임시저장", naver_blog.publish_result_text(result))

    def test_login_expired_inside_editor(self):
        self.editor.fail_with = naver_blog.NaverLoginRequired(naver_blog.LOGIN_REQUIRED_MESSAGE)
        result = self.published()
        self.assertFalse(result["ok"])
        self.assertIn("/naver_login", result["message"])

    def test_title_and_body_are_required(self):
        self.assertFalse(self.published(title="  ")["ok"])
        self.assertFalse(self.published(body="\n\n")["ok"])
        self.assertEqual([c for c in self.editor.calls if c[0] == "open"], [])

    def test_missing_image_only_warns(self):
        result = self.published(image_paths=[str(self.root / "없음.jpg")])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["images"], 0)
        self.assertTrue(any("없음.jpg" in w for w in result["warnings"]))
        self.assertNotIn("images", [call[0] for call in self.editor.calls])

    def test_failure_screenshot_is_returned(self):
        shot = self.root / "debug" / "fail.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
        self.editor.fail_with = naver_blog.NaverBlogError(
            "발행 버튼을 찾지 못했어요.\n(화면 사진: %s)" % shot
        )
        result = self.published()
        self.assertFalse(result["ok"])
        self.assertEqual(result["screenshot"], str(shot))
        self.assertIn("화면", naver_blog.publish_result_text(result))

    def test_last_post_is_remembered(self):
        self.published()
        import json

        meta = json.loads(self.meta.read_text(encoding="utf-8"))
        self.assertEqual(meta["last_post"]["url"], "https://blog.naver.com/example_blog_id/224499999999")
        self.assertEqual(meta["last_post"]["mode"], "publish")

    def test_rss_fallback_when_url_missing(self):
        self.editor.url = ""
        self.editor.post_url = lambda: ""
        result = naver_blog.publish_naver_blog("제목", "본문", blog_id_override="example_blog_id")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["url"], "https://blog.naver.com/example_blog_id/224411112222")

    def test_status_text_before_login(self):
        naver_blog.AUTH_PATH = self.root / "없는파일.json"
        text = naver_blog.status_text()
        self.assertIn("/naver_login", text)


# ---------------------------------------------------------------------------
# 3. 봇 도구 등록·인자 검증
# ---------------------------------------------------------------------------


class ToolRegistrationTest(unittest.TestCase):
    def tool(self):
        for item in bot.TOOLS:
            if item["function"]["name"] == "publish_naver_blog":
                return item["function"]
        return None

    def test_tool_is_registered(self):
        function = self.tool()
        self.assertIsNotNone(function, "publish_naver_blog 도구가 TOOLS 에 없습니다")
        params = function["parameters"]
        for name in ("title", "body", "category", "tags", "image_paths", "is_public", "confirmed"):
            self.assertIn(name, params["properties"], name)
        self.assertEqual(set(params["required"]), {"title", "body"})

    def test_tool_guide_has_safety_rules(self):
        guide = bot.TOOL_GUIDE
        self.assertIn("publish_naver_blog", guide)
        self.assertIn("/naver_login", guide)
        self.assertIn("confirmed", guide)
        self.assertIn("임시저장", guide)
        self.assertIn("잘못된 정보", guide)

    def test_commands_are_registered(self):
        self.assertTrue(hasattr(bot, "cmd_naver_login"))
        self.assertTrue(hasattr(bot, "cmd_naver_status"))
        source = Path(bot.__file__).read_text(encoding="utf-8")
        self.assertIn('CommandHandler("naver_login", cmd_naver_login)', source)
        self.assertIn("/naver_login", source)


class StubNaver:
    """봇 도구 테스트용 가짜 네이버 모듈."""

    def __init__(self, authed: bool = True, result: dict | None = None):
        self.authed = authed
        self.calls: list[dict] = []
        self._result = result or {
            "ok": True,
            "mode": "publish",
            "url": "https://blog.naver.com/example_blog_id/224499999999",
            "title": "제목",
            "images": 1,
            "warnings": [],
        }

    def has_auth(self) -> bool:
        return self.authed

    def publish_naver_blog(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        return self._result

    def publish_result_text(self, result: dict) -> str:
        if not result.get("ok"):
            return "❌ " + str(result.get("message"))
        mode = "임시저장" if result.get("mode") == "draft" else "발행"
        return f"{mode} 결과: {result.get('url') or '(주소 없음)'}"


class BotToolTest(unittest.IsolatedAsyncioTestCase):
    async def run_tool(self, args: dict, stub: StubNaver) -> str:
        with mock.patch.object(bot, "_naver_module", return_value=stub):
            return await bot.tool_publish_naver_blog(123, args)

    async def test_public_publish_needs_confirmation(self):
        stub = StubNaver()
        text = await self.run_tool({"title": "제목", "body": "본문", "is_public": True}, stub)
        self.assertIn("확인", text)
        self.assertEqual(stub.calls, [])

    async def test_public_publish_after_confirmation(self):
        stub = StubNaver()
        text = await self.run_tool(
            {"title": "제목", "body": "본문", "is_public": True, "confirmed": True},
            stub,
        )
        self.assertIn("발행 결과", text)
        self.assertEqual(len(stub.calls), 1)
        self.assertTrue(stub.calls[0]["kwargs"]["is_public"])
        self.assertEqual(stub.calls[0]["args"][0], "제목")

    async def test_draft_needs_no_confirmation(self):
        stub = StubNaver(result={"ok": True, "mode": "draft", "url": "", "title": "제목"})
        text = await self.run_tool({"title": "제목", "body": "본문", "is_public": False}, stub)
        self.assertIn("임시저장", text)
        self.assertEqual(len(stub.calls), 1)
        self.assertFalse(stub.calls[0]["kwargs"]["is_public"])

    async def test_is_public_defaults_to_true(self):
        stub = StubNaver()
        text = await self.run_tool({"title": "제목", "body": "본문"}, stub)
        self.assertIn("확인", text)  # 확인 없이 부르면 거절
        self.assertEqual(stub.calls, [])

    async def test_login_guidance_when_not_connected(self):
        stub = StubNaver(authed=False)
        text = await self.run_tool(
            {"title": "제목", "body": "본문", "is_public": False},
            stub,
        )
        self.assertIn("/naver_login", text)
        self.assertEqual(stub.calls, [])

    async def test_empty_title_or_body(self):
        stub = StubNaver()
        self.assertIn("제목", await self.run_tool({"title": "", "body": "본문"}, stub))
        self.assertIn("본문", await self.run_tool({"title": "제목", "body": "  "}, stub))
        self.assertEqual(stub.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
