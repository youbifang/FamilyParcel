"""扫码登录判定测试：覆盖京东新版 cookie 改名 + 页面 URL 兜底。

2026-12-04 用户报障：京东/拼多多页面已登录成功、关键 cookie 也拿到了，
但 wait_login 一直超时不保存 state。根因：
- 京东扫码改走 aq.jd.com 安全验证，不再下发 pt_key/pt_pin，
  旧 is_logged_in 永远 False；
- 拼多多 phoneList 中间态误判失效。
修复：新增 LOGIN_COOKIES 新版组合 + LOGGED_IN_URL_PARTS + login_redirect_ok。
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

# scrapers.py 顶部 import playwright；本测试只验证登录判定纯逻辑，
# 不需要真实浏览器。本机/CI 未装 playwright 时注入桩模块，避免 import 失败。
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
BACKEND = ROOT / "backend"
HUB = ROOT / "hub"
for p in (str(BACKEND), str(HUB)):
    if p not in sys.path:
        sys.path.insert(0, p)


class _FakePage:
    def __init__(self, url: str):
        self.url = url


class _FakeCtx:
    def __init__(self, names: list[str]):
        self._names = names

    def cookies(self):
        return [{"name": n} for n in self._names]


class LoginDetectionTest(unittest.TestCase):
    def test_jd_new_cookie_combo_accepted(self):
        from scrapers import JdScraper, LOGIN_COOKIES
        s = JdScraper("tester", Path("/tmp"), Path("/tmp"))
        # 新版扫码落地首页的 cookie：无 pt_key/pt_pin，但有 JSESSIONID + __jda
        ctx = _FakeCtx(["3AB9D23F7A4B3C9B", "JSESSIONID", "__jda", "__jdu"])
        self.assertIn(["JSESSIONID", "__jda"], LOGIN_COOKIES["jd"])
        self.assertTrue(s.is_logged_in(ctx), "新版京东 cookie 组合应判为已登录")

    def test_jd_old_cookie_combo_still_accepted(self):
        from scrapers import JdScraper
        s = JdScraper("tester", Path("/tmp"), Path("/tmp"))
        self.assertTrue(s.is_logged_in(_FakeCtx(["pt_key", "pt_pin"])))

    def test_jd_redirect_url_detected(self):
        from scrapers import JdScraper
        s = JdScraper("tester", Path("/tmp"), Path("/tmp"))
        self.assertTrue(s.login_redirect_ok(_FakePage("https://home.jd.com/index.html")))
        self.assertFalse(s.login_redirect_ok(
            _FakePage("https://passport.jd.com/new/login.aspx?x=1")))
        self.assertFalse(s.login_redirect_ok(
            _FakePage("https://aq.jd.com/certified/index?o=LOGIN")))

    def test_pdd_redirect_url_detected(self):
        from scrapers import PddScraper
        s = PddScraper("tester", Path("/tmp"), Path("/tmp"))
        self.assertTrue(s.login_redirect_ok(
            _FakePage("https://mobile.pinduoduo.com/index.html?refer_page_name=login")))
        self.assertTrue(s.login_redirect_ok(
            _FakePage("https://mobile.pinduoduo.com/personal.html")))
        # 登录页本身绝不能算成功（URL 里带 login.html，被 bad 列表命中）
        self.assertFalse(s.login_redirect_ok(
            _FakePage("https://mobile.pinduoduo.com/login.html")))

    def test_login_page_never_counts_as_logged_in(self):
        """登录页里带 'login' 字样，任何平台都不能据此判成功。"""
        from scrapers import JdScraper, TaobaoScraper
        for s, url in [
            (JdScraper("t", Path("/tmp"), Path("/tmp")),
             "https://home.jd.com/login.html"),
            (TaobaoScraper("t", Path("/tmp"), Path("/tmp")),
             "https://i.taobao.com/login"),
        ]:
            self.assertFalse(s.login_redirect_ok(_FakePage(url)), url)

    def test_taobao_redirect_url_detected(self):
        from scrapers import TaobaoScraper
        s = TaobaoScraper("tester", Path("/tmp"), Path("/tmp"))
        self.assertTrue(s.login_redirect_ok(
            _FakePage("https://i.taobao.com/my_itaobao")))


if __name__ == "__main__":
    unittest.main()
