import json
import os
import sys
import unittest
import urllib.parse
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import auth  # noqa: E402,F401  先导入 auth 打破 notify→core→auth 的循环导入
from app import notify  # noqa: E402


class FakeAuth:
    def __init__(self, values):
        self.values = values

    def get_setting(self, key):
        return self.values.get(key)


class NotifyConfigTest(unittest.TestCase):
    def test_config_with_auth(self):
        auth = FakeAuth({"smtp_host": "smtp.example.com", "smtp_port": "587",
                         "smtp_pass": "", "overdue_hours": "12"})
        cfg = notify.config_with_auth({"smtp_host": "old", "smtp_port": "465",
                                       "dry_run": True}, auth)
        self.assertEqual(cfg["smtp_host"], "smtp.example.com")
        self.assertEqual(cfg["smtp_port"], "587")
        self.assertNotIn("smtp_pass", cfg)  # 空密码不覆盖运行配置
        self.assertEqual(cfg["overdue_hours"], "12")
        self.assertTrue(cfg["dry_run"])


class NotifyChannelTest(unittest.TestCase):
    def test_email_requires_smtp_config(self):
        ok, msg = notify.test_channel({}, "email", "me@example.com")
        self.assertFalse(ok)
        self.assertIn("SMTP", msg)

    def test_email_validation(self):
        cfg = {"smtp_host": "smtp.example.com", "smtp_from": "bot@example.com"}
        ok, msg = notify.test_channel(cfg, "email", "not-an-email")
        self.assertFalse(ok)
        self.assertIn("邮箱", msg)

    @patch("app.notify.send_email", return_value=True)
    def test_email_success(self, send):
        cfg = {"smtp_host": "smtp.example.com", "smtp_from": "bot@example.com"}
        ok, msg = notify.test_channel(cfg, "email", "me@example.com")
        self.assertTrue(ok)
        self.assertIn("已发送", msg)
        send.assert_called_once()

    def test_bark_key_validation(self):
        ok, msg = notify.test_channel({}, "bark", "bad key!")
        self.assertFalse(ok)
        self.assertIn("Bark", msg)

    def test_bark_local_url_rejected(self):
        ok, msg = notify.test_channel({}, "bark", "http://127.0.0.1/abc")
        self.assertFalse(ok)
        self.assertIn("公网", msg)

    @patch("app.notify.dispatch", return_value=True)
    def test_webhook_success(self, dispatch):
        ok, msg = notify.test_channel({}, "webhook", "https://example.com/hook")
        self.assertTrue(ok)
        self.assertIn("已发送", msg)
        dispatch.assert_called_once()

    def test_telegram_target_validation(self):
        ok, msg = notify.test_channel({}, "telegram", "123456:abc")
        self.assertFalse(ok)
        self.assertIn("Telegram", msg)

    def test_wecom_rejects_other_hosts(self):
        ok, msg = notify.test_channel({}, "wecom", "https://example.com/hook?key=abc")
        self.assertFalse(ok)
        self.assertIn("企业微信", msg)

    def test_dingtalk_requires_access_token(self):
        ok, msg = notify.test_channel({}, "dingtalk", "https://oapi.dingtalk.com/robot/send")
        self.assertFalse(ok)
        self.assertIn("钉钉", msg)

    @patch("app.notify.dispatch", return_value=True)
    def test_telegram_success(self, dispatch):
        target = "123456789:AA" + "x" * 33 + "|123456789"
        ok, msg = notify.test_channel({}, "telegram", target)
        self.assertTrue(ok)
        self.assertIn("已发送", msg)
        dispatch.assert_called_once()

    def test_unknown_channel(self):
        ok, msg = notify.test_channel({}, "sms", "123")
        self.assertFalse(ok)
        self.assertIn("不支持", msg)


class NotifyPrefsTest(unittest.TestCase):
    def test_all_channels_have_defaults(self):
        self.assertTrue(set(notify.CHANNEL_IDS).issubset(
            {"bark", "email", "telegram", "wecom", "dingtalk", "webhook"}))
        for channel in notify.CHANNEL_IDS:
            self.assertIn(channel, notify.CHANNEL_LABELS)


class FakeResponse:
    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class NotifyPayloadTest(unittest.TestCase):
    """真实 payload 内容校验：标题/正文/中文编码，杜绝 title/body 字面量覆盖。"""

    def _capture(self, target, text, title, send_fn):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["data"] = req.data
            captured["headers"] = dict(req.headers)
            if "telegram" in req.full_url:
                return FakeResponse(200, b'{"ok":true}')
            if "qyapi" in req.full_url or "dingtalk" in req.full_url:
                return FakeResponse(200, b'{"errcode":0}')
            return FakeResponse(200, b"{}")

        with patch("app.notify.urllib.request.urlopen", side_effect=fake_urlopen):
            result = send_fn(target, text, title)
        return result, captured

    def test_bark_bare_key_sends_clean_url_and_utf8_body(self):
        ok, cap = self._capture(
            "AbCdEf123456", "记得取快递 · 中文正文", "超时未取提醒", notify.send_bark)
        self.assertTrue(ok)
        self.assertEqual(cap["url"], "https://api.day.app/AbCdEf123456")
        body = json.loads(cap["data"].decode("utf-8"))
        self.assertEqual(body["title"], "超时未取提醒")
        self.assertEqual(body["body"], "记得取快递 · 中文正文")
        self.assertIn("charset=utf-8", cap["headers"].get("Content-type", ""))

    def test_bark_url_with_title_body_path_is_stripped(self):
        # 用户填了 Bark 文档示例整串：路径里的 title/body 不能被服务端当成正文。
        ok, cap = self._capture(
            "https://api.day.app/AbCdEf123456/title/body",
            "这是真正的正文", "家庭留言", notify.send_bark)
        self.assertTrue(ok)
        self.assertEqual(cap["url"], "https://api.day.app/AbCdEf123456",
                         "URL 路径里的 title/body 占位符必须剥离")
        body = json.loads(cap["data"].decode("utf-8"))
        self.assertEqual(body["title"], "家庭留言")
        self.assertEqual(body["body"], "这是真正的正文")
        self.assertNotIn("\\u", cap["data"].decode("utf-8"), "中文不能被转义成 \\uXXXX")

    def test_bark_self_hosted_keeps_origin_drops_path(self):
        ok, cap = self._capture(
            "https://bark.example.com:8443/AbCdEf123456/title/body",
            "自建服务正文", "提醒", notify.send_bark)
        self.assertTrue(ok)
        self.assertEqual(cap["url"], "https://bark.example.com:8443/AbCdEf123456")

    def test_bark_sends_browser_user_agent(self):
        # 自建 Bark（及前置反代/CDN/WAF）会屏蔽 urllib 默认 UA 返回 403，
        # 必须带常见浏览器 UA，官方 api.day.app 也兼容。
        ok, cap = self._capture(
            "https://bark.example.com/AbCdEf123456?group=example&ttl=600",
            "自建服务正文", "提醒", notify.send_bark)
        self.assertTrue(ok)
        ua = cap["headers"].get("User-agent", "")
        self.assertIn("Mozilla/5.0", ua, f"请求缺少浏览器 UA，实际头: {cap['headers']}")
        self.assertNotIn("Python-urllib", ua)

    def test_webhook_sends_browser_user_agent(self):
        ok, cap = self._capture(
            "https://example.com/hook", "中文正文内容", "提醒标题", notify.send_webhook)
        self.assertTrue(ok)
        ua = cap["headers"].get("User-agent", "")
        self.assertIn("Mozilla/5.0", ua, f"请求缺少浏览器 UA，实际头: {cap['headers']}")

    def test_webhook_utf8_body(self):
        ok, cap = self._capture(
            "https://example.com/hook", "中文正文内容", "提醒标题", notify.send_webhook)
        self.assertTrue(ok)
        body = json.loads(cap["data"].decode("utf-8"))
        self.assertEqual(body["title"], "提醒标题")
        self.assertEqual(body["text"], "中文正文内容")
        self.assertNotIn("\\u", cap["data"].decode("utf-8"))

    def test_telegram_encodes_chinese_text(self):
        target = "123456789:AA" + "x" * 33 + "|123456789"
        ok, cap = self._capture(target, "中文正文", "标题", notify.send_telegram)
        self.assertTrue(ok)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(cap["url"]).query) \
            if "?" in cap["url"] else {}
        form = urllib.parse.parse_qs(cap["data"].decode("utf-8"))
        self.assertEqual(form["chat_id"], ["123456789"])
        self.assertIn("标题", form["text"][0])
        self.assertIn("中文正文", form["text"][0])

    def test_wecom_and_dingtalk_text_content(self):
        ok, cap = self._capture(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc",
            "中文正文", "标题", notify.send_wecom)
        self.assertTrue(ok)
        body = json.loads(cap["data"].decode("utf-8"))
        self.assertEqual(body["msgtype"], "text")
        self.assertIn("标题", body["text"]["content"])
        self.assertIn("中文正文", body["text"]["content"])

        ok, cap = self._capture(
            "https://oapi.dingtalk.com/robot/send?access_token=abc",
            "中文正文", "标题", notify.send_dingtalk)
        self.assertTrue(ok)
        body = json.loads(cap["data"].decode("utf-8"))
        self.assertIn("中文正文", body["text"]["content"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
