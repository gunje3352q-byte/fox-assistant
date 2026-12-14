#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cloudflare Workers AI 이미지 생성 연동 테스트 (네트워크 없이 MockTransport).

확인하는 것
  1) CLOUDFLARE_ACCOUNT_ID·CLOUDFLARE_API_TOKEN 이 있으면 Cloudflare 를 먼저 부르는지
  2) JSON(base64) 응답과 이미지 원본(바이너리) 응답을 모두 파일로 저장하는지
  3) 모델에 맞는 요청 본문(prompt·steps / width·height)을 보내는지
  4) 키가 없으면 기존 무료 Pollinations 경로를 쓰는지
  5) Cloudflare 가 실패하면 무료 경로로 자동 대체하고 그 사실을 알려 주는지

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_cf.db")
# .env 에 실제 Cloudflare 키가 있어도 테스트가 흔들리지 않게 비웁니다(테스트에서 직접 채웁니다).
os.environ.pop("CLOUDFLARE_ACCOUNT_ID", None)
os.environ.pop("CLOUDFLARE_API_TOKEN", None)
os.environ.pop("CLOUDFLARE_IMAGE_MODEL", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

import bot  # noqa: E402

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 5000
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 5000
FLUX = "@cf/black-forest-labs/flux-1-schnell"


class CloudflarePayloadTest(unittest.TestCase):
    def test_flux_gets_steps_only(self):
        payload, honored = bot.cloudflare_image_payload("a fox", "portrait", FLUX)
        self.assertEqual(payload, {"prompt": "a fox", "steps": 4})
        self.assertFalse(honored)

    def test_stable_diffusion_gets_width_and_height(self):
        model = "@cf/stabilityai/stable-diffusion-xl-base-1.0"
        payload, honored = bot.cloudflare_image_payload("a fox", "portrait", model)
        self.assertEqual(payload["width"], 768)
        self.assertEqual(payload["height"], 1024)
        self.assertTrue(honored)

        payload, _ = bot.cloudflare_image_payload("a fox", "landscape", model)
        self.assertEqual((payload["width"], payload["height"]), (1024, 768))

    def test_square_is_1024(self):
        model = "@cf/stabilityai/stable-diffusion-xl-base-1.0"
        payload, _ = bot.cloudflare_image_payload("a fox", "square", model)
        self.assertEqual((payload["width"], payload["height"]), (1024, 1024))

    def test_endpoint_uses_account_and_model(self):
        old = (bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_IMAGE_MODEL)
        bot.CLOUDFLARE_ACCOUNT_ID = "acc-123"
        bot.CLOUDFLARE_IMAGE_MODEL = FLUX
        try:
            url = bot.cloudflare_image_url()
            self.assertIn("/accounts/acc-123/ai/run/", url)
            self.assertTrue(url.endswith("/" + FLUX))
        finally:
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_IMAGE_MODEL = old

    def test_ready_only_with_both_keys(self):
        old = (bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN)
        try:
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN = "acc", "tok"
            self.assertTrue(bot.cloudflare_image_ready())
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN = "acc", ""
            self.assertFalse(bot.cloudflare_image_ready())
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN = "", "tok"
            self.assertFalse(bot.cloudflare_image_ready())
        finally:
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN = old


class CloudflareGenerateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (
            bot.IMAGE_DIR, bot.CF_IMAGE_TRANSPORT, bot.IMAGE_TRANSPORT,
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN, bot.CLOUDFLARE_IMAGE_MODEL,
        )
        bot.IMAGE_DIR = Path(self.tmp.name) / "generated_images"
        bot.CLOUDFLARE_ACCOUNT_ID = "acc-123"
        bot.CLOUDFLARE_API_TOKEN = "token-abc"
        bot.CLOUDFLARE_IMAGE_MODEL = FLUX
        self.cf_requests: list[httpx.Request] = []
        self.pollinations_requests: list[httpx.Request] = []

    def tearDown(self):
        (
            bot.IMAGE_DIR, bot.CF_IMAGE_TRANSPORT, bot.IMAGE_TRANSPORT,
            bot.CLOUDFLARE_ACCOUNT_ID, bot.CLOUDFLARE_API_TOKEN, bot.CLOUDFLARE_IMAGE_MODEL,
        ) = self.old
        bot.CF_IMAGE_TRANSPORT = None
        bot.IMAGE_TRANSPORT = None
        self.tmp.cleanup()

    def mock_cloudflare(self, handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            self.cf_requests.append(request)
            return handler(request)

        bot.CF_IMAGE_TRANSPORT = httpx.MockTransport(wrapped)

    def mock_pollinations(self, handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            self.pollinations_requests.append(request)
            return handler(request)

        bot.IMAGE_TRANSPORT = httpx.MockTransport(wrapped)

    async def test_json_base64_is_saved(self):
        encoded = base64.b64encode(PNG_BYTES).decode("ascii")

        def handler(request):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps({"result": {"image": encoded}, "success": True}).encode(),
            )

        self.mock_cloudflare(handler)
        result = await bot.generate_image("a cute orange fox in snow", "portrait")

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], "cloudflare")
        path = Path(result["path"])
        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".png")
        self.assertEqual(path.read_bytes(), PNG_BYTES)
        self.assertEqual(self.pollinations_requests, [])

        request = self.cf_requests[0]
        self.assertEqual(request.method, "POST")
        self.assertIn("/accounts/acc-123/ai/run/", str(request.url))
        self.assertEqual(request.headers.get("Authorization"), "Bearer token-abc")
        payload = json.loads(request.content.decode())
        self.assertEqual(payload["prompt"], "a cute orange fox in snow")
        self.assertEqual(payload["steps"], 4)
        self.assertIn("notice", result)  # flux 는 비율 지정 불가 안내

    async def test_data_url_prefix_is_stripped(self):
        encoded = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")

        def handler(request):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps({"result": {"image": encoded}}).encode(),
            )

        self.mock_cloudflare(handler)
        result = await bot.generate_image("fox", "square")
        self.assertTrue(result["ok"], result)
        self.assertEqual(Path(result["path"]).read_bytes(), PNG_BYTES)

    async def test_binary_response_is_saved(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)

        self.mock_cloudflare(handler)
        result = await bot.generate_image("fox", "landscape")

        self.assertTrue(result["ok"], result)
        path = Path(result["path"])
        self.assertEqual(path.suffix, ".jpg")
        self.assertEqual(path.read_bytes(), JPEG_BYTES)
        self.assertEqual(self.pollinations_requests, [])

    async def test_no_keys_uses_pollinations(self):
        bot.CLOUDFLARE_ACCOUNT_ID = ""
        bot.CLOUDFLARE_API_TOKEN = ""
        self.mock_cloudflare(lambda request: httpx.Response(500))
        self.mock_pollinations(
            lambda request: httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)
        )

        result = await bot.generate_image("a fox in snow", "square")

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], "pollinations")
        self.assertEqual(self.cf_requests, [])
        self.assertEqual(len(self.pollinations_requests), 1)
        self.assertIn("image.pollinations.ai", str(self.pollinations_requests[0].url))

    async def test_cloudflare_failure_falls_back(self):
        def fail(request):
            return httpx.Response(
                500,
                headers={"content-type": "application/json"},
                content=json.dumps({"success": False, "errors": [{"message": "boom"}]}).encode(),
            )

        self.mock_cloudflare(fail)
        self.mock_pollinations(
            lambda request: httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)
        )

        result = await bot.generate_image("a fox", "square")

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], "pollinations")
        self.assertIn("Cloudflare", result.get("fallback_note", ""))
        self.assertTrue(Path(result["path"]).exists())

    async def test_cloudflare_and_free_failure_reports_both(self):
        self.mock_cloudflare(
            lambda request: httpx.Response(
                500,
                headers={"content-type": "application/json"},
                content=json.dumps({"success": False, "errors": [{"message": "boom"}]}).encode(),
            )
        )
        self.mock_pollinations(lambda request: httpx.Response(503, content=b"nope"))

        result = await bot.generate_image("a fox", "square")

        self.assertFalse(result["ok"])
        self.assertIn("Cloudflare", result["message"])
        self.assertIn("무료 서버", result["message"])

    async def test_bad_token_message(self):
        self.mock_cloudflare(lambda request: httpx.Response(401, content=b'{"success":false}'))
        self.mock_pollinations(
            lambda request: httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG_BYTES)
        )

        result = await bot.generate_image("a fox", "square")

        # 토큰이 틀려도 사용자에게는 그림이 나가고, 실패 이유는 로그·대체 안내로 남습니다
        self.assertTrue(result["ok"], result)
        self.assertIn("Cloudflare", result.get("fallback_note", ""))

    async def test_stable_diffusion_sends_size(self):
        bot.CLOUDFLARE_IMAGE_MODEL = "@cf/stabilityai/stable-diffusion-xl-base-1.0"
        encoded = base64.b64encode(PNG_BYTES).decode("ascii")

        def handler(request):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps({"result": {"image": encoded}}).encode(),
            )

        self.mock_cloudflare(handler)
        result = await bot.generate_image("a fox", "portrait")

        self.assertTrue(result["ok"], result)
        payload = json.loads(self.cf_requests[0].content.decode())
        self.assertEqual((payload["width"], payload["height"]), (768, 1024))
        self.assertNotIn("notice", result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
