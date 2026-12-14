#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🎬 shorts_maker.py — 유튜브 쇼츠(1080x1920 세로 MP4) 제작 모듈

두 가지 방식으로 쇼츠를 만듭니다.

  1) 카드 슬라이드형  : 제목 + 핵심 포인트 3~4장을 Pillow 로 그려서
                       줌/페이드 모션과 배경음을 입힌 15~18초 MP4
  2) 사진·영상 기반형 : 텔레그램으로 받은 사진/짧은 영상을 1080x1920 세로로
                       맞추고 한글 자막과 배경음을 얹은 12~20초 MP4
  3) 사진 슬라이드쇼형 : 사진을 여러 장 받으면 한 화면에 구겨 넣지 않고
                       한 장씩 순서대로 넘어가는 15~22초 MP4

ffmpeg 은 imageio-ffmpeg 가 들고 있는 실행 파일을 그대로 씁니다.
(윈도우에 ffmpeg.exe 를 따로 설치하거나 PATH 를 건드릴 필요 없음)

파이썬에서 쓰기:
    import shorts_maker
    result = shorts_maker.create_short(
        topic="겨울 캠핑 꿀팁",
        points=["보온 옷: 겹겹이 입기", "장작: 마른 것 2배로", "물: 밤에 실내로"],
    )
    print(result["path"])

명령창에서 쓰기:
    python shorts_maker.py --topic "겨울 캠핑 꿀팁" --point "보온 옷: 겹겹이 입기" ...
    python shorts_maker.py --from-photo data/media/last_photo.jpg --caption "이렇게 하면 돼요"
    python shorts_maker.py --from-photos a.jpg b.jpg c.jpg --caption "오늘 하루"
    python shorts_maker.py --selftest
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
except Exception as _pil_exc:  # pragma: no cover - 설치 안내용
    raise SystemExit(
        "Pillow(PIL) 가 설치되어 있지 않습니다. 폴더에서 아래를 실행해 주세요.\n"
        "  pip install -r requirements.txt\n"
        f"(원래 오류: {_pil_exc})"
    )

# ---------------------------------------------------------------------------
# 0. 기본 경로 · 규격
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MEDIA_DIR = DATA_DIR / "media"
SHORTS_DIR = DATA_DIR / "shorts"

LOG = logging.getLogger("shorts")
_FONT_WARNED = False

OUT_W, OUT_H = 1080, 1920          # 유튜브 쇼츠 표준 세로 크기
RENDER_SCALE = 2                   # 카드 그림을 2배(2160x3840)로 그려 글자를 선명하게
CARD_W, CARD_H = OUT_W * RENDER_SCALE, OUT_H * RENDER_SCALE
FPS = 30

SAFE_TOP = 210                     # 위쪽 안전 여백(1배 기준, 쇼츠 상단 UI 가림 방지)
SAFE_BOTTOM = 330                  # 아래쪽 안전 여백(제목·채널명·버튼 가림 방지)
MARGIN = 96

XFADE = 0.45                       # 카드 사이 크로스페이드 길이(초)

MAX_TOTAL = 60.0                   # 한 편 최대 길이(초)

# 사진 여러 장을 한 장씩 넘기는 슬라이드쇼 (전체 15~22초 안팎)
SLIDESHOW_TARGET = 17.0            # 자동으로 정할 때 목표 길이(초)
SLIDESHOW_MIN_SLIDE = 2.2          # 장당 최소 노출(초)
SLIDESHOW_MAX_SLIDE = 4.0          # 장당 최대 노출(초)
SLIDESHOW_XFADE = 0.4              # 장 사이 부드러운 전환(초)


class ShortsError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


def ensure_dirs() -> None:
    for path in (DATA_DIR, MEDIA_DIR, SHORTS_DIR):
        path.mkdir(parents=True, exist_ok=True)


def timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def clips_dir(create: bool = True) -> Path:
    path = SHORTS_DIR / datetime.now().strftime("%Y-%m")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# 1. ffmpeg 실행 파일 찾기 (imageio-ffmpeg 내장 바이너리)
# ---------------------------------------------------------------------------

_FFMPEG_CACHE: str | None = None


def get_ffmpeg() -> str:
    """imageio-ffmpeg 가 제공하는 ffmpeg 실행 파일 경로. 없으면 친절한 오류."""
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE:
        return _FFMPEG_CACHE

    env_path = (os.getenv("FFMPEG_PATH") or "").strip()
    if env_path and Path(env_path).exists():
        _FFMPEG_CACHE = env_path
        return _FFMPEG_CACHE

    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            _FFMPEG_CACHE = exe
            return _FFMPEG_CACHE
    except Exception as exc:
        raise ShortsError(
            "ffmpeg 을 찾지 못했습니다. 폴더에서 아래 명령을 한 번 실행해 주세요.\n"
            "  pip install -r requirements.txt\n"
            "(imageio-ffmpeg 가 ffmpeg 실행 파일을 함께 설치합니다. "
            f"원래 오류: {type(exc).__name__} {exc})"
        ) from exc

    raise ShortsError(
        "ffmpeg 실행 파일을 찾지 못했습니다. pip install imageio-ffmpeg 를 실행한 뒤 다시 시도해 주세요."
    )


def run_ffmpeg(args: Sequence[str], what: str = "영상 만들기") -> None:
    exe = get_ffmpeg()
    cmd = [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError as exc:
        raise ShortsError("ffmpeg 을 실행하지 못했습니다. pip install -r requirements.txt 후 다시 시도해 주세요.") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-12:]
        raise ShortsError(f"{what} 중 ffmpeg 오류가 났습니다.\n" + "\n".join(tail))


# ---------------------------------------------------------------------------
# 2. 한글 폰트 자동 찾기
# ---------------------------------------------------------------------------

_FONT_ENV_REGULAR = ("SHORTS_FONT", "FONT_PATH")
_FONT_ENV_BOLD = ("SHORTS_FONT_BOLD",)

_REGULAR_CANDIDATES = [
    r"C:\Windows\Fonts\malgun.ttf",
    r"C:\Windows\Fonts\gulim.ttc",
    r"C:\Windows\Fonts\batang.ttc",
    r"C:\Windows\Fonts\NanumGothic.ttf",
    r"C:\Windows\Fonts\NanumBarunGothic.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumBarunGothic.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/opentype/noto/NotoSansKR-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansKR-Regular.ttf",
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
    "/usr/local/share/fonts/NotoSansCJKkr-Regular.otf",
]

_BOLD_CANDIDATES = [
    r"C:\Windows\Fonts\malgunbd.ttf",
    r"C:\Windows\Fonts\NanumGothicBold.ttf",
    r"C:\Windows\Fonts\NanumBarunGothicBold.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/truetype/nanum/NanumBarunGothicBold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Bold.otf",
    "/usr/share/fonts/opentype/noto/NotoSansKR-Bold.otf",
    "/usr/share/fonts/truetype/noto/NotoSansKR-Bold.ttf",
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Bold.otf",
]

_SEARCH_DIRS = [
    r"C:\Windows\Fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    str(Path.home() / ".fonts"),
    str(Path.home() / "Library" / "Fonts"),
    "/System/Library/Fonts",
    "/Library/Fonts",
]

_KOREAN_HINTS = ("malgun", "gulim", "nanum", "notosanscjk", "notosanskr", "notosans-kr",
                 "applesdgothic", "applegothic", "pretendard", "ibmplexsanskr")

_FONT_CACHE: dict[bool, str | None] = {}


def _scan_fonts(bold: bool) -> str | None:
    keywords = ("bold", "bd", "black", "heavy") if bold else ("regular", "medium", "light")
    found: list[str] = []
    for root in _SEARCH_DIRS:
        base = Path(root)
        if not base.exists():
            continue
        try:
            for entry in base.rglob("*"):
                if not entry.is_file():
                    continue
                low = entry.name.lower()
                if not low.endswith((".ttf", ".otf", ".ttc")):
                    continue
                if not any(h in low for h in _KOREAN_HINTS):
                    continue
                if bold and not any(k in low for k in keywords):
                    continue
                if not bold and any(k in low for k in ("bold", "black", "heavy")):
                    continue
                found.append(str(entry))
                if len(found) >= 20:
                    break
        except (PermissionError, OSError):
            continue
        if len(found) >= 20:
            break
    return found[0] if found else None


def find_font(bold: bool = False) -> str | None:
    """맑은 고딕 → 나눔고딕 → Noto Sans CJK 순으로 한글 폰트를 찾습니다."""
    if bold in _FONT_CACHE:
        return _FONT_CACHE[bold]

    for env_name in (_FONT_ENV_BOLD if bold else _FONT_ENV_REGULAR):
        value = (os.getenv(env_name) or "").strip()
        if value and Path(value).exists():
            _FONT_CACHE[bold] = value
            return value

    for candidate in (_BOLD_CANDIDATES if bold else _REGULAR_CANDIDATES):
        if Path(candidate).exists():
            _FONT_CACHE[bold] = candidate
            return candidate

    # Bold 를 못 찾으면 Regular 를 굵게 흉내 내서 씁니다.
    if bold:
        regular = find_font(False)
        _FONT_CACHE[bold] = regular
        return regular

    scanned = _scan_fonts(False)
    _FONT_CACHE[bold] = scanned
    return scanned


def _fake_bold(bold: bool) -> bool:
    regular = find_font(False)
    chosen = find_font(bold)
    return bool(bold and chosen and regular and chosen == regular)


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    global _FONT_WARNED
    path = find_font(bold)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    if not _FONT_WARNED:
        _FONT_WARNED = True
        LOG.warning(
            "한글 폰트를 찾지 못했습니다. C:\\Windows\\Fonts\\malgun.ttf 가 있는지 확인하거나 "
            "SHORTS_FONT 환경변수로 폰트 파일 경로를 지정해 주세요. (글자가 네모로 보일 수 있습니다)"
        )
    # 폰트를 전혀 못 찾은 경우: 기본 폰트(한글이 네모로 보일 수 있음)
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


# ---------------------------------------------------------------------------
# 3. 글자 배치 도우미
# ---------------------------------------------------------------------------


def text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> float:
    try:
        return draw.textlength(text, font=font)
    except Exception:
        box = draw.textbbox((0, 0), text, font=font)
        return float(box[2] - box[0])


def _hit_glyph(draw: ImageDraw.ImageDraw, font: ImageFont.FreeTypeFont) -> bool:
    """폰트에 한글이 없으면 글자가 '□'(두부)로 나옵니다. 간단히 확인합니다."""
    try:
        return draw.textlength("한", font=font) > 0
    except Exception:
        return True


_BREAK_AFTER = set(" ,.!?、。·)]}>…")


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont,
              max_width: float) -> list[str]:
    """한글/영어 섞인 문장을 폭에 맞춰 줄바꿈합니다. 단어가 너무 길면 글자 단위로 자릅니다."""
    text = re.sub(r"[ \t]+", " ", (text or "").strip())
    if not text:
        return []
    lines: list[str] = []
    for paragraph in text.split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            if lines:
                lines.append("")
            continue
        line = ""
        for token in re.split(r"(?<= )", paragraph):
            candidate = line + token
            if text_width(draw, candidate.rstrip(), font) <= max_width or not line:
                if text_width(draw, candidate.rstrip(), font) <= max_width:
                    line = candidate
                    continue
                # 한 단어가 줄 폭보다 큼 → 글자 단위로 쪼갬
                piece = ""
                for ch in token:
                    if text_width(draw, piece + ch, font) > max_width and piece:
                        lines.append(piece)
                        piece = ch
                    else:
                        piece += ch
                line = piece
            else:
                lines.append(line.rstrip())
                line = token
        if line.strip():
            lines.append(line.rstrip())
    return lines


def fit_text(draw: ImageDraw.ImageDraw, text: str, max_width: float, max_lines: int,
             max_size: int, min_size: int, bold: bool = False
             ) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """폭과 줄 수에 들어갈 때까지 글자 크기를 줄입니다."""
    size = max_size
    while size >= min_size:
        font = load_font(size, bold)
        lines = wrap_text(draw, text, font, max_width)
        if lines and len(lines) <= max_lines:
            return font, lines
        size -= 4
    font = load_font(min_size, bold)
    lines = wrap_text(draw, text, font, max_width)
    if len(lines) > max_lines:
        # 넘치는 줄은 말줄임표로 자릅니다.
        lines = lines[:max_lines]
        if lines:
            while lines[-1] and text_width(draw, lines[-1] + "…", font) > max_width:
                lines[-1] = lines[-1][:-1]
            lines[-1] = lines[-1] + "…"
    return font, lines


def draw_lines(draw: ImageDraw.ImageDraw, lines: Iterable[str], font: ImageFont.FreeTypeFont,
               fill, x_center: float, y: float, line_height: float, align: str = "center",
               shadow: bool = False, anchor_width: float | None = None) -> float:
    """줄 목록을 그리고 마지막 y 위치를 돌려줍니다."""
    for line in lines:
        if line:
            w = text_width(draw, line, font)
            if align == "center":
                x = x_center - w / 2
            else:
                x = x_center
            if shadow:
                draw.text((x + 2, y + 3), line, font=font, fill=(0, 0, 0, 140))
            draw.text((x, y), line, font=font, fill=fill)
        y += line_height
    return y


def line_height(font: ImageFont.FreeTypeFont, factor: float = 1.32) -> float:
    try:
        ascent, descent = font.getmetrics()
        return (ascent + descent) * factor
    except Exception:
        return font.size * factor


# ---------------------------------------------------------------------------
# 4. 테마(색감)
# ---------------------------------------------------------------------------

THEMES: dict[str, dict] = {
    "fox": {
        "top": (46, 20, 6), "bottom": (128, 62, 12),
        "accent": (255, 176, 46), "glow": (255, 140, 40),
        "text": (255, 250, 242), "dim": (240, 219, 190), "mood": "warm",
    },
    "winter": {
        "top": (10, 24, 52), "bottom": (30, 68, 122),
        "accent": (128, 200, 255), "glow": (60, 150, 255),
        "text": (246, 250, 255), "dim": (200, 220, 244), "mood": "calm",
    },
    "campfire": {
        "top": (34, 12, 8), "bottom": (104, 38, 12),
        "accent": (255, 148, 60), "glow": (255, 96, 30),
        "text": (255, 246, 236), "dim": (246, 214, 186), "mood": "warm",
    },
    "ocean": {
        "top": (4, 30, 44), "bottom": (10, 76, 92),
        "accent": (98, 232, 214), "glow": (40, 190, 210),
        "text": (240, 255, 253), "dim": (188, 232, 226), "mood": "calm",
    },
    "mint": {
        "top": (8, 34, 30), "bottom": (18, 78, 62),
        "accent": (124, 240, 186), "glow": (60, 220, 160),
        "text": (242, 255, 250), "dim": (192, 236, 220), "mood": "bright",
    },
    "night": {
        "top": (8, 8, 20), "bottom": (34, 22, 58),
        "accent": (166, 146, 255), "glow": (110, 90, 245),
        "text": (246, 244, 255), "dim": (206, 200, 236), "mood": "calm",
    },
    "sunset": {
        "top": (36, 8, 38), "bottom": (146, 42, 52),
        "accent": (255, 146, 152), "glow": (255, 90, 110),
        "text": (255, 246, 246), "dim": (250, 208, 208), "mood": "warm",
    },
}

_THEME_KEYWORDS = [
    ("winter", ("겨울", "눈", "추위", "한파", "동계", "방한", "핫팩")),
    ("campfire", ("캠핑", "모닥불", "불멍", "장작", "바비큐", "bbq", "차박")),
    ("ocean", ("바다", "낚시", "해루질", "서핑", "다이빙", "해변", "수영", "항구")),
    ("fox", ("핫딜", "할인", "쿠팡", "쇼핑", "가격", "특가", "돈", "부업", "수익")),
    ("mint", ("운동", "건강", "습관", "다이어트", "루틴", "공부", "절약")),
    ("night", ("밤", "수면", "잠", "새벽", "불면")),
    ("sunset", ("여행", "노을", "석양", "드라이브", "감성")),
]


def pick_theme(style: str | None, topic: str = "") -> tuple[str, dict]:
    style = (style or "auto").strip().lower()
    if style in THEMES:
        return style, THEMES[style]
    low = (topic or "").lower()
    for name, words in _THEME_KEYWORDS:
        if any(word in low for word in words):
            return name, THEMES[name]
    return "fox", THEMES["fox"]


# ---------------------------------------------------------------------------
# 5. 배경 그리기
# ---------------------------------------------------------------------------


def _lerp(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))


def vertical_gradient(size: tuple[int, int], top: tuple, bottom: tuple) -> Image.Image:
    w, h = size
    strip = Image.new("RGB", (1, h))
    px = strip.load()
    for y in range(h):
        t = y / max(1, h - 1)
        # 가운데를 살짝 밝게 해서 밋밋하지 않게
        eased = t * t * (3 - 2 * t)
        px[0, y] = _lerp(top, bottom, eased)
    return strip.resize((w, h), Image.Resampling.BILINEAR)


def _glow_layer(size: tuple[int, int], color: tuple, center: tuple[float, float],
                radius: float, alpha: int) -> Image.Image:
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx, cy = center
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=color + (alpha,))
    return layer.filter(ImageFilter.GaussianBlur(radius * 0.55))


def _scrim(size: tuple[int, int], color: tuple = (0, 0, 0)) -> Image.Image:
    """위·아래를 살짝 어둡게 해서 글자가 잘 보이게 하는 막."""
    w, h = size
    strip = Image.new("RGBA", (1, h), (0, 0, 0, 0))
    px = strip.load()
    for y in range(h):
        t = y / max(1, h - 1)
        top_a = int(120 * max(0.0, 1 - t / 0.28))
        bottom_a = int(150 * max(0.0, (t - 0.62) / 0.38))
        px[0, y] = color + (max(top_a, bottom_a),)
    return strip.resize((w, h), Image.Resampling.BILINEAR)


def _background(theme: dict, seed: int) -> Image.Image:
    rnd = random.Random(seed)
    base = vertical_gradient((CARD_W, CARD_H), theme["top"], theme["bottom"]).convert("RGBA")
    glow = theme["glow"]
    for _ in range(3):
        radius = rnd.uniform(0.30, 0.52) * CARD_W
        cx = rnd.uniform(0.15, 0.85) * CARD_W
        cy = rnd.uniform(0.08, 0.55) * CARD_H
        base = Image.alpha_composite(
            base, _glow_layer((CARD_W, CARD_H), glow, (cx, cy), radius, rnd.randint(36, 66))
        )
    subtle = _glow_layer((CARD_W, CARD_H), theme["accent"], (CARD_W * 0.5, CARD_H * 0.92),
                         CARD_W * 0.6, 26)
    base = Image.alpha_composite(base, subtle)
    base = Image.alpha_composite(base, _scrim((CARD_W, CARD_H)))
    return base.convert("RGB")


# ---------------------------------------------------------------------------
# 6. 카드 한 장 그리기
# ---------------------------------------------------------------------------


@dataclass
class Card:
    headline: str
    body: str = ""
    kicker: str = ""


def _round_rect(draw: ImageDraw.ImageDraw, box, radius: int, fill) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def render_card(card: Card, index: int, total: int, theme: dict, seed: int,
                watermark: str = "", progress: bool = True) -> Image.Image:
    img = _background(theme, seed).convert("RGBA")
    draw = ImageDraw.Draw(img)

    scale = RENDER_SCALE
    margin = MARGIN * scale
    max_w = CARD_W - margin * 2
    safe_top = SAFE_TOP * scale
    safe_bottom = SAFE_BOTTOM * scale
    center_x = CARD_W / 2

    # ── 글자 크기/줄 수 미리 계산 -------------------------------------------------
    kicker_text = (card.kicker or "").strip()
    k_font = load_font(34 * scale, False)

    h_font, h_lines = fit_text(draw, card.headline, max_w, 3, 104 * scale, 58 * scale, bold=True)
    b_font, b_lines = fit_text(draw, card.body, max_w, 4, 52 * scale, 36 * scale, bold=False) \
        if card.body.strip() else (load_font(48 * scale), [])

    h_lh = line_height(h_font, 1.28)
    b_lh = line_height(b_font, 1.56)
    k_lh = line_height(k_font, 1.6)

    blocks_h = (k_lh if kicker_text else 0)
    blocks_h += h_lh * len(h_lines)
    if b_lines:
        blocks_h += 46 * scale + b_lh * len(b_lines)

    usable_top = safe_top + 40 * scale
    usable_bottom = CARD_H - safe_bottom - 120 * scale
    y = usable_top + max(0.0, ((usable_bottom - usable_top) - blocks_h) / 2)

    # ── 작은 제목(kicker) ---------------------------------------------------------
    if kicker_text:
        bar_w = 44 * scale
        text_w = text_width(draw, kicker_text, k_font)
        total_w = bar_w + 22 * scale + text_w
        x0 = center_x - total_w / 2
        bar_y = y + k_lh * 0.44
        draw.rounded_rectangle(
            [x0, bar_y - 4 * scale, x0 + bar_w, bar_y + 4 * scale],
            radius=4 * scale, fill=theme["accent"] + (255,),
        )
        draw.text((x0 + bar_w + 22 * scale, y + (k_lh - k_font.size) / 2 - 2 * scale),
                  kicker_text, font=k_font, fill=theme["accent"] + (255,))
        y += k_lh

    # ── 큰 제목 -------------------------------------------------------------------
    if _fake_bold(True):
        for line in h_lines:
            w = text_width(draw, line, h_font)
            draw.text((center_x - w / 2, y), line, font=h_font, fill=theme["text"] + (255,),
                      stroke_width=max(1, scale), stroke_fill=theme["text"] + (255,))
            y += h_lh
    else:
        y = draw_lines(draw, h_lines, h_font, theme["text"] + (255,), center_x, y, h_lh)

    # ── 설명 ----------------------------------------------------------------------
    if b_lines:
        y += 46 * scale
        y = draw_lines(draw, b_lines, b_font, theme["dim"] + (255,), center_x, y, b_lh)

    # ── 아래쪽 진행 점 / 워터마크 ---------------------------------------------------
    if progress and total > 1:
        dot_r = 7 * scale
        gap = 30 * scale
        total_w = (total - 1) * gap
        dx = center_x - total_w / 2
        dy = CARD_H - (SAFE_BOTTOM - 40) * scale
        for i in range(total):
            filled = i <= index
            color = theme["accent"] + (255,) if filled else (255, 255, 255, 70)
            draw.ellipse([dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r], fill=color)
            dx += gap

    if watermark.strip():
        wf = load_font(30 * scale, False)
        w = text_width(draw, watermark, wf)
        draw.text((center_x - w / 2, CARD_H - (SAFE_BOTTOM - 110) * scale),
                  watermark, font=wf, fill=(255, 255, 255, 110))

    return img.convert("RGB")


# ---------------------------------------------------------------------------
# 7. 카드 대본 만들기
# ---------------------------------------------------------------------------

_SPLIT_RE = re.compile(r"\s*(?:\||:|—|–|\s-\s)\s*")


def normalize_points(points) -> list[tuple[str, str]]:
    """['제목: 설명', {'title':..,'body':..}, ['제목','설명']] 등을 (제목, 설명) 목록으로."""
    out: list[tuple[str, str]] = []
    if not points:
        return out
    if isinstance(points, str):
        points = [line for line in points.splitlines() if line.strip()]
    for item in points:
        if isinstance(item, dict):
            title = str(item.get("title") or item.get("headline") or item.get("제목") or "").strip()
            body = str(item.get("body") or item.get("description") or item.get("설명") or "").strip()
            if title or body:
                out.append((title or body, body if title else ""))
            continue
        if isinstance(item, (list, tuple)) and item:
            title = str(item[0]).strip()
            body = str(item[1]).strip() if len(item) > 1 else ""
            out.append((title, body))
            continue
        text = str(item).strip()
        if not text:
            continue
        # "1. 제목: 설명", "- 제목 - 설명" 같은 머리표 제거
        text = re.sub(r"^\s*(?:[-•·*]|\d{1,2}[.)])\s*", "", text)
        parts = _SPLIT_RE.split(text, maxsplit=1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            out.append((parts[0].strip(), parts[1].strip()))
        else:
            out.append((text, ""))
    return out[:6]


def _shorten(text: str, limit: int = 26) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_cards(topic: str = "", title: str | None = None, points=None,
                cta: str = "", kicker: str = "") -> list[Card]:
    topic = (topic or "").strip()
    title = (title or "").strip()
    pairs = normalize_points(points)
    if not title:
        title = topic or (pairs[0][0] if pairs else "오늘의 꿀팁")
    if not pairs:
        # 포인트가 없으면 제목만 있는 카드 한 장 + 안내 카드
        pairs = [("핵심만 짧게", "영상으로 확인해 보세요")]

    cards: list[Card] = []
    cards.append(Card(headline=_shorten(title, 34), body="", kicker=kicker or "SHORTS"))
    limit = 3 if cta.strip() else 4
    for i, (head, body) in enumerate(pairs[:limit], 1):
        cards.append(Card(headline=_shorten(head, 26), body=body, kicker=f"TIP {i:02d}"))
    if cta.strip():
        cards.append(Card(headline=_shorten(cta, 30), body="", kicker="마무리"))
    return cards


# ---------------------------------------------------------------------------
# 8. 배경음 만들기 (wave + math, 외부 음원 파일 없이)
# ---------------------------------------------------------------------------

_NOTE_ROOT = 146.83  # D3


def _midi_freq(semitones: float) -> float:
    return _NOTE_ROOT * (2 ** (semitones / 12.0))


def synth_bgm(path: Path, seconds: float, mood: str = "calm", seed: int = 7) -> Path:
    """잔잔한 코드 패드 + 가벼운 아르페지오를 담은 WAV 를 만듭니다."""
    seconds = max(4.0, float(seconds))
    sr = 44100
    total = int(seconds * sr)

    if mood == "bright":
        progression = [(0, 4, 7, 11), (5, 9, 12, 16), (7, 11, 14, 18), (9, 12, 16, 19)]
        chord_len = 1.8
        pluck_gain = 0.11
    elif mood == "warm":
        progression = [(0, 4, 7), (7, 11, 14), (9, 12, 16), (5, 9, 12)]
        chord_len = 2.2
        pluck_gain = 0.09
    else:  # calm
        progression = [(0, 4, 7), (5, 9, 12), (7, 11, 14), (0, 4, 7)]
        chord_len = 2.4
        pluck_gain = 0.07

    rnd = random.Random(seed)
    buf = [0.0] * total

    # ── 1) 코드 패드 -----------------------------------------------------------
    seg = int(chord_len * sr)
    idx = 0
    ci = 0
    while idx < total:
        chord = progression[ci % len(progression)]
        length = min(seg, total - idx)
        attack = int(0.22 * sr)
        release = int(0.45 * sr)
        for note in chord:
            freq = _midi_freq(note)
            phase = rnd.uniform(0, math.tau)
            inc = math.tau * freq / sr
            amp = 0.115 if note == chord[0] else 0.075
            for i in range(length):
                t = i / sr
                # 서서히 나타났다 사라지는 부드러운 소리
                if i < attack:
                    env = i / attack
                elif i > length - release:
                    env = max(0.0, (length - i) / release)
                else:
                    env = 1.0
                env *= 0.55 + 0.45 * math.sin(math.pi * min(1.0, t / max(0.2, length / sr)))
                buf[idx + i] += amp * env * (
                    math.sin(phase + inc * i)
                    + 0.26 * math.sin(2 * (phase + inc * i))
                    + 0.08 * math.sin(3 * (phase + inc * i))
                )
        idx += length
        ci += 1

    # ── 2) 가벼운 아르페지오(플럭) ----------------------------------------------
    step = 0.32 if mood != "calm" else 0.42
    pos = 0.0
    while pos < seconds:
        chord = progression[int(pos // chord_len) % len(progression)]
        note = chord[rnd.randrange(len(chord))] + 12
        freq = _midi_freq(note)
        start = int(pos * sr)
        length = min(int(0.9 * sr), total - start)
        phase = 0.0
        inc = math.tau * freq / sr
        for i in range(max(0, length)):
            env = math.exp(-4.2 * (i / sr))
            buf[start + i] += pluck_gain * env * (
                math.sin(phase + inc * i) + 0.18 * math.sin(2 * (phase + inc * i))
            )
        pos += step * rnd.uniform(0.9, 1.4)

    # ── 3) 낮은 베이스 ----------------------------------------------------------
    bass_freq = _midi_freq(0)
    inc = math.tau * bass_freq / sr
    for i in range(total):
        t = i / sr
        env = 0.5 + 0.5 * math.cos(math.pi * 2 * t / (chord_len * 2))
        buf[i] += 0.055 * env * math.sin(inc * i)

    # ── 4) 정리(노멀라이즈 · 페이드 인/아웃) -------------------------------------
    peak = max(1e-6, max(abs(v) for v in buf))
    target = 0.30
    gain = min(3.0, target / peak)
    fade_in = int(0.5 * sr)
    fade_out = int(min(1.2, seconds * 0.2) * sr)
    for i in range(total):
        v = buf[i] * gain
        if i < fade_in:
            v *= i / fade_in
        if i > total - fade_out:
            v *= max(0.0, (total - i) / fade_out)
        buf[i] = max(-0.98, min(0.98, v))

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for v in buf:
            frames += int(v * 32767).to_bytes(2, "little", signed=True)
        wf.writeframes(bytes(frames))
    return path


# ---------------------------------------------------------------------------
# 9. 미디어(사진/영상) 살펴보기
# ---------------------------------------------------------------------------


@dataclass
class MediaInfo:
    path: Path
    kind: str            # "photo" | "video"
    duration: float = 0.0
    has_audio: bool = False
    width: int = 0
    height: int = 0


def probe_media(path: Path) -> MediaInfo:
    path = Path(path)
    if not path.exists():
        raise ShortsError(f"파일을 찾지 못했습니다: {path.name}")
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".heif"):
        try:
            with Image.open(path) as im:
                info = MediaInfo(path=path, kind="photo", width=im.width, height=im.height)
            return info
        except Exception as exc:
            raise ShortsError(f"사진을 열지 못했습니다: {path.name} ({type(exc).__name__})") from exc

    exe = get_ffmpeg()
    proc = subprocess.run([exe, "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    log = (proc.stderr or "") + (proc.stdout or "")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", log)
    duration = 0.0
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    has_audio = bool(re.search(r"Stream #\d+:\d+.*Audio:", log))
    vm = re.search(r"Stream #\d+:\d+.*Video:.*?(\d{2,5})x(\d{2,5})", log)
    width = int(vm.group(1)) if vm else 0
    height = int(vm.group(2)) if vm else 0
    if "Video:" not in log:
        raise ShortsError("영상 파일이 아니거나 읽을 수 없습니다.")
    return MediaInfo(path=path, kind="video", duration=duration, has_audio=has_audio,
                     width=width, height=height)


# ---------------------------------------------------------------------------
# 10. 사진/영상 위에 얹을 자막 그림
# ---------------------------------------------------------------------------


def _text_png(size: tuple[int, int] = (OUT_W, OUT_H)) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def render_caption_overlay(text: str, theme: dict, max_lines: int = 3) -> Image.Image:
    """아래쪽 안전 여백 위에 얹는 자막 판(투명 PNG)."""
    img, draw = _text_png()
    text = (text or "").strip()
    if not text:
        return img
    font, lines = fit_text(draw, text, 880, max_lines, 58, 38, bold=True)
    lh = line_height(font, 1.4)
    pad_x, pad_y = 44, 30
    block_w = min(960, max(text_width(draw, line, font) for line in lines) + pad_x * 2)
    block_h = lh * len(lines) + pad_y * 2
    x0 = (OUT_W - block_w) / 2
    y0 = OUT_H - SAFE_BOTTOM - block_h + 30
    draw.rounded_rectangle([x0, y0, x0 + block_w, y0 + block_h], radius=34,
                           fill=(8, 10, 16, 165))
    draw.rounded_rectangle([x0, y0, x0 + block_w, y0 + block_h], radius=34,
                           outline=theme["accent"] + (90,), width=2)
    y = y0 + pad_y
    for line in lines:
        w = text_width(draw, line, font)
        draw.text(((OUT_W - w) / 2 + 1, y + 2), line, font=font, fill=(0, 0, 0, 160))
        draw.text(((OUT_W - w) / 2, y), line, font=font, fill=(255, 255, 255, 255))
        y += lh
    return img


def render_title_overlay(title: str, kicker: str, theme: dict) -> Image.Image:
    """위쪽 안전 여백에 얹는 제목 판(투명 PNG)."""
    img, draw = _text_png()
    title = (title or "").strip()
    if not title:
        return img
    k_font = load_font(32, False)
    y = SAFE_TOP - 30
    if (kicker or "").strip():
        k = kicker.strip()
        w = text_width(draw, k, k_font)
        draw.rounded_rectangle([(OUT_W - w) / 2 - 24, y - 10, (OUT_W + w) / 2 + 24, y + k_font.size + 16],
                               radius=24, fill=theme["accent"] + (235,))
        draw.text(((OUT_W - w) / 2, y - 1), k, font=k_font, fill=(18, 16, 12, 255))
        y += k_font.size + 40
    font, lines = fit_text(draw, title, 920, 2, 72, 46, bold=True)
    lh = line_height(font, 1.3)
    for line in lines:
        w = text_width(draw, line, font)
        draw.text(((OUT_W - w) / 2 + 2, y + 3), line, font=font, fill=(0, 0, 0, 170))
        draw.text(((OUT_W - w) / 2, y), line, font=font, fill=(255, 255, 255, 255))
        y += lh
    return img


def render_cta_overlay(text: str, theme: dict) -> Image.Image:
    """마지막에 얹는 구독·좋아요 유도 문구(투명 PNG). 자막 자리에 색 박스로 올립니다."""
    img, draw = _text_png()
    text = (text or "").strip()
    if not text:
        return img
    font, lines = fit_text(draw, text, 820, 2, 54, 34, bold=True)
    lh = line_height(font, 1.36)
    block_w = min(960, max(text_width(draw, line, font) for line in lines) + 88)
    block_h = lh * len(lines) + 46
    x0 = (OUT_W - block_w) / 2
    y0 = OUT_H - SAFE_BOTTOM - block_h + 30
    draw.rounded_rectangle([x0, y0, x0 + block_w, y0 + block_h], radius=42,
                           fill=theme["accent"] + (245,))
    y = y0 + 23
    for line in lines:
        w = text_width(draw, line, font)
        draw.text(((OUT_W - w) / 2, y), line, font=font, fill=(18, 16, 12, 255))
        y += lh
    return img


def render_photo_canvas(photo: Path, theme: dict, scale: int = RENDER_SCALE) -> Image.Image:
    """사진을 1080x1920 비율 캔버스에 흐린 배경 + 원본으로 배치.

    scale=2 면 2160x3840(글자가 선명한 큰 그림), scale=1 이면 1080x1920.
    사진을 여러 장 넘기는 슬라이드쇼는 장마다 이 그림을 만들기 때문에
    메모리와 속도를 아끼려고 scale=1 로 그립니다.
    """
    scale = max(1, int(scale))
    canvas_w, canvas_h = OUT_W * scale, OUT_H * scale
    with Image.open(photo) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")

    # 배경: 꽉 채우고 흐리게 + 어둡게
    # (작게 줄여 흐리게 만든 뒤 다시 키우면 같은 느낌을 훨씬 빠르게 냅니다.)
    small = ImageOps.fit(im, (max(90, canvas_w // 8), max(160, canvas_h // 8)),
                         method=Image.Resampling.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(max(2.0, 23.0 * scale / 8)))
    bg = small.resize((canvas_w, canvas_h), Image.Resampling.BILINEAR)
    bg = Image.blend(bg, Image.new("RGB", bg.size, theme["top"]), 0.35)

    # 원본: 위쪽 제목 자리와 아래쪽 자막 자리를 비워 두고 가운데에 (레터박스)
    photo_top = 500 * scale               # 제목이 올라가는 자리 아래부터
    photo_bottom = 1440 * scale           # 자막 판 위까지
    max_w = int(canvas_w * 0.91)
    max_h = photo_bottom - photo_top
    fitted = ImageOps.contain(im, (max_w, max_h), method=Image.Resampling.LANCZOS)
    canvas = bg.convert("RGBA")

    # 둥근 모서리 + 테두리
    radius = 40 * scale
    mask = Image.new("L", fitted.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, fitted.size[0], fitted.size[1]], radius=radius, fill=255)
    x = (canvas_w - fitted.size[0]) // 2
    y = photo_top + max(0, (max_h - fitted.size[1]) // 2)
    canvas.paste(fitted, (x, y), mask)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([x, y, x + fitted.size[0], y + fitted.size[1]], radius=radius,
                           outline=theme["accent"] + (110,), width=3 * scale)
    canvas = Image.alpha_composite(canvas, _scrim((canvas_w, canvas_h)))
    result = canvas.convert("RGB")
    canvas.close()
    return result


# ---------------------------------------------------------------------------
# 11. ffmpeg 조립 — 카드 슬라이드
# ---------------------------------------------------------------------------


def _even(n: float) -> int:
    n = int(round(n))
    return n if n % 2 == 0 else n + 1


def _with_temp(func, prefix: str, work_dir: Path | None, *args, **kwargs):
    """임시 폴더를 만들어 주고 일이 끝나면 깨끗이 지웁니다."""
    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        return func(*args, work_dir=work_dir, **kwargs)
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        return func(*args, work_dir=tmp, **kwargs)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def compose_cards(cards: list[Card], out_path: Path, theme: dict, total: float,
                  seed: int = 1, watermark: str = "", work_dir: Path | None = None) -> float:
    return _with_temp(_compose_cards, "shorts_", work_dir, cards, out_path, theme, total,
                      seed=seed, watermark=watermark)


def _compose_cards(cards: list[Card], out_path: Path, theme: dict, total: float,
                   seed: int = 1, watermark: str = "", work_dir: Path | None = None) -> float:
    ensure_dirs()
    total = max(6.0, min(MAX_TOTAL, float(total)))
    n = len(cards)
    card_dur = (total + (n - 1) * XFADE) / n
    feed = card_dur + 0.6

    tmp = work_dir or Path(tempfile.mkdtemp(prefix="shorts_"))
    tmp.mkdir(parents=True, exist_ok=True)

    pngs: list[Path] = []
    for i, card in enumerate(cards):
        image = render_card(card, i, n, theme, seed + i * 17, watermark=watermark)
        png = tmp / f"card_{i:02d}.png"
        image.save(png, "PNG")
        pngs.append(png)

    wav = synth_bgm(tmp / "bgm.wav", total + 1.0, theme.get("mood", "calm"), seed=seed)

    args: list[str] = []
    for png in pngs:
        args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{feed:.3f}", "-i", str(png)]
    args += ["-i", str(wav)]

    parts: list[str] = []
    zoom_to = 1.10
    for i in range(n):
        frames = max(1, int(round(card_dur * FPS)))
        inc = (zoom_to - 1.0) / frames
        parts.append(
            f"[{i}:v]scale={CARD_W}:{CARD_H}:flags=lanczos,setsar=1,"
            f"zoompan=z='min(zoom+{inc:.6f},{zoom_to})':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={OUT_W}x{OUT_H}:fps={FPS},"
            f"trim=duration={card_dur:.3f},setpts=PTS-STARTPTS[v{i}]"
        )

    # 크로스페이드로 이어 붙이기
    last = "v0"
    offset = 0.0
    for i in range(1, n):
        offset += card_dur - XFADE
        label = f"x{i}"
        parts.append(
            f"[{last}][v{i}]xfade=transition=fade:duration={XFADE}:offset={offset:.3f}[{label}]"
        )
        last = label

    fade_out_start = max(0.0, total - 0.55)
    parts.append(
        f"[{last}]format=yuv420p,fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out_start:.2f}:d=0.55[vout]"
    )
    parts.append(
        f"[{n}:a]atrim=0:{total:.3f},afade=t=in:st=0:d=0.45,"
        f"afade=t=out:st={max(0.0, total - 0.9):.2f}:d=0.9[aout]"
    )

    args += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]"]
    args += _encode_args(total)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args += [str(out_path)]
    run_ffmpeg(args, "카드형 쇼츠 만들기")
    return total


def _encode_args(total: float) -> list[str]:
    return [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-profile:v", "high", "-level", "4.2",
        "-pix_fmt", "yuv420p", "-color_range", "tv", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart", "-t", f"{total:.3f}",
    ]


# ---------------------------------------------------------------------------
# 12. ffmpeg 조립 — 사진 / 영상
# ---------------------------------------------------------------------------


def _caption_times(total: float, count: int) -> list[tuple[float, float]]:
    if count <= 0:
        return []
    span = total / count
    return [(i * span, min(total, (i + 1) * span + 0.12)) for i in range(count)]


def compose_from_photo(photo: Path, out_path: Path, theme: dict, total: float,
                       captions: Sequence[str] = (), title: str = "", kicker: str = "",
                       seed: int = 3, work_dir: Path | None = None) -> float:
    return _with_temp(_compose_from_photo, "shorts_photo_", work_dir, photo, out_path, theme,
                      total, captions=captions, title=title, kicker=kicker, seed=seed)


def _compose_from_photo(photo: Path, out_path: Path, theme: dict, total: float,
                        captions: Sequence[str] = (), title: str = "", kicker: str = "",
                        seed: int = 3, work_dir: Path | None = None) -> float:
    total = max(6.0, min(MAX_TOTAL, float(total)))
    tmp = work_dir or Path(tempfile.mkdtemp(prefix="shorts_photo_"))
    tmp.mkdir(parents=True, exist_ok=True)

    canvas = render_photo_canvas(photo, theme)
    canvas_png = tmp / "canvas.png"
    canvas.save(canvas_png, "PNG")

    overlays: list[tuple[Path, float, float]] = []
    idx = 0
    if title.strip() or kicker.strip():
        p = tmp / "ov_title.png"
        render_title_overlay(title, kicker, theme).save(p, "PNG")
        overlays.append((p, 0.0, total))
        idx += 1
    caps = [c for c in captions if (c or "").strip()][:5]
    for (start, end), text in zip(_caption_times(total, len(caps)), caps):
        p = tmp / f"ov_cap_{idx:02d}.png"
        render_caption_overlay(text, theme).save(p, "PNG")
        overlays.append((p, start, end))
        idx += 1

    wav = synth_bgm(tmp / "bgm.wav", total + 1.0, theme.get("mood", "calm"), seed=seed)

    frames = max(1, int(round(total * FPS)))
    inc = (1.14 - 1.0) / frames
    args: list[str] = ["-loop", "1", "-framerate", str(FPS), "-t", f"{total + 1:.3f}",
                       "-i", str(canvas_png)]
    for p, _, _ in overlays:
        args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total + 1:.3f}", "-i", str(p)]
    args += ["-i", str(wav)]
    music_index = len(overlays) + 1

    parts: list[str] = [
        f"[0:v]zoompan=z='min(zoom+{inc:.6f},1.14)':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={OUT_W}x{OUT_H}:fps={FPS},"
        f"trim=duration={total:.3f},setsar=1,setpts=PTS-STARTPTS[base]"
    ]
    last = "base"
    for i, (_, start, end) in enumerate(overlays, start=1):
        label = f"o{i}"
        parts.append(
            f"[{last}][{i}:v]overlay=0:0:format=auto:"
            f"enable='between(t,{start:.2f},{end:.2f})'[{label}]"
        )
        last = label
    fade_out_start = max(0.0, total - 0.6)
    parts.append(f"[{last}]format=yuv420p,fade=t=in:st=0:d=0.3,"
                 f"fade=t=out:st={fade_out_start:.2f}:d=0.6[vout]")
    parts.append(f"[{music_index}:a]atrim=0:{total:.3f},afade=t=in:st=0:d=0.5,"
                 f"afade=t=out:st={max(0.0, total - 1.0):.2f}:d=1.0[aout]")

    args += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]"]
    args += _encode_args(total)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args += [str(out_path)]
    run_ffmpeg(args, "사진 쇼츠 만들기")
    return total


# ---------------------------------------------------------------------------
# 12-1. ffmpeg 조립 — 사진 여러 장 슬라이드쇼 (한 장씩 순서대로)
# ---------------------------------------------------------------------------


def slideshow_total(count: int, duration: float | int | None = None) -> float:
    """사진 장 수에 맞춘 전체 길이(초)를 정합니다.

    duration 을 직접 주면 그 길이를 그대로 쓰고, 아니면 장 수로 자동 계산합니다.
      7장 → 장당 약 2.4초(총 17초), 2~3장 → 장당 4초, 10장 이상 → 장당 2.2초
    """
    count = max(1, int(count))
    if duration:
        total = float(duration)
    else:
        per = max(SLIDESHOW_MIN_SLIDE, min(SLIDESHOW_MAX_SLIDE, SLIDESHOW_TARGET / count))
        total = per * count
    return max(6.0, min(MAX_TOTAL, total))


def _slide_starts(count: int, card_dur: float, xfade: float, total: float) -> list[float]:
    """크로스페이드로 이어 붙일 때 장마다 화면에 올라오는 시각(초)."""
    return [min(total, i * (card_dur - xfade)) for i in range(max(1, count))]


def compose_from_photos(photos: Sequence[str | Path], out_path: Path, theme: dict,
                        total: float, captions: Sequence[str] = (), title: str = "",
                        kicker: str = "", cta: str = "", seed: int = 4,
                        work_dir: Path | None = None) -> float:
    return _with_temp(_compose_from_photos, "shorts_slides_", work_dir, photos, out_path,
                      theme, total, captions=captions, title=title, kicker=kicker,
                      cta=cta, seed=seed)


def _compose_from_photos(photos: Sequence[str | Path], out_path: Path, theme: dict,
                        total: float, captions: Sequence[str] = (), title: str = "",
                        kicker: str = "", cta: str = "", seed: int = 4,
                        work_dir: Path | None = None) -> float:
    """사진 여러 장을 1080x1920 세로 화면에 한 장씩 띄우고 차례로 넘기는 쇼츠.

    · 배경: 사진을 꽉 채워 흐리게 깐 뒤 원본을 가운데에 크게(잘리지 않게) 앉힙니다.
    · 전환: 장 사이 0.4초 크로스페이드 + 짝수/홀수 장에 줍니다(작은 줌인/줌아웃).
    · 자막: 위에는 후킹 문구(제목), 아래에는 캡션, 마지막에는 구독·좋아요 유도.
    """
    photo_paths = [Path(p) for p in photos]
    if len(photo_paths) < 2:
        raise ShortsError("슬라이드쇼로 만들려면 사진이 2장 이상 필요합니다.")

    total = max(6.0, min(MAX_TOTAL, float(total)))
    n = len(photo_paths)
    # 장당 시간보다 전환이 길어지지 않게 (짧은 영상에서도 한 장씩 알아보게)
    xfade = min(SLIDESHOW_XFADE, max(0.16, (total / n) * 0.22))
    card_dur = (total + (n - 1) * xfade) / n
    feed = card_dur + 0.6

    tmp = work_dir or Path(tempfile.mkdtemp(prefix="shorts_slides_"))
    tmp.mkdir(parents=True, exist_ok=True)

    # 장마다 1080x1920 캔버스를 미리 그려 둡니다(사진은 JPEG 로 써서 빠르게).
    slides: list[Path] = []
    for i, photo in enumerate(photo_paths):
        if not photo.exists():
            raise ShortsError(f"사진을 찾지 못했습니다: {photo.name}")
        try:
            canvas = render_photo_canvas(photo, theme, scale=1)
        except Exception as exc:
            raise ShortsError(
                f"사진을 화면에 배치하지 못했습니다: {photo.name} ({type(exc).__name__})"
            ) from exc
        node = tmp / f"slide_{i:02d}.jpg"
        canvas.save(node, "JPEG", quality=92)
        canvas.close()
        slides.append(node)

    # ── 자막/제목/마무리 오버레이 ───────────────────────────────────────────
    overlays: list[tuple[Path, float, float]] = []
    if title.strip() or kicker.strip():
        p = tmp / "ov_title.png"
        render_title_overlay(title, kicker, theme).save(p, "PNG")
        overlays.append((p, 0.0, total))

    caps = [c for c in captions if (c or "").strip()]
    starts = _slide_starts(n, card_dur, xfade, total)
    if len(caps) == n:
        # 장 수와 자막 수가 같으면 사진마다 한 줄씩 맞춰 줍니다.
        windows = [(starts[i], starts[i + 1] if i + 1 < n else total) for i in range(n)]
    else:
        caps = caps[:6]
        windows = _caption_times(total, len(caps))
    idx = 0
    for (start, end), text in zip(windows, caps):
        p = tmp / f"ov_cap_{idx:02d}.png"
        render_caption_overlay(text, theme).save(p, "PNG")
        overlays.append((p, start, min(total, end + 0.10)))
        idx += 1

    if cta.strip():
        p = tmp / "ov_cta.png"
        render_cta_overlay(cta, theme).save(p, "PNG")
        overlays.append((p, max(0.0, total - min(2.8, total * 0.3)), total))

    wav = synth_bgm(tmp / "bgm.wav", total + 1.0, theme.get("mood", "calm"), seed=seed)

    # ── 1단계: 사진들을 줌·크로스페이드로 이어 한 장씩 넘기는 기본 영상 ─────
    #  (사진 입력과 자막 입력을 한 ffmpeg 에 몰아넣으면 7장 이상에서 메모리가
    #   부족해질 수 있어, 기본 영상을 먼저 만든 뒤 자막을 얹습니다.)
    base_path = tmp / "slideshow_base.mp4"
    args: list[str] = []
    for node in slides:
        args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{feed:.3f}", "-i", str(node)]

    parts: list[str] = []
    zoom_to = 1.08
    frames = max(1, int(round(card_dur * FPS)))
    inc = (zoom_to - 1.0) / frames
    for i in range(n):
        if i % 2 == 0:
            zoom = f"min(1+{inc:.6f}*on,{zoom_to})"        # 살짝 당겨 들어가기
        else:
            zoom = f"max({zoom_to}-{inc:.6f}*on,1.0)"      # 살짝 물러나기
        parts.append(
            f"[{i}:v]scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1,"
            f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d=1:s={OUT_W}x{OUT_H}:fps={FPS},"
            f"trim=duration={card_dur:.3f},setpts=PTS-STARTPTS[v{i}]"
        )

    # 장 사이 크로스페이드
    last = "v0"
    offset = 0.0
    for i in range(1, n):
        offset += card_dur - xfade
        label = f"x{i}"
        parts.append(
            f"[{last}][v{i}]xfade=transition=fade:duration={xfade:.3f}:"
            f"offset={offset:.3f}[{label}]"
        )
        last = label

    parts.append(f"[{last}]format=yuv420p[vout]")
    args += ["-filter_complex", ";".join(parts), "-map", "[vout]"]
    args += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-color_range", "tv", "-r", str(FPS), "-an", "-t", f"{total:.3f}",
        str(base_path),
    ]
    run_ffmpeg(args, "사진 한 장씩 넘기기")

    # ── 2단계: 위·아래 자막과 배경음을 얹고 페이드 인/아웃 ────────────────
    args = ["-i", str(base_path)]
    for p, _, _ in overlays:
        # 자막 그림은 움직이지 않으니 1fps 로 넣어도 화면은 그대로입니다(훨씬 가볍고 빠릅니다).
        args += ["-loop", "1", "-framerate", "1", "-t", f"{total + 1:.3f}", "-i", str(p)]
    args += ["-i", str(wav)]
    music_index = len(overlays) + 1

    parts = []
    last = "0:v"
    for j, (_, start, end) in enumerate(overlays, start=1):
        label = f"o{j}"
        parts.append(
            f"[{last}][{j}:v]overlay=0:0:format=auto:"
            f"enable='between(t,{start:.2f},{end:.2f})'[{label}]"
        )
        last = label

    fade_out_start = max(0.0, total - 0.55)
    parts.append(
        f"[{last}]format=yuv420p,fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out_start:.2f}:d=0.55[vout]"
    )
    parts.append(
        f"[{music_index}:a]atrim=0:{total:.3f},afade=t=in:st=0:d=0.45,"
        f"afade=t=out:st={max(0.0, total - 0.9):.2f}:d=0.9[aout]"
    )

    args += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]"]
    args += _encode_args(total)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args += [str(out_path)]
    run_ffmpeg(args, "사진 슬라이드쇼에 자막 얹기")
    return total


def compose_from_video(video: Path, out_path: Path, theme: dict, total: float,
                       captions: Sequence[str] = (), title: str = "", kicker: str = "",
                       seed: int = 5, start_at: float = 0.0, fit: str = "cover",
                       work_dir: Path | None = None) -> float:
    return _with_temp(_compose_from_video, "shorts_video_", work_dir, video, out_path, theme,
                      total, captions=captions, title=title, kicker=kicker, seed=seed,
                      start_at=start_at, fit=fit)


def _compose_from_video(video: Path, out_path: Path, theme: dict, total: float,
                        captions: Sequence[str] = (), title: str = "", kicker: str = "",
                        seed: int = 5, start_at: float = 0.0, fit: str = "cover",
                        work_dir: Path | None = None) -> float:
    info = probe_media(video)
    total = max(6.0, min(MAX_TOTAL, float(total)))
    if info.duration:
        total = min(total, max(3.0, info.duration - start_at))
    total = max(3.0, total)

    tmp = work_dir or Path(tempfile.mkdtemp(prefix="shorts_video_"))
    tmp.mkdir(parents=True, exist_ok=True)

    overlays: list[tuple[Path, float, float]] = []
    if title.strip() or kicker.strip():
        p = tmp / "ov_title.png"
        render_title_overlay(title, kicker, theme).save(p, "PNG")
        overlays.append((p, 0.0, total))
    caps = [c for c in captions if (c or "").strip()][:5]
    for i, ((s, e), text) in enumerate(zip(_caption_times(total, len(caps)), caps)):
        p = tmp / f"ov_cap_{i:02d}.png"
        render_caption_overlay(text, theme).save(p, "PNG")
        overlays.append((p, s, e))

    wav = synth_bgm(tmp / "bgm.wav", total + 1.0, theme.get("mood", "calm"), seed=seed)

    args: list[str] = ["-ss", f"{max(0.0, start_at):.2f}", "-t", f"{total + 0.5:.2f}", "-i", str(video)]
    for p, _, _ in overlays:
        args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total + 1:.3f}", "-i", str(p)]
    args += ["-stream_loop", "-1", "-i", str(wav)]
    music_index = len(overlays) + 1

    if fit == "blur":
        vf = (
            f"[0:v]split=2[bga][fga];"
            f"[bga]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,"
            f"crop={OUT_W}:{OUT_H},gblur=sigma=28,eq=brightness=-0.18[bg];"
            f"[fga]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease[fgs];"
            f"[bg][fgs]overlay=(W-w)/2:(H-h)/2,fps={FPS},setsar=1,"
            f"trim=duration={total:.3f},setpts=PTS-STARTPTS[base]"
        )
    else:
        vf = (
            f"[0:v]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,"
            f"crop={OUT_W}:{OUT_H},fps={FPS},setsar=1,"
            f"trim=duration={total:.3f},setpts=PTS-STARTPTS[base]"
        )
    parts: list[str] = [vf]

    last = "base"
    for i, (_, s, e) in enumerate(overlays, start=1):
        label = f"o{i}"
        parts.append(
            f"[{last}][{i}:v]overlay=0:0:format=auto:enable='between(t,{s:.2f},{e:.2f})'[{label}]"
        )
        last = label
    fade_out_start = max(0.0, total - 0.5)
    parts.append(f"[{last}]format=yuv420p,fade=t=in:st=0:d=0.25,"
                 f"fade=t=out:st={fade_out_start:.2f}:d=0.5[vout]")

    if info.has_audio:
        parts.append(
            f"[0:a]atrim=0:{total:.3f},volume=0.85,asetpts=PTS-STARTPTS[va];"
            f"[{music_index}:a]atrim=0:{total:.3f},volume=0.16[ma];"
            f"[va][ma]amix=inputs=2:duration=first:dropout_transition=0,"
            f"afade=t=out:st={max(0.0, total - 1.0):.2f}:d=1.0[aout]"
        )
    else:
        parts.append(f"[{music_index}:a]atrim=0:{total:.3f},volume=0.9,"
                     f"afade=t=in:st=0:d=0.5,"
                     f"afade=t=out:st={max(0.0, total - 1.0):.2f}:d=1.0[aout]")

    args += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]"]
    args += _encode_args(total)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args += [str(out_path)]
    run_ffmpeg(args, "영상 쇼츠 만들기")
    return total


# ---------------------------------------------------------------------------
# 13. 바깥에서 부르는 하나의 함수
# ---------------------------------------------------------------------------


def remember_media(data: bytes, kind: str, ext: str = "") -> Path:
    """텔레그램으로 받은 사진/영상을 data/media 에 저장하고 경로를 돌려줍니다."""
    ensure_dirs()
    kind = "video" if kind == "video" else "photo"
    ext = (ext or (".mp4" if kind == "video" else ".jpg")).lower()
    if not ext.startswith("."):
        ext = "." + ext
    saved = []
    for name in (f"last_{kind}{ext}", f"{kind}_{timestamp()}{ext}"):
        path = MEDIA_DIR / name
        path.write_bytes(data)
        saved.append(path)
    return saved[0]


def last_media(kind: str = "photo", max_age_hours: float | None = 12.0) -> Path | None:
    """가장 최근에 받은 사진/영상 경로 (너무 오래된 것은 None)."""
    ensure_dirs()
    kind = "video" if kind == "video" else "photo"
    candidates = sorted(
        (p for p in MEDIA_DIR.glob(f"{kind}_*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for path in candidates:
        if max_age_hours is None:
            return path
        age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600
        if age_h <= max_age_hours:
            return path
    return None


def _as_path_list(raw) -> list[Path]:
    """문자열 하나, 경로 목록, 둘 다 받아 Path 목록으로 만듭니다(중복은 버립니다)."""
    if not raw:
        return []
    if isinstance(raw, (str, Path)):
        raw = [raw]
    out: list[Path] = []
    seen: set[str] = set()
    for item in raw:
        if not item:
            continue
        path = Path(item)
        if not path.is_absolute():
            path = BASE_DIR / path
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def create_short(*, topic: str = "", title: str | None = None, points=None,
                 cta: str = "", kicker: str = "", style: str | None = None,
                 media_path: str | Path | None = None, media_paths=None, captions=None,
                 duration: int | float | None = None, mode: str = "auto",
                 watermark: str = "", start_at: float = 0.0, fit: str = "cover",
                 out_name: str | None = None) -> dict:
    """
    쇼츠 한 편을 만들어 결과 정보를 돌려줍니다.

    사진을 여러 장 넘기면(media_paths=[...], 또는 media_path=[...])
    한 화면에 모으지 않고 한 장씩 순서대로 넘어가는 슬라이드쇼로 만듭니다.

    돌려주는 값:
        {"ok": True, "path": "...mp4", "kind": "cards|photo|video|slideshow",
         "duration": 16.0, "message": "설명", "size_mb": 3.2}
    실패하면 {"ok": False, "message": "이유"}
    """
    ensure_dirs()
    caps = []
    if isinstance(captions, str):
        caps = [line.strip() for line in captions.splitlines() if line.strip()]
    elif captions:
        caps = [str(c).strip() for c in captions]

    # media_path 에 목록을 넘겨도 받아 줍니다.
    paths = _as_path_list(media_paths)
    if not paths and isinstance(media_path, (list, tuple, set)):
        paths = _as_path_list(media_path)
        media_path = None

    items: list[tuple[Path, str]] = []
    if paths:
        for item in paths:
            if not item.exists():
                return {"ok": False, "message": f"첨부한 파일을 찾지 못했습니다: {item.name}"}
            try:
                items.append((item, probe_media(item).kind))
            except ShortsError as exc:
                if len(paths) == 1:
                    return {"ok": False, "message": str(exc)}
                LOG.warning("여러 장 중 읽지 못한 파일은 건너뜁니다: %s (%s)", item.name, exc)

    media_kind = ""
    media: Path | None = None
    explicit_media = bool(paths or media_path)
    if not items and media_path:
        media = Path(media_path)
        if not media.is_absolute():
            media = BASE_DIR / media
        if not media.exists():
            return {"ok": False, "message": f"첨부한 파일을 찾지 못했습니다: {media.name}"}
        try:
            items = [(media, probe_media(media).kind)]
        except ShortsError as exc:
            if explicit_media:
                return {"ok": False, "message": str(exc)}

    photos = [p for p, kind in items if kind == "photo"]
    videos = [p for p, kind in items if kind == "video"]
    slideshow = len(photos) >= 2          # 사진 2장 이상 → 한 장씩 넘기는 슬라이드쇼

    if not slideshow:
        if len(items) == 1:
            media, media_kind = items[0]
        elif videos:                      # 영상이 섞여 있으면 최근 영상 1개
            media, media_kind = videos[-1], "video"
        elif photos:
            media, media_kind = photos[-1], "photo"

    if mode in ("photo", "video") and not media_kind and not slideshow:
        # 지정한 종류의 최근 파일을 대신 찾아 봅니다.
        media = last_media(mode, max_age_hours=24)
        if media:
            try:
                media_kind = probe_media(media).kind
            except ShortsError:
                media_kind = ""
        if not media_kind:
            return {
                "ok": False,
                "message": (
                    f"최근에 받은 {'사진' if mode == 'photo' else '영상'}이 없습니다. "
                    "텔레그램으로 먼저 보내 주세요."
                ),
            }

    theme_name, theme = pick_theme(style, topic or (title or ""))
    seed = abs(hash((topic, title, tuple(caps[:2])))) % 100000

    stem = out_name or f"short_{timestamp()}"
    stem = re.sub(r"[^0-9A-Za-z가-힣_\-]+", "_", stem)[:60] or f"short_{timestamp()}"
    out_path = clips_dir() / f"{stem}.mp4"

    try:
        if slideshow:
            total = slideshow_total(len(photos), duration)
            if not caps:
                caps = [c for c in [topic, title] if c and c.strip()][:2]
            compose_from_photos(photos, out_path, theme, total, captions=caps,
                                title=title or topic, kicker=kicker, cta=cta, seed=seed)
            kind = "slideshow"
            used = caps
        elif media_kind in ("photo", "video"):
            is_video = media_kind == "video"
            default_total = 15.0
            total = float(duration) if duration else default_total
            total = max(6.0, min(MAX_TOTAL, total))
            if not caps:
                caps = [c for c in [topic, title] if c and c.strip()][:2]
            if is_video:
                compose_from_video(media, out_path, theme, total, captions=caps,
                                   title=title or topic, kicker=kicker, seed=seed,
                                   start_at=start_at, fit=fit)
                kind = "video"
            else:
                compose_from_photo(media, out_path, theme, total, captions=caps,
                                   title=title or topic, kicker=kicker, seed=seed)
                kind = "photo"
            used = caps
        else:
            total = float(duration) if duration else 16.0
            total = max(8.0, min(MAX_TOTAL, total))
            cards = build_cards(topic, title, points, cta, kicker)
            compose_cards(cards, out_path, theme, total, seed=seed, watermark=watermark)
            kind = "cards"
            used = [c.headline for c in cards]

        size_mb = out_path.stat().st_size / (1024 * 1024)
        summary = {
            "cards": f"카드 {len(used)}장으로 만든 쇼츠",
            "photo": "보낸 사진으로 만든 쇼츠",
            "slideshow": f"사진 {len(photos)}장을 한 장씩 넘기는 슬라이드쇼 쇼츠",
            "video": "보낸 영상으로 만든 쇼츠",
        }[kind]
        note = f" (영상 {len(videos)}개는 함께 넣지 못했습니다)" if slideshow and videos else ""
        return {
            "ok": True,
            "path": str(out_path),
            "kind": kind,
            "duration": round(float(total), 1),
            "size_mb": round(size_mb, 2),
            "theme": theme_name,
            "media_count": len(photos) if slideshow else (1 if media else 0),
            "message": f"{summary}{note} ({total:.0f}초, 1080x1920, {size_mb:.1f}MB)",
        }
    except ShortsError as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:  # 예상 못 한 오류도 사용자에게는 짧게
        return {"ok": False, "message": f"쇼츠를 만드는 중 문제가 생겼습니다: {type(exc).__name__} {exc}"}


# ---------------------------------------------------------------------------
# 14. 명령창(CLI)용
# ---------------------------------------------------------------------------


def _cli() -> int:
    parser = argparse.ArgumentParser(description="유튜브 쇼츠(1080x1920 MP4) 제작기")
    parser.add_argument("--topic", default="", help="쇼츠 주제. 예: 겨울 캠핑 꿀팁")
    parser.add_argument("--title", default=None, help="첫 카드에 크게 나올 제목")
    parser.add_argument("--point", action="append", default=[],
                        help="카드 내용 '제목: 설명' (여러 번 쓸 수 있음)")
    parser.add_argument("--cta", default="", help="마지막 카드 문구")
    parser.add_argument("--kicker", default="", help="첫 카드 위 작은 글씨")
    parser.add_argument("--style", default="auto",
                        help="auto, fox, winter, campfire, ocean, mint, night, sunset")
    parser.add_argument("--duration", type=float, default=None, help="길이(초)")
    parser.add_argument("--from-photo", dest="photo", default=None, help="사진 파일 경로")
    parser.add_argument("--from-photos", dest="photos", nargs="+", default=None,
                        help="사진 여러 장 경로 (한 장씩 넘기는 슬라이드쇼)")
    parser.add_argument("--from-video", dest="video", default=None, help="영상 파일 경로")
    parser.add_argument("--caption", action="append", default=[], help="사진/영상에 얹을 자막")
    parser.add_argument("--fit", default="cover", choices=["cover", "blur"], help="영상 채우는 방식")
    parser.add_argument("--start", type=float, default=0.0, help="영상 시작 지점(초)")
    parser.add_argument("--watermark", default="", help="카드 아래 작은 글씨(채널명 등)")
    parser.add_argument("--out", default=None, help="결과 파일 이름(확장자 제외)")
    parser.add_argument("--selftest", action="store_true", help="샘플 쇼츠를 만들어 봅니다")
    args = parser.parse_args()

    if args.selftest:
        args.topic = args.topic or "겨울 캠핑 꿀팁 3가지"
        args.point = args.point or [
            "보온은 겹겹이: 얇은 옷 3겹이 두꺼운 옷 1겹보다 따뜻해요",
            "장작은 2배로: 밤에는 기온이 뚝 떨어져요",
            "물은 실내로: 아침에 얼어 있으면 못 써요",
        ]

    result = create_short(
        topic=args.topic, title=args.title, points=args.point, cta=args.cta,
        kicker=args.kicker, style=args.style, media_path=args.photo or args.video,
        media_paths=args.photos, captions=args.caption, duration=args.duration,
        mode="photo" if (args.photo or args.photos) else ("video" if args.video else "none"),
        watermark=args.watermark, start_at=args.start, fit=args.fit, out_name=args.out,
    )
    print(("✅ " if result.get("ok") else "❌ ") + result.get("message", ""))
    if result.get("ok"):
        print("파일:", result["path"])
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(_cli())
