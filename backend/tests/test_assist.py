"""人工协助验证接口的权限与转发测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

# main 在 import 时就创建 HUB，必须先把环境指到临时目录，不能等到 setUp。
_TMP = tempfile.mkdtemp(prefix="fp-assist-import-")
for _sub in ("data", "dump"):
    (Path(_TMP) / _sub).mkdir(parents=True, exist_ok=True)
os.environ.update({
    "HUB_DB": str(Path(_TMP) / "data/hub.sqlite"),
    "HUB_CONFIG": str(BACKEND.parent / "config.hub.json"),
    "HUB_LOG": str(Path(_TMP) / "dump/hub.log"),
    "HUB_DEFER": str(Path(_TMP) / "dump/deferred.json"),
    "FP_PORT_FILE": str(Path(_TMP) / "data/server.port"),
    "FP_RUNNING_PORT": "8793",
    "FP_PORT_AUTO_RESTART": "0",
    "FP_FRONTEND_DIST": str(BACKEND.parent / "frontend/dist"),
    "FP_ADMIN_DIST": str(BACKEND.parent / "admin-frontend/dist"),
})

from app import main  # noqa: E402


class AssistApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-assist-")
        root = Path(self.tmp.name)
        for sub in ("data", "dump"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        self.env = patch.dict(os.environ, {
            "HUB_DB": str(root / "data/hub.sqlite"),
            "HUB_CONFIG": str(BACKEND.parent / "config.hub.json"),
            "HUB_LOG": str(root / "dump/hub.log"),
            "HUB_DEFER": str(root / "dump/deferred.json"),
            "FP_PORT_FILE": str(root / "data/server.port"),
            "FP_RUNNING_PORT": "8793",
            "FP_PORT_AUTO_RESTART": "0",
            "FP_FRONTEND_DIST": str(BACKEND.parent / "frontend/dist"),
            "FP_ADMIN_DIST": str(BACKEND.parent / "admin-frontend/dist"),
        })
        self.env.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_view_requires_login(self):
        r = self.client.get("/api/v1/scan/assist",
                            params={"account": "me", "platform": "jd"})
        self.assertEqual(r.status_code, 401)
        self.assertIn("need_login", r.json())

    def test_action_requires_login(self):
        r = self.client.post("/api/v1/scan/assist/action", json={
            "account": "me", "platform": "jd",
            "action": {"kind": "click", "x": 1, "y": 2, "eval": "alert(1)"},
        })
        self.assertEqual(r.status_code, 401)

    def test_action_filters_fields(self):
        main.HUB.auth.create_group("home", "我的家")
        main.HUB.auth.create_user("me", "我", "StrongPass1!", "admin", "home")
        self.assertEqual(self.client.post(
            "/api/v1/admin/login", json={"id": "me", "password": "StrongPass1!"}
        ).status_code, 200)

        seen = {}

        def fake(path, method="GET", payload=None, timeout=20):
            seen.update(payload or {})
            return 200, {"ok": True}

        with patch.object(main, "scrapers_json", side_effect=fake):
            r = self.client.post("/api/v1/scan/assist/action", json={
                "account": "me", "platform": "jd",
                "action": {"kind": "click", "x": 10, "y": 20, "eval": "evil()"},
            })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen["action"], {"kind": "click", "x": 10, "y": 20})

    def test_view_forwards_since_and_longer_timeout(self):
        main.HUB.auth.create_group("home", "我的家")
        main.HUB.auth.create_user("me", "我", "StrongPass1!", "admin", "home")
        self.client.post("/api/v1/admin/login", json={"id": "me", "password": "StrongPass1!"})
        seen = {}

        def fake(path, method="GET", payload=None, timeout=20):
            seen["path"] = path
            seen["timeout"] = timeout
            return 200, {"ok": True, "view": {"state": "live"}}

        with patch.object(main, "scrapers_json", side_effect=fake):
            r = self.client.get("/api/v1/scan/assist", params={
                "account": "me", "platform": "jd", "since": "123.4"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("since=123.4", seen["path"])
        self.assertGreaterEqual(seen["timeout"], 30)

    def test_action_forwards_drag_fields(self):
        """滑块拖动：起点/终点/耗时必须透传到采集器，且过滤掉注入字段。"""
        main.HUB.auth.create_group("home", "我的家")
        main.HUB.auth.create_user("me", "我", "StrongPass1!", "admin", "home")
        self.client.post("/api/v1/admin/login", json={"id": "me", "password": "StrongPass1!"})
        seen = {}

        def fake(path, method="GET", payload=None, timeout=20):
            seen.update(payload or {})
            return 200, {"ok": True}

        with patch.object(main, "scrapers_json", side_effect=fake):
            r = self.client.post("/api/v1/scan/assist/action", json={
                "account": "me", "platform": "jd",
                "action": {"kind": "drag", "x": 100, "y": 300, "x2": 260, "y2": 301,
                           "ms": 850, "eval": "alert(1)"},
            })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen["action"], {
            "kind": "drag", "x": 100, "y": 300, "x2": 260, "y2": 301, "ms": 850,
        })

    def test_action_navigate_only_allows_whitelisted_target(self):
        """切手机登录页：只允许白名单键名，禁止任意 URL（防 SSRF）。"""
        main.HUB.auth.create_group("home", "我的家")
        main.HUB.auth.create_user("me", "我", "StrongPass1!", "admin", "home")
        self.client.post("/api/v1/admin/login", json={"id": "me", "password": "StrongPass1!"})
        seen = {}

        def fake(path, method="GET", payload=None, timeout=20):
            seen.update(payload or {})
            return 200, {"ok": True}

        with patch.object(main, "scrapers_json", side_effect=fake):
            r = self.client.post("/api/v1/scan/assist/action", json={
                "account": "me", "platform": "jd",
                "action": {"kind": "navigate", "target": "jd-h5"},
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(seen["action"], {"kind": "navigate", "target": "jd-h5"})

            # 直接塞 URL 或未知目标一律拒绝。
            for bad in ("https://evil.com", "evil-h5", ""):
                r = self.client.post("/api/v1/scan/assist/action", json={
                    "account": "me", "platform": "jd",
                    "action": {"kind": "navigate", "target": bad},
                })
                self.assertEqual(r.status_code, 400, bad)

    def test_action_rejects_unknown_kind(self):
        main.HUB.auth.create_group("home", "我的家")
        main.HUB.auth.create_user("me", "我", "StrongPass1!", "admin", "home")
        self.client.post("/api/v1/admin/login", json={"id": "me", "password": "StrongPass1!"})
        r = self.client.post("/api/v1/scan/assist/action", json={
            "account": "me", "platform": "jd",
            "action": {"kind": "eval", "text": "alert(1)"},
        })
        self.assertEqual(r.status_code, 400)

    def test_cookie_timeout_uses_longer_budget(self):
        main.HUB.auth.create_group("home", "我的家")
        main.HUB.auth.create_user("me", "我", "StrongPass1!", "admin", "home")
        self.client.post("/api/v1/admin/login", json={"id": "me", "password": "StrongPass1!"})
        seen = {}

        def fake(path, method="GET", payload=None, timeout=20):
            seen["path"] = path
            seen["timeout"] = timeout
            return 200, {"ok": True, "verified": True}

        with patch.object(main, "scrapers_json", side_effect=fake):
            r = self.client.post("/api/v1/cookie/import", json={
                "account": "me", "platform": "jd", "cookie": "pt_key=a; pt_pin=b",
            })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen["path"], "/api/login/cookie")
        self.assertGreaterEqual(seen["timeout"], 120)


if __name__ == "__main__":
    unittest.main(verbosity=2)
