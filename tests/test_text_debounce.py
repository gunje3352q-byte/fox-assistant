#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""연달아 온 글 묶음(디바운스) + 채팅별 잠금 단위 테스트.

확인하는 것
  1) 1.2초 안에 보낸 글 2~3개가 하나로 합쳐져 ask_ai 가 1번만 불리는지 (답장도 1번)
  2) 명령어(/...)는 디바운스 없이 바로 답하는지
  3) 앞선 ask_ai 가 답하는 중에 보낸 글은 대기했다가 순서대로(합쳐져서) 처리되는지

실행:  python -m pytest tests/test_text_debounce.py -q
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_debounce.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402


class FakeChat:
    def __init__(self, chat_id: int) -> None:
        self.id = chat_id


class FakeMessage:
    def __init__(self, chat_id: int, text: str) -> None:
        self.chat_id = chat_id
        self.text = text
        self.replies: list[str] = []

    async def reply_text(self, text: str) -> None:
        self.replies.append(text)


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, **kwargs) -> None:
        self.messages.append((chat_id, text))

    async def send_chat_action(self, chat_id, action) -> None:
        pass


class FakeUpdate:
    def __init__(self, chat_id: int, text: str, user_id: int = 77) -> None:
        self.effective_chat = FakeChat(chat_id)
        self.effective_user = types.SimpleNamespace(id=user_id, full_name="테스트")
        self.message = FakeMessage(chat_id, text)
        self.effective_message = self.message
        self._bot = FakeBot()

    def get_bot(self) -> FakeBot:
        return self._bot


def context(bot_instance: FakeBot) -> types.SimpleNamespace:
    return types.SimpleNamespace(bot=bot_instance)


class TextDebounceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.old = {
            "ask_ai": bot.ask_ai,
            "debounce": bot.TEXT_DEBOUNCE_SECONDS,
            "runtime_bot": bot.RUNTIME_BOT,
        }
        bot.TEXT_DEBOUNCE_SECONDS = 0.15
        bot.RUNTIME_BOT = None
        bot.TEXT_BUFFERS.clear()
        bot._CHAT_LOCKS.clear()
        bot._TEXT_FLUSHING.clear()

        self.calls: list[tuple[int, str]] = []

        async def fake_ask_ai(chat_id: int, text: str, image_b64: str | None = None,
                              remember: bool = True) -> str:
            self.calls.append((chat_id, text))
            return f"답:{text}"

        bot.ask_ai = fake_ask_ai
        self.updates: list[FakeUpdate] = []

    def tearDown(self) -> None:
        bot.ask_ai = self.old["ask_ai"]
        bot.TEXT_DEBOUNCE_SECONDS = self.old["debounce"]
        bot.RUNTIME_BOT = self.old["runtime_bot"]
        bot.TEXT_BUFFERS.clear()
        bot._CHAT_LOCKS.clear()
        bot._TEXT_FLUSHING.clear()

    def make(self, text: str, chat_id: int = 7001) -> FakeUpdate:
        update = FakeUpdate(chat_id, text)
        self.updates.append(update)
        return update

    def replies(self) -> list[tuple[int, str]]:
        return [m for u in self.updates for m in u._bot.messages]

    # --- 1. 글 3개 → ask_ai 1번, 답장 1번 --------------------------------
    async def test_three_quick_texts_are_merged_into_one_call(self):
        a = self.make("겨울 캠핑 쇼츠 만들어 줘")
        b = self.make("사진은 없어")
        c = self.make("카드로 4장으로 해 줘")

        for update in (a, b, c):
            await bot.on_text(update, context(update._bot))

        await asyncio.sleep(0.6)

        self.assertEqual(len(self.calls), 1, self.calls)
        self.assertEqual(self.calls[0][0], 7001)
        self.assertEqual(self.calls[0][1], "겨울 캠핑 쇼츠 만들어 줘\n사진은 없어\n카드로 4장으로 해 줘")
        self.assertEqual(len(self.replies()), 1, self.replies())
        self.assertIn("답:겨울 캠핑 쇼츠", self.replies()[0][1])

    # --- 1-2. 한 개만 보내면 예전처럼 바로 한 번 --------------------------
    async def test_single_text_is_answered_once(self):
        update = self.make("오늘 날씨 어때?", chat_id=7002)
        await bot.on_text(update, context(update._bot))
        await asyncio.sleep(0.4)

        self.assertEqual(self.calls, [(7002, "오늘 날씨 어때?")])
        self.assertEqual(len(self.replies()), 1)

    # --- 1-3. 디바운스보다 천천히 보내면 따로 답한다 ----------------------
    async def test_texts_beyond_window_are_answered_separately(self):
        first = self.make("첫 번째 질문", chat_id=7003)
        await bot.on_text(first, context(first._bot))
        await asyncio.sleep(0.4)          # 디바운스(0.15초)가 지난 뒤

        second = self.make("두 번째 질문", chat_id=7003)
        await bot.on_text(second, context(second._bot))
        await asyncio.sleep(0.4)

        self.assertEqual([text for _, text in self.calls], ["첫 번째 질문", "두 번째 질문"])
        self.assertEqual(len(self.replies()), 2)

    # --- 2. 명령어는 묶지 않고 바로 ---------------------------------------
    async def test_command_is_answered_immediately(self):
        update = self.make("/모르는명령", chat_id=7004)
        await bot.on_text(update, context(update._bot))
        await asyncio.sleep(0.3)

        self.assertEqual(self.calls, [])
        self.assertEqual(len(update.message.replies), 1)
        self.assertIn("/help", update.message.replies[0])
        self.assertEqual(bot.TEXT_BUFFERS, {})

    # --- 3. 답하는 중에 온 글은 순서대로, 합쳐져서 ------------------------
    async def test_texts_during_answer_wait_then_merge_in_order(self):
        gate = asyncio.Event()
        calls: list[str] = []

        async def slow_ask_ai(chat_id: int, text: str, image_b64: str | None = None,
                              remember: bool = True) -> str:
            calls.append(text)
            if len(calls) == 1:
                await gate.wait()         # 첫 답변을 일부러 붙잡아 둡니다
            return f"답:{text}"

        bot.ask_ai = slow_ask_ai

        first = self.make("첫 질문", chat_id=7005)
        await bot.on_text(first, context(first._bot))
        await asyncio.sleep(0.35)         # 첫 ask_ai 가 실행 중인 상태

        second = self.make("두 번째", chat_id=7005)
        third = self.make("세 번째", chat_id=7005)
        await bot.on_text(second, context(second._bot))
        await bot.on_text(third, context(third._bot))
        await asyncio.sleep(0.4)

        self.assertEqual(calls, ["첫 질문"], "첫 답변이 끝나기 전에는 다음 질문을 시작하지 않습니다")

        gate.set()
        await asyncio.sleep(0.6)

        self.assertEqual(calls, ["첫 질문", "두 번째\n세 번째"])
        self.assertEqual(len(self.replies()), 2, self.replies())


class ApplicationWiringTest(unittest.TestCase):
    def test_concurrent_updates_is_enabled(self):
        """앞선 AI 답변이 끝나기 전에도 새 메시지가 바로 접수되어야 합니다."""
        app = bot.build_application()
        self.assertGreater(app.concurrent_updates, 0)


if __name__ == "__main__":
    unittest.main()
