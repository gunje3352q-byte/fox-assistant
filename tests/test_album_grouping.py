#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""앨범(사진·영상 여러 장 한꺼번에) 묶음 처리 단위 테스트.

확인하는 것
  1) 사진 7장을 한꺼번에 보내면 AI 호출이 1번만 일어나고 7개 경로가 모두 전달되는지
  2) 답장도 1번만 가는지 (장마다 따로 답하지 않는지)
  3) 묶음이 섞이지 않는지
  4) 사진 한 장만 보낼 때는 바로 답하는지
  5) 영상 여러 개도 한 번에 묶이는지
  6) 봇을 다시 켜(메모리 기억이 비어도) recent_media.json 에서 최근 묶음을 되살리는지
  7) AI 가 도구를 안 부르고 "기다려 주세요"만 하면, 한 번 더 물어 도구를 실제로 부르게 하는지

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_album.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402

COLORS = [
    (240, 20, 20),
    (20, 220, 20),
    (20, 20, 230),
    (240, 230, 20),
    (20, 220, 230),
    (230, 20, 230),
    (130, 80, 30),
    (250, 250, 250),
    (30, 30, 30),
]


def make_jpeg(color, size: int = 240) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, "JPEG", quality=95)
    return buf.getvalue()


class FakeFile:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def download_as_bytearray(self) -> bytearray:
        return bytearray(self._data)


class FakePhoto:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def get_file(self) -> FakeFile:
        return FakeFile(self._data)


class FakeVideo(FakePhoto):
    file_name = "clip.mp4"
    duration = 5
    file_size = 2048


class FakeMessage:
    def __init__(self, chat_id, photos=(), caption="", media_group_id=None, video=None) -> None:
        self.chat_id = chat_id
        self.caption = caption
        self.media_group_id = media_group_id
        self.photo = list(photos) or None
        self.video = video
        self.video_note = None
        self.document = None


class FakeChat:
    def __init__(self, chat_id: int) -> None:
        self.id = chat_id


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []
        self.actions: list[tuple[int, object]] = []

    async def send_message(self, chat_id, text) -> None:
        self.messages.append((chat_id, text))

    async def send_chat_action(self, chat_id, action) -> None:
        self.actions.append((chat_id, action))


class FakeUpdate:
    def __init__(self, chat_id: int, user_id: int, message) -> None:
        self.effective_chat = FakeChat(chat_id)
        self.effective_user = types.SimpleNamespace(id=user_id, full_name="테스트")
        self.effective_message = message
        self.message = message
        self._bot = FakeBot()

    def get_bot(self) -> FakeBot:
        return self._bot


# --- AI 응답을 미리 정해 둔 순서대로 돌려주는 가짜 OpenAI 클라이언트 ---------


class _ScriptedFunction:
    def __init__(self, name: str, arguments: str) -> None:
        self.name = name
        self.arguments = arguments


class _ScriptedToolCall:
    def __init__(self, name: str, arguments: str, cid: str = "call_1") -> None:
        self.id = cid
        self.type = "function"
        self.function = _ScriptedFunction(name, arguments)


class _ScriptedMessage:
    def __init__(self, content=None, tool_calls=None) -> None:
        self.content = content
        self.tool_calls = tool_calls


class _ScriptedResponse:
    def __init__(self, message: _ScriptedMessage) -> None:
        self.choices = [types.SimpleNamespace(message=message, finish_reason="stop")]


class _ScriptedCompletions:
    def __init__(self, script: list) -> None:
        self.script = script
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.script[min(len(self.calls) - 1, len(self.script) - 1)]


class ScriptedClient:
    def __init__(self, script: list) -> None:
        self.completions = _ScriptedCompletions(script)
        self.chat = types.SimpleNamespace(completions=self.completions)


def text_reply(text: str) -> _ScriptedResponse:
    return _ScriptedResponse(_ScriptedMessage(content=text))


def tool_call_reply(name: str, args: dict, cid: str = "call_1") -> _ScriptedResponse:
    return _ScriptedResponse(
        _ScriptedMessage(
            content=None,
            tool_calls=[_ScriptedToolCall(name, json.dumps(args, ensure_ascii=False), cid)],
        )
    )


class AlbumGroupingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {
            "MEDIA_DIR": bot.MEDIA_DIR,
            "DEBOUNCE": bot.ALBUM_DEBOUNCE_SECONDS,
            "RECENT_MEDIA_PATH": bot.RECENT_MEDIA_PATH,
            "get_client": bot.get_client,
            "ask_ai": bot.ask_ai,
            "RUNTIME_BOT": bot.RUNTIME_BOT,
        }
        bot.MEDIA_DIR = Path(self.tmp.name) / "media"
        bot.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        bot.ALBUM_DEBOUNCE_SECONDS = 0.1
        bot.RECENT_MEDIA_PATH = Path(self.tmp.name) / "data" / "recent_media.json"
        bot.RUNTIME_BOT = None
        bot.ALBUM_BUFFERS.clear()
        bot._RECENT_MEDIA.clear()

        self.asked: list[dict] = []

        async def fake_ask_ai(chat_id: int, text: str, image_b64: str | None = None,
                             remember: bool = True) -> str:
            self.asked.append({"chat_id": chat_id, "text": text, "image_b64": image_b64})
            return "확인했어요"

        bot.ask_ai = fake_ask_ai

    async def asyncTearDown(self) -> None:
        current = asyncio.current_task()
        for task in asyncio.all_tasks():
            if task is not current:
                task.cancel()
        await asyncio.sleep(0)

    def tearDown(self) -> None:
        bot.MEDIA_DIR = self.old["MEDIA_DIR"]
        bot.ALBUM_DEBOUNCE_SECONDS = self.old["DEBOUNCE"]
        bot.RECENT_MEDIA_PATH = self.old["RECENT_MEDIA_PATH"]
        bot.get_client = self.old["get_client"]
        bot.ask_ai = self.old["ask_ai"]
        bot.RUNTIME_BOT = self.old["RUNTIME_BOT"]
        bot.ALBUM_BUFFERS.clear()
        bot._RECENT_MEDIA.clear()
        self.tmp.cleanup()

    # --- 도우미 -----------------------------------------------------------
    def _update(self, chat_id: int, message) -> tuple[FakeUpdate, object]:
        update = FakeUpdate(chat_id, chat_id, message)
        return update, types.SimpleNamespace(bot=update._bot)

    async def send_album(self, count: int, chat_id: int = 777, group: str = "g-1",
                         caption: str = "", kind: str = "photo") -> list[FakeUpdate]:
        updates: list[FakeUpdate] = []
        for i in range(count):
            color = COLORS[i % len(COLORS)]
            data = make_jpeg(color)
            if kind == "video":
                message = FakeMessage(chat_id, media_group_id=group, video=FakeVideo(data))
            else:
                message = FakeMessage(chat_id, photos=[FakePhoto(data)],
                                      caption=caption if i == 0 else "",
                                      media_group_id=group)
            update, context = self._update(chat_id, message)
            if kind == "video":
                await bot.on_video(update, context)
            else:
                await bot.on_photo(update, context)
            updates.append(update)
        return updates

    def replies(self, updates: list[FakeUpdate]) -> list[str]:
        return [text for update in updates for _, text in update._bot.messages]

    # --- 1. 7장을 한 번에 ------------------------------------------------
    async def test_seven_photos_are_passed_and_answered_once(self):
        bot.ALBUM_DEBOUNCE_SECONDS = 0.6
        updates = await self.send_album(7, caption="이 사진들 뭐가 찍혔는지 정리해 줘")
        # 아직 기다리는 중 - 장마다 답하지 않는다
        self.assertEqual(self.asked, [])

        await asyncio.sleep(1.2)

        self.assertEqual(len(self.asked), 1, self.asked)
        text = self.asked[0]["text"]
        for i in range(1, 8):
            self.assertIn(f"[첨부 파일 {i}/7:", text)
        self.assertIn("이 사진들 뭐가 찍혔는지 정리해 줘", text)
        self.assertNotIn("쇼츠", text)          # 사진 힌트에 쇼츠 이야기가 남아 있으면 안 됩니다
        self.assertNotIn("슬라이드쇼", text)
        self.assertIsNone(self.asked[0]["image_b64"])

        saved = sorted(p.name for p in bot.MEDIA_DIR.glob("album_*.jpg"))
        self.assertEqual(len(saved), 7, saved)          # 한 파일을 덮어쓰지 않는다
        self.assertEqual(len(set(saved)), 7)

        self.assertEqual(self.replies(updates), ["확인했어요"])

    # --- 2. 묶음이 섞이지 않는다 -----------------------------------------
    async def test_two_albums_are_handled_separately(self):
        await self.send_album(2, group="g-a")
        await self.send_album(3, group="g-b")
        await asyncio.sleep(0.5)

        self.assertEqual(len(self.asked), 2, self.asked)
        counts = sorted(text.count("[첨부 파일") for text in (a["text"] for a in self.asked))
        self.assertEqual(counts, [2, 3])

    # --- 3. 사진 한 장은 바로 -------------------------------------------
    async def test_single_photo_still_answered_immediately(self):
        message = FakeMessage(700, photos=[FakePhoto(make_jpeg(COLORS[0]))], caption="이거 뭐야")
        update, context = self._update(700, message)
        await bot.on_photo(update, context)

        self.assertEqual(len(self.asked), 1)
        self.assertIsNotNone(self.asked[0]["image_b64"])
        self.assertIn("[사진 저장됨:", self.asked[0]["text"])
        self.assertNotIn("쇼츠", self.asked[0]["text"])
        self.assertEqual(self.replies([update]), ["확인했어요"])

    # --- 4. 영상 여러 개도 한 번에 --------------------------------------
    async def test_video_album_is_grouped(self):
        bot.ALBUM_DEBOUNCE_SECONDS = 0.2
        updates = await self.send_album(3, group="g-video", kind="video")
        await asyncio.sleep(0.6)

        self.assertEqual(len(self.asked), 1)
        self.assertIn("[영상 3개를 한 번에 받았습니다]", self.asked[0]["text"])
        self.assertIn("[첨부 파일 3/3:", self.asked[0]["text"])
        self.assertEqual(self.replies(updates), ["확인했어요"])

    # --- 5. 최근 묶음 기억 ----------------------------------------------
    async def test_recent_batch_returns_only_last_group(self):
        await self.send_album(2, group="old")
        await asyncio.sleep(0.4)
        await self.send_album(3, group="new")
        await asyncio.sleep(0.4)

        refs = bot.recent_media_batch(777)
        self.assertEqual(len(refs), 3)
        self.assertTrue(all("new" in ref.path.name for ref in refs))

    # --- 6. 봇을 다시 켜도 최근 앨범 기억이 남는다 ------------------------
    async def test_recent_album_survives_bot_restart(self):
        await self.send_album(7, chat_id=1010, group="g-restart")
        await asyncio.sleep(0.5)

        self.assertTrue(
            bot.RECENT_MEDIA_PATH.exists(),
            f"recent_media.json 이 만들어지지 않았습니다: {bot.RECENT_MEDIA_PATH}",
        )
        stored = json.loads(bot.RECENT_MEDIA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(stored["chats"]["1010"]), 7, stored)

        # 봇 재시작: 메모리 기억(_RECENT_MEDIA)이 통째로 비어 버린 상황
        bot._RECENT_MEDIA.clear()
        self.assertEqual(bot._RECENT_MEDIA, {})

        refs = bot.recent_media_batch(1010)
        self.assertEqual(len(refs), 7, refs)
        self.assertTrue(all(ref.path.exists() for ref in refs))

    # --- 6-2. /reset 하면 파일에 남긴 기억도 지운다 ----------------------
    async def test_reset_clears_saved_recent_media(self):
        await self.send_album(3, chat_id=1020, group="g-reset")
        await asyncio.sleep(0.4)
        self.assertEqual(len(bot.recent_media_batch(1020)), 3)

        bot.clear_recent_media(1020)
        bot._RECENT_MEDIA.clear()          # 재시작한 셈
        self.assertEqual(bot.recent_media_batch(1020), [])

        stored = json.loads(bot.RECENT_MEDIA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(stored["chats"].get("1020"), None, stored)

    # --- 6-3. 6시간이 지난 기억은 되살리지 않는다 ------------------------
    async def test_stale_recent_media_is_not_restored(self):
        stale = bot.MEDIA_DIR / "album_stale_01.jpg"
        stale.write_bytes(make_jpeg(COLORS[0]))
        bot.RECENT_MEDIA_PATH.parent.mkdir(parents=True, exist_ok=True)
        bot.RECENT_MEDIA_PATH.write_text(
            json.dumps(
                {
                    "version": 1,
                    "chats": {
                        "1030": [
                            {
                                "path": str(stale),
                                "kind": "photo",
                                "batch": "old",
                                "added_at": 1000.0,   # 아주 오래 전
                            }
                        ]
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.assertEqual(bot.recent_media_batch(1030), [])

    # --- 7. "말로만 약속하고 도구 미호출"을 한 번 더 물어 실제로 실행시킨다 ---
    async def test_promise_only_answer_is_nudged_into_tool_call(self):
        await self.send_album(3, chat_id=1313, group="g-promise")

        scripted = ScriptedClient(
            [
                # 1차: 말로만 약속하고 끝내는 답변
                text_reply("사진 내용을 정리해서 바로 보내드릴게요. 잠시만 기다려 주세요!"),
                # 2차(안내 후): 진짜로 메모 저장 도구 호출
                tool_call_reply("save_memo", {"content": "앨범 사진 정리"}, "call_memo"),
                # 3차: 도구 결과를 받고 마무리 답변
                text_reply("사진 내용을 메모에 정리해 두었어요."),
            ]
        )
        bot.get_client = lambda: scripted
        bot.ask_ai = self.old["ask_ai"]        # setUp 에서 바꿔 둔 가짜 대신 진짜 ask_ai

        answer = await bot.ask_ai(1313, "이 사진들 정리해 줘")

        self.assertEqual(answer, "사진 내용을 메모에 정리해 두었어요.")
        self.assertEqual(len(scripted.completions.calls), 3)               # 약속 → 재요청 → 정리

        # 두 번째 요청에 '지금 즉시 도구를 불러라'는 내부 안내가 붙었는지
        nudged_contents = [m.get("content") for m in scripted.completions.calls[1]["messages"]]
        self.assertTrue(any(isinstance(c, str) and "[시스템]" in c for c in nudged_contents))
        self.assertIn(
            "사진 내용을 정리해서 바로 보내드릴게요. 잠시만 기다려 주세요!", nudged_contents
        )

        # 말로만 약속한 답변은 대화 기록에 남기지 않는다
        history = " ".join(row["content"] for row in bot.STORE.history(1313, 20))
        self.assertNotIn("잠시만 기다려", history)
        self.assertIn("메모에 정리해 두었어요", history)

    # --- 8. 보통 답변은 다시 묻지 않는다 (한도 낭비 없게) ----------------
    async def test_normal_answer_is_not_asked_again(self):
        scripted = ScriptedClient([text_reply("오늘 김해는 흐리고 12도예요.")])
        bot.get_client = lambda: scripted
        bot.ask_ai = self.old["ask_ai"]        # 진짜 ask_ai

        answer = await bot.ask_ai(1414, "오늘 날씨 어때?")

        self.assertEqual(answer, "오늘 김해는 흐리고 12도예요.")
        self.assertEqual(len(scripted.completions.calls), 1)


if __name__ == "__main__":
    unittest.main()
