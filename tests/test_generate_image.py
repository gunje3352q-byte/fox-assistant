#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""generate_image 도구 단위 테스트 (네트워크 없이 MockTransport 로 확인).

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_img.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

import bot  # noqa: E402

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 5000  # 5004바이트 (1000 초과)


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


class ImageSizeTest(unittest.TestCase):
    def test_known_aspects(self):
        self.assertEqual(bot.image_size("square"), (768, 768))
        self.assertEqual(bot.image_size("portrait"), (576, 768))
        self.assertEqual(bot.image_size("landscape"), (768, 576))

    def test_unknown_aspect_falls_back_to_square(self):
        self.assertEqual(bot.image_size("wide"), (768, 768))
        self.assertEqual(bot.image_size(None), (768, 768))

    def test_prompt_is_cleaned_and_trimmed(self):
        self.assertEqual(bot._normalize_image_prompt("  a  fox\n in   snow "), "a fox in snow")
        self.assertEqual(len(bot._normalize_image_prompt("word " * 300)), 599)


class GenerateImageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dirs = (bot.IMAGE_DIR, bot.IMAGE_TRANSPORT, bot.IMAGE_API_ENDPOINT)
        bot.IMAGE_DIR = Path(self.tmp.name) / "generated_images"
        self.requests: list[httpx.Request] = []

    def tearDown(self):
        bot.IMAGE_DIR, bot.IMAGE_TRANSPORT, bot.IMAGE_API_ENDPOINT = self.old_dirs
        self.tmp.cleanup()

    def use(self, handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        bot.IMAGE_TRANSPORT = _transport(wrapped)

    async def test_success_saves_jpeg(self):
        def handler(request):
            return httpx.Response(
                200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES
            )

        self.use(handler)
        result = await bot.generate_image("a cute orange fox in snow", "square")

        self.assertTrue(result["ok"], result)
        path = Path(result["path"])
        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".jpg")
        self.assertEqual(path.parent, bot.IMAGE_DIR)
        self.assertEqual(path.read_bytes(), JPEG_BYTES)
        self.assertEqual((result["width"], result["height"]), (768, 768))
        self.assertGreaterEqual(result["size_kb"], 4)

        req = self.requests[0]
        params = req.url.params
        self.assertEqual(params["width"], "768")
        self.assertEqual(params["height"], "768")
        self.assertEqual(params["safe"], "false")
        self.assertTrue(params["seed"].isdigit())
        self.assertGreater(int(params["seed"]), 0)
        self.assertIn("a%20cute%20orange%20fox%20in%20snow", str(req.url))
        self.assertIn("my-ai-assistant", req.headers.get("User-Agent", ""))
        self.assertEqual(req.headers.get("Accept"), "image/*")

    async def test_portrait_sends_576x768(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)

        self.use(handler)
        result = await bot.generate_image("winter camping at night", "portrait")

        self.assertTrue(result["ok"], result)
        self.assertEqual((result["width"], result["height"]), (576, 768))
        self.assertEqual(self.requests[0].url.params["width"], "576")
        self.assertEqual(self.requests[0].url.params["height"], "768")

    async def test_png_is_saved_with_png_extension(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 4000

        def handler(request):
            return httpx.Response(200, headers={"content-type": "image/png"}, content=png)

        self.use(handler)
        result = await bot.generate_image("fox logo", "landscape")
        self.assertEqual(Path(result["path"]).suffix, ".png")

    async def test_402_short_wait_retries_once_then_succeeds(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(402, headers={"Retry-After": "2", "content-type": "application/json"})
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)

        sleeps: list[float] = []
        real_sleep = asyncio.sleep

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            await real_sleep(0)

        self.use(handler)
        original = asyncio.sleep
        asyncio.sleep = fake_sleep
        try:
            result = await bot.generate_image("a fox", "square")
        finally:
            asyncio.sleep = original

        self.assertTrue(result["ok"], result)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.requests and len(self.requests), 2)
        self.assertEqual(sleeps, [2.0])
        # 재시도에는 새 seed 가 들어갑니다.
        self.assertNotEqual(
            self.requests[0].url.params["seed"], self.requests[1].url.params["seed"]
        )

    async def test_402_long_wait_tells_user_to_wait(self):
        def handler(request):
            return httpx.Response(
                402,
                headers={"Retry-After": "42", "content-type": "application/json"},
                content=b'{"error":"rate limit"}',
            )

        self.use(handler)
        result = await bot.generate_image("a fox", "square")

        self.assertFalse(result["ok"])
        self.assertEqual(len(self.requests), 1)  # 기다리지 않고 바로 안내
        self.assertEqual(result["retry_after"], 42.0)
        self.assertIn("42초 뒤에 다시 시도", result["message"])
        self.assertIn("45초에 1장", result["message"])

    async def test_402_placeholder_image_is_not_accepted_as_success(self):
        def handler(request):
            # 무료 한도 초과 시 서버가 "Free limit reached" 안내 그림(JPEG)을 402 로 보냅니다.
            return httpx.Response(
                402, headers={"Retry-After": "38", "content-type": "image/jpeg"}, content=JPEG_BYTES
            )

        self.use(handler)
        result = await bot.generate_image("a fox", "square")

        self.assertFalse(result["ok"])
        self.assertIn("38초 뒤에 다시 시도", result["message"])
        self.assertFalse(bot.IMAGE_DIR.exists() and any(bot.IMAGE_DIR.iterdir()))

    async def test_429_without_retry_after_retries_then_reports(self):
        def handler(request):
            return httpx.Response(429, content=b"too many")

        self.use(handler)
        result = await bot.generate_image("a fox", "square")

        self.assertFalse(result["ok"])
        self.assertEqual(len(self.requests), 2)  # 기본 5초는 짧아서 한 번 더 시도
        self.assertIn("다시", result["message"])

    async def test_non_image_response_is_rejected(self):
        def handler(request):
            return httpx.Response(
                200, headers={"content-type": "application/json"}, content=b"x" * 4000
            )

        self.use(handler)
        result = await bot.generate_image("a fox", "square")

        self.assertFalse(result["ok"])
        self.assertIn("이미지 대신", result["message"])
        self.assertFalse(bot.IMAGE_DIR.exists() and any(bot.IMAGE_DIR.iterdir()))

    async def test_too_small_image_is_rejected(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8\xff" + b"0" * 200)

        self.use(handler)
        result = await bot.generate_image("a fox", "square")
        self.assertFalse(result["ok"])

    async def test_http_error_is_reported(self):
        def handler(request):
            return httpx.Response(503, content=b"down")

        self.use(handler)
        result = await bot.generate_image("a fox", "square")
        self.assertFalse(result["ok"])
        self.assertIn("503", result["message"])

    async def test_network_error_is_reported(self):
        def handler(request):
            raise httpx.ConnectError("boom", request=request)

        self.use(handler)
        result = await bot.generate_image("a fox", "square")
        self.assertFalse(result["ok"])
        self.assertIn("연결하지 못했어요", result["message"])

    async def test_empty_prompt_makes_no_request(self):
        self.use(lambda request: httpx.Response(200, content=JPEG_BYTES))
        result = await bot.generate_image("   ", "square")
        self.assertFalse(result["ok"])
        self.assertEqual(self.requests, [])


class ToolWrapperTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (bot.IMAGE_DIR, bot.IMAGE_TRANSPORT, bot.RUNTIME_BOT, bot.send_photo_preview)
        bot.IMAGE_DIR = Path(self.tmp.name) / "generated_images"
        self.sent: list[tuple[Path, str]] = []
        self.action = []

        async def fake_send_photo(chat_id, path, caption=""):
            self.sent.append((Path(path), caption))
            return True

        async def fake_action(chat_id, action=None):
            self.action.append(action)

        bot.send_photo_preview = fake_send_photo
        bot._show_action = fake_action
        bot.IMAGE_TRANSPORT = _transport(
            lambda request: httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)
        )

    def tearDown(self):
        bot.IMAGE_DIR, bot.IMAGE_TRANSPORT, bot.RUNTIME_BOT, bot.send_photo_preview = self.old
        self.tmp.cleanup()

    async def test_tool_sends_photo_and_returns_short_text(self):
        text = await bot.tool_generate_image(
            42, {"prompt": "a fox holding a shopping box", "aspect": "portrait"}
        )
        self.assertIn("이미지를 만들었습니다", text)
        self.assertIn("576x768", text)
        self.assertIn("사진도 보냈습니다", text)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("a fox holding a shopping box", self.sent[0][1])
        self.assertEqual(self.action[0].value, "upload_photo")

    async def test_tool_requires_prompt(self):
        text = await bot.tool_generate_image(42, {})
        self.assertIn("무엇을 만들지", text)
        self.assertEqual(self.sent, [])

    async def test_tool_reports_rate_limit_as_is(self):
        bot.IMAGE_TRANSPORT = _transport(
            lambda request: httpx.Response(429, headers={"Retry-After": "38"}, content=b"{}")
        )
        text = await bot.tool_generate_image(42, {"prompt": "a fox"})
        self.assertIn("38초 뒤에 다시 시도", text)


class ToolSchemaTest(unittest.TestCase):
    def test_generate_image_is_registered(self):
        names = [tool["function"]["name"] for tool in bot.TOOLS]
        self.assertIn("generate_image", names)

        spec = next(t for t in bot.TOOLS if t["function"]["name"] == "generate_image")
        params = spec["function"]["parameters"]
        self.assertEqual(params["required"], ["prompt"])
        self.assertEqual(params["properties"]["prompt"]["type"], "string")
        self.assertIn("영어", params["properties"]["prompt"]["description"])
        self.assertIn("번역", params["properties"]["prompt"]["description"])
        self.assertEqual(
            params["properties"]["aspect"]["enum"], ["square", "portrait", "landscape"]
        )

    def test_guide_and_persona_mention_the_tool(self):
        self.assertIn("generate_image", bot.system_prompt())
        self.assertIn("이미지", bot.load_persona())


if __name__ == "__main__":
    unittest.main(verbosity=2)
