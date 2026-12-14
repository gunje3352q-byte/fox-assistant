#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""여우비서 기능 다이어트 검증 테스트.

확인하는 것
  1) TOOLS 에 정확히 13개 도구만 있고, 뺀 4개(create_short·upload_youtube_short·
     find_pc_files·browse_webpage)는 없는지
     (2026-12-05 알림 끄기 패치로 list_reminders·cancel_reminder 두 개가,
      2026-12-06 쿠팡 핫딜 패치로 search_coupang_hotdeals 하나가 늘었습니다)
  2) 시스템 프롬프트도 남긴 도구만 안내하고, 뺀 도구 이름은 언급하지 않는지
  3) 뺀 도구를 불러도 아무 일 없이 "알 수 없는 도구"로 끝나는지
  4) 쇼츠·유튜브 모듈을 더 이상 불러오지 않는지 (import 흔적 없음)
  5) 그대로 유지해야 하는 것들(디바운스·당근 지역 기본값·read_webpage 브라우저 재시도·
     네이버 블로그·persona)이 살아 있는지

실행:  python -m pytest tests/test_tool_diet.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_tool_diet.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402

KEPT_TOOLS = {
    "save_memo",
    "get_memos",
    "add_reminder",
    "list_reminders",
    "cancel_reminder",
    "web_search",
    "search_coupang_hotdeals",
    "read_webpage",
    "search_daangn",
    "generate_image",
    "publish_naver_blog",
    "read_persona",
    "update_persona",
}
REMOVED_TOOLS = {
    "create_short",
    "upload_youtube_short",
    "find_pc_files",
    "browse_webpage",
}


class ToolListTest(unittest.TestCase):
    def test_exactly_thirteen_tools(self):
        names = [tool["function"]["name"] for tool in bot.TOOLS]
        self.assertEqual(len(names), 13, names)
        self.assertEqual(len(set(names)), 13, "같은 도구가 두 번 들어 있으면 안 됩니다")
        self.assertEqual(set(names), KEPT_TOOLS)

    def test_removed_tools_are_gone(self):
        names = {tool["function"]["name"] for tool in bot.TOOLS}
        for name in REMOVED_TOOLS:
            self.assertNotIn(name, names, f"{name} 는 다이어트에서 빠져야 합니다")

    def test_every_tool_has_description_and_schema(self):
        for tool in bot.TOOLS:
            fn = tool["function"]
            self.assertTrue(fn.get("description"), fn["name"])
            params = fn.get("parameters")
            self.assertIsInstance(params, dict, fn["name"])
            self.assertEqual(params.get("type"), "object", fn["name"])
            self.assertIn("properties", params, fn["name"])


class SystemPromptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.prompt = bot.system_prompt()

    def test_prompt_only_mentions_kept_tools(self):
        for name in KEPT_TOOLS:
            self.assertIn(name, self.prompt, f"남긴 도구 {name} 안내가 빠졌습니다")
        for name in REMOVED_TOOLS:
            self.assertNotIn(name, self.prompt, f"뺀 도구 {name} 가 아직 프롬프트에 있습니다")

    def test_prompt_says_shorts_are_not_this_assistant(self):
        self.assertIn("쇼츠", self.prompt)
        self.assertIn("피클", self.prompt)
        self.assertNotIn("쇼츠 만들어 줘", self.prompt)

    def test_prompt_keeps_important_rules(self):
        self.assertIn("add_reminder", self.prompt)
        self.assertIn("task_prompt", self.prompt)
        self.assertIn("[타지역/택배]", self.prompt)
        self.assertIn("잘못된 정보는 절대 올리지 마세요", self.prompt)
        self.assertIn("공식 안내", self.prompt)

    def test_prompt_is_shorter_than_before(self):
        # 기능 다이어트 전 TOOL_GUIDE 는 8,918자였습니다(4개 도구 안내 포함).
        self.assertLess(len(bot.TOOL_GUIDE), 7000, len(bot.TOOL_GUIDE))
        self.assertLess(len(self.prompt), 9500, len(self.prompt))


class ModuleTest(unittest.TestCase):
    def test_shorts_and_youtube_modules_are_not_referenced(self):
        source = Path(bot.__file__).read_text(encoding="utf-8")
        for token in (
            "shorts_maker",
            "youtube_uploader",
            "_shorts_module",
            "_youtube_module",
            "tool_create_short",
            "tool_upload_youtube_short",
            "tool_find_pc_files",
        ):
            self.assertNotIn(token, source, token)

    def test_no_removed_tool_functions_exist(self):
        for name in (
            "tool_create_short",
            "tool_upload_youtube_short",
            "tool_find_pc_files",
            "short_requested",
            "short_result_made",
            "claims_short_done",
            "resolve_short_media",
            "prepare_short_media_set",
        ):
            self.assertFalse(hasattr(bot, name), name)


class DispatchTest(unittest.IsolatedAsyncioTestCase):
    async def test_removed_tools_are_unknown(self):
        for name in REMOVED_TOOLS:
            result = await bot.run_tool(name, {"url": "https://example.com", "topic": "테스트"}, 1)
            self.assertIn("알 수 없는 도구", result, name)

    async def test_kept_tool_still_works(self):
        result = await bot.run_tool("save_memo", {"content": "다이어트 테스트 메모"}, 1)
        self.assertIn("메모를 저장했습니다", result)


class KeptBehaviorTest(unittest.TestCase):
    def test_text_debounce_is_1_2_seconds(self):
        self.assertAlmostEqual(bot.TEXT_DEBOUNCE_SECONDS, 1.2, places=3)

    def test_daangn_default_region_is_gimhae(self):
        self.assertEqual(bot.DAANGN_DEFAULT_REGION, "김해시")

    def test_read_webpage_browser_fallback_is_kept(self):
        self.assertTrue(hasattr(bot, "browse_webpage"))
        self.assertTrue(bot.page_needs_browser("페이지가 403 응답을 줬습니다"))
        self.assertTrue(bot.page_needs_browser("본문 글자를 찾지 못했습니다"))
        self.assertFalse(bot.page_needs_browser("[본문]\n정상 본문"))

    def test_naver_blog_and_persona_are_kept(self):
        self.assertTrue(hasattr(bot, "tool_publish_naver_blog"))
        self.assertTrue(hasattr(bot, "tool_read_persona"))
        self.assertTrue(hasattr(bot, "tool_update_persona"))

    def test_help_no_longer_promises_shorts(self):
        # /start·/help 안내문에 쇼츠 제작 예시가 남아 있으면 모델보다 먼저 사용자를 헷갈리게 합니다.
        source = Path(bot.__file__).read_text(encoding="utf-8")
        self.assertNotIn("쇼츠 만들어 줘 →", source)
        self.assertNotIn("유튜브에 올려 줘 →", source)


if __name__ == "__main__":
    unittest.main()
