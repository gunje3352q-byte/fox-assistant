#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""search_coupang_hotdeals (쿠팡 핫딜 검색) 테스트.

확인하는 것
  1) 핫딜 게시판 세 곳(딜바다 HTML·뽐뿌 RSS·클리앙 HTML)을 실제 표기 그대로 해석하는지
  2) [쿠팡] 머리말만 골라내고 가격·배송비·등록시각·조회수를 제대로 뽑는지
  3) 키워드·품목(tag)·가격대·최근 시간 필터와 정렬이 동작하는지
  4) 딜바다 글 본문에서 쿠팡 상품 링크와 설명을 채우는지
  5) 딜바다 link.php → click.linkprice.com 광고 경유 링크를 따라가 순수 쿠팡 주소만 남기는지
     (경유 링크를 그대로 보내면 텔레그램에서 쿠팡이 차단하므로)
  6) 세 곳이 모두 막혔을 때 조용히 넘어갈 신호(HOTDEAL_UNAVAILABLE)를 돌려주고,
     예약 확인(run_scheduled_check)에서는 그 답을 사용자에게 보내지 않는지

실행:  python -m pytest tests/test_coupang_hotdeals.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_hotdeal.db")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

import bot  # noqa: E402

NOW = datetime(2026, 12, 6, 11, 50, tzinfo=bot.TZ)

# 딜바다 국내핫딜 목록 — 실제 페이지에서 가져온 행 구조 그대로
DEALBADA_LIST = """
<table><tbody>
<tr class="bo_notice best_article">
  <td class="td_num"><strong>공지</strong></td>
  <td class="td_name sv_use"><span class="sv_wrap"></span></td>
  <td class="td_subject">
    <a href="//www.dealbada.com/bbs/board.php?bo_table=deal_domestic&amp;wr_id=5976&page=1" >
      딜바다 핫딜 게시판 이용안내 <span class="sound_only">댓글</span><span class="cnt_cmt">1375</span>
    </a>
  </td>
  <td class="td_date">01-01</td>
  <td class="td_num">764340</td>
  <td class="td_num_g" style="color:#000;"><span style="color:#ac3131">776</span> / <span style="color:#1f00b5">1</span></td>
</tr>
<tr class="">
  <td class="td_num">33580</td>
  <td class="td_name sv_use"><span class="sv_wrap"></span></td>
  <td class="td_subject">
    <a href="//www.dealbada.com/bbs/board.php?bo_table=deal_domestic&amp;wr_id=573171&page=1" >
      [쿠팡] 필립스 소닉케어 3100 시리즈 전동칫솔 (45,900원/무료배송)
    </a>
  </td>
  <td class="td_date">12-05</td>
  <td class="td_num">1,252</td>
  <td class="td_num_g" style="color:#000;"><span style="color:#ac3131">4</span> / <span style="color:#1f00b5">0</span></td>
</tr>
<tr class="">
  <td class="td_num">33579</td>
  <td class="td_name sv_use"><span class="sv_wrap"></span></td>
  <td class="td_subject">
    <a href="//www.dealbada.com/bbs/board.php?bo_table=deal_domestic&amp;wr_id=573175&page=1" >
      [네이버] 블린즈 통화가능 GPS 스마트워치 (25,000원/무료)
    </a>
  </td>
  <td class="td_date">10:29</td>
  <td class="td_num">870</td>
  <td class="td_num_g" style="color:#000;"><span style="color:#ac3131">1</span> / <span style="color:#1f00b5">0</span></td>
</tr>
<tr class="">
  <td class="td_num">33570</td>
  <td class="td_name sv_use"><span class="sv_wrap"></span></td>
  <td class="td_subject">
    <a href="//www.dealbada.com/bbs/board.php?bo_table=deal_domestic&amp;wr_id=573162&page=1" >
      [쿠팡] 제주 감귤 10kg (11,750원/무료배송)
    </a>
  </td>
  <td class="td_date">12-04</td>
  <td class="td_num">1,824</td>
  <td class="td_num_g" style="color:#000;"><span style="color:#ac3131">7</span> / <span style="color:#1f00b5">0</span></td>
</tr>
</tbody></table>
"""

DEALBADA_DETAIL = """<!doctype html>
<html><head><title>[쿠팡] 필립스 소닉케어 3100 시리즈 전동칫솔 (45,900원/무료배송) > 국내핫딜 | 딜바다닷컴</title></head>
<body><article id="bo_v">
  <section id="bo_v_link">
    <h2>관련링크</h2>
    <ul><li>
      <a href="//www.dealbada.com/bbs/link.php?bo_table=deal_bada&amp;no=1" target="_blank">
        <img src="//www.dealbada.com/skin/board/basic_deal/img/icon_link.gif" alt="관련링크">
        <strong>https://www.coupang.com/vp/products/6239624318?itemId=27622386096</strong>
      </a>
    </li></ul>
  </section>
  <div id="bo_v_con">필립스 소닉케어 3100 블랙 골드박스 특가로 45,900원 나오네요
    분당 31,000회 음파진동에 3단계 강도 조절 + 잇몸 보호 압력센서 탑재된 모델입니다
    <script>var tracker = '읽으면 안 됨';</script>
  </div>
</article></body></html>
"""

PPOMPPU_RSS = """<?xml version="1.0" encoding="UTF-8" ?>
<rss xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">
<channel>
<title>안녕하세요. 뽐뿌입니다 - 뽐뿌게시판</title>
<item>
  <title>[쿠팡] 동원참치 라이트 85g 16캔 + 마일드 90g 4캔 (18,900원/무료)</title>
  <link>http://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&amp;no=754366</link>
  <description>쿠팡 로켓배송 상품이고 20캔 구성입니다. 캔당 945원꼴이에요.</description>
  <author>gleserol</author>
  <pubDate>Sun, 06 Dec 2026 02:48:43 GMT</pubDate>
  <hits> [0|52|0|0]</hits>
</item>
<item>
  <title>[G마켓] 시시때때 세탁조클리너 5개 (9,900원/무배)</title>
  <link>http://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&amp;no=754365</link>
  <description>세탁조클리너 5개가 9,900원입니다.</description>
  <author>단대동보안관</author>
  <pubDate>Sun, 06 Dec 2026 02:45:48 GMT</pubDate>
  <hits> [0|149|0|0]</hits>
</item>
<item>
  <title>[쿠팡] 귀달이 방한모자 체크 트루퍼햇 남녀공용 (13,900원/무료)</title>
  <link>http://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&amp;no=754360</link>
  <description>12월에 쓰기 좋은 방한모자입니다.</description>
  <author>제여엄</author>
  <pubDate>Sat, 05 Dec 2026 23:08:08 GMT</pubDate>
  <hits> [0|370|0|0]</hits>
</item>
</channel>
</rss>
"""

CLIEN_LIST = """
<div class="list_item symph_row jirum notice">
  <div class="list_title"><span class="list_subject" title="[알리익스프레스] 연말 감사대전 정보 안내 (클리앙 전용 할인코드)">
    <a href="/service/board/jirum/19302023">[알리] 연말 감사대전</a></span></div>
  <div class="list_hit"><span class="hit">7.3 k</span></div>
  <div class="list_time"><span class="time popover">12-03<span class="timestamp">2026-12-03 17:20:44</span></span></div>
</div>
<div class="list_item symph_row jirum  " data-role="list-row" data-board-sn=19303142>
  <div class="list_title  " data-role="list-title"><span class="list_subject" data-role="cut-string" title="[쿠팡] 세타필 모이스춰라이징 로션 591ml 2개 (19,800원)">
    <a href="/service/board/jirum/19303142?od=T31&amp;po=0">[쿠팡] 세타필 로션</a></span></div>
  <div class="list_hit"><span class="hit">421</span></div>
  <div class="list_time"><span class="time popover">11:05<span class="timestamp">2026-12-06 11:05:53</span></span></div>
</div>
<div class="list_item symph_row jirum  " data-role="list-row" data-board-sn=19303135>
  <div class="list_title  " data-role="list-title"><span class="list_subject" data-role="cut-string" title="[네이버쇼핑] 보스 마이크로 사운드링크 2세대 (10.3만)">
    <a href="/service/board/jirum/19303135?od=T31&amp;po=0">[네이버쇼핑] 보스</a></span></div>
  <div class="list_hit"><span class="hit">135.0 k</span></div>
  <div class="list_time"><span class="time popover">10:42<span class="timestamp">2026-12-06 10:42:10</span></span></div>
</div>
"""


class MallPriceTest(unittest.TestCase):
    def test_mall_prefix(self):
        self.assertEqual(bot.hotdeal_mall("[쿠팡] 전동칫솔 (45,900원/무료)"), "쿠팡")
        self.assertEqual(bot.hotdeal_mall("[네이버] 노트북"), "네이버")
        self.assertEqual(bot.hotdeal_mall("쿠팡 상품"), "")

    def test_strip_and_coupang_check(self):
        self.assertEqual(bot.strip_mall_prefix("[쿠팡] 전동칫솔 (45,900원/무료)"), "전동칫솔 (45,900원/무료)")
        self.assertTrue(bot.is_coupang_deal("[쿠팡] 전동칫솔"))
        self.assertFalse(bot.is_coupang_deal("[네이버] 전동칫솔"))

    def test_price_free_shipping(self):
        self.assertEqual(bot.parse_deal_price("[쿠팡] 칫솔 (45,900원/무료배송)"), (45900, 0))

    def test_price_with_shipping_fee(self):
        self.assertEqual(bot.parse_deal_price("[네이버] 스파오 2개 (16,710/2,500)"), (16710, 2500))
        self.assertEqual(bot.parse_deal_price("[네이버] 호떡 (6,900원/3,500원)"), (6900, 3500))

    def test_price_open_range(self):
        self.assertEqual(bot.parse_deal_price("[카카오] 마사지기 모음전 (69,000원~/무료)"), (69000, 0))

    def test_price_band_words(self):
        self.assertEqual(bot._price_band_range("만원대"), (10000, 19999))
        self.assertEqual(bot._price_band_range("2만원 이하"), (0, 20000))
        self.assertEqual(bot._price_band_range("5만원 미만"), (0, 49999))

    def test_no_price_in_title(self):
        self.assertEqual(bot.parse_deal_price("[쿠팡] 전동칫솔"), (None, None))


class DealBadaParseTest(unittest.TestCase):
    def setUp(self):
        self.deals = bot.parse_dealbada_list(DEALBADA_LIST, now=NOW)

    def test_rows_parsed(self):
        self.assertEqual(len(self.deals), 4)
        first = self.deals[1]
        self.assertEqual(first["source"], "딜바다")
        self.assertEqual(first["mall"], "쿠팡")
        self.assertEqual(first["price"], 45900)
        self.assertEqual(first["shipping"], 0)
        self.assertEqual(first["hits"], 1252)
        self.assertEqual(first["recommends"], 4)
        self.assertEqual(
            first["url"],
            "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=573171&page=1",
        )

    def test_today_rows_use_time(self):
        today = self.deals[2]
        self.assertEqual(today["posted_at"], datetime(2026, 12, 6, 10, 29, tzinfo=bot.TZ))

    def test_month_day_uses_current_year(self):
        self.assertEqual(self.deals[1]["posted_at"], datetime(2026, 12, 5, 0, 0, tzinfo=bot.TZ))

    def test_only_two_are_coupang(self):
        self.assertEqual(len(bot.filter_hotdeals(self.deals)), 2)


class PpomppuRssParseTest(unittest.TestCase):
    def setUp(self):
        self.deals = bot.parse_ppomppu_rss(PPOMPPU_RSS, now=NOW)

    def test_rows_parsed(self):
        self.assertEqual(len(self.deals), 3)
        first = self.deals[0]
        self.assertEqual(first["mall"], "쿠팡")
        self.assertEqual(first["price"], 18900)
        self.assertEqual(first["shipping"], 0)
        self.assertEqual(first["hits"], 52)          # [추천|조회|..] 의 두 번째
        self.assertIn("ppomppu.co.kr", first["url"])
        self.assertIn("캔당 945원", first["desc"])

    def test_pubdate_to_kst(self):
        self.assertEqual(self.deals[0]["posted_at"], datetime(2026, 12, 6, 11, 48, 43, tzinfo=bot.TZ))

    def test_broken_xml_is_empty(self):
        self.assertEqual(bot.parse_ppomppu_rss("<rss><channel>깨진 xml", now=NOW), [])


class ClienParseTest(unittest.TestCase):
    def setUp(self):
        self.deals = bot.parse_clien_list(CLIEN_LIST, now=NOW)

    def test_rows_parsed(self):
        self.assertEqual(len(self.deals), 3)
        coupang = [d for d in self.deals if d["mall"] == "쿠팡"][0]
        self.assertEqual(coupang["price"], 19800)
        self.assertEqual(coupang["hits"], 421)
        self.assertEqual(coupang["url"], "https://www.clien.net/service/board/jirum/19303142")
        self.assertEqual(coupang["posted_at"], datetime(2026, 12, 6, 11, 5, 53, tzinfo=bot.TZ))

    def test_hit_count_units(self):
        naver = [d for d in self.deals if d["mall"] == "네이버쇼핑"][0]
        self.assertEqual(naver["hits"], 135000)
        self.assertEqual(naver["price"], 103000)     # 10.3만
        self.assertEqual(bot._parse_hit_count("4.7 M"), 4700000)


class DealbadaDetailTest(unittest.TestCase):
    def test_title_product_and_desc(self):
        title, product, desc = bot.parse_dealbada_detail(DEALBADA_DETAIL)
        self.assertIn("[쿠팡] 필립스 소닉케어 3100", title)
        self.assertNotIn("딜바다닷컴", title)
        self.assertTrue(product.startswith("https://www.coupang.com/vp/products/6239624318"))
        self.assertIn("45,900원", desc)
        self.assertNotIn("tracker", desc)


    def test_truncated_product_link_falls_back_to_redirect(self):
        page = """<html><head><title>[쿠팡] 제주 감귤 10kg (11,750원/무료배송) > 국내핫딜</title></head>
        <body><section id="bo_v_link"><ul><li>
          <a href="//www.dealbada.com/bbs/link.php?bo_table=deal_domestic&amp;wr_id=573162&amp;no=1">
            <strong>https://www.coupang.com/vp/products/9786083376?itemId=29404892711&vend…</strong>
          </a></li></ul></section></body></html>"""
        _, product, _ = bot.parse_dealbada_detail(page)
        self.assertEqual(
            product,
            "https://www.dealbada.com/bbs/link.php?bo_table=deal_domestic&wr_id=573162&no=1",
        )


# 광고 경유 링크가 단계적으로 넘어가는 모습 (2026-12-07 실제 응답 그대로)
LINKPRICE_CLICK = (
    "http://click.linkprice.com/click.php?m=coupang&a=A100527415&l=9999&l_cd1=3"
    "&u_id=d_g_deal_domestic_573187&l_cd2=0"
    "&tu=https%3A%2F%2Fwww.coupang.com%2Fvp%2Fproducts%2F1919554060"
    "%3FvendorItemId%3D96076093181"
)
PURE_COUPANG = "https://www.coupang.com/vp/products/1919554060?vendorItemId=96076093181"

# 쿠팡 주소가 '…'로 잘린 경우: 글 안에는 link.php(경유 링크)만 남습니다.
DEALBADA_DETAIL_TRUNCATED = """<html><head><title>[쿠팡] 제주 감귤 10kg (11,750원/무료배송) > 국내핫딜</title></head>
<body><section id="bo_v_link"><ul><li>
  <a href="//www.dealbada.com/bbs/link.php?bo_table=deal_domestic&amp;wr_id=573162&amp;no=1">
    <strong>https://www.coupang.com/vp/products/9786083376?itemId=29404892711&vend…</strong>
  </a></li></ul></section>
<div id="bo_v_con">제주 감귤 10kg 특가입니다.</div></body></html>"""


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True, timeout=5
    )


class CoupangLinkUnwrapTest(unittest.IsolatedAsyncioTestCase):
    """경유 링크를 순수 쿠팡 주소로 바꾸는 부분."""

    def test_normalize_keeps_only_item_and_vendor_item(self):
        url = (
            "https://www.coupang.com/vp/products/1919554060"
            "?vendorItemId=96076093181&src=123&traid=abc&clickEventId=zzz"
        )
        self.assertEqual(
            bot.normalize_coupang_url(url),
            "https://www.coupang.com/vp/products/1919554060?vendorItemId=96076093181",
        )

    def test_normalize_drops_truncated_values(self):
        url = "https://www.coupang.com/vp/products/9786083376?itemId=29404892711&vend…"
        self.assertEqual(
            bot.normalize_coupang_url(url),
            "https://www.coupang.com/vp/products/9786083376?itemId=29404892711",
        )

    def test_normalize_rejects_non_coupang(self):
        self.assertEqual(bot.normalize_coupang_url("https://www.dealbada.com/bbs/link.php?no=1"), "")
        self.assertEqual(bot.normalize_coupang_url("https://notcoupang.com/vp/products/1"), "")
        self.assertEqual(bot.normalize_coupang_url(""), "")

    def test_coupang_url_in_decodes_percent_encoding(self):
        self.assertEqual(bot.coupang_url_in(LINKPRICE_CLICK), PURE_COUPANG)

    async def test_linkphp_redirect_becomes_pure_coupang(self):
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            if "dealbada.com/bbs/link.php" in str(request.url):
                return httpx.Response(302, headers={"location": LINKPRICE_CLICK})
            raise AssertionError(f"쿠팡이나 광고 서버까지 요청하면 안 됩니다: {request.url}")

        async with _mock_client(handler) as client:
            pure = await bot._unwrap_coupang_url(
                "https://www.dealbada.com/bbs/link.php?bo_table=deal_domestic&wr_id=573187&no=1",
                client,
            )
        self.assertEqual(pure, PURE_COUPANG)
        self.assertEqual(len(requested), 1)      # link.php 한 번만 읽고 끝

    async def test_second_hop_wrapper_with_url_param(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "link.php" in url:
                return httpx.Response(
                    302,
                    headers={
                        "location": "https://ad.example.com/r?url=https%3A%2F%2Fm.coupang.com%2Fvp%2Fproducts%2F2"
                    },
                )
            raise AssertionError(f"예상하지 않은 요청: {url}")

        async with _mock_client(handler) as client:
            pure = await bot._unwrap_coupang_url(
                "https://www.dealbada.com/bbs/link.php?no=1", client
            )
        self.assertEqual(pure, "https://m.coupang.com/vp/products/2")

    async def test_gives_up_when_no_coupang_found(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if "link.php" in str(request.url):
                return httpx.Response(302, headers={"location": "https://www.example.com/landing"})
            return httpx.Response(200, html="<html><body>광고 페이지</body></html>")

        async with _mock_client(handler) as client:
            pure = await bot._unwrap_coupang_url(
                "https://www.dealbada.com/bbs/link.php?no=1", client
            )
        self.assertEqual(pure, "")

    async def test_stops_after_configured_hops(self):
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            return httpx.Response(302, headers={"location": f"https://www.example.com/step{len(requested)}"})

        async with _mock_client(handler) as client:
            pure = await bot._unwrap_coupang_url("https://www.dealbada.com/bbs/link.php?no=1", client)
        self.assertEqual(pure, "")
        self.assertEqual(len(requested), bot.COUPANG_UNWRAP_HOPS + 1)

    async def test_enrich_turns_linkphp_into_pure_coupang(self):
        deal = bot._make_deal(
            "딜바다",
            "[쿠팡] 제주 감귤 10kg (11,750원/무료배송)",
            "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=573162",
        )

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "board.php" in url and "wr_id=573162" in url:
                return httpx.Response(200, html=DEALBADA_DETAIL_TRUNCATED)
            if "link.php" in url:
                return httpx.Response(302, headers={"location": LINKPRICE_CLICK})
            raise AssertionError(f"예상하지 않은 요청: {url}")

        old = bot.HOTDEAL_TRANSPORT
        bot.HOTDEAL_TRANSPORT = httpx.MockTransport(handler)
        try:
            await bot._enrich_hotdeals([deal])
        finally:
            bot.HOTDEAL_TRANSPORT = old

        self.assertEqual(deal["product_url"], PURE_COUPANG)
        text = bot.format_hotdeals([deal], status=["딜바다 1건"], conditions="", coupang_count=1)
        self.assertIn(PURE_COUPANG, text)
        self.assertNotIn("link.php", text)
        self.assertNotIn("linkprice", text)

    async def test_enrich_drops_link_when_nothing_pure_found(self):
        deal = bot._make_deal(
            "딜바다",
            "[쿠팡] 제주 감귤 10kg (11,750원/무료배송)",
            "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=573162",
        )

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "board.php" in url:
                return httpx.Response(200, html=DEALBADA_DETAIL_TRUNCATED)
            if "link.php" in url:
                return httpx.Response(302, headers={"location": "https://www.example.com/login"})
            return httpx.Response(200, html="<html><body>로그인 필요</body></html>")

        old = bot.HOTDEAL_TRANSPORT
        bot.HOTDEAL_TRANSPORT = httpx.MockTransport(handler)
        try:
            await bot._enrich_hotdeals([deal])
        finally:
            bot.HOTDEAL_TRANSPORT = old

        # 순수 쿠팡 주소를 못 찾았으니 상품 링크는 비우고, 핫딜 원글 링크만 남깁니다.
        self.assertEqual(deal["product_url"], "")
        self.assertIn("wr_id=573162", deal["url"])
        text = bot.format_hotdeals([deal], status=["딜바다 1건"], conditions="", coupang_count=1)
        self.assertNotIn("link.php", text)
        self.assertNotIn("상품:", text)
        self.assertIn("핫딜 글:", text)

    def test_format_never_shows_intermediary_link(self):
        deal = bot.parse_dealbada_list(DEALBADA_LIST, now=NOW)[1]
        deal["product_url"] = "https://www.dealbada.com/bbs/link.php?bo_table=deal_domestic&wr_id=1"
        text = bot.format_hotdeals([deal], status=["딜바다 4건"], conditions="", coupang_count=1)
        self.assertNotIn("link.php", text)


class FilterTest(unittest.TestCase):
    def setUp(self):
        self.deals = (
            bot.parse_dealbada_list(DEALBADA_LIST, now=NOW)
            + bot.parse_ppomppu_rss(PPOMPPU_RSS, now=NOW)
            + bot.parse_clien_list(CLIEN_LIST, now=NOW)
        )

    def test_coupang_only(self):
        names = [d["name"] for d in bot.filter_hotdeals(self.deals)]
        self.assertTrue(all("쿠팡" in d["mall"] for d in bot.filter_hotdeals(self.deals)))
        self.assertIn("제주 감귤 10kg (11,750원/무료배송)", names)

    def test_keyword(self):
        found = bot.filter_hotdeals(self.deals, query="감귤")
        self.assertEqual(len(found), 1)
        self.assertIn("감귤", found[0]["name"])

    def test_tag_staples(self):
        found = bot.filter_hotdeals(self.deals, tag="생필품")
        names = [d["name"] for d in found]
        # 세타필 로션은 '로션' 낱말로 생필품에 걸립니다.
        self.assertTrue(any("세타필" in n for n in names), names)
        self.assertFalse(any("감귤" in n for n in names), names)
        self.assertFalse(any("방한모자" in n for n in names), names)

    def test_tag_price_band(self):
        found = bot.filter_hotdeals(self.deals, tag="생필품", min_price=10000, max_price=19999)
        self.assertTrue(found)
        self.assertTrue(all(10000 <= d["price"] <= 19999 for d in found))

    def test_recent_hours(self):
        old = bot.filter_hotdeals(self.deals, recent_hours=1, now=NOW)
        self.assertTrue(all(
            (NOW - d["posted_at"]).total_seconds() <= 3600 for d in old if d["posted_at"]
        ))
        self.assertFalse(any("감귤" in d["name"] for d in old))   # 12-04 라 빠짐

    def test_price_filter_drops_unknown_price(self):
        deals = [bot._make_deal("딜바다", "[쿠팡] 가격 모름", "https://example.com/1")]
        self.assertEqual(bot.filter_hotdeals(deals, max_price=10000), [])

    def test_sort_popular_and_new(self):
        popular = bot.sort_hotdeals(self.deals, "인기")
        self.assertEqual(popular[0]["hits"], max(d["hits"] or 0 for d in self.deals))
        newest = bot.sort_hotdeals(self.deals, "최신")
        self.assertEqual(newest[0]["posted_at"], max(d["posted_at"] for d in self.deals))


class FormatTest(unittest.TestCase):
    def test_conditions_show_days_for_long_windows(self):
        self.assertEqual(bot._hotdeal_conditions(None, None, "", 48, ""), "최근 2일")
        self.assertEqual(bot._hotdeal_conditions(None, None, "", 336, ""), "최근 14일")
        self.assertEqual(bot._hotdeal_conditions(None, None, "", 6, ""), "최근 6시간")

    def test_answer_guide_asks_for_several_items_without_markdown(self):
        deal = bot.parse_dealbada_list(DEALBADA_LIST, now=NOW)[1]
        text = bot.format_hotdeals([deal], status=["딜바다 4건"], conditions="", coupang_count=1)
        self.assertIn("3~5건", text)
        self.assertIn("지어내지 마세요", text)
        self.assertIn("마크다운 문법", text)

    def test_lines_carry_price_time_and_links(self):
        deal = bot.parse_dealbada_list(DEALBADA_LIST, now=NOW)[1]
        deal["product_url"] = "https://www.coupang.com/vp/products/1"
        deal["desc"] = "설명 문장"
        text = bot.format_hotdeals([deal], status=["딜바다 4건"], conditions="최근 48시간", coupang_count=2)
        self.assertIn("쿠팡 핫딜 1건", text)
        self.assertIn("45,900원", text)
        self.assertIn("무료배송", text)
        self.assertIn("조회 1,252", text)
        self.assertIn("https://www.coupang.com/vp/products/1", text)
        self.assertIn("핫딜 글:", text)
        self.assertIn("설명 문장", text)


def _handler(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    if "dealbada" in host and "wr_id=573171" in str(request.url):
        return httpx.Response(200, html=DEALBADA_DETAIL)
    if "dealbada" in host and "wr_id" in str(request.url):
        return httpx.Response(404)
    if "dealbada" in host:
        return httpx.Response(200, html=DEALBADA_LIST)
    if "ppomppu" in host:
        return httpx.Response(200, content=PPOMPPU_RSS.encode("utf-8"),
                              headers={"content-type": "application/xml; charset=utf-8"})
    if "clien" in host:
        return httpx.Response(200, html=CLIEN_LIST)
    return httpx.Response(404)


class SearchToolTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.transport = httpx.MockTransport(_handler)
        self._old = bot.HOTDEAL_TRANSPORT
        bot.HOTDEAL_TRANSPORT = self.transport

    def tearDown(self):
        bot.HOTDEAL_TRANSPORT = self._old

    async def test_all_sources_combined(self):
        # 검색은 실제 현재 시각으로 48시간을 보므로, 예시 글이 오래되어도 걸리도록 넓혀 봅니다.
        text = await bot.search_coupang_hotdeals(recent_hours=24 * 14)
        self.assertIn("딜바다 12건", text)   # 1쪽 4건 × 3쪽 (같은 목록을 세 번 받음)
        self.assertIn("뽐뿌 3건", text)
        self.assertIn("클리앙 3건", text)
        self.assertIn("[쿠팡] 5건", text)          # 딜바다2 + 뽐뿌2 + 클리앙1
        self.assertIn("필립스 소닉케어 3100", text)
        # 딜바다 상세 글에서 채운 상품 링크
        self.assertIn("https://www.coupang.com/vp/products/6239624318", text)

    async def test_keyword_and_band(self):
        text = await bot.search_coupang_hotdeals(query="감귤")
        self.assertIn("감귤", text)
        self.assertNotIn("필립스", text)

        text = await bot.search_coupang_hotdeals(price_band="만원대", tag="생필품")
        self.assertIn("조건:", text)
        self.assertIn("10,000~19,999원", text)

    async def test_no_match_tells_why(self):
        text = await bot.search_coupang_hotdeals(query="존재하지않는상품")
        self.assertIn("조건에 맞는 쿠팡 핫딜이 없습니다", text)
        self.assertIn("그중 [쿠팡]", text)

    async def test_all_sources_down_is_quiet_signal(self):
        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("blocked", request=request)

        bot.HOTDEAL_TRANSPORT = httpx.MockTransport(boom)
        text = await bot.search_coupang_hotdeals()
        self.assertIn(bot.HOTDEAL_UNAVAILABLE, text)
        self.assertIn("응답 없음", text)


class ScheduledQuietTest(unittest.IsolatedAsyncioTestCase):
    async def test_hotdeal_unavailable_answer_is_not_sent(self):
        async def fake_ask_ai(chat_id, text, **kwargs):
            return f"⏰ 쿠팡 핫딜 확인\n{bot.HOTDEAL_UNAVAILABLE} (딜바다 응답 없음). 잠시 뒤 다시..."

        with mock.patch.object(bot, "ask_ai", fake_ask_ai):
            message = await bot.run_scheduled_check(
                1, "쿠팡 핫딜 확인", "search_coupang_hotdeals 로 쿠팡 핫딜 확인", True
            )
        self.assertEqual(message, "")

    async def test_paraphrased_unavailable_answer_is_not_sent(self):
        async def fake_ask_ai(chat_id, text, **kwargs):
            return "지금 핫딜 소스가 응답이 없어서 확인하지 못했어요."

        with mock.patch.object(bot, "ask_ai", fake_ask_ai):
            message = await bot.run_scheduled_check(
                1, "쿠팡 핫딜 확인", "search_coupang_hotdeals 로 쿠팡 핫딜 확인", True
            )
        self.assertEqual(message, "")

    async def test_real_deal_answer_is_sent(self):
        async def fake_ask_ai(chat_id, text, **kwargs):
            return "쿠팡에 전동칫솔 45,900원 특가가 올라왔어요. https://www.coupang.com/vp/products/1"

        with mock.patch.object(bot, "ask_ai", fake_ask_ai):
            message = await bot.run_scheduled_check(
                1, "쿠팡 핫딜 확인", "search_coupang_hotdeals 로 쿠팡 핫딜 확인", True
            )
        self.assertIn("전동칫솔 45,900원", message)


class DispatchTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_tool_dispatches_hotdeal_search(self):
        transport = httpx.MockTransport(_handler)
        old = bot.HOTDEAL_TRANSPORT
        bot.HOTDEAL_TRANSPORT = transport
        try:
            text = await bot.run_tool(
                "search_coupang_hotdeals",
                {"query": "칫솔", "max_items": 3, "tag": "", "sort": "인기"},
                1,
            )
        finally:
            bot.HOTDEAL_TRANSPORT = old
        self.assertIn("필립스 소닉케어 3100", text)
        self.assertNotIn("도구 실행 중 오류", text)


class ToolSchemaTest(unittest.TestCase):
    def test_tool_is_registered_with_filters(self):
        spec = next(t for t in bot.TOOLS if t["function"]["name"] == "search_coupang_hotdeals")
        props = spec["function"]["parameters"]["properties"]
        for key in ("query", "max_items", "min_price", "max_price", "price_band", "tag", "recent_hours", "sort"):
            self.assertIn(key, props)
        self.assertIn("search_coupang_hotdeals", bot.system_prompt())

    def test_prompt_explains_scheduled_alerts(self):
        self.assertIn("only_if_matched", bot.TOOL_GUIDE)
        self.assertIn("search_coupang_hotdeals", bot.TOOL_GUIDE)


if __name__ == "__main__":
    unittest.main()
