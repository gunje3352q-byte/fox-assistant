#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""거짓 완료·거짓 오류 차단 단위 테스트.

확인하는 것
  1) 도구를 한 번도 부르지 않았을 때 "보내드렸어요" 같은 과거형 완료,
     "전송이 막혔어요 / 오류 고치고 있어요" 같은 가짜 도구 오류를 잡아내는지
  2) 그래서 '지금 즉시 실행하라'는 nudge(재요청)가 발동하는지
  3) nudge 뒤에도 도구를 안 부르면 거짓 문구 대신 솔직한 안내가 나가는지
  4) nudge 뒤 실제로 도구를 부르면 정상 완료되는지
  5) 진짜 도구를 쓴 뒤의 완료 보고는 막지 않는지

실행:  python -m pytest tests/test_honest_completion.py -q
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_honest.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402


# --- AI 응답을 정해 둔 순서대로 돌려주는 가짜 클라이언트 ----------------------


class _FakeFunction:
    def __init__(self, name: str, arguments: str) -> None:
        self.name = name
        self.arguments = arguments


class _FakeToolCall:
    def __init__(self, name: str, arguments: str, cid: str = "call_1") -> None:
        self.id = cid
        self.type = "function"
        self.function = _FakeFunction(name, arguments)


class _FakeMessage:
    def __init__(self, content=None, tool_calls=None) -> None:
        self.content = content
        self.tool_calls = tool_calls


class _FakeResponse:
    def __init__(self, message: _FakeMessage) -> None:
        self.choices = [types.SimpleNamespace(message=message, finish_reason="stop")]


class _FakeCompletions:
    def __init__(self, script: list) -> None:
        self.script = script
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.script[min(len(self.calls) - 1, len(self.script) - 1)]


class ScriptedClient:
    def __init__(self, script: list) -> None:
        self.completions = _FakeCompletions(script)
        self.chat = types.SimpleNamespace(completions=self.completions)


def text_reply(text: str) -> _FakeResponse:
    return _FakeResponse(_FakeMessage(content=text))


def tool_call_reply(name: str, args: dict, cid: str = "call_1") -> _FakeResponse:
    return _FakeResponse(
        _FakeMessage(
            content=None,
            tool_calls=[_FakeToolCall(name, json.dumps(args, ensure_ascii=False), cid)],
        )
    )


class FakeStore:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.memos: list[str] = []

    def add_message(self, chat_id: int, role: str, content: str) -> None:
        self.rows.append({"chat_id": chat_id, "role": role, "content": content})

    def history(self, chat_id: int, limit: int) -> list[dict]:
        return [r for r in self.rows if r["chat_id"] == chat_id][-limit:]

    def save_memo(self, chat_id: int, content: str) -> int:
        self.memos.append(content)
        return len(self.memos)


# --- 1. 문구 탐지 -----------------------------------------------------------


class DetectorTest(unittest.TestCase):
    def test_fake_done_without_tool_results(self):
        for text in (
            "방금 이미지 3장 보내드렸어요.",
            "블로그 글 발행해서 올렸습니다.",
            "이미지 3장 만들었어요.",
            "네이버에 올렸습니다.",
        ):
            self.assertTrue(bot.looks_like_promise_or_fake_work(text), text)

    def test_fake_error_without_tool_results(self):
        for text in (
            "도구 오류로 전송이 막혔어요.",
            "오류 고치고 있어요.",
            "업로드에 실패했어요. 다시 시도할게요.",
        ):
            self.assertTrue(bot.looks_like_promise_or_fake_work(text), text)

    def test_running_promise_is_caught_even_with_tool_results(self):
        text = "지금 텔레그램으로 쏘고 있습니다."
        self.assertTrue(bot.looks_like_promise_or_fake_work(text))
        self.assertTrue(bot.looks_like_promise_or_fake_work(text, has_tool_results=True))

    def test_past_claim_after_real_tool_call_is_not_flagged(self):
        text = "방금 이미지 3장 보내드렸어요."
        self.assertFalse(bot.looks_like_promise_or_fake_work(text, has_tool_results=True))

    def test_normal_answer_is_not_flagged(self):
        for text in (
            "오늘 김해는 흐리고 12도예요.",
            "가격은 29,900원이고 배송은 무료예요.",
            "",
        ):
            self.assertFalse(bot.looks_like_promise_or_fake_work(text), text)

    def test_confirmation_question_is_not_flagged(self):
        # 발행 전 "이대로 올릴까요?" 확인은 거짓 완료가 아닙니다.
        for text in (
            "이대로 올리겠습니다. 제목: 겨울 캠핑. 공개범위: 비공개. 올릴까요?",
            "그림을 다시 만들어 드릴까요?",
        ):
            self.assertFalse(bot.looks_like_promise_or_fake_work(text), text)

    def test_upload_phrase_alone_is_not_a_promise(self):
        self.assertFalse(bot.looks_like_promise_or_fake_work("네이버에 올리겠습니다."))

    def test_nudge_message_is_strengthened(self):
        self.assertIn("거짓으로 답하지 마세요", bot.TOOL_NUDGE_MESSAGE)
        self.assertIn("generate_image", bot.TOOL_NUDGE_MESSAGE)
        self.assertIn("솔직히 못 한다고", bot.TOOL_NUDGE_MESSAGE)


# --- 2~4. ask_ai 동작 -------------------------------------------------------


class AskAiHonestyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.old = {
            "AI_MODEL": bot.AI_MODEL,
            "AI_BASE_URL": bot.AI_BASE_URL,
            "RATE_LIMIT_RETRY_SECONDS": bot.RATE_LIMIT_RETRY_SECONDS,
            "get_client": bot.get_client,
            "STORE": bot.STORE,
        }
        # Gemini 우회를 타지 않게 해 한 번의 요청 = 한 번의 호출로 셉니다.
        bot.AI_MODEL = "gpt-test"
        bot.AI_BASE_URL = "https://api.openai.com/v1"
        bot.RATE_LIMIT_RETRY_SECONDS = 0.0
        self.store = FakeStore()
        bot.STORE = self.store

    def tearDown(self) -> None:
        bot.AI_MODEL = self.old["AI_MODEL"]
        bot.AI_BASE_URL = self.old["AI_BASE_URL"]
        bot.RATE_LIMIT_RETRY_SECONDS = self.old["RATE_LIMIT_RETRY_SECONDS"]
        bot.get_client = self.old["get_client"]
        bot.STORE = self.old["STORE"]

    def _use(self, client) -> None:
        bot.get_client = lambda: client

    # (a) 도구 결과가 없는데 거짓 완료 → nudge 발동
    async def test_a_fake_done_without_tools_triggers_nudge(self):
        lie = "방금 그림 3장 보내드렸어요."
        client = ScriptedClient([text_reply(lie), text_reply("무엇을 도와드릴까요?")])
        self._use(client)

        answer = await bot.ask_ai(9101, "여우 그림 그려 줘")

        self.assertEqual(answer, "무엇을 도와드릴까요?")
        self.assertEqual(len(client.completions.calls), 2, "nudge 뒤 한 번 더 물어야 합니다")
        retry_contents = [m.get("content") for m in client.completions.calls[1]["messages"]]
        self.assertTrue(
            any(isinstance(c, str) and bot.TOOL_NUDGE_MESSAGE in c for c in retry_contents),
            "두 번째 요청에 '지금 즉시 실행' 안내가 붙어야 합니다",
        )
        # 처음의 거짓 완료 문구는 대화 기록에 남기지 않습니다.
        history = " ".join(row["content"] for row in self.store.rows)
        self.assertNotIn("보내드렸", history)

    # (b) nudge 뒤에도 도구를 안 부르면 솔직한 안내로 바꾼다
    async def test_b_still_no_tools_returns_honest_message(self):
        first = "방금 그림 3장 보내드렸어요. 지금 텔레그램으로 쏘고 있습니다."
        second = "도구 오류로 전송이 막혔어요. 오류 고치고 있어요."
        client = ScriptedClient([text_reply(first), text_reply(second)])
        self._use(client)

        answer = await bot.ask_ai(9102, "여우 그림 그려 줘")

        self.assertEqual(answer, bot.HONEST_FALLBACK_MESSAGE)
        self.assertNotIn("보내드렸", answer)
        self.assertNotIn("막혔", answer)
        self.assertIn("도구를 실행하지 않고", answer)
        history = " ".join(row["content"] for row in self.store.rows)
        self.assertNotIn("보내드렸", history)
        self.assertNotIn("고치고 있어", history)

    # (c) nudge 뒤 실제로 도구를 부르면 정상 완료
    async def test_c_nudge_then_real_tool_call_finishes(self):
        client = ScriptedClient(
            [
                text_reply("바로 정리해서 보내드릴게요. 잠시만 기다려 주세요."),
                tool_call_reply("save_memo", {"content": "겨울 캠핑 준비물 아이디어"}),
                text_reply("메모에 적어 두었어요."),
            ]
        )
        self._use(client)

        answer = await bot.ask_ai(9103, "겨울 캠핑 준비물 정리해 줘")

        self.assertEqual(answer, "메모에 적어 두었어요.")
        self.assertEqual(len(client.completions.calls), 3)
        self.assertEqual(self.store.memos, ["겨울 캠핑 준비물 아이디어"])

    # 도구를 한 번도 안 부르고 계속 말만 바꿔도 거짓 문구는 끝까지 막힌다
    async def test_fake_done_on_last_round_is_replaced(self):
        lie = "이미지 3장 만들었어요."
        client = ScriptedClient([text_reply(lie), text_reply("그림 보냈어요.")])
        self._use(client)

        answer = await bot.ask_ai(9104, "여우 그림 그려 줘")
        self.assertEqual(answer, bot.HONEST_FALLBACK_MESSAGE)
        self.assertNotIn("보냈어요", answer)

    # 진짜 도구를 쓴 뒤의 완료 보고는 그대로 보낸다
    async def test_real_tool_then_claim_passes(self):
        client = ScriptedClient(
            [
                tool_call_reply("save_memo", {"content": "차 번호 12가3456"}),
                text_reply("메모에 저장했어요. 차 번호 12가3456."),
            ]
        )
        self._use(client)

        answer = await bot.ask_ai(9106, "내 차 번호 12가3456 기억해 둬")

        self.assertEqual(answer, "메모에 저장했어요. 차 번호 12가3456.")
        self.assertEqual(len(client.completions.calls), 2)

    # 평범한 답변은 nudge 없이 한 번에 끝난다 (한도 낭비 없음)
    async def test_normal_answer_needs_one_call(self):
        client = ScriptedClient([text_reply("오늘 김해는 흐리고 12도예요.")])
        self._use(client)

        answer = await bot.ask_ai(9105, "오늘 날씨 어때?")
        self.assertEqual(answer, "오늘 김해는 흐리고 12도예요.")
        self.assertEqual(len(client.completions.calls), 1)


if __name__ == "__main__":
    unittest.main()
