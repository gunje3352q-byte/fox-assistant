#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""429·503 자동 우회 단위 테스트.

확인하는 것
  1) Gemini 무료 모델이 429 면 AI_FALLBACK_MODELS 의 다음 모델로 자동으로 넘어가 답하는지
  2) 503 InternalServerError(서버 과부하)·404(모델 미지원)도 다음 모델로 넘어가 답하는지
     - gemini-3.8-flash 503 → gemini-2.5-flash → gemini-3.5-flash-lite 순서
  3) 400(요청 자체가 틀림)은 우회하지 않고 그대로 알리는지
  4) 모든 후보가 429·503 이면 조용히 멈추지 않고 안내 문구를 돌려주는지 (traceback 없이)
  5) Gemini 가 아닌 주소(OpenAI 등)에서는 예전처럼 그대로 실패하는지

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_rate.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
import openai  # noqa: E402

import bot  # noqa: E402


def rate_limit_error() -> Exception:
    """진짜 openai.RateLimitError(429)와 똑같은 모양의 오류."""
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    response = httpx.Response(429, request=request, json={"error": {"message": "Resource exhausted"}})
    return openai.RateLimitError("429 Resource Exhausted", response=response,
                                 body={"error": {"code": 429, "message": "quota"}})


def server_error(status: int = 503, message: str = "InternalServerError") -> Exception:
    """진짜 openai.InternalServerError(503)와 똑같은 모양의 오류."""
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    response = httpx.Response(
        status, request=request,
        json={"error": {"code": status, "message": "The model is overloaded", "status": "UNAVAILABLE"}},
    )
    return openai.InternalServerError(
        f"{message}: Error code: {status} - {response.json()}",
        response=response,
        body={"error": {"code": status, "message": "The model is overloaded", "status": "UNAVAILABLE"}},
    )


def not_found_error(model: str = "gemini-3.8-flash") -> Exception:
    """모델 이름이 없을 때 나는 404 오류."""
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    response = httpx.Response(
        404, request=request,
        json={"error": {"code": 404, "message": f"models/{model} is not found", "status": "NOT_FOUND"}},
    )
    return openai.NotFoundError(
        f"Error code: 404 - models/{model} is not found",
        response=response,
        body={"error": {"code": 404, "message": f"models/{model} is not found"}},
    )


def ok_response(text: str, model: str):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(
            message=types.SimpleNamespace(content=text, tool_calls=None),
            finish_reason="stop",
        )],
        model=model,
    )


class FakeCompletions:
    def __init__(self, failing: set[str], calls: list[str], answer: str = "좋아요",
                 errors: dict[str, Exception] | None = None) -> None:
        self.failing = failing
        self.calls = calls
        self.answer = answer
        self.errors = errors or {}

    async def create(self, **kwargs):
        model = kwargs.get("model", "")
        self.calls.append(model)
        if model in self.errors:
            exc = self.errors[model]
            raise exc
        if model in self.failing:
            raise rate_limit_error()
        return ok_response(self.answer + f" ({model})", model)


class FakeClient:
    def __init__(self, completions: FakeCompletions) -> None:
        self.chat = types.SimpleNamespace(completions=completions)


class FakeStore:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add_message(self, chat_id: int, role: str, content: str) -> None:
        self.rows.append({"chat_id": chat_id, "role": role, "content": content})

    def history(self, chat_id: int, limit: int) -> list[dict]:
        return [r for r in self.rows if r["chat_id"] == chat_id][-limit:]


class RateLimitFallbackTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.old = {
            "AI_MODEL": bot.AI_MODEL,
            "AI_BASE_URL": bot.AI_BASE_URL,
            "AI_FALLBACK_MODELS": bot.AI_FALLBACK_MODELS,
            "RATE_LIMIT_RETRY_SECONDS": bot.RATE_LIMIT_RETRY_SECONDS,
            "get_client": bot.get_client,
            "STORE": bot.STORE,
        }
        bot.AI_MODEL = "gemini-2.5-flash"
        bot.AI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
        bot.AI_FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]
        bot.RATE_LIMIT_RETRY_SECONDS = 0.0        # 테스트에서는 기다리지 않음
        bot.STORE = FakeStore()

    def tearDown(self) -> None:
        bot.AI_MODEL = self.old["AI_MODEL"]
        bot.AI_BASE_URL = self.old["AI_BASE_URL"]
        bot.AI_FALLBACK_MODELS = self.old["AI_FALLBACK_MODELS"]
        bot.RATE_LIMIT_RETRY_SECONDS = self.old["RATE_LIMIT_RETRY_SECONDS"]
        bot.get_client = self.old["get_client"]
        bot.STORE = self.old["STORE"]

    # --- 1. 첫 모델이 429 → 다음 모델로 --------------------------------
    async def test_falls_back_to_next_model(self):
        calls: list[str] = []
        client = FakeClient(FakeCompletions({"gemini-2.5-flash"}, calls))

        response = await bot.chat_completion(
            client, model=bot.AI_MODEL, messages=[{"role": "user", "content": "안녕"}]
        )
        self.assertEqual(calls, ["gemini-2.5-flash", "gemini-3.5-flash-lite"])
        self.assertIn("gemini-3.5-flash-lite", response.choices[0].message.content)

    # --- 2. 모두 429 → 안내 문구로 깔끔히 ------------------------------
    async def test_all_models_limited_returns_guidance(self):
        calls: list[str] = []
        failing = {"gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"}
        client = FakeClient(FakeCompletions(failing, calls))
        bot.get_client = lambda: client

        answer = await bot.ask_ai(555, "오늘 뭐 해?")

        self.assertEqual(answer, bot.RATE_LIMIT_MESSAGE)
        self.assertIn("1분 뒤", answer)
        # 한 바퀴(3개) + 2초 뒤 한 번 더(3개) = 6번
        self.assertEqual(len(calls), 6, calls)
        self.assertEqual(calls[:3], ["gemini-2.5-flash", "gemini-3.5-flash-lite",
                                     "gemini-2.5-flash-lite"])

    # --- 2-2. chat_completion 자체도 마지막 429 를 올려 보낸다 -------------
    async def test_chat_completion_raises_when_everything_limited(self):
        calls: list[str] = []
        failing = {"gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"}
        client = FakeClient(FakeCompletions(failing, calls))

        with self.assertRaises(Exception) as ctx:
            await bot.chat_completion(client, model=bot.AI_MODEL,
                                      messages=[{"role": "user", "content": "안녕"}])
        self.assertTrue(bot.is_rate_limit_error(ctx.exception))

    # --- 3. Gemini 가 아니면 우회하지 않는다 ----------------------------
    async def test_non_gemini_endpoint_does_not_switch_models(self):
        bot.AI_MODEL = "gpt-5.4-mini"
        bot.AI_BASE_URL = "https://api.openai.com/v1"
        calls: list[str] = []
        client = FakeClient(FakeCompletions({"gpt-5.4-mini"}, calls))

        with self.assertRaises(Exception):
            await bot.chat_completion(client, model=bot.AI_MODEL,
                                      messages=[{"role": "user", "content": "안녕"}])
        self.assertEqual(calls, ["gpt-5.4-mini"])

    # --- 4. 429 판별 ----------------------------------------------------
    def test_is_rate_limit_error(self):
        self.assertTrue(bot.is_rate_limit_error(rate_limit_error()))
        self.assertTrue(bot.is_rate_limit_error(RuntimeError("Error code: 429 - quota")))
        self.assertFalse(bot.is_rate_limit_error(RuntimeError("invalid api key 401")))
        # 503 은 429 가 아니므로 예전 판별 결과는 그대로 둡니다(따로 5xx 로 판별).
        self.assertFalse(bot.is_rate_limit_error(server_error()))

    # --- 5. 503 InternalServerError → 다음 모델로 자동 우회 ---------------
    async def test_503_internal_server_error_falls_back(self):
        calls: list[str] = []
        client = FakeClient(FakeCompletions(
            set(), calls, errors={"gemini-2.5-flash": server_error()}
        ))

        response = await bot.chat_completion(
            client, model=bot.AI_MODEL, messages=[{"role": "user", "content": "안녕"}]
        )
        self.assertEqual(calls, ["gemini-2.5-flash", "gemini-3.5-flash-lite"])
        self.assertIn("gemini-3.5-flash-lite", response.choices[0].message.content)

    async def test_503_each_model_in_turn_falls_back(self):
        """3.8-flash 503 → 2.5-flash 도 503 → 3.5-flash-lite 에서 성공."""
        calls: list[str] = []
        client = FakeClient(FakeCompletions(
            set(), calls,
            errors={"gemini-2.5-flash": server_error(), "gemini-3.5-flash-lite": server_error(502)},
        ))

        response = await bot.chat_completion(
            client, model=bot.AI_MODEL, messages=[{"role": "user", "content": "안녕"}]
        )
        self.assertEqual(calls, ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"])
        self.assertIn("gemini-2.5-flash-lite", response.choices[0].message.content)

    # --- 6. .env 기본값: gemini-3.8-flash 503 → 2.5-flash → 3.5-flash-lite ---
    async def test_default_order_goes_25_flash_then_35_lite(self):
        bot.AI_MODEL = "gemini-3.8-flash"
        bot.AI_FALLBACK_MODELS = [
            n.strip() for n in bot.DEFAULT_FALLBACK_MODELS.split(",") if n.strip()
        ]
        calls: list[str] = []
        client = FakeClient(FakeCompletions(
            set(), calls, errors={"gemini-3.8-flash": server_error()}
        ))

        response = await bot.chat_completion(
            client, model=bot.AI_MODEL, messages=[{"role": "user", "content": "안녕"}]
        )
        self.assertEqual(calls[0], "gemini-3.8-flash")
        self.assertEqual(calls[1], "gemini-2.5-flash")
        self.assertIn("gemini-2.5-flash", response.choices[0].message.content)

    def test_default_fallback_list_puts_25_flash_first(self):
        names = [n.strip() for n in bot.DEFAULT_FALLBACK_MODELS.split(",") if n.strip()]
        self.assertEqual(names[0], "gemini-2.5-flash")
        self.assertEqual(names[1], "gemini-3.5-flash-lite")
        # .env 에 예전 목록이 적혀 있어도 2.5-flash 가 맨 앞에 옵니다.
        parsed = bot._parse_fallback_models("gemini-3.5-flash-lite,gemini-2.5-flash-lite")
        self.assertEqual(parsed, ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"])
        self.assertEqual(bot._parse_fallback_models("")[0], "gemini-2.5-flash")

    # --- 7. 404(모델 미지원)도 다음 모델로 ----------------------------
    async def test_404_model_not_found_falls_back(self):
        calls: list[str] = []
        client = FakeClient(FakeCompletions(
            set(), calls, errors={"gemini-2.5-flash": not_found_error()}
        ))

        response = await bot.chat_completion(
            client, model=bot.AI_MODEL, messages=[{"role": "user", "content": "안녕"}]
        )
        self.assertEqual(calls, ["gemini-2.5-flash", "gemini-3.5-flash-lite"])
        self.assertIn("gemini-3.5-flash-lite", response.choices[0].message.content)

    async def test_all_404_does_not_repeat_round(self):
        """전부 404 면 2초 뒤 한 바퀴 더 돌지 않고 바로 알립니다(불필요한 호출 방지)."""
        calls: list[str] = []
        errors = {name: not_found_error(name) for name in
                  ("gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite")}
        client = FakeClient(FakeCompletions(set(), calls, errors=errors))

        with self.assertRaises(Exception):
            await bot.chat_completion(client, model=bot.AI_MODEL,
                                      messages=[{"role": "user", "content": "안녕"}])
        self.assertEqual(len(calls), 3, calls)

    # --- 8. 400 은 우회하지 않는다 ----------------------------------
    async def test_400_bad_request_is_not_retried(self):
        calls: list[str] = []
        bad = RuntimeError("Error code: 400 - invalid request")
        client = FakeClient(FakeCompletions(set(), calls, errors={"gemini-2.5-flash": bad}))

        with self.assertRaises(Exception) as ctx:
            await bot.chat_completion(client, model=bot.AI_MODEL,
                                      messages=[{"role": "user", "content": "안녕"}])
        self.assertIn("400", str(ctx.exception))
        self.assertEqual(calls, ["gemini-2.5-flash"])
        self.assertFalse(bot.is_retryable_model_error(bad))

    # --- 9. 전부 503 → 안내 문구로 깔끔히 -----------------------------
    async def test_all_models_503_returns_server_busy_message(self):
        calls: list[str] = []
        errors = {name: server_error() for name in
                  ("gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite")}
        client = FakeClient(FakeCompletions(set(), calls, errors=errors))
        bot.get_client = lambda: client

        answer = await bot.ask_ai(555, "오늘 뭐 해?")

        self.assertEqual(answer, bot.SERVER_BUSY_MESSAGE)
        self.assertIn("과부하", answer)
        self.assertEqual(len(calls), 6, calls)

    # --- 10. 오류 판별 함수 ------------------------------------------
    def test_is_retryable_model_error(self):
        self.assertTrue(bot.is_retryable_model_error(rate_limit_error()))
        self.assertTrue(bot.is_retryable_model_error(server_error(503)))
        self.assertTrue(bot.is_retryable_model_error(server_error(500)))
        self.assertTrue(bot.is_retryable_model_error(server_error(502)))
        self.assertTrue(bot.is_retryable_model_error(server_error(504)))
        self.assertTrue(bot.is_retryable_model_error(not_found_error()))
        self.assertTrue(bot.is_retryable_model_error(RuntimeError("Error code: 503 - overloaded")))
        self.assertTrue(bot.is_retryable_model_error(RuntimeError("503 Service Unavailable")))
        self.assertTrue(bot.is_retryable_model_error(RuntimeError("model_not_found: gemini-9")))
        self.assertFalse(bot.is_retryable_model_error(RuntimeError("Error code: 400 - bad request")))
        self.assertFalse(bot.is_retryable_model_error(RuntimeError("401 invalid api key")))
        self.assertFalse(bot.is_retryable_model_error(RuntimeError("invalid api key 401")))

    def test_is_server_busy_error(self):
        self.assertTrue(bot.is_server_busy_error(server_error(503)))
        self.assertTrue(bot.is_server_busy_error(RuntimeError("InternalServerError: Error code: 503")))
        self.assertTrue(bot.is_server_busy_error(RuntimeError("The model is overloaded")))
        self.assertFalse(bot.is_server_busy_error(rate_limit_error()))
        self.assertFalse(bot.is_server_busy_error(RuntimeError("Error code: 400")))

    def test_friendly_error_503_is_korean_guidance(self):
        text = bot.friendly_error(server_error())
        self.assertEqual(text, bot.SERVER_BUSY_MESSAGE)
        self.assertNotIn("InternalServerError", text)


if __name__ == "__main__":
    unittest.main()
