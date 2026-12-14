#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""성격 파일(persona.txt) 스스로 다듬기 도구 단위 테스트.

확인하는 것
  1) read_persona 로 지금 persona.txt 내용을 그대로 읽는지
  2) update_persona 가 저장 전 기존 내용을 data/persona_backups 에 백업하는지
  3) 빈 글·너무 짧은 글은 거절하고 파일을 그대로 두는지
  4) 저장한 말투가 다음 답변(system_prompt)부터 바로 반영되는지
  5) 백업 파일이 계속 쌓여도 이름이 겹치지 않는지

실행:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_persona.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402

OLD_PERSONA = """# 여우비서 성격 파일
당신의 이름은 여우비서입니다. 홍길동님의 개인 비서예요.
- 친근한 존댓말로 짧게 답합니다.
"""


class PersonaToolTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {
            "PERSONA_PATH": bot.PERSONA_PATH,
            "PERSONA_BACKUP_DIR": bot.PERSONA_BACKUP_DIR,
        }
        bot.PERSONA_PATH = Path(self.tmp.name) / "persona.txt"
        bot.PERSONA_BACKUP_DIR = Path(self.tmp.name) / "data" / "persona_backups"
        bot.PERSONA_PATH.write_text(OLD_PERSONA, encoding="utf-8")

    def tearDown(self) -> None:
        bot.PERSONA_PATH = self.old["PERSONA_PATH"]
        bot.PERSONA_BACKUP_DIR = self.old["PERSONA_BACKUP_DIR"]
        self.tmp.cleanup()

    # --- 1. 읽기 ---------------------------------------------------------
    async def test_read_persona_returns_current_text(self):
        text = await bot.tool_read_persona(1, {})
        self.assertIn("여우비서", text)
        self.assertIn("친근한 존댓말", text)

    # --- 2. 백업 + 저장 ---------------------------------------------------
    async def test_update_persona_backs_up_and_saves(self):
        new_text = (
            "당신의 이름은 여우비서입니다. 홍길동님의 개인 비서예요.\n"
            "- 반말 대신 다정한 존댓말로, 한두 문장으로 짧게 답합니다.\n"
            "- 홍길동님을 '사장님'이라고 부릅니다.\n"
        )
        result = await bot.tool_update_persona(1, {"new_text": new_text, "reason": "말투 바꿈"})

        saved = bot.PERSONA_PATH.read_text(encoding="utf-8")
        self.assertIn("사장님", saved)
        self.assertIn("말투 바꿈", result)

        backups = sorted(bot.PERSONA_BACKUP_DIR.glob("persona_*.txt"))
        self.assertEqual(len(backups), 1, backups)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), OLD_PERSONA)

    # --- 3. 빈 글·짧은 글 거절 -------------------------------------------
    async def test_update_persona_rejects_blank_and_short(self):
        before = bot.PERSONA_PATH.read_text(encoding="utf-8")
        for bad in ("", "   ", "# 주석만 있음", "짧음"):
            result = await bot.tool_update_persona(1, {"new_text": bad})
            self.assertIn("저장하지 않았습니다", result, bad)
            self.assertEqual(bot.PERSONA_PATH.read_text(encoding="utf-8"), before)
        self.assertEqual(list(bot.PERSONA_BACKUP_DIR.glob("persona_*.txt")), [])

    # --- 4. 저장한 말투가 바로 반영 ---------------------------------------
    async def test_update_persona_applies_immediately(self):
        self.assertNotIn("반말로 답해도 좋아요", bot.system_prompt())
        new_text = (
            "당신의 이름은 여우비서입니다. 홍길동님의 개인 비서예요.\n"
            "- 홍길동님과는 반말로 답해도 좋아요.\n"
            "- 답은 한 문장으로 아주 짧게.\n"
        )
        await bot.tool_update_persona(1, {"new_text": new_text})

        prompt = bot.system_prompt()          # 다음 답변에 쓰이는 시스템 프롬프트
        self.assertIn("반말로 답해도 좋아요", prompt)
        self.assertNotIn("친근한 존댓말", prompt)

    # --- 5. 같은 초에 두 번 저장해도 백업이 겹치지 않는다 ------------------
    async def test_backups_do_not_overwrite_each_other(self):
        await bot.tool_update_persona(1, {"new_text": "첫 번째로 고친 성격 글입니다. 반말로 답해요."})
        await bot.tool_update_persona(1, {"new_text": "두 번째로 고친 성격 글입니다. 존댓말로 답해요."})
        backups = sorted(bot.PERSONA_BACKUP_DIR.glob("persona_*.txt"))
        self.assertEqual(len(backups), 2, backups)

    # --- 6. 다른 파일은 건드리지 않는다 -----------------------------------
    async def test_update_persona_only_writes_persona_file(self):
        await bot.tool_update_persona(1, {"new_text": "새 성격 글입니다. 아주 다정하게 답해 주세요."})
        outside = {
            p.name for p in Path(self.tmp.name).rglob("*")
            if p.is_file() and bot.PERSONA_BACKUP_DIR not in p.parents
        }
        self.assertEqual(outside, {"persona.txt"})


if __name__ == "__main__":
    unittest.main()
