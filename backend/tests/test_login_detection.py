"""扫码登录判定测试：覆盖京东新版 cookie 改名 + 页面 URL 兜底 + 假成功防护。

2026-12-04 两轮报障：
1) 京东/拼多多页面已登录、cookie 也拿到了，但 wait_login 一直超时；
   修复：新增 LOGIN_COOKIES 新版组合 + LOGGED_IN_URL_PARTS + login_redirect_ok。
2) 京东改成从 home.jd.com 入口出码后，人没扫码就报「绑定成功」；
   根因：未登录也停在 home.jd.com，旧逻辑把 URL 兜底直接当成功。
   修复：京东改走 passport 扫码页；成功必须「cookie 指纹变化 + 真校验通过」。
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_jd_mobile_login_landing_detected(self):
        """手机验证码登录成功后的落地页也要判成功。"""
        from scrapers import JdScraper
        s = JdScraper("tester", Path("/tmp"), Path("/tmp"))
        self.assertTrue(s.login_redirect_ok(
            _FakePage("https://m.jd.com/mycenter/index.html")))
        self.assertTrue(s.login_redirect_ok(
            _FakePage("https://home.m.jd.com/index.html")))
        self.assertTrue(s.login_redirect_ok(_FakePage("https://m.jd.com/")))
        # 手机登录页本身（含 login/passport）仍不能算成功。
        self.assertFalse(s.login_redirect_ok(
            _FakePage("https://passport.jd.com/uc/login")))
        self.assertFalse(s.login_redirect_ok(_FakePage(
            "https://plugin.m.jd.com/login/login?appid=300&returnurl=https%3A%2F%2Fm.jd.com%2F")))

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


class PddSessionPageTest(unittest.TestCase):
    """拼多多页面级会话判定：登录页/匿名壳不能再被当已登录（2026-12-19）。"""

    LOGIN_HTML = (
        "<!DOCTYPE html><html><head><title>登录</title></head><body>"
        "手机登录\n扫码登录\n发送验证码\n登录\n同意服务协议与隐私政策"
        "</body></html>"
    )
    RAW_OK = ("<html><title>我的快递</title><body>"
              '<script>window.rawData = {"store":{"phoneList":'
              '[{"mock_mobile":"188****1072"}]}};\n</script></body></html>')
    RAW_EMPTY = ("<html><title>我的快递</title><body>"
                 '<script>window.rawData = {"store":{"phoneList":[]}};\n</script>'
                 "</body></html>")
    SHELL = "<html><title>我的快递</title><body>暂无全部的包裹</body></html>"

    def _scraper(self):
        from scrapers import PddScraper
        return PddScraper("tester", Path("/tmp"), Path("/tmp"))

    def test_login_page_is_not_logged_in(self):
        s = self._scraper()
        self.assertFalse(s._page_session_ok(self.LOGIN_HTML, []))
        self.assertIn("登录页", s._page_session_note)

    def test_login_page_without_title_markers_still_detected(self):
        s = self._scraper()
        html = "<div>手机登录 扫码登录 发送验证码</div>"
        self.assertFalse(s._page_session_ok(html, []))

    def test_rawdata_with_phone_still_logged_in(self):
        s = self._scraper()
        self.assertTrue(s._page_session_ok(self.RAW_OK, []))

    def test_rawdata_with_empty_phone_is_logged_out(self):
        s = self._scraper()
        self.assertFalse(s._page_session_ok(self.RAW_EMPTY, []))

    def test_shell_without_markers_keeps_legacy_lenient(self):
        s = self._scraper()
        self.assertTrue(s._page_session_ok(self.SHELL, []))

    def test_packages_present_always_logged_in(self):
        s = self._scraper()
        self.assertTrue(s._page_session_ok("", [{"pickup_code": "1-2-3"}]))


class _FakeJdPage:
    def __init__(self, text: str, url: str = "https://trade.m.jd.com/order/orderlist_jdm.shtml"):
        self.text = text
        self.url = url

    def goto(self, *a, **kw):
        pass

    def wait_for_timeout(self, *a, **kw):
        pass

    def inner_text(self, *a, **kw):
        return self.text

    def close(self):
        pass


class _FakeCtxPage:
    def __init__(self, names: list[str], page: _FakeJdPage):
        self._names = names
        self._page = page

    def cookies(self):
        return [{"name": n} for n in self._names]

    def new_page(self):
        return self._page


class JdRealLoginTest(unittest.TestCase):
    def test_jd_uses_passport_login_page(self):
        from scrapers import LOGIN_URLS, JdScraper
        url = LOGIN_URLS.get("jd", "")
        self.assertIn("passport.jd.com", url)
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        # 登录页绝不能被 login_redirect_ok 当成「已登录」
        self.assertFalse(s.login_redirect_ok(_FakePage(url)))

    def test_jd_confirm_rejects_anonymous_order_page(self):
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        ctx = _FakeCtxPage(["JSESSIONID", "__jda"],
                           _FakeJdPage("你好，请登录  免费注册  立即登录"))
        self.assertFalse(s.login_confirmed(ctx), "匿名页不能算真登录")

    def test_jd_confirm_accepts_real_order_page(self):
        from scrapers import JdScraper
        s = JdScraper("t", Path("/tmp"), Path("/tmp"))
        ctx = _FakeCtxPage(["JSESSIONID", "__jda"],
                           _FakeJdPage("我的京东  我的订单  待收货 2"))
        self.assertTrue(s.login_confirmed(ctx), "订单页出现真实身份才算登录")

    def test_no_cookie_change_never_counts_as_login(self):
        """人没扫码、cookie 没变：即使 URL 看着像落地页，也绝不能报成功。"""
        import scrapers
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
                return True

            def _cookie_fingerprint(self, ctx):
                return {"same": "1"}

            def login_confirmed(self, ctx):
                self.confirm_calls += 1
                return True

        s = Stub()
        clock = [0.0]
        with patch.object(scrapers.time, "time", lambda: clock[0]), \
                patch.object(scrapers.time, "sleep",
                             lambda sec: clock.__setitem__(0, clock[0] + sec)), \
                patch.object(scrapers, "atomic_write", lambda *a, **k: None):
            ok = s.wait_login(_FakeCtxPage([], _FakePage("https://home.jd.com/")),
                              _FakePage("https://home.jd.com/"), Path("/tmp/q.png"),
                              timeout=40, interval=15)
        self.assertFalse(ok)
        self.assertEqual(s.confirm_calls, 0)

    def test_cookie_change_triggers_real_confirm(self):
        import scrapers
        from scrapers import JdScraper

        class Stub(JdScraper):
            def __init__(self):
                super().__init__("t", Path("/tmp"), Path("/tmp"))
                self.fp = iter([{"same": "1"}, {"same": "1"}, {"new": "2"}])
                self.confirm_calls = 0

            def _refresh_qr_if_needed(self, page):
                pass

            def _shot(self, page, timeout=12.0):
                return b"png"

            def is_logged_in(self, ctx):
                return True

            def login_redirect_ok(self, page):
                return True

            def _cookie_fingerprint(self, ctx):
                return next(self.fp, {"new": "2"})

            def login_confirmed(self, ctx):
                self.confirm_calls += 1
                return True

        s = Stub()
        clock = [0.0]
        with patch.object(scrapers.time, "time", lambda: clock[0]), \
                patch.object(scrapers.time, "sleep",
                             lambda sec: clock.__setitem__(0, clock[0] + sec)), \
                patch.object(scrapers, "atomic_write", lambda *a, **k: None):
            ok = s.wait_login(_FakeCtxPage([], _FakePage("https://home.jd.com/")),
                              _FakePage("https://home.jd.com/"), Path("/tmp/q.png"),
                              timeout=40, interval=15)
        self.assertTrue(ok)
        self.assertEqual(s.confirm_calls, 1)

    def test_orders_page_triggers_confirm_even_if_cookie_unchanged(self):
        """协助登录：拼多多已到 orders.html 但 cookie 指纹没变，也必须真校验。

        2026-12-05 用户实测：手机验证码登录成功后页面停在 orders.html（能看到订单），
        但平台复用了同名同值的 session cookie，cookie 指纹与 baseline 相同，
        旧逻辑 `if not scanned: continue` 静默卡住，直到超时都不判成功。
        兜底用「深度业务页 URL」触发真校验；安全性由 login_confirmed 的身份校验保证。
        """
        import scrapers
        from scrapers import PddScraper

        class Stub(PddScraper):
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
                return True

            def _cookie_fingerprint(self, ctx):
                return {"same": "1"}  # 始终不变

            def login_confirmed(self, ctx):
                self.confirm_calls += 1
                return True  # 真校验通过（页面里有绑定手机号/包裹）

        s = Stub()
        clock = [0.0]
        url = "https://mobile.pinduoduo.com/orders.html?type=0"
        with patch.object(scrapers.time, "time", lambda: clock[0]), \
                patch.object(scrapers.time, "sleep",
                             lambda sec: clock.__setitem__(0, clock[0] + sec)), \
                patch.object(scrapers, "atomic_write", lambda *a, **k: None):
            ok = s.wait_login(_FakeCtxPage([], _FakePage(url)),
                              _FakePage(url), Path("/tmp/q.png"),
                              timeout=120, interval=15)
        self.assertTrue(ok, "页面已到订单页应触发真校验并判成功")
        self.assertGreaterEqual(s.confirm_calls, 1)

    def test_home_page_without_cookie_change_still_fails(self):
        """反例：只停在首页(home.jd.com)且 cookie 没变，不能被兜底误判成功。"""
        import scrapers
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
                return True

            def _cookie_fingerprint(self, ctx):
                return {"same": "1"}

            def login_confirmed(self, ctx):
                self.confirm_calls += 1
                return True

        s = Stub()
        clock = [0.0]
        url = "https://home.jd.com/"
        with patch.object(scrapers.time, "time", lambda: clock[0]), \
                patch.object(scrapers.time, "sleep",
                             lambda sec: clock.__setitem__(0, clock[0] + sec)), \
                patch.object(scrapers, "atomic_write", lambda *a, **k: None):
            ok = s.wait_login(_FakeCtxPage([], _FakePage(url)),
                              _FakePage(url), Path("/tmp/q.png"),
                              timeout=120, interval=15)
        self.assertFalse(ok, "仅停首页且 cookie 未变，不能判成功")
        self.assertEqual(s.confirm_calls, 0)


class MobileLoginSwitchTest(unittest.TestCase):
    def test_switch_mobile_login_overrides_ua_and_navigates(self):
        """切手机登录：必须用 CDP 覆盖 UA/视口再跳转，且目标来自白名单。"""
        from scrapers import JdScraper, MOBILE_LOGIN_TARGETS, UA_MOBILE

        sent = []

        class _Cdp:
            def send(self, method, params):
                sent.append((method, params))

            def detach(self):
                sent.append(("detach", {}))

        class _Ctx:
            def new_cdp_session(self, page):
                return _Cdp()

        class _Page:
            url = ""

            def __init__(self):
                self.context = _Ctx()
                self.goto_url = ""

            def goto(self, url, **kw):
                self.goto_url = url
                self.url = url

            def wait_for_timeout(self, ms):
                pass

        page = _Page()
        s = JdScraper("tester", Path("/tmp"), Path("/tmp"))
        out = s.switch_mobile_login(page, "jd-h5")

        self.assertEqual(out, MOBILE_LOGIN_TARGETS["jd-h5"]["url"])
        # 必须是手机 H5 登录页；passport.jd.com 是 PC 扫码页，覆盖 UA 也没用。
        self.assertTrue(page.goto_url.startswith("https://plugin.m.jd.com/login/login?"))
        self.assertIn("returnurl=https%3A%2F%2Fm.jd.com%2F", page.goto_url)
        methods = [m for m, _ in sent]
        self.assertIn("Network.setUserAgentOverride", methods)
        self.assertIn("Emulation.setDeviceMetricsOverride", methods)
        self.assertIn("Emulation.setTouchEmulationEnabled", methods)
        ua_call = [p for m, p in sent if m == "Network.setUserAgentOverride"][0]
        self.assertEqual(ua_call["userAgent"], UA_MOBILE)
        metric = [p for m, p in sent if m == "Emulation.setDeviceMetricsOverride"][0]
        self.assertTrue(metric["mobile"])
        # CDP 会话必须保活：detach 后 UA/视口会被还原，页面变回电脑版。
        self.assertNotIn("detach", methods)
        self.assertIsNotNone(getattr(page, "_fp_mobile_cdp", None))

    def test_switch_mobile_login_rejects_unknown_target(self):
        from scrapers import JdScraper
        s = JdScraper("tester", Path("/tmp"), Path("/tmp"))
        with self.assertRaises(ValueError):
            s.switch_mobile_login(object(), "https://evil.com")


if __name__ == "__main__":
    unittest.main()
