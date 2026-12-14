#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""스마트 예약 실행(직접 확인해서 알려 주기) 단위 테스트.

확인하는 것
  1) add_reminder 에 task_prompt / repeat / interval_hours / only_if_matched 를 넣으면
     그대로 저장되고 JobQueue 에 반복 예약으로 걸리는지
  2) 예약 시각이 되면 문구만 보내지 않고 ask_ai 를 불러 실제 확인 결과를 텔레그램으로 보내는지
  3) AI 가 [조용히] / NO_ALERT 라고 답하면 아무 메시지도 보내지 않는지
  4) 보통 알림(task_prompt 없음)은 예전처럼 "⏰ 알림: ..." 문구만 가는지
  5) 한 번짜리 예약은 실행 뒤 꺼지고, 간격 반복은 다음 시각으로 넘어가는지
  6) 예전 DB(칸이 적은 reminders 표)를 열어도 새 칸이 더해져 그대로 쓰이는지
  7) 예약 확인 호출은 대화 기록을 차지하지 않는지(remember=False)

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_smart.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id=None, text=None, **kwargs) -> None:
        self.sent.append((chat_id, text))

    async def send_chat_action(self, chat_id=None, action=None) -> None:  # pragma: no cover
        return None


class FakeJob:
    """JobQueue 에 걸린 예약 하나. schedule_removal 이 불렸는지 기록합니다."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.removed = False

    def schedule_removal(self) -> None:
        self.removed = True


class FakeJobQueue:
    """JobQueue 대신 무엇이 어떻게 걸렸는지만 적어 두는 가짜."""

    def __init__(self) -> None:
        self.jobs: list[dict] = []
        self._objects: list[FakeJob] = []

    def get_jobs_by_name(self, name):
        return [job for job in self._objects if job.name == name and not job.removed]

    def _record(self, how: str, name, data, **extra) -> FakeJob:
        job = FakeJob(name)
        self._objects.append(job)
        entry = {"how": how, "name": name, "data": data, "job": job}
        entry.update(extra)
        self.jobs.append(entry)
        return job

    def run_once(self, callback, when=None, name=None, data=None, chat_id=None):
        return self._record("once", name, data, when=when)

    def run_daily(self, callback, time=None, name=None, data=None, chat_id=None):
        return self._record("daily", name, data, time=time)

    def run_repeating(self, callback, interval=None, first=None, name=None, data=None, chat_id=None):
        return self._record("repeating", name, data, interval=interval, first=first)


class _TextClient:
    """ask_ai 가 remember=False 로 기록을 남기지 않는지 볼 때 쓰는 가짜 AI."""

    def __init__(self, text: str) -> None:
        self.calls: list[dict] = []
        self._text = text
        inner = self

        class _Completions:
            async def create(self, **kwargs):
                inner.calls.append(kwargs)
                message = types.SimpleNamespace(content=inner._text, tool_calls=None)
                return types.SimpleNamespace(
                    choices=[types.SimpleNamespace(message=message, finish_reason="stop")]
                )

        self.chat = types.SimpleNamespace(completions=_Completions())


class _ScriptedFunction:
    def __init__(self, name: str, arguments: str) -> None:
        self.name = name
        self.arguments = arguments


class _ScriptedToolCall:
    def __init__(self, name: str, arguments: str, cid: str = "call_1") -> None:
        self.id = cid
        self.type = "function"
        self.function = _ScriptedFunction(name, arguments)


class _ScriptedClient:
    """정해 둔 순서대로 응답하는 가짜 AI 클라이언트(도구 호출 포함)."""

    def __init__(self, script: list) -> None:
        self.script = script
        self.calls: list[dict] = []
        inner = self

        class _Completions:
            async def create(self, **kwargs):
                inner.calls.append(kwargs)
                return inner.script[min(len(inner.calls) - 1, len(inner.script) - 1)]

        self.chat = types.SimpleNamespace(completions=_Completions())


def _response(content=None, tool_calls=None) -> types.SimpleNamespace:
    message = types.SimpleNamespace(content=content, tool_calls=tool_calls)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message, finish_reason="stop")])


class _FakeMessage:
    """명령어 핸들러의 update.message 대신 쓰는 가짜."""

    def __init__(self) -> None:
        self.replies: list[str] = []

    async def reply_text(self, text=None, **kwargs) -> None:
        self.replies.append(text or "")


def _fake_update(chat_id: int = 900, user_id: int = 990):
    message = _FakeMessage()
    fake_bot = FakeBot()
    return types.SimpleNamespace(
        message=message,
        effective_message=message,
        effective_chat=types.SimpleNamespace(id=chat_id),
        effective_user=types.SimpleNamespace(id=user_id),
        get_bot=lambda: fake_bot,
        bot=fake_bot,
    )


def _fake_context(queue=None, args=None):
    return types.SimpleNamespace(
        application=types.SimpleNamespace(job_queue=queue),
        args=args or [],
        bot=FakeBot(),
    )


class SmartScheduleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {
            "STORE": bot.STORE,
            "ask_ai": bot.ask_ai,
            "get_client": bot.get_client,
            "JOB_QUEUE": bot.RUNTIME_JOB_QUEUE,
        }
        bot.STORE = bot.Store(Path(self.tmp.name) / "smart.db")
        self.queue = FakeJobQueue()
        bot.RUNTIME_JOB_QUEUE = self.queue
        self.asked: list[dict] = []

        async def fake_ask_ai(chat_id, user_text, image_b64=None, remember=True):
            self.asked.append({"chat_id": chat_id, "text": user_text, "remember": remember})
            return self.answer

        self.answer = "확인 결과입니다."
        self.fake_ask_ai = fake_ask_ai
        bot.ask_ai = fake_ask_ai
        bot._check_failures.clear()

    def tearDown(self) -> None:
        bot.STORE.close()
        bot.STORE = self.old["STORE"]
        bot.ask_ai = self.old["ask_ai"]
        bot.get_client = self.old["get_client"]
        bot.RUNTIME_JOB_QUEUE = self.old["JOB_QUEUE"]
        bot._check_failures.clear()
        self.tmp.cleanup()

    # --- 도우미 -----------------------------------------------------------
    def context(self, data: dict) -> types.SimpleNamespace:
        return types.SimpleNamespace(bot=FakeBot(), job=types.SimpleNamespace(data=data))

    async def run_job(self, reminder_id: int, chat_id: int = 777) -> FakeBot:
        row = bot.STORE.get_reminder(reminder_id)
        data = {
            "reminder_id": row["id"],
            "chat_id": row["chat_id"],
            "text": row["text"],
            "kind": row["kind"],
            "hhmm": row["hhmm"],
            "task_prompt": row["task_prompt"] or "",
            "only_if_matched": bool(row["only_if_matched"]),
            "interval_minutes": row["interval_minutes"],
        }
        context = self.context(data)
        await bot.send_reminder_job(context)
        return context.bot

    # --- 1. 스마트 예약 등록 ----------------------------------------------
    async def test_interval_smart_schedule_is_saved_and_registered(self):
        result = await bot.tool_add_reminder(
            777,
            {
                "text": "팬히터 가격",
                "repeat": "interval_hours",
                "interval_hours": 6,
                "task_prompt": "신일 팬히터 최저가 확인",
                "only_if_matched": True,
            },
        )
        self.assertIn("6시간마다", result)
        self.assertIn("신일 팬히터 최저가 확인", result)

        row = bot.STORE.active_reminders(777)[0]
        self.assertEqual(row["kind"], "interval")
        self.assertEqual(row["interval_minutes"], 360)
        self.assertEqual(row["task_prompt"], "신일 팬히터 최저가 확인")
        self.assertEqual(row["only_if_matched"], 1)

        self.assertEqual(len(self.queue.jobs), 1)
        job = self.queue.jobs[0]
        self.assertEqual(job["how"], "repeating")
        self.assertEqual(job["interval"], timedelta(minutes=360))
        self.assertEqual(job["data"]["task_prompt"], "신일 팬히터 최저가 확인")
        self.assertTrue(job["data"]["only_if_matched"])

    async def test_daily_smart_schedule_keeps_text_and_task(self):
        await bot.tool_add_reminder(
            778, {"text": "아침 날씨", "daily_at": "07:00", "task_prompt": "김해 오늘 날씨 확인"}
        )
        row = bot.STORE.active_reminders(778)[0]
        self.assertEqual(row["kind"], "daily")
        self.assertEqual(row["hhmm"], "07:00")
        self.assertEqual(row["task_prompt"], "김해 오늘 날씨 확인")
        self.assertEqual(self.queue.jobs[0]["how"], "daily")

    async def test_plain_reminder_unchanged(self):
        await bot.tool_add_reminder(779, {"text": "물 마시기", "delay_minutes": 30})
        row = bot.STORE.active_reminders(779)[0]
        self.assertEqual(row["kind"], "once")
        self.assertIsNone(row["task_prompt"])
        self.assertEqual(self.queue.jobs[0]["how"], "once")

    # --- 2. 도래하면 실제로 확인해서 보낸다 --------------------------------
    async def test_smart_job_actually_runs_check_and_sends(self):
        self.answer = "신일 팬히터 최저가 49,900원입니다. https://example.com/fan"
        result = await bot.tool_add_reminder(
            780,
            {
                "text": "팬히터 가격",
                "delay_minutes": 5,
                "task_prompt": "신일 팬히터 가격이 5만원 이하인지 확인",
                "only_if_matched": True,
            },
        )
        reminder_id = int(result.split("id=")[1].split(")")[0])

        fake_bot = await self.run_job(reminder_id)

        self.assertEqual(len(self.asked), 1, self.asked)          # 문구만 보내지 않는다
        prompt = self.asked[0]["text"]
        self.assertIn("[자동 예약 확인]", prompt)
        self.assertIn("신일 팬히터 가격이 5만원 이하인지 확인", prompt)
        self.assertIn("web_search", prompt)
        self.assertIn("[조용히]", prompt)                          # 조건부 알림 안내
        self.assertFalse(self.asked[0]["remember"])                # 대화 기록은 그대로 둔다

        self.assertEqual(len(fake_bot.sent), 1)
        chat_id, text = fake_bot.sent[0]
        self.assertEqual(chat_id, 780)
        self.assertIn("⏰ 팬히터 가격", text)
        self.assertIn("49,900원", text)

    # --- 3. 조건에 맞지 않으면 조용히 ---------------------------------------
    async def test_smart_job_end_to_end_runs_search_tool(self):
        """진짜 ask_ai + 도구 호출(web_search)까지 거처 결과를 보내는지."""
        import json as _json

        bot.ask_ai = self.old["ask_ai"]
        searches: list[str] = []

        async def fake_web_search(query, max_results=4):
            searches.append(query)
            return "- 신일 팬히터 49,900원 (https://example.com/fan)"

        old_search = bot.web_search
        bot.web_search = fake_web_search
        client = _ScriptedClient(
            [
                _response(
                    tool_calls=[
                        _ScriptedToolCall("web_search", _json.dumps({"query": "신일 팬히터 가격"}))
                    ]
                ),
                _response(content="신일 팬히터 최저가 49,900원입니다. https://example.com/fan"),
            ]
        )
        bot.get_client = lambda: client
        try:
            result = await bot.tool_add_reminder(
                786,
                {
                    "text": "팬히터 가격",
                    "delay_minutes": 1,
                    "task_prompt": "신일 팬히터 가격 확인",
                    "only_if_matched": True,
                },
            )
            reminder_id = int(result.split("id=")[1].split(")")[0])
            fake_bot = await self.run_job(reminder_id)
        finally:
            bot.web_search = old_search

        self.assertEqual(searches, ["신일 팬히터 가격"])          # 실제로 검색했다
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(fake_bot.sent), 1)
        self.assertIn("49,900원", fake_bot.sent[0][1])
        self.assertEqual(bot.STORE.history(786, 20), [])   # 확인 결과가 대화 기록에 안 섞인다

    async def test_silent_answer_sends_nothing(self):
        for answer in ("[조용히]", "NO_ALERT", "[no_alert]\n조건에 맞는 내용 없음"):
            self.asked.clear()
            self.answer = answer
            result = await bot.tool_add_reminder(
                781,
                {
                    "text": "핫딜 확인",
                    "delay_minutes": 5,
                    "task_prompt": "쿠팡 핫딜 확인",
                    "only_if_matched": True,
                },
            )
            reminder_id = int(result.split("id=")[1].split(")")[0])
            fake_bot = await self.run_job(reminder_id)
            self.assertEqual(fake_bot.sent, [], answer)
            self.assertEqual(len(self.asked), 1)

    def test_is_silent_answer(self):
        self.assertTrue(bot.is_silent_answer("[조용히]"))
        self.assertTrue(bot.is_silent_answer("NO_ALERT"))
        self.assertTrue(bot.is_silent_answer("   "))
        self.assertFalse(bot.is_silent_answer("팬히터가 4.9만원으로 내려갔어요"))
        self.assertFalse(bot.is_silent_answer("오늘 조건에 맞는 핫딜이 없네요"))

    # --- 4. 보통 알림은 예전 그대로 -----------------------------------------
    async def test_plain_job_sends_text_only(self):
        result = await bot.tool_add_reminder(782, {"text": "물 마시기", "delay_minutes": 10})
        reminder_id = int(result.split("id=")[1].split(")")[0])

        fake_bot = await self.run_job(reminder_id)

        self.assertEqual(self.asked, [])
        self.assertEqual(fake_bot.sent[0][1], "⏰ 알림: 물 마시기")

    # --- 5. 실행 뒤 상태 ---------------------------------------------------
    async def test_once_job_turns_off_and_interval_job_moves_on(self):
        once = await bot.tool_add_reminder(783, {"text": "한 번", "delay_minutes": 5})
        once_id = int(once.split("id=")[1].split(")")[0])
        await self.run_job(once_id)
        self.assertEqual(len(bot.STORE.active_reminders(783)), 0)

        repeat = await bot.tool_add_reminder(
            784, {"text": "반복", "interval_hours": 2, "task_prompt": "가격 확인"}
        )
        repeat_id = int(repeat.split("id=")[1].split(")")[0])
        await self.run_job(repeat_id)
        row = bot.STORE.get_reminder(repeat_id)
        self.assertEqual(len(bot.STORE.active_reminders(784)), 1)
        next_run = datetime.fromisoformat(row["run_at_utc"])
        # 간격 반복은 실행 직후 "2시간 뒤"로 넘어간다 (몰아서 보내지 않음)
        self.assertGreater(next_run, datetime.now(timezone.utc) + timedelta(minutes=100))

    # --- 6. 예전 DB 를 열어도 새 칸이 생긴다 --------------------------------
    def test_old_database_gets_new_columns(self):
        path = Path(self.tmp.name) / "old.db"
        conn = sqlite3.connect(str(path))
        conn.executescript(
            """
            CREATE TABLE reminders (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id    INTEGER NOT NULL,
                text       TEXT    NOT NULL,
                kind       TEXT    NOT NULL,
                hhmm       TEXT,
                run_at_utc TEXT,
                active     INTEGER NOT NULL DEFAULT 1,
                created_at TEXT    NOT NULL
            );
            INSERT INTO reminders(chat_id, text, kind, hhmm, run_at_utc, active, created_at)
            VALUES (1, '예전 알림', 'daily', '07:00', NULL, 1, '2026-11-01T00:00:00+00:00');
            """
        )
        conn.commit()
        conn.close()

        store = bot.Store(path)
        try:
            columns = {row[1] for row in store._conn.execute("PRAGMA table_info(reminders)")}
            self.assertTrue({"task_prompt", "only_if_matched", "interval_minutes"} <= columns)
            row = store.active_reminders(1)[0]
            self.assertEqual(row["text"], "예전 알림")
            self.assertIsNone(row["task_prompt"])
            self.assertEqual(row["only_if_matched"], 0)
        finally:
            store.close()

    # --- 7. remember=False 면 대화 기록을 차지하지 않는다 -------------------
    async def test_ask_ai_remember_false_leaves_history_alone(self):
        bot.ask_ai = self.old["ask_ai"]
        client = _TextClient("확인 결과입니다.")
        bot.get_client = lambda: client
        chat_id = 785
        bot.STORE.clear_history(chat_id)

        await bot.ask_ai(chat_id, "[자동 예약 확인] 가격 확인", remember=False)

        self.assertEqual(bot.STORE.history(chat_id, 20), [])
        self.assertEqual(len(client.calls), 1)

        await bot.ask_ai(chat_id, "안녕")
        self.assertEqual(len(bot.STORE.history(chat_id, 20)), 2)

    # --- 8. 예약 목록 보기 (list_reminders) -------------------------------
    async def test_list_reminders_shows_id_text_kind_and_interval(self):
        await bot.tool_add_reminder(
            800,
            {
                "text": "쿠팡 핫딜 확인",
                "interval_hours": 0.5,
                "task_prompt": "쿠팡 핫딜 확인",
                "only_if_matched": True,
            },
        )
        await bot.tool_add_reminder(800, {"text": "아침 날씨", "daily_at": "07:00"})

        out = await bot.run_tool("list_reminders", {}, 800)

        self.assertIn("2개", out)
        self.assertIn("쿠팡 핫딜 확인", out)
        self.assertIn("id=", out)
        self.assertIn("kind=interval", out)
        self.assertIn("interval_minutes=30", out)
        self.assertIn("30분마다", out)
        self.assertIn("kind=daily", out)
        self.assertIn("hhmm=07:00", out)
        self.assertIn("cancel_reminder", out)

    async def test_list_reminders_when_nothing_is_on(self):
        out = await bot.tool_list_reminders(801, {})
        self.assertIn("없습니다", out)

    # --- 9. 예약 끄기 (cancel_reminder) ---------------------------------
    async def test_cancel_reminder_by_keyword_stops_db_and_job(self):
        first = await bot.tool_add_reminder(
            802,
            {"text": "쿠팡 핫딜 확인", "interval_hours": 0.5, "task_prompt": "쿠팡 핫딜 확인"},
        )
        first_id = int(first.split("id=")[1].split(")")[0])
        await bot.tool_add_reminder(
            802,
            {"text": "신일 팬히터 가격", "interval_hours": 6, "task_prompt": "신일 팬히터 가격"},
        )

        out = await bot.run_tool("cancel_reminder", {"keyword": "쿠팡"}, 802)

        self.assertIn("1개를 껐습니다", out)
        self.assertIn("쿠팡 핫딜 확인", out)
        active = [row["text"] for row in bot.STORE.active_reminders(802)]
        self.assertEqual(active, ["신일 팬히터 가격"])
        self.assertEqual(bot.STORE.get_reminder(first_id)["active"], 0)
        self.assertTrue(self.queue.jobs[0]["job"].removed, "끈 알림의 JobQueue 예약이 남아 있으면 계속 울립니다")
        self.assertFalse(self.queue.jobs[1]["job"].removed)

    async def test_cancel_reminder_by_id(self):
        first = await bot.tool_add_reminder(806, {"text": "물 마시기", "delay_minutes": 30})
        first_id = int(first.split("id=")[1].split(")")[0])
        await bot.tool_add_reminder(806, {"text": "약 먹기", "delay_minutes": 60})

        out = await bot.tool_cancel_reminder(806, {"reminder_id": first_id})

        self.assertIn("물 마시기", out)
        self.assertEqual([row["text"] for row in bot.STORE.active_reminders(806)], ["약 먹기"])
        self.assertTrue(self.queue.jobs[0]["job"].removed)

    async def test_cancel_reminder_all_stops_everything(self):
        await bot.tool_add_reminder(807, {"text": "쿠팡 핫딜 확인", "interval_hours": 0.5})
        await bot.tool_add_reminder(807, {"text": "신일 팬히터", "interval_hours": 6})

        out = await bot.run_tool("cancel_reminder", {"cancel_all": True}, 807)

        self.assertIn("2개를 모두 껐습니다", out)
        self.assertEqual(bot.STORE.active_reminders(807), [])
        self.assertTrue(all(job["job"].removed for job in self.queue.jobs))

    async def test_cancel_reminder_without_selector_stops_the_only_one(self):
        await bot.tool_add_reminder(808, {"text": "물 마시기", "delay_minutes": 10})

        out = await bot.tool_cancel_reminder(808, {})

        self.assertIn("1개를 모두 껐습니다", out)
        self.assertEqual(bot.STORE.active_reminders(808), [])

    async def test_cancel_reminder_with_several_reminders_asks_which(self):
        await bot.tool_add_reminder(809, {"text": "물 마시기", "delay_minutes": 10})
        await bot.tool_add_reminder(809, {"text": "약 먹기", "delay_minutes": 20})

        out = await bot.tool_cancel_reminder(809, {})

        self.assertIn("지정하지 않았습니다", out)
        self.assertIn("물 마시기", out)
        self.assertIn("약 먹기", out)
        self.assertEqual(len(bot.STORE.active_reminders(809)), 2, "무엇을 끌지 모를 때는 끄지 않습니다")

    async def test_cancel_reminder_unknown_keyword_keeps_reminders(self):
        await bot.tool_add_reminder(810, {"text": "물 마시기", "delay_minutes": 10})

        out = await bot.tool_cancel_reminder(810, {"keyword": "쿠팡"})

        self.assertIn("없습니다", out)
        self.assertEqual(len(bot.STORE.active_reminders(810)), 1)

    async def test_cancel_reminder_when_nothing_is_on(self):
        out = await bot.tool_cancel_reminder(811, {"cancel_all": True})
        self.assertIn("이미 모두 꺼져", out)

    # --- 10. 같은 제목 중복 등록 방지 -----------------------------------
    async def test_add_reminder_keeps_only_one_with_same_text(self):
        first = await bot.tool_add_reminder(
            803, {"text": "쿠팡 핫딜 확인", "interval_hours": 0.5, "task_prompt": "쿠팡 핫딜 확인"}
        )
        first_id = int(first.split("id=")[1].split(")")[0])
        second = await bot.tool_add_reminder(
            803, {"text": "  쿠팡  핫딜 확인 ", "interval_hours": 0.5, "task_prompt": "쿠팡 핫딜 확인"}
        )
        second_id = int(second.split("id=")[1].split(")")[0])

        active = bot.STORE.active_reminders(803)
        self.assertEqual(len(active), 1, "같은 제목은 하나만 남아야 두 번 울리지 않습니다")
        self.assertEqual(active[0]["id"], second_id)
        self.assertEqual(bot.STORE.get_reminder(first_id)["active"], 0)
        self.assertIn("하나만 울립니다", second)
        self.assertTrue(self.queue.jobs[0]["job"].removed)
        self.assertFalse(self.queue.jobs[-1]["job"].removed)

    async def test_invalid_new_reminder_does_not_stop_existing_same_text(self):
        """새 등록이 실패했는데 같은 제목이라며 기존 알림을 꺼 버리면 안 됩니다."""
        await bot.tool_add_reminder(813, {"text": "쿠팡 핫딜 확인", "delay_minutes": 30})

        out = await bot.tool_add_reminder(
            813, {"text": "쿠팡 핫딜 확인", "repeat": "daily", "daily_at": "25:99"}
        )

        self.assertIn("HH:MM", out)
        self.assertEqual(len(bot.STORE.active_reminders(813)), 1)
        self.assertFalse(self.queue.jobs[0]["job"].removed)

    async def test_restore_dedupes_exact_duplicate_schedules(self):
        """예전에 같은 30분 알림이 두 번 등록된 DB로 봇을 켜면 하나만 남아야 합니다."""
        # 패치 전에 등록된 중복을 흥내내기 위해 DB 에 직접 두 줄을 넣습니다.
        for _ in range(2):
            bot.STORE.add_reminder(
                814, "쿠팡 핫딜 확인", "interval", run_at_utc=bot.utcnow_iso(), interval_minutes=30
            )
        self.assertEqual(len(bot.STORE.active_reminders(814)), 2)

        await bot.restore_reminders(types.SimpleNamespace(job_queue=self.queue))

        active = bot.STORE.active_reminders(814)
        self.assertEqual(len(active), 1, "시각·제목이 뚜같은 예약만 하나로 줄입니다")

    async def test_restore_keeps_same_text_at_different_times(self):
        """제목이 같아도 시각·간격이 다르면 서로 다른 알림입니다."""
        now = bot.utcnow_iso()
        soon = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(timespec="seconds")
        bot.STORE.add_reminder(815, "생수 사기", "once", run_at_utc=soon)
        bot.STORE.add_reminder(815, "생수 사기", "once", run_at_utc=soon)
        bot.STORE.add_reminder(816, "약 먹기", "daily", hhmm="08:00", run_at_utc=now)
        bot.STORE.add_reminder(816, "약 먹기", "daily", hhmm="20:00", run_at_utc=now)

        await bot.restore_reminders(types.SimpleNamespace(job_queue=self.queue))

        self.assertEqual(len(bot.STORE.active_reminders(815)), 2, "한 번짜리는 건드리지 않습니다")
        self.assertEqual(len(bot.STORE.active_reminders(816)), 2, "시각이 다르면 다른 알림")

    # --- 11. 확인 오류는 조용히, 3회 연속이면 자동 종료 ------------------
    async def _failing_answer(self, *_args, **_kwargs):
        raise RuntimeError("AI 호출 실패(테스트)")

    async def test_check_failure_is_silent_then_auto_off_after_three(self):
        result = await bot.tool_add_reminder(
            804, {"text": "쿠팡 핫딜 확인", "interval_hours": 0.5, "task_prompt": "쿠팡 핫딜 확인"}
        )
        reminder_id = int(result.split("id=")[1].split(")")[0])
        bot.ask_ai = self._failing_answer

        for attempt in (1, 2):
            fake_bot = await self.run_job(reminder_id)
            self.assertEqual(fake_bot.sent, [], f"{attempt}번째 실패는 조용히 넘어가야 합니다")
            self.assertEqual(len(bot.STORE.active_reminders(804)), 1)

        fake_bot = await self.run_job(reminder_id)
        self.assertEqual(len(fake_bot.sent), 1, "3번째 실패에만 한 번 알립니다")
        self.assertIn("오류가 반복되어 이 예약 알림을 자동으로 껐어요", fake_bot.sent[0][1])
        self.assertNotIn("문제가 생겼어요", fake_bot.sent[0][1])
        self.assertEqual(bot.STORE.active_reminders(804), [])
        self.assertEqual(bot.STORE.get_reminder(reminder_id)["active"], 0)
        self.assertTrue(self.queue.jobs[0]["job"].removed)

        # 꺼진 뒤 남은 Job 이 한 번 더 돌아도 아무 것도 보내지 않습니다.
        fake_bot = await self.run_job(reminder_id)
        self.assertEqual(fake_bot.sent, [])

    async def test_success_resets_failure_count(self):
        result = await bot.tool_add_reminder(
            812, {"text": "팬히터 가격", "interval_hours": 6, "task_prompt": "팬히터 가격 확인"}
        )
        reminder_id = int(result.split("id=")[1].split(")")[0])
        bot.ask_ai = self._failing_answer
        await self.run_job(reminder_id)
        await self.run_job(reminder_id)

        # 한 번 성공하면 연속 실패가 초기화됩니다.
        bot.ask_ai = self.fake_ask_ai
        self.answer = "팬히터 최저가 49,900원입니다."
        sent = await self.run_job(reminder_id)
        self.assertIn("49,900원", sent.sent[0][1])

        bot.ask_ai = self._failing_answer
        for _ in range(2):
            fake_bot = await self.run_job(reminder_id)
            self.assertEqual(fake_bot.sent, [])
        self.assertEqual(len(bot.STORE.active_reminders(812)), 1, "성공 뒤에는 다시 1회부터 셉니다")

    # --- 12. 즉시 중단 명령어 /alerts, /stop_alerts ----------------------
    async def test_alerts_command_lists_and_guides_stop(self):
        await bot.tool_add_reminder(900, {"text": "쿠팡 핫딜 확인", "interval_hours": 0.5})
        update = _fake_update(chat_id=900)

        await bot.cmd_alerts(update, _fake_context(self.queue))

        reply = "\n".join(text for _chat, text in update.get_bot().sent)
        self.assertIn("쿠팡 핫딜 확인", reply)
        self.assertIn("/stop_alerts", reply)

    async def test_alerts_command_when_nothing_is_on(self):
        update = _fake_update(chat_id=901)
        await bot.cmd_alerts(update, _fake_context(self.queue))
        self.assertIn("없어요", "\n".join(update.message.replies))
    async def test_stop_alerts_command_stops_everything_immediately(self):
        await bot.tool_add_reminder(902, {"text": "쿠팡 핫딜 확인", "interval_hours": 0.5})
        await bot.tool_add_reminder(902, {"text": "신일 팬히터", "interval_hours": 6})
        update = _fake_update(chat_id=902)

        await bot.cmd_stop_alerts(update, _fake_context(self.queue))

        reply = "\n".join(update.message.replies)
        self.assertIn("2개를 모두 껐어요", reply)
        self.assertEqual(bot.STORE.active_reminders(902), [])
        self.assertTrue(all(job["job"].removed for job in self.queue.jobs))

        # 두 번째로 부르면 꿀 것이 없다고 알려 줍니다.
        update2 = _fake_update(chat_id=902)
        await bot.cmd_stop_alerts(update2, _fake_context(self.queue))
        self.assertIn("없어요", "\n".join(update2.message.replies))


if __name__ == "__main__":
    unittest.main(verbosity=2)
