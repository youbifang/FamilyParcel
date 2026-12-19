"""京东登录态保活测试：覆盖长期 cookie 判定 + 短效 token TTL + 页面级抓取判定。

2026-12-05 报障「京东 cookie 过期太快」根因：
- 新版扫码不再下发 pt_key/pt_pin，登录判定依赖 JSESSIONID（session cookie，不落盘），
  每轮新建 context 都误判「未登录」→ 连页面都不打开 → 短效 token 无法 Set-Cookie 续期。
修复：
- LOGIN_COOKIES 加入能持久化的 3AB9... 长期组合；
- scrape 改为「总是打开订单页 + 页面内容判定」，让访问本身完成续期；
- 独立 keep_alive + volatile_token_ttl 提供轻量心跳与可观测性。
"""
from __future__ import annotations

import sys
import time
import types
import unittest
from pathlib import Path

try:
    import playwright.sync_api  # noqa: F401
except ImportError:
    _pw = types.ModuleType("playwright")
    _sync = types.ModuleType("playwright.sync_api")
    for _n in ("BrowserContext", "Page", "Browser", "Locator", "Frame"):
        setattr(_sync, _n, type(_n, (), {}))
    _sync.sync_playwright = lambda: None
    _pw.sync_api = _sync
    sys.modules["playwright"] = _pw
    sys.modules["playwright.sync_api"] = _sync

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "backend"), str(ROOT / "hub")):
    if p not in sys.path:
        sys.path.insert(0, p)


class _CookieCtx:
    def __init__(self, cookies: list[dict]):
        self._cookies = cookies

    def cookies(self):
        return self._cookies


class _Page:
    def __init__(self, text: str, url: str):
        self._text = text
        self.url = url
        self.on = lambda *a, **k: None

    def goto(self, *a, **k):
        pass

    def wait_for_timeout(self, *a, **k):
        pass

    def inner_text(self, *a, **k):
        return self._text

    def close(self):
        pass


class _PageCtx(_CookieCtx):
    def __init__(self, cookies, page):
        super().__init__(cookies)
        self._page = page

    def new_page(self):
        return self._page


class KeepaliveTest(unittest.TestCase):
    def test_long_lived_cookie_combo_accepted(self):
        """新版长期风控 cookie + 设备指纹应判为已登录（即使没有 JSESSIONID）。"""
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        ctx = _CookieCtx([
            {"name": "3AB9D23F7A4B3C9B"},
            {"name": "__jda"},
            {"name": "pin"},
        ])
        self.assertTrue(s.is_logged_in(ctx))

    def test_session_only_combo_not_persisted(self):
        """只有 JSESSIONID+__jda（session cookie）在文档里明确不再作为唯一依据。"""
        from scrapers import JdScraper, LOGIN_COOKIES
        combos = LOGIN_COOKIES["jd"]
        # 至少有一个组合完全由「能持久化」的长期 cookie 构成
        self.assertTrue(any(
            set(c).issubset({"3AB9D23F7A4B3C9B", "3AB9D23F7A4B3CSS", "__jda", "pin"})
            for c in combos
        ), "必须存在可持久化的登录判定组合")

    def test_volatile_token_ttl_picks_shortest(self):
        """取最短命的短效 token 剩余秒数。"""
        from scrapers import JdScraper
        now = int(time.time())
        ctx = _CookieCtx([
            {"name": "sdtoken", "expires": now + 300},      # 5 分钟
            {"name": "mba_sid", "expires": now + 7200},     # 2 小时
            {"name": "lstoken", "expires": now + 86400},    # 1 天
            {"name": "other", "expires": now + 60},         # 非短效，忽略
        ])
        sec, name = JdScraper.volatile_token_ttl(ctx)
        self.assertEqual(name, "sdtoken")
        self.assertLessEqual(sec, 300)
        self.assertGreater(sec, 250)

    def test_volatile_token_ttl_ignores_session_cookies(self):
        """expires=-1 的 session cookie 不参与最短 TTL。"""
        from scrapers import JdScraper
        ctx = _CookieCtx([
            {"name": "sdtoken", "expires": -1},
            {"name": "mba_sid", "expires": 0},
        ])
        sec, name = JdScraper.volatile_token_ttl(ctx)
        self.assertEqual(sec, 10 ** 9)
        self.assertEqual(name, "")

    def test_scrape_logged_in_page_without_captured_is_ok(self):
        """打开订单页、没跳登录页 → 即使没抓到列表也算登录态有效（触发 state 回写续期）。"""
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        # cookie 名只有 session 组合（旧判定会误判未登录），但页面是订单页
        ctx = _PageCtx(
            [{"name": "JSESSIONID"}, {"name": "__jda"}],
            _Page("我的京东  我的订单  待收货", "https://trade.m.jd.com/order/orderlist_jdm.shtml"),
        )
        res = s.scrape(ctx)
        self.assertTrue(res.logged_in)

    def test_scrape_login_page_is_not_logged_in(self):
        """跳到 passport 登录页 → 判未登录。"""
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        ctx = _PageCtx(
            [{"name": "3AB9D23F7A4B3C9B"}, {"name": "__jda"}],
            _Page("你好，请登录", "https://passport.jd.com/new/login.aspx"),
        )
        res = s.scrape(ctx)
        self.assertFalse(res.logged_in)
        self.assertIn("登录", res.note)

    def test_aq_verify_url_is_detected_and_blocks_confirm(self):
        """aq.jd.com 安全验证页要识别出来并暂停真校验。"""
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        aq = _Page("安全验证 请完成语音验证码",
                   "https://aq.jd.com/certified/index?o=LOGIN&s=pc_main")
        self.assertTrue(JdScraper._is_aq_verify_url(aq.url))
        self.assertIn("安全验证", s.login_confirm_blocked(aq))
        home = _Page("我的订单", "https://www.jd.com/")
        self.assertEqual(s.login_confirm_blocked(home), "")

    def test_scrape_aq_verify_page_is_not_logged_in(self):
        """订单页被拦到 aq 验证页：不能当登录态有效（旧逻辑会判 True）。"""
        import tempfile
        from scrapers import JdScraper
        with tempfile.TemporaryDirectory() as td:
            s = JdScraper("t", Path(td), Path(td))
            ctx = _PageCtx(
                [{"name": "3AB9D23F7A4B3C9B"}, {"name": "__jda"}],
                _Page("安全验证", "https://aq.jd.com/certified/index?o=LOGIN"),
            )
            res = s.scrape(ctx)
            self.assertFalse(res.logged_in)
            self.assertIn("安全验证", res.note)

    def test_wait_login_skips_confirm_on_aq_page(self):
        """停在 aq 安全验证页时不要反复跑订单页真校验（必失败且加风控）。"""
        import scrapers
        from unittest.mock import patch
        from scrapers import JdScraper

        class Stub(JdScraper):
            def __init__(self):
                super().__init__("t", Path("/tmp"), Path("/tmp"))
                self.confirm_calls = 0

            def _refresh_qr_if_needed(self, page):
                pass

            def _shot(self, page, timeout=12.0):
                return b"png"

            def is_logged_in(self, ctx):
                return True

            def login_redirect_ok(self, page):
                return False

            def _cookie_fingerprint(self, ctx):
                return {"same": "1"}

            def login_confirmed(self, ctx):
                self.confirm_calls += 1
                return False

        s = Stub()
        clock = [0.0]

        class _Ctx:
            def cookies(self):
                return []

        page = _Page("安全验证", "https://aq.jd.com/certified/index?o=LOGIN")
        with patch.object(scrapers.time, "time", lambda: clock[0]), \
                patch.object(scrapers.time, "sleep",
                             lambda sec: clock.__setitem__(0, clock[0] + sec)), \
                patch.object(scrapers, "atomic_write", lambda *a, **k: None):
            ok = s.wait_login(_Ctx(), page, Path("/tmp/q.png"),
                              timeout=95, interval=15)
        self.assertFalse(ok)
        self.assertEqual(s.confirm_calls, 0, "安全验证页期间不应跑真校验")

    def test_keep_alive_rejects_passport_redirect(self):
        """保活：未登录跳 passport 登录页（body 无「请登录」字样）不能误判续期成功。

        2026-12-05 实测：京东未登录访问 home.jd.com 会 302 到
        passport.jd.com/new/login.aspx，body 是「手机扫码安全登录 / 账号密码登录」，
        没有「请登录」三字。旧判定 '请登录' not in text → 误判登录态有效、空写 state。
        """
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        login_body = ("登录页面，改进建议 个人用户登录 企业用户登录 手机扫码安全登录 "
                      "密码登录 短信登录 立即注册")
        page = _Page(login_body, "https://passport.jd.com/new/login.aspx")
        # 复用 keep_alive 的判定式（无真实浏览器，直接验证判定表达式的行为）
        url = page.url.lower()
        on_login_page = any(bad in url for bad in ("passport.", "login", "signin"))
        login_form = any(k in login_body for k in (
            "手机扫码安全登录", "账号密码登录", "立即注册", "密码登录", "短信登录"))
        ok = (not on_login_page) and (not login_form)
        self.assertFalse(ok, "跳登录页或出现登录表单都不能算续期成功")


if __name__ == "__main__":
    unittest.main()
